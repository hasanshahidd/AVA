"""Help Desk night-e: skills-based routing — agent skills + per-target requirements,
the "skills" assignment strategy (least-loaded qualified agent, round-robin fallback
with a timeline note), validation, tenant isolation and audit."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-skills")

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDAgent, HDAgentSkill, HDBusinessService, HDIncidentCategory, HDRequestItem,
    HDSettings, HDSkillRequirement, HDTicket, HDTicketActivity, HDTicketStatus, HDTicketType, Team,
    TeamMember, Tenant,
)
from grc.models import Permission, Role, RolePermission, UserRole
from grc.modules.helpdesk_native import assignment, settings, skills
from hd_roles import grant_ticket_role
from grc.modules.helpdesk_native.skills import SkillIn


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Team, TeamMember, HDAgent, HDTicketStatus, HDTicketType, HDTicket,
              HDTicketActivity, HDSettings, AuditLog, HDAgentSkill, HDSkillRequirement, HDIncidentCategory,
              HDBusinessService, HDRequestItem,
              Role, Permission, RolePermission, UserRole):  # r5-ops: agents need a ticket-capable role
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Acme", slug="acme"), Tenant(id=2, name="Other", slug="other")])
    s.commit()
    yield s
    s.close()


def _desk(db, *emails, strategy="skills"):
    """A team of HD agents, an Open status and the strategy setting."""
    team = Team(tenant_id=1, name="Desk")
    db.add(team)
    db.flush()
    for e in emails:
        u = GRCUser(username=e.split("@")[0], email=e)
        db.add(u)
        db.flush()
        db.add_all([TeamMember(team_id=team.id, user_id=u.id), HDAgent(tenant_id=1, user=e, agent_name=e)])
        grant_ticket_role(db, u)
    st = HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", enabled=True)
    db.add_all([st, HDSettings(tenant_id=1, assignment_strategy=strategy)])
    db.commit()
    return team, st


def _ticket(db, team, st, **kw):
    t = HDTicket(tenant_id=1, subject="x", status_id=st.id, status_category="Open", agent_group_id=team.id, **kw)
    db.add(t)
    db.flush()
    return t


def _notes(db, t):
    return [a for (a,) in db.query(HDTicketActivity.action).filter(HDTicketActivity.ticket_id == t.id)]


def test_picks_least_loaded_agent_with_every_skill_at_level(db):
    team, st = _desk(db, "a@x", "b@x", "c@x")
    cat = HDIncidentCategory(tenant_id=1, key="db", name="Database", level="category")
    db.add(cat)
    db.flush()
    skills.set_requirements(db, 1, "incident_category", cat.id, [SkillIn(skill=" SQL ", level=2)], "admin@x")
    skills.set_agent_skills(db, 1, "a@x", [SkillIn(skill="sql", level=1)], "admin@x")  # too junior
    skills.set_agent_skills(db, 1, "b@x", [SkillIn(skill="sql", level=3)], "admin@x")
    skills.set_agent_skills(db, 1, "c@x", [SkillIn(skill="sql", level=2)], "admin@x")
    _ticket(db, team, st, assigned_agent="b@x")  # b is busier than c

    t = _ticket(db, team, st, incident_category_id=cat.id)
    assignment.auto_assign(db, t)
    assert t.assigned_agent == "c@x"
    assert any("least-loaded agent with sql (2+)" in n for n in _notes(db, t))


def test_requirements_merge_across_parent_category_type_and_service(db):
    team, st = _desk(db, "a@x", "b@x")
    parent = HDIncidentCategory(tenant_id=1, key="net", name="Network", level="category")
    db.add(parent)
    db.flush()
    child = HDIncidentCategory(tenant_id=1, key="net/vpn", name="VPN", level="subcategory", parent_id=parent.id)
    tt = HDTicketType(tenant_id=1, name="Incident")
    svc = HDBusinessService(tenant_id=1, code="SVC-1", name="Remote access")
    db.add_all([child, tt, svc])
    db.flush()
    skills.set_requirements(db, 1, "incident_category", parent.id, [SkillIn(skill="networking")], None)
    skills.set_requirements(db, 1, "ticket_type", tt.id, [SkillIn(skill="networking", level=3)], None)
    skills.set_requirements(db, 1, "business_service", svc.id, [SkillIn(skill="fortigate")], None)
    t = _ticket(db, team, st, incident_category_id=child.id, ticket_type_id=tt.id, business_service_id=svc.id)
    assert skills.required_for_ticket(db, t) == {"networking": 3, "fortigate": 1}

    skills.set_agent_skills(db, 1, "b@x", [SkillIn(skill="networking", level=3), SkillIn(skill="FortiGate")], None)
    assignment.auto_assign(db, t)
    assert t.assigned_agent == "b@x"


def test_falls_back_to_round_robin_and_records_why(db):
    team, st = _desk(db, "a@x", "b@x")
    tt = HDTicketType(tenant_id=1, name="Mainframe")
    db.add(tt)
    db.flush()
    skills.set_requirements(db, 1, "ticket_type", tt.id, [SkillIn(skill="cobol")], None)
    t = _ticket(db, team, st, ticket_type_id=tt.id)
    assignment.auto_assign(db, t)
    assert t.assigned_agent == "a@x"  # round robin start
    assert any("nobody in Desk has cobol; fell back to round robin" in n for n in _notes(db, t))

    plain = _ticket(db, team, st)
    assignment.auto_assign(db, plain)
    assert plain.assigned_agent == "b@x"
    assert any("need no skills" in n for n in _notes(db, plain))


def test_other_strategies_write_no_note(db):
    team, st = _desk(db, "a@x", strategy="round_robin")
    t = _ticket(db, team, st)
    assignment.auto_assign(db, t)
    assert t.assigned_agent == "a@x" and _notes(db, t) == []


def test_set_skills_replaces_dedups_audits_and_is_tenant_scoped(db):
    _desk(db, "a@x")
    db.add(HDAgent(tenant_id=2, user="z@x", agent_name="Z"))
    db.commit()
    r = skills.set_agent_skills(db, 1, "a@x", [SkillIn(skill="Linux  Admin", level=1),
                                               SkillIn(skill="linux admin", level=3)], "admin@x")
    assert r["skills"] == [{"skill": "linux admin", "level": 3}]
    skills.set_agent_skills(db, 1, "a@x", [SkillIn(skill="windows")], "admin@x")
    assert skills.agent_skills(db, 1)["agents"] == {"a@x": [{"skill": "windows", "level": 1}]}
    assert [a for (a,) in db.query(AuditLog.action)] == ["agent.skills", "agent.skills"]
    with pytest.raises(HTTPException) as e:
        skills.set_agent_skills(db, 1, "z@x", [], "admin@x")  # tenant 2's agent
    assert e.value.status_code == 404
    with pytest.raises(HTTPException):
        skills.set_agent_skills(db, 1, "a@x", [SkillIn(skill="   ")], "admin@x")


def test_requirement_targets_validated_and_listed(db):
    cat = HDIncidentCategory(tenant_id=2, key="x", name="Theirs", level="category")
    svc = HDBusinessService(tenant_id=1, code="SVC-1", name="Email")
    db.add_all([cat, svc])
    db.commit()
    with pytest.raises(HTTPException) as e:
        skills.set_requirements(db, 1, "incident_category", cat.id, [SkillIn(skill="x")], None)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException):
        skills.set_requirements(db, 1, "bogus", 1, [], None)
    skills.set_requirements(db, 1, "business_service", svc.id, [SkillIn(skill="exchange", level=2)], None)
    rows = skills.requirements(db, 1)["targets"]
    assert rows == [{"kind": "business_service", "id": svc.id, "name": "Email", "enabled": True,
                     "skills": [{"skill": "exchange", "level": 2}]}]
    assert skills.agent_skills(db, 1)["known"] == ["exchange"]


def test_settings_accept_the_skills_strategy():
    ok = SimpleNamespace(sla_warn1_pct=70, sla_warn2_pct=85, assignment_strategy="skills",
                         auto_close_tickets=False, enable_email_ticket_feedback=False, default_agent_status_id=None,
                         auto_close_status_id=None, ticket_reopen_status_id=None)  # validated since b368f588
    settings._validate(None, 1, ok)
