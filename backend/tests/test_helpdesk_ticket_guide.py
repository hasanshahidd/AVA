"""Ticket page guidance (owner #23/#24, ticket_guide): the assignee picker lists only the team's eligible agents and,
when nobody qualifies, says why; auto-close days come from Settings; only an alert-opened ticket counts as
self-resolving."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ticket-guide")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, GRCUser, HDAgent, HDSettings, HDTicket, Team, TeamMember, Tenant
from grc.modules.helpdesk_native import ticket_guide
from grc.modules.itsm_integrations.models import ItsmAlertLink
from hd_roles import grant_ticket_role

T = 1
_PREFIXES = ("grc_hd_", "grc_team", "grc_users", "grc_tenants", "grc_roles", "grc_permissions",
             "grc_role_permissions", "grc_user_roles", "grc_itsm_")


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[t for n, t in Base.metadata.tables.items() if n.startswith(_PREFIXES)])
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=T, name="Bank", slug="bank"))
    s.commit()
    yield s
    s.close()


def _user(db, email, *, agent=True, role=True):
    u = GRCUser(username=email, email=email, is_active=True)
    db.add(u)
    db.flush()
    if role:
        grant_ticket_role(db, u)
    if agent:
        db.add(HDAgent(tenant_id=T, user=email, agent_name=email.split("@")[0].title(), is_active=True))
    db.commit()
    return u


def _ticket(db, *members, team_name="IT Helpdesk"):
    team = Team(tenant_id=T, name=team_name)
    db.add(team)
    db.flush()
    for u in members:
        db.add(TeamMember(team_id=team.id, user_id=u.id))
    t = HDTicket(tenant_id=T, subject="Printer", agent_group_id=team.id)
    db.add(t)
    db.commit()
    return t


def test_only_eligible_team_agents_are_offered(db):
    ok = _user(db, "nadia@bank")
    no_role = _user(db, "viewer@bank", role=False)
    not_agent = _user(db, "boss@bank", agent=False)
    out = ticket_guide.assign_block(db, T, _ticket(db, ok, no_role, not_agent))
    assert {k: out[k] for k in ("team", "eligible", "reason")} ==         {"team": "IT Helpdesk", "eligible": [{"email": "nadia@bank", "name": "Nadia"}], "reason": None}
    # r13 #28: the other team members are listed with why they can't take tickets and a fix link
    assert [(b["email"], b["why"]) for b in out["blocked"]] == [("viewer@bank", "no ticket access"),
                                                                ("boss@bank", "no agent access")]
    assert out["blocked"][1]["fix"].startswith("/helpdesk/agents?team=") and "q=boss%40bank" in out["blocked"][1]["fix"]


def test_inactive_and_switched_off_members_say_so(db):
    ok = _user(db, "nadia@bank")
    dormant = _user(db, "carol@bank")
    db.query(HDAgent).filter(HDAgent.user == "carol@bank").update({"is_active": False})
    gone = _user(db, "bob@bank")
    gone.is_active = False
    db.commit()
    out = ticket_guide.assign_block(db, T, _ticket(db, ok, dormant, gone))
    assert {b["email"]: b["why"] for b in out["blocked"]} == {"carol@bank": "inactive", "bob@bank": "sign-in switched off"}


@pytest.mark.parametrize("case, words", [
    ("empty", "has no members yet"),
    ("no_agents", "is an active Help Desk agent"),
    ("no_role", "give someone the Help Desk agent role"),
])
def test_nobody_eligible_says_why(db, case, words):
    members = {"empty": [], "no_agents": [_user(db, "a@bank", agent=False)],
               "no_role": [_user(db, "b@bank", role=False)]}[case]
    out = ticket_guide.assign_block(db, T, _ticket(db, *members))
    assert out["eligible"] == [] and words in out["reason"] and "IT Helpdesk" in out["reason"]
    assert out["fix"]["href"].startswith("/helpdesk/agents?team=") and out["fix"]["label"] == "Add an agent to IT Helpdesk"


def test_no_team_means_no_block(db):
    t = HDTicket(tenant_id=T, subject="x")
    db.add(t)
    db.commit()
    assert ticket_guide.assign_block(db, T, t) == {"team": None, "eligible": None, "reason": None}


def test_auto_close_days_and_alert_origin(db):
    t = _ticket(db)
    assert ticket_guide.auto_close_days(db, T) is None
    db.add(HDSettings(tenant_id=T, auto_close_tickets=True, auto_close_after_days=7))
    db.commit()
    assert ticket_guide.auto_close_days(db, T) == 7
    assert ticket_guide.from_alert(db, T, t) is False
    db.add(ItsmAlertLink(tenant_id=T, source="solarwinds", fingerprint="fp", ticket_id=t.id))
    db.commit()
    assert ticket_guide.from_alert(db, T, t) is True
