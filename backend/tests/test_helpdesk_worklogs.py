"""Worklogs: totals (all + billable), tenant scoping, delete-own-only, and the list's
time_spent_minutes column (agent list only, never the requester portal)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-worklogs")

from datetime import date

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDTicket, HDTicketWorklog
from grc.modules.helpdesk_native import tickets, worklogs
from grc.modules.helpdesk_native.worklogs import WorklogBody


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketWorklog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicket(tenant_id=1, subject="VPN", raised_by="req@x"), HDTicket(tenant_id=2, subject="Other")])
    s.commit()
    monkeypatch.setattr(worklogs, "hd_audit", lambda *a, **k: None)
    yield s
    s.close()


def test_totals_and_default_date(db):
    worklogs.add_worklog(db, 1, 1, WorklogBody(minutes=30, note=" triage "), "a@x")
    worklogs.add_worklog(db, 1, 1, WorklogBody(minutes=45, billable=True, work_date=date(2026, 11, 1)), "b@x")
    worklogs.add_worklog(db, 2, 2, WorklogBody(minutes=999), "a@x")  # other tenant, never counted
    res = worklogs.list_worklogs(db, 1, 1)
    assert (res["total_minutes"], res["billable_minutes"]) == (75, 45)
    assert [w["agent"] for w in res["worklogs"]] == ["a@x", "b@x"]  # newest work date first
    assert res["worklogs"][0]["note"] == "triage" and res["worklogs"][0]["work_date"] == date.today().isoformat()


def test_delete_own_only(db):
    wid = worklogs.add_worklog(db, 1, 1, WorklogBody(minutes=10), "a@x")
    with pytest.raises(HTTPException) as e:
        worklogs.delete_worklog(db, 1, 1, wid, "b@x")
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        worklogs.delete_worklog(db, 2, 1, wid, "a@x")  # wrong tenant can't see it
    assert e.value.status_code == 404
    worklogs.delete_worklog(db, 1, 1, wid, "A@x")
    assert worklogs.list_worklogs(db, 1, 1)["total_minutes"] == 0


def test_minutes_validated():
    for bad in (0, -5, 24 * 60 + 1):
        with pytest.raises(ValidationError):
            WorklogBody(minutes=bad)


def test_list_rows_carry_time_spent_for_agents_only(db, monkeypatch):
    monkeypatch.setattr(tickets, "_origin_fields", lambda *a, **k: {})
    monkeypatch.setattr(tickets, "_ci_bs_maps", lambda *a, **k: ({}, {}))
    worklogs.add_worklog(db, 1, 1, WorklogBody(minutes=20), "a@x")
    worklogs.add_worklog(db, 1, 1, WorklogBody(minutes=5), "a@x")
    rows = tickets.list_tickets(db, 1)["tickets"]
    assert [(r["name"], r["time_spent_minutes"]) for r in rows] == [("1", 25)]
    portal = tickets.list_tickets(db, 1, raised_by="req@x")["tickets"]
    assert "time_spent_minutes" not in portal[0]
