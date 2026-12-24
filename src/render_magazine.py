#!/usr/bin/env python3
"""Render a daily, weekly, or monthly FinExam digest JSON into a print-ready A4 HTML magazine."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytz
from jinja2 import Environment, FileSystemLoader, select_autoescape

IST = pytz.timezone("Asia/Kolkata")
REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "templates"
DATA_DIR = REPO_ROOT / "data"
OUTPUT_DIR = REPO_ROOT / "output"
TEMPLATE_NAME = "magazine_a4.html"

DEFAULT_TITLES = {
    "daily": "FinExam Daily — Current Affairs Digest",
    "weekly": "FinExam Weekly — Current Affairs Review",
    "monthly": "FinExam Monthly — Current Affairs Magazine",
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render structured FinExam digest JSON to a print-ready A4 HTML edition."
    )
    parser.add_argument(
        "--mode",
        choices=("daily", "weekly", "monthly"),
        default="daily",
        help="Edition mode to render: daily, weekly, or monthly.",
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


def resolve_period(mode: str, ref_date_str: str) -> tuple[str, str]:
    """Return (file_stem_id, default_period_label) matching rollup_digest.py."""
    ref_date = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
    if mode == "daily":
        return ref_date_str, ref_date.strftime("%A, %d %B %Y")
    if mode == "weekly":
        iso_year, iso_week, _ = ref_date.isocalendar()
        start_date = ref_date - timedelta(days=6)
        period_id = f"{iso_year}-W{iso_week:02d}"
        label = (
            f"Week {iso_week:02d}, {iso_year} "
            f"({start_date.strftime('%d %b %Y')} – {ref_date.strftime('%d %b %Y')})"
        )
        return period_id, label
    if mode == "monthly":
        if ref_date.day == 1:
            target_month_date = ref_date.replace(day=1) - timedelta(days=1)
        else:
            target_month_date = ref_date
        return target_month_date.strftime("%Y-%m"), target_month_date.strftime("%B %Y")
    raise ValueError(f"Unsupported mode: {mode}")


def render_edition(mode: str, target_date: str) -> Path:
    period_id, default_period_label = resolve_period(mode, target_date)
    input_path = DATA_DIR / mode / f"{period_id}.json"
    output_path = OUTPUT_DIR / mode / f"{period_id}.html"

    if not input_path.exists():
        raise FileNotFoundError(f"Digest input file not found: {input_path}")

    digest: dict[str, Any] = json.loads(input_path.read_text(encoding="utf-8"))
    edition_date = str(digest.get("edition_date") or period_id)
    edition_title = str(digest.get("edition_title") or DEFAULT_TITLES[mode])
    period_label = str(digest.get("period_label") or default_period_label)

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template(TEMPLATE_NAME)

    context: dict[str, Any] = {
        "mode": mode,
        "edition_title": edition_title,
        "edition_date": edition_date,
        "edition_date_display": period_label,
        "period_label": period_label,
        "executive_summary": digest.get("executive_summary"),
        "key_themes": digest.get("key_themes") or [],
        "source_days_count": digest.get("source_days_count"),
        "generated_at_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
        "rbi_and_regulators": digest.get("rbi_and_regulators") or [],
        "pib_and_schemes": digest.get("pib_and_schemes") or [],
        "banking_and_economy": digest.get("banking_and_economy") or [],
        "reports_indices_appointments": digest.get("reports_indices_appointments") or [],
        "one_liners": digest.get("one_liners") or [],
        "mcqs": digest.get("mcqs") or [],
    }

    html = template.render(**context)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding="utf-8")
    return output_path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        output_path = render_edition(args.mode, args.target_date)
    except Exception as exc:
        print(f"Error rendering {args.mode} edition for {args.target_date}: {exc}", file=sys.stderr)
        return 1

    print(f"Rendered {args.mode} A4 magazine for {args.target_date} -> {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
