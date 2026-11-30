"""B25 PIR + B22 closure sign-off on a change: PIR validates its fields, is only
recordable in the Review stage, and is stamped server-side; completing a change
records a 'closure' governance approval that never masks the CAB approval.
Direct function calls on an in-memory SQLite (same harness as test_change_wireup).
"""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-change")  # change.py imports auth_router

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    HDTicket, HDApproval, HDApprovalVote, HDTicketStatus, HDSLATarget,
    HDServiceLevelAgreement, HDTicketPriority, AuditLog, GRCUser,
)
from grc.modules.helpdesk_native import approvals
from grc.modules.helpdesk_native import change as change_mod

TENANT = 1


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for m in (HDTicket, HDApproval, HDApprovalVote, HDTicketStatus, HDSLATarget,
              HDServiceLevelAgreement, HDTicketPriority, AuditLog, GRCUser):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _mk(db, state):
    t = HDTicket(tenant_id=TENANT, subject="chg", process="change", status_category="Open",
                 approval_state=state, raised_by="raiser@x.com")
    db.add(t)
    db.commit()
    return t


def _pir(**kw):
    base = {"outcome": "successful_with_issues", "objectives_met": True,
            "incidents_caused": 1, "lessons_learned": "  stage the DB step  "}
    return change_mod.PirBody(**{**base, **kw})


@pytest.mark.parametrize("bad", [{"outcome": "great"}, {"incidents_caused": -1},
                                 {"lessons_learned": "x" * (change_mod.RICH_MAX + 1)}])
def test_pir_body_rejects_bad_input(bad):
    with pytest.raises(ValidationError):
        _pir(**bad)


def test_pir_saved_in_review_with_server_stamp(db):
    t = _mk(db, "review")
    res = change_mod.save_pir(db, TENANT, t.id, _pir(), "reviewer@x.com")
    assert res["ok"]
    db.refresh(t)
    pir = json.loads(t.pir)
    assert pir["outcome"] == "successful_with_issues" and pir["objectives_met"] is True
    assert pir["incidents_caused"] == 1 and pir["lessons_learned"] == "stage the DB step"
    assert pir["reviewed_by"] == "reviewer@x.com" and pir["reviewed_at"]


@pytest.mark.parametrize("state", ["in_progress", "closed", "draft"])
def test_pir_only_in_review(db, state):
    t = _mk(db, state)
    with pytest.raises(HTTPException) as e:
        change_mod.save_pir(db, TENANT, t.id, _pir(), "reviewer@x.com")
    assert e.value.status_code == 400
    db.refresh(t)
    assert t.pir is None


def test_complete_records_closure_signoff_without_masking_cab(db):
    t = _mk(db, "review")
    cab = HDApproval(tenant_id=TENANT, ticket_id=t.id, kind="cab", required_quorum=3, state="approved")
    db.add(cab)
    db.commit()
    res = change_mod.complete_with_signoff(db, TENANT, t.id, "mgr@x.com", "  PIR reviewed  ")
    assert res["ok"] and res["closure_approval_id"]
    db.refresh(t)
    assert t.approval_state == "closed"
    closure = approvals.approval_detail(db, TENANT, t.id, kind="closure")
    assert closure["state"] == "approved" and closure["kind"] == "closure"
    assert closure["votes"][0]["approver"] == "mgr@x.com"
    assert closure["votes"][0]["comment"] == "PIR reviewed"
    assert approvals.approval_detail(db, TENANT, t.id)["kind"] == "cab"


def test_complete_outside_review_records_nothing(db):
    t = _mk(db, "in_progress")
    with pytest.raises(HTTPException):
        change_mod.complete_with_signoff(db, TENANT, t.id, "mgr@x.com")
    assert db.query(HDApproval).count() == 0


def test_plan_edit_blocked_once_finished_and_window_checked(db):
    from datetime import datetime, timedelta
    t = _mk(db, "approved")
    now = datetime.utcnow()
    assert change_mod.update_plan(db, TENANT, t.id, {"backout_plan": "restore snapshot"}, "a@x.com")["ok"]
    db.refresh(t)
    assert t.backout_plan == "restore snapshot"
    with pytest.raises(HTTPException):
        change_mod.update_plan(db, TENANT, t.id, {"planned_start": now, "planned_end": now - timedelta(hours=1)})
    # an aware (client "...Z") value is normalised to naive UTC and compares with the stored one
    from datetime import timezone
    assert change_mod.update_plan(db, TENANT, t.id, {"planned_start": now})["ok"]
    assert change_mod.update_plan(db, TENANT, t.id,
                                  {"planned_end": (now + timedelta(hours=2)).replace(tzinfo=timezone.utc)})["ok"]
    db.refresh(t)
    assert t.planned_end.tzinfo is None and t.planned_end > t.planned_start
    t.approval_state = "closed"
    db.commit()
    with pytest.raises(HTTPException):
        change_mod.update_plan(db, TENANT, t.id, {"backout_plan": "x"})
