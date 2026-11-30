"""window_ticket_rows: the drawer behind each Help Desk card figure totals that figure."""
from datetime import datetime, timedelta
from types import SimpleNamespace as T

from grc.routers.idash_drills_router import window_ticket_rows

NOW = datetime(2026, 11, 30, 12, 0)
LO, HI = datetime(2026, 11, 1), datetime(2026, 12, 1)


def _t(i, created, resolved=None, status_id=1, agreement=None, fr=None, cat="Open"):
    return T(id=i, name=f"T-{i}", subject="s", status="Open", status_category=cat, created_at=created,
             resolution_date=resolved, first_responded_on=fr, status_id=status_id, agreement_status=agreement,
             resolution_by=None, process="incident", approval_state=None)


def test_window_and_sla_and_averages():
    rows = window_ticket_rows([
        _t(1, datetime(2026, 11, 10), fr=datetime(2026, 11, 10, 2), agreement="Fulfilled"),
        _t(2, datetime(2026, 11, 11), resolved=datetime(2026, 11, 13), status_id=9, agreement="Failed", cat="Resolved"),
        _t(3, datetime(2026, 10, 1), resolved=datetime(2026, 11, 5), status_id=9, cat="Resolved"),   # resolved in, created before
        _t(4, datetime(2026, 9, 1)),                                                              # outside: not listed
    ], {9}, NOW, LO, HI)
    by = {r["id"]: r for r in rows}
    assert set(by) == {1, 2, 3}
    assert [r["id"] for r in rows if r["in_window"]] == [1, 2]                 # "of N created" = 2
    assert [r["id"] for r in rows if r["sla"] == "met"] == [1]                 # SLA fulfilled numerator
    assert [r["id"] for r in rows if r["sla"] == "breached"] == [2]
    assert by[1]["first_response_hours"] == 2.0 and by[2]["resolution_days"] == 2.0
    assert by[3]["sla"] is None and by[3]["resolved_day"] == "2026-11-05" and by[3]["created_day"] is None


def test_status_is_the_label_not_the_status_row():
    """HDTicket.status is a relationship: the row carries its agent label (an object crashed the drawer)."""
    t = _t(5, datetime(2026, 11, 10))
    t.status = T(label_agent="In progress", different_view=False)
    assert window_ticket_rows([t], set(), NOW, LO, HI)[0]["status"] == "In progress"
