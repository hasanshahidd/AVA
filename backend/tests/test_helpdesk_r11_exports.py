"""Round 11: report files read like the dashboard. Average times in the dashboard's unit ("2m",
"3.7h") averaged from exact durations; CSAT out of 5; no float noise in a workbook; the TAT CSV
carries the Generated/KPI lines; dashboard drills sort an average's tickets longest first."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r11")

import csv
import io
import zipfile
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from grc.modules.helpdesk_native import drill, std_reports
from grc.modules.report_scheduler import house_dates
from grc.routers import reporting_router as rr
import importlib
sr = importlib.import_module("grc.routers.search_router")  # the package re-exports `search_router` as its APIRouter

NOW = datetime(2026, 11, 30, 12, 0)


def _t(agent, created, responded=None, resolved=None, **kw):
    base = dict(id=kw.pop("id", 1), tenant_id=1, assigned_agent=agent, created_at=created, first_responded_on=responded,
                resolution_date=resolved, resolution_by=None, response_by=None, status_category="Resolved",
                ticket_type=None, department=None, feedback_rating=None, team=None, priority=None,
                process=None, approval_state=None, agreement_status=None)  # r12: the SLA column reads the live verdict
    base.update(kw)
    return SimpleNamespace(**base)


def test_fmt_hours_matches_the_dashboard_unit():
    assert house_dates.fmt_hours(2 / 60) == "2m"
    assert house_dates.fmt_hours(3.67) == "3.7h"
    assert house_dates.fmt_hours(10 / 3600) == "<1m"
    assert house_dates.fmt_hours(0) == "0m"
    assert house_dates.fmt_hours(0.999) == "1.0h"
    assert house_dates.fmt_hours(55.2) == "2.3d"
    assert house_dates.fmt_hours(None) is None


def test_agent_performance_averages_exact_times(monkeypatch):
    from grc.modules.helpdesk_native import agent_metrics
    monkeypatch.setattr(agent_metrics, "for_agents", lambda *a, **k: {})
    monkeypatch.setattr(std_reports, "_names", lambda db, rows: {"admin@x": "Admin", "bob@x": "Bob"})
    c = NOW - timedelta(days=1)
    rows = [_t("admin@x", c, c + timedelta(minutes=2), c + timedelta(minutes=2)),
            # Bob: 3h20m and 4h after creation -> exact mean 3.67h ("3.7h"); rounding each first gave 3.6
            _t("bob@x", c, c + timedelta(hours=3, minutes=20), c + timedelta(hours=3, minutes=20), id=2),
            _t("bob@x", c, c + timedelta(hours=4), c + timedelta(hours=4), id=3)]
    out = {r["agent"]: r for r in std_reports.agent_performance(None, rows, NOW)}
    assert out["Admin"]["avg_first_response_hours"] == 0.03  # was 0.0 ("0 h")
    assert out["Bob"]["avg_resolution_hours"] == 3.67
    assert rr._duration_cell("avg_resolution_hours", out["Bob"]["avg_resolution_hours"]) == "3.7h"
    assert rr._duration_cell("avg_first_response_hours", out["Admin"]["avg_first_response_hours"]) == "2m"
    assert rr._duration_cell("hours_late", 94.1) == 94.1  # a plain number column is left alone


def test_ticket_export_reads_like_the_ticket_ui():
    assert rr._hd_rating5(SimpleNamespace(feedback_rating=0.8)) == 4.0
    assert rr._hd_rating5(SimpleNamespace(feedback_rating=None)) is None
    spec = rr.SERVER_DATASETS["helpdesk_tickets"]
    assert spec.ref_fields["priority"][2] == "name"  # "P1 – Critical", not the legacy "Urgent"
    assert spec.labels["opening_date"] == "Opening date" and "opened_at" in spec.fields
    assert spec.row_post is rr._hd_agent_names
    assert rr._HD_STD["hd_std_agent_performance"][1][4] == ("avg_first_response_hours", "Avg first response")


def test_workbook_floats_have_no_binary_noise():
    resp = sr._xlsx_response("t.xlsx", ["Hours late", "Pct", "N"], [[94.1, 88.90000000000001, 3]],
                             info=[("SLA fulfilled %", 96.2)])  # the info sheet writes text
    z = zipfile.ZipFile(io.BytesIO(resp.body))
    sheets = "".join(z.read(n).decode() for n in z.namelist() if n.startswith("xl/worksheets/"))
    assert "<v>94.1</v>" in sheets and "<v>88.9</v>" in sheets
    assert "94.09999" not in sheets and "88.90000" not in sheets


def test_csv_carries_info_lines_only_when_asked():
    info = [("Report", "Help Desk TAT"), ("Generated", "30 Nov 2026, 17:00 (Asia/Karachi)")]
    with_info = sr._report_export("x", ["A"], [["1"]], "csv", info=info, csv_info=True).body.decode("utf-8-sig")
    lines = list(csv.reader(io.StringIO(with_info)))
    assert lines[0] == ["Report", "Help Desk TAT"] and lines[1][0] == "Generated" and lines[2] == [] and lines[3] == ["A"]
    plain = sr._report_export("x", ["A"], [["1"]], "csv", info=info).body.decode("utf-8-sig")
    assert plain.splitlines()[0] == "A"  # report datasets keep a one-table CSV


def test_drill_sort_opens_longest_first():
    assert drill.parse({"has": "response", "sort": "first_response"})["sort"] == "first_response"
    with pytest.raises(drill.DrillError):
        drill.parse({"sort": "subject"})
    c = NOW - timedelta(days=1)
    rows = [_t("a", c, c + timedelta(hours=1), id=1), _t("a", c, c + timedelta(hours=5), id=2),
            _t("a", c, None, id=3), _t("a", c, c + timedelta(minutes=5), id=4)]
    got = drill.apply(None, 1, rows, drill.parse({"sort": "first_response"}))
    assert [t.id for t in got] == [2, 1, 4, 3]  # longest first, unmeasured last
    got = drill.apply(None, 1, rows, drill.parse({"has": "response", "sort": "first_response"}))
    assert [t.id for t in got] == [2, 1, 4]
