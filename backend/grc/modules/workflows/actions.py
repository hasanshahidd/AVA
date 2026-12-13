"""Workflow actions: what a workflow can DO inside CAIVA.

Each action wraps an existing CAIVA service function (never raw SQL against another
module's tables unless that module has no service for it). Registry entries carry a
param schema the builder UI renders as a form.

Param types: string | text | number | bool | select | user | users | emails
Values may contain {{templates}} (resolved by the engine before the call).

Outbound calls: chat and ITSM go through a configured Integrations connection; the HTTP step
(integrations.py) only reaches hosts on the workspace allowlist, through the SSRF guard.
"""
from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.orm import Session

from grc.models import WorkflowNotification

logger = logging.getLogger(__name__)

WORKFLOW_ACTOR = "workflow@caiva.local"


@dataclass
class ActionContext:
    db: Session
    tenant_id: int
    run_id: int
    workflow_name: str
    raw: Optional[dict] = None     # the step's params before templates (integration steps fill secrets from it)
    scope: Optional[dict] = None


class ActionError(Exception):
    """A clean, user-readable failure (shown on the step)."""


ACTIONS: Dict[str, Dict[str, Any]] = {}


def action(key: str, *, label: str, module: str, description: str, params: List[dict],
           outputs: List[str] = (), hidden: bool = False, needs_approval: bool = False):
    """needs_approval: the engine refuses to enable a workflow unless this step is only
    reachable through an Approval node's 'approved' output (e.g. starting a pentest)."""
    def deco(fn: Callable[[ActionContext, dict], dict]):
        ACTIONS[key] = {"key": key, "label": label, "module": module, "description": description,
                        "params": params, "outputs": list(outputs), "hidden": hidden,
                        "needs_approval": needs_approval, "fn": fn}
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

def bell(db: Session, tenant_id: int, user_id: int, title: str, message: Optional[str] = None,
         level: str = "info", link: Optional[str] = None) -> None:
    """One header-bell row in the shared grc_workflow_notifications table (the one Help Desk,
    contracts and escalation already write), so every notification shows in the same bell."""
    text = message or ""
    if link:
        text = f"{text}\n\nOpen: {link}".strip()
    db.add(WorkflowNotification(tenant_id=tenant_id, user_id=user_id, notification_type=level or "info",
                                subject=str(title)[:500], message=text))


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
        bell(ctx.db, ctx.tenant_id, uid, str(p["title"])[:300], p.get("message"), p.get("level") or "info", link)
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


@action("helpdesk.lookup_ticket", label="Look up ticket", module="Help Desk",
        description="Load a ticket's current state (status, assignee, SLA) for later conditions.",
        params=[P("ticket_id", "Ticket ID", "number", True)],
        outputs=["subject", "status_category", "assigned_agent", "agreement_status", "process", "is_open",
                 "approval_state"])
def helpdesk_lookup_ticket(ctx: ActionContext, p: dict) -> dict:
    from grc.models import HDTicket
    t = ctx.db.query(HDTicket).filter(HDTicket.id == _int(p.get("ticket_id"), "ticket_id"),
                                      HDTicket.tenant_id == ctx.tenant_id).first()
    if not t:
        raise ActionError(f"Ticket {p.get('ticket_id')} not found")
    return {"subject": t.subject, "status_category": t.status_category, "assigned_agent": t.assigned_agent,
            "agreement_status": t.agreement_status, "process": t.process,
            "is_open": t.status_category not in ("Resolved", "Closed"), "approval_state": t.approval_state}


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
                P("summary", "Summary", "text"), P("fix_steps", "Fix steps", "text")],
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
                               fix_artifact=p.get("fix_steps") or "Apply the vendor fix for this finding, then retest.",
                               rationale=f"Workflow run #{ctx.run_id}", source="workflow", status="recommended")
    ctx.db.add(plan)
    ctx.db.flush()
    return {"plan_id": plan.id, "created": True}


@action("vulnerability.search", label="Search vulnerabilities", module="Vulnerabilities",
        description="Find open vulnerabilities (by severity, CVE, KEV, overdue) — use the ids in a For-each, or the count in a digest.",
        params=[P("severity", "Severity (comma separated)", help="e.g. critical,high — empty = any"),
                P("cve_id", "CVE id"), P("kev_only", "Only CISA KEV", "bool", default=False),
                P("overdue_only", "Only past due date", "bool", default=False),
                P("unassigned_only", "Only without an owner", "bool", default=False),
                P("limit", "Max results", "number", default=200)],
        outputs=["count", "ids", "summary"])
def vulnerability_search(ctx: ActionContext, p: dict) -> dict:
    from grc.models import Vulnerability
    q = ctx.db.query(Vulnerability).filter(Vulnerability.tenant_id == ctx.tenant_id,
                                           Vulnerability.status.in_(["open", "in_progress"]))
    sev = [s.strip().lower() for s in str(p.get("severity") or "").split(",") if s.strip()]
    if sev:
        q = q.filter(Vulnerability.severity.in_(sev))
    if p.get("cve_id"):
        q = q.filter(Vulnerability.cve_id == str(p["cve_id"]).strip())
    truthy = lambda v: v in (True, "true", "1", 1)  # noqa: E731
    if truthy(p.get("kev_only")):
        q = q.filter(Vulnerability.kev_flag.is_(True))
    if truthy(p.get("overdue_only")):
        q = q.filter(Vulnerability.due_date.isnot(None), Vulnerability.due_date < datetime.utcnow())
    if truthy(p.get("unassigned_only")):
        q = q.filter(Vulnerability.assigned_to.is_(None))
    total = q.count()
    limit = max(1, min(int(_num_or(p.get("limit"), 200)), 500))
    rows = q.order_by(Vulnerability.cvss_score.desc().nullslast(), Vulnerability.id).limit(limit).all()
    lines = [f"- {v.cve_id or v.vuln_id}: {v.title} ({v.severity}, {v.affected_host or 'n/a'})" for v in rows[:25]]
    return {"count": total, "ids": [v.id for v in rows],
            "summary": "\n".join(lines) + (f"\n… and {total - 25} more" if total > 25 else "")}


def _num_or(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# ── Assets ─────────────────────────────────────────────────────────────────

@action("asset.find", label="Find asset", module="Inventory",
        description="Find an inventory asset by IP address, host name or name (e.g. from a SIEM alert).",
        params=[P("ip_address", "IP address"), P("host_name", "Host name"), P("name", "Asset name")],
        outputs=["found", "asset_id", "name", "criticality", "owner_id"])
def asset_find(ctx: ActionContext, p: dict) -> dict:
    from sqlalchemy import func
    from grc.models import ITAsset
    q = ctx.db.query(ITAsset).filter(ITAsset.tenant_id == ctx.tenant_id)
    if p.get("ip_address"):
        q = q.filter(ITAsset.ip_address == str(p["ip_address"]).strip())
    elif p.get("host_name"):
        q = q.filter(func.lower(ITAsset.host_name) == str(p["host_name"]).strip().lower())
    elif p.get("name"):
        q = q.filter(func.lower(ITAsset.name) == str(p["name"]).strip().lower())
    else:
        raise ActionError("Give an IP address, host name or name")
    a = q.order_by(ITAsset.id.desc()).first()
    return {"found": bool(a), "asset_id": a.id if a else None, "name": a.name if a else None,
            "criticality": a.criticality if a else None, "owner_id": a.owner_id if a else None}


@action("asset.search", label="Search assets", module="Inventory",
        description="Find assets (by type, criticality, internet-facing, missing owner) for a For-each or digest.",
        params=[P("asset_type", "Asset type"), P("criticality", "Criticality (comma separated)"),
                P("internet_facing_only", "Only internet-facing", "bool", default=False),
                P("no_owner_only", "Only without an owner", "bool", default=False),
                P("limit", "Max results", "number", default=200)],
        outputs=["count", "ids", "summary"])
def asset_search(ctx: ActionContext, p: dict) -> dict:
    from grc.models import ITAsset
    q = ctx.db.query(ITAsset).filter(ITAsset.tenant_id == ctx.tenant_id)
    if p.get("asset_type"):
        q = q.filter(ITAsset.asset_type == p["asset_type"])
    crit = [s.strip().lower() for s in str(p.get("criticality") or "").split(",") if s.strip()]
    if crit:
        q = q.filter(ITAsset.criticality.in_(crit))
    if p.get("internet_facing_only") in (True, "true", "1", 1):
        q = q.filter(ITAsset.internet_facing.is_(True))
    if p.get("no_owner_only") in (True, "true", "1", 1):
        q = q.filter(ITAsset.owner_id.is_(None), ITAsset.primary_owner_id.is_(None))
    total = q.count()
    rows = q.order_by(ITAsset.id).limit(max(1, min(int(_num_or(p.get("limit"), 200)), 500))).all()
    lines = [f"- {a.name} ({a.asset_type or 'asset'}, {a.criticality or 'n/a'})" for a in rows[:25]]
    return {"count": total, "ids": [a.id for a in rows],
            "summary": "\n".join(lines) + (f"\n… and {total - 25} more" if total > 25 else "")}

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


# ── AI Inventory ───────────────────────────────────────────────────────────

AI_APPROVAL_STATUSES = ["approved", "approved_with_conditions", "rejected", "unreviewed"]


@action("ai_inventory.set_status", label="Set AI tool approval", module="AI Inventory",
        description="Approve, approve with conditions, reject or reset an AI tool on every host. Name the tool by its "
                    "catalogue key, or give a 'Request an AI tool' ticket and the tool is read from its answer "
                    "(an unmatched answer changes nothing and leaves an internal note). Audit-logged.",
        params=[P("catalogue_key", "AI tool (catalogue key, e.g. ollama)"),
                P("ticket_id", "Or: 'Request an AI tool' ticket ID", "number"),
                P("status", "Decision", "select", True, options=AI_APPROVAL_STATUSES, default="approved"),
                P("conditions", "Conditions (for 'approved with conditions') or the reason (for 'rejected')", "text")],
        outputs=["ok", "catalogue_key", "status", "matched"])
def ai_inventory_set_status(ctx: ActionContext, p: dict) -> dict:
    _require(p, "status")
    status = str(p["status"]).strip().lower()
    if status not in AI_APPROVAL_STATUSES:
        raise ActionError(f"Unknown AI approval status '{p['status']}' (use one of: {', '.join(AI_APPROVAL_STATUSES)})")
    conditions = str(p.get("conditions") or "").strip() or None
    if status == "approved_with_conditions" and not conditions:
        raise ActionError("Give the conditions for 'approved with conditions'")
    if status == "rejected" and not conditions and p.get("ticket_id") in (None, ""):
        raise ActionError("Give the reason for 'rejected' (in conditions)")
    key = str(p.get("catalogue_key") or "").strip().lower()
    if not key and p.get("ticket_id") in (None, ""):
        raise ActionError("Give the AI tool's catalogue key or the request ticket")
    keys = [key] if key else []
    if not key:
        tid = _int(p["ticket_id"], "ticket_id")
        is_request, answer, keys = _ai_request_tool(ctx, tid)
        if not is_request:
            return {"ok": True, "catalogue_key": None, "status": status, "matched": False}
        if not keys:  # never guess: record why nothing changed, for the agent on the ticket
            res = _hd().reply(ctx.db, ctx.tenant_id, str(tid), {"internal": True, "content": (
                f"AI Inventory: the requested tool “{answer or '(no answer)'}” could not be matched to a known AI "
                f"tool, so its approval ({status}) was not recorded. Set it in Inventory > AI.")},
                sender=WORKFLOW_ACTOR)
            if not res.get("ok", True):
                raise ActionError(res.get("error") or "Could not add the note")
            return {"ok": True, "catalogue_key": None, "status": status, "matched": False}
    if status == "rejected" and not conditions:   # a request turned down on its ticket: the ticket is the reason
        conditions = f"Turned down on Help Desk request #{p['ticket_id']}"
    from grc.modules.ai_inventory.approval import set_approval  # lazy: the AI module is optional at import time
    try:
        for k in keys:  # a request may name several tools: the decision covers each of them
            # a workflow decided this, not a CAIVA user: user_id None
            set_approval(ctx.db, ctx.tenant_id, None, k, status, conditions=conditions)
    except ValueError as e:
        raise _http(e)
    return {"ok": True, "catalogue_key": ",".join(keys), "status": status, "matched": True}


def _ai_request_tool(ctx: ActionContext, ticket_id: int) -> tuple:
    """(is a 'Request an AI tool' ticket, its tool answer as text, [catalogue keys]). The answer is a list of catalogue
    keys (the 'aitool' picker) or, on older tickets, free text matched by the catalogue; no match -> []."""
    from grc.models import HDCustomField, HDRequestItem, HDTicket
    from grc.modules.ai_inventory import catalogue
    from grc.modules.ai_inventory.seed import ITEM_CODE, TOOL_QUESTION
    from grc.modules.helpdesk_native.custom_fields import loads
    t = ctx.db.query(HDTicket).filter(HDTicket.id == ticket_id, HDTicket.tenant_id == ctx.tenant_id).first()
    if not t:
        raise ActionError(f"Ticket {ticket_id} not found")
    item = (ctx.db.query(HDRequestItem).filter(HDRequestItem.id == t.request_item_id,
                                               HDRequestItem.tenant_id == ctx.tenant_id).first()
            if t.request_item_id else None)
    if item is None or item.code != ITEM_CODE:
        return False, None, []
    defs = ctx.db.query(HDCustomField).filter(HDCustomField.tenant_id == ctx.tenant_id,
                                              HDCustomField.request_item_id == item.id).all()
    q = next((d for d in defs if d.field_type == "aitool"), None) or next((d for d in defs if d.label == TOOL_QUESTION), None)
    raw = loads(t.custom_fields).get(str(q.id)) if q else None
    if isinstance(raw, list):  # the picker: catalogue keys
        keys = [str(k).lower() for k in raw if isinstance(k, str) and catalogue.entry(k)]
        return True, ", ".join(str(k) for k in raw), list(dict.fromkeys(keys))
    answer = str(raw or "").strip()
    if not answer:
        return True, answer, []
    key = answer.lower() if catalogue.entry(answer) else catalogue.match_software(answer)
    return True, answer, [key] if key else []


@action("ai_inventory.link_usecase", label="Link an AI use case to its AI tools", module="AI Inventory",
        description="From an approved 'Register an AI use case' ticket, record the use case (ticket, owner, purpose, "
                    "approval date) on its AI tools on every host in Inventory > AI. Tools no host has yet are "
                    "skipped; other tickets are left alone.",
        params=[P("ticket_id", "'Register an AI use case' ticket ID", "number", True)],
        outputs=["ok", "linked", "keys", "hosts"])
def ai_inventory_link_usecase(ctx: ActionContext, p: dict) -> dict:
    from grc.models import HDCustomField, HDRequestItem, HDTicket
    from grc.modules.ai_inventory.seed import USECASE_CODE, USECASE_PURPOSE
    from grc.modules.ai_inventory.service import link_usecase
    from grc.modules.helpdesk_native.custom_fields import loads
    _require(p, "ticket_id")
    tid = _int(p["ticket_id"], "ticket_id")
    t = ctx.db.query(HDTicket).filter(HDTicket.id == tid, HDTicket.tenant_id == ctx.tenant_id).first()
    if not t:
        raise ActionError(f"Ticket {tid} not found")
    item = (ctx.db.query(HDRequestItem).filter(HDRequestItem.id == t.request_item_id,
                                               HDRequestItem.tenant_id == ctx.tenant_id).first()
            if t.request_item_id else None)
    if item is None or item.code != USECASE_CODE:
        return {"ok": True, "linked": False, "keys": [], "hosts": 0}
    defs = (ctx.db.query(HDCustomField).filter(HDCustomField.tenant_id == ctx.tenant_id,
                                               HDCustomField.request_item_id == item.id)
            .order_by(HDCustomField.sort_order, HDCustomField.id).all())
    answers = loads(t.custom_fields)

    def first(pred):
        d = next((d for d in defs if pred(d)), None)
        return answers.get(str(d.id)) if d else None
    tools = first(lambda d: d.field_type == "aitool")
    purpose = first(lambda d: d.label == USECASE_PURPOSE) or first(lambda d: d.field_type == "textarea")
    out = link_usecase(ctx.db, ctx.tenant_id, tools if isinstance(tools, list) else [], {
        "ticket": t.id, "owner": first(lambda d: d.field_type == "user"),
        "purpose": purpose if isinstance(purpose, str) else None, "approved_at": datetime.utcnow().isoformat()})
    ctx.db.commit()
    return {"ok": True, "linked": bool(out["keys"]), "keys": out["keys"], "hosts": out["hosts"]}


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
        uid = [i for i in _ids(p.get("approved_by_id")) if human_decision(ctx, i, "approved")]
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


# ── Background helper (long jobs: syncs, discovery, CIS, pentest) ──────────

def _slug(ctx: ActionContext) -> str:
    slug = ctx.db.info.get("tenant_slug")
    if not slug:
        raise ActionError("Tenant context missing for a background job")
    return slug


def _background(ctx: ActionContext, name: str, job: Callable[[Session], None]) -> None:
    """Run `job(db)` in a daemon thread on its own tenant session. Its outcome reaches
    workflows through the normal events (sync/discovery/scan status hooks)."""
    import threading
    slug = _slug(ctx)

    def run():
        from grc.db import open_tenant_session
        db = open_tenant_session(slug)
        try:
            job(db)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("workflows: background job %s failed (run %s)", name, ctx.run_id)
        finally:
            db.close()

    threading.Thread(target=run, daemon=True, name=f"wf-{name}-run{ctx.run_id}").start()


def _http(e: Exception) -> ActionError:
    return ActionError(str(getattr(e, "detail", None) or e))


# ── Scanning / integrations ────────────────────────────────────────────────

@action("scan.run_asset", label="Scan an asset for vulnerabilities", module="Scanning",
        description="Start a vulnerability scan of one inventory asset (finish -> 'Scan job completed').",
        params=[P("asset_id", "Asset ID", "number", True),
                P("coverage", "Scanner", "select", options=["auto", "all", "nessus", "openvas"], default="auto")],
        outputs=["job_id", "status"])
def scan_run_asset(ctx: ActionContext, p: dict) -> dict:
    _require(p, "asset_id")
    from fastapi import HTTPException
    from grc.modules.vuln_management.routers.scan import _launch_find_scan
    try:
        res = _launch_find_scan(ctx.db, _int(p["asset_id"], "asset_id"), [ctx.tenant_id],
                                allow_uncredentialed=True, coverage=p.get("coverage") or "auto")
    except HTTPException as e:
        raise _http(e)
    return {"job_id": res.get("job_id"), "status": res.get("status")}


@action("scanner.sync", label="Sync a scanner connection", module="Scanning",
        description="Pull the latest results from a vulnerability-scanner connection (Nessus, Rapid7…) in the background.",
        params=[P("connection_id", "Connection ID", "number", True)], outputs=["started"])
def scanner_sync(ctx: ActionContext, p: dict) -> dict:
    from grc.models import IntegrationConnection
    cid = _int(p.get("connection_id"), "connection_id")
    if not ctx.db.query(IntegrationConnection.id).filter(IntegrationConnection.id == cid,
                                                         IntegrationConnection.tenant_id == ctx.tenant_id).first():
        raise ActionError(f"Connection {cid} not found")
    tid = ctx.tenant_id

    def job(db):
        from grc.modules.integrations.services.sync_service import SyncService
        SyncService.run_full_sync(db, cid, tid, triggered_by_user_id=None, sync_type="manual")
    _background(ctx, "scanner-sync", job)
    return {"started": True}


@action("connector.sync", label="Sync a connector", module="Integrations",
        description="Run a connector sync (cloud, EDR, MDM, directory…) in the background.",
        params=[P("connection_id", "Connector ID", "number", True)], outputs=["started"])
def connector_sync(ctx: ActionContext, p: dict) -> dict:
    from grc.models import IntegrationConnection
    cid = _int(p.get("connection_id"), "connection_id")
    if not ctx.db.query(IntegrationConnection.id).filter(IntegrationConnection.id == cid,
                                                         IntegrationConnection.tenant_id == ctx.tenant_id).first():
        raise ActionError(f"Connector {cid} not found")

    def job(db):
        from grc.models import IntegrationConnection as IC
        from grc.modules.connectors.sync_runner import run_inline_sync
        run_inline_sync(db.query(IC).filter(IC.id == cid).first(), db)
    _background(ctx, "connector-sync", job)
    return {"started": True}


# ── Discovery ──────────────────────────────────────────────────────────────

@action("discovery.run_campaign", label="Run a discovery campaign", module="Discovery",
        description="Start a network discovery campaign in the background (finish -> 'Discovery run completed').",
        params=[P("campaign_id", "Campaign ID", "number", True)], outputs=["started"])
def discovery_run_campaign(ctx: ActionContext, p: dict) -> dict:
    from grc.models import DiscoveryCampaign, DiscoveryRun
    cid = _int(p.get("campaign_id"), "campaign_id")
    camp = ctx.db.query(DiscoveryCampaign).filter(DiscoveryCampaign.id == cid,
                                                  DiscoveryCampaign.tenant_id == ctx.tenant_id).first()
    if not camp or not camp.is_active:
        raise ActionError(f"Campaign {cid} not found or inactive")
    if ctx.db.query(DiscoveryRun.id).filter(DiscoveryRun.campaign_id == cid,
                                            DiscoveryRun.status.in_(["queued", "running"])).first():
        raise ActionError("This campaign is already running")

    def job(db):
        from grc.tasks.discovery import run_discovery_campaign
        run_discovery_campaign(db, cid)
    _background(ctx, "discovery", job)
    return {"started": True}


def _observation(ctx: ActionContext, oid):
    from grc.models import DiscoveryObservation
    o = ctx.db.query(DiscoveryObservation).filter(DiscoveryObservation.id == _int(oid, "observation_id"),
                                                  DiscoveryObservation.tenant_id == ctx.tenant_id).first()
    if not o:
        raise ActionError(f"Observation {oid} not found")
    if o.resolution in ("created", "merged", "ignored"):
        raise ActionError(f"Observation {o.id} is already {o.resolution}")
    return o


@action("discovery.adopt_device", label="Add discovered device to inventory", module="Discovery",
        description="Create an inventory asset from a discovered device (no login).",
        params=[P("observation_id", "Observation ID", "number", True)], outputs=["asset_id"])
def discovery_adopt(ctx: ActionContext, p: dict) -> dict:
    from grc.modules.asset_discovery.services.resolver import manual_adopt
    asset = manual_adopt(ctx.db, _observation(ctx, p.get("observation_id")))
    ctx.db.commit()
    return {"asset_id": asset.id}


@action("discovery.ignore_device", label="Ignore discovered device", module="Discovery",
        description="Mark a discovered device as ignored (e.g. a guest phone).",
        params=[P("observation_id", "Observation ID", "number", True)], outputs=["ok"])
def discovery_ignore(ctx: ActionContext, p: dict) -> dict:
    from grc.modules.asset_discovery.services.resolver import manual_ignore
    manual_ignore(ctx.db, _observation(ctx, p.get("observation_id")))
    ctx.db.commit()
    return {"ok": True}


@action("discovery.connect_device", label="Connect discovered device (deep collect)", module="Discovery",
        description="Log in to a discovered device with a saved credential profile and promote it with full details.",
        params=[P("observation_id", "Observation ID", "number", True), P("credential_id", "Credential profile ID", "number", True)],
        outputs=["asset_id"])
def discovery_connect(ctx: ActionContext, p: dict) -> dict:
    from grc.models import CredentialProfile
    from grc.modules.asset_discovery.services.deep_collect import promote_observation, transport_for_observation
    obs = _observation(ctx, p.get("observation_id"))
    if not obs.ip_address:
        raise ActionError("Device has no IP address")
    prof = ctx.db.query(CredentialProfile).filter(CredentialProfile.id == _int(p.get("credential_id"), "credential_id"),
                                                  CredentialProfile.tenant_id == ctx.tenant_id,
                                                  CredentialProfile.is_active.is_(True)).first()
    if not prof:
        raise ActionError("Credential profile not found or inactive")
    try:
        asset = promote_observation(ctx.db, obs, prof, transport_for_observation(obs) or "windows")
        ctx.db.commit()
    except Exception as e:  # noqa: BLE001
        ctx.db.rollback()
        raise ActionError(f"Login/collect failed: {e}")
    return {"asset_id": asset.id}


# ── CIS hardening ──────────────────────────────────────────────────────────

@action("cis.scan_asset", label="Run CIS benchmark scan", module="CIS Hardening",
        description="Run every applicable CIS check on an asset in the background (finish -> 'CIS scan completed').",
        params=[P("asset_id", "Asset ID", "number", True)], outputs=["started"])
def cis_scan_asset(ctx: ActionContext, p: dict) -> dict:
    from grc.models import GRCUser, ITAsset
    aid, tid = _int(p.get("asset_id"), "asset_id"), ctx.tenant_id
    asset = ctx.db.query(ITAsset).filter(ITAsset.id == aid, ITAsset.tenant_id == tid).first()
    if not asset:
        raise ActionError(f"Asset {aid} not found")
    if not asset.os_normalized:
        raise ActionError(f"Asset '{asset.name}' has no OS classified, so no benchmark applies")

    def job(db):
        from grc.modules.compliance_plugins.router import (
            _do_scan_all, _emit_cis_scan_completed, _scan_lock_acquire, _scan_lock_release)
        actor = db.query(GRCUser).filter(GRCUser.is_active.is_(True)).order_by(GRCUser.id).first()
        if actor is None or not _scan_lock_acquire(tid, aid):
            return
        started = datetime.utcnow()
        try:
            _do_scan_all(db, tid, aid, actor, benchmark=None, runner_type=None, connection_id=None)
        finally:
            _emit_cis_scan_completed(db, tid, aid, started)
            _scan_lock_release(tid, aid)
    _background(ctx, "cis-scan", job)
    return {"started": True}


# ── Advisories ─────────────────────────────────────────────────────────────

@action("advisory.sync_source", label="Sync an advisory feed", module="Advisories",
        description="Fetch the latest bulletins from an advisory source (e.g. a CERT or vendor feed).",
        params=[P("source_key", "Source key", required=True)], outputs=["fetched", "created", "updated"])
def advisory_sync(ctx: ActionContext, p: dict) -> dict:
    _require(p, "source_key")
    from grc.modules.advisories.sync import sync_source
    try:
        r = sync_source(ctx.db, tenant_id=ctx.tenant_id, key=str(p["source_key"]), limit=50)
    except ValueError as e:
        raise ActionError(str(e))
    if not r.get("ok", True):
        raise ActionError(r.get("error") or "Feed fetch failed")
    return {"fetched": r.get("fetched"), "created": r.get("created"), "updated": r.get("updated")}


@action("advisory.recheck_all", label="Re-match advisories to assets", module="Advisories",
        description="Re-check every advisory against the current inventory (after new assets or software).",
        params=[], outputs=["advisories"])
def advisory_recheck(ctx: ActionContext, p: dict) -> dict:
    from grc.modules.advisories.applicability import recheck_all
    r = recheck_all(ctx.db, ctx.tenant_id)  # skips pending: a person confirms those first
    ctx.db.commit()
    return {"advisories": r["advisories"]}


# ── AI Pentest (always behind an approval) ─────────────────────────────────

@action("pentest.start_run", label="Start an AI pentest", module="AI Pentest", needs_approval=True,
        description="Start a pentest run on inventory assets. Must follow an Approval. Exploits still wait for "
                    "a human at the pentest gate; a workflow never fires exploits.",
        params=[P("asset_ids", "Asset IDs (comma separated or a {{list}})", required=True),
                P("deep", "Deep scan", "bool", default=False),
                P("credentialed_mode", "Credentialed", "select", options=["auto", "on", "off"], default="auto")],
        outputs=["pentest_run_id", "total_assets"])
def pentest_start(ctx: ActionContext, p: dict) -> dict:
    from grc.modules.pentest import batch
    ids = _ids(p.get("asset_ids"))
    if not ids:
        raise ActionError("Give at least one asset id")
    try:
        run = batch.create_run(ctx.db, tenant_id=ctx.tenant_id, created_by=WORKFLOW_ACTOR, asset_ids=ids,
                               external_targets=[], source="inventory", coverage="auto",
                               deep=p.get("deep") in (True, "true", 1, "1"),
                               credentialed_mode=p.get("credentialed_mode") or "auto", skip_scan=False)
    except ValueError as e:
        raise ActionError(str(e))
    run_id, slug = run.id, _slug(ctx)

    def job(db):
        from grc.models import PentestRun
        batch.launch_run(db, slug, db.query(PentestRun).filter(PentestRun.id == run_id).first())
    _background(ctx, "pentest", job)
    return {"pentest_run_id": run_id, "total_assets": len(ids)}


# ── Vulnerability exceptions, ITSM, scoring ────────────────────────────────

def _exc_call(fn, **kw):
    from grc.services.vuln_exception import ExceptionWorkflowError
    try:
        return fn(**kw)
    except ExceptionWorkflowError as e:
        raise ActionError(str(e))


@action("vulnerability.request_exception", label="Request risk exception", module="Vulnerabilities",
        description="Open a risk-acceptance exception request for a vulnerability (approved separately).",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True), P("requested_by", "Requested by", "user", True),
                P("justification", "Justification", "text", True), P("expires_in_days", "Expires in (days)", "number", default=90)],
        outputs=["exception_status"])
def vuln_request_exception(ctx: ActionContext, p: dict) -> dict:
    _require(p, "vulnerability_id", "requested_by", "justification")
    from grc.services.vuln_exception import request_exception
    v = _vuln(ctx, p["vulnerability_id"])
    days = _num_or(p.get("expires_in_days"), 90)
    _exc_call(request_exception, vuln=v, actor_id=_int(p["requested_by"], "requested_by"),
              justification=str(p["justification"]), expires_at=datetime.utcnow() + timedelta(days=days))
    ctx.db.commit()
    return {"exception_status": v.exception_status}


def human_decision(ctx: ActionContext, user_id: int, status: str) -> bool:
    """True when `user_id` really decided (`status`: approved / rejected) an Approval step of this run
    or a run it was started from. A workflow can't name someone else as the decider."""
    from .models import WfApproval, WfRun
    ids, rid = [], ctx.run_id
    while rid and len(ids) < 10:
        ids.append(rid)
        rid = ctx.db.query(WfRun.parent_run_id).filter(WfRun.id == rid).scalar()
    return ctx.db.query(WfApproval.id).filter(WfApproval.run_id.in_(ids), WfApproval.decided_by_id == user_id,
                                              WfApproval.status == status).first() is not None


@action("vulnerability.decide_exception", label="Approve / deny risk exception", module="Vulnerabilities",
        description="Record the decision on a requested exception (approver must differ from requester).",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True),
                P("decision", "Decision", "select", True, options=["approve", "deny"]),
                P("decided_by", "Decided by", "user", True, help="Usually {{vars.<approval step>.decided_by_id}}"),
                P("comment", "Comment / reason", "text")],
        outputs=["exception_status"])
def vuln_decide_exception(ctx: ActionContext, p: dict) -> dict:
    _require(p, "vulnerability_id", "decision", "decided_by")
    from grc.services.vuln_exception import approve_exception, deny_exception
    actor = _int(p["decided_by"], "decided_by")
    if not human_decision(ctx, actor, "approved" if p["decision"] == "approve" else "rejected"):
        raise ActionError("'Decided by' must be the person who decided this run's Approval step "
                          "(use {{vars.<approval step>.decided_by_id}})")
    v = _vuln(ctx, p["vulnerability_id"])
    if p["decision"] == "approve":
        _exc_call(approve_exception, vuln=v, actor_id=actor, comment=p.get("comment"))
    else:
        _exc_call(deny_exception, vuln=v, actor_id=actor, denial_reason=str(p.get("comment") or "Denied by workflow approver"))
    ctx.db.commit()
    return {"exception_status": v.exception_status}


@action("vulnerability.push_to_helpdesk", label="Raise remediation ticket for vulnerability", module="Vulnerabilities",
        description="Create (or reuse) the linked Help Desk remediation ticket for a vulnerability, CAIVA's own finding→ticket link.",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True)],
        outputs=["ticket_id", "created"])
def vuln_push(ctx: ActionContext, p: dict) -> dict:
    from grc.modules.vuln_management.routers.itsm import _helpdesk_conn
    from grc.services.itsm_service import push_finding
    v = _vuln(ctx, p.get("vulnerability_id"))
    r = push_finding(ctx.db, v, _helpdesk_conn(ctx.db, [ctx.tenant_id]), user_id=None)
    if r.get("error"):
        ctx.db.rollback()
        raise ActionError(str(r["error"]))
    ctx.db.commit()
    return {"ticket_id": r.get("external_ticket_id"), "created": r.get("created")}


@action("vulnerability.linked_ticket", label="Find the finding's ticket", module="Vulnerabilities",
        description="Follow CAIVA's finding→ticket link (set by 'Raise remediation ticket') to the open Help Desk ticket.",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True)], outputs=["found", "ticket_id"])
def vuln_linked_ticket(ctx: ActionContext, p: dict) -> dict:
    from grc.models import HDTicket, VulnTicketLink
    vid = _int(p.get("vulnerability_id"), "vulnerability_id")
    for link in (ctx.db.query(VulnTicketLink).filter(VulnTicketLink.tenant_id == ctx.tenant_id,
                                                     VulnTicketLink.vulnerability_id == vid,
                                                     VulnTicketLink.external_ticket_id.isnot(None))
                 .order_by(VulnTicketLink.id.desc()).all()):
        try:
            tid = int(link.external_ticket_id)
        except (TypeError, ValueError):
            continue  # an external ITSM key, not a native ticket
        t = ctx.db.query(HDTicket).filter(HDTicket.id == tid, HDTicket.tenant_id == ctx.tenant_id).first()
        if t and t.status_category not in ("Resolved", "Closed"):
            return {"found": True, "ticket_id": t.id}
    return {"found": False, "ticket_id": None}


@action("vulnerability.recalculate_score", label="Recalculate vulnerability priority", module="Vulnerabilities",
        description="Recompute CAIVA's composite priority (CVSS, EPSS, KEV, asset criticality, exploit maturity, "
                    "attack vector, internet exposure).",
        params=[P("vulnerability_id", "Vulnerability ID", "number", True)], outputs=["old_priority", "new_priority"])
def vuln_rescore(ctx: ActionContext, p: dict) -> dict:
    # CAIVA's current scorer (the one scanner sync and enrichment use).
    from grc.modules.vuln_management.enrichment.enrichment_service import recompute_composite_priority
    v = _vuln(ctx, p.get("vulnerability_id"))
    old = v.composite_priority
    new = recompute_composite_priority(v, ctx.db)
    ctx.db.commit()
    return {"old_priority": old, "new_priority": new}


# ── Reporting ──────────────────────────────────────────────────────────────

@action("report.run_schedule", label="Send a scheduled report now", module="Reporting",
        description="Generate and email one of the saved report schedules now.",
        params=[P("schedule_id", "Report schedule ID", "number", True)], outputs=["rows", "recipients", "message"])
def report_run(ctx: ActionContext, p: dict) -> dict:
    from grc.modules.report_scheduler import service as rs
    row = rs.get_schedule(ctx.db, _int(p.get("schedule_id"), "schedule_id"))
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionError("Report schedule not found")
    r = rs.run_schedule(ctx.db, row, trigger="manual", actor=f"Workflow '{ctx.workflow_name}'")
    if not r.get("ok"):
        raise ActionError(r.get("message") or "Report failed")
    return {"rows": r.get("rows"), "recipients": r.get("recipients"), "message": r.get("message")}


# ── Help Desk: change, CI, KB ──────────────────────────────────────────────

@action("helpdesk.create_change", label="Raise change request", module="Help Desk",
        description="Raise an ITIL change (e.g. a patch window), optionally submit it to CAB.",
        params=[P("subject", "Subject", required=True), P("description", "Description", "text"),
                P("change_type", "Change type", help="Your change types, e.g. standard / normal / emergency"),
                P("change_risk", "Risk", "select", options=["", "low", "medium", "high"]),
                P("ci_id", "Configuration item ID", "number"),
                P("implementation_plan", "Implementation plan", "text"), P("backout_plan", "Back-out plan", "text"),
                P("submit_for_approval", "Submit to CAB", "bool", default=False)],
        outputs=["ticket_id", "approval_state"])
def helpdesk_create_change(ctx: ActionContext, p: dict) -> dict:
    _require(p, "subject")
    data = {"process": "change", "subject": str(p["subject"])[:250]}
    for k in ("description", "change_type", "change_risk", "implementation_plan", "backout_plan"):
        if p.get(k):
            data[k] = p[k]
    if p.get("ci_id") not in (None, ""):
        data["ci_id"] = _int(p["ci_id"], "ci_id")
    try:
        res = _hd().create_ticket(ctx.db, ctx.tenant_id, data, raised_by=WORKFLOW_ACTOR)
    except Exception as e:  # noqa: BLE001
        raise _http(e)
    tid = int(res["name"])
    state = "draft"
    if p.get("submit_for_approval") in (True, "true", 1, "1"):
        from grc.modules.helpdesk_native import change
        try:  # a Normal/Emergency change needs a window + plans first: fail the step, keep the draft
            r = change.submit_and_route(ctx.db, ctx.tenant_id, tid, WORKFLOW_ACTOR) or {}
        except Exception as e:  # noqa: BLE001
            raise _http(e)
        state = r.get("approval_state") or r.get("state") or "pending_approval"
    return {"ticket_id": tid, "approval_state": state}


@action("helpdesk.link_ci", label="Link configuration item to ticket", module="Help Desk",
        description="Record an impacted CI on a ticket.",
        params=[P("ticket_id", "Ticket ID", "number", True), P("ci_id", "Configuration item ID", "number", True)],
        outputs=["ok"])
def helpdesk_link_ci(ctx: ActionContext, p: dict) -> dict:
    from grc.modules.helpdesk_native import ticket_cis
    try:
        r = ticket_cis.add_impacted(ctx.db, ctx.tenant_id, str(_int(p.get("ticket_id"), "ticket_id")),
                                    _int(p.get("ci_id"), "ci_id"), actor_email=WORKFLOW_ACTOR)
    except Exception as e:  # noqa: BLE001
        raise _http(e)
    if not r.get("ok"):
        raise ActionError(r.get("error") or "Could not link CI")
    return {"ok": True}


@action("helpdesk.link_kb", label="Attach knowledge article to ticket", module="Help Desk",
        description="Link a knowledge-base article (e.g. the fix procedure) to a ticket.",
        params=[P("ticket_id", "Ticket ID", "number", True), P("article_id", "KB article ID", "number", True)],
        outputs=["ok"])
def helpdesk_link_kb(ctx: ActionContext, p: dict) -> dict:
    from grc.modules.helpdesk_native import ticket_kb
    try:
        r = ticket_kb.add_link(ctx.db, ctx.tenant_id, str(_int(p.get("ticket_id"), "ticket_id")),
                               _int(p.get("article_id"), "article_id"), actor_email=WORKFLOW_ACTOR)
    except Exception as e:  # noqa: BLE001
        raise _http(e)
    if not r.get("ok", True):
        raise ActionError(r.get("error") or "Could not link article")
    return {"ok": True}


# ── Microsoft Teams (through a configured Integrations connection only) ───

@action("notify.teams", label="Post to Microsoft Teams", module="Notifications",
        description="Post a message to a Teams channel using a connected Microsoft Teams integration.",
        params=[P("connection_id", "Teams connection ID", "number", True), P("channel_id", "Channel ID", required=True),
                P("title", "Title", required=True), P("message", "Message (markdown)", "text", True),
                P("severity", "Severity", "select", options=["info", "warning", "critical"], default="info"),
                P("link", "Link URL")],
        outputs=["message_id"])
def notify_teams(ctx: ActionContext, p: dict) -> dict:
    return collab_send(ctx, p, "msteams", "Microsoft Teams")


def connection(ctx: ActionContext, connection_id, providers=None, category=None):
    """A configured Integrations connection of this workspace, and its adapter."""
    from grc.models import IntegrationConnection
    from grc.modules.connectors.registry import build_adapter, get_provider_meta
    from grc.services.connector_credentials import decrypt_credentials
    conn = ctx.db.query(IntegrationConnection).filter(
        IntegrationConnection.id == _int(connection_id, "connection_id"),
        IntegrationConnection.tenant_id == ctx.tenant_id).first()
    meta = get_provider_meta(conn.integration_type) if conn else None
    if not conn or (providers and conn.integration_type not in providers) or (category and (not meta or meta.category != category)):
        return None, None
    return conn, build_adapter(provider=conn.integration_type, console_url=conn.console_url,
                               credentials=decrypt_credentials(conn.encrypted_credentials) or {},
                               config=conn.provider_config or {}, oauth_tokens=decrypt_credentials(conn.oauth_tokens) or {})


def collab_send(ctx: ActionContext, p: dict, provider: str, label: str) -> dict:
    _require(p, "connection_id", "channel_id", "title", "message")
    from grc.modules.connectors.base import CollabMessage
    conn, adapter = connection(ctx, p["connection_id"], providers={provider})
    if not conn:
        raise ActionError(f"Pick a connected {label} integration")
    try:
        mid = adapter.send_message(str(p["channel_id"]), CollabMessage(
            title=str(p["title"]), body_markdown=str(p["message"]), severity=p.get("severity") or "info",
            link_url=p.get("link") or None))
    except Exception as e:  # noqa: BLE001
        raise ActionError(f"{label} rejected the message: {e}")
    return {"message_id": mid}


def public_catalog() -> List[dict]:
    return [{k: v for k, v in a.items() if k != "fn"} for a in ACTIONS.values() if not a["hidden"]]
