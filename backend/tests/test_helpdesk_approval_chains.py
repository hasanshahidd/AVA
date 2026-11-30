"""Multi-step approval chains: stage progression (parallel within, sequential across),
reject short-circuit, single-stage fallback, never-the-requester, and the
approve-from-email token (bound to the signed-in user, single-use, expiring)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-chains")

import re
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDApproval, HDApprovalChain, HDApprovalToken, HDApprovalVote, HDEmailAccount, HDRoleMap,
    HDSettings, HDTicket, Role, Team, UserRole, WorkflowNotification,
)
from grc.modules.helpdesk_native import approval_chains, approvals, mail

STAGES = [
    {"users": ["m1@x", "m2@x"], "role_codes": [], "quorum": 2},       # parallel: both managers
    {"users": [], "role_codes": ["ROLE-CHGMGR"], "quorum": 1},        # then the change manager
]


@pytest.fixture
def env(monkeypatch):
    # one shared in-memory connection, so the after-commit notifier's fresh session sees the data
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, Team, Role, UserRole, HDRoleMap, HDTicket, HDApproval, HDApprovalVote,
              HDApprovalChain, HDApprovalToken, WorkflowNotification, HDSettings, HDEmailAccount):
        m.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    users = {e: GRCUser(username=e.split("@")[0], email=e)
             for e in ("m1@x", "m2@x", "cm@x", "req@x", "outsider@x")}
    db.add_all(users.values())
    role = Role(name="Change Manager")
    db.add(role); db.flush()
    db.add_all([UserRole(tenant_id=1, user_id=users["cm@x"].id, role_id=role.id),
                HDRoleMap(tenant_id=1, code="ROLE-CHGMGR", name="Change manager", rbac_preset="Change Manager"),
                HDApprovalChain(tenant_id=1, name="Normal change", process="change", change_type="normal",
                                stages=STAGES)])
    db.commit()
    sent = []  # (recipients, body) of every approval email
    monkeypatch.setattr(mail, "send", lambda db, tid, to, subj, body, **k: sent.append((to, body)) or {"sent": True})
    yield db, users, sent
    db.close()


def _open(db, change_type="normal", raised_by="req@x"):
    tk = HDTicket(tenant_id=1, subject="Patch core switch", process="change", change_type=change_type,
                  raised_by=raised_by)
    db.add(tk); db.flush()
    ap = approvals.open_approval(db, 1, tk, kind="cab", required_quorum=3, required_role_codes=["ROLE-X"],
                                 opened_by="agent@x")
    db.commit()
    return tk, ap


def _tokens(sent, email):
    return [re.search(r"#t=([\w-]+)", body).group(1) for to, body in sent if to == [email]]


def _belled(db, users):
    ids = {n.user_id for n in db.query(WorkflowNotification).all()}
    return sorted(e for e, u in users.items() if u.id in ids)


def test_stages_progress_parallel_then_sequential(env):
    db, users, sent = env
    tk, ap = _open(db)
    assert ap.stages and ap.current_stage == 0 and ap.required_quorum == 2
    assert _belled(db, users) == ["m1@x", "m2@x"]  # stage 1 only, told after commit
    assert len(_tokens(sent, "m1@x")) == 1 and not _tokens(sent, "cm@x")

    approvals.cast_vote(db, 1, ap.id, "m1@x", "approve"); db.commit()
    assert (ap.current_stage, ap.state) == (0, "pending")  # quorum 2: still waiting on m2
    with pytest.raises(HTTPException) as e:
        approvals.cast_vote(db, 1, ap.id, "cm@x", "approve")  # stage 2's approver can't jump ahead
    assert e.value.status_code == 403
    db.rollback()

    db.query(WorkflowNotification).delete(); db.commit()
    approvals.cast_vote(db, 1, ap.id, "m2@x", "approve"); db.commit()
    assert (ap.current_stage, ap.state, ap.required_role_codes) == (1, "pending", ["ROLE-CHGMGR"])
    assert _belled(db, users) == ["cm@x"]  # next stage told on advance
    assert len(_tokens(sent, "cm@x")) == 1

    approvals.cast_vote(db, 1, ap.id, "cm@x", "approve"); db.commit()
    assert ap.state == "approved" and tk.approval_state == "approved"
    detail = approvals.approval_detail(db, 1, tk.id)
    assert [s["status"] for s in detail["stages"]] == ["approved", "approved"]
    assert [s["approve_count"] for s in detail["stages"]] == [2, 1]


def test_reject_at_any_stage_rejects_the_whole_approval(env):
    db, users, sent = env
    tk, ap = _open(db)
    sent.clear()
    approvals.cast_vote(db, 1, ap.id, "m1@x", "reject"); db.commit()
    assert (ap.state, ap.current_stage, tk.approval_state) == ("rejected", 0, "rejected")
    assert not _tokens(sent, "cm@x")  # later stage never started
    assert [s["status"] for s in approvals.approval_detail(db, 1, tk.id)["stages"]] == ["rejected", "waiting"]


def test_no_matching_chain_falls_back_to_single_stage_unchanged(env):
    db, users, sent = env
    tk, ap = _open(db, change_type="emergency")  # chain is pinned to normal changes
    assert ap.stages is None and ap.current_stage is None
    assert (ap.required_quorum, ap.required_role_codes) == (3, ["ROLE-X"])
    assert not any("#t=" in body for _, body in sent)  # classic email, no approve link
    approvals.cast_vote(db, 1, ap.id, "outsider@x", "approve"); db.commit()  # no stage eligibility gate
    assert db.query(HDApprovalVote).one().stage is None


def test_requester_is_never_asked_nor_allowed(env):
    db, users, sent = env
    db.query(HDApprovalChain).one().stages = [{"users": ["req@x", "m1@x"], "role_codes": [], "quorum": 1}]
    db.commit()
    tk, ap = _open(db)
    assert _belled(db, users) == ["m1@x"] and not _tokens(sent, "req@x")
    with pytest.raises(HTTPException) as e:
        approvals.cast_vote(db, 1, ap.id, "req@x", "approve")
    assert e.value.status_code == 403


def test_email_token_bound_to_user_single_use_and_expiring(env):
    db, users, sent = env
    tk, ap = _open(db)
    tok = _tokens(sent, "m1@x")[0]
    assert db.query(HDApprovalToken).filter_by(token_hash=tok).count() == 0  # only the hash is stored

    with pytest.raises(HTTPException) as e:
        approvals.resolve_token(db, 1, tok, "m2@x")  # someone else signed in
    assert e.value.status_code == 404
    with pytest.raises(HTTPException):
        approvals.resolve_token(db, 2, tok, "m1@x")  # other tenant

    approvals.vote_by_token(db, 1, tok, "M1@x", "approve"); db.commit()
    assert db.query(HDApprovalVote).filter_by(approver="m1@x").one().decision == "approve"
    with pytest.raises(HTTPException) as e:
        approvals.vote_by_token(db, 1, tok, "m1@x", "approve")
    assert e.value.status_code == 410 and "already been used" in e.value.detail

    tok2 = _tokens(sent, "m2@x")[0]
    row = db.query(HDApprovalToken).filter_by(approver_email="m2@x").one()
    row.expires_at = datetime.utcnow() - timedelta(minutes=1); db.commit()
    with pytest.raises(HTTPException) as e:
        approvals.vote_by_token(db, 1, tok2, "m2@x", "approve")
    assert e.value.status_code == 410 and "expired" in e.value.detail
    assert row.expires_at - row.created_at <= timedelta(hours=72, seconds=5)


def test_stale_stage_token_is_refused(env):
    db, users, sent = env
    tk, ap = _open(db)
    tok = _tokens(sent, "m1@x")[0]
    approvals.cast_vote(db, 1, ap.id, "m1@x", "approve")
    approvals.cast_vote(db, 1, ap.id, "m2@x", "approve"); db.commit()  # stage 1 done
    with pytest.raises(HTTPException) as e:
        approvals.resolve_token(db, 1, tok, "m1@x")
    assert e.value.status_code == 410


def test_chain_schema_validation():
    with pytest.raises(ValueError):
        approval_chains.StageIn(quorum=1)  # no approvers
    st = approval_chains.StageIn(users=[" A@X "], role_codes=["", "ROLE-CAB"])
    assert (st.users, st.role_codes) == (["a@x"], ["ROLE-CAB"])
