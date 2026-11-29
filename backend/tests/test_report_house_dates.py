"""Report cells in the house date format, in the workspace time zone (r9-ui item 1)."""
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from grc.modules.report_scheduler import house_dates
from grc.routers import reporting_router as rr

PKT = ZoneInfo("Asia/Karachi")


def test_instants_show_in_workspace_zone_house_format():
    assert house_dates.cell(datetime(2026, 11, 29, 21, 40), PKT) == "30 Nov 2026, 02:40"
    assert house_dates.cell("2026-11-30T12:00:00", PKT) == "30 Nov 2026, 17:00"
    assert house_dates.cell("2026-11-30T12:00:00Z", ZoneInfo("UTC")) == "30 Nov 2026, 12:00"
    assert house_dates.cell("2026-11-30 07:00:00.123456+00:00", PKT) == "30 Nov 2026, 12:00"


def test_calendar_dates_and_midnight_keep_their_day():
    assert house_dates.cell(date(2026, 11, 29), PKT) == "29 Nov 2026"
    assert house_dates.cell("2026-11-29", ZoneInfo("America/New_York")) == "29 Nov 2026"
    assert house_dates.cell(datetime(2026, 12, 31), PKT) == "31 Dec 2026"  # a date in a DateTime column


def test_other_values_pass_through():
    for v in ("Network sweep", "INC-2026-11", "2026-13-45", 42, None, 1.5):
        assert house_dates.cell(v, PKT) == v


def test_export_cells_use_the_zone_and_keep_yes_no():
    assert rr._cell_text("2026-11-30T12:00:00", PKT) == "30 Nov 2026, 17:00"
    assert rr._cell_text(True, PKT) == "Yes"
    assert rr._cell_text("2026-11-30T12:00:00") == "2026-11-30 12:00"  # no zone: legacy shape


def test_opening_date_is_the_local_day_of_creation():
    late_evening_utc = SimpleNamespace(created_at=datetime(2026, 11, 29, 21, 40), opening_date=None, tenant_id=1)
    # 21:40 UTC on the 29th is 02:40 on the 30th in Karachi (the default workspace zone)
    assert rr._hd_opening_date(late_evening_utc) == "2026-11-30"
    legacy = SimpleNamespace(created_at=None, opening_date=date(2026, 1, 2), tenant_id=1)
    assert rr._hd_opening_date(legacy) == "2026-01-02"
    assert rr._hd_opening_date(SimpleNamespace(created_at=None, opening_date=None, tenant_id=1)) is None


def test_regulator_times_are_workspace_local_with_utc_alongside():
    assert house_dates.fmt_with_utc(datetime(2026, 11, 29, 21, 40), PKT) == "30 Nov 2026, 02:40 GMT+5 (29 Nov, 21:40 UTC)"
    assert house_dates.fmt_with_utc(datetime(2026, 11, 29, 8, 40), ZoneInfo("Asia/Kolkata")) == \
        "29 Nov 2026, 14:10 GMT+5:30 (08:40 UTC)"
    assert house_dates.fmt_with_utc(datetime(2026, 11, 29, 21, 40), ZoneInfo("UTC")) == "29 Nov 2026, 21:40 UTC"


def test_incident_report_document_times():
    from grc.modules.helpdesk_native.rca.incident_report import document
    assert document.when("2026-11-29T21:40:00Z", PKT) == "30 Nov 2026, 02:40 GMT+5 (29 Nov, 21:40 UTC)"
    assert document.when("2026-11-29") == "29 Nov 2026"
    assert document.when("not a time") == "not a time" and document.when(None) == "-"
