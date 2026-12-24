#!/usr/bin/env python3
"""Fetch Tier 1 and Tier 2 RSS feeds and save date-filtered items for fin-exam-magazine-agent."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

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
            if dt_ist is None:
                status["skipped_invalid_date"] += 1
                continue

            pub_date = dt_ist.strftime("%Y-%m-%d")
            if pub_date != target_date:
                status["skipped_other_date"] += 1
                continue

            source_url = normalize_url(entry.get("link"))
            if source_url:
                if source_url in seen_urls:
                    status["duplicates_removed"] += 1
                    continue
                seen_urls.add(source_url)

            title = clean_html(entry.get("title"))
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
