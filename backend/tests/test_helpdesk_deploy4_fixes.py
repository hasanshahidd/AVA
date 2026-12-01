"""Deploy 4 production findings: closed change still waiting for approval (B1), portal approval line
follows the approval chains (B2)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-deploy4")

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (GRCUser, HDApproval, HDApprovalChain, HDRequestItem, HDRoleMap, HDServiceCategory,
                        HDTicket)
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


# ─── B2: the portal's "Approval" line comes from the same chain match as submit ──
@pytest.fixture
def cat_db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, HDServiceCategory, HDRequestItem, HDApprovalChain, HDRoleMap):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDServiceCategory(id=1, tenant_id=1, code="CAT-ACC", name="Access & Accounts"),
               HDServiceCategory(id=2, tenant_id=1, code="CAT-HW", name="Hardware"),
               HDRequestItem(id=10, tenant_id=1, code="REQ-1", name="Access Request", category_id=1,
                             approval_required=False),
               HDRequestItem(id=11, tenant_id=1, code="REQ-2", name="Laptop", category_id=2,
                             approval_required=False),
               HDRoleMap(tenant_id=1, code="ROLE-SEC", name="Information Security"),
               GRCUser(email="tahir@caiva.io", username="tahir", display_name="Tahir Ikram",
                       is_active=True),
               HDApprovalChain(tenant_id=1, name="Service Request — Access & Accounts", process="service_request",
                               request_category="Access & Accounts", enabled=True,
                               stages=[{"role_codes": [], "users": ["tahir@caiva.io"], "quorum": 1},
                                       {"role_codes": ["ROLE-SEC"], "users": [], "quorum": 1}])])
    s.commit()
    yield s
    s.close()


def test_chain_makes_item_need_approval_and_names_approvers(cat_db):
    access, laptop = cat_db.get(HDRequestItem, 10), cat_db.get(HDRequestItem, 11)
    assert approvals.request_item_needs_approval(cat_db, 1, access) is True
    assert approvals.request_item_needs_approval(cat_db, 1, laptop) is False
    chain = approvals.request_item_chain(cat_db, 1, access)
    assert approvals.chain_approvers_label(cat_db, 1, chain) == "Tahir Ikram, then Information Security"


def test_disabled_chain_does_not_count(cat_db):
    cat_db.query(HDApprovalChain).update({"enabled": False})
    cat_db.commit()
    assert approvals.request_item_needs_approval(cat_db, 1, cat_db.get(HDRequestItem, 10)) is False


# ─── B4: one "waiting for your rating" rule for the portal home and My Requests ──
@pytest.mark.parametrize("row,want", [
    ({"status": "Closed", "status_category": "Resolved", "feedback_rating": None}, True),   # Closed counts too
    ({"status": "Resolved", "status_category": "Resolved", "feedback_rating": None}, True),
    ({"status": "Resolved", "status_category": "Resolved", "feedback_rating": 0.8}, False),  # already rated
    ({"status": "Closed", "status_category": "Resolved", "resolution_code": "Cancelled by requester"}, False),
    ({"status": "Cancelled", "status_category": "Resolved", "cancelled_on": "2026-11-30T10:00:00"}, False),
    ({"status": "Open", "status_category": "Open"}, False),
])
def test_to_rate_rule(row, want):
    from grc.modules.helpdesk_native import portal_home
    assert portal_home.to_rate(row) is want


# ─── B6: KB capture says the real AI state; "Publish for agents now" applies to earlier drafts ──
from tests.test_helpdesk_ai_kb import ai, db as kb_db  # noqa: E402,F401 — the ai-kb fixtures (AI mocked)
from grc.models import HDArticle, HDKBCapture, HDKBCaptureSettings  # noqa: E402
from grc.modules.helpdesk_native import kb_ai, kb_capture  # noqa: E402


def test_ai_note_only_when_ai_is_off(kb_db, monkeypatch):
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    on = kb_capture.settings_dict(kb_db, 1)
    assert on["ai"] is True and on["ai_note"] is None
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: False)
    off = kb_capture.settings_dict(kb_db, 1)
    assert off["ai"] is False and "No AI is connected" in off["ai_note"]


def test_draft_captured_under_draft_mode_follows_publish_for_agents(kb_db, ai):
    kb_db.add(HDKBCaptureSettings(tenant_id=1, mode="draft"))
    kb_db.commit()
    row = kb_capture.capture(kb_db, 1, 1)
    assert row.state == "drafted" and kb_db.get(HDArticle, row.article_id).status == "Draft"
    assert kb_capture.apply_mode(kb_db, 1) == 0  # still draft mode: nothing moves
    kb_capture.save_settings(kb_db, 1, kb_capture.SettingsBody(mode="publish_internal"), "admin@x")
    kb_db.expire_all()
    art = kb_db.get(HDArticle, row.article_id)
    assert art.status == "Published" and art.visibility == "internal"
    assert kb_capture.apply_mode(kb_db, 1) == 0  # idempotent


def test_capture_anyway_draft_is_left_for_its_reviewer(kb_db, ai):
    kb_db.add(HDKBCaptureSettings(tenant_id=1, mode="draft"))
    kb_db.commit()
    row = kb_capture.capture(kb_db, 1, 1, force=True, actor="author@x")
    kb_db.query(HDKBCaptureSettings).update({"mode": "publish_internal"})
    kb_db.commit()
    assert kb_capture.apply_mode(kb_db, 1) == 0
    assert kb_db.get(HDArticle, row.article_id).status == "Draft"


# ─── P1: portal "Fill with AI" refines the notes for the chosen catalogue item ──
def test_portal_details_refines_notes_with_item_context(monkeypatch):
    import json as _json
    from grc.modules.helpdesk_native import ai_assist
    from grc.modules.helpdesk_native import ai_assist_forms as forms
    from grc.modules.helpdesk_native.rca.ai import client as ai_client

    spec = forms.FORMS["portal_request_details"]
    notes = next(f for f in spec.fields if f.key == "notes")
    assert notes.kind == "text" and {"request", "category", "service", "notes"} <= set(spec.texts)

    calls = []
    draft = "Account or system: email\nUsername: ___\nLocked or forgotten: ___\nNeeded by: ___"

    def create(**kw):
        calls.append(kw)
        msg = SimpleNamespace(content=_json.dumps({"suggestions": [
            {"field": "notes", "value": draft, "confidence": 0.9, "reason": "clearer request"}]}), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], model="gpt-test", usage=None)

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(ai_assist, "switches", lambda tid: {"ai_form_suggestions": True, "ai_email_category": True})
    monkeypatch.setattr(ai_assist, "_bound", _nullctx)
    out = ai_assist.run(None, 1, spec,
                        {"notes": "yes", "request": "Password Reset", "category": "Access & Accounts",
                         "service": "Identity"}, {"urgency": "medium"},
                        connection=ai_client.Connection(fake, "gpt-test", "tenant", ()))
    got = {s["field"]: s["value"] for s in out["suggestions"]}
    assert got["notes"].splitlines()[1] == "Username: ___"
    prompt = calls[0]["messages"][1]["content"]
    assert "request: Password Reset" in prompt and "category: Access & Accounts" in prompt and "service: Identity" in prompt


from contextlib import contextmanager  # noqa: E402


@contextmanager
def _nullctx(db):
    yield


# ─── V2(b): cancelling a change ends it (r16: Cancelled, created when the tenant has none), SLA off, no Resolve ──
from tests.test_helpdesk_r4_change import PLAN, TENANT, _mk_change, db as chg_db  # noqa: E402,F401


def test_cancel_pending_change_without_cancelled_status_ends_cancelled(chg_db):
    from grc.models import HDTicketStatus
    from grc.modules.helpdesk_native import change as change_mod, sla_state
    chg_db.add(HDTicketStatus(tenant_id=TENANT, label_agent="Closed", category="Resolved", enabled=True))
    chg_db.commit()
    t = _mk_change(chg_db, planned_start=datetime(2026, 12, 5, 5), planned_end=datetime(2026, 12, 5, 8),
                   implementation_plan=PLAN, backout_plan=PLAN)
    change_mod.submit_and_route(chg_db, TENANT, t.id, "raiser@x.com")
    assert change_mod.cancel(chg_db, TENANT, t.id, "cm@x.com", "Vendor pulled the patch")["ok"]
    chg_db.refresh(t)
    assert t.approval_state == "cancelled"
    assert t.status.label_agent == "Cancelled" and t.status_category == "Resolved"   # r16: never "Closed"
    assert t.cancelled_on is not None and t.resolution_date is None               # ended, not resolved
    assert sla_state.is_cancelled(t) and sla_state.live_status(t) == "Not Applicable"
    assert t.resolution_details == "Vendor pulled the patch"
    assert {a.state for a in chg_db.query(HDApproval).all()} == {"withdrawn"}


# ─── V3: Assess risk reads a mismatched label (case, synonym, closest level) instead of a 502 ──
def test_risk_pick_tolerates_case_synonyms_and_closest_level():
    from grc.modules.helpdesk_native import change_risk_ai as R
    levels = ["Low", "Medium", "High"]
    assert R._pick("HIGH", levels) == "High"
    assert R._pick("moderate", levels) == "Medium"
    assert R._pick("very_high", levels) == "High"      # closest on the scale
    assert R._pick("2", levels) == "Medium"
    assert R._pick("banana", levels) is None


def test_risk_scale_merges_a_matrix_saved_twice_in_different_case():
    from grc.models import HDChangeRiskMatrix
    from grc.modules.helpdesk_native import change_risk_ai as R
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    HDChangeRiskMatrix.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    rows = [("low", "low", "low"), ("high", "low", "medium"), ("high", "high", "very_high"),  # the old seed
            ("High", "High", "High"), ("Low", "Low", "Low"), ("Low", "High", "Medium")]           # saved again later
    s.add_all([HDChangeRiskMatrix(tenant_id=1, impact=i, likelihood=lk, risk_level=lv) for i, lk, lv in rows])
    s.commit()
    sc = R.scale(s, 1)
    assert sc["matrix"]["impacts"] == ["Low", "High"] and sc["matrix"]["likelihoods"] == ["Low", "High"]
    # the AI answered with a number for impact and a lower-case word for likelihood: one real cell
    impact, like = R._pick("2", sc["matrix"]["impacts"]), R._pick("high", sc["matrix"]["likelihoods"])
    assert sc["matrix"]["grid"][(impact, like)] == "High"   # the newest row wins
    assert sc["matrix"]["grid"][("High", "Low")] == "medium"


# ─── V7: archived / rejected articles leave To review; Reject archives (never deletes) ──
def test_archived_and_rejected_captures_leave_the_review_queue(kb_db, ai):
    kb_db.add(HDKBCaptureSettings(tenant_id=1, mode="draft"))
    kb_db.commit()
    row = kb_capture.capture(kb_db, 1, 1)
    assert [i["status"] for i in kb_capture.list_captured(kb_db, 1, "review")["items"]] == ["review"]
    kb_db.get(HDArticle, row.article_id).status = "Archived"  # archived from the article page
    kb_db.commit()
    out = kb_capture.list_captured(kb_db, 1, "review")
    assert out["items"] == [] and out["counts"]["review"] == 0
    assert [i["status"] for i in kb_capture.list_captured(kb_db, 1, "skipped")["items"]] == ["rejected"]


def test_reject_archives_with_the_reason(kb_db, ai):
    kb_db.add(HDKBCaptureSettings(tenant_id=1, mode="draft"))
    kb_db.commit()
    row = kb_capture.capture(kb_db, 1, 1)
    kb_capture.reject(kb_db, 1, row, "author@x", "Duplicate of the VPN article")
    art = kb_db.get(HDArticle, row.article_id)
    assert art is not None and art.status == "Archived"          # kept, not deleted
    assert row.state == "rejected" and row.reason == "Rejected: Duplicate of the VPN article"
    assert kb_capture.list_captured(kb_db, 1, "review")["items"] == []


# ─── V5: the captured article has a Workaround section and is written from the agents' work ──
def test_captured_article_has_workaround_and_prompt_carries_agent_work(kb_db, ai):
    t = kb_db.get(HDTicket, 1)
    t.workaround = "Reconnect the VPN client when it drops."
    kb_db.commit()
    row = kb_capture.capture(kb_db, 1, 1)
    body = kb_db.get(HDArticle, row.article_id).content
    assert "## Workaround" in body and "Reconnect the VPN client when it drops." in body
    assert body.index("## Cause") < body.index("## Workaround") < body.index("## Resolution")
    prompt = ai.prompts[-1]
    assert "Internal note: Lease was 1h" in prompt and "Agent reply: Checking the DHCP lease" in prompt
    assert "Workaround: Reconnect the VPN client" in prompt


@pytest.mark.parametrize("body", [None, "", "   "])
def test_cancel_change_route_refuses_a_blank_reason(chg_db, body):
    """qa5: Cancel change needs a reason; the server refuses one that is missing or blank and the change stays."""
    from fastapi import HTTPException
    from grc.modules.helpdesk_native import change as change_mod
    t = _mk_change(chg_db)
    with pytest.raises(HTTPException) as e:
        change_mod.cancel_change(t.id, None if body is None else change_mod.CancelBody(reason=body), db=chg_db,
                                 current_user=SimpleNamespace(email="cm@x.com"), _=True)
    assert e.value.status_code == 400 and "why" in e.value.detail
    chg_db.refresh(t)
    assert t.approval_state != "cancelled"
