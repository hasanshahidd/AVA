"""Internal ticket creators (low-CSAT follow-up, integrations, mail) never hand a ticket to
an inactive or unknown agent: create_ticket routes their pick through resolve_assignee,
which falls back to auto-assignment (or leaves it unassigned) and logs why. No exceptions."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-internal-assignee")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AuditLog, GRCUser, HDAgent, HDSettings, HDTicket, HDTicketActivity, Permission, Role,
                        RolePermission, Team, TeamMember, Tenant, UserRole)
from hd_roles import grant_ticket_role
from grc.modules.helpdesk_native import csat_followup, tickets

TID = 1


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, Team, TeamMember, HDAgent, HDSettings, HDTicket, HDTicketActivity, AuditLog,
              Tenant, Role, Permission, RolePermission, UserRole):  # r5-ops: agents need a ticket-capable role
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        HDAgent(tenant_id=TID, user="on@x.com", agent_name="On", is_active=True),
        HDAgent(tenant_id=TID, user="off@x.com", agent_name="Off", is_active=False),
        HDAgent(tenant_id=2, user="other@x.com", agent_name="Other", is_active=True),
    ])
    for e in ("on@x.com", "off@x.com", "other@x.com"):
        grant_ticket_role(s, e)
    s.commit()
    # heavy collaborators of create_ticket that these tests don't exercise
    monkeypatch.setattr(tickets, "_default_open_status", lambda *a, **k: None)
    monkeypatch.setattr(tickets.sla, "recompute", lambda *a, **k: None)
    for name in ("_notify", "_emit", "_event"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    s.picks = []  # what auto-assignment would choose; empty = nobody

    def fake_auto(_db, ticket):
        if s.picks:
            ticket.assigned_agent = s.picks[0]

    monkeypatch.setattr(tickets.assignment, "auto_assign", fake_auto)
    yield s
    s.close()


def _create(db, agent):
    res = tickets.create_ticket(db, TID, {"subject": "x", "assigned_agent": agent}, raised_by=None)
    return db.get(HDTicket, int(res["name"]))


def _log(db, t):
    return [a.action for a in db.query(HDTicketActivity).filter(HDTicketActivity.ticket_id == t.id)]


def test_active_pick_is_kept_and_nothing_logged(db):
    db.picks = ["someone@x.com"]
    t = _create(db, "on@x.com")
    assert t.assigned_agent == "on@x.com"
    assert _log(db, t) == []


def test_inactive_pick_falls_back_to_auto_assignment(db):
    db.picks = ["on@x.com"]
    t = _create(db, "off@x.com")
    assert t.assigned_agent == "on@x.com"
    assert _log(db, t) == ["off@x.com is inactive; auto-assigned to on@x.com"]


def test_inactive_pick_with_nobody_to_auto_assign_stays_unassigned(db):
    t = _create(db, "off@x.com")
    assert t.assigned_agent is None
    assert _log(db, t) == ["off@x.com is inactive; left unassigned (auto-assignment found nobody)"]


@pytest.mark.parametrize("who", ["ghost@x.com", "other@x.com"])  # unknown / another tenant's agent
def test_unknown_pick_is_not_assigned(db, who):
    t = _create(db, who)
    assert t.assigned_agent is None
    assert _log(db, t) == [f"{who} is not an agent of this workspace; "
                           "left unassigned (auto-assignment found nobody)"]


def test_no_pick_uses_auto_assignment_silently(db):
    db.picks = ["on@x.com"]
    t = _create(db, None)
    assert t.assigned_agent == "on@x.com" and _log(db, t) == []


# ─── the low-CSAT follow-up (a real internal creator) ───────────────────────
def _csat_original(db, lead_email):
    lead = (db.query(GRCUser).filter(GRCUser.email == lead_email).first()  # agents' users exist (fixture)
            or GRCUser(username=lead_email.split("@")[0], email=lead_email))
    db.add(lead)
    db.flush()
    team = Team(tenant_id=TID, name="Network", lead_user_id=lead.id, is_active=True)
    db.add(team)
    db.flush()
    t = HDTicket(tenant_id=TID, subject="VPN", process="incident", agent_group_id=team.id,
                 raised_by="req@x.com", feedback_rating=0.2)
    db.add(t)
    db.commit()
    return t


@pytest.mark.parametrize("lead,expected,line", [
    ("on@x.com", "on@x.com", None),
    ("off@x.com", None, "off@x.com is inactive; left unassigned (auto-assignment found nobody)"),
    ("boss@x.com", None, "boss@x.com is not an agent of this workspace; "
                         "left unassigned (auto-assignment found nobody)"),
])
def test_csat_followup_never_assigns_an_inactive_or_non_agent_lead(db, lead, expected, line):
    name = csat_followup.maybe_open_followup(db, TID, _csat_original(db, lead))
    assert name, "the follow-up must still open"
    f = db.get(HDTicket, int(name))
    assert f.assigned_agent == expected
    assert _log(db, f) == ([line] if line else [])


def test_resolve_assignee_on_an_existing_ticket_keeps_auto_pick(db):
    t = HDTicket(tenant_id=TID, subject="x", assigned_agent="on@x.com")
    db.add(t)
    db.flush()
    db.picks = ["on@x.com"]
    assert tickets.resolve_assignee(db, TID, t, "off@x.com") == "on@x.com"
    assert _log(db, t) == ["off@x.com is inactive; kept with on@x.com"]
