"""Resolve dialog backend: required code + notes, saved in the same commit as the status
change, and nothing saved when the transition is refused."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-resolve")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDTicket, HDTicketStatus
from grc.modules.helpdesk_native import tickets


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicketStatus, HDTicket):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        HDTicketStatus(tenant_id=1, label_agent="Resolved", category="Resolved", process="shared", enabled=True, order=5),
        HDTicketStatus(tenant_id=1, label_agent="Fulfilled", category="Resolved", process="service_request", enabled=True, order=5),
    ])
    s.add(HDTicket(tenant_id=1, subject="VPN", process="incident"))
    s.add(HDTicket(tenant_id=1, subject="Laptop", process="service_request"))
    s.commit()
    yield s
    s.close()


def _fake_set_status(ok, seen):
    def fake(db, tid, name, label, actor_email=None, system=False):
        seen.append(label)
        if not ok:
            return {"ok": False, "error": "illegal transition"}
        db.commit()
        return {"ok": True}
    return fake


def test_resolve_saves_code_and_notes_with_the_process_resolved_status(db, monkeypatch):
    seen = []
    monkeypatch.setattr(tickets, "set_status", _fake_set_status(True, seen))
    assert tickets.resolve(db, 1, "2", "Request fulfilled", "Shipped the laptop") == \
        {"ok": True, "status": "Fulfilled", "notified": None}
    assert tickets.resolve(db, 1, "1", "Solved (workaround)", "Restarted VPN")["status"] == "Resolved"
    db.expire_all()
    t = db.get(HDTicket, 1)
    assert (t.resolution_code, t.resolution_details) == ("Solved (workaround)", "Restarted VPN")
    assert seen == ["Fulfilled", "Resolved"]


def test_refused_transition_saves_nothing(db, monkeypatch):
    monkeypatch.setattr(tickets, "set_status", _fake_set_status(False, []))
    assert tickets.resolve(db, 1, "1", "Duplicate", "dup of #7")["ok"] is False
    db.expire_all()
    assert db.get(HDTicket, 1).resolution_code is None


def test_already_resolved_is_not_overwritten(db, monkeypatch):
    t = db.get(HDTicket, 1)
    t.status_category, t.resolution_code = "Resolved", "Duplicate"
    db.commit()
    monkeypatch.setattr(tickets, "set_status", _fake_set_status(True, []))
    assert tickets.resolve(db, 1, "1", "Not reproducible", "again")["error"] == "already resolved"
    db.expire_all()
    assert db.get(HDTicket, 1).resolution_code == "Duplicate"


def test_failed_requester_reply_keeps_the_resolve(db, monkeypatch):
    monkeypatch.setattr(tickets, "set_status", _fake_set_status(True, []))
    def boom(*a, **k):
        raise RuntimeError("db hiccup")
    monkeypatch.setattr(tickets, "reply", boom)
    res = tickets.resolve(db, 1, "1", "Duplicate", "dup of #7", notify_requester=True)
    assert res["ok"] is True and res["notified"] is False
    db.expire_all()
    assert db.get(HDTicket, 1).resolution_code == "Duplicate"


def test_code_and_notes_are_required(db):
    assert tickets.resolve(db, 1, "1", "Made up", "x")["error"] == "pick a resolution code"
    assert tickets.resolve(db, 1, "1", "Duplicate", "   ")["error"] == "resolution notes are required"
    assert tickets.resolve(db, 1, "99", "Duplicate", "x")["error"] == "not found"
