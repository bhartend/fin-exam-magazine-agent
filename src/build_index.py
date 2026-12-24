#!/usr/bin/env python3
"""Scan output/{daily,weekly,monthly}/*.html and generate dark-themed output/index.html."""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "output"
DATA_DIR = REPO_ROOT / "data"
INDEX_PATH = OUTPUT_DIR / "index.html"

IST_OFFSET = timezone(timedelta(hours=5, minutes=30), name="IST")

DAILY_STEM_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})$")
WEEKLY_STEM_RE = re.compile(r"^(\d{4})-W(\d{2})$")
MONTHLY_STEM_RE = re.compile(r"^(\d{4}-\d{2})$")

SECTIONS = (
    {
        "key": "daily",
        "title": "Daily Editions",
        "subtitle": "Daily banking, regulatory & economy digests (A4 print-ready)",
        "empty": "No daily editions published yet.",
        "accent": "accent-daily",
    },
    {
        "key": "weekly",
        "title": "Weekly Revisions",
        "subtitle": "7-day consolidated roll-ups with 25 fresh revision MCQs",
        "empty": "No weekly revisions published yet.",
        "accent": "accent-weekly",
    },
    {
        "key": "monthly",
        "title": "Monthly Master Editions",
        "subtitle": "Full-month master magazines with 50 fresh revision MCQs",
        "empty": "No monthly master editions published yet.",
        "accent": "accent-monthly",
    },
)


def format_edition_label(mode: str, stem: str) -> str:
    try:
        if mode == "daily" and DAILY_STEM_RE.match(stem):
            return datetime.strptime(stem, "%Y-%m-%d").strftime("%a, %d %b %Y")
        if mode == "weekly":
            m = WEEKLY_STEM_RE.match(stem)
            if m:
                return f"ISO Week {m.group(2)}, {m.group(1)}"
        if mode == "monthly" and MONTHLY_STEM_RE.match(stem):
            return datetime.strptime(f"{stem}-01", "%Y-%m-%d").strftime("%B %Y")
    except ValueError:
        pass
    return stem


def load_edition_meta(mode: str, stem: str) -> dict[str, Any]:
    """Read optional counts/label from matching data/<mode>/<stem>.json if present."""
    meta: dict[str, Any] = {
        "label": format_edition_label(mode, stem),
        "news_count": None,
        "mcq_count": None,
        "oneliner_count": None,
    }
    json_path = DATA_DIR / mode / f"{stem}.json"
    if not json_path.exists():
        return meta

    try:
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return meta
    except Exception:
        return meta

    period_label = payload.get("period_label")
    if isinstance(period_label, str) and period_label.strip():
        meta["label"] = period_label.strip()

    news_count = sum(
        len(payload.get(k) or [])
        for k in (
            "rbi_and_regulators",
            "pib_and_schemes",
            "banking_and_economy",
            "reports_indices_appointments",
        )
    )
    meta["news_count"] = news_count
    meta["oneliner_count"] = len(payload.get("one_liners") or [])
    meta["mcq_count"] = len(payload.get("mcqs") or [])
    return meta


def scan_editions(mode: str) -> list[dict[str, Any]]:
    folder = OUTPUT_DIR / mode
    if not folder.exists():
        return []

    files = sorted(
        (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".html"),
        key=lambda p: p.stem,
        reverse=True,
    )

    editions: list[dict[str, Any]] = []
    for path in files:
        stem = path.stem
        meta = load_edition_meta(mode, stem)
        editions.append(
            {
                "mode": mode,
                "id": stem,
                "href": f"{mode}/{path.name}",
                "label": meta["label"],
                "news_count": meta["news_count"],
                "oneliner_count": meta["oneliner_count"],
                "mcq_count": meta["mcq_count"],
            }
        )
    return editions


def render_edition_card(ed: dict[str, Any], is_latest: bool = False) -> str:
    ed_id = html.escape(ed["id"])
    href = html.escape(ed["href"])
    label = html.escape(ed["label"])
    badge_html = '<span class="pill-latest">LATEST</span>' if is_latest else ""

    meta_parts: list[str] = []
    if ed["news_count"] is not None:
        n = ed["news_count"]
        meta_parts.append(f"{n} brief{'' if n == 1 else 's'}")
    if ed["oneliner_count"] is not None and ed["oneliner_count"] > 0:
        o = ed["oneliner_count"]
        meta_parts.append(f"{o} one-liner{'' if o == 1 else 's'}")
    if ed["mcq_count"] is not None:
        m = ed["mcq_count"]
        meta_parts.append(f"{m} MCQ{'' if m == 1 else 's'}")

    stats_html = (
        f'<div class="card-stats">{" &middot; ".join(html.escape(p) for p in meta_parts)}</div>'
        if meta_parts
        else '<div class="card-stats">A4 Print-Ready HTML</div>'
    )

    return (
        f'<a class="edition-card" href="{href}">'
        f'  <div class="card-top">'
        f'    <span class="edition-id">{ed_id}</span>'
        f'    {badge_html}'
        f'  </div>'
        f'  <div class="edition-label">{label}</div>'
        f'  <div class="card-bottom">'
        f'    {stats_html}'
        f'    <span class="card-cta">Open &amp; Print &#8599;</span>'
        f'  </div>'
        f'</a>'
    )


def build_html(by_mode: dict[str, list[dict[str, Any]]]) -> str:
    now_ist = datetime.now(IST_OFFSET).strftime("%Y-%m-%d %H:%M IST")
    daily_list = by_mode["daily"]
    weekly_list = by_mode["weekly"]
    monthly_list = by_mode["monthly"]
    total_count = len(daily_list) + len(weekly_list) + len(monthly_list)

    latest_link_html = ""
    if daily_list:
        latest = daily_list[0]
        latest_link_html = (
            f'<a class="latest-btn" href="{html.escape(latest["href"])}">'
            f'Latest Daily: <span class="mono">{html.escape(latest["id"])}</span> &#8599;'
            f'</a>'
        )

    sections_html: list[str] = []
    for sec in SECTIONS:
        mode = sec["key"]
        items = by_mode[mode]
        count = len(items)
        if items:
            cards = "\n        ".join(
                render_edition_card(ed, is_latest=(idx == 0))
                for idx, ed in enumerate(items)
            )
            body = f'<div class="card-grid">\n        {cards}\n      </div>'
        else:
            body = f'<div class="empty-state">{html.escape(sec["empty"])}</div>'

        sections_html.append(
            f'<section class="archive-section {sec["accent"]}" id="{mode}">'
            f'  <div class="section-head">'
            f'    <div>'
            f'      <h2 class="section-title">{html.escape(sec["title"])}</h2>'
            f'      <p class="section-sub">{html.escape(sec["subtitle"])}</p>'
            f'    </div>'
            f'    <span class="section-count mono">{count:02d}</span>'
            f'  </div>'
            f'  {body}'
            f'</section>'
        )

    rendered_sections = "\n\n    ".join(sections_html)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>FinExam Digest Archive — Daily, Weekly &amp; Monthly Editions</title>
  <style>
    :root {{
      --bg: #07090e;
      --surface: #0f131b;
      --surface-hover: #151b26;
      --border: #1e2636;
      --border-strong: #2d384f;
      --text: #eef2f8;
      --text-muted: #8b9bb4;
      --text-dim: #64748b;
      --amber: #f5b942;
      --amber-soft: rgba(245, 185, 66, 0.12);
      --teal: #2dd4bf;
      --teal-soft: rgba(45, 212, 191, 0.12);
      --indigo: #818cf8;
      --indigo-soft: rgba(129, 140, 248, 0.12);
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
      --sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    }}

    * {{
      box-sizing: border-box;
    }}

    html {{
      color-scheme: dark;
    }}

    body {{
      margin: 0;
      padding: 0;
      background:
        radial-gradient(900px 420px at 85% -10%, rgba(245, 185, 66, 0.08), transparent 60%),
        radial-gradient(700px 380px at 10% 0%, rgba(45, 212, 191, 0.07), transparent 55%),
        var(--bg);
      color: var(--text);
      font-family: var(--sans);
      line-height: 1.5;
      min-height: 100vh;
    }}

    .mono {{
      font-family: var(--mono);
      font-variant-numeric: tabular-nums;
    }}

    .container {{
      max-width: 1080px;
      margin: 0 auto;
      padding: 40px 20px 56px;
    }}

    /* Header */
    .hero {{
      display: flex;
      justify-content: space-between;
      align-items: flex-end;
      flex-wrap: wrap;
      gap: 20px;
      padding-bottom: 24px;
      border-bottom: 1px solid var(--border);
      margin-bottom: 24px;
    }}

    .kicker {{
      display: inline-block;
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.1em;
      text-transform: uppercase;
      color: var(--amber);
      background: var(--amber-soft);
      border: 1px solid rgba(245, 185, 66, 0.28);
      padding: 3px 9px;
      border-radius: 999px;
      margin-bottom: 12px;
    }}

    .title {{
      margin: 0;
      font-size: clamp(26px, 4vw, 36px);
      font-weight: 700;
      letter-spacing: -0.025em;
      line-height: 1.15;
    }}

    .subtitle {{
      margin: 8px 0 0;
      font-size: 14px;
      color: var(--text-muted);
      max-width: 600px;
    }}

    .latest-btn {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      text-decoration: none;
      color: #090b10;
      background: var(--amber);
      font-size: 13px;
      font-weight: 650;
      padding: 9px 15px;
      border-radius: 8px;
      white-space: nowrap;
      transition: transform 0.14s ease, filter 0.14s ease;
    }}

    .latest-btn:hover {{
      filter: brightness(1.06);
      transform: translateY(-1px);
    }}

    /* Stats Strip */
    .stats-bar {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 12px;
      margin-bottom: 36px;
    }}

    .stat-tile {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
      text-decoration: none;
      color: inherit;
      transition: border-color 0.14s ease;
    }}

    .stat-tile:hover {{
      border-color: var(--border-strong);
    }}

    .stat-value {{
      display: block;
      font-family: var(--mono);
      font-variant-numeric: tabular-nums;
      font-size: 26px;
      font-weight: 700;
      line-height: 1.15;
      color: var(--text);
    }}

    .stat-label {{
      display: block;
      margin-top: 4px;
      font-size: 11px;
      font-family: var(--mono);
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--text-muted);
    }}

    /* Sections */
    .archive-section {{
      margin-bottom: 38px;
    }}

    .section-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      padding-bottom: 12px;
      margin-bottom: 14px;
      border-bottom: 1px solid var(--border);
    }}

    .section-title {{
      margin: 0;
      font-size: 19px;
      font-weight: 650;
      letter-spacing: -0.015em;
    }}

    .section-sub {{
      margin: 2px 0 0;
      font-size: 13px;
      color: var(--text-muted);
    }}

    .section-count {{
      font-size: 12px;
      font-weight: 700;
      padding: 4px 10px;
      border-radius: 999px;
      border: 1px solid var(--border-strong);
      background: var(--surface);
      color: var(--text);
    }}

    .accent-daily .section-count {{
      color: var(--amber);
      border-color: rgba(245, 185, 66, 0.35);
      background: var(--amber-soft);
    }}

    .accent-weekly .section-count {{
      color: var(--teal);
      border-color: rgba(45, 212, 191, 0.35);
      background: var(--teal-soft);
    }}

    .accent-monthly .section-count {{
      color: var(--indigo);
      border-color: rgba(129, 140, 248, 0.35);
      background: var(--indigo-soft);
    }}

    /* Card Grid */
    .card-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
      gap: 12px;
    }}

    .edition-card {{
      display: flex;
      flex-direction: column;
      gap: 8px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 15px 16px;
      text-decoration: none;
      color: inherit;
      transition: background 0.14s ease, border-color 0.14s ease, transform 0.14s ease;
    }}

    .edition-card:hover {{
      background: var(--surface-hover);
      border-color: var(--border-strong);
      transform: translateY(-2px);
    }}

    .accent-daily .edition-card:hover {{
      border-color: rgba(245, 185, 66, 0.55);
    }}

    .accent-weekly .edition-card:hover {{
      border-color: rgba(45, 212, 191, 0.55);
    }}

    .accent-monthly .edition-card:hover {{
      border-color: rgba(129, 140, 248, 0.55);
    }}

    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }}

    .edition-id {{
      font-family: var(--mono);
      font-variant-numeric: tabular-nums;
      font-size: 15px;
      font-weight: 700;
      color: var(--text);
      letter-spacing: 0.01em;
    }}

    .pill-latest {{
      font-family: var(--mono);
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.08em;
      padding: 2px 7px;
      border-radius: 999px;
      background: var(--amber-soft);
      color: var(--amber);
      border: 1px solid rgba(245, 185, 66, 0.35);
    }}

    .accent-weekly .pill-latest {{
      background: var(--teal-soft);
      color: var(--teal);
      border-color: rgba(45, 212, 191, 0.35);
    }}

    .accent-monthly .pill-latest {{
      background: var(--indigo-soft);
      color: var(--indigo);
      border-color: rgba(129, 140, 248, 0.35);
    }}

    .edition-label {{
      font-size: 13px;
      color: var(--text-muted);
    }}

    .card-bottom {{
      margin-top: auto;
      padding-top: 10px;
      border-top: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      font-size: 11.5px;
      font-family: var(--mono);
      font-variant-numeric: tabular-nums;
    }}

    .card-stats {{
      color: var(--text-dim);
    }}

    .card-cta {{
      color: var(--text);
      font-weight: 600;
      white-space: nowrap;
    }}

    .empty-state {{
      background: var(--surface);
      border: 1px dashed var(--border-strong);
      border-radius: 10px;
      padding: 20px 18px;
      font-size: 13px;
      font-family: var(--mono);
      color: var(--text-dim);
    }}

    /* Footer */
    .footer {{
      margin-top: 44px;
      padding-top: 18px;
      border-top: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 10px;
      font-size: 12px;
      font-family: var(--mono);
      font-variant-numeric: tabular-nums;
      color: var(--text-dim);
    }}

    @media (max-width: 680px) {{
      .container {{
        padding: 26px 14px 40px;
      }}
      .stats-bar {{
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }}
    }}
  </style>
</head>
<body>
  <main class="container">
    <header class="hero">
      <div>
        <span class="kicker">RBI Grade A &amp; B &bull; SBI PO &bull; NABARD &bull; SEBI</span>
        <h1 class="title">FinExam Digest Archive</h1>
        <p class="subtitle">
          Read and print every zero-hallucination Daily, Weekly, and Monthly A4 current affairs edition from one index.
        </p>
      </div>
      {latest_link_html}
    </header>

    <nav class="stats-bar" aria-label="Archive counts">
      <a class="stat-tile" href="#daily">
        <span class="stat-value">{len(daily_list)}</span>
        <span class="stat-label">Daily Editions</span>
      </a>
      <a class="stat-tile" href="#weekly">
        <span class="stat-value">{len(weekly_list)}</span>
        <span class="stat-label">Weekly Revisions</span>
      </a>
      <a class="stat-tile" href="#monthly">
        <span class="stat-value">{len(monthly_list)}</span>
        <span class="stat-label">Monthly Editions</span>
      </a>
      <div class="stat-tile">
        <span class="stat-value">{total_count}</span>
        <span class="stat-label">Total Published</span>
      </div>
    </nav>

    {rendered_sections}

    <footer class="footer">
      <span>fin-exam-magazine-agent &bull; Print-ready A4 archive</span>
      <span>Index updated: {html.escape(now_ist)}</span>
    </footer>
  </main>
</body>
</html>
"""


def main() -> int:
    by_mode = {sec["key"]: scan_editions(sec["key"]) for sec in SECTIONS}
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(build_html(by_mode), encoding="utf-8")

    print(
        "Generated archive index:"
        f" daily={len(by_mode['daily'])},"
        f" weekly={len(by_mode['weekly'])},"
        f" monthly={len(by_mode['monthly'])}"
        f" -> {INDEX_PATH}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
