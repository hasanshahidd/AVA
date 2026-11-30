"""Ticket-page redesign (rd-ticket): changing a ticket's priority on the SLA card re-times its deadlines, so the
server recomputes the SLA on a priority edit (a status edit already does; the same priority does nothing)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rd-ticket")

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, HDTicket, HDTicketActivity, HDTicketPriority, HDTicketStatus
from grc.modules.helpdesk_native import tickets

T = 1


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketStatus, HDTicketActivity, HDTicketPriority, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicketPriority(tenant_id=T, name="P2 – High", level="High", code="P2", rank=2),
               HDTicketPriority(tenant_id=T, name="P3 – Medium", level="Medium", code="P3", rank=3),
               HDTicketStatus(tenant_id=T, label_agent="In Progress", category="Open", process="incident", order=1, enabled=True)])
    s.commit()
    for name in ("_notify", "_emit", "_event", "_emit_status", "_watchers"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    monkeypatch.setattr(tickets.assignment, "route_to_team", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(tickets.sla, "recompute", lambda db_, t, **k: calls.append((t.priority_id, k)))
    s.calls = calls
    yield s
    s.close()


def _ticket(db):
    st = db.query(HDTicketStatus).one()
    p3 = db.query(HDTicketPriority).filter_by(code="P3").one()
    t = HDTicket(tenant_id=T, subject="VPN down", process="incident", status_id=st.id, status_category="Open",
                 priority_id=p3.id, created_at=datetime.utcnow())
    db.add(t)
    db.commit()
    return t


def test_a_new_priority_retimes_the_sla(db):
    t = _ticket(db)
    p2 = db.query(HDTicketPriority).filter_by(code="P2").one()
    assert tickets.update(db, T, str(t.id), {"priority": "P2 – High"})["ok"]
    assert db.calls == [(p2.id, {"prev_status_category": "Open"})]


def test_the_same_priority_does_not_recompute(db):
    t = _ticket(db)
    assert tickets.update(db, T, str(t.id), {"priority": "P3 – Medium"})["ok"]
    assert db.calls == []


def test_other_edits_do_not_recompute(db):
    t = _ticket(db)
    assert tickets.update(db, T, str(t.id), {"contact": "a@b.co"})["ok"]
    assert db.calls == []


def test_an_sla_error_never_blocks_the_priority_edit(db, monkeypatch):
    t = _ticket(db)
    def boom(*a, **k):
        raise RuntimeError("no policy tables")
    monkeypatch.setattr(tickets.sla, "recompute", boom)
    assert tickets.update(db, T, str(t.id), {"priority": "P2 – High"})["ok"]
    assert db.get(HDTicket, t.id).priority.code == "P2"
