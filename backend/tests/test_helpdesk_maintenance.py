"""Preventive maintenance (rfp-b): next-run computation for every recurrence type, and
the beat creating exactly one ticket per occurrence (ledger idempotency)."""
import os
from datetime import datetime
from types import SimpleNamespace

os.environ.setdefault("SESSION_SECRET", "test-hd-maintenance")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDMaintenanceRun, HDMaintenanceSchedule, HDTicket, Team, TeamMember, WorkflowNotification,
)
from grc.modules.helpdesk_native import maintenance as M
from grc.modules.helpdesk_native import tickets

TID = 1


def sched(recurrence, start=datetime(2026, 11, 2, 0, 0), **kw):   # 2026-11-02 is a Monday
    return SimpleNamespace(recurrence=recurrence, start_date=start, end_date=kw.pop("end_date", None),
                           time_of_day=kw.pop("time_of_day", "09:00"), weekdays=kw.pop("weekdays", None),
                           day_of_month=kw.pop("day_of_month", None), interval_days=kw.pop("interval_days", None),
                           cron=kw.pop("cron", None))


def nxt(s, after):
    return M.next_occurrence(s, after)


def test_daily():
    s = sched("daily")
    assert nxt(s, datetime(2026, 11, 1)) == datetime(2026, 11, 2, 9, 0)          # not before start
    assert nxt(s, datetime(2026, 11, 5, 8, 59)) == datetime(2026, 11, 5, 9, 0)
    assert nxt(s, datetime(2026, 11, 5, 9, 0)) == datetime(2026, 11, 6, 9, 0)    # strictly after


def test_weekly_on_given_days():
    s = sched("weekly", weekdays="0,3")                                          # Mon + Thu
    assert nxt(s, datetime(2026, 11, 2, 10)) == datetime(2026, 11, 5, 9)
    assert nxt(s, datetime(2026, 11, 5, 9)) == datetime(2026, 11, 9, 9)


def test_monthly_on_day_n_short_month_uses_last_day():
    s = sched("monthly", day_of_month=31, time_of_day="23:30")
    assert nxt(s, datetime(2026, 11, 2)) == datetime(2026, 11, 30, 23, 30)
    assert nxt(s, datetime(2026, 11, 30, 23, 30)) == datetime(2026, 12, 31, 23, 30)
    assert nxt(s, datetime(2027, 1, 31, 23, 30)) == datetime(2027, 2, 28, 23, 30)


def test_every_n_days_counts_from_start():
    s = sched("interval", interval_days=10)
    assert nxt(s, datetime(2026, 11, 1)) == datetime(2026, 11, 2, 9)
    assert nxt(s, datetime(2026, 11, 2, 9)) == datetime(2026, 11, 12, 9)
    assert nxt(s, datetime(2026, 11, 20)) == datetime(2026, 11, 22, 9)


def test_cron_like():
    s = sched("cron", cron="30 2 * * 6")                                         # Saturdays 02:30
    assert nxt(s, datetime(2026, 11, 2)) == datetime(2026, 11, 7, 2, 30)
    s = sched("cron", cron="0 */6 1 * *")                                         # 1st of month, every 6h
    assert M.upcoming(s, datetime(2026, 11, 2), 3) == [
        datetime(2026, 12, 1, 0), datetime(2026, 12, 1, 6), datetime(2026, 12, 1, 12)]
    s = sched("cron", cron="0 8 15 * 1")                                          # dom OR dow (both set)
    assert nxt(s, datetime(2026, 11, 3)) == datetime(2026, 11, 9, 8)            # Monday before the 15th
    for bad in ("* * *", "61 * * * *", "0 0 32 * *", "x 0 * * *"):
        with pytest.raises(ValueError):
            M.parse_cron(bad)


def test_end_date_finishes_schedule():
    s = sched("daily", end_date=datetime(2026, 11, 3))
    assert nxt(s, datetime(2026, 11, 3, 8)) == datetime(2026, 11, 3, 9)          # end day is inclusive
    assert nxt(s, datetime(2026, 11, 3, 9)) is None


# ── beat ────────────────────────────────────────────────────────────────────

@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _r: setattr(c, "isolation_level", None))
    event.listen(engine, "begin", lambda c: c.exec_driver_sql("BEGIN"))
    for m in (GRCUser, Team, TeamMember, HDTicket, WorkflowNotification, HDMaintenanceSchedule, HDMaintenanceRun):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    monkeypatch.setattr(M, "tenant_id", lambda db: TID)
    payloads = []

    def fake_create(db, tid, payload, raised_by=None, **kw):     # the real one commits too
        payloads.append(dict(payload, raised_by=raised_by))
        t = HDTicket(tenant_id=tid, subject=payload["subject"], raised_by=raised_by)
        db.add(t)
        db.commit()
        return {"ok": True, "name": str(t.id)}

    monkeypatch.setattr(M.tickets, "create_ticket", fake_create)
    s.payloads = payloads
    yield s
    s.close()


def _schedule(db, **kw):
    db.add_all([GRCUser(id=5, username="lead", email="lead@x"), GRCUser(id=6, username="m", email="m@x")])
    db.add(Team(id=2, tenant_id=TID, name="Data centre", lead_user_id=5))
    db.add(TeamMember(team_id=2, user_id=6))
    d = dict(tenant_id=TID, name="UPS check", process="change", subject="Monthly UPS test", team_id=2,
             category_id=4, checklist="Battery load\nBypass switch", recurrence="daily",
             time_of_day="09:00", start_date=datetime(2026, 11, 2), next_run_at=datetime(2026, 11, 2, 9))
    d.update(kw)
    s = HDMaintenanceSchedule(**d)
    db.add(s)
    db.commit()
    return s


def test_beat_creates_exactly_one_ticket_per_occurrence(db):
    s = _schedule(db)
    assert M.run_due(db, now=datetime(2026, 11, 2, 8, 59)) == 0                  # not yet due
    assert M.run_due(db, now=datetime(2026, 11, 2, 9, 1)) == 1
    assert M.run_due(db, now=datetime(2026, 11, 2, 9, 6)) == 0                    # next beat: same occurrence
    assert db.query(HDTicket).count() == 1
    assert db.get(HDMaintenanceSchedule, s.id).next_run_at == datetime(2026, 11, 3, 9)
    p = db.payloads[0]
    assert (p["raised_by"], p["agent_group_id"], p["change_category_id"]) == (f"maintenance:{s.id}", 2, 4)
    assert "<li>Battery load</li>" in p["description"]
    bells = {n.user_id for n in db.query(WorkflowNotification).all()}
    assert bells == {5, 6}                                                       # the team: lead + member
    # a second worker racing on the same occurrence is stopped by the ledger
    assert M._fire(db, TID, db.get(HDMaintenanceSchedule, s.id), datetime(2026, 11, 2, 9)) is None
    assert db.query(HDTicket).count() == 1
    # beat down for three days: one ticket, then next_run jumps past now
    assert M.run_due(db, now=datetime(2026, 11, 6, 10)) == 1
    assert db.get(HDMaintenanceSchedule, s.id).next_run_at == datetime(2026, 11, 7, 9)
    assert db.query(HDMaintenanceRun).count() == 2


def test_disabled_schedule_does_not_fire_and_source_label(db):
    _schedule(db, enabled=False)
    assert M.run_due(db, now=datetime(2026, 11, 9)) == 0
    t = SimpleNamespace(email_account=None, via_customer_portal=False, raised_by="maintenance:3")
    assert tickets.ticket_channel(t, False, set()) == "Preventive maintenance"


def test_schedule_validation(db):
    base = dict(name="n", subject="s", start_date=datetime(2026, 11, 2), process="incident")
    with pytest.raises(HTTPException, match="weekday"):
        M._clean(db, TID, M.ScheduleBody(recurrence="weekly", **base))
    with pytest.raises(HTTPException, match="cron"):
        M._clean(db, TID, M.ScheduleBody(recurrence="cron", cron="every day", **base))
    with pytest.raises(HTTPException, match="Unknown team"):
        M._clean(db, TID, M.ScheduleBody(recurrence="daily", team_id=99, **base))
    ok = M._clean(db, TID, M.ScheduleBody(recurrence="weekly", weekdays=[4, 0, 4], **base))
    assert ok["weekdays"] == "0,4"
