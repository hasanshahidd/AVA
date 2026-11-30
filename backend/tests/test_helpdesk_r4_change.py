"""QA round 4, change fixer: datetimes are UTC end to end, a change window and contract
dates must be in order, a Normal/Emergency change needs its plans before submit, the CAB
panel names its roles, the ticket status follows the change lifecycle, a converted
problem inherits the priority, and contract value / bulk-import rows are validated."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r4-change")

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from grc.models import HDTicketLinkStamp  # r14 G2: who-linked stamps
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDApproval, HDChangeFreeze, HDApprovalVote, HDChangeRiskMatrix, HDChangeType,
    HDPriorityMatrix, HDRoleMap, HDServiceLevelAgreement, HDSLATarget, HDStateTransition,
    HDTicket, HDTicketActivity, HDTicketCI, HDTicketPriority, HDTicketStatus,
    HDIncidentCategory, HDProblemCategory, HDChangeCategory,
)
from grc.modules.helpdesk_native import approvals, change as change_mod, tickets
from grc.modules.helpdesk_native.common import iso
from grc.modules.helpdesk_native.convert import convert_ticket

TENANT = 1
PKT = timezone(timedelta(hours=5))
PLAN = "<p>Step 1: patch</p>"


# ─── #3 datetimes ────────────────────────────────────────────────────────────
def test_iso_marks_naive_as_utc_converts_aware_and_keeps_dates():
    assert iso(datetime(2026, 12, 5, 5, 0)) == "2026-12-05T05:00:00Z"          # legacy naive row = UTC
    assert iso(datetime(2026, 12, 5, 10, 0, tzinfo=PKT)) == "2026-12-05T05:00:00Z"
    assert iso(date(2026, 12, 5)) == "2026-12-05"
    assert iso(None) is None


def test_as_dt_stores_naive_utc_and_rejects_garbage():
    assert tickets._as_dt("2026-12-05T10:00:00+05:00") == datetime(2026, 12, 5, 5, 0)
    assert tickets._as_dt("2026-12-05T05:00:00.000Z") == datetime(2026, 12, 5, 5, 0)
    assert tickets._as_dt("2026-12-05T05:00:00") == datetime(2026, 12, 5, 5, 0)  # no offset = UTC
    assert tickets._as_dt(datetime(2026, 12, 5, 10, tzinfo=PKT)).tzinfo is None
    with pytest.raises(HTTPException) as e:
        tickets._as_dt("next tuesday")
    assert e.value.status_code == 400


# ─── #4a window order ────────────────────────────────────────────────────────
@pytest.mark.parametrize("end", ["2026-12-05T08:00:00Z", "2026-12-05T10:00:00Z"])
def test_planned_end_not_after_start_is_400(end):
    with pytest.raises(HTTPException) as e:
        tickets._extension_kwargs({"planned_start": "2026-12-05T10:00:00Z", "planned_end": end})
    assert e.value.status_code == 400 and "after" in e.value.detail


def test_planned_window_in_order_is_kept():
    out = tickets._extension_kwargs({"planned_start": "2026-12-05T10:00:00+05:00",
                                     "planned_end": "2026-12-05T13:00:00+05:00"})
    assert (out["planned_start"], out["planned_end"]) == (datetime(2026, 12, 5, 5), datetime(2026, 12, 5, 8))


# ─── #9 submit readiness (pure) ──────────────────────────────────────────────
def _ch(**kw):
    base = dict(change_type="normal", planned_start=None, planned_end=None,
                implementation_plan=None, backout_plan=None)
    return SimpleNamespace(**{**base, **kw})


def test_normal_change_lists_everything_missing():
    assert change_mod.missing_for_submit(_ch()) == [
        "a planned window (start and end)", "an implementation plan", "a backout plan"]
    # an editor-empty plan counts as missing, and half a window is not a window
    assert len(change_mod.missing_for_submit(_ch(change_type="emergency", implementation_plan="<p></p>",
                                                 planned_start=datetime(2026, 12, 5)))) == 3


def test_standard_or_complete_change_is_ready():
    assert change_mod.missing_for_submit(_ch(change_type="standard")) == []
    full = _ch(planned_start=datetime(2026, 12, 5), planned_end=datetime(2026, 12, 6),
               implementation_plan=PLAN, backout_plan="restore snapshot")
    assert change_mod.missing_for_submit(full) == []


def test_lifecycle_status_prefers_change_process_and_known_alias():
    rows = [SimpleNamespace(id=1, label_agent="Approved", process="shared"),
            SimpleNamespace(id=2, label_agent="Approved", process="change"),
            SimpleNamespace(id=3, label_agent="Implementing", process="change")]
    assert change_mod.lifecycle_status(rows, "approved").id == 2
    assert change_mod.lifecycle_status(rows, "in_progress").id == 3
    assert change_mod.lifecycle_status(rows, "scheduled") is None
    assert change_mod.lifecycle_status(rows, "draft") is None


# ─── #9 DB: submit, CAB roles, status follows the lifecycle ──────────────────
@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketStatus, HDTicketActivity, HDStateTransition, HDApproval, HDApprovalVote,
              HDChangeType, HDChangeRiskMatrix, HDSLATarget, HDServiceLevelAgreement, HDTicketPriority,
              HDPriorityMatrix, HDTicketCI, HDRoleMap, HDChangeFreeze, AuditLog, GRCUser,
              HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDTicketLinkStamp):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    draft = HDTicketStatus(tenant_id=TENANT, label_agent="Draft", category="Open", process="change", enabled=True, order=0)
    pend = HDTicketStatus(tenant_id=TENANT, label_agent="Pending Approval", category="Paused", process="change", enabled=True, order=1)
    s.add_all([draft, pend,
               HDTicketStatus(tenant_id=TENANT, label_agent="Approved", category="Open", process="change", enabled=True, order=2),
               HDChangeType(tenant_id=TENANT, code="normal", name="Normal", requires_cab=True),
               HDRoleMap(tenant_id=TENANT, code="ROLE-CHGMGR", name="Change Manager")])
    s.commit()
    yield s
    s.close()


def _mk_change(db, **kw):
    st = db.query(HDTicketStatus).filter_by(label_agent="Draft").one()
    t = HDTicket(tenant_id=TENANT, subject="chg", process="change", approval_state="draft",
                 change_type="normal", raised_by="raiser@x.com", status_id=st.id,
                 status_category="Open", created_at=datetime.utcnow(), **kw)
    db.add(t)
    db.commit()
    return t


def test_submit_without_plans_is_a_friendly_400_and_stays_draft(db):
    t = _mk_change(db)
    with pytest.raises(HTTPException) as e:
        change_mod.submit_and_route(db, TENANT, t.id, "raiser@x.com")
    assert e.value.status_code == 400
    assert e.value.detail.startswith("Before this change can be submitted for approval, add a planned window")
    assert "an implementation plan and a backout plan" in e.value.detail
    db.refresh(t)
    assert t.approval_state == "draft" and db.query(HDApproval).count() == 0


def test_ready_change_opens_cab_names_roles_and_status_follows(db):
    t = _mk_change(db, planned_start=datetime(2026, 12, 5, 5), planned_end=datetime(2026, 12, 5, 8),
                   implementation_plan=PLAN, backout_plan=PLAN)
    res = change_mod.submit_and_route(db, TENANT, t.id, "raiser@x.com")
    assert res["approval_state"] == "pending_approval"
    db.refresh(t)
    assert t.status.label_agent == "Pending Approval"      # header no longer says Draft

    change_mod.vote(db, TENANT, t.id, "cm@x.com", "approve", role="ROLE-CHGMGR")
    d = approvals.approval_detail(db, TENANT, t.id)
    assert d["required_roles"] == [
        {"code": "ROLE-CHGMGR", "name": "Change Manager", "met": True},   # from Governance → Roles
        {"code": "ROLE-SVCOWN", "name": "Service Owner", "met": False},   # default name
    ]
    assert d["votes"][0]["role_name"] == "Change Manager"
    assert (d["approve_count"], d["required_quorum"]) == (1, 3)

    change_mod.vote(db, TENANT, t.id, "so@x.com", "approve", role="ROLE-SVCOWN")
    change_mod.vote(db, TENANT, t.id, "te@x.com", "approve")
    db.refresh(t)
    assert t.approval_state == "approved" and t.status.label_agent == "Approved"


def test_raiser_still_cannot_vote(db):
    t = _mk_change(db, planned_start=datetime(2026, 12, 5, 5), planned_end=datetime(2026, 12, 5, 8),
                   implementation_plan=PLAN, backout_plan=PLAN)
    change_mod.submit_and_route(db, TENANT, t.id, "raiser@x.com")
    with pytest.raises(HTTPException) as e:
        change_mod.vote(db, TENANT, t.id, "RAISER@x.com", "approve")
    assert "segregation of duties" in e.value.detail


def test_role_names_fall_back_to_readable_code(db):
    assert approvals.role_names(db, TENANT, ["ROLE-NET-OPS", "ROLE-SVCOWN"]) == {
        "ROLE-NET-OPS": "Net Ops", "ROLE-SVCOWN": "Service Owner"}


# ─── M6 convert inherits the priority ────────────────────────────────────────
def test_converted_problem_inherits_priority_and_matching_impact_urgency(db):
    p2 = HDTicketPriority(tenant_id=TENANT, name="P2 – High", level="High", code="P2")
    db.add(p2)
    db.flush()
    db.add(HDPriorityMatrix(tenant_id=TENANT, impact="Medium", urgency="High", priority_id=p2.id))
    inc = HDTicket(tenant_id=TENANT, subject="VPN drops", process="incident", priority_id=p2.id)
    db.add(inc)
    db.commit()
    prb = db.get(HDTicket, int(convert_ticket(db, TENANT, str(inc.id), "problem", "agent@x.com")["name"]))
    assert prb.priority_id == p2.id
    assert (prb.impact, prb.urgency) == ("medium", "high")   # the tenant's own cell for P2


def test_converted_problem_keeps_source_impact_urgency(db):
    p3 = HDTicketPriority(tenant_id=TENANT, name="P3 – Medium", level="Medium", code="P3")
    db.add(p3)
    db.flush()
    inc = HDTicket(tenant_id=TENANT, subject="x", process="incident", priority_id=p3.id,
                   impact="low", urgency="high")
    db.add(inc)
    db.commit()
    prb = db.get(HDTicket, int(convert_ticket(db, TENANT, str(inc.id), "problem")["name"]))
    assert (prb.priority_id, prb.impact, prb.urgency) == (p3.id, "low", "high")
