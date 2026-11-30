"""Agents & access as one list (r13): one row per person, their real Administration teams, why they can't take
tickets, and seeded agents that aren't users flagged (removed only on request, never real people)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-people-directory")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDAgent, Permission, Role, RolePermission, Team, TeamMember, Tenant, UserRole,
)
from grc.modules.helpdesk_native import people_directory as pd

T = 1


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Role, Permission, RolePermission, UserRole, Team, TeamMember, HDAgent):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=T, name="Acme", slug="acme"))
    ana = GRCUser(username="ana", email="ana@acme.test", display_name="Ana", is_active=True)
    ben = GRCUser(username="ben", email="ben@acme.test", display_name="Ben", is_active=True)
    s.add_all([ana, ben])
    s.flush()
    agent_role = Role(tenant_id=T, name="Help Desk Agent")
    s.add(agent_role)
    s.flush()
    for n in ("helpdesk:tickets:view", "helpdesk:tickets:edit"):
        p = Permission(name=n, resource="helpdesk", action=n.rsplit(":", 1)[1])
        s.add(p)
        s.flush()
        s.add(RolePermission(role_id=agent_role.id, permission_id=p.id))
    s.add(UserRole(user_id=ana.id, role_id=agent_role.id, tenant_id=T))
    desk = Team(tenant_id=T, name="Service Desk", is_active=True)
    s.add(desk)
    s.flush()
    s.add(TeamMember(team_id=desk.id, user_id=ana.id))
    s.add_all([HDAgent(tenant_id=T, user="ana@acme.test", agent_name="Ana", is_active=True),
               HDAgent(tenant_id=T, user="bob@example.com", agent_name="Bob", is_active=True)])  # old demo seed
    s.commit()
    s.desk = desk.id
    yield s
    s.close()


def _row(out, email):
    return next(r for r in out["people"] if r["email"] == email)


def test_one_row_per_person_with_teams_and_reasons(db):
    out = pd.list_people(db, T)
    assert sorted(r["email"] for r in out["people"]) == ["ana@acme.test", "ben@acme.test", "bob@example.com"]
    ana = _row(out, "ana@acme.test")
    assert [{k: t[k] for k in ("id", "name")} for t in ana["teams"]] == [{"id": db.desk, "name": "Service Desk"}]
    assert ana["teams"][0]["member_id"]  # the grc_team_members row Administration -> Teams removes
    assert ana["blockers"] == [] and ana["can_work"]
    assert ana["roles"] == ["agent"]
    # a requester-only user: no agent record, no ticket access, no team
    assert _row(out, "ben@acme.test")["blockers"] == ["no_agent", "no_ticket_access", "no_team"]
    # a seeded agent with no sign-in here
    assert _row(out, "bob@example.com")["blockers"] == ["not_a_user"]
    assert out["teams"] == [{"id": db.desk, "name": "Service Desk", "active": True}]


def test_inactive_agent_is_a_reason():
    agent = HDAgent(user="x@y", agent_name="X", is_active=False)
    assert pd.blockers(is_user=True, user_active=True, agent=agent, can_work=True, teams=[{"id": 1}]) == ["inactive"]
    assert pd.blockers(is_user=True, user_active=False, agent=agent, can_work=True, teams=[]) == ["deactivated"]


def test_orphan_agent_removed_only_when_not_a_user(db):
    with pytest.raises(HTTPException) as e:
        pd.remove_orphan_agent(db, T, "ana@acme.test")
    assert e.value.status_code == 409
    assert pd.remove_orphan_agent(db, T, "BOB@example.com")["ok"]
    assert db.query(HDAgent).filter(HDAgent.user == "bob@example.com").first() is None
    with pytest.raises(HTTPException):
        pd.remove_orphan_agent(db, T, "bob@example.com")
