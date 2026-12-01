"""Requester reopen (resolved, within the window, reason required) and cancel (open
requests only, withdraws pending approvals), both raiser-only via the portal's
own-ticket check."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-portal-reopen")

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    HDApproval, HDCommunication, HDSettings, HDStateTransition, HDTicket, HDTicketActivity, HDTicketStatus,
)
from grc.modules.helpdesk_native import portal, tickets


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDSettings, HDTicketStatus, HDTicket, HDCommunication, HDTicketActivity, HDApproval, HDStateTransition):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", enabled=True, order=1),
               HDTicketStatus(tenant_id=1, label_agent="Resolved", category="Resolved", enabled=True, order=5),
               HDTicketStatus(tenant_id=1, label_agent="Closed", category="Resolved", enabled=True, order=9)])
    s.flush()
    now = datetime.utcnow()
    s.add_all([
        HDTicket(tenant_id=1, subject="Fresh", raised_by="req@x", status_id=2, status_category="Resolved",
                 resolution_date=now - timedelta(days=2)),
        HDTicket(tenant_id=1, subject="Stale", raised_by="req@x", status_id=2, status_category="Resolved",
                 resolution_date=now - timedelta(days=portal.REOPEN_DAYS + 1)),
        HDTicket(tenant_id=1, subject="Open one", raised_by="req@x", status_id=1, status_category="Open"),
    ])
    s.flush()
    s.add(HDApproval(tenant_id=1, ticket_id=3, kind="request", state="pending", required_quorum=1))
    s.commit()
    monkeypatch.setattr(tickets.sla, "recompute", lambda *a, **k: None)
    for name in ("_emit", "_watchers", "_event"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    monkeypatch.setattr(portal, "hd_audit", lambda *a, **k: None)
    yield s
    s.close()


def _own(db, name, email="req@x"):
    return portal._own_ticket(db, 1, name, email)


def test_only_the_raiser_can_act(db):
    with pytest.raises(HTTPException) as e:
        _own(db, "1", "someone@else")
    assert e.value.status_code == 404


def test_reopen_within_window(db):
    res = portal.reopen_request(db, 1, _own(db, "1"), "still broken", "req@x")
    assert res == {"ok": True, "status": "Open"}
    db.expire_all()
    t = db.get(HDTicket, 1)
    assert t.status_category == "Open" and t.resolution_date is None
    msg = db.query(HDCommunication).filter_by(reference_ticket_id=1).one()
    assert (msg.sent_or_received, msg.sender) == ("Received", "req@x") and "still broken" in msg.content


def test_reopen_rules(db):
    with pytest.raises(HTTPException, match="more than"):
        portal.reopen_request(db, 1, _own(db, "2"), "again", "req@x")
    with pytest.raises(HTTPException, match="Only a resolved"):
        portal.reopen_request(db, 1, _own(db, "3"), "again", "req@x")
    with pytest.raises(HTTPException, match="why"):
        portal.reopen_request(db, 1, _own(db, "1"), "  ", "req@x")
    assert portal.reopen_deadline(db.get(HDTicket, 3)) is None


def test_reply_on_stale_resolved_request_is_refused(db, monkeypatch):
    monkeypatch.setattr(portal, "tenant_id", lambda db: 1)
    with pytest.raises(HTTPException, match="more than"):
        portal.reply_request("2", portal.RequestReply(content="hi"), db=db, email="req@x")


def test_cancel_open_request(db):
    res = portal.cancel_request(db, 1, _own(db, "3"), "not needed", "req@x")
    assert res == {"ok": True, "status": "Cancelled"}  # r16: ends Cancelled (created for this tenant), not Closed
    db.expire_all()
    t = db.get(HDTicket, 3)
    assert (t.status_category, t.resolution_code) == ("Resolved", "Cancelled by requester")
    assert t.cancelled_on is not None and t.resolution_date is None
    assert db.query(HDApproval).one().state == "cancelled"
    with pytest.raises(HTTPException, match="already"):
        portal.cancel_request(db, 1, _own(db, "3"), "", "req@x")
