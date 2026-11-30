"""Help Desk inside Workflows: the HD triggers reach the outbox, the HD actions call the Help Desk
services tenant-scoped, and the ITIL template set is complete and valid."""
import os

os.environ.setdefault("SESSION_SECRET", "test-wf-helpdesk")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.modules.workflows  # noqa: F401  (installs hooks, registers HD triggers/actions/templates)
from grc.models import (
    HDApproval, HDEscalationFiring, HDSupportGroupMap, HDTicket, HDTicketPriority, HDTicketType, Team,
)
from grc.modules.helpdesk_native import approvals, escalation_rules, notify, sla, tickets
from grc.modules.helpdesk_native import audit as hd_audit_mod
from grc.modules.workflows import actions as A
from grc.modules.workflows import engine
from grc.modules.workflows.models import WfEvent
from grc.modules.workflows.templates import TEMPLATES, get
from grc.modules.workflows.triggers import EVENT_NAMES


@pytest.fixture
def db():
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (WfEvent, HDTicket, HDTicketPriority, HDTicketType, HDApproval, HDEscalationFiring, HDSupportGroupMap, Team):
        m.__table__.create(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


@pytest.fixture
def audits(monkeypatch):
    calls = []
    monkeypatch.setattr(hd_audit_mod, "hd_audit", lambda db, **kw: calls.append(kw))
    return calls


def _ctx(db, tid=1):
    return A.ActionContext(db=db, tenant_id=tid, run_id=7, workflow_name="wf")


def _ticket(db, tid=1, **kw):
    t = HDTicket(tenant_id=tid, subject=kw.pop("subject", "VPN down"), process=kw.pop("process", "incident"), **kw)
    db.add(t)
    db.commit()
    return t


def _events(db, name=None):
    q = db.query(WfEvent)
    if name:
        q = q.filter(WfEvent.name == name)
    return q.order_by(WfEvent.id).all()


# ── catalogue ──────────────────────────────────────────────────────────────

def test_catalogue_has_every_help_desk_trigger_and_action():
    for ev in ("ticket.created", "ticket.updated", "ticket.status_changed", "ticket.priority_changed",
               "ticket.sla_warning", "ticket.sla_breached", "ticket.approval_requested", "ticket.approval_decided",
               "major_incident.declared", "change.approved", "change.implemented", "ticket.csat_received"):
        assert ev in EVENT_NAMES, ev
    for key in ("helpdesk.assign", "helpdesk.set_field", "helpdesk.add_note", "helpdesk.notify_people",
                "helpdesk.create_linked_ticket", "helpdesk.escalate", "helpdesk.request_approval"):
        assert key in A.ACTIONS, key


def test_itil_templates_exist_and_validate_without_setup():
    for key in ("hd_incident_tiers", "hd_sla_warning_escalate", "hd_request_approval", "hd_request_decided",
                "hd_change_cab", "hd_change_ecab", "hd_problem_known_error", "hd_access_request",
                "hd_access_request_open"):
        t = get(key)
        assert t and t["module"] == "Help Desk", key
    keys = [t["key"] for t in TEMPLATES]
    assert len(keys) == len(set(keys))
    assert engine.validate(get("hd_incident_tiers")) == []
    assert engine.validate(get("hd_request_approval")) == []


# ── triggers (model hooks -> wf_events) ────────────────────────────────────

def test_priority_change_emits_updated_and_priority_changed_with_names(db):
    p3, p1 = HDTicketPriority(tenant_id=1, name="Low"), HDTicketPriority(tenant_id=1, name="Urgent")
    db.add_all([p3, p1]); db.commit()
    t = db.get(HDTicket, _ticket(db, priority_id=p3.id).id)  # loaded, as Help Desk loads it before editing
    t.priority_id = p1.id
    db.commit()
    (pc,) = _events(db, "ticket.priority_changed")
    assert (pc.payload["priority"], pc.payload["old_priority"], pc.tenant_id) == ("Urgent", "Low", 1)
    (up,) = _events(db, "ticket.updated")
    assert up.payload["changed_fields"] == ["priority_id"]


def test_sla_bookkeeping_update_is_not_a_ticket_update(db):
    t = _ticket(db)
    t.agreement_status = "Resolution Due"
    db.commit()
    assert _events(db, "ticket.updated") == []


def test_major_incident_csat_and_change_review_events(db):
    t = _ticket(db, is_major=False)
    t.is_major, t.major_declared_by, t.major_bridge_url = True, "lead@x", "https://bridge"
    db.commit()
    (mi,) = _events(db, "major_incident.declared")
    assert mi.payload["major_declared_by"] == "lead@x"

    t.feedback_rating = 0.4
    db.commit()
    (cs,) = _events(db, "ticket.csat_received")
    assert cs.payload["stars"] == 2

    c = _ticket(db, process="change", approval_state="in_progress")
    c.approval_state = "review"
    db.commit()
    assert [e.payload["ticket_id"] for e in _events(db, "change.implemented")] == [c.id]


def test_approval_requested_and_decided_events_carry_the_ticket(db):
    t = _ticket(db, process="service_request", request_category="Access request")
    ap = HDApproval(tenant_id=1, ticket_id=t.id, kind="request", state="pending")
    db.add(ap); db.commit()
    (rq,) = _events(db, "ticket.approval_requested")
    assert (rq.payload["process"], rq.payload["approval_id"], rq.payload["request_category"]) == \
        ("service_request", ap.id, "Access request")
    ap.state = "approved"
    db.commit()
    (dc,) = _events(db, "ticket.approval_decided")
    assert dc.payload["decision"] == "approved"


def test_sla_warning_from_the_escalation_ledger(db):
    t = _ticket(db)
    db.add_all([HDEscalationFiring(tenant_id=1, ticket_id=t.id, key="warn2:resolution"),
                HDEscalationFiring(tenant_id=1, ticket_id=t.id, key="breach")])
    db.commit()
    (w,) = _events(db, "ticket.sla_warning")
    assert (w.payload["clock"], w.payload["level"]) == ("resolution", 2)


def test_trigger_filter_routes_only_matching_tickets():
    tpl = get("hd_sla_warning_escalate")
    assert engine.eval_rules(tpl["trigger_filter"], {"payload": {"process": "incident", "level": 2}})
    assert not engine.eval_rules(tpl["trigger_filter"], {"payload": {"process": "incident", "level": 1}})


# ── actions ────────────────────────────────────────────────────────────────

def test_actions_never_reach_another_tenants_ticket(db):
    other = _ticket(db, tid=2)
    for key, params in (("helpdesk.set_field", {"field": "impact", "value": "High"}),
                        ("helpdesk.escalate", {"reason": "x"}),
                        ("helpdesk.request_approval", {}),
                        ("helpdesk.create_linked_ticket", {"subject": "x"})):
        with pytest.raises(A.ActionError, match="not found"):
            A.ACTIONS[key]["fn"](_ctx(db), {"ticket_id": other.id, **params})


def test_set_field_checks_the_label_then_uses_the_help_desk_update(db, monkeypatch):
    t = _ticket(db)
    calls = []
    monkeypatch.setattr(tickets, "update", lambda db, tid, name, payload, actor_email=None:
                        calls.append((tid, name, payload, actor_email)) or {"ok": True})
    fn = A.ACTIONS["helpdesk.set_field"]["fn"]
    with pytest.raises(A.ActionError, match="No priority named 'P9'"):
        fn(_ctx(db), {"ticket_id": t.id, "field": "priority", "value": "P9"})
    db.add(Team(tenant_id=1, name="Network")); db.commit()
    assert fn(_ctx(db), {"ticket_id": t.id, "field": "team", "value": "Network"})["ok"]
    assert calls == [(1, str(t.id), {"agent_group": "Network"}, A.WORKFLOW_ACTOR)]


def test_set_field_impact_audits(db, monkeypatch, audits):
    t = _ticket(db, impact="Low")
    monkeypatch.setattr(tickets, "update_ticket", lambda db, tid, id, payload: {"ok": True})
    A.ACTIONS["helpdesk.set_field"]["fn"](_ctx(db), {"ticket_id": t.id, "field": "impact", "value": "high"})
    assert audits[0]["action"] == "ticket.update" and audits[0]["after"]["impact"] == "High"
    with pytest.raises(A.ActionError, match="Low, Medium or High"):
        A.ACTIONS["helpdesk.set_field"]["fn"](_ctx(db), {"ticket_id": t.id, "field": "impact", "value": "Huge"})


def test_escalate_wraps_the_manual_escalation_and_its_refusals(db, monkeypatch):
    t = _ticket(db)
    seen = []

    def fake(db, tid, name, reason, actor):
        seen.append((tid, name, reason, actor))
        if len(seen) > 1:
            raise HTTPException(status_code=400, detail="Already at the top tier (L3).")
        return {"ok": True, "level": 2, "team": "L2"}
    monkeypatch.setattr(escalation_rules, "manual_escalate", fake)
    fn = A.ACTIONS["helpdesk.escalate"]["fn"]
    assert fn(_ctx(db), {"ticket_id": t.id, "reason": "slow"}) == {"level": 2, "team": "L2"}
    with pytest.raises(A.ActionError, match="top tier"):
        fn(_ctx(db), {"ticket_id": t.id, "reason": "slow"})
    assert seen[0] == (1, str(t.id), "slow", A.WORKFLOW_ACTOR)


def test_request_approval_opens_once_and_audits(db, monkeypatch, audits):
    t = _ticket(db, process="service_request")
    opened = []

    def fake_open(db, tid, ticket, **kw):
        ap = HDApproval(tenant_id=tid, ticket_id=ticket.id, kind=kw["kind"], state="pending")
        db.add(ap); db.flush()
        ticket.approval_state = "pending_approval"
        opened.append(kw)
        return ap
    monkeypatch.setattr(approvals, "open_approval", fake_open)
    monkeypatch.setattr(sla, "recompute", lambda *a, **k: None)
    fn = A.ACTIONS["helpdesk.request_approval"]["fn"]
    r1 = fn(_ctx(db), {"ticket_id": t.id, "kind": "request", "approver_role": "ROLE-LM", "quorum": 1})
    r2 = fn(_ctx(db), {"ticket_id": t.id})
    assert (r1["already_pending"], r2["already_pending"], r2["approval_id"]) == (False, True, r1["approval_id"])
    assert opened == [{"kind": "request", "required_quorum": 1, "required_role_codes": ["ROLE-LM"],
                       "opened_by": A.WORKFLOW_ACTOR}]
    assert audits[0]["action"] == "approval.open"


def test_create_linked_ticket_links_problem_to_incident_and_notes_parent(db, monkeypatch):
    parent = _ticket(db)
    made, notes = [], []
    monkeypatch.setattr(tickets, "create_ticket", lambda db, tid, data, raised_by=None:
                        made.append(data) or {"ok": True, "name": "99"})
    monkeypatch.setattr(tickets, "reply", lambda db, tid, name, body, sender=None: notes.append((name, body)) or {"ok": True})
    out = A.ACTIONS["helpdesk.create_linked_ticket"]["fn"](_ctx(db), {"ticket_id": parent.id, "process": "problem",
                                                                      "subject": "Root cause"})
    assert out == {"ticket_id": 99}
    assert (made[0]["origin_ticket_id"], made[0]["linked_incident_ids"]) == (parent.id, [parent.id])
    assert notes[0][0] == str(parent.id) and notes[0][1]["internal"] is True


def test_notify_people_targets_the_live_assignee(db, monkeypatch):
    t = _ticket(db, assigned_agent="agent@x", raised_by="req@x")
    sent = []
    monkeypatch.setattr(notify, "notify_users", lambda db, tid, **kw: sent.append(kw) or {"in_app": 2})
    fn = A.ACTIONS["helpdesk.notify_people"]["fn"]
    assert fn(_ctx(db), {"ticket_id": t.id, "who": "assignee_and_requester", "subject": "s", "message": "m"})["in_app"] == 2
    assert sent[0]["emails"] == ["agent@x", "req@x"] and sent[0]["ticket_id"] == t.id
    with pytest.raises(A.ActionError, match="no team lead"):
        fn(_ctx(db), {"ticket_id": t.id, "who": "team_lead", "subject": "s", "message": "m"})
