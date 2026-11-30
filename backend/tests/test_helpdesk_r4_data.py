"""Round-4 data fixes: approval-chain validation (#7), named request approvers (#12),
duplicate categories (#10) and one live SLA-breach definition (#11)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r4-data")

from collections import Counter
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDApproval, HDApprovalChain, HDApprovalToken, HDApprovalVote, HDEmailAccount,
    HDEscalationFiring, HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDRoleMap, HDSettings,
    HDTicket, Permission, Role, RolePermission, Team, Tenant, UserRole, WorkflowNotification,
)
from hd_roles import ticket_role
from grc.modules.itsm_integrations.models import ItsmDirectoryPerson
from grc.modules.helpdesk_native import (
    approval_chain_rules as rules, approval_chains, approvals, approver_resolve, category_dedupe, dashboard,
    itsm_seed, mail, notify, sla_state, sla_watch,
)

NOW = datetime(2026, 11, 29, 12, 0)


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, Team, Role, UserRole, HDRoleMap, HDTicket, HDApproval, HDApprovalVote, HDApprovalChain,
              HDApprovalToken, WorkflowNotification, HDSettings, HDEmailAccount, ItsmDirectoryPerson,
              HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDEscalationFiring,
              Tenant, Permission, RolePermission):
        m.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    users = {e: GRCUser(username=e.split("@")[0], email=e, display_name=e.split("@")[0].title())
             for e in ("req@x", "mgr@x", "hd@x", "admin@x", "cm@x", "gone@x")}
    users["gone@x"].is_active = False
    db.add_all(users.values())
    # r7: a fallback approver must be able to work tickets (workable.py), as these roles can
    roles = {n: ticket_role(db, name=n) for n in ("Help Desk Admin", "Change Manager")}
    roles["Administrator"] = Role(name="Administrator")
    db.add_all(roles.values())
    db.flush()
    db.add_all([UserRole(tenant_id=1, user_id=users["hd@x"].id, role_id=roles["Help Desk Admin"].id),
                UserRole(tenant_id=1, user_id=users["admin@x"].id, role_id=roles["Administrator"].id),
                UserRole(tenant_id=1, user_id=users["cm@x"].id, role_id=roles["Change Manager"].id),
                HDRoleMap(tenant_id=1, code="ROLE-CHGMGR", name="Change Manager", rbac_preset="Change Manager"),
                HDRoleMap(tenant_id=1, code="ROLE-DPO", name="Data Protection Officer", rbac_preset=None)])
    db.commit()
    monkeypatch.setattr(mail, "send", lambda *a, **k: {"sent": True})
    yield db, users
    db.close()


def _stage(roles=(), users=(), quorum=1):
    return {"role_codes": list(roles), "users": list(users), "quorum": quorum}


def _err(fn):
    with pytest.raises(HTTPException) as e:
        fn()
    assert e.value.status_code == 422
    return e.value.detail


# ─── #7 approval chain validation ────────────────────────────────────────────
def test_chain_rejects_unknown_role_inactive_user_and_unreachable_quorum(env):
    db, _ = env
    assert "is not a role" in _err(lambda: rules.validate(db, 1, [_stage(["ROLE-FAKE"])], False))
    assert "not an active user" in _err(lambda: rules.validate(db, 1, [_stage(users=["nobody@x"])], False))
    assert "not an active user" in _err(lambda: rules.validate(db, 1, [_stage(users=["gone@x"])], False))
    msg = _err(lambda: rules.validate(db, 1, [_stage(users=["mgr@x", "hd@x", "cm@x"], quorum=5)], False))
    assert "needs 5 approvals but has only 3" in msg
    rules.validate(db, 1, [_stage(["ROLE-CHGMGR"], ["mgr@x"], quorum=2)], True)  # cm@x via the role + mgr@x


def test_unsatisfiable_chain_saves_disabled_but_refuses_to_activate(env):
    db, _ = env
    stages = [_stage(["ROLE-DPO"])]  # a real role with nobody mapped to it
    rules.validate(db, 1, stages, False)
    assert "Data Protection Officer has no users mapped" in _err(lambda: rules.validate(db, 1, stages, True))
    same = [_stage(users=["mgr@x"]), _stage(users=["mgr@x"])]  # one person can't sign two stages
    assert "more than one stage" in _err(lambda: rules.validate(db, 1, same, True))


def test_can_staff_matches_distinct_people_across_stages():
    assert rules.can_staff([{"a", "b"}, {"a"}], [1, 1])          # b signs stage 1, a stage 2
    assert not rules.can_staff([{"a"}, {"a"}], [1, 1])
    assert not rules.can_staff([{"a", "b"}, {"b", "c"}], [2, 2])


def test_create_endpoint_refuses_bad_chain_and_lists_saved_problems(env, monkeypatch):
    db, _ = env
    monkeypatch.setattr(approval_chains, "tenant_id", lambda db: 1)
    bad = approval_chains.ChainIn(name="All changes", process="change",
                                  stages=[{"role_codes": ["ROLE-FAKE", "garbage"], "users": ["nobody@x"], "quorum": 5}])
    _err(lambda: approval_chains.create_chain(bad, db=db, actor="admin@x", _=True))
    assert db.query(HDApprovalChain).count() == 0
    db.add(HDApprovalChain(tenant_id=1, name="Legacy", process="change", enabled=True,
                           stages=[{"role_codes": ["ROLE-FAKE"], "users": [], "quorum": 1}]))
    db.commit()
    row = approval_chains.list_chains(db=db, _=True)["chains"][0]
    assert "ROLE-FAKE is not a role" in row["problem"]
    opts = approval_chains.chain_options(db=db, _=True)
    assert {"code": "ROLE-CHGMGR", "name": "Change Manager", "holders": 1} in opts["roles"]
    assert "gone@x" not in {u["email"] for u in opts["users"]}


# ─── #12 named approvers for catalogue requests ──────────────────────────────
def _ticket(db, raised_by="req@x", team=None):
    t = HDTicket(tenant_id=1, subject="New laptop", process="service_request", raised_by=raised_by,
                 agent_group_id=team)
    db.add(t)
    db.flush()
    return t


def test_line_manager_comes_from_the_directory_and_only_they_can_act(env):
    db, users = env
    db.add(ItsmDirectoryPerson(tenant_id=1, email="req@x", manager_email="MGR@x"))
    t = _ticket(db)
    ap = approvals.open_approval(db, 1, t, kind="request", opened_by="req@x",
                                 stages=approver_resolve.request_stages(db, 1, t, "Line Manager"))
    db.commit()
    assert ap.stages[0]["users"] == ["mgr@x"] and "line manager" in ap.stages[0]["note"]
    assert [w["email"] for w in approver_resolve.waiting_on(db, 1, ap)] == ["mgr@x"]
    assert approvals.approval_detail(db, 1, t.id)["waiting_on"][0]["name"] == "Mgr"
    with pytest.raises(HTTPException):
        approvals.cast_vote(db, 1, ap.id, "hd@x", "approve")
    approvals.cast_vote(db, 1, ap.id, "mgr@x", "approve")
    assert ap.state == "approved"
    vote = approvals.approval_detail(db, 1, t.id)["votes"][0]
    assert (vote["approver"], vote["approver_name"]) == ("mgr@x", "Mgr")  # r12: the name, email kept


def test_no_manager_falls_back_to_team_lead_then_help_desk_admin(env):
    db, users = env
    t = _ticket(db)
    st = approver_resolve.request_stages(db, 1, t, "Line Manager")
    assert st[0]["users"] == ["hd@x"] and "Help Desk admins approve instead" in st[0]["note"]
    team = Team(tenant_id=1, name="Desk", lead_user_id=users["cm@x"].id)
    db.add(team); db.flush()
    t2 = _ticket(db, team=team.id)
    assert approver_resolve.request_stages(db, 1, t2, "Line Manager")[0]["users"] == ["cm@x"]


def test_requester_is_never_their_own_approver(env):
    db, _ = env
    t = _ticket(db, raised_by="hd@x")  # the only Help Desk admin raised it
    assert approver_resolve.request_stages(db, 1, t, "Line Manager")[0]["users"] == ["admin@x"]


def test_parts_resolve_per_stage_and_fold_when_nobody_new_can_sign(env):
    db, _ = env
    db.add(ItsmDirectoryPerson(tenant_id=1, email="req@x", manager_email="mgr@x"))
    t = _ticket(db)
    st = approver_resolve.request_stages(db, 1, t, "Line Manager + Change Manager")
    assert [s["users"] or s["role_codes"] for s in st] == [["mgr@x"], ["ROLE-CHGMGR"]]
    # Security + Finance both fall back to the same single Help Desk admin: one stage, not a deadlock
    st = approver_resolve.request_stages(db, 1, t, "Security + Finance")
    assert len(st) == 1 and st[0]["label"] == "Security + Finance" and st[0]["users"] == ["hd@x"]


def test_my_approvals_lists_named_stage_only_for_its_approvers(env, monkeypatch):
    from grc.modules.helpdesk_native import portal
    db, _ = env
    monkeypatch.setattr(portal, "tenant_id", lambda db: 1)
    db.add(ItsmDirectoryPerson(tenant_id=1, email="req@x", manager_email="mgr@x"))
    t = _ticket(db)
    approvals.open_approval(db, 1, t, kind="request", opened_by="req@x",
                            stages=approver_resolve.request_stages(db, 1, t, "Line Manager"))
    db.commit()
    mine = lambda e: [a["ticket_name"] for a in portal.portal_my_approvals(db=db, email=e, _=True)["approvals"]]
    assert mine("mgr@x") == [str(t.id)]
    assert mine("hd@x") == [] and mine("req@x") == []


def test_boot_heal_gives_a_stuck_free_text_approval_named_approvers(env):
    db, _ = env
    t = _ticket(db)
    ap = HDApproval(tenant_id=1, ticket_id=t.id, kind="request", required_quorum=1,
                    required_role_codes=["Line Manager"], state="pending")
    ok = HDApproval(tenant_id=1, ticket_id=t.id, kind="request", required_quorum=1,
                    required_role_codes=["ROLE-CHGMGR"], state="pending")
    db.add_all([ap, ok]); db.commit()
    assert approver_resolve.heal_pending(db, 1) == 1
    assert ap.stages[0]["users"] == ["hd@x"] and ap.required_role_codes is None
    assert ok.stages is None
    approvals.cast_vote(db, 1, ap.id, "hd@x", "approve")
    assert ap.state == "approved"


# ─── #10 duplicate categories ────────────────────────────────────────────────
def test_duplicate_categories_merge_without_losing_referenced_rows(env):
    db, _ = env
    keep = HDIncidentCategory(tenant_id=1, key="hardware", name="Hardware", level="category")
    dup = HDIncidentCategory(tenant_id=1, key="HARDWARE", name="Hardware", level="category")
    dup2 = HDIncidentCategory(tenant_id=1, key="SOFTWARE", name="Software", level="category")
    soft = HDIncidentCategory(tenant_id=1, key="software", name="software", level="category")
    db.add_all([keep, soft, dup, dup2]); db.flush()
    db.add_all([HDIncidentCategory(tenant_id=1, key="HARDWARE/LAPTOP", name="Laptop", level="subcategory", parent_id=dup.id),
                HDTicket(tenant_id=1, subject="x", incident_category_id=dup2.id)])
    db.commit()
    assert category_dedupe.merge(db, 1, HDIncidentCategory) == 2
    assert db.get(HDIncidentCategory, dup.id) is None                      # unreferenced: removed
    assert db.query(HDIncidentCategory).filter_by(key="HARDWARE/LAPTOP").one().parent_id == keep.id
    assert db.get(HDIncidentCategory, dup2.id).enabled is False             # a ticket uses it: kept, hidden
    assert [c.name for c in category_dedupe.unique_by_name(
        db.query(HDIncidentCategory).filter_by(level="category").order_by(HDIncidentCategory.id))] == ["Hardware", "software"]


def test_seed_matches_existing_categories_by_name(env):
    db, _ = env
    db.add(HDIncidentCategory(tenant_id=1, key="hardware", name="Hardware", level="category"))
    db.commit()
    itsm_seed._ensure_process_categories(db, 1, HDIncidentCategory)
    names = Counter(c.name.lower() for c in db.query(HDIncidentCategory).filter_by(level="category"))
    assert max(names.values()) == 1
    before = db.query(HDIncidentCategory).count()
    itsm_seed._ensure_process_categories(db, 1, HDIncidentCategory)
    assert db.query(HDIncidentCategory).count() == before


# ─── #11 one SLA-breach definition ───────────────────────────────────────────
def _sla_tickets(db):
    h = timedelta(hours=1)
    rows = [
        # stale "First Response Due" on a ticket whose response deadline passed
        HDTicket(tenant_id=1, subject="a", agreement_status="First Response Due", status_category="Open",
                 response_by=NOW - h, resolution_by=NOW + 5 * h),
        # stale "Resolution Due", resolution deadline passed
        HDTicket(tenant_id=1, subject="b", agreement_status="Resolution Due", status_category="Open",
                 first_responded_on=NOW - 3 * h, response_by=NOW - 2 * h, resolution_by=NOW - h),
        # genuinely on track
        HDTicket(tenant_id=1, subject="c", agreement_status="First Response Due", status_category="Open",
                 response_by=NOW + h, resolution_by=NOW + 5 * h),
        # paused: its clock is stopped, not breached
        HDTicket(tenant_id=1, subject="d", agreement_status="Paused", status_category="Paused",
                 response_by=NOW - h, resolution_by=NOW - h),
        # resolved in time
        HDTicket(tenant_id=1, subject="e", agreement_status="Resolution Due", status_category="Resolved",
                 first_responded_on=NOW - 5 * h, resolution_date=NOW - 2 * h,
                 response_by=NOW - 4 * h, resolution_by=NOW - h),
        HDTicket(tenant_id=1, subject="f", agreement_status="Failed", status_category="Open"),
    ]
    db.add_all(rows); db.commit()
    return rows


def test_dashboard_and_report_count_the_same_breaches(env):
    db, _ = env
    rows = _sla_tickets(db)
    dash = Counter(dashboard.sla_verdict(t, set(), NOW) for t in rows)
    assert not db.dirty  # deriving the live status never touches the stored row
    touched = rows[0].updated_at
    assert sla_state.sync_stored(db, 1, NOW) == 3  # a, b -> Failed; e -> Fulfilled
    assert rows[0].updated_at == touched  # catching up with the clock is not an edit
    report = Counter(t.agreement_status for t in db.query(HDTicket).all())
    assert dash["breached"] == report["Failed"] == 3
    assert dash["met"] == report["Fulfilled"] == 1


def test_sweep_brings_every_stale_status_up_to_date(env, monkeypatch):
    db, _ = env
    monkeypatch.setattr(sla_watch, "tenant_id", lambda db: 1)
    monkeypatch.setattr(sla_watch, "_emit", lambda *a, **k: None)
    monkeypatch.setattr(notify, "notify_users", lambda *a, **k: None)
    rows = _sla_tickets(db)
    db.add(HDEscalationFiring(tenant_id=1, ticket_id=rows[1].id, key="breach"))  # announced earlier, row stale
    db.commit()
    out = sla_watch.run(db, NOW)
    assert out["breached"] == 1 and out["synced"] >= 1
    assert [t.agreement_status for t in rows[:2]] == ["Failed", "Failed"]


def test_cancelled_request_is_not_sent_a_satisfaction_survey(env, monkeypatch):
    db, _ = env
    monkeypatch.setattr(mail, "_settings", lambda db, tid: type("S", (), {"enable_email_ticket_feedback": 1})())
    t = HDTicket(tenant_id=1, subject="x", raised_by="req@x", resolution_code="Cancelled by requester")
    db.add(t); db.flush()
    assert mail.notify_feedback(db, 1, t) == {"sent": False, "reason": "cancelled"}
