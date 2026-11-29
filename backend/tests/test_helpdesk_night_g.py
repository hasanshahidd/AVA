"""night-g leftovers: inactive agents can't take tickets (manual / bulk assign, the
New-ticket form, macros, auto-assignment) and KB category delete/merge keep every
article (delete re-files into General, created on demand) and are audited."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-night-g")

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AuditLog, GRCUser, HDAgent, HDArticle, HDArticleCategory, HDTicket,
                        HDTicketActivity, HDTicketStatus, Permission, Role, RolePermission, Tenant, UserRole)
from hd_roles import grant_ticket_role
from grc.modules.helpdesk_native import assignment, kb, replies, router as hd_router, tickets

TID = 1


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDAgent, HDTicket, HDTicketStatus, HDTicketActivity,
              HDArticle, HDArticleCategory, AuditLog,
              GRCUser, Role, Permission, RolePermission, UserRole):  # r5-ops: agents need a ticket-capable role
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=TID, name="Acme", slug="acme"))
    s.add_all([
        HDAgent(tenant_id=TID, user="on@x.com", agent_name="On", is_active=True),
        HDAgent(tenant_id=TID, user="off@x.com", agent_name="Off", is_active=False),
        HDAgent(tenant_id=2, user="other@x.com", agent_name="Other", is_active=True),
    ])
    s.add(HDTicket(id=1, tenant_id=TID, subject="printer", status_category="Open"))
    for e in ("on@x.com", "off@x.com", "other@x.com"):
        grant_ticket_role(s, e)
    s.commit()
    yield s
    s.close()


USER = SimpleNamespace(email="admin@x.com")


# ─── assignment ──────────────────────────────────────────────────────────────
def test_assign_refuses_inactive_agent_and_keeps_ticket_unchanged(db):
    res = tickets.assign(db, TID, "1", agent="off@x.com")
    assert res["ok"] is False and "inactive" in res["error"]
    assert db.get(HDTicket, 1).assigned_agent is None
    assert tickets.assign(db, TID, "1", agent="other@x.com")["ok"] is False  # another tenant's agent


def test_assign_accepts_active_agent(db):
    assert tickets.assign(db, TID, "1", agent="on@x.com")["ok"] is True
    assert db.get(HDTicket, 1).assigned_agent == "on@x.com"


def test_assign_route_returns_400_so_bulk_assign_reports_it(db):
    body = hd_router.AssignBody(agent="off@x.com")
    with pytest.raises(HTTPException) as e:
        hd_router.assign_ticket("1", body, db=db, current_user=USER, _=True)
    assert e.value.status_code == 400 and "inactive" in e.value.detail
    with pytest.raises(HTTPException) as e:
        hd_router.assign_ticket("999", hd_router.AssignBody(agent="on@x.com"), db=db, current_user=USER, _=True)
    assert e.value.status_code == 404


def test_new_ticket_form_refuses_inactive_assignee(db):
    body = hd_router.TicketCreate(subject="x", assigned_agent="off@x.com")
    with pytest.raises(HTTPException) as e:
        hd_router.create_ticket(body, db=db, current_user=USER, _=True)
    assert e.value.status_code == 400
    assert db.query(HDTicket).count() == 1


def test_macro_assign_agent_skips_inactive(db):
    assert replies.is_action_valid(db, TID, "Assign Agent", "off@x.com") is False
    assert replies.is_action_valid(db, TID, "Assign Agent", "on@x.com") is True


def test_auto_assign_pool_excludes_inactive_agents(db):
    team = SimpleNamespace(members=[SimpleNamespace(user=SimpleNamespace(email=e))
                                    for e in ("off@x.com", "on@x.com", "nobody@x.com")])
    assert assignment._members(db, TID, team) == ["on@x.com"]


# ─── KB categories ───────────────────────────────────────────────────────────
def _cat(db, name, n_articles, tid=TID):
    c = HDArticleCategory(tenant_id=tid, category_name=name)
    db.add(c)
    db.flush()
    for i in range(n_articles):
        db.add(HDArticle(tenant_id=tid, title=f"{name} {i}", category_id=c.id, status="Published", content="x"))
    db.commit()
    return c


def test_delete_category_moves_articles_to_general_created_on_demand(db):
    vpn = _cat(db, "VPN", 2)
    res = kb.r_delete_category(str(vpn.id), db=db, user=USER, _=True)
    assert res == {"ok": True, "moved": 2}
    general = db.query(HDArticleCategory).filter_by(tenant_id=TID, category_name="General").one()
    assert {a.category_id for a in db.query(HDArticle)} == {general.id}
    assert db.get(HDArticleCategory, vpn.id) is None
    assert db.query(AuditLog).filter(AuditLog.action == "kb.category_delete").count() == 1


def test_delete_category_reuses_existing_general_and_empty_one_creates_nothing(db):
    general = _cat(db, "General", 1)
    old = _cat(db, "Old", 1)
    empty = _cat(db, "Empty", 0)
    kb.r_delete_category(str(old.id), db=db, user=USER, _=True)
    assert db.query(HDArticleCategory).filter_by(category_name="General").count() == 1
    assert db.query(HDArticle).filter_by(category_id=general.id).count() == 2
    assert kb.r_delete_category(str(empty.id), db=db, user=USER, _=True)["moved"] == 0
    with pytest.raises(HTTPException) as e:
        kb.r_delete_category(str(general.id), db=db, user=USER, _=True)
    assert e.value.status_code == 400


def test_delete_category_is_tenant_scoped(db):
    foreign = _cat(db, "Theirs", 1, tid=2)
    with pytest.raises(HTTPException) as e:
        kb.r_delete_category(str(foreign.id), db=db, user=USER, _=True)
    assert e.value.status_code == 404


def test_merge_category_moves_articles_and_is_audited(db):
    a, b = _cat(db, "A", 2), _cat(db, "B", 1)
    kb.r_merge_category(kb.MergeBody(source=str(a.id), target=str(b.id)), db=db, user=USER, _=True)
    assert db.query(HDArticle).filter_by(category_id=b.id).count() == 3
    assert db.get(HDArticleCategory, a.id) is None
    assert db.query(AuditLog).filter(AuditLog.action == "kb.category_merge").count() == 1
