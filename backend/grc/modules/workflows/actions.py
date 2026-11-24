"""Workflow actions: what a workflow can DO inside CAIVA.

Each action wraps an existing CAIVA service function (never raw SQL against another
module's tables unless that module has no service for it). Registry entries carry a
param schema the builder UI renders as a form.

Param types: string | text | number | bool | select | user | users | emails
Values may contain {{templates}} (resolved by the engine before the call).

No action calls an arbitrary URL (SSRF). Outbound chat (Slack/Teams) will go through
an allowlisted Integrations connection, not a free-text URL.
"""
from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.orm import Session

from .models import WfNotification

logger = logging.getLogger(__name__)

WORKFLOW_ACTOR = "workflow@caiva.local"


@dataclass
class ActionContext:
    db: Session
    tenant_id: int
    run_id: int
    workflow_name: str


class ActionError(Exception):
    """A clean, user-readable failure (shown on the step)."""


ACTIONS: Dict[str, Dict[str, Any]] = {}


def action(key: str, *, label: str, module: str, description: str, params: List[dict],
           outputs: List[str] = (), hidden: bool = False):
    def deco(fn: Callable[[ActionContext, dict], dict]):
        ACTIONS[key] = {"key": key, "label": label, "module": module, "description": description,
                        "params": params, "outputs": list(outputs), "hidden": hidden, "fn": fn}
        return fn
    return deco


def P(key, label, type="string", required=False, options=None, help=None, default=None) -> dict:
    d = {"key": key, "label": label, "type": type, "required": required}
    if options is not None:
        d["options"] = options
    if help:
        d["help"] = help
    if default is not None:
        d["default"] = default
    return d


def _int(v, name: str) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ActionError(f"'{name}' must be a number (got {v!r})")


def _ids(v) -> List[int]:
    if v in (None, "", []):
        return []
    if isinstance(v, (int, float)):
        return [int(v)]
    if isinstance(v, str):
        v = [x for x in v.replace(";", ",").split(",")]
    out = []
    for x in v:
        try:
            out.append(int(str(x).strip()))
        except (TypeError, ValueError):
            continue
    return out


def _emails(v) -> List[str]:
    if not v:
        return []
    if isinstance(v, str):
        v = v.replace(";", ",").split(",")
    return [e.strip() for e in v if isinstance(e, str) and "@" in e]


def _require(params: dict, *keys) -> None:
    missing = [k for k in keys if params.get(k) in (None, "", [])]
    if missing:
        raise ActionError("Missing required field(s): " + ", ".join(missing))


# ── Notifications ──────────────────────────────────────────────────────────

@action("notify.in_app", label="Send in-app notification", module="Notifications",
        description="Put a notification in the bell of one or more CAIVA users.",
        params=[P("user_ids", "Users", "users", True), P("title", "Title", required=True),
                P("message", "Message", "text"),
                P("level", "Level", "select", options=["info", "success", "warning", "error"], default="info"),
                P("link", "Link (CAIVA path, e.g. /vulnerabilities)")],
        outputs=["sent"])
def notify_in_app(ctx: ActionContext, p: dict) -> dict:
    _require(p, "user_ids", "title")
    users = _ids(p.get("user_ids"))
    link = (p.get("link") or "").strip() or None
    if link and not link.startswith("/"):
        raise ActionError("Link must be a CAIVA path starting with '/'")
    for uid in users:
        ctx.db.add(WfNotification(tenant_id=ctx.tenant_id, user_id=uid, title=str(p["title"])[:300],
                                  message=p.get("message"), level=p.get("level") or "info", link=link,
                                  run_id=ctx.run_id))
    ctx.db.flush()
    return {"sent": len(users)}


@action("notify.email", label="Send email", module="Notifications",
        description="Email users and/or addresses using the workspace SMTP settings.",
        params=[P("user_ids", "Users", "users"), P("emails", "Email addresses (comma separated)", "emails"),
                P("subject", "Subject", required=True), P("body", "Body", "text", True)],
        outputs=["sent", "message"])
def notify_email(ctx: ActionContext, p: dict) -> dict:
    _require(p, "subject", "body")
    from grc.models import GRCUser
    from grc.modules.report_scheduler import mailer

    to = _emails(p.get("emails"))
    uids = _ids(p.get("user_ids"))
    if uids:
        to += [u.email for u in ctx.db.query(GRCUser).filter(GRCUser.id.in_(uids)).all() if u.email]
    to = sorted(set(to))
    if not to:
        raise ActionError("No recipients: pick users or enter email addresses")
    smtp = mailer.resolve_smtp(ctx.db, ctx.tenant_id)
    if smtp is None:
        raise ActionError(mailer.NOT_CONFIGURED_MESSAGE)
    body = str(p["body"])
    res = mailer.send_with_attachment(smtp, to, str(p["subject"]), body,
                                      "<p>" + html.escape(body).replace("\n", "<br>") + "</p>")
    if not res.get("success"):
        raise ActionError(res.get("message") or "Email failed")
    return {"sent": len(to), "message": res.get("message")}


# ── Help Desk ──────────────────────────────────────────────────────────────

def _hd():
    from grc.modules.helpdesk_native import tickets
    return tickets


@action("helpdesk.create_ticket", label="Create ticket", module="Help Desk",
        description="Raise an incident, service request, problem or change in the native Help Desk.",
        params=[P("subject", "Subject", required=True), P("description", "Description", "text"),
                P("process", "Type", "select", options=["incident", "service_request", "problem", "change"],
                  default="incident"),
                P("impact", "Impact", "select", options=["", "Low", "Medium", "High"]),
                P("urgency", "Urgency", "select", options=["", "Low", "Medium", "High"]),
                P("assigned_agent", "Assign to agent (email)"), P("team", "Team (name)")],
        outputs=["ticket_id"])
def helpdesk_create_ticket(ctx: ActionContext, p: dict) -> dict:
    _require(p, "subject")
    from grc.models import Team
    data = {"subject": str(p["subject"])[:250], "description": p.get("description"),
            "process": p.get("process") or "incident", "impact": p.get("impact") or None,
            "urgency": p.get("urgency") or None, "assigned_agent": p.get("assigned_agent") or None}
    if p.get("team"):
        t = ctx.db.query(Team).filter(Team.tenant_id == ctx.tenant_id, Team.name == p["team"]).first()
        if not t:
            raise ActionError(f"Team '{p['team']}' not found")
        data["agent_group_id"] = t.id
    try:
        res = _hd().create_ticket(ctx.db, ctx.tenant_id, data, raised_by=WORKFLOW_ACTOR)
    except Exception as e:  # HTTPException from validation
        raise ActionError(getattr(e, "detail", None) or str(e))
    return {"ticket_id": int(res["name"])}


@action("helpdesk.find_open_ticket", label="Find open ticket", module="Help Desk",
        description="Look for an existing open ticket whose subject contains the text (avoid duplicates).",
        params=[P("subject_contains", "Subject contains", required=True)],
        outputs=["found", "ticket_id"])
def helpdesk_find_open_ticket(ctx: ActionContext, p: dict) -> dict:
    _require(p, "subject_contains")
    from sqlalchemy import or_
    from grc.models import HDTicket
    t = (ctx.db.query(HDTicket)
         .filter(HDTicket.tenant_id == ctx.tenant_id,
                 HDTicket.subject.ilike(f"%{p['subject_contains']}%"),
                 or_(HDTicket.status_category.is_(None),  # NOT IN alone drops NULL rows
                     HDTicket.status_category.notin_(["Resolved", "Closed"])))
         .order_by(HDTicket.id.desc()).first())
    return {"found": bool(t), "ticket_id": t.id if t else None}


@action("helpdesk.set_status", label="Set ticket status", module="Help Desk",
        description="Move a ticket to another status (by status label, e.g. Resolved).",
        params=[P("ticket_id", "Ticket ID", "number", True), P("status", "Status label", required=True)],
        outputs=["ok"])
def helpdesk_set_status(ctx: ActionContext, p: dict) -> dict:
    _require(p, "ticket_id", "status")
    res = _hd().set_status(ctx.db, ctx.tenant_id, str(_int(p["ticket_id"], "ticket_id")), str(p["status"]),
                           actor_email=WORKFLOW_ACTOR)
    if not res.get("ok"):
        raise ActionError(res.get("error") or "Status change refused")
    return {"ok": True}


@action("helpdesk.assign", label="Assign ticket", module="Help Desk",
        description="Assign a ticket to an agent and/or team.",
        params=[P("ticket_id", "Ticket ID", "number", True), P("agent", "Agent email"), P("team", "Team name")],
        outputs=["ok"])
def helpdesk_assign(ctx: ActionContext, p: dict) -> dict:
    _require(p, "ticket_id")
    kw = {}
    if p.get("agent"):
        kw["agent"] = p["agent"]
    if p.get("team"):
        kw["team"] = p["team"]
    if not kw:
        raise ActionError("Give an agent email or a team name")
    res = _hd().assign(ctx.db, ctx.tenant_id, str(_int(p["ticket_id"], "ticket_id")), actor_email=WORKFLOW_ACTOR, **kw)
    if not res.get("ok"):
        raise ActionError(res.get("error") or "Assignment refused")
    return {"ok": True}


@action("helpdesk.add_note", label="Add note to ticket", module="Help Desk",
        description="Add an internal note (or a public reply) to a ticket.",
        params=[P("ticket_id", "Ticket ID", "number", True), P("message", "Message", "text", True),
                P("internal", "Internal note", "bool", default=True)],
        outputs=["ok"])
def helpdesk_add_note(ctx: ActionContext, p: dict) -> dict:
    _require(p, "ticket_id", "message")
    internal = p.get("internal") not in (False, "false", "0", 0)
    res = _hd().reply(ctx.db, ctx.tenant_id, str(_int(p["ticket_id"], "ticket_id")),
                      {"content": str(p["message"]), "internal": internal}, sender=WORKFLOW_ACTOR)
    if not res.get("ok", True):
        raise ActionError(res.get("error") or "Could not add note")
    return {"ok": True}


# ── Vulnerabilities ────────────────────────────────────────────────────────

VULN_STATUSES = ["open", "in_progress", "remediated", "verified", "closed", "accepted", "false_positive"]


def _vuln(ctx: ActionContext, vid):
    from grc.models import Vulnerability
    v = ctx.db.query(Vulnerability).filter(Vulnerability.id == _int(vid, "vulnerability_id"),
                                           Vulnerability.tenant_id == ctx.tenant_id).first()
    if not v:
        raise ActionError(f"Vulnerability {vid} not found")
    return v


@action("vulnerability.lookup", label="Look up vulnerability", module="Vulnerabilities",
        description="Load a vulnerability's fields so later steps and conditions can use them.",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True)],
        outputs=["title", "severity", "cvss_score", "cve_id", "status", "kev_flag", "epss_score",
                 "affected_host", "assigned_to", "due_date"])
def vulnerability_lookup(ctx: ActionContext, p: dict) -> dict:
    v = _vuln(ctx, p.get("vulnerability_id"))
    return {"title": v.title, "severity": v.severity, "cvss_score": v.cvss_score, "cve_id": v.cve_id,
            "status": v.status, "kev_flag": bool(v.kev_flag), "epss_score": v.epss_score,
            "affected_host": v.affected_host, "assigned_to": v.assigned_to,
            "due_date": v.due_date.isoformat() if v.due_date else None}


@action("vulnerability.assign_owner", label="Assign vulnerability owner", module="Vulnerabilities",
        description="Make a user responsible for fixing the vulnerability.",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True), P("user_id", "Owner", "user", True)],
        outputs=["ok"])
def vulnerability_assign_owner(ctx: ActionContext, p: dict) -> dict:
    _require(p, "vulnerability_id", "user_id")
    v = _vuln(ctx, p["vulnerability_id"])
    v.assigned_to = _int(p["user_id"], "user_id")
    v.updated_at = datetime.utcnow()
    return {"ok": True}


@action("vulnerability.set_status", label="Set vulnerability status", module="Vulnerabilities",
        description="Change a vulnerability's status.",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True),
                P("status", "Status", "select", True, options=VULN_STATUSES),
                P("note", "Resolution note", "text")],
        outputs=["ok", "old_status"])
def vulnerability_set_status(ctx: ActionContext, p: dict) -> dict:
    _require(p, "vulnerability_id", "status")
    if p["status"] not in VULN_STATUSES:
        raise ActionError(f"Unknown status '{p['status']}'")
    v = _vuln(ctx, p["vulnerability_id"])
    old = v.status
    v.status = p["status"]
    if p.get("note"):
        v.resolution_notes = str(p["note"])
    if p["status"] in ("remediated", "verified", "closed") and not v.resolved_at:
        v.resolved_at = datetime.utcnow()
    v.updated_at = datetime.utcnow()
    return {"ok": True, "old_status": old}


@action("vulnerability.create_remediation_plan", label="Create remediation plan", module="Vulnerabilities",
        description="Create a recommended remediation plan for the vulnerability (if it has none).",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True), P("title", "Title"),
                P("fix_type", "Fix type", "select", options=["patch", "config", "compensating_control", "upgrade"],
                  default="patch"),
                P("summary", "Summary", "text")],
        outputs=["plan_id", "created"])
def vulnerability_create_plan(ctx: ActionContext, p: dict) -> dict:
    from grc.models import VulnRemediationPlan
    v = _vuln(ctx, p.get("vulnerability_id"))
    existing = ctx.db.query(VulnRemediationPlan).filter(VulnRemediationPlan.tenant_id == ctx.tenant_id,
                                                        VulnRemediationPlan.vulnerability_id == v.id).first()
    if existing:
        return {"plan_id": existing.id, "created": False}
    plan = VulnRemediationPlan(tenant_id=ctx.tenant_id, vulnerability_id=v.id, fix_type=p.get("fix_type") or "patch",
                               title=p.get("title") or f"Remediate {v.vuln_id or v.id}",
                               summary=p.get("summary") or f"Created by workflow '{ctx.workflow_name}'.",
                               rationale=f"Workflow run #{ctx.run_id}", source="workflow", status="recommended")
    ctx.db.add(plan)
    ctx.db.flush()
    return {"plan_id": plan.id, "created": True}


# ── Assets ─────────────────────────────────────────────────────────────────

CRITICALITY = ["low", "medium", "high", "critical"]


def _asset(ctx: ActionContext, aid):
    from grc.models import ITAsset
    a = ctx.db.query(ITAsset).filter(ITAsset.id == _int(aid, "asset_id"), ITAsset.tenant_id == ctx.tenant_id).first()
    if not a:
        raise ActionError(f"Asset {aid} not found")
    return a


@action("asset.lookup", label="Look up asset", module="Inventory",
        description="Load an asset's fields (criticality, owner, internet-facing...).",
        params=[P("asset_id", "Asset ID", "number", True)],
        outputs=["name", "asset_type", "criticality", "internet_facing", "owner_id", "host_name", "ip_address",
                 "lifecycle_state"])
def asset_lookup(ctx: ActionContext, p: dict) -> dict:
    a = _asset(ctx, p.get("asset_id"))
    return {"name": a.name, "asset_type": a.asset_type, "criticality": a.criticality,
            "internet_facing": bool(a.internet_facing), "owner_id": a.owner_id, "host_name": a.host_name,
            "ip_address": a.ip_address, "lifecycle_state": a.lifecycle_state}


@action("asset.set_criticality", label="Set asset criticality", module="Inventory",
        description="Change an asset's business criticality.",
        params=[P("asset_id", "Asset ID", "number", True),
                P("criticality", "Criticality", "select", True, options=CRITICALITY)],
        outputs=["ok", "old_criticality"])
def asset_set_criticality(ctx: ActionContext, p: dict) -> dict:
    _require(p, "asset_id", "criticality")
    if str(p["criticality"]).lower() not in CRITICALITY:
        raise ActionError(f"Unknown criticality '{p['criticality']}'")
    a = _asset(ctx, p["asset_id"])
    old = a.criticality
    a.criticality = str(p["criticality"]).lower()
    return {"ok": True, "old_criticality": old}


@action("asset.set_owner", label="Set asset owner", module="Inventory",
        description="Make a user the primary owner of an asset.",
        params=[P("asset_id", "Asset ID", "number", True), P("user_id", "Owner", "user", True)],
        outputs=["ok"])
def asset_set_owner(ctx: ActionContext, p: dict) -> dict:
    _require(p, "asset_id", "user_id")
    a = _asset(ctx, p["asset_id"])
    a.owner_id = a.primary_owner_id = _int(p["user_id"], "user_id")
    return {"ok": True}


# ── CTEM (built-in workflow only) ──────────────────────────────────────────

@action("ctem.approve_plan", label="Approve CTEM remediation plan", module="CTEM", hidden=True,
        description="Mark the finding's remediation plan approved and open a change window (never 'verified').",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True), P("approved_by_id", "Approver", "user")],
        outputs=["ok"])
def ctem_approve_plan(ctx: ActionContext, p: dict) -> dict:
    from grc.models import GRCUser, VulnRemediationPlan
    vid = _int(p.get("vulnerability_id"), "vulnerability_id")
    plan = ctx.db.query(VulnRemediationPlan).filter(VulnRemediationPlan.vulnerability_id == vid,
                                                    VulnRemediationPlan.tenant_id == ctx.tenant_id).first()
    if not plan or plan.status not in ("recommended", "approved"):
        return {"ok": False}
    now = datetime.utcnow()
    if plan.approved_at is None:
        uid = _ids(p.get("approved_by_id"))
        u = ctx.db.query(GRCUser).filter(GRCUser.id == uid[0]).first() if uid else None
        plan.approved_by_id = u.id if u else None
        plan.approved_by_name = (getattr(u, "display_name", None) or getattr(u, "email", None)) if u else None
        plan.approved_at = now
    plan.status = "approved"
    if plan.change_window_start is None:
        plan.change_window_start = now + timedelta(days=1)
        plan.change_window_end = plan.change_window_start + timedelta(hours=26)
    plan.updated_at = now
    return {"ok": True}


def public_catalog() -> List[dict]:
    return [{k: v for k, v in a.items() if k != "fn"} for a in ACTIONS.values() if not a["hidden"]]
