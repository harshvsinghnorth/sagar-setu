"""Markdown → PDF, printed by the Microsoft Edge that ships with Windows.

No paid tool, no LaTeX, no Word: Edge is driven headless through Playwright and asked to
print, so the result is a real PDF with selectable text and page numbers.

    uv run --with playwright --with markdown python scripts/md_to_pdf.py docs/VIVA_WALKTHROUGH.md

Writes alongside the input unless --out is given. Tables, fenced code and headings are
styled for paper: A4, serif body, page breaks kept out of the middle of a table row.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import markdown
from playwright.sync_api import sync_playwright

CSS = """
@page { size: A4; margin: 18mm 16mm 20mm 16mm; }
* { box-sizing: border-box; }
body {
  font: 10.5pt/1.55 "Georgia", "Cambria", serif;
  color: #16150f; margin: 0;
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
h1, h2, h3, h4 { font-family: "Segoe UI Semibold", "Segoe UI", Arial, sans-serif; color: #0f1f3d; }
h1 { font-size: 21pt; line-height: 1.2; margin: 0 0 2mm; letter-spacing: -0.2pt; }
h1 + p em, h1 + p { color: #4a4740; }
h2 {
  font-size: 14pt; margin: 9mm 0 3mm; padding-bottom: 1.6mm;
  border-bottom: 0.6pt solid #c9c4b4; break-after: avoid; page-break-after: avoid;
}
h3 { font-size: 11.5pt; margin: 6mm 0 2mm; break-after: avoid; page-break-after: avoid; }
h4 { font-size: 10.5pt; margin: 4mm 0 1.5mm; }
p, ul, ol { margin: 0 0 2.6mm; }
ul, ol { padding-left: 6mm; }
li { margin-bottom: 1.1mm; }
li > p { margin: 0; }
strong { color: #0a0a06; }
em { color: #3c3932; }
a { color: #14487a; text-decoration: none; }
code {
  font: 9pt/1.4 "Cascadia Mono", "Consolas", monospace;
  background: #f1efe7; border: 0.5pt solid #ddd9cb; border-radius: 2pt;
  padding: 0.3mm 1.1mm; color: #23303f;
}
pre {
  background: #f7f6f0; border: 0.6pt solid #d9d5c6; border-left: 2.2pt solid #0f1f3d;
  border-radius: 2pt; padding: 3mm 3.4mm; margin: 0 0 3.4mm;
  break-inside: avoid; page-break-inside: avoid; overflow: hidden;
}
pre code {
  background: none; border: 0; padding: 0; font-size: 7.4pt; line-height: 1.45;
  white-space: pre-wrap; word-break: break-word; color: #1d2a36;
}
table {
  border-collapse: collapse; width: 100%; margin: 0 0 4mm;
  font-family: "Segoe UI", Arial, sans-serif; font-size: 8.6pt; line-height: 1.38;
}
thead { display: table-header-group; }
th, td { border: 0.5pt solid #cdc8b8; padding: 1.5mm 2mm; text-align: left; vertical-align: top; }
th { background: #eceade; color: #0f1f3d; font-weight: 600; }
tbody tr:nth-child(even) td { background: #f8f7f2; }
tr { break-inside: avoid; page-break-inside: avoid; }
td code, th code { font-size: 8pt; padding: 0 0.6mm; }
blockquote {
  margin: 0 0 3.4mm; padding: 2.4mm 3.4mm; background: #f4f6fa;
  border-left: 2.2pt solid #14487a; color: #1d2a36;
  break-inside: avoid; page-break-inside: avoid;
}
blockquote p { margin: 0; }
hr { border: 0; border-top: 0.6pt solid #d9d5c6; margin: 7mm 0 6mm; }
h2, h3 { break-before: auto; }
"""

HEADER = (
    '<div style="font:7.5pt \'Segoe UI\',Arial,sans-serif;color:#8a857a;width:100%;'
    'padding:0 16mm;display:flex;justify-content:space-between;">'
    "<span>{title}</span><span>Sagar Setu</span></div>"
)
FOOTER = (
    '<div style="font:7.5pt \'Segoe UI\',Arial,sans-serif;color:#8a857a;width:100%;'
    'padding:0 16mm;text-align:center;">'
    '<span class="pageNumber"></span> / <span class="totalPages"></span></div>'
)


def build_html(md_text: str, title: str) -> str:
    body = markdown.markdown(
        md_text,
        extensions=["tables", "fenced_code", "sane_lists", "attr_list", "md_in_html"],
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{title}</title><style>{CSS}</style></head>"
        f"<body>{body}</body></html>"
    )


def first_heading(md_text: str, fallback: str) -> str:
    m = re.search(r"^#\s+(.+)$", md_text, re.MULTILINE)
    return m.group(1).strip() if m else fallback


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path, help="the markdown file")
    ap.add_argument("--out", type=Path, default=None, help="output PDF (default: alongside)")
    args = ap.parse_args()

    src: Path = args.source.resolve()
    out: Path = (args.out or src.with_suffix(".pdf")).resolve()
    md_text = src.read_text(encoding="utf-8")
    title = first_heading(md_text, src.stem)
    html = build_html(md_text, title)

    # Written next to the PDF so relative links in the markdown still resolve.
    tmp = out.with_suffix(".print.html")
    tmp.write_text(html, encoding="utf-8")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.goto(tmp.as_uri(), wait_until="load")
            page.pdf(
                path=str(out),
                format="A4",
                print_background=True,
                display_header_footer=True,
                header_template=HEADER.format(title=title),
                footer_template=FOOTER,
                margin={"top": "18mm", "bottom": "20mm", "left": "0", "right": "0"},
            )
            browser.close()
    finally:
        tmp.unlink(missing_ok=True)
    print(f"wrote {out}  ({out.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
