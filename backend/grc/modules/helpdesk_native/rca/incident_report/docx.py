# Ported from Avacom (avacom/incident_report/docx.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""A report version as a Word file (.docx), written with the standard library: a few XML parts in a zip, so the
API bundle gains no dependency. Headings, tables and lists use Word's own styles; the bank can edit the file to
fit a form its regulator prescribes."""

import io
import re
import zipfile
from xml.sax.saxutils import escape

from grc.modules.helpdesk_native.rca.incident_report.document import Block, Document, build

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
TEXT_WIDTH = 9746  # twips between A4 margins of 0.75 in
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_TONES = {"muted": '<w:color w:val="6B7280"/><w:sz w:val="18"/>', "ai": '<w:b/><w:color w:val="6D28D9"/><w:sz w:val="18"/>',
          "warning": '<w:b/><w:color w:val="B45309"/>', "banner": '<w:b/><w:color w:val="92400E"/>',
          "missing": '<w:i/><w:color w:val="9CA3AF"/>', "bold": "<w:b/>"}

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>"""

PACKAGE_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>"""

DOCUMENT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""


def _style(style_id: str, name: str, size: int, bold: bool = True, before: int = 240, after: int = 80,
           based: str = "Normal") -> str:
    return (f'<w:style w:type="paragraph" w:styleId="{style_id}"><w:name w:val="{name}"/><w:basedOn w:val="{based}"/>'
            f'<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:before="{before}" '
            f'w:after="{after}"/></w:pPr><w:rPr>{"<w:b/>" if bold else ""}<w:sz w:val="{size}"/></w:rPr></w:style>')


STYLES = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{W}">'
          '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
          '<w:sz w:val="21"/><w:lang w:val="en-GB"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
          '<w:spacing w:after="100" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
          '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
          + _style("Title", "Title", 34, before=0, after=60)
          + _style("Heading1", "heading 1", 28)
          + _style("Heading2", "heading 2", 25, before=320)
          + _style("Heading3", "heading 3", 22, before=200, after=60)
          + '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>'
          + "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="D1D5DB"/>'
                    for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
          + '</w:tblBorders><w:tblCellMar><w:top w:w="40" w:type="dxa"/><w:left w:w="90" w:type="dxa"/>'
          '<w:bottom w:w="40" w:type="dxa"/><w:right w:w="90" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
          '</w:styles>')


def _t(text: str) -> str:
    return escape(_INVALID_XML.sub("", str(text)))


def _run(text: str, tone: str = "") -> str:
    props = f"<w:rPr>{_TONES[tone]}</w:rPr>" if tone in _TONES else ""
    return f'<w:r>{props}<w:t xml:space="preserve">{_t(text)}</w:t></w:r>'


def _para(text: str, style: str = "", tone: str = "", indent: int = 0) -> str:
    props = (f'<w:pStyle w:val="{style}"/>' if style else "") + (f'<w:ind w:left="{indent}" w:hanging="220"/>'
                                                                   if indent else "")
    return f"<w:p>{f'<w:pPr>{props}</w:pPr>' if props else ''}{_run(text, tone)}</w:p>"


def _cell(text: str, width: int, header: bool = False, tone: str = "") -> str:
    shade = '<w:shd w:val="clear" w:color="auto" w:fill="F3F4F6"/>' if header else ""
    lines = str(text).split("\n") or [""]
    body = "".join(_para(line, tone="bold" if header else tone) for line in lines)
    return f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>{body}</w:tc>'


def _table(rows: list[list[str]], widths: list[int], header_row: bool, header_col: bool, tone: str = "") -> str:
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
    body = ""
    for number, row in enumerate(rows):
        cells = "".join(_cell(value, widths[i], header=(header_row and number == 0) or (header_col and i == 0),
                              tone=tone if i > 0 else "") for i, value in enumerate(row))
        repeat = "<w:trPr><w:tblHeader/><w:cantSplit/></w:trPr>" if header_row and number == 0 else \
            "<w:trPr><w:cantSplit/></w:trPr>"
        body += f"<w:tr>{repeat}{cells}</w:tr>"
    return (f'<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="{sum(widths)}" w:type="dxa"/>'
            f'<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>{grid}</w:tblGrid>{body}</w:tbl>'
            + _para(""))


def _widths(columns: int) -> list[int]:
    if columns == 1:
        return [TEXT_WIDTH]
    first = 500 if columns > 3 else TEXT_WIDTH // columns  # a number column
    rest = (TEXT_WIDTH - first) // (columns - 1)
    return [first] + [rest] * (columns - 1)


def _block(block: Block) -> str:
    if block.kind == "heading":
        return _para(block.text, f"Heading{min(block.level, 3)}")
    if block.kind == "para":
        return _para(block.text, tone=block.tone)
    if block.kind == "pairs":
        return _table([[label, value] for label, value in block.rows], [3100, TEXT_WIDTH - 3100], False, True,
                      block.tone)
    if block.kind == "table":
        return _table([block.headers, *block.rows], _widths(len(block.headers)), True, False)
    if block.kind == "bullets":
        return "".join(_para(f"• {item}", indent=360) for item in block.rows)
    if block.kind == "signatures":
        half = TEXT_WIDTH // 2
        return _table([[role for role, _ in block.rows], [name or " " for _, name in block.rows],
                       ["\n\nSignature and date" for _ in block.rows]], [half, half], True, False)
    return ""


def _core(title: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties '
            'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>' + _t(title) + "</dc:title>"
            "<dc:creator>AVACOM</dc:creator></cp:coreProperties>")


def docx_bytes(document: Document) -> bytes:
    parts = [_para("INCIDENT REPORT", tone="muted"), _para(document.title, "Title"), _para(document.subtitle)]
    if document.banner:
        parts.append(_para(document.banner, tone="banner"))
    parts += [_block(block) for block in document.blocks]
    parts.append(_para(document.footer, tone="muted"))
    body = "".join(parts) + ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1080" '
                             'w:bottom="1134" w:left="1080" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>')
    xml = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W}"><w:body>{body}'
           "</w:body></w:document>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES)
        archive.writestr("_rels/.rels", PACKAGE_RELS)
        archive.writestr("word/_rels/document.xml.rels", DOCUMENT_RELS)
        archive.writestr("word/document.xml", xml)
        archive.writestr("word/styles.xml", STYLES)
        archive.writestr("docProps/core.xml", _core(document.title))
    return out.getvalue()


def render_docx(report) -> bytes:
    return docx_bytes(build(report))
