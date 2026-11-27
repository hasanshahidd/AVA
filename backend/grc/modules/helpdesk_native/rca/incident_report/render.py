# Ported from Avacom (avacom/incident_report/render.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""A report version as one printable HTML page, laid out for A4: the browser's Print, Save as PDF, makes the PDF.
No script, no external resource; every text escaped. Until approved, the page says so and every printed page
carries a "NOT APPROVED" mark."""

from html import escape

from grc.modules.helpdesk_native.rca.incident_report.document import Block, Document, build

CSS = """
@page { size: A4; margin: 18mm 16mm 20mm; @bottom-left { content: "AVACOM incident report"; font: 8pt sans-serif;
  color: #6b7280; } @bottom-right { content: "Page " counter(page) " of " counter(pages); font: 8pt sans-serif;
  color: #6b7280; } }
* { box-sizing: border-box; }
html { background: #f3f4f6; }
body { margin: 0 auto; max-width: 210mm; background: #fff; color: #111827; padding: 16mm 14mm 20mm;
  font: 10.5pt/1.45 "Segoe UI", "Helvetica Neue", Arial, sans-serif; }
header { border-bottom: 2px solid #111827; padding-bottom: 10px; margin-bottom: 14px; }
.kicker { font-size: 8.5pt; letter-spacing: .08em; text-transform: uppercase; color: #4b5563; margin: 0 0 4px; }
h1 { font-size: 17pt; line-height: 1.25; margin: 0 0 4px; }
.subtitle { color: #374151; margin: 0; }
.banner { border: 1.5px solid #b45309; background: #fffbeb; color: #92400e; font-weight: 600; padding: 6px 10px;
  margin: 0 0 14px; border-radius: 4px; }
h2 { font-size: 12.5pt; margin: 20px 0 8px; padding-bottom: 3px; border-bottom: 1px solid #d1d5db;
  break-after: avoid; }
h3 { font-size: 10.5pt; margin: 12px 0 6px; break-after: avoid; }
p { margin: 0 0 7px; }
p.muted { color: #6b7280; font-size: 9pt; }
p.ai { color: #6d28d9; font-size: 9pt; font-weight: 600; }
p.warning { color: #b45309; font-weight: 600; }
table { width: 100%; border-collapse: collapse; margin: 0 0 8px; break-inside: auto; }
tr { break-inside: avoid; }
th, td { text-align: left; vertical-align: top; padding: 4px 6px; border: 1px solid #e5e7eb; }
th { background: #f9fafb; font-size: 9pt; font-weight: 600; }
td { overflow-wrap: anywhere; }
td.time { white-space: nowrap; overflow-wrap: normal; }
table.pairs { margin-bottom: 0; table-layout: fixed; }
table.pairs + table.pairs { margin-top: -1px; }
table.pairs th { width: 32%; background: #f9fafb; }
table.pairs td.missing { color: #9ca3af; font-style: italic; }
ul { margin: 0 0 8px; padding-left: 18px; }
li { margin-bottom: 3px; }
.signatures { display: flex; gap: 24px; margin-top: 18px; break-inside: avoid; }
.signatures div { flex: 1; border-top: 1px solid #111827; padding-top: 4px; font-size: 9pt; min-height: 24mm; }
footer { margin-top: 22px; padding-top: 8px; border-top: 1px solid #d1d5db; color: #6b7280; font-size: 8.5pt; }
body.unapproved::before { content: "NOT APPROVED"; position: fixed; top: 45%; left: 0; right: 0;
  text-align: center; font-size: 64pt; font-weight: 800; color: rgba(180, 83, 9, .08); transform: rotate(-30deg);
  pointer-events: none; }
@media print { html { background: #fff; } body { max-width: none; padding: 0; } }
"""
# no script, nothing fetched: the page is only what it shows
CONTENT_SECURITY_POLICY = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"


def _block(block: Block) -> str:
    if block.kind == "heading":
        return f"<h{block.level}>{escape(block.text)}</h{block.level}>"
    if block.kind == "para":
        tone = f' class="{block.tone}"' if block.tone else ""
        return f"<p{tone}>{escape(block.text)}</p>"
    if block.kind == "pairs":
        cell = ' class="missing"' if block.tone == "missing" else ""
        rows = "".join(f"<tr><th>{escape(label)}</th><td{cell}>{escape(value)}</td></tr>" for label, value in block.rows)
        return f'<table class="pairs">{rows}</table>'
    if block.kind == "table":
        head = "".join(f"<th>{escape(h)}</th>" for h in block.headers)
        first = '<td class="time">' if block.timed else "<td>"
        body = "".join("<tr>" + "".join((first if number == 0 else "<td>") + f"{escape(c)}</td>"
                                        for number, c in enumerate(row)) + "</tr>" for row in block.rows)
        return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    if block.kind == "bullets":
        return "<ul>" + "".join(f"<li>{escape(item)}</li>" for item in block.rows) + "</ul>"
    if block.kind == "signatures":
        return '<div class="signatures">' + "".join(
            f"<div>{escape(role)}<br><strong>{escape(name)}</strong><br>Signature and date</div>"
            for role, name in block.rows) + "</div>"
    return ""


def html_page(document: Document) -> str:
    banner = f'<p class="banner" role="note">{escape(document.banner)}</p>' if document.banner else ""
    body = "\n".join(_block(block) for block in document.blocks)
    marked = ' class="unapproved"' if document.banner else ""
    return (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{escape(document.title)}</title><style>{CSS}</style></head>"
        f"<body{marked}>"
        f"<header><p class=\"kicker\">Incident report</p><h1>{escape(document.title)}</h1>"
        f"<p class=\"subtitle\">{escape(document.subtitle)}</p></header>{banner}\n{body}\n"
        f"<footer>{escape(document.footer)}</footer></body></html>\n"
    )


def render_html(report) -> str:
    return html_page(build(report))
