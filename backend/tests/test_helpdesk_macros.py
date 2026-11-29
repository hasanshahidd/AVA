"""Macros (night-a): a saved reply carries validated actions, its body renders against the
ticket, and applying it sets fields / assignee / tags / an internal note — audited and
tenant-scoped. Also the bulk reply the list's bulk bar calls."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-macros")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, HDAgent, HDSavedReply, HDSavedReplyTeam, HDSettings, HDTag, HDTicket, HDTicketActivity,
    HDTicketComment, HDTicketPriority, HDTicketStatus, HDTicketTag, HDTicketType, Team,
    GRCUser, Permission, Role, RolePermission, Tenant, UserRole,
)
from grc.modules.helpdesk_native import replies, tickets
from hd_roles import grant_ticket_role


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketStatus, HDTicketPriority, HDTicketType, Team, HDAgent, HDSavedReply,
              HDSavedReplyTeam, HDSettings, HDTag, HDTicketTag, HDTicketActivity, HDTicketComment, AuditLog,
              Tenant, GRCUser, Role, Permission, RolePermission, UserRole):  # r5-ops: assignees need a ticket role
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        HDTicketStatus(tenant_id=1, label_agent="Pending", category="Paused", enabled=True),
        HDTicketStatus(tenant_id=2, label_agent="Theirs", category="Open", enabled=True),
        HDAgent(tenant_id=1, user="agent@x", agent_name="Ann", is_active=True),
        HDTicket(id=1, tenant_id=1, subject="VPN down", raised_by="req@x"),
        HDTicket(id=2, tenant_id=2, subject="Other tenant"),
    ])
    grant_ticket_role(s, "agent@x")
    s.commit()
    yield s
    s.close()


MACRO = [
    {"action_type": "Set Status", "value": "Pending"},
    {"action_type": "Assign Agent", "value": "agent@x"},
    {"action_type": "Add Tag", "value": "waiting-on-customer"},
    {"action_type": "Add Comment", "value": "Asked for logs"},
]


def _reply(db):
    return db.query(HDSavedReply).filter_by(tenant_id=1).one()


def test_create_validates_actions_and_audits(db):
    res = replies.create_saved_reply(db, 1, {"title": "Need logs", "message": "Hi {{ subject }}",
                                             "actions": MACRO}, actor_email="kb@x")
    assert res["ok"] and res["name"] == str(_reply(db).id)
    assert [a["action_type"] for a in _reply(db).actions] == [a["action_type"] for a in MACRO]
    assert db.query(AuditLog).filter(AuditLog.action == "saved_reply.create").count() == 1
    # the list the macro picker reads carries the actions
    assert replies.list_canned_responses(db, 1)["responses"][0]["actions"][0]["value"] == "Pending"


@pytest.mark.parametrize("actions", [
    [{"action_type": "Set Status", "value": "Theirs"}],          # another tenant's status
    [{"action_type": "Set Status", "value": "Nope"}],
    [{"action_type": "Assign Agent", "value": "a@x"}, {"action_type": "Assign to Me", "value": ""}],
    [{"action_type": "Add Tag", "value": "x"}, {"action_type": "Remove Tag", "value": "x"}],
    [{"action_type": "Run Shell", "value": "id"}],
])
def test_invalid_actions_are_refused(db, actions):
    with pytest.raises(HTTPException) as e:
        replies.create_saved_reply(db, 1, {"title": "bad", "message": "", "actions": actions})
    assert e.value.status_code == 400
    assert db.query(HDSavedReply).count() == 0


def test_duplicate_title_is_a_clean_400(db):
    replies.create_saved_reply(db, 1, {"title": "Same", "message": "a"})
    with pytest.raises(HTTPException) as e:
        replies.create_saved_reply(db, 1, {"title": "Same", "message": "b"})
    assert e.value.status_code == 400
    replies.create_saved_reply(db, 2, {"title": "Same", "message": "c"})  # other tenant may reuse it


def test_update_and_delete_are_tenant_scoped_and_audited(db):
    replies.create_saved_reply(db, 1, {"title": "T", "message": "m"})
    rid = str(_reply(db).id)
    replies.update_saved_reply(db, 1, rid, {"title": "T2", "message": None,
                                            "actions": [{"action_type": "Add Tag", "value": "a"}]})
    assert (_reply(db).title, _reply(db).actions) == ("T2", [{"action_type": "Add Tag", "value": "a"}])
    for call in (lambda: replies.update_saved_reply(db, 2, rid, {"title": "hijack"}),
                 lambda: replies.delete_saved_reply(db, 2, rid)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404
    replies.delete_saved_reply(db, 1, rid)
    assert db.query(HDSavedReply).count() == 0
    assert [a for (a,) in db.query(AuditLog.action).order_by(AuditLog.id)] == \
        ["saved_reply.create", "saved_reply.update", "saved_reply.delete"]


def test_rendered_preview_fills_the_ticket_and_drops_stale_actions(db):
    replies.create_saved_reply(db, 1, {"title": "Need logs", "message": "Hi, about {{ subject }}",
                                       "actions": MACRO})
    db.query(HDAgent).update({"is_active": False})  # agent left after the macro was saved
    db.commit()
    out = replies.get_rendered_saved_reply(db, 1, "1", str(_reply(db).id), None)
    assert out["message"] == "Hi, about VPN down"
    assert [a["action_type"] for a in out["actions"]] == ["Set Status", "Add Tag", "Add Comment"]
    with pytest.raises(HTTPException):
        replies.get_rendered_saved_reply(db, 1, "2", str(_reply(db).id), None)  # tenant 2's ticket


def _saved(db, actions):
    db.add(HDSavedReply(tenant_id=1, title=f"m{db.query(HDSavedReply).count()}", message="", actions=actions))
    db.commit()
    return str(db.query(HDSavedReply).order_by(HDSavedReply.id.desc()).first().id)


@pytest.fixture
def can_assign(monkeypatch):
    monkeypatch.setattr(replies, "_can_assign", lambda _db, _u: True)


def test_apply_runs_every_action_and_audits(db, monkeypatch, can_assign):
    seen = []
    monkeypatch.setattr(tickets, "update", lambda _db, tid, name, payload, actor_email=None, **_: seen.append((tid, name, payload)))
    rid = _saved(db, MACRO + [{"action_type": "Set Status", "value": "Nope"}])
    res = replies.apply_saved_reply_actions(db, 1, "1", rid, None)
    assert [a["action_type"] for a in res["applied"]] == [a["action_type"] for a in MACRO]
    assert res["skipped"] == [{"action_type": "Set Status", "value": "Nope"}]
    assert seen == [(1, "1", {"status": "Pending"})]
    db.expire_all()
    t = db.get(HDTicket, 1)
    assert t.assigned_agent == "agent@x"
    assert [x.name for x in db.query(HDTag).join(HDTicketTag).filter(HDTicketTag.ticket_id == 1)] ==         ["waiting-on-customer"]
    assert db.query(HDTicketComment).one().content == "Asked for logs"
    assert db.query(AuditLog).filter(AuditLog.action == "ticket.macro_apply").count() == 1


def test_refused_field_update_is_reported_as_skipped(db, monkeypatch, can_assign):
    monkeypatch.setattr(tickets, "update", lambda *a, **k: {"ok": False, "error": "illegal transition"})
    res = replies.apply_saved_reply_actions(db, 1, "1", _saved(db, MACRO), None)
    assert [a["action_type"] for a in res["applied"]] == ["Assign Agent", "Add Tag", "Add Comment"]
    assert res["skipped"] == [{"action_type": "Set Status", "value": "Pending", "reason": "illegal transition"}]


def test_apply_on_other_tenant_ticket_does_nothing(db, can_assign):
    res = replies.apply_saved_reply_actions(db, 1, "2", _saved(db, MACRO), None)
    assert res["applied"] == [] and res["error"] == "ticket not found"
    assert db.query(HDTicketComment).count() == 0


def test_assignment_macro_without_assign_permission_is_refused_whole(db, monkeypatch):
    """Security fix: Assign Agent / Assign to Me need helpdesk:tickets:assign, like POST /assign."""
    monkeypatch.setattr(tickets, "update", lambda *a, **k: pytest.fail("field set ran"))
    rid = _saved(db, MACRO)
    for call in (lambda: replies.apply_saved_reply_actions(db, 1, "1", rid, None),
                 lambda: replies.get_rendered_saved_reply(db, 1, "1", rid, None)):  # refused before the email
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 403 and "assign" in e.value.detail
    db.expire_all()
    assert db.get(HDTicket, 1).assigned_agent is None
    assert db.query(HDTicketComment).count() == db.query(HDTicketTag).count() == 0
    # a macro without an assignment still runs for the same user
    res = replies.apply_saved_reply_actions(db, 1, "1", _saved(db, [{"action_type": "Add Comment", "value": "n"}]), None)
    assert [a["action_type"] for a in res["applied"]] == ["Add Comment"]


def test_real_permission_check_denies_a_role_less_user(db):
    from grc.models import GRCUser, Role, Tenant, UserRole, Permission, RolePermission
    eng = db.get_bind()
    for m in (Tenant, Role, UserRole, Permission, RolePermission):
        m.__table__.create(eng, checkfirst=True)
    assert replies._can_assign(db, GRCUser(id=77, email="agent@x")) is False
    assert replies._can_assign(db, None) is False


def test_apply_ignores_client_supplied_actions_and_checks_reply_scope(db):
    body = replies.ApplyActionsBody(saved_reply_id="5", actions=[{"action_type": "Assign Agent", "value": "x"}])
    assert not hasattr(body, "actions")
    with pytest.raises(HTTPException) as e:
        replies.apply_saved_reply_actions(db, 1, "1", "999", None)
    assert e.value.status_code == 404
    db.add(HDSavedReply(id=50, tenant_id=1, title="p", message="", scope="Personal",
                        actions=[{"action_type": "Add Comment", "value": "x"}]))
    db.commit()
    with pytest.raises(HTTPException) as e:
        replies.apply_saved_reply_actions(db, 1, "1", "50", None)  # not readable by this user
    assert e.value.status_code == 403


def test_bulk_reply_refuses_attachments_and_foreign_tickets(db, monkeypatch):
    sent = []
    monkeypatch.setattr(tickets, "_public_reply", lambda _db, tid, t, msg, sender: sent.append((t.id, msg)))
    for name in ("_notify", "_watchers", "_chat_reply"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    with pytest.raises(HTTPException) as e:
        tickets.bulk_reply(db, 1, ["1"], "hello", attachments=[{"name": "x.pdf"}])
    assert e.value.status_code == 400
    assert tickets.bulk_reply(db, 1, ["1", "2"], "hello")["ok"] is False  # #2 is tenant 2's
    assert sent == []
    db.add(HDTicket(id=3, tenant_id=1, subject="Printer"))
    db.commit()
    assert tickets.bulk_reply(db, 1, ["1", "3", "1"], "hello", sender="a@x") == \
        {"ok": True, "replied": 2, "failed": []}
    assert sent == [(1, "hello"), (3, "hello")]  # de-duplicated, order kept
