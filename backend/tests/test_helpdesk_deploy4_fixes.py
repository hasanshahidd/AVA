"""Deploy 4 production findings: closed change still waiting for approval (B1)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-deploy4")

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDApproval, HDTicket
from grc.modules.helpdesk_native import approvals


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDApproval):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


# ─── B1: a closed / cancelled change shows its end, its approval is withdrawn ──
@pytest.mark.parametrize("process,code,cancelled_on,want", [
    ("change", "Cancelled by requester", None, "cancelled"),
    ("change", None, datetime(2026, 11, 30), "cancelled"),
    ("change", "Solved (permanently)", None, "closed"),
    ("service_request", "Solved (permanently)", None, "withdrawn"),
])
def test_ended_state(process, code, cancelled_on, want):
    t = SimpleNamespace(process=process, resolution_code=code, cancelled_on=cancelled_on)
    assert approvals.ended_state(t) == want


def _change(db, cat, state, code=None):
    t = HDTicket(tenant_id=1, subject="Patch", process="change", status_category=cat,
                 approval_state=state, resolution_code=code)
    db.add(t)
    db.flush()
    db.add(HDApproval(tenant_id=1, ticket_id=t.id, kind="cab", required_quorum=1, state="pending"))
    db.commit()
    return t


def test_heal_ends_closed_pending_change_and_keeps_open_one(db):
    closed = _change(db, "Resolved", "pending_approval", "Cancelled by requester")
    open_ = _change(db, "Open", "pending_approval")
    assert approvals.heal_ended_pending(db, 1) == 1
    db.expire_all()
    assert closed.approval_state == "cancelled"
    states = {a.ticket_id: a.state for a in db.query(HDApproval).all()}
    assert states == {closed.id: "withdrawn", open_.id: "pending"}
    assert open_.approval_state == "pending_approval"
    assert approvals.heal_ended_pending(db, 1) == 0  # idempotent
