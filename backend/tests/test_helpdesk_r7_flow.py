"""QA round 7 (flow): a fallback approver can always act, a submitted change's status follows
its CAB step, Assigned needs an assignee, and only a genuine agent response stamps first response."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r7-flow")

from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDApproval, HDApprovalChain, HDApprovalToken, HDApprovalVote, HDChangeCategory,
    HDChangeFreeze, HDChangeRiskMatrix, HDChangeType, HDEmailAccount, HDIncidentCategory, HDPriorityMatrix,
    HDProblemCategory, HDRoleMap, HDServiceLevelAgreement, HDSettings, HDSLATarget, HDStateTransition, HDTicket,
    HDTicketActivity, HDTicketCI, HDTicketPriority, HDTicketStatus, Permission, Role, RolePermission, Team,
    Tenant, UserRole, WorkflowNotification,
)
from grc.modules.itsm_integrations.models import ItsmDirectoryPerson
from grc.modules.helpdesk_native import (
    approvals, approver_resolve, change as change_mod, mail, portal, status_flow, tickets,
)
from hd_roles import ticket_role

T = 1
PLAN = "<p>Step 1: patch</p>"


def _engine(*models):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in models:
        m.__table__.create(engine)
    return sessionmaker(bind=engine)()


# ─── 1. a fallback approver can always act ───────────────────────────────────
@pytest.fixture
def adb(monkeypatch):
    db = _engine(GRCUser, Team, Role, UserRole, Permission, RolePermission, Tenant, HDRoleMap, HDTicket,
                 HDApproval, HDApprovalVote, HDApprovalChain, HDApprovalToken, WorkflowNotification, HDSettings,
                 HDEmailAccount, ItsmDirectoryPerson)
    for e in ("req@x", "settingsonly@x", "worker@x", "lead@x"):
        db.add(GRCUser(username=e.split("@")[0], email=e, display_name=e.split("@")[0].title()))
    db.flush()
    settings_only = ticket_role(db, name="Help Desk Admin", perms=("helpdesk:settings:manage",))
    db.add(UserRole(tenant_id=T, user_id=_uid(db, "settingsonly@x"), role_id=settings_only.id))
    db.commit()
    monkeypatch.setattr(mail, "send", lambda *a, **k: {"sent": True})
    monkeypatch.setattr(portal, "tenant_id", lambda db: T)
    yield db
    db.close()


def _uid(db, email):
    return db.query(GRCUser.id).filter(GRCUser.email == email).scalar()


def _request(db, team=None):
    t = HDTicket(tenant_id=T, subject="New Mailbox", process="service_request", raised_by="req@x",
                 agent_group_id=team)
    db.add(t)
    db.flush()
    return t


def test_fallback_skips_an_admin_who_cannot_open_tickets_and_says_when_nobody_can(adb):
    st = approver_resolve.request_stages(adb, T, _request(adb), "Line Manager")
    assert st[0]["users"] == [] and "nobody who can open tickets" in st[0]["note"]

    work = ticket_role(adb, name="Desk Admin")  # tickets view + edit
    adb.add(UserRole(tenant_id=T, user_id=_uid(adb, "worker@x"), role_id=work.id))
    hd = adb.query(Role).filter_by(name="Help Desk Admin").one()
    adb.add(UserRole(tenant_id=T, user_id=_uid(adb, "worker@x"), role_id=hd.id))
    adb.flush()
    st = approver_resolve.request_stages(adb, T, _request(adb), "Line Manager")
    assert st[0]["users"] == ["worker@x"] and "Help Desk admins approve instead" in st[0]["note"]

    team = Team(tenant_id=T, name="Desk", lead_user_id=_uid(adb, "lead@x"))  # a lead without ticket access
    adb.add(team)
    adb.flush()
    assert approver_resolve.request_stages(adb, T, _request(adb, team.id), "Line Manager")[0]["users"] == ["worker@x"]


def test_a_named_approver_without_portal_access_sees_and_signs_only_their_approval(adb):
    adb.add(ItsmDirectoryPerson(tenant_id=T, email="req@x", manager_email="lead@x"))  # lead@x holds no HD role
    mine = _request(adb)
    ap = approvals.open_approval(adb, T, mine, kind="request", opened_by="req@x",
                                 stages=approver_resolve.request_stages(adb, T, mine, "Line Manager"))
    other = _request(adb)
    other_ap = approvals.open_approval(adb, T, other, kind="request", opened_by="req@x")  # not staged: tenant-wide
    adb.commit()

    listed = lambda email, perm: [a["id"] for a in portal.portal_my_approvals(db=adb, email=email, _=perm)["approvals"]]
    assert listed("lead@x", False) == [ap.id]                # named-only: never the tenant-wide one
    assert other_ap.id in listed("worker@x", True)           # the portal permission keeps the old scope
    assert listed("worker@x", False) == []

    body = portal.PortalVote(decision="approve")
    with pytest.raises(HTTPException) as e:
        portal.portal_vote(other_ap.id, body, db=adb, email="lead@x", _=False)
    assert e.value.status_code == 404 and "isn't waiting on you" in e.value.detail
    assert portal.portal_vote(ap.id, body, db=adb, email="lead@x", _=False)["state"] == "approved"


# ─── 2/4. change status follows CAB; Assigned needs an assignee; first response ─
@pytest.fixture
def sdb():
    db = _engine(HDTicket, HDTicketStatus, HDTicketActivity, HDStateTransition, HDApproval, HDApprovalVote,
                 HDChangeType, HDChangeRiskMatrix, HDSLATarget, HDServiceLevelAgreement, HDTicketPriority,
                 HDPriorityMatrix, HDTicketCI, HDRoleMap, HDChangeFreeze, AuditLog, GRCUser,
                 HDIncidentCategory, HDProblemCategory, HDChangeCategory)
    rows = [("Draft", "Open", "change", 0), ("Assess", "Open", "change", 1), ("Authorise", "Open", "change", 2),
            ("Scheduled", "Open", "change", 3), ("New", "Open", "shared", 0), ("Assigned", "Open", "incident", 1),
            ("In Progress", "Open", "incident", 2), ("On Hold", "Paused", "shared", 3),
            ("Cancelled", "Resolved", "shared", 6)]
    db.add_all([HDTicketStatus(tenant_id=T, label_agent=l, category=c, process=p, order=o, enabled=True)
                for l, c, p, o in rows])
    db.add(HDChangeType(tenant_id=T, code="normal", name="Normal", requires_cab=True))
    db.commit()
    yield db
    db.close()


def _st(db, label):
    return db.query(HDTicketStatus).filter_by(label_agent=label).one()


def _ticket(db, label="New", **kw):
    st = _st(db, label)
    t = HDTicket(tenant_id=T, subject="x", status_id=st.id, status_category=st.category,
                 created_at=datetime.utcnow(), **kw)
    db.add(t)
    db.commit()
    return t


def test_submitting_a_normal_change_moves_its_status_to_the_cab_step(sdb):
    t = _ticket(sdb, "Draft", process="change", approval_state="draft", change_type="normal",
                raised_by="raiser@x", planned_start=datetime(2026, 12, 5, 5), planned_end=datetime(2026, 12, 5, 8),
                implementation_plan=PLAN, backout_plan=PLAN)
    assert change_mod.submit_and_route(sdb, T, t.id, "raiser@x")["approval_state"] == "pending_approval"
    sdb.refresh(t)
    assert t.status.label_agent == "Authorise"   # list, field and reports read this, the header the state


def test_boot_heal_moves_a_change_left_in_draft_after_submit(sdb):
    stuck = _ticket(sdb, "Draft", process="change", approval_state="pending_approval")
    fresh = _ticket(sdb, "Draft", process="change", approval_state="draft")
    assert change_mod.heal_lifecycle_status(sdb, T) == 1
    sdb.refresh(stuck), sdb.refresh(fresh)
    assert (stuck.status.label_agent, fresh.status.label_agent) == ("Authorise", "Draft")


def test_assigned_needs_an_assignee_on_both_status_paths(sdb):
    t = _ticket(sdb, process="incident")
    for res in (tickets.set_status(sdb, T, str(t.id), "Assigned"),
                tickets.update(sdb, T, str(t.id), {"status": "Assigned"})):
        assert res["ok"] is False and res["error"].startswith("Pick an assignee first")
    assert "Assigned" not in [s["name"] for s in status_flow.next_statuses(sdb, T, t)]  # the picker hides it
    t.assigned_agent = "agent@x"
    sdb.commit()
    assert tickets.set_status(sdb, T, str(t.id), "Assigned")["ok"]
    sdb.refresh(t)
    assert t.first_responded_on is None          # owning a ticket is not answering it


def test_only_a_genuine_agent_response_stamps_first_response(sdb):
    cancelled = _ticket(sdb, process="incident")
    assert tickets.set_status(sdb, T, str(cancelled.id), "Cancelled")["ok"]
    held = _ticket(sdb, process="incident")
    assert tickets.set_status(sdb, T, str(held.id), "On Hold")["ok"]
    sdb.refresh(cancelled), sdb.refresh(held)
    assert cancelled.first_responded_on is None and held.first_responded_on is None

    worked = _ticket(sdb, process="incident", assigned_agent="agent@x")
    assert tickets.update(sdb, T, str(worked.id), {"status": "In Progress"})["ok"]
    sdb.refresh(worked)
    assert worked.first_responded_on is not None

    resolved = _ticket(sdb, "In Progress", process="incident", assigned_agent="agent@x")
    sdb.add(HDTicketStatus(tenant_id=T, label_agent="Resolved", category="Resolved", process="shared",
                           order=4, enabled=True))
    sdb.commit()
    assert tickets.resolve(sdb, T, str(resolved.id), "Solved (permanently)", "Patched the server.")["ok"]
    sdb.refresh(resolved)
    assert resolved.first_responded_on is not None   # the agent's resolution notes answer the requester
