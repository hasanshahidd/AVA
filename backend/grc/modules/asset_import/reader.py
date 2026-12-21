"""One reader for every tabular import (assets, findings, contracts, licences).

Customers send whatever their own tools export, so the reader takes:
  * CSV / TSV / TXT with any of , ; TAB | as delimiter (sniffed), UTF-8 with or
    without BOM, UTF-16 ("Unicode text" from Excel) and Windows-1252 / Latin-1;
  * XLSX / XLSM with ANY number of sheets: the sheet whose header row looks most
    like the fields being imported is chosen (or the one the caller names).
Old binary .xls cannot be read without a new dependency, so it gets a clear
"save as .xlsx" message instead of a parser error.
"""
from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, datetime, time
from typing import Any, Dict, List, Optional, Tuple

from . import mapping as M

MAX_UNCOMPRESSED_BYTES = 60 * 1024 * 1024   # an .xlsx is a zip: refuse one that inflates far past its upload
MAX_SHEET_ROWS = 50_000                     # non-empty rows per sheet; importers apply their own lower caps
_OLE_MAGIC = b"\xd0\xcf\x11\xe0"            # legacy .xls (and other OLE2 files)
XLS_MESSAGE = ("Old Excel .xls files can't be read. Open the file in Excel, choose Save As > "
            "Excel Workbook (.xlsx) or CSV, and upload that file.")

Grid = List[List[Any]]


def _blank(v: Any) -> bool:
    return v is None or str(v).strip() == ""


def decode_text(content: bytes) -> str:
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return content.decode("utf-16")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return content.decode("cp1252")
    except UnicodeDecodeError:
        return content.decode("latin-1")   # never fails: every byte is a character


def _csv_grid(content: bytes) -> Grid:
    text = decode_text(content)
    try:
        dialect = csv.Sniffer().sniff(text[:16384], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [list(r) for r in csv.reader(io.StringIO(text), dialect)]


def _xlsx_sheets(content: bytes) -> List[Tuple[str, Grid]]:
    from openpyxl import load_workbook
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise ValueError("The workbook is too large once unpacked.")
    except zipfile.BadZipFile:
        raise ValueError("This is not a valid .xlsx workbook. Save it again as .xlsx or CSV and upload that file.")
    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        visible = [ws for ws in wb.worksheets if getattr(ws, "sheet_state", "visible") == "visible"]
        out: List[Tuple[str, Grid]] = []
        for ws in visible or wb.worksheets:
            rows: Grid = []
            filled = 0
            for r in ws.iter_rows(values_only=True):
                rows.append(list(r))
                if any(not _blank(c) for c in r):
                    filled += 1
                    if filled > MAX_SHEET_ROWS:
                        raise ValueError(f"Sheet '{ws.title}' has more than {MAX_SHEET_ROWS} rows.")
            out.append((ws.title, rows))
        return out
    finally:
        wb.close()


def load_sheets(content: bytes, filename: str) -> List[Tuple[str, Grid]]:
    """Every sheet of the file as (name, raw rows), row numbers untouched. A CSV is one sheet."""
    if not content:
        raise ValueError("The file is empty.")
    name = (filename or "").lower()
    ext = name.rpartition(".")[2] if "." in name else ""
    if ext in ("csv", "tsv", "txt"):
        return [("CSV", _csv_grid(content))]
    if ext == "xls" or (ext in ("xlsx", "xlsm", "") and content[:4] == _OLE_MAGIC):
        raise ValueError(XLS_MESSAGE)   # also a .xls renamed to .xlsx
    if ext in ("xlsx", "xlsm") or (not ext and content[:2] == b"PK"):
        return _xlsx_sheets(content)
    if not ext:
        return [("CSV", _csv_grid(content))]
    raise ValueError("Unsupported file type. Upload a .csv, .tsv, .txt or .xlsx file.")


def clean(grid: Grid) -> Grid:
    """Drop empty rows (Excel keeps formatted blank rows; CSVs end with blank lines)."""
    return [r for r in grid if any(not _blank(c) for c in r)]


def _cell_text(v: Any) -> str:
    return str(v if v is not None else "").strip()


def unique_headers(raw: List[Any], data: Grid) -> List[str]:
    """Header text per column. A blank header over a column that has data becomes
    "Column N", and a repeated header gets " (2)", so no column is silently merged
    into another or dropped."""
    out: List[str] = []
    seen: Dict[str, int] = {}
    for i, h in enumerate(raw):
        name = _cell_text(h)
        if not name and any(i < len(r) and not _blank(r[i]) for r in data):
            name = f"Column {i + 1}"
        if name:
            n = seen.get(name.lower(), 0) + 1
            seen[name.lower()] = n
            if n > 1:
                name = f"{name} ({n})"
        out.append(name)
    return out


def json_safe(v: Any) -> Any:
    """A cell value that can be stored in a JSON column."""
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return str(v)


def read_table(content: bytes, filename: str, fields: Optional[Dict[str, Dict[str, Any]]] = None,
               sheet: Optional[str] = None, header_row: Optional[int] = None) -> Dict[str, Any]:
    """The table in the file: {sheet, sheets, header_row, headers, rows}.

    `sheet` picks a sheet by name; otherwise the sheet whose best header row scores
    highest for `fields` wins (ties go to the first sheet). `header_row` indexes the
    cleaned grid, the same index `analyze` returned."""
    sheets = [(n, clean(g)) for n, g in load_sheets(content, filename)]
    if sheet:
        match = [s for s in sheets if s[0] == sheet]
        if not match:
            raise ValueError(f"The file has no sheet named '{sheet}'.")
        name, grid = match[0]
    else:
        scored = [(M.best_header_row(g, fields=fields)[1], -i, n, g) for i, (n, g) in enumerate(sheets) if g]
        if not scored:
            raise ValueError("No data rows found in the file.")
        _, _, name, grid = max(scored, key=lambda t: (t[0], t[1]))
    if not grid:
        raise ValueError("No data rows found in the file.")
    hidx = header_row if header_row is not None else M.best_header_row(grid, fields=fields)[0]
    if not 0 <= int(hidx) < len(grid):
        raise ValueError("The header row is outside the sheet; analyze the file again.")
    hidx = int(hidx)
    data = grid[hidx + 1:]
    return {
        "sheet": name,
        "sheets": [n for n, _ in sheets],
        "header_row": hidx,
        "headers": unique_headers(grid[hidx], data),
        "rows": data,
    }
