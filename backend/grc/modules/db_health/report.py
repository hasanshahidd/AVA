"""Health report workbook (XLSX): a dashboard sheet with KPI tiles and charts, then filterable Excel
tables (Logins, Checks, Alerts, Daily trend) linked to each other. Built from stored runs only:
nothing contacts a target. Every text cell is written as a string, so data can never become a formula."""
from __future__ import annotations

import io
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.chart import BarChart, DoughnutChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.series import DataPoint
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor
from openpyxl.formatting.rule import CellIsRule, DataBarRule, IconSetRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.pagebreak import Break
from openpyxl.worksheet.table import Table, TableStyleInfo
from sqlalchemy.orm import Session

from .router_perf import _offline

NAVY, INK, MUTED, LINE, PAPER = "28578F", "0F172A", "64748B", "E2E8F0", "F8FAFC"
# status -> (label, text colour, fill colour); CAIVA's pill colours.
STATUS = {"ok": ("Healthy", "166534", "DCFCE7"), "warn": ("Warning", "92400E", "FEF3C7"),
          "crit": ("Critical", "991B1B", "FDECEC"), "error": ("Offline", "7C2D12", "FFEDD5"),
          "n_a": ("Not applicable", "475569", "F1F5F9"), "never": ("Not checked yet", "475569", "F1F5F9"),
          "unsupported": ("Not supported", "475569", "F1F5F9")}
ORDER = ["crit", "error", "warn", "ok", "never", "unsupported"]
ENGINE = {"postgres_sql": "PostgreSQL", "mssql_sql": "SQL Server", "mysql_sql": "MySQL / MariaDB",
          "oracle_sql": "Oracle", "mongodb_db": "MongoDB", "redis_db": "Redis / Valkey", "snmp_v2c": "Network device (SNMP)",
          "endpoint_check": "Website / port", "proxysql_db": "ProxySQL", "k8s_api": "Kubernetes",
          "linux_ssh": "Linux host", "windows_winrm": "Windows host"}
CHANNEL = {"email": "Email", "slack": "Slack", "teams": "Teams", "webhook": "Webhook", "in_app": "In-app bell"}
THIN = Side(style="thin", color=LINE)
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _text(v: Any, n: int = 500) -> str:
    s = "" if v is None else str(v)
    return ILLEGAL_CHARACTERS_RE.sub(" ", s)[:n]


def put(ws, row: int, col: int, v: Any, **style):
    """Write one cell. Strings are forced to text (formula-injection safe)."""
    c = ws.cell(row=row, column=col)
    if isinstance(v, str):
        c.value = _text(v, 32000)
        c.data_type = "s"
    else:
        c.value = v
    for k, s in style.items():
        setattr(c, k, s)
    return c


def _label(st: str) -> str:
    return STATUS.get(st, (st,))[0]


def _status_rules(ws, rng: str) -> None:
    for st, (lab, fg, bg) in STATUS.items():
        ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=[f'"{lab}"'],
                                                      font=Font(color=fg, bold=True), fill=PatternFill("solid", fgColor=bg)))


def _table(ws, name: str, header: List[str], rows: List[List[Any]], start: int = 1, widths: Optional[List[int]] = None):
    """Header + rows as a filterable, banded Excel table; frozen header, print-ready. Returns last row."""
    for i, h in enumerate(header, 1):
        put(ws, start, i, h, font=Font(bold=True, color="FFFFFF"), fill=PatternFill("solid", fgColor=NAVY),
            alignment=Alignment(vertical="center", wrap_text=True))
    for r, vals in enumerate(rows, start + 1):
        for i, v in enumerate(vals, 1):
            put(ws, r, i, v, alignment=Alignment(vertical="top", wrap_text=isinstance(v, str) and len(v) > 40))
    last = start + max(len(rows), 1)
    if not rows:
        put(ws, start + 1, 1, "No data for this selection", font=Font(italic=True, color=MUTED))
    else:
        t = Table(displayName=name, ref=f"A{start}:{get_column_letter(len(header))}{last}")
        t.tableStyleInfo = TableStyleInfo(name="TableStyleLight9", showRowStripes=True)
        ws.add_table(t)
    ws.freeze_panes = ws.cell(row=start + 1, column=1)
    ws.row_dimensions[start].height = 30
    for i, w in enumerate(widths or [18] * len(header), 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.print_title_rows = f"{start}:{start}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return last


def _banner(ws, title: str, sub: str, cols: int) -> None:
    ws.sheet_view.showGridLines = False
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=cols)
    put(ws, 1, 1, title, font=Font(size=18, bold=True, color="FFFFFF"), fill=PatternFill("solid", fgColor=NAVY),
        alignment=Alignment(vertical="center", indent=1))
    ws.row_dimensions[1].height = 36
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=cols)
    put(ws, 2, 1, sub, font=Font(size=10, color=MUTED), alignment=Alignment(indent=1))
    for c in range(2, cols + 1):
        ws.cell(row=1, column=c).fill = PatternFill("solid", fgColor=NAVY)


def _gather(db: Session, tenant_ids: List[int], connection_id: Optional[int], status: str, engine: str):
    from grc.models import DbHealthAlert, DbHealthRun, IntegrationConnection
    from . import service
    q = db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id.in_(tenant_ids),
                                               IntegrationConnection.integration_type.in_(service.DB_ITYPES))
    if connection_id:
        q = q.filter(IntegrationConnection.id == connection_id)
    if engine:
        q = q.filter(IntegrationConnection.integration_type == engine)
    logins = []
    for c in q.order_by(IntegrationConnection.connection_name).all():
        run = service.last_run(db, c.id)
        # same rule as the fleet view: a run that could not connect is Offline, not Critical
        st = ("unsupported" if c.integration_type not in service.ENGINES else "never" if not run
              else "error" if _offline(run) else run.status)
        if status and st != status:
            continue
        logins.append((c, run, st))
    ids = [c.id for c, _, _ in logins]
    since = datetime.utcnow() - timedelta(days=30)
    runs = (db.query(DbHealthRun.connection_id, DbHealthRun.started_at, DbHealthRun.status)
            .filter(DbHealthRun.connection_id.in_(ids), DbHealthRun.tenant_id.in_(tenant_ids),
                    DbHealthRun.started_at >= since).all()) if ids else []
    alerts = (db.query(DbHealthAlert).filter(DbHealthAlert.connection_id.in_(ids), DbHealthAlert.tenant_id.in_(tenant_ids),
                                             DbHealthAlert.ts >= since).order_by(DbHealthAlert.id.desc()).limit(2000).all()) if ids else []
    return logins, runs, alerts


def _score(run) -> Optional[float]:
    """Share of evaluated checks that are healthy (n/a excluded); None when nothing was evaluated."""
    res = [r for r in (run.results or []) if r.get("status") != "n_a"] if run else []
    return round(sum(r.get("status") == "ok" for r in res) / len(res), 3) if res else None


def _ts(d: Optional[datetime]) -> Optional[datetime]:
    return d.replace(microsecond=0) if d else None


def build(db: Session, tenant_ids: List[int], connection_id: Optional[int] = None, status: str = "", engine: str = "") -> bytes:
    logins, runs, alerts = _gather(db, tenant_ids, connection_id, status, engine)
    now = datetime.utcnow().replace(microsecond=0)
    scope = (logins[0][0].connection_name if connection_id and logins else
             ", ".join(x for x in [f"status {_label(status)}" if status else "", ENGINE.get(engine, engine) if engine else ""] if x)
             or "all logins")
    wb = Workbook()
    dash = wb.active
    dash.title = "Dashboard"
    ws_l, ws_c, ws_a, ws_t, ws_h = (wb.create_sheet(n) for n in ("Logins", "Checks", "Alerts", "Daily trend", "How to read"))

    # ---- Checks: one row per check of each login's latest run (rows remembered for hyperlinks)
    first_row: Dict[int, int] = {}
    crows: List[List[Any]] = []
    for c, run, _ in logins:
        for r in (run.results if run else None) or []:
            first_row.setdefault(c.id, len(crows) + 2)
            th = r.get("thresholds") or {}
            note = (r.get("detail") or {}).get("note") or ""
            crows.append([c.connection_name, ENGINE.get(c.integration_type, c.integration_type), r.get("label") or r.get("key"),
                          _label(r.get("status")), r.get("value") if isinstance(r.get("value"), (int, float)) else None,
                          r.get("unit") or "", th.get("warn"), th.get("crit"), _text(note, 400), _ts(run.started_at)])
    last = _table(ws_c, "Checks", ["Login", "Type", "Check", "Status", "Value", "Unit", "Warn at", "Critical at", "Note", "Checked (UTC)"],
                  crows, widths=[26, 18, 34, 15, 12, 12, 10, 11, 60, 19])
    if crows:
        _status_rules(ws_c, f"D2:D{last}")
        for row in ws_c.iter_rows(min_row=2, max_row=last, min_col=10, max_col=10):
            row[0].number_format = "yyyy-mm-dd hh:mm"
        for row in ws_c.iter_rows(min_row=2, max_row=last, min_col=5, max_col=8):
            for cell in row:
                if isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0" if float(cell.value).is_integer() else "#,##0.0#"

    # ---- Logins: one row per login, name links to its checks
    lrows = []
    for c, run, st in logins:
        s = run.summary if run else {}
        lrows.append([c.connection_name, ENGINE.get(c.integration_type, c.integration_type), _text(c.console_url, 200), _label(st),
                      _score(run), (s or {}).get("crit", 0), (s or {}).get("warn", 0), (s or {}).get("ok", 0),
                      _ts(run.started_at) if run else None, _text(run.error, 300) if run and run.error else ""])
    last_l = _table(ws_l, "Logins", ["Login", "Type", "Host", "Status", "Health score", "Critical", "Warning", "Healthy",
                                     "Last check (UTC)", "Error"], lrows, widths=[28, 20, 30, 16, 13, 10, 10, 10, 19, 50])
    if lrows:
        _status_rules(ws_l, f"D2:D{last_l}")
        ws_l.conditional_formatting.add(f"E2:E{last_l}", IconSetRule("3TrafficLights1", "num", [0, 0.7, 0.9], showValue=True))
        ws_l.conditional_formatting.add(f"F2:F{last_l}", DataBarRule(start_type="num", start_value=0, end_type="max", color="E5484D"))
        ws_l.conditional_formatting.add(f"G2:G{last_l}", DataBarRule(start_type="num", start_value=0, end_type="max", color="F5A524"))
        for i, (c, _, _) in enumerate(logins, 2):
            ws_l.cell(row=i, column=5).number_format = "0%"
            ws_l.cell(row=i, column=9).number_format = "yyyy-mm-dd hh:mm"
            if c.id in first_row:
                cell = ws_l.cell(row=i, column=1)
                cell.hyperlink = f"#'Checks'!A{first_row[c.id]}"
                cell.font = Font(color=NAVY, underline="single")

    # ---- Alerts (last 30 days)
    arows = [[_ts(a.ts), _text(a.connection_name, 200), "Alert" if a.event == "alert" else "Recovered", _label(a.status or ""),
              _text(a.subject, 300), ", ".join(_text(x.get("label") or x.get("key"), 80) for x in (a.checks or []) if isinstance(x, dict)),
              ", ".join(f"{CHANNEL.get(ch.get('channel'), ch.get('channel'))} {'sent' if ch.get('ok') else 'FAILED'}"
                        + (f" ({ch.get('count')})" if ch.get("channel") in ("in_app", "email") else "")
                        for ch in (a.channels or []) if isinstance(ch, dict)) or "no channel set"]
             for a in alerts]
    last_a = _table(ws_a, "Alerts", ["Time (UTC)", "Login", "Event", "Login status", "Subject", "Checks", "Delivery"], arows,
                    widths=[19, 26, 12, 14, 60, 40, 34])
    if arows:
        _status_rules(ws_a, f"D2:D{last_a}")
        ws_a.conditional_formatting.add(f"C2:C{last_a}", CellIsRule(operator="equal", formula=['"Recovered"'], font=Font(color="166534", bold=True)))
        ws_a.conditional_formatting.add(f"C2:C{last_a}", CellIsRule(operator="equal", formula=['"Alert"'], font=Font(color="991B1B", bold=True)))
        for row in ws_a.iter_rows(min_row=2, max_row=last_a, min_col=1, max_col=1):
            row[0].number_format = "yyyy-mm-dd hh:mm"

    # ---- Daily trend: runs per day by status (feeds the stacked chart)
    day: Dict[str, Counter] = defaultdict(Counter)
    for _, t, st in runs:
        day[t.strftime("%Y-%m-%d")][st] += 1
    days = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(29, -1, -1)]
    trows = []
    for d in days:
        k = day.get(d, Counter())
        total = sum(k.values())
        trows.append([d, k["ok"], k["warn"], k["crit"], k["error"], total, round(k["ok"] / total, 3) if total else None])
    last_t = _table(ws_t, "DailyTrend", ["Day (UTC)", "Healthy", "Warning", "Critical", "Offline / error", "Runs", "Healthy share"],
                    trows, widths=[13, 10, 10, 10, 12, 8, 14])
    for i in range(2, last_t + 1):
        ws_t.cell(row=i, column=7).number_format = "0%"
    ws_t.conditional_formatting.add(f"G2:G{last_t}", DataBarRule(start_type="num", start_value=0, end_type="num", end_value=1, color="22A06B"))

    # ---- Dashboard: a strict 12-column grid (A..L). Tiles take 2 columns each, charts snap to cell edges,
    # chart data lives on a hidden sheet so nothing loose sits between the visuals.
    _banner(dash, "Database and device health report",
            f"Scope: {scope}   ·   Generated {now:%d %b %Y, %H:%M} UTC   ·   Read-only checks: nothing was changed on any target", 12)
    for col in range(1, 13):
        dash.column_dimensions[get_column_letter(col)].width = 12.5
    dash.column_dimensions["M"].width = 2
    data = wb.create_sheet("Chart data")
    data.sheet_state = "hidden"
    cnt = Counter(st for _, _, st in logins)
    scored = [x for x in (_score(r) for _, r, _ in logins) if x is not None]
    tiles = [("Logins", len(logins), INK, "F1F5F9"), ("Healthy", cnt["ok"], *STATUS["ok"][1:]),
             ("Warning", cnt["warn"], *STATUS["warn"][1:]), ("Critical", cnt["crit"], *STATUS["crit"][1:]),
             ("Offline", cnt["error"], *STATUS["error"][1:]),
             ("Avg health score", round(sum(scored) / len(scored), 3) if scored else None, NAVY, "EAF1F9")]
    for i, (lab, val, fg, bg) in enumerate(tiles):
        col = 1 + i * 2
        for r in (4, 5):
            dash.merge_cells(start_row=r, start_column=col, end_row=r, end_column=col + 1)
            for cc in (col, col + 1):
                cell = dash.cell(row=r, column=cc)
                cell.fill = PatternFill("solid", fgColor=bg)
                cell.border = Border(top=Side(style="medium", color=fg) if r == 4 else None, bottom=THIN if r == 5 else None,
                                     left=Side(style="thin", color="FFFFFF") if cc == col else None,
                                     right=Side(style="thin", color="FFFFFF") if cc == col + 1 else None)
        put(dash, 4, col, lab.upper(), font=Font(size=9, bold=True, color=MUTED), alignment=Alignment(horizontal="center", vertical="bottom"))
        v = put(dash, 5, col, val if val is not None else "—", font=Font(size=24, bold=True, color=fg),
                alignment=Alignment(horizontal="center", vertical="center"))
        if lab == "Avg health score" and val is not None:
            v.number_format = "0%"
    dash.row_dimensions[3].height = 8
    dash.row_dimensions[4].height, dash.row_dimensions[5].height = 22, 42

    def section(row: int, c1: int, c2: int, title: str, note: str = "") -> None:
        dash.row_dimensions[row].height = 22
        for cc in range(c1, c2 + 1):
            dash.cell(row=row, column=cc).border = Border(bottom=Side(style="medium", color=NAVY))
        put(dash, row, c1, title, font=Font(bold=True, size=12, color=NAVY), alignment=Alignment(vertical="bottom"))
        if note:
            put(dash, row, c2, note, font=Font(italic=True, size=9, color=MUTED), alignment=Alignment(horizontal="right", vertical="bottom"))

    def place(chart, c1: int, r1: int, c2: int, r2: int) -> None:
        """Anchor a chart from the top-left of cell (c1, r1) to the top-left of cell (c2, r2), 1-based."""
        chart.anchor = TwoCellAnchor(_from=AnchorMarker(col=c1 - 1, row=r1 - 1), to=AnchorMarker(col=c2 - 1, row=r2 - 1))
        chart.visible_cells_only = False
        chart.legend.position = "b"
        dash.add_chart(chart)

    SC = {"ok": "22A06B", "warn": "F5A524", "crit": "E5484D", "error": "C2410C"}
    section(7, 1, 6, "Logins by status")
    section(7, 7, 12, "Status by type")
    present = [s for s in ORDER if cnt[s]] or ["ok"]
    put(data, 1, 1, "Status")
    put(data, 1, 2, "Logins")
    for i, s in enumerate(present, 2):
        put(data, i, 1, _label(s))
        put(data, i, 2, cnt[s])
    if logins:
        ch = DoughnutChart(holeSize=58)
        ch.add_data(Reference(data, min_col=2, min_row=1, max_row=1 + len(present)), titles_from_data=True)
        ch.set_categories(Reference(data, min_col=1, min_row=2, max_row=1 + len(present)))
        for i, s in enumerate(present):
            pt = DataPoint(idx=i)
            pt.graphicalProperties.solidFill = SC.get(s, "94A3B8")
            pt.graphicalProperties.line.solidFill = "FFFFFF"
            ch.series[0].dPt.append(pt)
        ch.dataLabels = DataLabelList()
        ch.dataLabels.showVal = True
        place(ch, 1, 8, 7, 23)

    by: Dict[str, Counter] = defaultdict(Counter)
    for c, _, st in logins:
        by[ENGINE.get(c.integration_type, c.integration_type)][st] += 1
    for j, h in enumerate(["Type", "Healthy", "Warning", "Critical", "Offline / other"]):
        put(data, 1, 4 + j, h)
    for i, (eng, k) in enumerate(sorted(by.items()), 2):
        for j, v in enumerate([eng, k["ok"], k["warn"], k["crit"], sum(k.values()) - k["ok"] - k["warn"] - k["crit"]]):
            put(data, i, 4 + j, v)
    if by:
        bar = BarChart()
        bar.type, bar.grouping, bar.overlap, bar.gapWidth = "bar", "stacked", 100, 60
        bar.y_axis.majorUnit = 1
        bar.y_axis.majorGridlines = None
        bar.add_data(Reference(data, min_col=5, max_col=8, min_row=1, max_row=1 + len(by)), titles_from_data=True)
        bar.set_categories(Reference(data, min_col=4, min_row=2, max_row=1 + len(by)))
        for s, color in zip(bar.series, ["22A06B", "F5A524", "E5484D", "C2410C"]):
            s.graphicalProperties.solidFill = color
        place(bar, 7, 8, 13, 23)

    section(24, 1, 12, "Check runs per day", "last 30 days, UTC")
    for j, h in enumerate(["Day", "Healthy", "Warning", "Critical", "Offline / error"]):
        put(data, 1, 10 + j, h)
    for i, t in enumerate(trows, 2):
        put(data, i, 10, datetime.strptime(t[0], "%Y-%m-%d").strftime("%d %b"))
        for j in range(4):
            put(data, i, 11 + j, t[1 + j])
    tr = BarChart()
    tr.type, tr.grouping, tr.overlap, tr.gapWidth = "col", "stacked", 100, 40
    tr.add_data(Reference(data, min_col=11, max_col=14, min_row=1, max_row=1 + len(trows)), titles_from_data=True)
    tr.set_categories(Reference(data, min_col=10, min_row=2, max_row=1 + len(trows)))
    for s, color in zip(tr.series, ["22A06B", "F5A524", "E5484D", "C2410C"]):
        s.graphicalProperties.solidFill = color
    tr.x_axis.tickLblSkip = 2
    tr.y_axis.title = "runs"
    place(tr, 1, 25, 13, 40)

    # needs attention: an aligned table on the same grid, each name linked to its checks
    row = 42
    section(row, 1, 12, "Needs attention", "worst first · click a name to open its checks")
    spans = [("Login", 1, 3), ("Type", 4, 5), ("Status", 6, 6), ("Critical", 7, 7), ("Warning", 8, 8), ("Top problems", 9, 12)]
    centred = (6, 7, 8)
    hr = row + 1
    for h, c1, c2 in spans:
        if c2 > c1:
            dash.merge_cells(start_row=hr, start_column=c1, end_row=hr, end_column=c2)
        for cc in range(c1, c2 + 1):
            dash.cell(row=hr, column=cc).fill = PatternFill("solid", fgColor=NAVY)
        put(dash, hr, c1, h, font=Font(bold=True, color="FFFFFF"),
            alignment=Alignment(horizontal="center", vertical="center") if c1 in centred else Alignment(vertical="center", indent=1))
    dash.row_dimensions[hr].height = 20
    rank = {"error": 0, "crit": 1, "warn": 2}
    bad = sorted([x for x in logins if x[2] in rank], key=lambda x: (rank[x[2]], -((x[1].summary or {}).get("crit", 0) if x[1] else 0)))
    r = hr + 1
    left = Alignment(vertical="center", indent=1, wrap_text=True)
    mid = Alignment(horizontal="center", vertical="center")
    for n, (c, run, st) in enumerate(bad[:25]):
        probs = [x.get("label") or x.get("key") for x in (run.results or []) if x.get("status") in ("crit", "warn")] if run else []
        detail = ", ".join(probs[:4]) or (run.error if run and run.error else "")
        band = PatternFill("solid", fgColor=PAPER if n % 2 else "FFFFFF")
        for h, c1, c2 in spans:
            if c2 > c1:
                dash.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
            for cc in range(c1, c2 + 1):
                dash.cell(row=r, column=cc).fill = band
                dash.cell(row=r, column=cc).border = Border(bottom=THIN)
        name = put(dash, r, 1, c.connection_name, font=Font(color=NAVY, underline="single", bold=True), alignment=left)
        if c.id in first_row:
            name.hyperlink = f"#'Checks'!A{first_row[c.id]}"
        put(dash, r, 4, ENGINE.get(c.integration_type, c.integration_type), alignment=left)
        put(dash, r, 6, _label(st), font=Font(bold=True, color=STATUS[st][1]), fill=PatternFill("solid", fgColor=STATUS[st][2]), alignment=mid)
        put(dash, r, 7, (run.summary or {}).get("crit", 0) if run else 0, alignment=mid)
        put(dash, r, 8, (run.summary or {}).get("warn", 0) if run else 0, alignment=mid)
        put(dash, r, 9, _text(detail, 200), font=Font(color="334155"), alignment=left)
        dash.row_dimensions[r].height = 30 if len(detail) > 55 else 20
        r += 1
    if not bad:
        dash.merge_cells(start_row=r, start_column=1, end_row=r, end_column=12)
        put(dash, r, 1, "Nothing needs attention: every login in this report is healthy.", font=Font(color="166534", bold=True),
            alignment=Alignment(indent=1))
    dash.row_breaks.append(Break(id=23))      # print: KPIs + two charts on page 1, trend + attention on page 2
    dash.page_setup.orientation = "landscape"
    dash.page_setup.fitToWidth, dash.page_setup.fitToHeight = 1, 0
    dash.sheet_properties.pageSetUpPr.fitToPage = True
    dash.page_margins.left = dash.page_margins.right = 0.4
    dash.sheet_view.zoomScale = 90

    # ---- How to read
    _banner(ws_h, "How to read this report", "Every sheet is an Excel table: use the header arrows to filter and sort.", 3)
    help_rows = [("Dashboard", "KPI tiles, status and type charts, the 30-day run trend and the logins that need attention (click a name)."),
                 ("Logins", "One row per login. Health score = healthy checks / evaluated checks; traffic lights at 70% and 90%."),
                 ("Checks", "Every check of each login's latest run with its value and the warn / critical thresholds."),
                 ("Alerts", "Alerts and recoveries sent in the last 30 days and whether each channel delivered."),
                 ("Daily trend", "Check runs per day by worst status, last 30 days."),
                 ("Times", "All times are UTC.")]
    for i, (k, v) in enumerate(help_rows, 4):
        put(ws_h, i, 1, k, font=Font(bold=True, color=NAVY))
        put(ws_h, i, 2, v, alignment=Alignment(wrap_text=True, vertical="top"))
    put(ws_h, 11, 1, "Statuses", font=Font(bold=True, size=12))
    for i, (lab, fg, bg) in enumerate(STATUS.values(), 12):
        put(ws_h, i, 1, lab, font=Font(bold=True, color=fg), fill=PatternFill("solid", fgColor=bg), border=BOX)
    ws_h.column_dimensions["A"].width, ws_h.column_dimensions["B"].width = 18, 100

    for ws, color in ((dash, NAVY), (ws_l, "3B82F6"), (ws_c, "3B82F6"), (ws_a, "E5484D"), (ws_t, "22A06B"), (ws_h, "94A3B8")):
        ws.sheet_properties.tabColor = color
    wb.properties.title, wb.properties.creator = "Database and device health report", "CAIVA"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
