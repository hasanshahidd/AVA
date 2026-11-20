"""One look for every spreadsheet Ava hands out (Report Builder, scheduled reports,
the SBP return, the register reports): brand-coloured header row, columns sized to
their content, frozen header (+ first column on wide sheets), filter arrows, banded
rows, top-aligned wrapped cells, and an optional "Report info" sheet.

The header row stays row 1 on purpose: the SBP return is ingested by the bank by its
header row, and a filterable table needs its headers on the first row.
"""
from __future__ import annotations

from typing import Any, List, Optional, Sequence, Tuple

from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

BRAND = "005B96"      # the app shell's --color-base
BAND = "EEF3F8"       # every other data row
GRID = "BFC9D6"       # thin cell borders, so the sheet reads as a table
HEAD_EDGE = "003F6B"  # darker line under / between header cells
MIN_WIDTH, MAX_WIDTH = 10, 40
FIRST_COL_MAX = 26
WIDTH_PERCENTILE = 0.9
HEADER_FIT_LINES = 3
SIZE_SAMPLE = 500     # rows scanned to size a column
FREEZE_FIRST_COL_FROM = 7  # wide sheets also keep the identity column in view
MAX_HEADER_LINES = 6
LINE_HEIGHT_PT = 15


def _text_len(value: Any) -> int:
    """Width of the longest line of a cell's text."""
    s = "" if value is None else str(value)
    return max((len(line) for line in s.splitlines()), default=0)


def _column_widths(headers: Sequence[Any], rows: Sequence[Sequence[Any]]) -> List[int]:
    widths = []
    sample = rows[:SIZE_SAMPLE]
    for i, h in enumerate(headers):
        longest_word = max((len(w) for w in str(h).split()), default=0)
        head_fit = -(-len(" ".join(str(h).split())) // HEADER_FIT_LINES) + 2  # header in <= 3 lines
        lens = sorted(_text_len(r[i]) for r in sample if i < len(r))
        # size to the 90th-percentile value: one long outlier wraps instead of widening every row
        data = lens[min(len(lens) - 1, int(len(lens) * WIDTH_PERCENTILE))] if lens else 0
        widths.append(min(MAX_WIDTH, max(MIN_WIDTH, longest_word + 2, head_fit, data + 2)))
    if len(widths) >= FREEZE_FIRST_COL_FROM:
        widths[0] = min(widths[0], FIRST_COL_MAX)  # frozen column must not eat the screen
    return widths


def _header_lines(header: Any, width: int) -> int:
    lines = 0
    for part in str(header).splitlines() or [""]:
        lines += max(1, -(-len(part) // max(1, width - 2)))
    return lines


def style_table_sheet(ws, headers: Sequence[Any], rows: Sequence[Sequence[Any]]) -> None:
    """Style a sheet whose row 1 is `headers` and rows 2.. are `rows`."""
    ncols = len(headers)
    if not ncols:
        return
    head_font = Font(bold=True, color="FFFFFF", size=11)
    head_fill = PatternFill("solid", fgColor=BRAND)
    head_align = Alignment(wrap_text=True, vertical="center", horizontal="center")
    edge = Side(style="thin", color=HEAD_EDGE)
    head_border = Border(left=edge, right=edge, top=edge, bottom=Side(style="medium", color=HEAD_EDGE))
    for c in range(1, ncols + 1):
        cell = ws.cell(row=1, column=c)
        cell.font, cell.fill, cell.alignment, cell.border = head_font, head_fill, head_align, head_border

    widths = _column_widths(headers, rows)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    lines = max(_header_lines(h, w) for h, w in zip(headers, widths))
    ws.row_dimensions[1].height = LINE_HEIGHT_PT * min(lines, MAX_HEADER_LINES) + 6

    last_col = get_column_letter(ncols)
    last_row = len(rows) + 1
    ws.freeze_panes = "B2" if ncols >= FREEZE_FIRST_COL_FROM else "A2"
    ws.auto_filter.ref = f"A1:{last_col}{last_row}"
    if not rows:
        return
    ws.conditional_formatting.add(
        f"A2:{last_col}{last_row}",
        FormulaRule(formula=["MOD(ROW(),2)=0"], fill=PatternFill("solid", bgColor=BAND)),
    )
    body_align = Alignment(vertical="top", wrap_text=True)
    line = Side(style="thin", color=GRID)
    body_border = Border(left=line, right=line, top=line, bottom=line)
    for row in ws.iter_rows(min_row=2, max_row=last_row, max_col=ncols):
        for cell in row:
            cell.alignment, cell.border = body_align, body_border


def add_info_sheet(wb, title: str, details: List[Tuple[str, Any]]) -> None:
    """A second sheet stating what the report is: title, when, for whom, scope."""
    ws = wb.create_sheet("Report info")
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14, color=BRAND)
    label_font = Font(bold=True)
    for r, (label, value) in enumerate(details, start=3):
        ws.cell(row=r, column=1, value=label).font = label_font
        ws.cell(row=r, column=2, value="" if value is None else str(value)).alignment = \
            Alignment(wrap_text=True, vertical="top")
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 90


def safe_sheet_title(title: Optional[str], fallback: str = "Report") -> str:
    """Excel sheet names: max 31 chars, none of []:*?/\\ ."""
    t = "".join(ch for ch in (title or fallback) if ch not in '[]:*?/\\').strip()
    return (t or fallback)[:31]
