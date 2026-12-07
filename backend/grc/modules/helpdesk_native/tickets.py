"""Ticket core — the converted engine (logic spec §0, §3, §4; contract §A3–§A5,
§A12–§A15).

Faithful native port of the Frappe HD Ticket lifecycle the Help Desk UI drives:
list / detail (ticket + SLA block + merged conversation) / create / status /
reply / update / assign. SLA business-hours math and the assignment-rule
strategy are delegated to the `sla` / `assignment` modules.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ...models import (
    HDTicket,
    HDTicketStatus,
    HDTicketPriority,
    HDPriorityMatrix,
    HDStateTransition,
    HDTicketType,
    HDDepartment,
    HDBusinessService,
    HDConfigurationItem,
    HDSupportGroupMap,
    Team,
    HDAgent,
    HDSettings,
    HDCommunication,
    HDTicketComment,
    HDTicketActivity,
    HDTicketFeedbackOption,
    HDTicketWorklog,
    GRCUser,
    get_db,
)
from ...routers.auth_router import require_auth
from . import sla, assignment, cmdb_admin, sla_watch
from . import locations, custom_fields  # wave-e
from . import first_response  # r7-flow: only genuine agent responses stamp it
from . import resolution_gate  # r9: a real resolve needs a code + notes
from . import cancelled_end  # r10: Cancelled/Rejected is closed, not resolved
from . import relations  # r14 G2: who linked a raised/converted record
from .sla_state import ends_unresolved
from .common import (
    iso, ticket_row, ticket_detail, tenant_id, require_edit,
    require_tickets_delete,
)
from .audit import hd_audit
from .html_sanitize import clean_rich, is_html, rich_payload  # rte

logger = logging.getLogger(__name__)

RESOLVED = "Resolved"
PAUSED = "Paused"
CLOSED_LABEL = "Closed"

# ─── ITSM process + priority matrix (spec §0, §1, §4) ────────────────────────
PROCESSES = {"incident", "problem", "change", "service_request", "question"}

# Built-in impact x urgency -> priority name (§4), the owner's workbook grid
# (P1 – Critical … P5 – Planning); a tenant's own grc_hd_priority_matrix wins.
PRIORITY_MATRIX = {
    "high":   {"high": "P1 – Critical", "medium": "P2 – High",   "low": "P3 – Medium"},
    "medium": {"high": "P2 – High",     "medium": "P3 – Medium", "low": "P4 – Low"},
    "low":    {"high": "P3 – Medium",   "medium": "P4 – Low",    "low": "P5 – Planning"},
}

# extension columns create/update accept (process handled separately — set-once).
_EXT_DATETIME = ("planned_start", "planned_end", "approved_at")
_EXT_FIELDS = (
    "impact", "urgency",
    "change_type", "change_risk", "planned_start", "planned_end",
    "implementation_plan", "backout_plan", "test_plan",
    "approval_state", "approved_by", "approved_at", "escalation_reason",
    "root_cause", "workaround", "known_error", "problem_resolution", "symptom",
    "linked_incident_ids",
    "origin_ticket_id", "origin_process",
    "request_category", "request_subcategory",
    "incident_category_id", "problem_category_id", "change_category_id",
)

# §A (Batch 4) — origin_ticket_id is an int id (or None to unlink).
_EXT_INT = ("origin_ticket_id", "incident_category_id", "problem_category_id", "change_category_id")


def priority_name_from_matrix(impact: Optional[str], urgency: Optional[str]) -> Optional[str]:
    """Pure §4 lookup — priority *name* for an (impact, urgency) pair, or None."""
    return PRIORITY_MATRIX.get((impact or "").strip().lower(), {}).get(
        (urgency or "").strip().lower())


def priority_from_matrix(db: Session, tid: int, impact: Optional[str],
                         urgency: Optional[str]) -> Optional[int]:
    """§4. Resolve an (impact, urgency) pair to a tenant HDTicketPriority.id.

    Prefers the tenant's OWN ingested priority matrix (grc_hd_priority_matrix,
    seeded from the ITSM workbook) so the owner's authored impact x urgency grid
    is authoritative. Falls back to the built-in ITIL 4-level names only when the
    tenant has no matrix row for that cell (e.g. before the ITSM seed has run),
    so behaviour is unchanged on un-seeded tenants. Missing cell → None."""
    imp = (impact or "").strip().lower()
    urg = (urgency or "").strip().lower()
    if imp and urg:
        cell = (
            db.query(HDPriorityMatrix.priority_id)
            .filter(HDPriorityMatrix.tenant_id == tid,
                    func.lower(HDPriorityMatrix.impact) == imp,
                    func.lower(HDPriorityMatrix.urgency) == urg)
            .first()
        )
        if cell and cell[0]:
            return cell[0]
    # fallback: built-in matrix name -> tenant priority by name
    name = priority_name_from_matrix(impact, urgency)
    if not name:
        return None
    from .sla_unify import code_for  # by code too, so a not-yet-renamed 'Medium' (P3) still matches
    p = (
        db.query(HDTicketPriority)
        .filter(HDTicketPriority.tenant_id == tid,
                or_(HDTicketPriority.name == name, HDTicketPriority.code == code_for(name)))
        .order_by(HDTicketPriority.id.asc())
        .first()
    )
    return p.id if p else None


def _as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _as_dt(v) -> Optional[datetime]:
    """Stored form of an API datetime: naive UTC. An offset ("Z", "+05:00") is converted
    to UTC; a value with no offset is taken as UTC already (the UI sends UTC ISO)."""
    if v in (None, ""):
        return None
    if not isinstance(v, datetime):
        try:
            v = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"{v!r} is not a valid date and time.")
    return v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v


def _extension_kwargs(payload: dict) -> dict:
    """Pull + coerce the §1 extension fields present in `payload` (store what's
    sent — no per-process gating, spec §2)."""
    out: dict = {}
    for f in _EXT_FIELDS:
        if f not in payload:
            continue
        v = payload[f]
        if f == "known_error":
            out[f] = _as_bool(v)
        elif f in _EXT_INT:
            out[f] = int(v) if v not in (None, "") else None
        elif f == "linked_incident_ids":
            out[f] = json.dumps(v) if isinstance(v, (list, tuple)) else v
        elif f in _EXT_DATETIME:
            out[f] = _as_dt(v)
        else:
            out[f] = v
    start, end = out.get("planned_start"), out.get("planned_end")
    if start and end and end <= start:
        raise HTTPException(status_code=400, detail="The planned end must be after the planned start.")
    return out


def _parse_linked_ids(v) -> list:
    if not v:
        return []
    try:
        d = json.loads(v)
        return d if isinstance(d, list) else []
    except (ValueError, TypeError):
        return []


def _parse_json_obj(v) -> Optional[dict]:
    try:
        d = json.loads(v) if v else None
    except (ValueError, TypeError):
        return None
    return d if isinstance(d, dict) else None


def _process_fields(ticket: "HDTicket") -> dict:
    """process + all extension fields, serialized (dates → iso, ids → list) so
    every ticket shape carries them (FE picks the ones the process needs, §2)."""
    return {
        "process": ticket.process or "incident",
        "impact": ticket.impact,
        "urgency": ticket.urgency,
        "change_type": ticket.change_type,
        "change_risk": ticket.change_risk,
        "planned_start": iso(ticket.planned_start),
        "planned_end": iso(ticket.planned_end),
        "implementation_plan": ticket.implementation_plan,
        "backout_plan": ticket.backout_plan,
        "test_plan": ticket.test_plan,
        "approval_state": ticket.approval_state,
        "approved_by": ticket.approved_by,
        "approved_at": iso(ticket.approved_at),
        "escalation_reason": ticket.escalation_reason,
        "pir": _parse_json_obj(ticket.pir),
        "root_cause": ticket.root_cause,
        "workaround": ticket.workaround,
        "known_error": bool(ticket.known_error),
        "problem_resolution": ticket.problem_resolution,
        "symptom": ticket.symptom,
        "linked_incident_ids": _parse_linked_ids(ticket.linked_incident_ids),
        "origin_ticket_id": ticket.origin_ticket_id,
        "origin_process": ticket.origin_process,
        "request_category": ticket.request_category,
        "request_subcategory": ticket.request_subcategory,
        "support_group_code": ticket.support_group_code,
    }


# ─── affected-CI linkage (phase-2 §1–§2) ─────────────────────────────────────
def _validate_ci(db: Session, tid: int, ci_id: int) -> HDConfigurationItem:
    """The CI must exist in THIS tenant and not be retired, else 400 (§1)."""
    ci = (
        db.query(HDConfigurationItem)
        .filter(HDConfigurationItem.id == ci_id, HDConfigurationItem.tenant_id == tid)
        .first()
    )
    if ci is None:
        raise HTTPException(status_code=400, detail=f"CI {ci_id} does not exist in this tenant")
    if (ci.status or "").strip().lower() == "retired":
        raise HTTPException(status_code=400, detail=f"CI {ci_id} is retired and cannot be linked")
    return ci


def _validate_bs(db: Session, tid: int, bs_id: int) -> None:
    """A business service linked explicitly must belong to this tenant (400)."""
    bs = (
        db.query(HDBusinessService)
        .filter(HDBusinessService.id == bs_id, HDBusinessService.tenant_id == tid)
        .first()
    )
    if bs is None:
        raise HTTPException(status_code=400,
                            detail=f"business service {bs_id} does not exist in this tenant")


def _ci_bs_maps(db: Session, tid: int, rows: list) -> tuple[dict, dict]:
    """Batch-load the CI + business-service objects referenced by `rows` (no N+1)."""
    ci_ids = {t.ci_id for t in rows if t.ci_id}
    bs_ids = {t.business_service_id for t in rows if t.business_service_id}
    ci_map: dict = {}
    if ci_ids:
        for c in (db.query(HDConfigurationItem)
                  .filter(HDConfigurationItem.tenant_id == tid,
                          HDConfigurationItem.id.in_(ci_ids)).all()):
            ci_map[c.id] = c
    bs_map: dict = {}
    if bs_ids:
        for b in (db.query(HDBusinessService)
                  .filter(HDBusinessService.tenant_id == tid,
                          HDBusinessService.id.in_(bs_ids)).all()):
            bs_map[b.id] = b
    return ci_map, bs_map


def _ci_link_fields(ticket: "HDTicket", ci_map: dict, bs_map: dict) -> dict:
    """The `ci` + `business_service` objects a ticket row/detail carries (§2).
    `ci` reuses cmdb_admin.ci_ticket_ref so exposure/pci/… match GET /cis."""
    ci = ci_map.get(ticket.ci_id) if ticket.ci_id else None
    bs = bs_map.get(ticket.business_service_id) if ticket.business_service_id else None
    return {
        "ci": cmdb_admin.ci_ticket_ref(ci) if ci else None,
        "business_service": ({"id": bs.id, "name": bs.name} if bs else None),
    }


def _notify(fn_name: str, db: Session, tid: int, ticket: "HDTicket", *args) -> None:
    """Fire an outbound-mail hook, swallowing any failure so a mail problem can
    never break the ticket operation. `mail` is imported lazily to avoid the
    mail<->tickets import cycle. Local-only: a no-op without a configured account."""
    try:
        from . import mail
        getattr(mail, fn_name)(db, tid, ticket, *args)
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk.mail hook %s failed", fn_name, exc_info=True)


def _chat_reply(db: Session, tid: int, ticket: "HDTicket", content: str) -> None:
    """Send a committed public reply to the WhatsApp number that raised the ticket
    (channels.send_reply notes its own failures). Never breaks the reply."""
    if not (ticket.raised_by or "").startswith("whatsapp:"):
        return
    try:
        from . import channels
        channels.send_reply(db, tid, ticket, content)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("helpdesk.whatsapp reply hook failed ticket=%s", ticket.id, exc_info=True)


def _event(fn_name: str, db: Session, tid: int, ticket: "HDTicket", **kw) -> None:
    """Fire an agent notification (bell + email, helpdesk_native.notify) AFTER the ticket
    operation has committed, then commit the bell rows. Never breaks the operation."""
    try:
        from . import notify
        getattr(notify, fn_name)(db, tid, ticket, **kw)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("helpdesk.notify event %s failed", fn_name, exc_info=True)
    _emit(_EMIT_FOR.get(fn_name, fn_name), db, tid, ticket)


# notify event name -> outbound integration event name
_EMIT_FOR = {"customer_replied": "reply_added"}


def _emit(event: str, db: Session, tid: int, ticket: "HDTicket") -> None:
    """Hand a committed ticket event to outbound integrations (webhooks / Teams,
    owned by grc.modules.itsm_integrations). Lazy import; a missing module or any
    failure is swallowed so it can never break the ticket operation."""
    from .rca.service import on_ticket_event  # AI RCA: episode on resolve, optional auto-RCA (never raises)
    on_ticket_event(db, tid, event, ticket)
    from .collab_posts import on_event as collab_post  # night-b: Teams/Slack channel posts (never raises)
    collab_post(db, tid, event, ticket)
    from .kb_capture import on_event as kb_capture  # ai-kb: AI knowledge draft from a resolved ticket (never raises)
    kb_capture(db, tid, event, ticket)
    from grc.modules.itsm_integrations.sync_engine import on_event as itsm_sync  # two-way ITSM sync (never raises)
    itsm_sync(db, tid, event, ticket)
    try:
        from grc.modules.itsm_integrations import dispatch
    except ImportError:
        return
    try:
        dispatch.emit(db, tid, event, ticket)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("itsm_integrations emit %s failed", event, exc_info=True)


def _emit_status(db: Session, tid: int, ticket: "HDTicket", old_category: Optional[str]) -> None:
    _emit("status_changed", db, tid, ticket)
    if ticket.status_category == RESOLVED and old_category != RESOLVED:
        _emit("ticket_resolved", db, tid, ticket)


def _watchers(db: Session, tid: int, ticket: "HDTicket", what: str, actor: Optional[str]) -> None:
    """Bell + email the ticket's watchers after commit (watchers.py; never raises)."""
    from . import watchers  # lazy: watchers imports this module
    watchers.notify_watchers(db, tid, ticket, what, actor)


def _status_what(ticket: "HDTicket", old_category: Optional[str]) -> str:
    if ticket.status_category == RESOLVED and old_category != RESOLVED:
        return "resolved"
    return f"status changed to {ticket.status.label_agent if ticket.status else 'unknown'}"

# delete is admin-grade (Frappe `is_admin()` gate) — mapped to AVA RBAC via the
# shared `require_tickets_delete` gate (helpdesk:tickets:delete). The Administrator
# role and the tenant primary contact pass automatically; any other role needs the
# permission granted explicitly, so "only administrators can delete tickets" holds
# unless a tenant deliberately delegates it.


# ─── lookups ───────────────────────────────────────────────────────────────
def _get_ticket(db: Session, tid: int, name: str) -> Optional[HDTicket]:
    """Tenant-scoped fetch by the contract `name` (= our integer PK as string)."""
    try:
        pk = int(name)
    except (TypeError, ValueError):
        return None
    return (
        db.query(HDTicket)
        .filter(HDTicket.id == pk, HDTicket.tenant_id == tid)
        .first()
    )


def _status_by_label(db: Session, tid: int, label: str) -> Optional[HDTicketStatus]:
    return (
        db.query(HDTicketStatus)
        .filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.label_agent == label)
        .first()
    )


def _default_open_status(db: Session, tid: int,
                         process: Optional[str] = None) -> Optional[HDTicketStatus]:
    """The entry (Open) status for a brand-new ticket. Statuses are per-process:
    change/service_request carry their own order-0 entry ("Draft"/"Submitted"),
    while incident/problem start their own list at order 1 and share the order-0
    "New" (process "shared"). So the entry status is the lowest-order enabled Open
    status among {this process, "shared"}, preferring the process-specific one on a
    tie. Passing no process (or a settings "Open" label) keeps the old behaviour.
    (Without the process filter every service_request/incident defaulted to a
    change's "Draft" — whichever order-0 row the DB happened to return first.)"""
    base = db.query(HDTicketStatus).filter(
        HDTicketStatus.tenant_id == tid,
        HDTicketStatus.category == "Open",
        HDTicketStatus.enabled == True,  # noqa: E712
    )
    if process:
        rows = base.filter(HDTicketStatus.process.in_([process, "shared"])).all()
        if rows:
            rows.sort(key=lambda s: (s.order if s.order is not None else 9999,
                                     0 if s.process == process else 1))
            return rows[0]
    s = _status_by_label(db, tid, "Open")
    if s:
        return s
    return base.order_by(HDTicketStatus.order.asc()).first()


# ─── lifecycle (spec §3.1) ───────────────────────────────────────────────────
def is_valid_status_transition(old_status, new_status) -> bool:
    """§3.1 `is_valid_status_transition`: false for new/unchanged, and closing an
    already-Resolved-category ticket (Resolved→Closed) is NOT a valid transition
    — it wraps up an outcome, so resolution timestamps are preserved, not
    re-stamped. Gates SLA recompute + resolution stamping."""
    if new_status is None or old_status is None:
        return False
    if old_status.id == new_status.id:
        return False
    if old_status.category == RESOLVED and new_status.category == RESOLVED:
        return False
    return True


def transition_allowed(db: Session, tid: int, ticket, new_status,
                       system: bool = False) -> tuple[bool, Optional[str]]:
    """Flow #2 — enforce the data-driven state machine (grc_hd_state_transition,
    seeded from the workbook's 'Allowed Next'). Returns (ok, reason).

    Only enforces when the tenant has transitions seeded for THIS ticket's process
    (so legacy / un-seeded tenants are unchanged). A no-op (same status) is always
    allowed. A matched transition carrying guard='approved' additionally requires
    the ticket to be approved first — the bridge to the approvals engine (#3).
    `system`: an integration's own recovery signal (NMS "up" alert) may resolve its
    ticket from any status; callers audit it as a system resolution (r5-ops)."""
    cur = ticket.status_id
    if cur is None or new_status.id == cur:
        return True, None
    if not ticket.assigned_agent and (new_status.label_agent or "").strip().lower() == "assigned":
        return False, "Pick an assignee first. The ticket moves to Assigned once someone owns it."
    if resolution_gate.approval_refusal(ticket, new_status):  # r13: approval pending -> only Cancel
        return False, resolution_gate.NEEDS_DECISION
    if system and new_status.category == RESOLVED:
        return True, None
    if new_status.category == RESOLVED and (ticket.process or "") == "service_request":
        from . import fulfilment  # lazy: fulfilment imports this module
        if fulfilment.all_done(db, tid, ticket):
            return True, None  # qa5 #314: every task ticked = delivered, whatever open status it still shows
    process = (ticket.process or "incident")
    defined = (db.query(HDStateTransition.id)
               .filter(HDStateTransition.tenant_id == tid,
                       HDStateTransition.process == process).first())
    if defined is None:
        return True, None  # this process has no state machine seeded → don't enforce
    row = (db.query(HDStateTransition)
           .filter(HDStateTransition.tenant_id == tid,
                   HDStateTransition.process == process,
                   HDStateTransition.from_status_id == cur,
                   HDStateTransition.to_status_id == new_status.id)
           .first())
    if row is None:
        from .status_flow import refusal  # r4: plain words + where it CAN go
        return False, refusal(db, tid, process, cur, new_status.label_agent)
    if row.guard == "approved" and (getattr(ticket, "approval_state", None) or "") != "approved":
        return False, f"This needs approval before it can move to {new_status.label_agent}."
    return True, None


def _auto_advance_on_assign(db: Session, tid: int, ticket: HDTicket) -> None:
    """ITSM: taking ownership of an un-worked ticket advances it from its entry
    status to the next working status, where the seeded state machine allows it
    (incident New→Assigned, problem New→Investigation). Scoped tightly:

      * only from the process ENTRY status (so re-assigning a ticket already in
        progress never moves it),
      * only to the lowest-order *Open* status reachable by a seeded transition
        (so a would-be jump into a Paused/Resolved state — e.g. a service_request
        at 'Submitted', whose only forward hop is the Paused 'Pending Approval' —
        is left alone and the approval gate still runs),
      * skipped for 'change', whose lifecycle is driven by submit/CAB, not
        assignment,
      * always re-checked through transition_allowed (respects the state machine +
        any guard='approved').
    """
    process = ticket.process or "incident"
    if process == "change":
        return
    cur = ticket.status
    if cur is None:
        return
    entry = _default_open_status(db, tid, process)
    if entry is None or cur.id != entry.id:
        return
    nxt = (
        db.query(HDTicketStatus)
        .join(HDStateTransition, HDStateTransition.to_status_id == HDTicketStatus.id)
        .filter(HDStateTransition.tenant_id == tid,
                HDStateTransition.process == process,
                HDStateTransition.from_status_id == cur.id,
                HDTicketStatus.tenant_id == tid,
                HDTicketStatus.category == "Open")
        .order_by(HDTicketStatus.order.asc())
        .first()
    )
    if nxt is None:
        return
    ok, _ = transition_allowed(db, tid, ticket, nxt)
    if ok:
        _apply_status_change(db, tid, ticket, nxt)


def _activity(db: Session, tid: int, ticket: HDTicket, action: str) -> None:
    """Append a change-log row (the native Version/Info-comment equivalent, §4.3)."""
    db.add(HDTicketActivity(tenant_id=tid, ticket_id=ticket.id, action=action))


def _apply_status_change(db: Session, tid: int, ticket: HDTicket, new_status: HDTicketStatus) -> None:
    """Set the status and run the hooks that flow from it (spec §1.4, §3.2)."""
    now = datetime.utcnow()
    old_status = ticket.status
    old_cat = ticket.status_category
    valid = is_valid_status_transition(old_status, new_status)

    # Status always changes at the data layer (§3.1); the gate only controls
    # SLA recompute + resolution stamping.
    ticket.status_id = new_status.id
    ticket.status_category = new_status.category

    if valid:
        # set_resolution_date (§1.4): leaving Resolved nulls it; entering Resolved
        # (and not already stamped, or category changed) stamps now.
        if new_status.category != RESOLVED:
            ticket.resolution_date = None
            ticket.resolution_time = None
            ticket.cancelled_on = None
        elif ends_unresolved(new_status):  # r10: Cancelled/Rejected ends without a resolution
            cancelled_end.close_unresolved(ticket, now)
            if (ticket.approval_state or "") in resolution_gate.PENDING:  # r13: cancelling withdraws it
                from .approvals import withdraw_pending  # lazy: approvals imports tickets
                withdraw_pending(db, tid, ticket)
        elif ticket.resolution_date is None or old_cat != RESOLVED:
            ticket.resolution_date = now
        # r7: no first-response stamp here. This runs for system moves too (approval
        # parking, auto-close, cancel), which are not a response; first_response.py stamps
        # only genuine agent responses, before this recompute.
        sla.recompute(db, ticket, prev_status_category=old_cat)

    label = new_status.label_agent
    _activity(db, tid, ticket, f"changed status to {label}")

    # CSAT feedback email when the status reaches the configured feedback status
    # (handle_email_feedback). Fires on any real status change, including the
    # Resolved→Closed transition that is_valid_status_transition rejects, so it is
    # checked here rather than inside the `valid` block above.
    if old_status is None or old_status.id != new_status.id:
        try:
            from . import mail
            if mail.feedback_status_matches(db, tid, new_status):
                mail.notify_feedback(db, tid, ticket)
        except Exception:  # noqa: BLE001 — mail must never break the status change
            logger.warning("helpdesk.mail feedback hook failed", exc_info=True)

        # Cross-module status sync: reflect a resolve/reopen into any vulnerability
        # finding whose pushed ticket is this one (external_ticket_id == str(ticket.id);
        # HDTicket has no `name` — referencing it threw AttributeError and broke every
        # resolve/reopen). "resolved" advances the finding's remediation plan; "reopened"
        # reactivates it. The vuln-side fn only flushes (no commit), so it's atomic with
        # this status change. Lazy + non-fatal (never break the status change).
        norm = ("resolved" if new_status.category == RESOLVED
                else "reopened" if old_cat == RESOLVED else None)
        if norm:
            try:
                from grc.services import itsm_service
                itsm_service.reflect_native_ticket_status(db, tid, str(ticket.id), norm)
            except Exception:  # noqa: BLE001
                logger.warning("helpdesk: vuln link reflect failed (non-fatal)", exc_info=True)


# ─── reads ───────────────────────────────────────────────────────────────────
def agent_emails(db: Session, tid: int) -> set:
    return {(u or "").strip().lower() for (u,) in
            db.query(HDAgent.user).filter(HDAgent.tenant_id == tid).all()}


def ticket_channel(t, from_finding: bool, agents: set) -> str:
    """Intake channel: Security finding / Email / Portal / Agent. No schema change:
    derived from the finding link, the email/portal intake flags, and the raiser."""
    if from_finding:
        return "Security finding"
    if getattr(t, "intake_channel", None):  # r13 (prod #18): stamped at create, wins over the guesses below
        return t.intake_channel
    if t.email_account:
        return "Email"
    if t.via_customer_portal:
        return "Portal"
    raiser = (t.raised_by or "").strip().lower()
    if raiser.startswith("whatsapp:"):  # channels.py chat intake
        return "WhatsApp"
    if raiser.startswith("alert:"):  # r13: an NMS / SIEM alert (itsm_integrations intake)
        return "Monitoring"
    if raiser.startswith(("api:", "integration:")):  # itsm_integrations intake
        return "API"
    if raiser.startswith("maintenance:"):  # maintenance.py recurring schedules
        return "Preventive maintenance"
    # a non-agent raiser is a requester self-serving (rows from before the portal flag)
    return "Portal" if raiser and raiser not in agents else "Agent"


def _origin_fields(db: Session, tid: int, rows: list) -> dict:
    """Per-ticket {str(id): {department, source, source_kind, source_finding_id}} so
    the list + detail can show WHERE a ticket came from (Hasan's ask). Batched +
    non-fatal. Source precedence: a vulnerability finding (via VulnTicketLink) →
    another ticket it was raised from (origin_process #id) → the intake channel
    (ticket_channel). The department is its own field, never the Source."""
    dept_ids = {t.department_id for t in rows if t.department_id}
    dept_names = (
        {d.id: d.name for d in db.query(HDDepartment).filter(HDDepartment.id.in_(dept_ids)).all()}
        if dept_ids else {}
    )
    origins: dict = {}
    try:
        from grc.services import itsm_service
        origins = itsm_service.native_ticket_origins(db, tid, [str(t.id) for t in rows])
    except Exception:  # noqa: BLE001 — origin labelling must never break the list
        logger.warning("helpdesk: ticket origin lookup failed (non-fatal)", exc_info=True)
    agents = agent_emails(db, tid)
    out: dict = {}
    for t in rows:
        dept = dept_names.get(t.department_id)
        vid = origins.get(str(t.id))
        if vid:
            src, kind, fid = "Vulnerability finding", "vulnerability", vid
        elif t.origin_ticket_id and t.origin_process:
            src = f"{(t.origin_process or '').replace('_', ' ').title()} #{t.origin_ticket_id}"
            kind, fid = "linked", None
        else:  # department stays in its own field; Source is the intake channel
            src, fid = ticket_channel(t, False, agents), None
            kind = src.lower()
        out[str(t.id)] = {"department": dept, "source": src,
                          "source_kind": kind, "source_finding_id": fid,
                          "channel": ticket_channel(t, bool(vid), agents)}  # r6-dash: the dashboard's channel
    return out


def list_tickets(db: Session, tid: int, status: Optional[str] = None,
                 q: Optional[str] = None, process: Optional[str] = None,
                 raised_by: Optional[str] = None, **filters) -> dict:
    """§A3 / §2. FE calls with no params (filters/sorts/groups client-side over
    the full list); `status`/`q`/`process` honoured if passed. Each row carries
    `process` + all extension fields so the per-process pages can render.
    `status`/`q` stay positional for the existing all-process list caller.
    `raised_by` filters to one requester's own tickets at the SQL layer — the
    requester portal passes it so a user can never see another user's tickets."""
    from . import team_scope  # r3-assign: "restrict tickets to own team" (portal keeps raised_by)
    query = db.query(HDTicket).filter(HDTicket.tenant_id == tid, *([] if raised_by else team_scope.where(db)))
    if raised_by:
        query = query.filter(func.lower(HDTicket.raised_by) == raised_by.lower())
    rows = query.order_by(HDTicket.updated_at.desc()).all()
    from . import drill  # r6-dash: the dashboard's drill-down filters, same definitions as its cards
    rows = drill.apply(db, tid, rows, filters.get("drill") or {})
    ci_map, bs_map = _ci_bs_maps(db, tid, rows)
    origin = _origin_fields(db, tid, rows)
    risk = sla_watch.at_risk_ids(db, tid)  # tickets with a fired pre-breach warning
    now = datetime.utcnow()
    # logged time is agent-only: the requester portal (raised_by set) doesn't get it
    spent = {} if raised_by else dict(
        db.query(HDTicketWorklog.ticket_id, func.sum(HDTicketWorklog.minutes))
        .filter(HDTicketWorklog.tenant_id == tid).group_by(HDTicketWorklog.ticket_id).all())
    locs = locations.loc_map(db, tid) if any(t.location_id for t in rows) else {}  # wave-e
    from .tags import tag_map  # night-a: lazy, tags is a leaf module
    tagged = {} if raised_by else tag_map(db, tid)  # tags are agent-side labels
    out = [{**ticket_row(t), **_process_fields(t), **_ci_link_fields(t, ci_map, bs_map),
            **locations.row_fields(t, locs),
            **origin.get(str(t.id), {}),
            "sla_at_risk": t.id in risk and t.agreement_status != "Failed" and t.status_category != RESOLVED,
            **drill.row_fields(t, now),
            **({} if raised_by else {"time_spent_minutes": int(spent.get(t.id) or 0),
                                     "tags": tagged.get(t.id, [])})}
           for t in rows]
    if process:
        out = [r for r in out if (r.get("process") or "incident") == process]
    if status:
        out = [r for r in out if (r.get("status") or "") == status]
    if q:
        s = q.lower()
        out = [r for r in out if s in (str(r.get("subject") or "") + str(r.get("name") or "")).lower()]
    summary: dict = {}
    for r in out:
        k = r.get("status") or "Open"
        summary[k] = summary.get(k, 0) + 1
    return {"tickets": out, "summary": summary, "total": len(out)}


def _conversation(db: Session, tid: int, ticket: HDTicket) -> list:
    """Merge replies + internal notes + activity into one list, sorted asc by
    date (§A4, §4). The UI prepends `ticket.description` as the opening received
    bubble, so no opening row is synthesized here."""
    items = []
    for c in (
        db.query(HDCommunication)
        .filter(HDCommunication.tenant_id == tid, HDCommunication.reference_ticket_id == ticket.id)
        .all()
    ):
        items.append({
            "id": c.id,
            "type": "sent" if c.sent_or_received == "Sent" else "received",
            "sender": c.sender,
            "content": c.content,
            "date": c.communication_date or c.created_at,
        })
    for n in (
        db.query(HDTicketComment)
        .filter(HDTicketComment.tenant_id == tid, HDTicketComment.reference_ticket_id == ticket.id)
        .all()
    ):
        items.append({
            "id": n.id,
            "type": "comment",
            "sender": n.commented_by,
            "content": n.content,
            "date": n.created_at,
        })
    for a in (
        db.query(HDTicketActivity)
        .filter(HDTicketActivity.tenant_id == tid, HDTicketActivity.ticket_id == ticket.id)
        .all()
    ):
        items.append({
            "type": "activity",
            "sender": "system",
            "content": a.action,
            "date": a.created_at,
        })
    items.sort(key=lambda x: x["date"] or datetime.min)
    return [{**x, "date": iso(x["date"])} for x in items]


def get_detail(db: Session, tid: int, name: str) -> dict:
    """§A4. Not-found → {"ticket": null, "conversation": []} (never 4xx, §E)."""
    ticket = _get_ticket(db, tid, name)
    if not ticket:
        return {"ticket": None, "conversation": []}
    ci_map, bs_map = _ci_bs_maps(db, tid, [ticket])
    origin = _origin_fields(db, tid, [ticket])
    return {
        "ticket": {**ticket_detail(ticket, sla.compute_sla_block(db, ticket)),
                   **_process_fields(ticket),
                   **_ci_link_fields(ticket, ci_map, bs_map),
                   **origin.get(str(ticket.id), {})},
        "conversation": _conversation(db, tid, ticket),
    }


def meta(db: Session, tid: int) -> dict:
    """§A5 status/priority/type pickers."""
    statuses = (
        db.query(HDTicketStatus)
        .filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.enabled == True)  # noqa: E712
        .order_by(HDTicketStatus.order.asc())
        .all()
    )
    priorities = (
        db.query(HDTicketPriority)
        .filter(HDTicketPriority.tenant_id == tid, HDTicketPriority.disabled == False)  # noqa: E712
        .all()
    )
    types = (
        db.query(HDTicketType)
        .filter(HDTicketType.tenant_id == tid, HDTicketType.disabled == False)  # noqa: E712
        .all()
    )
    feedback = (
        db.query(HDTicketFeedbackOption)
        .filter(HDTicketFeedbackOption.tenant_id == tid, HDTicketFeedbackOption.disabled == False)  # noqa: E712
        .all()
    )
    priorities = sorted(priorities, key=lambda p: (p.rank or 99, p.name or ""))  # P1 … P5
    return {
        "priorities": [p.name or p.level for p in priorities],
        "ticket_types": [t.name for t in types if t.name],
        "statuses": [{"name": s.label_agent, "category": s.category, "process": s.process,
                      "resolves": resolution_gate.resolves(s)} for s in statuses],  # r9: bulk Resolve dialog
        "feedback_options": [{"label": f.label, "rating": f.rating} for f in feedback],
    }


# ─── writes ────────────────────────────────────────────────────────────────
def _support_group_team(db: Session, tid: int, code: Optional[str]) -> Optional[int]:
    """The AVA team a support group (GRP-*) routes to, from Governance → Support
    groups (HDSupportGroupMap.team_id). None when unset/unmapped — mirrors
    resolve_department_team so an unmapped group just leaves routing unchanged."""
    if not code:
        return None
    row = (db.query(HDSupportGroupMap)
           .filter(HDSupportGroupMap.tenant_id == tid, HDSupportGroupMap.code == code)
           .first())
    return row.team_id if row else None


def create_ticket(db: Session, tid: int, payload: dict, raised_by: Optional[str] = None,
                  enforce_required_fields: bool = False) -> dict:
    """§0/§5/§2 create. Defaults status to the open status when unset; priority is
    taken from payload or derived from the impact/urgency matrix. `process`
    defaults to 'incident' and is set once. Auto-assign is delegated to the
    assignment engine."""
    payload = rich_payload(payload)  # rte: editor HTML is sanitized before it is stored
    process = (payload.get("process") or "").strip().lower() or "incident"
    if process not in PROCESSES:
        raise HTTPException(status_code=400, detail=f"unknown process '{process}'")

    status_id = payload.get("status_id")
    if not status_id:
        s = _default_open_status(db, tid, process)
        status_id = s.id if s else None
        status_cat = s.category if s else None
    else:
        s = db.query(HDTicketStatus).filter(
            HDTicketStatus.id == status_id, HDTicketStatus.tenant_id == tid).first()
        status_cat = s.category if s else None

    # §2: derive priority from the matrix when not given but impact+urgency are.
    priority_id = payload.get("priority_id")
    if not priority_id and payload.get("impact") and payload.get("urgency"):
        priority_id = priority_from_matrix(db, tid, payload.get("impact"), payload.get("urgency"))

    ext = _extension_kwargs(payload)
    location_id = locations.validate_location(db, tid, payload.get("location_id"))  # wave-e
    cf_values = custom_fields.clean_values(db, tid, process, payload.get("custom_fields"),  # wave-e
                                           enforce_required=enforce_required_fields,
                                           category_id=ext.get("incident_category_id"))  # F16: AI incident fields
    if process == "change" and not ext.get("approval_state"):
        ext["approval_state"] = "draft"  # §2: change tickets start in draft

    # §1: affected CI (agent-set at triage). Validate it belongs to this tenant and
    # is not retired; inherit the CI's business service when the ticket has none.
    ci_id = payload.get("ci_id")
    business_service_id = payload.get("business_service_id")
    if ci_id is not None:
        ci = _validate_ci(db, tid, ci_id)
        if ci.business_service_id and not business_service_id:
            business_service_id = ci.business_service_id
        location_id = location_id or ci.location_id  # ui-polish: no location of its own -> the CI's
    if business_service_id is not None:
        _validate_bs(db, tid, business_service_id)

    # §A7 support-group routing: a ticket tagged with a support group (GRP-*) routes
    # to that group's mapped AVA team when no team was set explicitly — the
    # support-group mirror of department→team routing.
    support_group_code = (payload.get("support_group_code") or "").strip() or None
    agent_group_id = payload.get("agent_group_id")
    if not agent_group_id and support_group_code:
        agent_group_id = _support_group_team(db, tid, support_group_code)

    ticket = HDTicket(
        tenant_id=tid,
        subject=payload.get("subject") or "(no subject)",
        description=payload.get("description"),
        raised_by=payload.get("raised_by") or raised_by,
        status_id=status_id,
        status_category=status_cat,
        priority_id=priority_id,
        ticket_type_id=payload.get("ticket_type_id"),
        agent_group_id=agent_group_id,
        support_group_code=support_group_code,
        department_id=payload.get("department_id"),  # AVA net-new intake department
        customer_id=payload.get("customer_id"),
        contact=payload.get("contact"),
        ci_id=ci_id,
        business_service_id=business_service_id,
        process=process,
        location_id=location_id,
        custom_fields=custom_fields.dumps(cf_values),
        **ext,
    )
    db.add(ticket)
    db.flush()  # assign the PK before auto-assign / return
    # §1c: an explicit assignee wins over auto-assign — if they can take tickets. The
    # New-ticket form refuses a bad pick with a 400 first; internal creators (CSAT
    # follow-up, integrations, mail) fall back to auto-assignment via resolve_assignee.
    if payload.get("assigned_agent"):
        resolve_assignee(db, tid, ticket, payload["assigned_agent"])
    else:
        assignment.auto_assign(db, ticket)
    if ticket.assigned_agent:
        _auto_advance_on_assign(db, tid, ticket)  # r9: owned from the start -> New->Assigned, as assign() does
    # §A4: compute the SLA now so a brand-new ticket shows response_by/resolution_by/
    # agreement_status immediately (not only on the first status change). Guarded —
    # a ticket must still be created when no SLA policy matches.
    try:
        sla.recompute(db, ticket, prev_status_category=None)
    except Exception:  # noqa: BLE001 — SLA failure must never block ticket creation
        logger.warning("helpdesk: SLA recompute on create failed", exc_info=True)
    relations.stamp(db, tid, ticket.id, [*relations._linked_ids(ticket.linked_incident_ids), ticket.origin_ticket_id],
                    raised_by)  # r14 G2: a convert / raised change / find-root-cause problem links as it is made
    db.commit()
    # H3 audit — ids + which fields were set, never the free-text subject/description.
    hd_audit(
        db, tenant_id=tid, actor_email=raised_by,
        action="ticket.create", entity="ticket", entity_id=ticket.id,
        after={
            "process": process,
            "status_id": status_id,
            "priority_id": priority_id,
            "fields_set": sorted(k for k, v in payload.items() if v not in (None, "")),
        },
    )
    # acknowledgement email to the raiser (gated by HD Settings.send_acknowledgement_email)
    _notify("notify_acknowledgement", db, tid, ticket)
    _emit("ticket_created", db, tid, ticket)
    # tell the assignee (or the team lead) a new ticket is theirs
    _event("ticket_assigned", db, tid, ticket, actor=raised_by, created=True)
    return {"ok": True, "name": str(ticket.id)}


def set_status(db: Session, tid: int, name: str, status_label: str,
               actor_email: Optional[str] = None, system: bool = False,
               require_resolution: bool = False) -> dict:
    """§A12. Status by label (the UI sends the status `name` = our label).
    `system` = an integration's recovery resolve (see transition_allowed); audited as such.
    `require_resolution` (the agent endpoints): a real resolve must go through resolve()."""
    ticket = _get_ticket(db, tid, name)
    if not ticket:
        return {"ok": False, "error": "not found"}
    new_status = _status_by_label(db, tid, status_label)
    if not new_status:
        return {"ok": False, "error": "That status doesn't exist any more. Refresh the page and pick another."}
    ok, reason = transition_allowed(db, tid, ticket, new_status, system=system)
    if not ok:
        return {"ok": False, "error": reason, "code": "transition"}
    if require_resolution and resolution_gate.refusal(ticket, new_status):
        return {"ok": False, "error": resolution_gate.NEEDS_RESOLVE, "code": "transition"}
    old_label = ticket.status.label_agent if ticket.status else None
    old_category = ticket.status_category
    if not system:
        first_response.on_agent_status(db, tid, ticket, new_status)
    _apply_status_change(db, tid, ticket, new_status)
    db.commit()
    hd_audit(
        db, tenant_id=tid, actor_email=actor_email,
        action="ticket.system_resolve" if system else "ticket.status_change", entity="ticket",
        entity_id=ticket.id, before={"status": old_label}, after={"status": new_status.label_agent},
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    _emit_status(db, tid, ticket, old_category)
    _watchers(db, tid, ticket, _status_what(ticket, old_category), actor_email)
    return {"ok": True}


RESOLUTION_CODES = (
    "Solved (permanently)", "Solved (workaround)", "Not reproducible", "Duplicate",
    "Request fulfilled", "Cancelled by requester", "Referred to vendor",
)


def _resolved_status(db: Session, tid: int, process: Optional[str]) -> Optional[HDTicketStatus]:
    """The process's Resolved-category status (lowest order; process-specific wins over shared)."""
    rows = (db.query(HDTicketStatus)
            .filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.category == RESOLVED,
                    HDTicketStatus.enabled == True)  # noqa: E712
            .all())
    proc = process or "incident"
    rows = [s for s in rows if s.process in (proc, "shared", None)  # never another process's status
            and resolution_gate.resolves(s)]  # r9: never Cancelled / Rejected
    rows.sort(key=lambda s: (0 if s.process == proc else 1, s.order if s.order is not None else 9999))
    return rows[0] if rows else None


def resolve(db: Session, tid: int, name: str, code: str, notes: str,
            notify_requester: bool = False, actor_email: Optional[str] = None,
            system: bool = False) -> dict:
    """Resolve with a required resolution code + notes. The code/notes are saved in the
    SAME commit as the status change, so a refused transition saves nothing. Optionally
    the notes go to the requester as a public reply (email via reply-via-agent)."""
    if code not in RESOLUTION_CODES:
        return {"ok": False, "error": "pick a resolution code"}
    notes = clean_rich((notes or "").strip())  # rte
    if not notes:
        return {"ok": False, "error": "resolution notes are required"}
    ticket = _get_ticket(db, tid, name)
    if not ticket:
        return {"ok": False, "error": "not found"}
    if ticket.status_category == RESOLVED:  # double-click / second tab must not overwrite
        return {"ok": False, "error": "already resolved"}
    target = _resolved_status(db, tid, ticket.process)
    if not target:
        return {"ok": False, "error": "no Resolved status is configured for this process"}
    ticket.resolution_code, ticket.resolution_details = code, notes
    if not system and ticket.first_responded_on is None:
        ticket.first_responded_on = datetime.utcnow()  # an agent's resolution notes answer the requester
    res = set_status(db, tid, name, target.label_agent, actor_email=actor_email, system=system)
    if not res.get("ok"):
        db.rollback()  # set_status refused before committing: drop the code/notes too
        return res
    notified = None
    if notify_requester:
        # the resolve is already committed: a failed reply must not turn it into an error
        try:
            reply(db, tid, name, {"content": f"<p><strong>Resolved — {code}</strong></p>"
                                 + (notes if is_html(notes) else f"<p>{_html_escape(notes)}</p>")},
                  sender=actor_email)
            notified = True
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.warning("helpdesk: resolve reply to requester failed ticket=%s", name, exc_info=True)
            notified = False
    from . import ticket_family  # lazy (ui-polish): it imports this module
    ticket_family.after_resolve(db, tid, ticket, notify_requester, actor_email)  # the parent's choice; never raises
    return {"ok": True, "status": target.label_agent, "notified": notified}


def _html_escape(s: str) -> str:
    import html
    return html.escape(s).replace("\n", "<br>")


def reply(db: Session, tid: int, name: str, body: dict, sender: Optional[str] = None) -> dict:
    """§A13. internal=True → internal note (HDTicketComment); else a public reply
    (HDCommunication, Sent). Public reply stamps first/last agent response (§1.4)."""
    ticket = _get_ticket(db, tid, name)
    if not ticket:
        return {"ok": False, "error": "not found"}
    content = clean_rich(body.get("content") or body.get("body") or "")  # rte
    is_public = not body.get("internal")
    files = _reply_files(db, tid, ticket, body.get("attachments"), sender)  # r14 G3: files attached in the composer
    if files:
        content += "<p><strong>Attached:</strong> " + ", ".join(_html_escape(f.filename) for f in files) + "</p>"
    if body.get("internal"):
        db.add(HDTicketComment(
            tenant_id=tid, reference_ticket_id=ticket.id,
            content=content, commented_by=sender,
        ))
        _activity(db, tid, ticket, "added an internal note")
    else:
        comm = _public_reply(db, tid, ticket, content, sender)
        db.flush()
        for f in files:
            f.reply_id = comm.id
    db.commit()
    hd_audit(
        db, tenant_id=tid, actor_email=sender,
        action="ticket.reply", entity="ticket", entity_id=ticket.id,
        after={"internal": bool(body.get("internal")), "has_content": bool(content)},
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    if is_public:
        # reply-via-agent email to the customer (gated by enable_reply_email_via_agent)
        _notify("notify_reply_via_agent", db, tid, ticket, content)
        _chat_reply(db, tid, ticket, content)
        _emit("reply_added", db, tid, ticket)
        _watchers(db, tid, ticket, "new reply", sender)
    else:
        _emit("note_added", db, tid, ticket)
    return {"ok": True}


def _public_reply(db: Session, tid: int, ticket: HDTicket, content: str,
                  sender: Optional[str]) -> "HDCommunication":
    """Agent's public reply write (HDCommunication, Sent) + first/last-response
    stamping (§1.4). No commit — the caller owns the transaction, so a bulk
    reply can fan out across many tickets in one unit of work."""
    now = datetime.utcnow()
    comm = HDCommunication(
        tenant_id=tid, reference_ticket_id=ticket.id,
        sent_or_received="Sent", sender=sender, content=content,
        communication_date=now,
    )
    db.add(comm)
    if ticket.first_responded_on is None:
        ticket.first_responded_on = now
    ticket.last_agent_response = now
    _activity(db, tid, ticket, "replied")
    return comm


def _reply_files(db: Session, tid: int, ticket: HDTicket, ids, sender: Optional[str] = None) -> list:
    """r14 G3: the composer's uploaded files that go with a reply or note: this ticket's own attachments, or
    (qa5) the sender's own draft uploads, which join this ticket now. Ids of other tickets / tenants / people's
    drafts are ignored, never linked."""
    from sqlalchemy import and_  # func, or_ are module imports
    from ...models import HDAttachment  # lazy: keeps this module's import list unchanged
    wanted = [int(i) for i in (ids or []) if str(i).isdigit()][:20]
    if not wanted:
        return []
    mine = (and_(HDAttachment.ticket_id.is_(None), HDAttachment.article_id.is_(None),
                 func.lower(HDAttachment.uploaded_by) == sender.lower()) if sender else None)
    rows = (db.query(HDAttachment).filter(HDAttachment.tenant_id == tid, HDAttachment.id.in_(wanted),
                                          or_(HDAttachment.ticket_id == ticket.id, *([mine] if mine is not None else [])))
            .order_by(HDAttachment.id).all())
    for f in rows:
        f.ticket_id = ticket.id  # a draft upload is on the ticket from the moment it is sent
    return rows


def update(db: Session, tid: int, name: str, payload: dict,
           actor_email: Optional[str] = None, require_resolution: bool = False) -> dict:
    """§A14. priority / ticket_type / status / agent_group by their label values.
    `require_resolution`: as set_status (agent edits must resolve through resolve())."""
    ticket = _get_ticket(db, tid, name)
    if not ticket:
        return {"ok": False, "error": "not found"}

    # before-snapshot of the enum/label fields this edit can touch (no PII).
    _before = {
        "priority": (ticket.priority.name or ticket.priority.level) if ticket.priority else None,
        "ticket_type": ticket.ticket_type.name if ticket.ticket_type else None,
        "status": ticket.status.label_agent if ticket.status else None,
        "agent_group": ticket.team.name if ticket.team else None,
        "ci_id": ticket.ci_id,
        "business_service_id": ticket.business_service_id,
        "department_id": ticket.department_id,
        "customer_id": ticket.customer_id,
        "contact": ticket.contact,
    }
    old_team_id, old_agent = ticket.agent_group_id, ticket.assigned_agent  # r3-assign
    _old_priority_id = ticket.priority_id

    # flow #2: validate a status change (if any) BEFORE mutating anything, so an
    # illegal transition rejects cleanly with no half-applied edit. Same data-driven
    # rule as set_status — this editor must not be a bypass.
    pending_status = None
    if payload.get("status"):
        pending_status = _status_by_label(db, tid, payload["status"])
        if pending_status is None:
            return {"ok": False, "error": "That status doesn't exist any more. Refresh the page and pick another."}
        if pending_status:
            ok, reason = transition_allowed(db, tid, ticket, pending_status)
            if not ok:
                return {"ok": False, "error": reason, "code": "transition"}
            if require_resolution and resolution_gate.refusal(ticket, pending_status):  # r9: resolving needs code + notes
                return {"ok": False, "error": resolution_gate.NEEDS_RESOLVE, "code": "transition"}

    if payload.get("priority"):
        from .sla_unify import canonical_name  # a caller still sending 'High' means 'P2 – High'
        p = (
            db.query(HDTicketPriority)
            .filter(HDTicketPriority.tenant_id == tid,
                    HDTicketPriority.name.in_({payload["priority"], canonical_name(payload["priority"]) or ""}))
            .first()
        )
        if p:
            ticket.priority_id = p.id
    if payload.get("ticket_type"):
        t = (
            db.query(HDTicketType)
            .filter(HDTicketType.tenant_id == tid, HDTicketType.name == payload["ticket_type"])
            .first()
        )
        if t:
            ticket.ticket_type_id = t.id
    if payload.get("agent_group"):
        team = (
            db.query(Team)
            .filter(Team.tenant_id == tid, Team.name == payload["agent_group"])
            .first()
        )
        if team:
            ticket.agent_group_id = team.id

    # §1: affected CI / business service. Membership check (not truthy) so an
    # explicit null clears — the /update route passes exclude_unset, so a value the
    # client actually sent as null reaches here as a present key with value None.
    if "ci_id" in payload:
        new_ci_id = payload["ci_id"]
        if new_ci_id is None:
            ticket.ci_id = None
        else:
            ci = _validate_ci(db, tid, new_ci_id)
            ticket.ci_id = ci.id
            if (ci.business_service_id and not ticket.business_service_id
                    and "business_service_id" not in payload):
                ticket.business_service_id = ci.business_service_id
            if ci.location_id and not ticket.location_id:  # ui-polish: prefill from the CI
                ticket.location_id = ci.location_id
    if "business_service_id" in payload:
        bs_id = payload["business_service_id"]
        if bs_id is None:
            ticket.business_service_id = None
        else:
            _validate_bs(db, tid, bs_id)
            ticket.business_service_id = bs_id

    # §A7 support group: setting it routes to the group's mapped team when the agent
    # didn't pick a team in this same edit (explicit null clears the group).
    if "support_group_code" in payload:
        code = (payload["support_group_code"] or "").strip() or None
        ticket.support_group_code = code
        if code and not payload.get("agent_group"):
            team_id = _support_group_team(db, tid, code)
            if team_id:
                ticket.agent_group_id = team_id
    assignment.route_to_team(db, ticket, old_team_id)  # r3-assign: the new team picks the agent

    # NET-NEW: editable intake department / customer / contact (the detail rail lets
    # agents correct these post-create). department_id is tenant-validated. Team is
    # deliberately NOT auto-rerouted here (unlike create) so a manual department
    # change never silently wipes the assignee — Team/Assignee are edited separately.
    if "department_id" in payload:
        did = payload["department_id"]
        if did is None:
            ticket.department_id = None
        elif db.query(HDDepartment).filter(HDDepartment.id == did, HDDepartment.tenant_id == tid).first():
            ticket.department_id = did
    if "customer_id" in payload:
        ticket.customer_id = payload["customer_id"]  # None clears
    if "contact" in payload:
        ticket.contact = (payload["contact"] or "").strip() or None

    old_category = ticket.status_category
    if pending_status is not None:
        first_response.on_agent_status(db, tid, ticket, pending_status)
        _apply_status_change(db, tid, ticket, pending_status)
    elif payload.get("priority") and ticket.priority_id != _old_priority_id:
        # rd-ticket: a new priority re-times the deadlines from the policy's target for it (a status change above
        # already recomputes). Same call as create; an SLA error never blocks the edit.
        try:
            sla.recompute(db, ticket, prev_status_category=ticket.status_category)
        except Exception:
            logger.warning("helpdesk: SLA recompute on priority change failed", exc_info=True)

    db.commit()
    if pending_status is not None:
        _emit_status(db, tid, ticket, old_category)
        _watchers(db, tid, ticket, _status_what(ticket, old_category), actor_email)
    _changed = {k: payload[k] for k in ("priority", "ticket_type", "status", "agent_group")
                if payload.get(k)}
    for k in ("ci_id", "business_service_id", "department_id", "customer_id", "contact"):
        if k in payload:
            _changed[k] = payload[k]
    if ticket.assigned_agent != old_agent:  # r3-assign: re-assigned by the team move
        _before["assigned_agent"], _changed["assigned_agent"] = old_agent, ticket.assigned_agent
    if _changed:
        hd_audit(
            db, tenant_id=tid, actor_email=actor_email,
            action="ticket.update", entity="ticket", entity_id=ticket.id,
            before={k: _before.get(k) for k in _changed}, after=_changed,
        )
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
        _emit("ticket_updated", db, tid, ticket)  # priority/team edits reach the two-way ITSM sync
    return {"ok": True}


def update_ticket(db: Session, tid: int, id, payload: dict) -> dict:
    """§2. Set the §1 process-extension fields a process detail panel / action
    edits (impact/urgency, change, problem, service-request fields + the change
    approval_state/approved_by/approved_at). `process` is set-once at create and
    is never changed here. Label-based priority/type/status edits go through
    `update()`."""
    payload = rich_payload(payload)  # rte
    ticket = _get_ticket(db, tid, str(id))
    if not ticket:
        return {"ok": False, "error": "not found"}
    was_approval, was_known = ticket.approval_state, bool(ticket.known_error)  # r18-api webhooks
    for k, v in _extension_kwargs(payload).items():
        setattr(ticket, k, v)
    # flow #1: keep priority in step with an impact/urgency edit — recompute from
    # the (workbook-seeded) matrix so a reclassification re-derives the P-level,
    # just as create does. Only when both are now present.
    if (payload.get("impact") is not None or payload.get("urgency") is not None) \
            and ticket.impact and ticket.urgency:
        pid = priority_from_matrix(db, tid, ticket.impact, ticket.urgency)
        if pid:
            ticket.priority_id = pid
    db.commit()
    emit_change_approved(db, tid, ticket, was_approval)
    if ticket.process == "problem" and ticket.known_error and not was_known:
        _emit("problem_known_error", db, tid, ticket)
    return {"ok": True, "name": str(ticket.id)}


def emit_change_approved(db: Session, tid: int, ticket: Optional["HDTicket"], was_state: Optional[str]) -> None:
    """r18-api: after commit, tell integrations (webhook change_approved) a change has just been approved:
    by a single approver or auto-approval (update_ticket above) or by the last CAB vote (approvals._decide)."""
    if ticket is not None and ticket.process == "change" and ticket.approval_state == "approved"             and was_state != "approved":
        _emit("change_approved", db, tid, ticket)


def _unassignable_reason(db: Session, tid: int, agent: str) -> Optional[str]:
    """Why `agent` can't take a ticket (not an agent here / deactivated), else None.
    The one check for every agent-picked assignee: manual + bulk assign and the
    New-ticket form (router.create_ticket; internal creators use resolve_assignee)."""
    row = db.query(HDAgent).filter(HDAgent.tenant_id == tid, HDAgent.user == agent).first()
    if not row:
        return f"'{agent}' is not an agent of this workspace"
    if row.is_active is False:
        return (f"{agent} is an inactive agent and can't be assigned tickets. "
                "Reactivate them on the Agents page or pick someone else.")
    from .workable import can_work  # r5-ops: the role must be able to open and edit tickets
    if not can_work(db, agent):
        return (f"{row.agent_name or agent} can't work tickets: their role has no Help Desk ticket access. "
                "Give them the Help Desk Agent role (Agents → Access) or pick someone else.")
    return None


def resolve_assignee(db: Session, tid: int, ticket: HDTicket, agent: str) -> Optional[str]:
    """Assign `agent` if they are an active agent here; otherwise never fail the flow:
    auto-assign instead (the team's strategy already skips inactive agents) and write an
    activity line saying why. Returns the assignee now on the ticket (None = unassigned).
    For internal creators; caller commits."""
    row = db.query(HDAgent.is_active).filter(HDAgent.tenant_id == tid, HDAgent.user == agent).first()
    from .workable import can_work  # r5-ops
    able = bool(row) and row[0] is not False and can_work(db, agent)
    if able:
        ticket.assigned_agent = agent
        return agent
    before = ticket.assigned_agent
    assignment.auto_assign(db, ticket)
    got = ticket.assigned_agent
    why = ("is not an agent of this workspace" if not row else "is inactive" if row[0] is False
           else "has no Help Desk ticket access")
    outcome = (f"auto-assigned to {got}" if got and got != before
               else f"kept with {got}" if got else "left unassigned (auto-assignment found nobody)")
    _activity(db, tid, ticket, f"{agent} {why}; {outcome}"[:500])
    return got


# Sentinel so assign() can tell "field omitted" (leave as-is) from "field = null"
# (explicit clear) — a team change must NOT wipe the agent, and vice versa.
_UNSET = object()


def assign(db: Session, tid: int, name: str, agent=_UNSET, team=_UNSET,
           actor_email: Optional[str] = None) -> dict:
    """§A15. agent = HD agent email, team = team name. Each is updated ONLY when
    passed (null clears, omitted leaves unchanged) — so setting the team no longer
    silently wipes the assignee (bug 1). A non-null agent must be a real, ACTIVE agent
    of this workspace (bug 2); a non-resolving team name is rejected rather than
    silently clearing the team."""
    ticket = _get_ticket(db, tid, name)
    if not ticket:
        return {"ok": False, "error": "not found"}
    old_agent = ticket.assigned_agent
    old_team = ticket.team.name if ticket.team else None
    old_team_id, routed = ticket.agent_group_id, None

    if agent is not _UNSET:
        if agent:
            err = _unassignable_reason(db, tid, agent)
            if err:
                return {"ok": False, "error": err}
            ticket.assigned_agent = agent
            _activity(db, tid, ticket, f"assigned to {agent}")
            _auto_advance_on_assign(db, tid, ticket)  # New→Assigned where the machine allows
        else:
            ticket.assigned_agent = None
            _activity(db, tid, ticket, "cleared assignee")

    if team is not _UNSET:
        if team:
            t = db.query(Team).filter(Team.tenant_id == tid, Team.name == team).first()
            if not t:
                return {"ok": False, "error": f"team '{team}' not found"}
            ticket.agent_group_id = t.id
            _activity(db, tid, ticket, f"moved to team {team}")
            if agent is _UNSET or not agent:  # an agent picked in this same call wins
                routed = assignment.route_to_team(db, ticket, old_team_id)  # the new team picks the agent
        else:
            ticket.agent_group_id = None
            _activity(db, tid, ticket, "cleared team")

    db.commit()
    hd_audit(
        db, tenant_id=tid, actor_email=actor_email,
        action="ticket.assign", entity="ticket", entity_id=ticket.id,
        before={"agent": old_agent, "team": old_team},
        after={"agent": ticket.assigned_agent,
               "team": ticket.team.name if ticket.team else None},
    )
    new_team = ticket.team.name if ticket.team else None
    if routed:  # route_to_team already belled the new agent / the waiting team's lead
        _emit("ticket_assigned", db, tid, ticket)
    elif (ticket.assigned_agent and ticket.assigned_agent != old_agent) or (
            not ticket.assigned_agent and new_team and new_team != old_team):
        _event("ticket_assigned", db, tid, ticket, actor=actor_email)
    return {"ok": True}


# ═══════════════════════════════════════════════════════════════════════════
# CONVERTED TAILS — api/ticket.py + hd_ticket.py functions not in the core above
# ═══════════════════════════════════════════════════════════════════════════

# ─── settings / status lookups (hd_ticket.py:51-64, HD Settings reads) ───────
def _settings(db: Session, tid: int) -> Optional[HDSettings]:
    """The tenant's HD Settings singleton row (grc_hd_settings). Settings are
    converted in a separate module; the tails read the row directly (per task)."""
    return db.query(HDSettings).filter(HDSettings.tenant_id == tid).first()


def _status_by_id(db: Session, tid: int, sid: Optional[int]) -> Optional[HDTicketStatus]:
    if not sid:
        return None
    return (
        db.query(HDTicketStatus)
        .filter(HDTicketStatus.id == sid, HDTicketStatus.tenant_id == tid)
        .first()
    )


def _default_open_status_for(db: Session, tid: int, ticket: HDTicket) -> Optional[HDTicketStatus]:
    """hd_ticket.py:51 `default_open_status` = SLA.default_ticket_status or HD
    Settings.default_ticket_status; falls back to the label-"Open"/enabled-Open
    heuristic (`_default_open_status`) when neither is configured."""
    if ticket.sla and ticket.sla.default_ticket_status_id:
        s = _status_by_id(db, tid, ticket.sla.default_ticket_status_id)
        if s:
            return s
    st = _settings(db, tid)
    if st and st.default_ticket_status_id:
        s = _status_by_id(db, tid, st.default_ticket_status_id)
        if s:
            return s
    return _default_open_status(db, tid, ticket.process)


def _reopen_status(db: Session, tid: int, ticket: HDTicket) -> Optional[HDTicketStatus]:
    """hd_ticket.py:58 `ticket_reopen_status` = SLA.ticket_reopen_status or HD
    Settings.ticket_reopen_status."""
    if ticket.sla and ticket.sla.ticket_reopen_status_id:
        s = _status_by_id(db, tid, ticket.sla.ticket_reopen_status_id)
        if s:
            return s
    st = _settings(db, tid)
    if st and st.ticket_reopen_status_id:
        return _status_by_id(db, tid, st.ticket_reopen_status_id)
    return None


def _has_agent_replied(db: Session, tid: int, ticket: HDTicket) -> bool:
    """hd_ticket.py:391 `has_agent_replied` — any Sent communication exists."""
    return (
        db.query(HDCommunication)
        .filter(
            HDCommunication.tenant_id == tid,
            HDCommunication.reference_ticket_id == ticket.id,
            HDCommunication.sent_or_received == "Sent",
        )
        .first()
        is not None
    )


# ─── bulk reply (api/ticket.py:7 bulk_reply) ─────────────────────────────────
def bulk_reply(db: Session, tid: int, ticket_ids: list, message: str,
               attachments: Optional[list] = None, sender: Optional[str] = None) -> dict:
    """api/ticket.py:7. Dedupe preserving the agent's order; resolve EVERY ticket
    first (tenant-scoped — the native equivalent of Frappe's per-doc write
    permission check) so one bad ticket doesn't leave the batch half done; then reply to each as a public agent reply, logging and
    continuing past a per-ticket failure (Frappe's try/except + frappe.log_error)."""
    # Files are uploaded per ticket (POST /tickets/{name}/attachments); bulk reply
    # never stored them, so refuse rather than drop them silently.
    if attachments:
        raise HTTPException(status_code=400, detail="Bulk reply does not take attachments. Upload files on each ticket instead.")
    if not ticket_ids:
        return {"ok": True, "replied": 0, "failed": []}

    # dedupe but keep the order the agent picked (api/ticket.py:16)
    ticket_ids = list(dict.fromkeys(ticket_ids))
    message = clean_rich(message)  # rte

    # check every ticket before writing anything (api/ticket.py:20-23): a ticket
    # not in this tenant aborts the whole batch, nothing is written
    tickets: list = []
    for tkid in ticket_ids:
        t = _get_ticket(db, tid, str(tkid))
        from . import team_scope  # r3-assign: a ticket outside the agent's teams is not theirs to reply on
        if not t or not team_scope.can_see(db, t):
            return {"ok": False, "error": f"not found: {tkid}"}
        tickets.append(t)


    failed: list = []
    for t in tickets:
        try:
            _public_reply(db, tid, t, message, sender)
        except Exception as e:  # noqa: BLE001 — log + continue, like frappe.log_error
            failed.append({"name": str(t.id), "error": str(e)})
    db.commit()
    hd_audit(
        db, tenant_id=tid, actor_email=sender,
        action="ticket.bulk_reply", entity="ticket",
        after={
            "ticket_ids": [str(t.id) for t in tickets],
            "replied": len(tickets) - len(failed),
            "failed": [f["name"] for f in failed],
        },
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    # reply-via-agent email per successfully-replied ticket (gated by settings)
    failed_names = {f["name"] for f in failed}
    for t in tickets:
        if str(t.id) not in failed_names:
            _notify("notify_reply_via_agent", db, tid, t, message)
            _watchers(db, tid, t, "new reply", sender)
            _chat_reply(db, tid, t, message)
    return {"ok": True, "replied": len(tickets) - len(failed), "failed": failed}


# ─── delete (api/ticket.py:78 delete_ticket) ─────────────────────────────────
def delete_ticket(db: Session, tid: int, name: str,
                  actor_email: Optional[str] = None) -> dict:
    """api/ticket.py:78. Admin-only (gated at the route by `require_delete`);
    hard delete, Frappe's force=True. Conversation rows (communication / comment /
    activity / tags) carry ON DELETE CASCADE, so a Core delete of the ticket row
    clears them; inbound self-references (merged_with / split_from) have no cascade
    and are detached first so the delete cannot hit an FK violation.
    # ponytail: relies on the declared ON DELETE CASCADE; if a target DB runs
    # without FK enforcement (e.g. sqlite sans PRAGMA), delete children explicitly.
    """
    ticket = _get_ticket(db, tid, name)
    if not ticket:
        return {"ok": False, "error": "not found"}
    tkid = ticket.id
    db.query(HDTicket).filter(
        HDTicket.tenant_id == tid, HDTicket.merged_with_id == tkid
    ).update({"merged_with_id": None}, synchronize_session=False)
    db.query(HDTicket).filter(
        HDTicket.tenant_id == tid, HDTicket.ticket_split_from_id == tkid
    ).update({"ticket_split_from_id": None}, synchronize_session=False)
    db.query(HDTicket).filter(
        HDTicket.id == tkid, HDTicket.tenant_id == tid
    ).delete(synchronize_session=False)
    db.commit()
    hd_audit(
        db, tenant_id=tid, actor_email=actor_email,
        action="ticket.delete", entity="ticket", entity_id=tkid,
        before={"deleted": True},
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return {"ok": True}


# ─── merge chain (hd_ticket.py:1022 get_merge_target) ────────────────────────
def get_merge_target(db: Session, tid: int, ticket: HDTicket) -> Optional[HDTicket]:
    """hd_ticket.py:1022. Follow the merged_with chain to the final, non-merged
    ticket. Return None if the chain dead-ends on a missing ticket or loops back on
    itself (corrupt cycle), so a reply is never redirected onto another merged
    ticket. Returns the target row (Frappe returns its name)."""
    current_id = ticket.merged_with_id
    visited = {ticket.id}
    while current_id and current_id not in visited:
        row = (
            db.query(HDTicket)
            .filter(HDTicket.id == current_id, HDTicket.tenant_id == tid)
            .first()
        )
        if not row:
            return None
        visited.add(current_id)
        if not row.is_merged:
            return row
        if not row.merged_with_id:
            return None
        current_id = row.merged_with_id
    return None


# ─── customer reply: merge-redirect + reopen (hd_ticket.py:1058 on_communication_update) ──
def receive_customer_reply(db: Session, tid: int, name: str, content: str,
                           sender: Optional[str] = None,
                           actor_email: Optional[str] = None) -> dict:
    """hd_ticket.py:1058 `on_communication_update`, the Received (customer) path:

      * merge redirect — a reply to a merged ticket belongs to its merge target,
        so the communication is filed against the resolved target (get_merge_target).
      * reopen — if an agent has replied, move to the reopen status and record who
        reopened it; otherwise the default open status. Stamp last_customer_response.

    Running the status change through `_apply_status_change` recomputes the SLA
    (set_resolution_date etc. flow from it), matching the save Frappe triggers.
    Not-found → 200-safe error dict (contract §E)."""
    content = clean_rich(content)  # rte: rich portal replies / HTML email bodies
    ticket = _get_ticket(db, tid, name)
    if not ticket:
        return {"ok": False, "error": "not found"}

    # redirect onto the merge target when this ticket is merged (hd_ticket.py:1062)
    target = ticket
    if ticket.is_merged and ticket.merged_with_id:
        mt = get_merge_target(db, tid, ticket)
        if mt:
            target = mt

    now = datetime.utcnow()
    db.add(HDCommunication(
        tenant_id=tid, reference_ticket_id=target.id,
        sent_or_received="Received", sender=sender, content=content,
        communication_date=now,
    ))

    # reopen (hd_ticket.py:1069-1078)
    if _has_agent_replied(db, tid, target):
        new_status = _reopen_status(db, tid, target)
    else:
        new_status = _default_open_status_for(db, tid, target)
    if new_status and target.status_id != new_status.id:
        _apply_status_change(db, tid, target, new_status)
    target.last_customer_response = now
    _activity(db, tid, target, "customer replied")
    db.commit()
    hd_audit(
        db, tenant_id=tid, actor_email=actor_email or sender,
        action="ticket.customer_reply", entity="ticket", entity_id=target.id,
        after={
            "redirected_from": str(ticket.id) if target.id != ticket.id else None,
            "has_content": bool(content),
        },
    )
    # notify the assigned agent of the customer reply (gated by enable_reply_email_to_agent)
    _notify("notify_reply_to_agents", db, tid, target, content)
    _event("customer_replied", db, tid, target, sender=sender)
    _watchers(db, tid, target, "customer replied", sender)
    return {"ok": True, "name": str(target.id)}


# ─── scheduled maintenance (hd_ticket.py:1469 / :1526) ───────────────────────
def close_tickets_after_n_days(db: Session, tid: int) -> dict:
    """hd_ticket.py:1469. Auto-close tickets sitting in the configured
    auto_close_status with no communication for auto_close_after_days. Reads HD
    Settings directly (auto_close_tickets / auto_close_status / auto_close_after_days),
    set in Help Desk Settings → General; run by the 5-minute beat sweep. Closes via
    the normal status change (so SLA flows), logs the reason, commits per ticket, and continues past a per-ticket failure (Frappe parity).

    No-op unless auto_close_tickets is on and a "Closed" status exists."""
    st = _settings(db, tid)
    if not st or not st.auto_close_tickets:
        return {"closed": 0}

    eligible = _status_by_id(db, tid, st.auto_close_status_id)
    if not eligible:
        return {"closed": 0}
    closed_status = _status_by_label(db, tid, CLOSED_LABEL)
    if not closed_status:
        return {"closed": 0}

    days = int(st.auto_close_after_days or 0)
    cutoff = datetime.utcnow() - timedelta(days=days)

    # last communication per ticket; a ticket with none counts from its creation.
    # It must also have sat resolved that long, so a fresh resolution never closes at once.
    last_comm = (
        db.query(
            HDCommunication.reference_ticket_id.label("tkid"),
            func.max(HDCommunication.communication_date).label("last"),
        )
        .filter(HDCommunication.tenant_id == tid)
        .group_by(HDCommunication.reference_ticket_id)
        .subquery()
    )
    rows = (
        db.query(HDTicket)
        .outerjoin(last_comm, HDTicket.id == last_comm.c.tkid)
        .filter(
            HDTicket.tenant_id == tid,
            HDTicket.status_id == eligible.id,
            func.coalesce(last_comm.c.last, HDTicket.created_at) < cutoff,
            (HDTicket.resolution_date.is_(None)) | (HDTicket.resolution_date < cutoff),
        )
        .all()
    )

    plural = "s" if days != 1 else ""
    closed = 0
    for ticket in rows:
        try:
            _apply_status_change(db, tid, ticket, closed_status)
            _activity(
                db, tid, ticket,
                f"automatically closed the ticket after {days} day{plural} of inactivity",
            )
            db.commit()
            closed += 1
        except Exception:  # noqa: BLE001 — log + continue (frappe.log_error parity)
            db.rollback()
            continue
    return {"closed": closed}


# ═══════════════════════════════════════════════════════════════════════════
# NEW ROUTES — the main session mounts `extra_router` alongside `router`.
# (close_tickets_after_n_days runs on the 5-minute Help Desk beat sweep,
#  grc/tasks/helpdesk_escalation.py, so it gets no route here.)
# ═══════════════════════════════════════════════════════════════════════════
extra_router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])


class BulkReplyBody(BaseModel):
    ticket_ids: List[str]
    message: str
    attachments: Optional[list] = None


@extra_router.post("/tickets/bulk-reply")
def _bulk_reply(body: BulkReplyBody, db: Session = Depends(get_db),
                current_user: GRCUser = Depends(require_auth),
                _: bool = Depends(require_edit)):
    return bulk_reply(db, tenant_id(db), body.ticket_ids, body.message,
                      body.attachments, sender=current_user.email)


@extra_router.delete("/tickets/{name}")
def _delete_ticket(name: str, db: Session = Depends(get_db),
                   current_user: GRCUser = Depends(require_auth),
                   _: bool = Depends(require_tickets_delete)):
    return delete_ticket(db, tenant_id(db), name, actor_email=current_user.email)
