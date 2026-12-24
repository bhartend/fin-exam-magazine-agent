#!/usr/bin/env python3
"""Build Weekly and Monthly consolidated FinExam digests from daily JSON editions."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytz
from google import genai
from google.genai import types

IST = pytz.timezone("Asia/Kolkata")
REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
DATA_DAILY_DIR = DATA_DIR / "daily"
MODEL_NAME = "gemini-3.5-flash-lite"

DAILY_JSON_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")

NEWS_SECTIONS = (
    "rbi_and_regulators",
    "pib_and_schemes",
    "banking_and_economy",
    "reports_indices_appointments",
)

CONTENT_SECTIONS = NEWS_SECTIONS + ("one_liners",)
ALL_LIST_SECTIONS = CONTENT_SECTIONS + ("mcqs",)

MODE_CONFIG: dict[str, dict[str, Any]] = {
    "weekly": {
        "mcq_target": 25,
        "min_multi_statement": 13,
        "default_title": "FinExam Weekly — Current Affairs Review",
    },
    "monthly": {
        "mcq_target": 50,
        "min_multi_statement": 25,
        "default_title": "FinExam Monthly — Current Affairs Magazine",
    },
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Consolidate daily FinExam digests into a Weekly or Monthly roll-up JSON."
    )
    parser.add_argument(
        "--mode",
        choices=("weekly", "monthly"),
        required=True,
        help="Roll-up mode: weekly (last 7 days) or monthly (calendar month).",
    )
    parser.add_argument(
        "--date",
        dest="target_date",
        help=(
            "Reference date in YYYY-MM-DD (IST). Defaults to today in Asia/Kolkata. "
            "For monthly runs on the 1st of a month, targets the previous calendar month."
        ),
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


def resolve_period(mode: str, ref_date_str: str) -> tuple[str, str, list[date] | None]:
    """Return (period_id, default_period_label, weekly_dates_or_none)."""
    ref_date = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
    if mode == "weekly":
        iso_year, iso_week, _ = ref_date.isocalendar()
        period_id = f"{iso_year}-W{iso_week:02d}"
        start_date = ref_date - timedelta(days=6)
        dates = [start_date + timedelta(days=i) for i in range(7)]
        period_label = (
            f"Week {iso_week:02d}, {iso_year} "
            f"({start_date.strftime('%d %b %Y')} – {ref_date.strftime('%d %b %Y')})"
        )
        return period_id, period_label, dates

    if mode == "monthly":
        if ref_date.day == 1:
            target_month_date = ref_date.replace(day=1) - timedelta(days=1)
        else:
            target_month_date = ref_date
        period_id = target_month_date.strftime("%Y-%m")
        period_label = target_month_date.strftime("%B %Y")
        return period_id, period_label, None

    raise ValueError(f"Unsupported mode: {mode}")


def load_daily_digests(
    mode: str,
    period_id: str,
    weekly_dates: list[date] | None,
    daily_dir: Path = DATA_DAILY_DIR,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Load daily JSON digests (strictly excluding raw_*.json) for the period."""
    if not daily_dir.exists():
        return [], []

    digests: list[dict[str, Any]] = []
    source_dates: list[str] = []

    if mode == "weekly" and weekly_dates is not None:
        candidate_paths = [daily_dir / f"{d.strftime('%Y-%m-%d')}.json" for d in weekly_dates]
    else:
        prefix = f"{period_id}-"
        candidate_paths = sorted(
            p
            for p in daily_dir.iterdir()
            if p.is_file() and DAILY_JSON_RE.match(p.name) and p.name.startswith(prefix)
        )

    for path in candidate_paths:
        if not path.exists() or not DAILY_JSON_RE.match(path.name):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[WARN] Skipping unreadable daily JSON {path.name}: {exc}", file=sys.stderr)
            continue
        if not isinstance(payload, dict):
            print(f"[WARN] Skipping non-object daily JSON {path.name}.", file=sys.stderr)
            continue
        digests.append(payload)
        source_dates.append(path.stem)

    return digests, source_dates


def entry_detail_score(entry: dict[str, Any]) -> tuple[str, int, int]:
    """Score an entry so deduplication keeps the latest and most detailed version."""
    pub_date = str(entry.get("published_date") or "")
    text_len = len(str(entry.get("summary") or entry.get("fact") or ""))
    kf = entry.get("key_facts")
    non_null_facts = sum(1 for v in kf.values() if v not in (None, "")) if isinstance(kf, dict) else 0
    has_static = 1 if entry.get("static_link") else 0
    has_ref = 1 if entry.get("circular_ref") else 0
    detail = non_null_facts + has_static + has_ref
    return (pub_date, detail, text_len)


def deduplicate_section_items(digests: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Deduplicate items across daily digests by source_url, keeping the latest/most detailed."""
    # Deduplicate news items across all 4 news sections jointly by source_url so
    # the same article never appears twice in different categories.
    news_by_url: dict[str, tuple[str, dict[str, Any]]] = {}
    news_no_url: list[tuple[str, dict[str, Any]]] = []

    oneliners_by_url: dict[str, dict[str, Any]] = {}
    oneliners_no_url: list[dict[str, Any]] = []

    for digest in digests:
        fallback_date = str(digest.get("edition_date") or "")
        for section in NEWS_SECTIONS:
            for entry in digest.get(section) or []:
                if not isinstance(entry, dict):
                    continue
                item = dict(entry)
                if not item.get("published_date") and fallback_date:
                    item["published_date"] = fallback_date
                url = str(item.get("source_url") or "").strip()
                if not url:
                    news_no_url.append((section, item))
                    continue
                item["source_url"] = url
                existing = news_by_url.get(url)
                if existing is None or entry_detail_score(item) >= entry_detail_score(existing[1]):
                    news_by_url[url] = (section, item)

        for entry in digest.get("one_liners") or []:
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            if not item.get("published_date") and fallback_date:
                item["published_date"] = fallback_date
            url = str(item.get("source_url") or "").strip()
            if not url:
                oneliners_no_url.append(item)
                continue
            item["source_url"] = url
            existing_ol = oneliners_by_url.get(url)
            if existing_ol is None or entry_detail_score(item) >= entry_detail_score(existing_ol):
                oneliners_by_url[url] = item

    consolidated: dict[str, list[dict[str, Any]]] = {s: [] for s in CONTENT_SECTIONS}
    for section, item in list(news_by_url.values()) + news_no_url:
        consolidated[section].append(item)
    for section in NEWS_SECTIONS:
        consolidated[section].sort(key=lambda x: str(x.get("published_date") or ""), reverse=True)

    consolidated["one_liners"] = sorted(
        list(oneliners_by_url.values()) + oneliners_no_url,
        key=lambda x: str(x.get("published_date") or ""),
        reverse=True,
    )
    return consolidated


def build_empty_rollup(
    mode: str,
    period_id: str,
    period_label: str,
    source_dates: list[str],
) -> dict[str, Any]:
    return {
        "mode": mode,
        "edition_date": period_id,
        "edition_title": MODE_CONFIG[mode]["default_title"],
        "period_label": period_label,
        "executive_summary": f"No verified exam-relevant items were recorded for {period_label}.",
        "key_themes": [],
        "source_dates": source_dates,
        "source_days_count": len(source_dates),
        "rbi_and_regulators": [],
        "pib_and_schemes": [],
        "banking_and_economy": [],
        "reports_indices_appointments": [],
        "one_liners": [],
        "mcqs": [],
    }


def strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def build_system_prompt(mode: str) -> str:
    cfg = MODE_CONFIG[mode]
    mcq_target = cfg["mcq_target"]
    min_multi = cfg["min_multi_statement"]
    horizon = "past 7 days" if mode == "weekly" else "target calendar month"
    return f"""You are the Chief Editor of an Indian Banking & Regulatory Exam Current Affairs Magazine ({mode.title()} Edition) targeting RBI Grade A & B, SBI PO, NABARD Grade A, and SEBI Grade A.

You are consolidating verified daily exam digests from the {horizon} into a high-impact {mode} revision magazine.

Strictly follow every rule below:
1. ZERO HALLUCINATION: Use ONLY numbers, dates, monetary outlays, percentages, basis points, committee names, limits, thresholds, circular references, and facts explicitly present in the provided consolidated input JSON. Return null for any unstated field. Never invent outside facts or URLs.
2. SOURCE PROVENANCE: Every item across all sections, one_liners, and mcqs MUST retain the exact original `source_name`, `published_date`, and `source_url` from the input JSON. Copy `source_url` character-for-character.
3. DEDUPLICATION & CONSOLIDATION: Merge overlapping follow-ups only when citing the primary exact `source_url`; preserve the highest-value regulatory, policy, scheme, banking, macro, and appointment developments. Keep crisp `static_link` notes (HQ, tagline, Act/establishment year, or ministry).
4. EXECUTIVE SUMMARY: Write a concise `executive_summary` (2–4 crisp sentences) highlighting the dominant policy/exam themes of the {mode} period, plus 3–6 short bullets in `key_themes`.
5. REVISION MCQs: Generate a FRESH set of {mcq_target} high-yield exam-style revision MCQs (at least {min_multi} multi-statement questions using I., II., III.) based STRICTLY on the provided consolidated items. Each MCQ must include a concise 1-line `explanation`, `source_name`, `published_date`, and exact `source_url`. Never invent facts outside the provided input. If the total pool of source facts cannot support {mcq_target} non-repetitive grounded questions without hallucinating, generate as many accurate, distinct grounded questions as supported.
6. STRICT ENGLISH-ONLY OUTPUT: Strictly English-only output — if any source item is in Hindi or contains Devanagari script, translate it accurately into crisp, exam-standard English and do not include Hindi text in any field (headline, title, summary, static_link, one_liners, mcqs, or explanation).

Return ONLY valid JSON matching this exact schema:
{{
  "edition_title": "{cfg['default_title']}",
  "period_label": "string",
  "executive_summary": "string (2-4 concise thematic sentences)",
  "key_themes": ["string", "string"],
  "rbi_and_regulators": [
    {{
      "headline": "string",
      "summary": "string",
      "key_facts": {{
        "circular_ref": "string or null",
        "amount_outlay": "string or null",
        "percentage_or_bps": "string or null",
        "effective_date": "string or null",
        "limit_or_threshold": "string or null",
        "committee_or_body": "string or null"
      }},
      "static_link": "string or null",
      "source_name": "exact source_name from input",
      "published_date": "exact published_date from input",
      "source_url": "exact source_url from input"
    }}
  ],
  "pib_and_schemes": [ ...same object schema... ],
  "banking_and_economy": [ ...same object schema... ],
  "reports_indices_appointments": [ ...same object schema... ],
  "one_liners": [
    {{
      "fact": "concise single-line exam fact",
      "static_link": "string or null",
      "source_name": "exact source_name from input",
      "published_date": "exact published_date from input",
      "source_url": "exact source_url from input"
    }}
  ],
  "mcqs": [
    {{
      "question_type": "multi_statement or single_choice",
      "question": "string",
      "options": {{"A": "string", "B": "string", "C": "string", "D": "string", "E": "string"}},
      "answer": "A | B | C | D | E",
      "explanation": "concise 1-line explanation grounded in input",
      "source_name": "exact source_name from input",
      "published_date": "exact published_date from input",
      "source_url": "exact source_url from input"
    }}
  ]
}}

Use empty arrays `[]` for any section that has no qualifying items."""


def build_user_prompt(
    mode: str,
    period_id: str,
    period_label: str,
    source_dates: list[str],
    consolidated: dict[str, list[dict[str, Any]]],
) -> str:
    cfg = MODE_CONFIG[mode]
    return (
        f"Roll-up Mode: {mode}\n"
        f"Period ID: {period_id}\n"
        f"Period Label: {period_label}\n"
        f"Source Days ({len(source_dates)}): {', '.join(source_dates)}\n"
        f"Target Revision MCQs: {cfg['mcq_target']}\n\n"
        "Produce the consolidated exam magazine JSON strictly grounded in the deduplicated items below.\n"
        f"CONSOLIDATED_ITEMS_JSON:\n{json.dumps(consolidated, ensure_ascii=False, indent=2)}"
    )


def call_gemini(
    mode: str,
    period_id: str,
    period_label: str,
    source_dates: list[str],
    consolidated: dict[str, list[dict[str, Any]]],
    api_key: str,
) -> dict[str, Any]:
    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=build_system_prompt(mode),
        response_mime_type="application/json",
        temperature=0.1,
    )
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=build_user_prompt(mode, period_id, period_label, source_dates, consolidated),
        config=config,
    )
    raw_text = response.text or ""
    if not raw_text.strip():
        raise ValueError("Gemini returned an empty response.")
    parsed = json.loads(strip_code_fences(raw_text))
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from Gemini, got {type(parsed).__name__}.")
    return parsed


def build_provenance_map(consolidated: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    by_url: dict[str, dict[str, Any]] = {}
    for section in CONTENT_SECTIONS:
        for item in consolidated.get(section) or []:
            url = str(item.get("source_url") or "").strip()
            if url:
                existing = by_url.get(url)
                if existing is None or entry_detail_score(item) >= entry_detail_score(existing):
                    by_url[url] = item
    return by_url


def verify_and_enforce_rollup(
    rollup: dict[str, Any],
    consolidated: dict[str, list[dict[str, Any]]],
    mode: str,
    period_id: str,
    default_period_label: str,
    source_dates: list[str],
) -> tuple[dict[str, Any], int]:
    """Verify every source_url exists in the consolidated input items; drop ungrounded entries."""
    provenance_by_url = build_provenance_map(consolidated)
    verified = build_empty_rollup(mode, period_id, default_period_label, source_dates)

    title = rollup.get("edition_title")
    if isinstance(title, str) and title.strip():
        verified["edition_title"] = title.strip()

    label = rollup.get("period_label")
    if isinstance(label, str) and label.strip():
        verified["period_label"] = label.strip()

    exec_summary = rollup.get("executive_summary")
    if isinstance(exec_summary, str) and exec_summary.strip():
        verified["executive_summary"] = exec_summary.strip()
    elif isinstance(exec_summary, list):
        verified["executive_summary"] = [str(x).strip() for x in exec_summary if str(x).strip()]
    else:
        verified["executive_summary"] = ""

    key_themes = rollup.get("key_themes")
    if isinstance(key_themes, list):
        verified["key_themes"] = [str(t).strip() for t in key_themes if str(t).strip()]

    dropped_count = 0

    for section in ALL_LIST_SECTIONS:
        entries = rollup.get(section)
        if entries is None:
            print(f"[WARN] Missing section '{section}' in model output; defaulting to [].", file=sys.stderr)
            continue
        if not isinstance(entries, list):
            print(
                f"[WARN] Section '{section}' is {type(entries).__name__}, expected list; defaulting to [].",
                file=sys.stderr,
            )
            continue

        kept: list[dict[str, Any]] = []
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                print(f"[WARN] Dropping non-object entry at {section}[{idx}].", file=sys.stderr)
                dropped_count += 1
                continue

            raw_url = entry.get("source_url")
            url = raw_url.strip() if isinstance(raw_url, str) else ""
            if not url or url not in provenance_by_url:
                item_label = (
                    entry.get("headline") or entry.get("fact") or entry.get("question") or "<untitled>"
                )
                print(
                    f"[WARN] Dropping ungrounded URL in {section}[{idx}]: "
                    f"source_url={raw_url!r} | item={str(item_label)[:80]!r}",
                    file=sys.stderr,
                )
                dropped_count += 1
                continue

            src = provenance_by_url[url]
            canonical = dict(entry)
            canonical["source_url"] = url

            if canonical.get("source_name") != src.get("source_name"):
                print(
                    f"[WARN] Correcting source_name in {section}[{idx}]: "
                    f"{canonical.get('source_name')!r} -> {src.get('source_name')!r}",
                    file=sys.stderr,
                )
                canonical["source_name"] = src.get("source_name")

            if canonical.get("published_date") != src.get("published_date"):
                print(
                    f"[WARN] Correcting published_date in {section}[{idx}]: "
                    f"{canonical.get('published_date')!r} -> {src.get('published_date')!r}",
                    file=sys.stderr,
                )
                canonical["published_date"] = src.get("published_date")

            if section in NEWS_SECTIONS:
                canonical.setdefault("key_facts", {
                    "circular_ref": None,
                    "amount_outlay": None,
                    "percentage_or_bps": None,
                    "effective_date": None,
                    "limit_or_threshold": None,
                    "committee_or_body": None,
                })
                canonical.setdefault("static_link", None)
            elif section == "one_liners":
                canonical.setdefault("static_link", None)

            kept.append(canonical)

        verified[section] = kept

    return verified, dropped_count


def save_rollup(payload: dict[str, Any], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def print_summary(
    mode: str,
    period_id: str,
    source_dates: list[str],
    dedup_total: int,
    verified: dict[str, Any],
    dropped_count: int,
    output_path: Path,
) -> None:
    print(f"\nRoll-up mode: {mode} | Period: {period_id} ({verified['period_label']})")
    print(f"Source daily editions ({len(source_dates)}): {', '.join(source_dates) if source_dates else 'none'}")
    print(f"Deduplicated input items: {dedup_total}")
    print("-" * 54)
    for section in ALL_LIST_SECTIONS:
        print(f"  {section:<30}: {len(verified[section]):>4}")
    mcqs = verified["mcqs"]
    multi_stmt = sum(
        1
        for m in mcqs
        if str(m.get("question_type", "")).lower() == "multi_statement"
        or ("I." in str(m.get("question", "")) and "II." in str(m.get("question", "")))
    )
    print("-" * 54)
    print(f"  MCQs multi-statement (I/II/III) : {multi_stmt:>4} / {len(mcqs)}")
    print(f"  Ungrounded entries dropped      : {dropped_count:>4}")
    print(f"Saved roll-up to: {output_path}\n")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    mode: str = args.mode
    ref_date_str: str = args.target_date

    period_id, period_label, weekly_dates = resolve_period(mode, ref_date_str)
    output_path = DATA_DIR / mode / f"{period_id}.json"

    digests, source_dates = load_daily_digests(mode, period_id, weekly_dates, DATA_DAILY_DIR)
    consolidated = deduplicate_section_items(digests)
    dedup_total = sum(len(consolidated[s]) for s in CONTENT_SECTIONS)

    if not digests or dedup_total == 0:
        empty_rollup = build_empty_rollup(mode, period_id, period_label, source_dates)
        save_rollup(empty_rollup, output_path)
        print(f"No items found for {mode} period {period_id}; wrote empty roll-up to {output_path}")
        return 0

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("Error: GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        return 1

    try:
        raw_rollup = call_gemini(mode, period_id, period_label, source_dates, consolidated, api_key)
    except Exception as exc:
        print(f"Error calling Gemini ({MODEL_NAME}): {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    verified, dropped_count = verify_and_enforce_rollup(
        raw_rollup, consolidated, mode, period_id, period_label, source_dates
    )
    save_rollup(verified, output_path)
    print_summary(mode, period_id, source_dates, dedup_total, verified, dropped_count, output_path)

    target_mcqs = MODE_CONFIG[mode]["mcq_target"]
    if len(verified["mcqs"]) < target_mcqs:
        print(
            f"[INFO] Output contains {len(verified['mcqs'])} MCQs (target was {target_mcqs}).",
            file=sys.stderr,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
