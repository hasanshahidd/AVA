"""Help Desk per-agent performance (dashboard-agent-performance): window maths,
SLA % with a zero denominator, the empty tenant, and the non-manager gate."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-agent-perf")

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    GRCUser, HDAgent, HDCommunication, HDHoliday, HDServiceDay, HDServiceHolidayList,
    HDServiceLevelAgreement, HDServiceLevelPriority, HDTicket, HDTicketActivity, HDTicketStatus,
    HDTicketWorklog, Permission, Role, RolePermission, Tenant, UserRole,
)
from grc.modules.helpdesk_native import dashboard as d

TODAY = datetime.utcnow().date()
FROM, TO = (TODAY - timedelta(days=6)).isoformat(), TODAY.isoformat()


def at(days_ago: int, hour: int = 9) -> datetime:
    return datetime.combine(TODAY - timedelta(days=days_ago), datetime.min.time()) + timedelta(hours=hour)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for m in (Tenant, GRCUser, Role, Permission, RolePermission, UserRole,
              HDTicketStatus, HDAgent, HDTicket,
              # utilisation / FCR (agent_metrics) read these too
              HDServiceHolidayList, HDHoliday, HDServiceLevelAgreement, HDServiceLevelPriority,
              HDServiceDay, HDCommunication, HDTicketActivity, HDTicketWorklog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="T", slug="t"))
    s.add_all([HDTicketStatus(id=1, tenant_id=1, label_agent="Open", category="Open"),
               HDTicketStatus(id=2, tenant_id=1, label_agent="Resolved", category="Resolved")])
    s.add(HDAgent(tenant_id=1, user="a@x", agent_name="Alice"))
    s.commit()
    yield s
    s.close()


def _t(db, agent, created, status=1, **kw):
    t = HDTicket(tenant_id=1, subject="s", assigned_agent=agent, created_at=created,
                 status_id=status, **kw)
    db.add(t)
    return t


def test_empty_tenant(db):
    r = d.agent_performance(db, 1, FROM, TO)
    assert r == {"from_date": FROM, "to_date": TO, "agents": []}


def test_default_window_is_30_days(db):
    r = d.agent_performance(db, 1)
    assert r["to_date"] == TODAY.isoformat()
    assert date.fromisoformat(r["to_date"]) - date.fromisoformat(r["from_date"]) == timedelta(days=29)


def test_per_agent_maths(db):
    # a@x: 3 assigned in window
    _t(db, "a@x", at(2), status=2, agreement_status="Fulfilled",
       first_responded_on=at(2, 11), resolution_date=at(1, 9), feedback_rating=1.0)   # 2h, 1d, 5*
    _t(db, "a@x", at(3), status=2, agreement_status="Failed",
       first_responded_on=at(3, 13), resolution_date=at(0, 9), feedback_rating=0.6)   # 4h, 3d, 3*
    _t(db, "a@x", at(1), agreement_status="Resolution Due")                         # open, no verdict
    # a@x: created before the window, resolved inside it, plus one old open ticket
    _t(db, "a@x", at(20), status=2, resolution_date=at(5), agreement_status="Fulfilled")
    _t(db, "a@x", at(40))
    # b@x: one breached-by-due-date open ticket; no SLA met at all
    _t(db, "b@x", at(1), resolution_by=at(1, 10))
    # unassigned tickets never form a row
    _t(db, None, at(1))
    db.commit()

    rows = {r["agent"]: r for r in d.agent_performance(db, 1, FROM, TO)["agents"]}
    assert set(rows) == {"a@x", "b@x"}

    a = rows["a@x"]
    assert a["agent_name"] == "Alice"
    assert (a["assigned"], a["resolved"], a["open_now"]) == (3, 3, 2)
    assert (a["sla_met"], a["sla_breached"], a["sla_fulfilled_pct"]) == (1, 1, 50.0)
    assert a["avg_first_response_hours"] == 3.0
    assert a["avg_resolution_days"] == 2.0
    assert (a["avg_feedback_rating"], a["feedback_count"]) == (4.0, 2)

    b = rows["b@x"]
    assert b["agent_name"] == "b@x"                       # no HD Agent row → email
    assert (b["assigned"], b["resolved"], b["open_now"]) == (1, 0, 1)
    assert (b["sla_met"], b["sla_breached"], b["sla_fulfilled_pct"]) == (0, 1, 0.0)
    assert b["avg_first_response_hours"] is None and b["avg_resolution_days"] is None
    assert (b["avg_feedback_rating"], b["feedback_count"]) == (None, 0)


def test_sla_pct_none_when_no_verdicts(db):
    _t(db, "a@x", at(1), agreement_status="Resolution Due")
    db.commit()
    [a] = d.agent_performance(db, 1, FROM, TO)["agents"]
    assert (a["sla_met"], a["sla_breached"], a["sla_fulfilled_pct"]) == (0, 0, None)


def test_agent_with_only_stale_resolved_work_is_dropped(db):
    _t(db, "a@x", at(60), status=2, resolution_date=at(50))
    db.commit()
    assert d.agent_performance(db, 1, FROM, TO)["agents"] == []


def test_non_manager_sees_only_own_row(db):
    _t(db, "a@x", at(1))
    _t(db, "b@x", at(1))
    viewer = GRCUser(id=7, username="b", email="b@x")
    db.add(viewer)
    db.commit()
    r = d.dashboard_agent_performance(FROM, TO, db=db, current_user=viewer, _=True)
    assert [x["agent"] for x in r["agents"]] == ["b@x"]

    db.query(Tenant).first().primary_contact_email = "b@x"   # tenant owner = manager
    db.commit()
    r = d.dashboard_agent_performance(FROM, TO, db=db, current_user=viewer, _=True)
    assert {x["agent"] for x in r["agents"]} == {"a@x", "b@x"}


def test_overview_kpis_unchanged_by_shared_helper(db):
    _t(db, "a@x", at(2), status=2, agreement_status="Fulfilled",
       first_responded_on=at(2, 11), resolution_date=at(1, 9), feedback_rating=1.0)
    _t(db, None, at(1), agreement_status="Failed")
    db.commit()
    a = d.analytics(db, 1, FROM, TO)
    assert a["total"] == 2
    assert (a["sla_met"], a["sla_breached"], a["sla_fulfilled_pct"]) == (1, 1, 50.0)
    assert (a["avg_first_response_hours"], a["avg_resolution_days"]) == (2.0, 1.0)
    assert (a["avg_feedback_rating"], a["feedback_count"]) == (5.0, 1)
    assert len(a["trend"]) == 7
