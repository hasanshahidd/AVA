"""Changes — the approval workflow over the shared ticket engine (spec §5).

A change is an HDTicket with process='change'; its lifecycle is the
`approval_state` column: draft → pending_approval → approved → scheduled →
in_progress → review → closed, plus reject (from pending_approval) and a
cancel-from-anywhere. Each action resolves its target state against an
allowed-transition map and rejects an illegal move with 400 — the same shape as
tickets.is_valid_status_transition. Writes route through Agent A's
`update_ticket`; `complete` also closes the ticket itself (status 'Closed'),
and `approve` stamps the signed-in agent + time.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import GRCUser, HDApproval, HDApprovalVote, HDTicket, HDTicketStatus, get_db
from ...routers.auth_router import require_auth
from . import tickets, approvals, sla  # write path + approvals/SLA engines; resolve at call time
from . import change_calendar  # wave-e freeze periods
from .relations import stamp  # r14 G2: who linked the origin
from .audit import hd_audit
from .html_sanitize import RICH_MAX, clean_rich, html_to_text  # rte
from .common import require_processes_manage, require_processes_view, tenant_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/helpdesk/changes", tags=["Help Desk (native)"])

DRAFT = "draft"

# action -> (allowed-from states, resulting approval_state). `None` allowed-from
# means "any state" (cancel). A move whose current state is not in allowed-from
# is rejected with 400, mirroring tickets.is_valid_status_transition.
TRANSITIONS = {
    "submit":   ({"draft"}, "pending_approval"),
    "approve":  ({"pending_approval"}, "approved"),
    "reject":   ({"pending_approval"}, "rejected"),
    "schedule": ({"approved"}, "scheduled"),
    "start":    ({"scheduled"}, "in_progress"),
    "review":   ({"in_progress"}, "review"),
    "complete": ({"review"}, "closed"),
    "cancel":   (None, "cancelled"),
}


def _target_state(action: str, current: str) -> str:
    """Resulting approval_state for `action` from `current`, or 400 on an illegal
    move. Pure — the self-check exercises it with no DB."""
    allowed_from, to_state = TRANSITIONS[action]
    if allowed_from is not None and current not in allowed_from:
        raise HTTPException(status_code=400,
                            detail=f"Cannot {action} a change in state '{current}'")
    return to_state


# ─── submit readiness (QA r4 #9) ─────────────────────────────────────────────
# Only a Standard (pre-authorised) change may go to approval without a plan; every
# other type (Normal, Emergency, or a tenant's own CAB type) needs all three.
NO_PLAN_NEEDED = {"standard"}


def missing_for_submit(change) -> list:
    """What a change still lacks before it can be submitted, as words for the user.
    Pure; an editor-empty plan ("<p></p>") counts as missing."""
    if (change.change_type or "normal").strip().lower() in NO_PLAN_NEEDED:
        return []
    out = []
    if not (change.planned_start and change.planned_end):
        out.append("a planned window (start and end)")
    if not html_to_text(change.implementation_plan or "").strip():
        out.append("an implementation plan")
    if not html_to_text(change.backout_plan or "").strip():
        out.append("a backout plan")
    return out


def _require_ready(change) -> None:
    missing = missing_for_submit(change)
    if missing:
        listed = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
        raise HTTPException(status_code=400,
                            detail=f"Before this change can be submitted for approval, add {listed}. "
                                   "Use Edit in the Implementation section.")


# ─── ticket status follows the change lifecycle (QA r4 #9) ───────────────────
# approval_state → status labels (lower-case) a tenant's change workflow may use.
# Closed/Cancelled are handled by _sync_terminal_status; draft is the entry status.
LIFECYCLE_LABELS = {
    # ITIL "Authorise" is the CAB step in the seeded change workflow (Draft → Assess → Authorise → …)
    "pending_approval": ("pending approval", "awaiting approval", "cab review", "awaiting cab",
                         "authorise", "authorize", "authorisation", "authorization"),
    "approved": ("approved",),
    "scheduled": ("scheduled",),
    "in_progress": ("in progress", "implementing", "implementation", "implement"),
    "review": ("review", "in review", "post implementation review", "pir"),
    "rejected": ("rejected",),
}


def lifecycle_status(statuses, state: str):
    """The status row matching `state` among `statuses` (a change-process one beats a
    shared one; earlier alias wins), or None. Pure."""
    aliases = LIFECYCLE_LABELS.get(state or "")
    if not aliases:
        return None
    hits = [s for s in statuses if (s.label_agent or "").strip().lower() in aliases]
    hits.sort(key=lambda s: (0 if (s.process or "") == "change" else 1,
                             aliases.index(s.label_agent.strip().lower())))
    return hits[0] if hits else None


def _sync_lifecycle_status(db: Session, tid: int, change: HDTicket) -> None:
    """Move the change's ticket status to the one named for its approval_state, so the
    header, list and stepper agree with the lifecycle. No matching status = no move."""
    try:
        with db.begin_nested():  # a missing status table must not abort the caller's txn
            rows = (db.query(HDTicketStatus)
                    .filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.enabled == True,  # noqa: E712
                            or_(HDTicketStatus.process.in_(("change", "shared")),
                                HDTicketStatus.process.is_(None)))
                    .all())
    except Exception:  # noqa: BLE001 — no status table (bare unit-test DB): nothing to follow
        logger.warning("helpdesk.change: could not read statuses to follow the lifecycle", exc_info=True)
        return
    target = lifecycle_status(rows, change.approval_state or DRAFT)
    if target is not None and change.status_id != target.id:
        tickets._apply_status_change(db, tid, change, target)
        db.commit()


def heal_lifecycle_status(db: Session, tid: int) -> int:
    """Boot heal: a change submitted before its workflow's status names were known still
    sits in Draft while its lifecycle moved on (QA r7 #277). Re-sync each one. Returns moves."""
    moved = 0
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.process == "change",
                    HDTicket.approval_state.in_(tuple(LIFECYCLE_LABELS)))
            .all())
    for change in rows:
        before = change.status_id
        _sync_lifecycle_status(db, tid, change)
        moved += change.status_id != before
    return moved


def _get_change(db: Session, tid: int, cid: int) -> Optional[HDTicket]:
    return (
        db.query(HDTicket)
        .filter(HDTicket.id == cid, HDTicket.tenant_id == tid)
        .first()
    )


def _sync_terminal_status(db: Session, tid: int, cid: int, label: str, cancelled: bool = False) -> None:
    """Move a change's TICKET status to its terminal label (Closed/Cancelled) and
    close the SLA clock. A change's authoritative lifecycle is `approval_state`; its
    ticket-status track is disjoint (it may sit at 'Approved', not in the change
    status chain), so there's no seeded transition into 'Closed' — we set it
    directly and recompute the SLA here, which stamps the resolution. Idempotent."""
    ticket = _get_change(db, tid, cid)
    # r16: Cancelled is created when the tenant has none (it used to end the change "Closed")
    st = tickets.cancelled_end.cancelled_status(db, tid) if cancelled else tickets._status_by_label(db, tid, label)
    if st is None and cancelled:  # only when an admin made "Cancelled" an open status
        st = tickets._status_by_label(db, tid, tickets.CLOSED_LABEL)
    if not ticket or not st or ticket.status_id == st.id:
        return
    old_cat = ticket.status_category
    ticket.status_id = st.id
    ticket.status_category = st.category
    if cancelled or tickets.ends_unresolved(st):  # r10: a cancelled change was never resolved
        tickets.cancelled_end.close_unresolved(ticket, datetime.utcnow())
    elif st.category == tickets.RESOLVED and ticket.resolution_date is None:
        ticket.resolution_date = datetime.utcnow()
    try:
        sla.recompute(db, ticket, prev_status_category=old_cat)
    except Exception:  # noqa: BLE001 — SLA close must never block the state change
        pass
    if cancelled:  # its SLA no longer applies (the cancelled-is-not-resolved rule)
        ticket.agreement_status = tickets.cancelled_end.NOT_APPLICABLE
    db.commit()


def _apply(db: Session, tid: int, cid: int, action: str,
           extra: Optional[dict] = None, actor_email: Optional[str] = None) -> dict:
    """Fetch, guard the transition (400 if illegal), write the new approval_state
    (+ any extra extension fields) through Agent A's update_ticket, then record the
    process action in the central audit log (before→after approval_state)."""
    ticket = _get_change(db, tid, cid)
    if not ticket:
        return {"ok": False, "error": "not found"}
    from_state = ticket.approval_state or DRAFT
    to_state = _target_state(action, from_state)  # may raise 400
    payload = {"approval_state": to_state}
    if extra:
        payload.update(extra)
    r = tickets.update_ticket(db, tid, cid, payload)
    if r.get("ok"):
        hd_audit(
            db, tenant_id=tid, actor_email=actor_email,
            action=f"change.{action}", entity="change", entity_id=cid,
            before={"approval_state": from_state},
            after={"approval_state": to_state},
        )
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
        _sync_lifecycle_status(db, tid, ticket)
    return r


# ─── approvals / CAB wire-up (flow #3+#4 → live change flow) ──────────────────
class VoteBody(BaseModel):
    role: Optional[str] = None       # the ROLE-* the approver is voting as (CAB)
    comment: Optional[str] = None


def _open_approval(db: Session, tid: int, cid: int) -> Optional[HDApproval]:
    """The pending approval gating this change, if any."""
    return (db.query(HDApproval)
            .filter(HDApproval.tenant_id == tid, HDApproval.ticket_id == cid,
                    HDApproval.state == "pending")
            .order_by(HDApproval.id.desc())
            .first())


def submit_and_route(db: Session, tid: int, cid: int, actor_email: Optional[str]) -> dict:
    """Submit a change, then route it: a Standard/pre-authorised change (no CAB
    needed per the seeded rules) auto-approves; anything else opens a CAB/ECAB
    approval and FREEZES the SLA clock while it waits (approval_state drives the
    SLA pause in sla.recompute)."""
    pre = _get_change(db, tid, cid)
    if pre is not None and (pre.approval_state or DRAFT) == DRAFT:
        _require_ready(pre)  # Normal/Emergency need a window + both plans (400, friendly list)
    if pre is not None:  # wave-e: a window inside a change freeze can't be submitted (emergency excepted)
        change_calendar.check_freeze(db, tid, pre, pre.planned_start, pre.planned_end)
    r = _apply(db, tid, cid, "submit", actor_email=actor_email)
    if not r.get("ok"):
        return r
    change = _get_change(db, tid, cid)
    req = approvals.requirements_for_change(db, tid, change)
    if req is None:
        _apply(db, tid, cid, "approve",
               {"approved_by": "system:auto-standard", "approved_at": datetime.utcnow()},
               actor_email=actor_email)
        return {"ok": True, "approval_state": "approved", "cab": False, "auto_approved": True}
    ap = approvals.open_approval(db, tid, change, kind=req["kind"],
                                 required_quorum=req["required_quorum"],
                                 required_role_codes=req["required_role_codes"],
                                 opened_by=actor_email)
    # phase-2 §4: when the CAB was forced by CI exposure, record WHY on the change
    # itself so the change list/detail + UI read it with no extra join.
    escalation_reason = req.get("escalation_reason")
    if escalation_reason:
        change.escalation_reason = escalation_reason
    try:
        sla.recompute(db, change, prev_status_category=change.status_category)
    except Exception:  # noqa: BLE001 — SLA pause must never block opening the CAB
        pass
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor_email, action="change.cab_opened",
             entity="change", entity_id=cid,
             after={"kind": ap.kind, "required_quorum": ap.required_quorum,
                    "escalation_reason": escalation_reason})
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return {"ok": True, "approval_state": "pending_approval", "cab": True,
            "approval_id": ap.id, "required_quorum": ap.required_quorum,
            "escalation_reason": escalation_reason}


def vote(db: Session, tid: int, cid: int, actor_email: Optional[str], decision: str,
         role: Optional[str] = None, comment: Optional[str] = None) -> dict:
    """Cast an approve/reject on the change's open approval (CAB), resuming the SLA
    clock once the approval is decided. Segregation of duties: the voter must not
    be the change's raiser. With no open approval, falls back to the legacy
    single-approver action so older changes still work."""
    change = _get_change(db, tid, cid)
    if not change:
        return {"ok": False, "error": "not found"}
    raiser = (change.raised_by or "").strip().lower()
    if raiser and raiser == (actor_email or "").strip().lower():
        raise HTTPException(status_code=400,
                            detail="You cannot vote on a change you raised (segregation of duties).")
    ap = _open_approval(db, tid, cid)
    if ap is None:
        extra = ({"approved_by": actor_email, "approved_at": datetime.utcnow()}
                 if decision == "approve" else None)
        return _apply(db, tid, cid, decision, extra, actor_email=actor_email)
    was_state = change.approval_state
    approvals.cast_vote(db, tid, ap.id, actor_email, decision, role=role, comment=comment)
    db.refresh(change)
    if change.approval_state in ("approved", "rejected"):
        try:
            sla.recompute(db, change, prev_status_category=change.status_category)
        except Exception:  # noqa: BLE001
            pass
    db.commit()
    _sync_lifecycle_status(db, tid, change)
    hd_audit(db, tenant_id=tid, actor_email=actor_email, action=f"change.vote.{decision}",
             entity="change", entity_id=cid,
             after={"approval_state": change.approval_state, "approval_id": ap.id})
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    tickets.emit_change_approved(db, tid, change, was_state)  # r18-api webhook
    return {"ok": True, "approval_state": change.approval_state, "approval_id": ap.id}


class ScheduleBody(BaseModel):
    planned_start: Optional[datetime] = None
    planned_end: Optional[datetime] = None


class CancelBody(BaseModel):
    reason: Optional[str] = Field(None, max_length=2000)


class OriginBody(BaseModel):
    # the incident/problem this change was raised from (Batch 4 linkage A)
    origin_ticket_id: int


def _log_origin(db: Session, tid: int, change: HDTicket, before: Optional[int], after: Optional[int]) -> None:
    """r13 (prod #22): linking / unlinking a change's origin shows in both tickets' activity."""
    if before == after:
        return
    for oid, verb in ((before, "unlinked"), (after, "linked")):
        other = _get_change(db, tid, oid) if oid else None  # tenant-scoped fetch by id
        if other is not None:
            tickets._activity(db, tid, change, f"{verb} {'from' if verb == 'unlinked' else 'to'} #{oid}")
            tickets._activity(db, tid, other, f"{verb} change #{change.id}")


def set_origin(db: Session, tid: int, cid: int, origin_ticket_id: Optional[int],
               actor_email: Optional[str] = None) -> dict:
    """Link (or, with None, unlink) the incident/problem a change originated from.
    Validates both tickets are in THIS tenant, the target is an incident or
    problem, and the change does not originate from itself; infers origin_process
    from the target. Writes through Agent A's update_ticket."""
    change = _get_change(db, tid, cid)
    if not change:
        return {"ok": False, "error": "not found"}
    if (change.process or "") != "change":
        raise HTTPException(status_code=400, detail="origin can only be set on a change")

    if origin_ticket_id is None:
        payload = {"origin_ticket_id": None, "origin_process": None}
    else:
        origin = (db.query(HDTicket)
                  .filter(HDTicket.id == origin_ticket_id, HDTicket.tenant_id == tid)
                  .first())
        if origin is None:
            raise HTTPException(status_code=400,
                                detail="origin ticket does not exist in this tenant")
        if origin.id == change.id:
            raise HTTPException(status_code=400, detail="a change cannot originate from itself")
        op = (origin.process or "incident")
        if op not in ("incident", "problem"):
            raise HTTPException(status_code=400,
                                detail="a change can only originate from an incident or problem")
        payload = {"origin_ticket_id": origin.id, "origin_process": op}

    before = change.origin_ticket_id
    r = tickets.update_ticket(db, tid, cid, payload)
    if r.get("ok"):
        _log_origin(db, tid, change, before, payload["origin_ticket_id"])
        if payload["origin_ticket_id"] != before:
            stamp(db, tid, change.id, [payload["origin_ticket_id"]], actor_email)
        hd_audit(db, tenant_id=tid, actor_email=actor_email, action="change.set_origin",
                 entity="change", entity_id=cid, after=payload)
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return r


TERMINAL_STATES = {"closed", "cancelled", "rejected"}


class PlanBody(BaseModel):
    """Editable implementation details of a change (shown on the change detail)."""
    implementation_plan: Optional[str] = Field(None, max_length=RICH_MAX)  # rte: editor HTML
    backout_plan: Optional[str] = Field(None, max_length=RICH_MAX)
    test_plan: Optional[str] = Field(None, max_length=RICH_MAX)
    planned_start: Optional[datetime] = None
    planned_end: Optional[datetime] = None


def update_plan(db: Session, tid: int, cid: int, payload: dict,
                actor_email: Optional[str] = None) -> dict:
    """Edit the plans / planned window of a not-yet-finished change. A closed,
    cancelled or rejected change is a record and stays read-only."""
    change = _get_change(db, tid, cid)
    if not change or (change.process or "") != "change":
        return {"ok": False, "error": "not found"}
    if (change.approval_state or DRAFT) in TERMINAL_STATES:
        raise HTTPException(status_code=400, detail="A finished change can no longer be edited")
    for k in ("planned_start", "planned_end"):  # stored naive-UTC, like every HD datetime
        d = payload.get(k)
        if d is not None and d.tzinfo is not None:
            payload[k] = d.astimezone(timezone.utc).replace(tzinfo=None)
    start = payload.get("planned_start", change.planned_start)
    end = payload.get("planned_end", change.planned_end)
    if start and end and end <= start:
        raise HTTPException(status_code=400, detail="The planned end must be after the start")
    r = tickets.update_ticket(db, tid, cid, payload)
    if r.get("ok"):
        # plans are free text → log field NAMES only (as problem.update does).
        hd_audit(db, tenant_id=tid, actor_email=actor_email, action="change.update_plan",
                 entity="change", entity_id=cid, after={"fields_set": sorted(payload.keys())})
        db.commit()
    return r


# ─── B25 Post-Implementation Review (structured, recorded in the Review stage) ─
class PirBody(BaseModel):
    outcome: Literal["successful", "successful_with_issues", "failed", "rolled_back"]
    objectives_met: bool
    incidents_caused: int = Field(0, ge=0, le=100000)
    lessons_learned: str = Field("", max_length=RICH_MAX)


def save_pir(db: Session, tid: int, cid: int, body: PirBody,
             actor_email: Optional[str]) -> dict:
    """Record the PIR on a change in the Review stage. reviewed_by/at are stamped
    from the signed-in user and the server clock, never taken from the client.
    Re-saving while still in Review replaces the previous PIR."""
    change = _get_change(db, tid, cid)
    if not change or (change.process or "") != "change":
        return {"ok": False, "error": "not found"}
    if (change.approval_state or DRAFT) != "review":
        raise HTTPException(status_code=400,
                            detail="A post-implementation review can only be recorded in the Review stage")
    pir = {**body.model_dump(), "lessons_learned": clean_rich(body.lessons_learned.strip()),
           "reviewed_by": actor_email, "reviewed_at": datetime.utcnow().isoformat()}
    change.pir = json.dumps(pir)
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor_email, action="change.pir",
             entity="change", entity_id=cid,
             after={"outcome": pir["outcome"], "objectives_met": pir["objectives_met"],
                    "incidents_caused": pir["incidents_caused"]})
    db.commit()
    return {"ok": True, "pir": pir}


# ─── B22 governance sign-off on closure ──────────────────────────────────────
CLOSURE_KIND = "closure"


class CompleteBody(BaseModel):
    comment: Optional[str] = Field(None, max_length=2000)


def complete_with_signoff(db: Session, tid: int, cid: int, actor_email: Optional[str],
                          comment: Optional[str] = None) -> dict:
    """Close a reviewed change AND record the closure as an explicit governance
    approval (HDApproval kind='closure', decided at once, with the closer's vote +
    comment), so the sign-off who/when/why is on the change's approval trail."""
    r = _apply(db, tid, cid, "complete", actor_email=actor_email)
    if not r.get("ok"):
        return r
    _sync_terminal_status(db, tid, cid, "Closed")
    now = datetime.utcnow()
    ap = HDApproval(tenant_id=tid, ticket_id=cid, kind=CLOSURE_KIND, required_quorum=1,
                    state="approved", opened_by=actor_email, opened_at=now, decided_at=now)
    db.add(ap)
    db.flush()
    db.add(HDApprovalVote(approval_id=ap.id, approver=actor_email or "unknown",
                          decision="approve", comment=(comment or "").strip() or None,
                          voted_at=now))
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor_email, action="change.closure_signoff",
             entity="change", entity_id=cid,
             after={"approval_id": ap.id, "with_comment": bool((comment or "").strip())})
    db.commit()
    return {**r, "closure_approval_id": ap.id}


@router.get("")
def list_changes(db: Session = Depends(get_db), _: bool = Depends(require_processes_view)):
    return tickets.list_tickets(db, tenant_id(db), process="change")


@router.post("/{cid}/submit")
def submit_change(cid: int, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_processes_manage)):
    return submit_and_route(db, tenant_id(db), cid, current_user.email)


@router.post("/{cid}/approve")
def approve_change(cid: int, body: Optional[VoteBody] = None, db: Session = Depends(get_db),
                   current_user: GRCUser = Depends(require_auth),
                   _: bool = Depends(require_processes_manage)):
    return vote(db, tenant_id(db), cid, current_user.email, "approve",
                role=(body.role if body else None), comment=(body.comment if body else None))


@router.post("/{cid}/reject")
def reject_change(cid: int, body: Optional[VoteBody] = None, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_processes_manage)):
    return vote(db, tenant_id(db), cid, current_user.email, "reject",
                role=(body.role if body else None), comment=(body.comment if body else None))


@router.post("/{cid}/schedule")
def schedule_change(cid: int, body: ScheduleBody, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_processes_manage)):
    ch = _get_change(db, tenant_id(db), cid)
    if ch is not None:  # wave-e: refuse a window inside a change freeze (emergency excepted)
        change_calendar.check_freeze(db, tenant_id(db), ch, body.planned_start or ch.planned_start,
                                     body.planned_end or ch.planned_end)
    return _apply(db, tenant_id(db), cid, "schedule",
                  {"planned_start": body.planned_start, "planned_end": body.planned_end},
                  actor_email=current_user.email)


@router.post("/{cid}/start")
def start_change(cid: int, db: Session = Depends(get_db),
                 current_user: GRCUser = Depends(require_auth),
                 _: bool = Depends(require_processes_manage)):
    return _apply(db, tenant_id(db), cid, "start", actor_email=current_user.email)


@router.post("/{cid}/review")
def review_change(cid: int, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_processes_manage)):
    return _apply(db, tenant_id(db), cid, "review", actor_email=current_user.email)


@router.post("/{cid}/complete")
def complete_change(cid: int, body: Optional[CompleteBody] = None, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_processes_manage)):
    # approval_state=closed, close the ticket status (+SLA), and record the
    # governance closure sign-off on the approval trail.
    return complete_with_signoff(db, tenant_id(db), cid, current_user.email,
                                 body.comment if body else None)


@router.put("/{cid}")
def update_change_plan(cid: int, body: PlanBody, db: Session = Depends(get_db),
                       current_user: GRCUser = Depends(require_auth),
                       _: bool = Depends(require_processes_manage)):
    return update_plan(db, tenant_id(db), cid, body.model_dump(exclude_unset=True),
                       current_user.email)


@router.post("/{cid}/pir")
def record_pir(cid: int, body: PirBody, db: Session = Depends(get_db),
               current_user: GRCUser = Depends(require_auth),
               _: bool = Depends(require_processes_manage)):
    return save_pir(db, tenant_id(db), cid, body, current_user.email)


def cancel(db: Session, tid: int, cid: int, actor_email: Optional[str], reason: Optional[str] = None) -> dict:
    """Cancel a change from any state: approval_state=cancelled, its pending CAB approval withdrawn, the ticket
    ended Cancelled (the status is created when the tenant has none) with cancelled_on and no resolution, so
    the SLA stops and Resolve is gone. The reason is kept on the ticket and its activity."""
    r = _apply(db, tid, cid, "cancel", actor_email=actor_email)
    if r.get("ok"):
        ticket = _get_change(db, tid, cid)
        if ticket is not None:  # r13: a cancelled change withdraws its pending CAB approval
            approvals.withdraw_pending(db, tid, ticket, actor_email)
            why = (reason or "").strip()
            if why:
                ticket.resolution_details = why
            tickets._activity(db, tid, ticket, "cancelled the change" + (f": {why[:400]}" if why else ""))
            db.commit()
        _sync_terminal_status(db, tid, cid, "Cancelled", cancelled=True)
    return r


@router.post("/{cid}/cancel")
def cancel_change(cid: int, body: Optional[CancelBody] = None, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_processes_manage)):
    reason = ((body.reason if body else None) or "").strip()
    if not reason:  # qa5: the approvers and the change owner see why it ended
        raise HTTPException(status_code=400, detail="Say why the change is cancelled.")
    return cancel(db, tenant_id(db), cid, current_user.email, reason)


@router.post("/{cid}/link-origin")
def link_origin(cid: int, body: OriginBody, db: Session = Depends(get_db),
                current_user: GRCUser = Depends(require_auth),
                _: bool = Depends(require_processes_manage)):
    return set_origin(db, tenant_id(db), cid, body.origin_ticket_id, current_user.email)


@router.post("/{cid}/unlink-origin")
def unlink_origin(cid: int, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_processes_manage)):
    return set_origin(db, tenant_id(db), cid, None, current_user.email)


if __name__ == "__main__":  # pure transition-map self-check, no DB
    from fastapi import HTTPException as _HE

    legal = [("submit", "draft"), ("approve", "pending_approval"),
             ("schedule", "approved"), ("start", "scheduled"),
             ("review", "in_progress"), ("complete", "review"),
             ("reject", "pending_approval")]
    for action, frm in legal:
        assert _target_state(action, frm) == TRANSITIONS[action][1], (action, frm)
    # cancel from anywhere
    for frm in ("draft", "approved", "in_progress", "review"):
        assert _target_state("cancel", frm) == "cancelled"
    # illegal moves → 400
    for action, bad in [("approve", "draft"), ("start", "approved"),
                        ("complete", "in_progress"), ("submit", "approved"),
                        ("reject", "approved")]:
        try:
            _target_state(action, bad)
        except _HE as e:
            assert e.status_code == 400
        else:
            raise AssertionError(f"{action} from {bad} should be illegal")
    print("change.py transition map OK")
