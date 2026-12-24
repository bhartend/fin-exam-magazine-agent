#!/usr/bin/env python3
"""Fetch Tier 1 and Tier 2 RSS feeds and save date-filtered items for fin-exam-magazine-agent."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import feedparser
import pytz
import requests
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

IST = pytz.timezone("Asia/Kolkata")
REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCES_PATH = REPO_ROOT / "config" / "sources.json"
OUTPUT_DIR = REPO_ROOT / "data" / "daily"

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
REQUEST_TIMEOUT_SECONDS = 15
PIB_REQUEST_TIMEOUT_SECONDS = 10
PIB_REQUEST_DELAY_SECONDS = 0.3

PIB_DATE_REGEX = re.compile(
    r"\b(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM)?)?)\b",
    re.IGNORECASE,
)
PIB_POSTED_TEXT_REGEX = re.compile(
    r"(?:Posted\s+On|प्रविष्टि\s+तिथि)\s*:?\s*(.{0,80})",
    re.IGNORECASE | re.DOTALL,
)
PIB_META_KEYS = (
    "article:published_time",
    "pubdate",
    "publishdate",
    "date",
    "dc.date",
    "dc.date.issued",
    "og:updated_time",
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch daily Tier 1 & Tier 2 financial/exam RSS feeds in IST."
    )
    parser.add_argument(
        "--date",
        dest="target_date",
        help="Target publication date in YYYY-MM-DD (IST). Defaults to today in Asia/Kolkata.",
    )
    args = parser.parse_args(argv)

    if args.target_date is None:
        args.target_date = datetime.now(IST).strftime("%Y-%m-%d")
    else:
        try:
            datetime.strptime(args.target_date, "%Y-%m-%d")
        except ValueError as exc:
            parser.error(f"Invalid --date '{args.target_date}': expected YYYY-MM-DD ({exc})")

    return args


def load_sources(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    feeds: list[dict[str, Any]] = []
    for tier_key, tier_label in (("tier_1", "Tier 1"), ("tier_2", "Tier 2")):
        for entry in data.get(tier_key, []):
            if not entry.get("enabled", True):
                continue
            feed = dict(entry)
            feed["tier"] = tier_label
            feeds.append(feed)
    return feeds


def clean_html(raw_text: str | None) -> str:
    if not raw_text:
        return ""
    soup = BeautifulSoup(raw_text, "html.parser")
    text = soup.get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def normalize_url(raw_url: str | None) -> str:
    if not raw_url:
        return ""
    parts = urlsplit(raw_url.strip())
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/")
    query_items = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
    ]
    query = urlencode(query_items, doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def parse_entry_datetime_ist(entry: Any) -> datetime | None:
    date_candidates = (
        entry.get("published"),
        entry.get("updated"),
        entry.get("pubDate"),
    )
    fallback_formats = ("%d %b, %Y %z", "%d %B, %Y %z", "%d %b, %Y", "%d %B, %Y")
    for raw_date in date_candidates:
        if not raw_date or not str(raw_date).strip():
            continue
        cleaned = str(raw_date).strip()
        dt: datetime | None = None
        try:
            dt = date_parser.parse(cleaned)
        except (ValueError, TypeError, OverflowError):
            for fmt in fallback_formats:
                try:
                    dt = datetime.strptime(cleaned, fmt)
                    break
                except ValueError:
                    continue
        if dt is None:
            continue
        if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
            return IST.localize(dt)
        return dt.astimezone(IST)
    return None


DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def contains_devanagari(text: str | None) -> bool:
    return bool(text and DEVANAGARI_RE.search(text))


def is_pib_feed(feed: dict[str, Any]) -> bool:
    url = str(feed.get("url") or "").lower()
    return "pib.gov.in" in url or "rssmain.aspx" in url


def _parse_datetime_to_ist(raw_value: str) -> datetime | None:
    cleaned = re.sub(r"\s+", " ", raw_value).strip()
    if not cleaned:
        return None
    try:
        dt = date_parser.parse(cleaned)
    except (ValueError, TypeError, OverflowError):
        return None
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return IST.localize(dt)
    return dt.astimezone(IST)


def _parse_pib_datetime_from_soup(soup: BeautifulSoup) -> datetime | None:
    # 1. Primary PIB timestamp element (English 'Posted On:' and Hindi 'प्रविष्टि तिथि:').
    pr_el = soup.find(id=re.compile(r"^PrDateTime$", re.I))
    if pr_el is not None:
        el_text = re.sub(r"\s+", " ", pr_el.get_text(" ", strip=True))
        m = PIB_DATE_REGEX.search(el_text)
        if m:
            dt = _parse_datetime_to_ist(m.group(1))
            if dt is not None:
                return dt

    # 2. Meta tags fallback.
    for meta in soup.find_all("meta"):
        key = str(meta.get("property") or meta.get("name") or "").strip().lower()
        content = str(meta.get("content") or "").strip()
        if key in PIB_META_KEYS and content:
            dt = _parse_datetime_to_ist(content)
            if dt is not None:
                return dt
            m = PIB_DATE_REGEX.search(content)
            if m:
                dt = _parse_datetime_to_ist(m.group(1))
                if dt is not None:
                    return dt

    # 3. Visible text fallback looking for 'Posted On:' or 'प्रविष्टि तिथि:'.
    full_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    posted_match = PIB_POSTED_TEXT_REGEX.search(full_text)
    if posted_match:
        date_match = PIB_DATE_REGEX.search(posted_match.group(1))
        if date_match:
            return _parse_datetime_to_ist(date_match.group(1))

    return None


def parse_pib_datetime_from_html(html_bytes: bytes | str) -> datetime | None:
    soup = BeautifulSoup(html_bytes, "html.parser")
    return _parse_pib_datetime_from_soup(soup)


def extract_pib_english_link(soup: BeautifulSoup, base_url: str = "https://pib.gov.in/") -> str | None:
    """Locate the English language view link on a Hindi PIB press release page."""
    containers = soup.select("div.ReleaseLang") or [soup]
    for container in containers:
        for anchor in container.find_all("a", href=True):
            label = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).lower()
            href = str(anchor.get("href") or "").strip()
            if label == "english" and href:
                resolved = urljoin(base_url, href)
                if "pib.gov.in" in resolved.lower():
                    return resolved
    return None


def extract_pib_title_from_soup(soup: BeautifulSoup) -> str | None:
    """Extract a non-Devanagari English headline from a PIB release page."""
    title_el = soup.find(id=re.compile(r"^Titleh2$", re.I)) or soup.find("h1") or soup.find("h2")
    if title_el is None:
        return None
    title_text = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip()
    if title_text and not contains_devanagari(title_text):
        return title_text
    return None


def fetch_pib_page_soup(url: str) -> BeautifulSoup | None:
    if not url or not url.strip():
        return None
    try:
        resp = requests.get(
            url.strip(),
            headers={"User-Agent": BROWSER_USER_AGENT},
            timeout=PIB_REQUEST_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        return BeautifulSoup(resp.content, "html.parser")
    except Exception:
        return None


def fetch_pib_entry_datetime_ist(url: str) -> datetime | None:
    """Fetch a PIB release page and extract its release datetime in IST."""
    soup = fetch_pib_page_soup(url)
    return _parse_pib_datetime_from_soup(soup) if soup is not None else None


def resolve_pib_english_view(
    soup: BeautifulSoup,
    base_url: str,
) -> tuple[str | None, str | None]:
    """Return (english_title, english_url) from a PIB page or its linked English view."""
    direct_title = extract_pib_title_from_soup(soup)
    if direct_title:
        return direct_title, base_url

    english_url = extract_pib_english_link(soup, base_url=base_url)
    if not english_url:
        return None, None

    time.sleep(PIB_REQUEST_DELAY_SECONDS)
    en_soup = fetch_pib_page_soup(english_url)
    if en_soup is None:
        return None, None

    return extract_pib_title_from_soup(en_soup), english_url


def match_keywords(text: str, keywords: list[str]) -> list[str]:
    lowered = text.lower()
    return [kw for kw in keywords if kw.lower() in lowered]


def fetch_feed(
    feed: dict[str, Any],
    target_date: str,
    seen_urls: set[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    feed_id = feed.get("id", feed["name"])
    filter_keywords: list[str] | None = feed.get("filter_keywords")
    pib_feed = is_pib_feed(feed)

    status: dict[str, Any] = {
        "id": feed_id,
        "name": feed["name"],
        "tier": feed["tier"],
        "url": feed["url"],
        "status": "ok",
        "raw_count": 0,
        "kept_count": 0,
        "skipped_invalid_date": 0,
        "skipped_other_date": 0,
        "duplicates_removed": 0,
        "error": None,
    }
    if filter_keywords:
        status["keyword_matched_count"] = 0
        status["keyword_unmatched_count"] = 0

    kept_items: list[dict[str, Any]] = []
    pib_requests_made = 0

    try:
        resp = requests.get(
            feed["url"],
            headers={"User-Agent": BROWSER_USER_AGENT},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()

        # Strip UTF-8 BOM so feeds like RBI and PIB parse cleanly in feedparser.
        content = resp.content.lstrip(b"\xef\xbb\xbf")
        parsed = feedparser.parse(content)

        entries = parsed.entries or []
        status["raw_count"] = len(entries)

        if parsed.bozo and not entries:
            status["status"] = "error"
            status["error"] = f"Feed parse error: {parsed.bozo_exception}"
            return kept_items, status

        for entry in entries:
            dt_ist = parse_entry_datetime_ist(entry)
            entry_link = str(entry.get("link") or "").strip()
            pib_soup: BeautifulSoup | None = None

            if dt_ist is None and pib_feed and entry_link:
                if pib_requests_made > 0:
                    time.sleep(PIB_REQUEST_DELAY_SECONDS)
                pib_soup = fetch_pib_page_soup(entry_link)
                pib_requests_made += 1
                if pib_soup is not None:
                    dt_ist = _parse_pib_datetime_from_soup(pib_soup)

            if dt_ist is None:
                status["skipped_invalid_date"] += 1
                continue

            pub_date = dt_ist.strftime("%Y-%m-%d")
            if pub_date != target_date:
                status["skipped_other_date"] += 1
                continue

            title = clean_html(entry.get("title"))
            effective_link = entry_link

            if pib_feed and contains_devanagari(title) and entry_link:
                if pib_soup is None:
                    if pib_requests_made > 0:
                        time.sleep(PIB_REQUEST_DELAY_SECONDS)
                    pib_soup = fetch_pib_page_soup(entry_link)
                    pib_requests_made += 1
                if pib_soup is not None:
                    en_title, en_url = resolve_pib_english_view(pib_soup, entry_link)
                    if en_title:
                        title = en_title
                        if en_url:
                            effective_link = en_url

            source_url = normalize_url(effective_link)
            if source_url:
                if source_url in seen_urls:
                    status["duplicates_removed"] += 1
                    continue
                seen_urls.add(source_url)
            summary = clean_html(entry.get("summary") or entry.get("description"))

            item: dict[str, Any] = {
                "source_name": feed["name"],
                "tier": feed["tier"],
                "category": feed.get("category", ""),
                "title": title,
                "summary": summary,
                "published_date": pub_date,
                "published_time_ist": dt_ist.strftime("%H:%M:%S"),
                "source_url": source_url,
            }

            if filter_keywords:
                matched = match_keywords(f"{title} {summary}", filter_keywords)
                item["keyword_matched"] = bool(matched)
                item["matched_keywords"] = matched
                if matched:
                    status["keyword_matched_count"] += 1
                else:
                    status["keyword_unmatched_count"] += 1

            kept_items.append(item)

        status["kept_count"] = len(kept_items)
    except Exception as exc:
        status["status"] = "error"
        status["error"] = f"{type(exc).__name__}: {exc}"

    return kept_items, status


def print_summary_table(
    target_date: str,
    fetched_at_ist: str,
    feed_statuses: list[dict[str, Any]],
    total_items: int,
    output_path: Path,
) -> None:
    print(f"\nTarget date (IST): {target_date}")
    print(f"Fetched at (IST):  {fetched_at_ist}")
    print("-" * 116)
    header = (
        f"{'Tier':<7} {'Source':<26} {'Status':<7} {'Raw':>4} {'Kept':>5} "
        f"{'NoDate':>6} {'OtherDt':>7} {'Dupes':>5}  {'Notes / Keyword Tagging'}"
    )
    print(header)
    print("-" * 116)
    for st in feed_statuses:
        notes = ""
        if st["error"]:
            notes = st["error"]
        elif "keyword_matched_count" in st:
            notes = (
                f"kw matched: {st['keyword_matched_count']}, "
                f"unmatched: {st['keyword_unmatched_count']}"
            )
        print(
            f"{st['tier']:<7} {st['name'][:26]:<26} {st['status']:<7} "
            f"{st['raw_count']:>4} {st['kept_count']:>5} "
            f"{st['skipped_invalid_date']:>6} {st['skipped_other_date']:>7} "
            f"{st['duplicates_removed']:>5}  {notes}"
        )
    print("-" * 116)
    print(f"Total unique items kept for {target_date}: {total_items}")
    print(f"Saved output to: {output_path}\n")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    target_date: str = args.target_date

    if not SOURCES_PATH.exists():
        print(f"Error: sources file not found at {SOURCES_PATH}", file=sys.stderr)
        return 1

    feeds = load_sources(SOURCES_PATH)
    seen_urls: set[str] = set()
    all_items: list[dict[str, Any]] = []
    feed_statuses: list[dict[str, Any]] = []

    for feed in feeds:
        items, status = fetch_feed(feed, target_date, seen_urls)
        all_items.extend(items)
        feed_statuses.append(status)

    fetched_at_ist = datetime.now(IST).isoformat()
    payload = {
        "target_date": target_date,
        "fetched_at_ist": fetched_at_ist,
        "total_items": len(all_items),
        "feed_status": feed_statuses,
        "items": all_items,
    }

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = OUTPUT_DIR / f"raw_{target_date}.json"
    output_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print_summary_table(target_date, fetched_at_ist, feed_statuses, len(all_items), output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
