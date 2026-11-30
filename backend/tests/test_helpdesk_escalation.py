"""Help Desk SLA-breach auto-escalation (L1 -> L2 -> L3): selection logic + one
in-memory sweep proving reassignment, audit, notification and idempotency."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-escalation")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    GRCUser, HDAgent, HDSettings, HDSupportGroupMap, HDTicket, HDTicketActivity, Team, TeamMember,
    WorkflowNotification,
)
from grc.modules.helpdesk_native import escalation as esc

NOW = datetime(2026, 11, 24, 12, 0)
H = timedelta(hours=1)


def _t(**kw):
    base = dict(status_category="Open", on_hold_since=None, is_merged=False, approval_state=None,
                response_by=None, first_responded_on=None, resolution_by=None, resolution_date=None,
                service_level_agreement_creation=NOW - 10 * H, created_at=NOW - 10 * H)
    base.update(kw)
    return SimpleNamespace(**base)


def test_not_breached_stays_l1():
    assert esc.breached_deadline(_t(resolution_by=NOW + H), NOW) is None
    assert esc.due_level(_t(resolution_by=NOW + H), NOW) == 1


@pytest.mark.parametrize("kw", [
    {"status_category": "Resolved"}, {"status_category": "Paused"},
    {"on_hold_since": NOW - H}, {"is_merged": True}, {"approval_state": "pending_approval"},
])
def test_stopped_clock_never_escalates(kw):
    assert esc.due_level(_t(resolution_by=NOW - 5 * H, **kw), NOW) == 1


def test_first_response_breach_counts_until_responded():
    t = _t(response_by=NOW - H, resolution_by=NOW + 5 * H)
    assert esc.breached_deadline(t, NOW) == ("first-response", NOW - H)
    t.first_responded_on = NOW - 2 * H
    assert esc.breached_deadline(t, NOW) is None


def test_l3_after_one_more_window():
    # SLA started 10h ago with an 8h resolution target -> window 8h
    t = _t(resolution_by=NOW - 2 * H)
    assert esc.due_level(t, NOW) == 2
    assert esc.due_level(t, NOW + 6 * H + timedelta(minutes=1)) == 3
    assert esc.due_level(t, NOW + 100 * H) == 3  # capped


def test_next_tier_code():
    assert esc.next_tier_code("GRP-NET-L1", 2) == "GRP-NET-L2"
    assert esc.next_tier_code("grp-net-l2", 3) == "grp-net-l3"
    assert esc.next_tier_code("GRP-NET", 2) is None
    assert esc.next_tier_code(None, 2) is None


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for m in (GRCUser, Team, TeamMember, HDAgent, HDSettings, HDSupportGroupMap, HDTicket, HDTicketActivity,
              WorkflowNotification):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def test_sweep_reassigns_notifies_and_is_idempotent(db):
    agent = GRCUser(username="agent", email="agent@x")
    l1lead = GRCUser(username="l1", email="l1@x")
    l2lead = GRCUser(username="l2", email="l2@x")
    db.add_all([agent, l1lead, l2lead]); db.flush()
    t1 = Team(tenant_id=1, name="Net L1", lead_user_id=l1lead.id)
    t2 = Team(tenant_id=1, name="Net L2", lead_user_id=l2lead.id)
    db.add_all([t1, t2]); db.flush()
    db.add_all([HDSupportGroupMap(tenant_id=1, code="GRP-NET-L1", name="L1", team_id=t1.id),
                HDSupportGroupMap(tenant_id=1, code="GRP-NET-L2", name="L2", team_id=t2.id)])
    tk = HDTicket(tenant_id=1, subject="VPN down", status_category="Open", support_group_code="GRP-NET-L1",
                  agent_group_id=t1.id, assigned_agent="agent@x", resolution_by=NOW - H,
                  service_level_agreement_creation=NOW - 9 * H, created_at=NOW - 9 * H)
    db.add(tk); db.commit()

    assert esc.run_sweep(db, NOW) == 1
    db.refresh(tk)
    assert (tk.support_group_code, tk.agent_group_id, tk.assigned_agent) == ("GRP-NET-L2", t2.id, None)
    assert esc.current_level(db, tk) == 2
    assert {n.user_id for n in db.query(WorkflowNotification).all()} == {agent.id, l1lead.id, l2lead.id}

    assert esc.run_sweep(db, NOW + timedelta(minutes=5)) == 0  # same level never re-fires

    # one more 8h window overdue -> L3; no GRP-NET-L3 group, so the team stays and the lead is told
    assert esc.run_sweep(db, NOW + 8 * H) == 1
    db.refresh(tk)
    assert esc.current_level(db, tk) == 3 and tk.agent_group_id == t2.id
    assert esc.run_sweep(db, NOW + 100 * H) == 0  # capped at L3
