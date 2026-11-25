"""Watchers: bell + email fan-out to everyone following a ticket, never the actor, and the
ticket hooks (public reply, customer reply, status change / resolve) that trigger it."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-watchers")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDCommunication, HDSettings, HDTicket, HDTicketActivity, HDTicketComment, HDTicketStatus,
    HDTicketWatcher, WorkflowNotification,
)
from grc.modules.helpdesk_native import mail, tickets, watchers


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, HDSettings, HDTicketStatus, HDTicket, HDTicketWatcher, WorkflowNotification,
              HDCommunication, HDTicketComment, HDTicketActivity):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([GRCUser(username=u, email=f"{u}@x") for u in ("alice", "bob", "carol")])
    s.add(HDTicket(tenant_id=1, subject="VPN down", raised_by="carol@x"))
    s.add(HDTicket(tenant_id=2, subject="Other tenant"))
    s.flush()
    s.add_all([HDTicketWatcher(tenant_id=1, ticket_id=1, email=e) for e in ("alice@x", "bob@x", "boss@outside.io")])
    s.add(HDTicketWatcher(tenant_id=2, ticket_id=2, email="alice@x"))
    s.commit()
    # capture mail recipients; keep the heavy collaborators out of the unit
    sent = []
    monkeypatch.setattr(mail, "send", lambda db, tid, to, subj, body, **k: sent.append(list(to)) or {"sent": True})
    for name in ("_notify", "_emit", "hd_audit"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    monkeypatch.setattr(tickets, "_event", lambda *a, **k: None)
    s.sent = sent
    yield s
    s.close()


def _bells(db):
    return sorted(db.query(GRCUser.email).join(WorkflowNotification, WorkflowNotification.user_id == GRCUser.id)
                  .filter(WorkflowNotification.tenant_id == 1).all())


def test_watchers_get_bell_and_email_but_not_the_actor(db):
    t = db.get(HDTicket, 1)
    watchers.notify_watchers(db, 1, t, "new reply", "BOB@x")
    assert _bells(db) == [("alice@x",)]                       # bob acted; outsider has no account
    assert db.sent == [["alice@x", "boss@outside.io"]]          # colleague by email still mailed


def test_no_watchers_no_notification(db):
    db.query(HDTicketWatcher).delete()
    db.commit()
    watchers.notify_watchers(db, 1, db.get(HDTicket, 1), "resolved", "alice@x")
    assert _bells(db) == [] and db.sent == []


def test_public_reply_notifies_watchers_internal_note_does_not(db):
    tickets.reply(db, 1, "1", {"content": "on it", "internal": True}, sender="alice@x")
    assert _bells(db) == []
    tickets.reply(db, 1, "1", {"content": "fixed?"}, sender="alice@x")
    assert _bells(db) == [("bob@x",)]


def test_customer_reply_notifies_watchers(db):
    tickets.receive_customer_reply(db, 1, "1", "still broken", sender="carol@x")
    assert _bells(db) == [("alice@x",), ("bob@x",)]


def test_status_change_and_resolve_notify_watchers(db, monkeypatch):
    monkeypatch.setattr(tickets.sla, "recompute", lambda *a, **k: None)
    db.add_all([HDTicketStatus(tenant_id=1, label_agent="In Progress", category="Open"),
                HDTicketStatus(tenant_id=1, label_agent="Resolved", category="Resolved")])
    db.commit()
    monkeypatch.setattr(tickets, "transition_allowed", lambda *a, **k: (True, None))
    assert tickets.set_status(db, 1, "1", "In Progress", actor_email="alice@x")["ok"]
    assert tickets.set_status(db, 1, "1", "Resolved", actor_email="alice@x")["ok"]
    subjects = sorted(n.subject for n in db.query(WorkflowNotification).all())
    assert subjects == ["Ticket #1: resolved", "Ticket #1: status changed to In Progress"]
    assert _bells(db) == [("bob@x",), ("bob@x",)]
