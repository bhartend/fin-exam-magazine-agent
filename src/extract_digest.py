#!/usr/bin/env python3
"""Extract an exam-ready daily financial digest from raw RSS items using Gemini."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytz
from google import genai
from google.genai import types

IST = pytz.timezone("Asia/Kolkata")
REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DAILY_DIR = REPO_ROOT / "data" / "daily"
MODEL_NAME = "gemini-3.5-flash-lite"

LIST_SECTIONS = (
    "rbi_and_regulators",
    "pib_and_schemes",
    "banking_and_economy",
    "reports_indices_appointments",
    "one_liners",
    "mcqs",
)

NEWS_SECTIONS = (
    "rbi_and_regulators",
    "pib_and_schemes",
    "banking_and_economy",
    "reports_indices_appointments",
)

SYSTEM_PROMPT = """You are the Chief Editor of an Indian Banking & Regulatory Exam Current Affairs Digest targeting RBI Grade A & B, SBI PO, NABARD Grade A, and SEBI Grade A.

Strictly follow every rule below:
1. ZERO HALLUCINATION: Use ONLY numbers, dates, monetary outlays, percentages, basis points, committee names, limits, and thresholds explicitly present in the provided raw RSS items. Set any unstated numeric/date/entity field to null. Never invent, extrapolate, or pull current-affairs facts from memory.
2. SOURCE PROVENANCE: Every item across all sections, one_liners, and mcqs MUST retain the exact original `source_name`, `published_date`, and `source_url` from the input raw item it came from. Copy `source_url` character-for-character.
3. EXAM FILTERING: Drop routine corporate earnings, intraday stock moves, IPO chatter, celebrity/sports fluff, promotional content, and opinion pieces. Keep only developments relevant to Indian banking, monetary/fiscal policy, capital markets, financial regulation, government schemes, macro economy, reports/indices, and major appointments.
4. STATIC LINKING: Include a concise 1-line `static_link` (HQ, tagline, Act/establishment year, or parent ministry) for every major entity/regulator mentioned (e.g., RBI, SEBI, NABARD, MoF, FSSAI). If no major static entity applies, return null.
5. MCQs: Generate 10 exam-style MCQs based STRICTLY on the provided day's exam-relevant items. At least 5 MCQs MUST be multi-statement questions using Roman numerals (I, II, III) asking which statement(s) is/are correct. Each MCQ must include a concise 1-line `explanation` and the exact `source_name`, `published_date`, and `source_url` of its primary source item. If fewer than 10 distinct exam-relevant items exist, still create 10 accurate, non-hallucinated questions testing distinct facts strictly stated in the provided items (or fewer only if the input truly lacks enough verifiable facts).
6. STRICT ENGLISH-ONLY OUTPUT: Strictly English-only output — if any source item is in Hindi or contains Devanagari script, translate it accurately into crisp, exam-standard English and do not include Hindi text in any field (headline, title, summary, static_link, one_liners, mcqs, or explanation).

Return ONLY valid JSON matching this exact top-level schema:
{
  "edition_date": "YYYY-MM-DD",
  "rbi_and_regulators": [
    {
      "headline": "string",
      "summary": "string (exam-focused, strictly grounded)",
      "key_facts": {
        "amount_outlay": "string or null",
        "percentage_or_bps": "string or null",
        "effective_date": "string or null",
        "limit_or_threshold": "string or null",
        "committee_or_body": "string or null"
      },
      "static_link": "string or null",
      "source_name": "exact source_name from input",
      "published_date": "exact published_date from input",
      "source_url": "exact source_url from input"
    }
  ],
  "pib_and_schemes": [ ...same object schema... ],
  "banking_and_economy": [ ...same object schema... ],
  "reports_indices_appointments": [ ...same object schema... ],
  "one_liners": [
    {
      "fact": "concise single-line exam fact",
      "static_link": "string or null",
      "source_name": "exact source_name from input",
      "published_date": "exact published_date from input",
      "source_url": "exact source_url from input"
    }
  ],
  "mcqs": [
    {
      "question_type": "multi_statement or single_choice",
      "question": "string (for multi_statement, include numbered statements I., II., III.)",
      "options": {
        "A": "string",
        "B": "string",
        "C": "string",
        "D": "string",
        "E": "string"
      },
      "answer": "A | B | C | D | E",
      "explanation": "concise 1-line explanation grounded in the raw text",
      "source_name": "exact source_name from input",
      "published_date": "exact published_date from input",
      "source_url": "exact source_url from input"
    }
  ]
}

Use empty arrays `[]` for any section that has no qualifying items today."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract an exam-ready daily digest JSON from raw RSS items via Gemini."
    )
    parser.add_argument(
        "--date",
        dest="target_date",
        help="Target edition date in YYYY-MM-DD (IST). Defaults to today in Asia/Kolkata.",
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


def build_empty_edition(target_date: str) -> dict[str, Any]:
    return {
        "edition_date": target_date,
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


def build_user_prompt(target_date: str, items: list[dict[str, Any]]) -> str:
    slim_items = [
        {
            "source_name": it.get("source_name"),
            "tier": it.get("tier"),
            "category": it.get("category"),
            "title": it.get("title"),
            "summary": it.get("summary"),
            "published_date": it.get("published_date"),
            "published_time_ist": it.get("published_time_ist"),
            "source_url": it.get("source_url"),
        }
        for it in items
    ]
    return (
        f"Edition Date (IST): {target_date}\n"
        f"Total Raw Items: {len(slim_items)}\n\n"
        "Extract the structured daily banking & regulatory exam digest from the raw JSON items below.\n"
        "Remember: return strictly valid JSON with exact source_name, published_date, and source_url copied verbatim from the input items.\n\n"
        f"RAW_ITEMS_JSON:\n{json.dumps(slim_items, ensure_ascii=False, indent=2)}"
    )


def call_gemini(target_date: str, items: list[dict[str, Any]], api_key: str) -> dict[str, Any]:
    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        temperature=0.1,
    )
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=build_user_prompt(target_date, items),
        config=config,
    )
    raw_text = response.text or ""
    if not raw_text.strip():
        raise ValueError("Gemini returned an empty response.")
    cleaned = strip_code_fences(raw_text)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from Gemini, got {type(parsed).__name__}.")
    return parsed


def verify_and_enforce_schema(
    digest: dict[str, Any],
    raw_items: list[dict[str, Any]],
    target_date: str,
) -> tuple[dict[str, Any], int]:
    """Verify every source_url exists in raw_items and enforce canonical schema/provenance."""
    raw_by_url: dict[str, dict[str, Any]] = {}
    for item in raw_items:
        url = item.get("source_url")
        if isinstance(url, str) and url.strip():
            raw_by_url[url.strip()] = item

    verified = build_empty_edition(target_date)
    dropped_count = 0

    for section in LIST_SECTIONS:
        entries = digest.get(section)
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
                print(
                    f"[WARN] Dropping non-object entry at {section}[{idx}].",
                    file=sys.stderr,
                )
                dropped_count += 1
                continue

            raw_url = entry.get("source_url")
            url = raw_url.strip() if isinstance(raw_url, str) else ""
            if not url or url not in raw_by_url:
                label = entry.get("headline") or entry.get("fact") or entry.get("question") or "<untitled>"
                print(
                    f"[WARN] Dropping ungrounded URL in {section}[{idx}]: "
                    f"source_url={raw_url!r} | item={str(label)[:80]!r}",
                    file=sys.stderr,
                )
                dropped_count += 1
                continue

            source_item = raw_by_url[url]
            canonical_entry = dict(entry)
            canonical_entry["source_url"] = url

            if canonical_entry.get("source_name") != source_item.get("source_name"):
                print(
                    f"[WARN] Correcting source_name in {section}[{idx}]: "
                    f"{canonical_entry.get('source_name')!r} -> {source_item.get('source_name')!r}",
                    file=sys.stderr,
                )
                canonical_entry["source_name"] = source_item.get("source_name")

            if canonical_entry.get("published_date") != source_item.get("published_date"):
                print(
                    f"[WARN] Correcting published_date in {section}[{idx}]: "
                    f"{canonical_entry.get('published_date')!r} -> {source_item.get('published_date')!r}",
                    file=sys.stderr,
                )
                canonical_entry["published_date"] = source_item.get("published_date")

            if section in NEWS_SECTIONS:
                canonical_entry.setdefault("key_facts", {
                    "amount_outlay": None,
                    "percentage_or_bps": None,
                    "effective_date": None,
                    "limit_or_threshold": None,
                    "committee_or_body": None,
                })
                canonical_entry.setdefault("static_link", None)
            elif section == "one_liners":
                canonical_entry.setdefault("static_link", None)

            kept.append(canonical_entry)

        verified[section] = kept

    return verified, dropped_count


def print_summary(digest: dict[str, Any], dropped_count: int, output_path: Path) -> None:
    print(f"\nEdition date: {digest['edition_date']}")
    print("-" * 52)
    for section in LIST_SECTIONS:
        print(f"  {section:<30}: {len(digest[section]):>4}")
    mcqs = digest["mcqs"]
    multi_stmt = sum(
        1
        for m in mcqs
        if str(m.get("question_type", "")).lower() == "multi_statement"
        or ("I." in str(m.get("question", "")) and "II." in str(m.get("question", "")))
    )
    print("-" * 52)
    print(f"  MCQs multi-statement (I/II/III) : {multi_stmt:>4} / {len(mcqs)}")
    print(f"  Ungrounded entries dropped      : {dropped_count:>4}")
    print(f"Saved digest to: {output_path}\n")


def save_digest(digest: dict[str, Any], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(digest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    target_date: str = args.target_date

    raw_path = DATA_DAILY_DIR / f"raw_{target_date}.json"
    output_path = DATA_DAILY_DIR / f"{target_date}.json"

    if not raw_path.exists():
        print(f"Error: raw input file not found: {raw_path}", file=sys.stderr)
        return 1

    raw_payload = json.loads(raw_path.read_text(encoding="utf-8"))
    raw_items: list[dict[str, Any]] = raw_payload.get("items") or []
    total_items = raw_payload.get("total_items", len(raw_items))

    if total_items == 0 or not raw_items:
        empty_edition = build_empty_edition(target_date)
        save_digest(empty_edition, output_path)
        print(f"total_items == 0 for {target_date}; wrote clean empty edition to {output_path}")
        return 0

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print(
            "Error: GEMINI_API_KEY environment variable is not set.",
            file=sys.stderr,
        )
        return 1

    try:
        raw_digest = call_gemini(target_date, raw_items, api_key)
    except Exception as exc:
        print(f"Error calling Gemini ({MODEL_NAME}): {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    verified_digest, dropped_count = verify_and_enforce_schema(raw_digest, raw_items, target_date)
    save_digest(verified_digest, output_path)
    print_summary(verified_digest, dropped_count, output_path)

    if len(verified_digest["mcqs"]) < 10:
        print(
            f"[INFO] Output contains {len(verified_digest['mcqs'])} MCQs (target was 10).",
            file=sys.stderr,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
