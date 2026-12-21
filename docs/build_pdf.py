"""
Render the docs/*.md files to PDF (tables styled, Mermaid diagrams drawn) with headless Chrome or Edge.

    .venv\\Scripts\\python.exe docs\\build_pdf.py

Output: docs/pdf/<NAME>.pdf. Mermaid is loaded from the jsDelivr CDN, so this needs internet.
"""

from __future__ import annotations

import html
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import markdown

DOCS = Path(__file__).resolve().parent
OUT = DOCS / "pdf"
FILES = ["PRESENTATION_NOTES.md", "DEMO_SCRIPT.md"]
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "google-chrome", "chromium", "msedge",
]
MERMAID_JS = "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"

CSS = """
@page { size: A4; margin: 16mm 14mm 18mm 14mm;
        @bottom-center { content: counter(page) " / " counter(pages); font: 9pt 'Segoe UI', sans-serif; color: #888; } }
* { box-sizing: border-box; }
body { font: 10.5pt/1.5 'Segoe UI', Roboto, Arial, sans-serif; color: #1f2430; margin: 0; }
h1 { font-size: 22pt; color: #0b3d91; border-bottom: 3px solid #0b3d91; padding-bottom: 6px; margin: 0 0 14px; }
h2 { font-size: 15pt; color: #0b3d91; margin: 26px 0 10px; padding: 6px 10px; background: #eef3fb;
     border-left: 5px solid #0b3d91; page-break-after: avoid; }
h3 { font-size: 12pt; color: #183b6b; margin: 18px 0 8px; page-break-after: avoid; }
p, li { margin: 4px 0; }
ul, ol { padding-left: 22px; }
hr { border: 0; border-top: 1px solid #d5dbe5; margin: 18px 0; }
strong { color: #0f1b33; }
code { font: 9pt Consolas, 'Courier New', monospace; background: #f2f4f8; padding: 1px 4px; border-radius: 3px; }
pre { background: #f6f8fb; border: 1px solid #dfe4ec; border-radius: 6px; padding: 10px 12px;
      white-space: pre-wrap; word-break: break-word; page-break-inside: avoid; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; margin: 10px 0 14px; font-size: 9.5pt; page-break-inside: auto; }
thead { display: table-header-group; }
tr { page-break-inside: avoid; }
th { background: #0b3d91; color: #fff; text-align: left; padding: 6px 8px; font-weight: 600; }
td { border: 1px solid #d5dbe5; padding: 5px 8px; vertical-align: top; }
tbody tr:nth-child(even) td { background: #f7f9fc; }
.diagram { border: 1px solid #dfe4ec; border-radius: 8px; padding: 10px; margin: 12px 0 16px; background: #fff;
           text-align: center; page-break-inside: avoid; }
.diagram svg { max-width: 100%; max-height: 215mm; height: auto; }
.meta { color: #667; font-size: 9pt; margin-bottom: 14px; }
"""

PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{title}</title><style>{css}</style></head>
<body>
<div class="meta">Secure multi-agent support assistant · {name}</div>
{body}
<script src="{mermaid}"></script>
<script>
  mermaid.initialize({{ startOnLoad: false, theme: "default", securityLevel: "loose",
                        flowchart: {{ htmlLabels: true, useMaxWidth: true }},
                        sequence: {{ useMaxWidth: true }} }});
  mermaid.run({{ querySelector: ".mermaid" }}).then(() => document.title += " [rendered]");
</script>
</body></html>"""

FENCE = re.compile(r"```mermaid\n(.*?)```", re.S)


def to_html(md_path: Path) -> str:
    text = md_path.read_text(encoding="utf-8")
    diagrams: list[str] = []

    def stash(m: re.Match) -> str:
        diagrams.append(m.group(1))
        return f"\n\nMERMAIDPLACEHOLDER{len(diagrams) - 1}\n\n"

    text = FENCE.sub(stash, text)
    body = markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists"])
    for i, src in enumerate(diagrams):
        block = f'<div class="diagram"><pre class="mermaid">{html.escape(src)}</pre></div>'
        body = body.replace(f"<p>MERMAIDPLACEHOLDER{i}</p>", block)
    title = next((line[2:] for line in text.splitlines() if line.startswith("# ")), md_path.stem)
    return PAGE.format(title=html.escape(title), css=CSS, body=body, name=md_path.stem, mermaid=MERMAID_JS)


def browser() -> str:
    for b in BROWSERS:
        if Path(b).exists() or shutil.which(b):
            return b
    sys.exit("No Chrome or Edge found.")


def main() -> None:
    OUT.mkdir(exist_ok=True)
    exe = browser()
    with tempfile.TemporaryDirectory() as tmp:
        for name in FILES:
            src = DOCS / name
            page = Path(tmp) / (src.stem + ".html")
            page.write_text(to_html(src), encoding="utf-8")
            pdf = OUT / (src.stem + ".pdf")
            subprocess.run([exe, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                            f"--user-data-dir={Path(tmp) / 'profile'}",
                            "--virtual-time-budget=20000", "--run-all-compositor-stages-before-draw",
                            f"--print-to-pdf={pdf}", page.as_uri()],
                           check=True, capture_output=True, timeout=180)
            print(f"{pdf.relative_to(DOCS.parent)}  {pdf.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
