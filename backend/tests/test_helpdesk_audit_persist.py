"""Regression: the request session is rolled back after every endpoint
(db.release_after_endpoint), so an audit row written AFTER the function's last commit was
silently discarded (ticket status changes, replies, deletes, mailbox changes, ...)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-audit")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, GRCUser, HDTicket, HDTicketStatus
from grc.modules.helpdesk_native import tickets


def test_status_change_audit_survives_the_request_end_rollback(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, HDTicketStatus, HDTicket, AuditLog):
        m.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add_all([HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", enabled=True),
                HDTicketStatus(tenant_id=1, label_agent="Closed", category="Closed", enabled=True)])
    db.add(HDTicket(tenant_id=1, subject="x", process="incident"))
    db.commit()
    monkeypatch.setattr(tickets, "transition_allowed", lambda *a, **k: (True, None))
    monkeypatch.setattr(tickets, "_apply_status_change", lambda db, tid, t, s: setattr(t, "status_id", s.id))
    monkeypatch.setattr(tickets, "_emit_status", lambda *a, **k: None)

    assert tickets.set_status(db, 1, "1", "Closed", actor_email="a@x")["ok"] is True
    db.rollback()  # what release_after_endpoint does when the endpoint returns
    assert db.query(AuditLog).count() == 1
