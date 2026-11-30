"""Help Desk inside Workflows: the triggers and actions the core catalogue did not have.

Triggers (model hooks -> the same wf_events outbox as hooks.py; never break the HD write):
  ticket.updated, ticket.priority_changed, ticket.sla_warning, ticket.approval_requested,
  ticket.approval_decided, major_incident.declared, change.implemented, ticket.csat_received
Actions (each wraps the Help Desk's own service, so its validation, audit and notifications apply):
  helpdesk.set_field, helpdesk.notify_people, helpdesk.create_linked_ticket,
  helpdesk.escalate, helpdesk.request_approval
"""
from __future__ import annotations

import logging
from typing import List, Optional

from sqlalchemy import event, select

from . import hooks
from .actions import WORKFLOW_ACTOR, ActionContext, ActionError, P, _hd, _http, _int, _require, action
from .triggers import EVENT_NAMES, TRIGGERS, _T

logger = logging.getLogger(__name__)

_TRACKED = ("subject", "description", "status_id", "priority_id", "ticket_type_id", "agent_group_id",
            "assigned_agent", "support_group_code", "department_id", "impact", "urgency", "ci_id",
            "business_service_id")
_APPR = ["approval_id", "kind", "required_quorum", "required_role_codes"]

HD_TRIGGERS = [
    {"event": "ticket.updated", "module": "Help Desk", "label": "Ticket updated", "fields": _T + ["changed_fields"]},
    {"event": "ticket.priority_changed", "module": "Help Desk", "label": "Ticket priority changed",
     "fields": _T + ["priority", "old_priority"]},
    {"event": "ticket.sla_warning", "module": "Help Desk", "label": "Ticket SLA at risk (warning level reached)",
     "fields": _T + ["clock", "level", "due_at"]},
    {"event": "ticket.approval_requested", "module": "Help Desk", "label": "Ticket approval needed",
     "fields": _T + _APPR},
    {"event": "ticket.approval_decided", "module": "Help Desk", "label": "Ticket approval decided",
     "fields": _T + _APPR + ["decision"]},
    {"event": "major_incident.declared", "module": "Help Desk", "label": "Major incident declared",
     "fields": _T + ["major_declared_by", "major_comms_owner", "major_bridge_url"]},
    {"event": "change.implemented", "module": "Help Desk", "label": "Change implemented (in review)",
     "fields": _T + ["approval_state", "change_type", "change_risk"]},
    {"event": "ticket.csat_received", "module": "Help Desk", "label": "Customer satisfaction rating received",
     "fields": _T + ["rating", "stars"]},
    {"event": "email.received", "module": "Help Desk", "label": "Email received by a Help Desk mailbox",
     "fields": ["mailbox", "from_addr", "subject", "outcome", "detail", "ticket_id", "rule_id"]},
]
TRIGGERS.extend(HD_TRIGGERS)
EVENT_NAMES.update(t["event"] for t in HD_TRIGGERS)


# ── hooks ──────────────────────────────────────────────────────────────────

def _ticket_by_id(connection, tid: Optional[int], ticket_id: int):
    from grc.models import HDTicket
    tbl = HDTicket.__table__
    return connection.execute(select(tbl).where(tbl.c.id == ticket_id, tbl.c.tenant_id == tid)).first()


def _priority_name(connection, pid) -> Optional[str]:
    if not pid:
        return None
    from grc.models import HDTicketPriority
    tbl = HDTicketPriority.__table__
    return connection.execute(select(tbl.c.name).where(tbl.c.id == pid)).scalar()


def ticket_events(connection, t) -> List[tuple]:
    """Events for one HDTicket update (pure apart from the priority-name read)."""
    base = hooks._ticket_payload(t)
    out = []
    changed = [f for f in _TRACKED if hooks._changed(t, f)[0]]
    if changed:
        out.append(("ticket.updated", {**base, "changed_fields": changed}))
    ch, old, new = hooks._changed(t, "priority_id")
    if ch:
        out.append(("ticket.priority_changed", {**base, "priority": _priority_name(connection, new),
                                                 "old_priority": _priority_name(connection, old)}))
    ch, _, new = hooks._changed(t, "is_major")
    if ch and new:
        out.append(("major_incident.declared", {**base, "major_declared_by": t.major_declared_by,
                                                 "major_comms_owner": t.major_comms_owner,
                                                 "major_bridge_url": t.major_bridge_url}))
    ch, _, new = hooks._changed(t, "approval_state")
    if ch and new == "review" and t.process == "change":
        out.append(("change.implemented", {**base, "approval_state": new, "change_type": t.change_type,
                                            "change_risk": t.change_risk}))
    ch, _, new = hooks._changed(t, "feedback_rating")
    if ch and new:
        out.append(("ticket.csat_received", {**base, "rating": new, "stars": int(round(float(new) * 5))}))
    return out


def _appr_payload(connection, ap) -> Optional[dict]:
    row = _ticket_by_id(connection, ap.tenant_id, ap.ticket_id)
    if row is None:
        return None
    return {**hooks._ticket_payload(row), "approval_id": ap.id, "kind": ap.kind,
            "required_quorum": ap.required_quorum, "required_role_codes": ap.required_role_codes}


def approval_events(connection, ap, inserted: bool) -> List[tuple]:
    if inserted:
        if (ap.state or "pending") != "pending":
            return []
        p = _appr_payload(connection, ap)
        return [("ticket.approval_requested", p)] if p else []
    ch, _, new = hooks._changed(ap, "state")
    if not ch or new not in ("approved", "rejected"):
        return []
    p = _appr_payload(connection, ap)
    return [("ticket.approval_decided", {**p, "decision": new})] if p else []


def firing_events(connection, f) -> List[tuple]:
    """sla_watch writes one ledger row per warning level per clock ("warn1:response" ...)."""
    key = f.key or ""
    if not key.startswith("warn") or ":" not in key:
        return []
    level, clock = key[4:].split(":", 1)
    row = _ticket_by_id(connection, f.tenant_id, f.ticket_id)
    if row is None:
        return []
    due = row.response_by if clock == "response" else row.resolution_by
    return [("ticket.sla_warning", {**hooks._ticket_payload(row), "clock": clock, "level": int(level or 0),
                                    "due_at": due})]


def mail_events(connection, log) -> List[tuple]:
    """One intake-log row per email polled (outcome: created / threaded / skipped / ...)."""
    return [("email.received", {"mailbox": log.mailbox, "from_addr": log.from_addr, "subject": log.subject,
                                "outcome": log.outcome, "detail": log.detail, "ticket_id": log.ticket_id,
                                "rule_id": log.rule_id})]


def _listen(model, name: str, builder) -> None:
    def handler(mapper, connection, target):
        try:
            rows = [hooks._row(n, getattr(target, "tenant_id", None), p) for n, p in builder(connection, target)]
        except Exception:  # noqa: BLE001 — an event must never break the Help Desk write
            logger.warning("workflows: help desk event builder failed for %s", model.__name__, exc_info=True)
            return
        hooks._write(connection, rows)
    event.listen(model, name, handler)


_installed = False


def install_hooks() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    from grc.models import HDApproval, HDEscalationFiring, HDTicket
    _listen(HDTicket, "after_update", ticket_events)
    _listen(HDApproval, "after_insert", lambda c, a: approval_events(c, a, True))
    _listen(HDApproval, "after_update", lambda c, a: approval_events(c, a, False))
    _listen(HDEscalationFiring, "after_insert", firing_events)
    from grc.models import HDMailIntakeLog
    _listen(HDMailIntakeLog, "after_insert", mail_events)


# ── actions ────────────────────────────────────────────────────────────────

def _ticket(ctx: ActionContext, ticket_id):
    from grc.models import HDTicket
    t = ctx.db.query(HDTicket).filter(HDTicket.id == _int(ticket_id, "ticket_id"),
                                      HDTicket.tenant_id == ctx.tenant_id).first()
    if not t:
        raise ActionError(f"Ticket {ticket_id} not found")
    return t


def _audit(ctx: ActionContext, action_name: str, ticket_id: int, before=None, after=None) -> None:
    from grc.modules.helpdesk_native.audit import hd_audit
    hd_audit(ctx.db, tenant_id=ctx.tenant_id, actor_email=WORKFLOW_ACTOR, action=action_name, entity="ticket",
             entity_id=ticket_id, before=before, after={**(after or {}), "workflow_run_id": ctx.run_id})


_SET_FIELDS = ["priority", "ticket_type", "team", "support_group", "impact", "urgency"]
_LEVELS = ("Low", "Medium", "High")


def _label_exists(ctx: ActionContext, field: str, value: str) -> bool:
    from grc.models import HDSupportGroupMap, HDTicketPriority, HDTicketType, Team
    model, col = {"priority": (HDTicketPriority, "name"), "ticket_type": (HDTicketType, "name"),
                  "team": (Team, "name"), "support_group": (HDSupportGroupMap, "code")}[field]
    return ctx.db.query(model.id).filter(model.tenant_id == ctx.tenant_id, getattr(model, col) == value).first() is not None


@action("helpdesk.set_field", label="Set ticket field", module="Help Desk",
        description="Change a ticket's priority, type, team, support group, impact or urgency.",
        params=[P("ticket_id", "Ticket ID", "number", True),
                P("field", "Field", "select", True, options=_SET_FIELDS),
                P("value", "New value", required=True,
                  help="The name as shown in Help Desk, e.g. Urgent, Network team, GRP-L2, High")],
        outputs=["ok", "field", "value"])
def helpdesk_set_field(ctx: ActionContext, p: dict) -> dict:
    _require(p, "ticket_id", "field", "value")
    field, value = str(p["field"]), str(p["value"]).strip()
    t = _ticket(ctx, p["ticket_id"])
    if field in ("impact", "urgency"):
        value = value.capitalize()
        if value not in _LEVELS:
            raise ActionError(f"{field} must be Low, Medium or High")
        before = {field: getattr(t, field), "priority_id": t.priority_id}
        res = _hd().update_ticket(ctx.db, ctx.tenant_id, t.id, {field: value})
        if res.get("ok"):
            _audit(ctx, "ticket.update", t.id, before, {field: value, "priority_id": t.priority_id})
            ctx.db.commit()
    elif field in _SET_FIELDS:
        if not _label_exists(ctx, field, value):
            raise ActionError(f"No {field.replace('_', ' ')} named '{value}' in this workspace")
        key = {"team": "agent_group", "support_group": "support_group_code"}.get(field, field)
        res = _hd().update(ctx.db, ctx.tenant_id, str(t.id), {key: value}, actor_email=WORKFLOW_ACTOR)
    else:
        raise ActionError(f"Unknown field '{field}'")
    if not res.get("ok"):
        raise ActionError(res.get("error") or "Update refused")
    return {"ok": True, "field": field, "value": value}


_WHO = ["assignee", "requester", "assignee_and_requester", "team_lead"]


@action("helpdesk.notify_people", label="Notify ticket people", module="Help Desk",
        description="Bell and email the ticket's assignee, requester or team lead (whoever they are at run time).",
        params=[P("ticket_id", "Ticket ID", "number", True),
                P("who", "Who", "select", True, options=_WHO, default="assignee"),
                P("subject", "Subject", required=True), P("message", "Message", "text", True),
                P("email", "Also email", "bool", default=True)],
        outputs=["in_app", "recipients"])
def helpdesk_notify_people(ctx: ActionContext, p: dict) -> dict:
    _require(p, "ticket_id", "who", "subject", "message")
    from grc.modules.helpdesk_native import escalation, notify
    t = _ticket(ctx, p["ticket_id"])
    who = str(p["who"])
    if who not in _WHO:
        raise ActionError(f"Unknown recipient '{who}'")
    emails, user_ids = [], []
    if who in ("assignee", "assignee_and_requester") and t.assigned_agent:
        emails.append(t.assigned_agent)
    if who in ("requester", "assignee_and_requester") and t.raised_by:
        emails.append(t.raised_by)
    if who == "team_lead":
        lead = escalation._team_lead(ctx.db, t.agent_group_id)
        if lead:
            user_ids.append(lead)
    if not emails and not user_ids:
        raise ActionError(f"Ticket #{t.id} has no {who.replace('_', ' ')} to notify")
    res = notify.notify_users(ctx.db, ctx.tenant_id, subject=str(p["subject"])[:300], message=str(p["message"]),
                              emails=emails, user_ids=user_ids, kind="info", ticket_id=t.id,
                              send_email=p.get("email") not in (False, "false", "0", 0))
    return {"in_app": int(res.get("in_app") or 0), "recipients": len(emails) + len(user_ids)}


@action("helpdesk.create_linked_ticket", label="Create linked ticket", module="Help Desk",
        description="Raise a follow-up ticket or task (incident, request, problem or change) linked to this one.",
        params=[P("ticket_id", "Parent ticket ID", "number", True),
                P("process", "Type", "select", options=["service_request", "incident", "problem", "change"],
                  default="service_request"),
                P("subject", "Subject", required=True), P("description", "Description", "text"),
                P("team", "Team (name)"), P("assigned_agent", "Assign to agent (email)")],
        outputs=["ticket_id"])
def helpdesk_create_linked_ticket(ctx: ActionContext, p: dict) -> dict:
    _require(p, "ticket_id", "subject")
    from grc.models import Team
    parent = _ticket(ctx, p["ticket_id"])
    process = p.get("process") or "service_request"
    data = {"process": process, "subject": str(p["subject"])[:250], "description": p.get("description"),
            "assigned_agent": p.get("assigned_agent") or None,
            "origin_ticket_id": parent.id, "origin_process": parent.process or "incident"}
    if process == "problem" and (parent.process or "incident") == "incident":
        data["linked_incident_ids"] = [parent.id]
    if p.get("team"):
        team = ctx.db.query(Team).filter(Team.tenant_id == ctx.tenant_id, Team.name == p["team"]).first()
        if not team:
            raise ActionError(f"Team '{p['team']}' not found")
        data["agent_group_id"] = team.id
    try:
        res = _hd().create_ticket(ctx.db, ctx.tenant_id, data, raised_by=WORKFLOW_ACTOR)
    except Exception as e:  # noqa: BLE001 — HTTPException from HD validation
        raise _http(e)
    new_id = int(res["name"])
    _hd().reply(ctx.db, ctx.tenant_id, str(parent.id),
                {"content": f"Linked {process.replace('_', ' ')} #{new_id} raised by workflow '{ctx.workflow_name}'.",
                 "internal": True}, sender=WORKFLOW_ACTOR)
    return {"ticket_id": new_id}


@action("helpdesk.escalate", label="Escalate ticket to the next tier", module="Help Desk",
        description="Move the ticket one support tier up (L1 -> L2 -> L3) using your support-group mapping; "
                    "the old assignee and both team leads are belled.",
        params=[P("ticket_id", "Ticket ID", "number", True),
                P("reason", "Reason", required=True, default="Escalated by workflow")],
        outputs=["level", "team"])
def helpdesk_escalate(ctx: ActionContext, p: dict) -> dict:
    _require(p, "ticket_id", "reason")
    from grc.modules.helpdesk_native import escalation_rules
    t = _ticket(ctx, p["ticket_id"])
    try:
        res = escalation_rules.manual_escalate(ctx.db, ctx.tenant_id, str(t.id), str(p["reason"])[:500], WORKFLOW_ACTOR)
    except Exception as e:  # noqa: BLE001 — HTTPException (top tier, resolved, merged)
        raise _http(e)
    return {"level": res.get("level"), "team": res.get("team")}


@action("helpdesk.request_approval", label="Request ticket approval", module="Help Desk",
        description="Open a Help Desk approval on the ticket (sign-off, CAB or emergency CAB). The ticket waits in "
                    "'pending approval' with its SLA paused; approvers see it in My Approvals.",
        params=[P("ticket_id", "Ticket ID", "number", True),
                P("kind", "Approval type", "select", options=["request", "cab", "ecab"], default="request"),
                P("approver_role", "Approver role code (optional)", help="e.g. ROLE-LINE-MANAGER; empty = any approver"),
                P("quorum", "Votes needed", "number", default=1)],
        outputs=["approval_id", "approval_state", "already_pending"])
def helpdesk_request_approval(ctx: ActionContext, p: dict) -> dict:
    _require(p, "ticket_id")
    from grc.models import HDApproval
    from grc.modules.helpdesk_native import approvals, sla
    t = _ticket(ctx, p["ticket_id"])
    kind = p.get("kind") or "request"
    if kind not in ("request", "cab", "ecab"):
        raise ActionError(f"Unknown approval type '{kind}'")
    pending = ctx.db.query(HDApproval).filter(HDApproval.tenant_id == ctx.tenant_id, HDApproval.ticket_id == t.id,
                                              HDApproval.state == "pending").first()
    if pending:
        return {"approval_id": pending.id, "approval_state": t.approval_state, "already_pending": True}
    quorum = max(1, _int(p.get("quorum") or 1, "quorum"))
    role = (p.get("approver_role") or "").strip()
    ap = approvals.open_approval(ctx.db, ctx.tenant_id, t, kind=kind, required_quorum=quorum,
                                 required_role_codes=[role] if role else None, opened_by=WORKFLOW_ACTOR)
    try:
        sla.recompute(ctx.db, t, prev_status_category=t.status_category)
    except Exception:  # noqa: BLE001 — the SLA pause must never block the approval (same as the portal)
        logger.warning("workflows: SLA recompute after approval open failed", exc_info=True)
    _audit(ctx, "approval.open", t.id, None, {"approval_id": ap.id, "kind": kind, "quorum": quorum})
    ctx.db.commit()
    return {"approval_id": ap.id, "approval_state": t.approval_state, "already_pending": False}
