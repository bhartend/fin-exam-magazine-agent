#!/usr/bin/env python3
"""Render a daily FinExam digest JSON into a print-ready A4 HTML magazine."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render structured FinExam digest JSON to a print-ready A4 HTML edition."
    )
    parser.add_argument(
        "--mode",
        choices=("daily",),
        default="daily",
        help="Edition mode to render (currently supports: daily).",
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


def format_display_date(date_str: str) -> str:
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return dt.strftime("%A, %d %B %Y")
    except ValueError:
        return date_str


def render_edition(mode: str, target_date: str) -> Path:
    input_path = DATA_DIR / mode / f"{target_date}.json"
    output_path = OUTPUT_DIR / mode / f"{target_date}.html"

    if not input_path.exists():
        raise FileNotFoundError(f"Digest input file not found: {input_path}")

    digest: dict[str, Any] = json.loads(input_path.read_text(encoding="utf-8"))
    edition_date = str(digest.get("edition_date") or target_date)

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template(TEMPLATE_NAME)

    context: dict[str, Any] = {
        "edition_date": edition_date,
        "edition_date_display": format_display_date(edition_date),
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
