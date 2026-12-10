"""/workflows API.

Workflows   GET/POST /workflows, GET/PUT/DELETE /workflows/{id}, POST /workflows/{id}/validate,
            POST /workflows/{id}/run (manual / test run), POST /workflows/{id}/webhook-secret
Catalog     GET /workflows/catalog, GET /workflows/users
Runs        GET /workflows/runs, GET /workflows/runs/{id}, POST /workflows/runs/{id}/cancel
Approvals   GET /workflows/approvals, POST /workflows/approvals/{id}/decide
Bell        GET /workflows/notifications, POST /workflows/notifications/{id}/read, POST .../read-all
Webhook     POST /workflows/hooks/{tenant_slug}/{workflow_id}   (no login; HMAC signed)
Health      GET /workflows/runtime/status
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from grc.models import GRCUser, WorkflowNotification as Bell, get_db
from grc.routers.auth_router import get_user_primary_tenant, require_auth, require_tenant_permission

from . import actions as A
from . import engine, runtime
from . import formulas as F
from . import integrations as I
from .models import WfApproval, WfAudit, WfEvent, WfRun, WfStep, WfTemplate, WfWorkflow, WfWorkflowVersion
from .triggers import TRIGGERS
from grc.feature_flags import AI_GOVERNANCE_ENABLED

# CAIVA_AI_GOVERNANCE=off: AI Inventory / AI Governance triggers, actions and templates are not offered
_HIDDEN_MODULES = set() if AI_GOVERNANCE_ENABLED else {"AI Inventory", "AI Governance"}

router = APIRouter(prefix="/workflows", tags=["Workflows"])

can_view = require_tenant_permission("workflows:definitions:view")
can_edit = require_tenant_permission("workflows:definitions:edit")
can_run = require_tenant_permission("workflows:runs:execute")


def _tenant(user: GRCUser, db: Session) -> int:
    tid = get_user_primary_tenant(user, db)
    if not tid:
        raise HTTPException(status_code=400, detail="User is not assigned to any tenant.")
    return tid


def _is_admin(db: Session, user: GRCUser) -> bool:
    """Administrator role or the workspace's primary contact (same rule as require_tenant_permission)."""
    from grc.models import Role, Tenant, UserRole
    t = db.query(Tenant).first()
    if t and t.primary_contact_email and user.email and t.primary_contact_email.lower() == user.email.lower():
        return True
    role_ids = [r.role_id for r in db.query(UserRole).filter(UserRole.user_id == user.id).all()]
    return bool(role_ids and db.query(Role.id).filter(Role.id.in_(role_ids), Role.name == "Administrator").first())


def _allowed(db: Session, user: GRCUser, wf: WfWorkflow, what: str) -> bool:
    """Per-workflow access on top of the module permission. No list set = everyone with the module
    permission (unchanged behaviour). Admins and the creator are always allowed."""
    acc = wf.access or {}
    editors, runners = acc.get("editors") or [], acc.get("runners") or []
    if not editors and not runners:
        return True
    if user.id == wf.created_by_id or _is_admin(db, user):
        return True
    return user.id in editors or (what == "run" and user.id in runners)


def _require(db: Session, user: GRCUser, wf: WfWorkflow, what: str) -> None:
    if not _allowed(db, user, wf, what):
        raise HTTPException(status_code=403, detail=f"You don't have permission to {what} this workflow")


AUDIT_ACTIONS = {"created", "updated", "enabled", "disabled", "deleted", "run", "simulated", "run_cancelled",
                 "run_resumed", "approval_decided", "version_restored", "saved_as_template", "duplicated",
                 "exported", "imported", "access_changed", "webhook_secret_rotated", "settings_changed"}


def _audit(db: Session, tenant_id: int, user_id: Optional[int], action: str, workflow: Optional[WfWorkflow] = None,
           run_id: Optional[int] = None, detail: Optional[dict] = None, workflow_id: Optional[int] = None) -> None:
    """Who did what to which workflow (caller commits). Never stores secrets."""
    db.add(WfAudit(tenant_id=tenant_id, workflow_id=workflow.id if workflow else workflow_id,
                   workflow_name=(workflow.name if workflow else None), run_id=run_id, user_id=user_id,
                   action=action, detail=detail or {}))


def _wf(db: Session, tid: int, wf_id: int) -> WfWorkflow:
    wf = db.query(WfWorkflow).filter(WfWorkflow.id == wf_id, WfWorkflow.tenant_id == tid).first()
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return wf


def _ser_wf(wf: WfWorkflow, last_run: Optional[WfRun] = None, full: bool = True) -> dict:
    d = {"id": wf.id, "name": wf.name, "description": wf.description, "enabled": wf.enabled,
         "system": bool(wf.system_key), "trigger_type": wf.trigger_type, "trigger_event": wf.trigger_event,
         "trigger_filter": wf.trigger_filter or {}, "schedule_cron": wf.schedule_cron,
         "next_run_at": wf.next_run_at.isoformat() if wf.next_run_at else None,
         "has_webhook_secret": bool(wf.webhook_secret), "version": wf.version,
         "max_concurrent_runs": wf.max_concurrent_runs, "timezone": wf.timezone or "UTC",
         "business_hours": wf.business_hours, "access": wf.access or {"editors": [], "runners": []},
         "created_by_id": wf.created_by_id,
         "last_run_at": wf.last_run_at.isoformat() if wf.last_run_at else None,
         "updated_at": wf.updated_at.isoformat() if wf.updated_at else None,
         "last_run_status": last_run.status if last_run else None}
    if full:
        d["graph"] = wf.graph or {"nodes": [], "edges": []}
    return d


def _ser_run(r: WfRun, wf_name: Optional[str] = None) -> dict:
    return {"id": r.id, "workflow_id": r.workflow_id, "workflow_name": wf_name, "status": r.status,
            "trigger_type": r.trigger_type, "event_name": r.event_name, "error": r.error,
            "current_node_id": r.current_node_id, "parent_run_id": r.parent_run_id, "dry_run": bool(r.dry_run),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "resume_at": r.resume_at.isoformat() if r.resume_at else None}


def _ser_appr(a: WfApproval) -> dict:
    return {"id": a.id, "run_id": a.run_id, "node_id": a.node_id, "title": a.title, "message": a.message,
            "approver_user_ids": a.approver_user_ids or [], "status": a.status,
            "due_at": a.due_at.isoformat() if a.due_at else None, "decided_by_id": a.decided_by_id,
            "decided_at": a.decided_at.isoformat() if a.decided_at else None, "comment": a.comment,
            "created_at": a.created_at.isoformat() if a.created_at else None}


# ── catalog ────────────────────────────────────────────────────────────────

@router.get("/catalog")
def catalog(_: bool = Depends(can_view)):
    return {"triggers": [t for t in TRIGGERS if t.get("module") not in _HIDDEN_MODULES],
            "actions": [a for a in A.public_catalog() if a.get("module") not in _HIDDEN_MODULES],
            "node_types": sorted(engine.NODE_TYPES),
            "operators": sorted(engine.OPS)}


@router.get("/users")
def users(db: Session = Depends(get_db), _: bool = Depends(can_view)):
    rows = db.query(GRCUser).order_by(GRCUser.id).limit(1000).all()
    return [{"id": u.id, "name": getattr(u, "display_name", None) or u.username, "email": u.email}
            for u in rows if getattr(u, "is_active", True)]


@router.get("/runtime/status")
def runtime_status(_: bool = Depends(can_view)):
    return {"running": runtime.is_running()}


# ── workflows ──────────────────────────────────────────────────────────────

class WorkflowBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    description: Optional[str] = None
    enabled: Optional[bool] = None
    trigger_type: Optional[str] = None
    trigger_event: Optional[str] = None
    trigger_filter: Optional[Dict[str, Any]] = None
    schedule_cron: Optional[str] = None
    graph: Optional[Dict[str, Any]] = None
    max_concurrent_runs: Optional[int] = None
    timezone: Optional[str] = None
    business_hours: Optional[Dict[str, Any]] = None
    access: Optional[Dict[str, Any]] = None


DEFINITION = ("name", "description", "trigger_type", "trigger_event", "trigger_filter", "schedule_cron", "graph")
MAX_VERSIONS = 50  # ponytail: oldest snapshots beyond this are dropped


def _definition(o) -> dict:
    return {k: getattr(o, k) for k in DEFINITION}


def _snapshot(db: Session, wf: WfWorkflow, user_id: Optional[int]) -> None:
    """Record wf's current definition as version wf.version (once), keeping the newest MAX_VERSIONS."""
    import copy
    if db.query(WfWorkflowVersion.id).filter(WfWorkflowVersion.workflow_id == wf.id,
                                             WfWorkflowVersion.version == wf.version).first():
        return
    d = copy.deepcopy(_definition(wf))
    db.add(WfWorkflowVersion(tenant_id=wf.tenant_id, workflow_id=wf.id, version=wf.version or 1,
                             created_by_id=user_id, **{**d, "trigger_filter": d["trigger_filter"] or {},
                                                       "graph": d["graph"] or {}}))
    db.flush()
    old = (db.query(WfWorkflowVersion.id).filter(WfWorkflowVersion.workflow_id == wf.id)
           .order_by(WfWorkflowVersion.version.desc()).offset(MAX_VERSIONS).all())
    if old:
        db.query(WfWorkflowVersion).filter(WfWorkflowVersion.id.in_([o.id for o in old])).delete(synchronize_session=False)


def _subflow_errors(db: Optional[Session], wf: WfWorkflow, user=None) -> List[str]:
    """Sub-workflow steps must point at a workflow of this workspace that `user` may run
    (so a sub-workflow can't be used to run a workflow whose access list leaves you out)."""
    if db is None:
        return []
    errs = []
    for n in (wf.graph or {}).get("nodes") or []:
        wid = (n.get("config") or {}).get("workflow_id") if n.get("type") == "subflow" else None
        if not isinstance(wid, int):
            continue
        target = db.query(WfWorkflow).filter(WfWorkflow.id == wid, WfWorkflow.tenant_id == wf.tenant_id).first()
        name = n.get("label") or n.get("id")
        if target is None:
            errs.append(f"'{name}': workflow #{wid} no longer exists")
        elif user is not None and not _allowed(db, user if isinstance(user, GRCUser) else db.get(GRCUser, user),
                                               target, "run"):
            errs.append(f"'{name}': you aren't allowed to run '{target.name}'")
    return errs


def _apply(wf: WfWorkflow, body: WorkflowBody, user_id: int, db: Optional[Session] = None) -> None:
    sent = body.model_fields_set
    if wf.system_key and sent - {"enabled"}:
        raise HTTPException(status_code=400, detail="Built-in workflows can only be enabled or disabled")
    before = _definition(wf)
    if db is not None and wf.id and sent & set(DEFINITION):
        _snapshot(db, wf, wf.updated_by_id or user_id)  # history starts with the state before the first edit
    for k in ("name", "description", "trigger_type", "trigger_event", "trigger_filter", "schedule_cron"):
        if k in sent:
            setattr(wf, k, getattr(body, k))
    if "graph" in sent:
        wf.graph = body.graph or {}
    if "max_concurrent_runs" in sent:
        n = body.max_concurrent_runs
        if n is not None and not 1 <= n <= 1000:
            raise HTTPException(status_code=400, detail="Max concurrent runs must be between 1 and 1000 (or empty)")
        wf.max_concurrent_runs = n
    if "timezone" in sent:
        if not F.valid_timezone(body.timezone):
            raise HTTPException(status_code=400, detail="Unknown time zone")
        wf.timezone = None if body.timezone in (None, "", "UTC") else body.timezone
    if "access" in sent:
        acc = body.access or {}
        clean = {}
        for k in ("editors", "runners"):
            ids = acc.get(k) or []
            if not isinstance(ids, list) or len(ids) > 500 or any(not isinstance(i, int) or isinstance(i, bool) for i in ids):
                raise HTTPException(status_code=400, detail=f"'{k}' must be a list of user ids")
            if db is not None and ids:
                known = {u.id for u in db.query(GRCUser.id).filter(GRCUser.id.in_(ids)).all()}
                if set(ids) - known:
                    raise HTTPException(status_code=400, detail=f"Unknown user id(s) in '{k}'")
            clean[k] = sorted(set(ids))
        wf.access = clean if (clean.get("editors") or clean.get("runners")) else None
    if "business_hours" in sent:
        problems = F.check_hours(body.business_hours)
        if problems:
            raise HTTPException(status_code=400, detail="; ".join(problems))
        wf.business_hours = body.business_hours or None
    if _definition(wf) != before:
        wf.version = (wf.version or 0) + 1
        if db is not None:
            _snapshot(db, wf, user_id)
    if "name" in sent and not (wf.name or "").strip():
        raise HTTPException(status_code=400, detail="Name is required")
    if "enabled" in sent:
        wf.enabled = bool(body.enabled)
    if wf.enabled and not wf.system_key:
        errs = engine.validate(_ser_wf(wf)) + _subflow_errors(db, wf, user_id)
        if errs:
            raise HTTPException(status_code=400, detail={"message": "Fix these before enabling", "errors": errs})
    wf.next_run_at = engine.next_fire(wf.schedule_cron, datetime.utcnow(), wf.timezone) if (
        wf.enabled and wf.trigger_type == "schedule") else None
    wf.updated_by_id = user_id
    wf.updated_at = datetime.utcnow()


@router.get("")
def list_workflows(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth), _: bool = Depends(can_view)):
    tid = _tenant(user, db)
    wfs = db.query(WfWorkflow).filter(WfWorkflow.tenant_id == tid).order_by(WfWorkflow.name).all()
    out = []
    for wf in wfs:
        last = db.query(WfRun).filter(WfRun.workflow_id == wf.id).order_by(WfRun.id.desc()).first()
        out.append({**_ser_wf(wf, last, full=False), "can_edit": _allowed(db, user, wf, "edit"),
                    "can_run": _allowed(db, user, wf, "run")})
    return out


@router.post("")
def create_workflow(body: WorkflowBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(can_edit)):
    tid = _tenant(user, db)
    wf = WfWorkflow(tenant_id=tid, name=(body.name or "Untitled workflow").strip(), enabled=False,
                    trigger_type="manual", graph={"nodes": [{"id": "trigger", "type": "trigger", "label": "Trigger",
                                                              "config": {}, "position": {"x": 0, "y": 0}}],
                                                   "edges": []},
                    created_by_id=user.id)
    db.add(wf)
    db.flush()
    _apply(wf, body.model_copy(update={"name": wf.name}), user.id)
    _snapshot(db, wf, user.id)
    _audit(db, tid, user.id, "created", wf)
    db.commit()
    return _ser_wf(wf)


@router.get("/runs")
def list_runs(workflow_id: Optional[int] = None, status: Optional[str] = None, limit: int = 100,
              db: Session = Depends(get_db), user: GRCUser = Depends(require_auth), _: bool = Depends(can_view)):
    tid = _tenant(user, db)
    q = db.query(WfRun).filter(WfRun.tenant_id == tid)
    if workflow_id:
        q = q.filter(WfRun.workflow_id == workflow_id)
    if status:
        q = q.filter(WfRun.status == status)
    runs = q.order_by(WfRun.id.desc()).limit(min(max(limit, 1), 500)).all()
    names = {w.id: w.name for w in db.query(WfWorkflow.id, WfWorkflow.name).filter(WfWorkflow.tenant_id == tid)}
    return [_ser_run(r, names.get(r.workflow_id)) for r in runs]


@router.get("/runs/{run_id}")
def get_run(run_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
            _: bool = Depends(can_view)):
    tid = _tenant(user, db)
    r = db.query(WfRun).filter(WfRun.id == run_id, WfRun.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="Run not found")
    wf = db.query(WfWorkflow).filter(WfWorkflow.id == r.workflow_id).first()
    steps = db.query(WfStep).filter(WfStep.run_id == r.id).order_by(WfStep.id).all()
    apprs = db.query(WfApproval).filter(WfApproval.run_id == r.id).order_by(WfApproval.id).all()
    return {**_ser_run(r, wf.name if wf else None), "payload": r.payload, "vars": r.vars, "graph": r.graph,
            "steps": [{"id": s.id, "node_id": s.node_id, "node_type": s.node_type, "label": s.label,
                       "status": s.status, "edge": s.edge, "output": s.output, "error": s.error,
                       "started_at": s.started_at.isoformat() if s.started_at else None,
                       "finished_at": s.finished_at.isoformat() if s.finished_at else None} for s in steps],
            "approvals": [_ser_appr(a) for a in apprs]}


@router.get("/runs/{run_id}/explain")
def explain_run(run_id: int, ai: bool = True, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                _: bool = Depends(can_view)):
    """Why a run failed and what to do: worked out by code; AI (when configured) only rewords it."""
    from . import ai as AI
    tid = _tenant(user, db)
    r = db.query(WfRun).filter(WfRun.id == run_id, WfRun.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="Run not found")
    if r.status != "failed":
        raise HTTPException(status_code=409, detail="Only a failed run can be explained")
    steps = db.query(WfStep).filter(WfStep.run_id == r.id).order_by(WfStep.id).all()
    return AI.explain(r, steps, use_ai=ai)


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
               _: bool = Depends(can_run)):
    tid = _tenant(user, db)
    r = db.query(WfRun).filter(WfRun.id == run_id, WfRun.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="Run not found")
    wf = db.get(WfWorkflow, r.workflow_id)
    if wf:
        _require(db, user, wf, "run")
    engine.cancel(db, r)
    _audit(db, tid, user.id, "run_cancelled", wf, run_id=r.id, workflow_id=r.workflow_id)
    db.commit()
    return _ser_run(r)


class ResumeBody(BaseModel):
    skip: bool = False  # True: carry on after the failed step instead of running it again


@router.post("/runs/{run_id}/resume")
def resume_run(run_id: int, body: ResumeBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
               _: bool = Depends(can_run)):
    """Continue a failed run from the step that failed (or skip that step)."""
    tid = _tenant(user, db)
    r = db.query(WfRun).filter(WfRun.id == run_id, WfRun.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="Run not found")
    wf = db.get(WfWorkflow, r.workflow_id)
    if wf:
        _require(db, user, wf, "run")
    try:
        r = engine.resume_failed(db, r, skip=body.skip)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    _audit(db, tid, user.id, "run_resumed", wf, run_id=r.id, workflow_id=r.workflow_id, detail={"skip": body.skip})
    db.commit()
    return _ser_run(r)


@router.get("/approvals")
def list_approvals(status: str = "pending", mine: bool = True, db: Session = Depends(get_db),
                   user: GRCUser = Depends(require_auth)):
    tid = _tenant(user, db)
    q = db.query(WfApproval).filter(WfApproval.tenant_id == tid, WfApproval.status == status).order_by(WfApproval.id.desc())
    if mine:
        # filter before limiting, or my approvals beyond the newest 200 tenant-wide would vanish.
        # ponytail: JSON column filtered in Python; use a JSONB containment query if pending approvals grow large.
        rows = [a for a in q.all() if user.id in (a.approver_user_ids or [])][:200]
    else:
        if not _is_admin(db, user):  # everyone else sees only the approvals they were asked for
            raise HTTPException(status_code=403, detail="Only an administrator can list everyone's approvals")
        rows = q.limit(200).all()
    return [_ser_appr(a) for a in rows]


class DecideBody(BaseModel):
    decision: str  # approve | reject
    comment: Optional[str] = None


@router.post("/approvals/{approval_id}/decide")
def decide(approval_id: int, body: DecideBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(user, db)
    a = db.query(WfApproval).filter(WfApproval.id == approval_id, WfApproval.tenant_id == tid).first()
    if not a:
        raise HTTPException(status_code=404, detail="Approval not found")
    if user.id not in (a.approver_user_ids or []):
        raise HTTPException(status_code=403, detail="You are not an approver for this request")
    if body.decision not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="decision must be 'approve' or 'reject'")
    try:
        run = engine.decide_approval(db, a, approve=body.decision == "approve", user_id=user.id, comment=body.comment)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _audit(db, tid, user.id, "approval_decided", db.get(WfWorkflow, run.workflow_id), run_id=run.id,
           workflow_id=run.workflow_id, detail={"approval": a.title, "decision": body.decision})
    db.commit()
    return {"approval": _ser_appr(a), "run": _ser_run(run)}


@router.get("/notifications")
def notifications(limit: int = 20, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    q = db.query(Bell).filter(Bell.user_id == user.id, Bell.tenant_id == _tenant(user, db))
    rows = q.order_by(Bell.id.desc()).limit(min(max(limit, 1), 100)).all()
    unread = q.filter(Bell.is_read.isnot(True)).count()
    return {"unread": unread, "items": [
        {"id": n.id, "title": n.subject, "message": n.message, "level": n.notification_type or "info",
         "read": bool(n.is_read), "created_at": n.created_at.isoformat() if n.created_at else None}
        for n in rows]}


@router.post("/notifications/read-all")
def read_all(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    db.query(Bell).filter(Bell.user_id == user.id, Bell.tenant_id == _tenant(user, db), Bell.is_read.isnot(True)).update(
        {"is_read": True, "read_at": datetime.utcnow()}, synchronize_session=False)
    db.commit()
    return {"ok": True}


@router.post("/notifications/{notification_id}/read")
def read_one(notification_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    n = db.query(Bell).filter(Bell.id == notification_id, Bell.user_id == user.id,
                              Bell.tenant_id == _tenant(user, db)).first()
    if not n:
        raise HTTPException(status_code=404, detail="Notification not found")
    n.is_read, n.read_at = True, n.read_at or datetime.utcnow()
    db.commit()
    return {"ok": True}


# ── webhook (public, signed) ───────────────────────────────────────────────

_hits: Dict[tuple, deque] = defaultdict(deque)
WEBHOOK_MAX_BYTES = 256 * 1024
WEBHOOK_PER_MINUTE = 60
WEBHOOK_MAX_SKEW = 300


@router.post("/hooks/{tenant_slug}/{workflow_id}")
async def webhook(tenant_slug: str, workflow_id: int, request: Request):
    """Sign with: X-Caiva-Timestamp: <unix seconds>
                  X-Caiva-Signature: sha256=<hex hmac_sha256(secret, f"{timestamp}.{raw body}")>"""
    from starlette.concurrency import run_in_threadpool

    from grc.db import open_tenant_session
    from grc.modules.itsm_integrations.odata import _TENANT, _active_slug

    body = await request.body()
    if len(body) > WEBHOOK_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Payload too large")
    now = time.time()
    ts = request.headers.get("x-caiva-timestamp", "")
    sig = request.headers.get("x-caiva-signature", "").removeprefix("sha256=")
    if not ts.isdigit() or abs(now - int(ts)) > WEBHOOK_MAX_SKEW:
        raise HTTPException(status_code=401, detail="Missing or stale timestamp")
    # Master-DB check first (as the OData feed does): no tenant engine for an unknown or inactive tenant.
    slug = await run_in_threadpool(_active_slug, tenant_slug) if _TENANT.fullmatch(tenant_slug) else None
    if not slug:
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        db = open_tenant_session(slug)
    except Exception:  # noqa: BLE001 — unknown tenant looks like a bad signature
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        wf = db.query(WfWorkflow).filter(WfWorkflow.id == workflow_id).first()
        if not wf or not wf.webhook_secret:
            raise HTTPException(status_code=401, detail="Invalid signature")
        expected = hmac.new(wf.webhook_secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise HTTPException(status_code=401, detail="Invalid signature")
        # Rate limit only signed calls, per tenant+workflow, so unsigned junk can't use up the sender's quota.
        # ponytail: in-memory per process; move to Redis if several API processes serve webhooks.
        q = _hits[(tenant_slug, workflow_id)]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= WEBHOOK_PER_MINUTE:
            raise HTTPException(status_code=429, detail="Too many requests")
        q.append(now)
        # Replay guard: a signature is accepted once (the timestamp check bounds how long we must remember).
        replay_key = f"webhook:{sig}"
        if db.query(WfRun.id).filter(WfRun.workflow_id == wf.id, WfRun.correlation_id == replay_key).first():
            raise HTTPException(status_code=409, detail="This request was already received (replay)")
        if not wf.enabled or wf.trigger_type != "webhook":
            raise HTTPException(status_code=409, detail="Workflow is not an enabled webhook workflow")
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail="Body must be JSON")
        if not isinstance(payload, dict):
            payload = {"data": payload}
        if not engine.eval_rules(wf.trigger_filter, {"payload": payload}):
            return {"accepted": False, "reason": "filtered"}
        run = engine.start_run(db, wf, trigger_type="webhook", payload=payload, run_now=False,
                               correlation_id=replay_key)
        return {"accepted": True, "run_id": run.id}
    finally:
        db.close()


# ── template library ───────────────────────────────────────────────────────

CUSTOM = "custom-"  # key prefix of a user-saved template ("custom-12")


def _steps(graph: dict) -> int:
    return max(len((graph or {}).get("nodes", [])) - 1, 0)


@router.get("/templates")
def list_templates(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                   _: bool = Depends(can_view)):
    """Built-in library first, then this workspace's saved templates (custom=True)."""
    from .templates import TEMPLATES
    out = [{k: t[k] for k in ("key", "name", "module", "description", "trigger_type", "trigger_event",
                              "schedule_cron", "setup")} | {"steps": _steps(t["graph"]), "custom": False}
           for t in TEMPLATES if t.get("module") not in _HIDDEN_MODULES]
    for t in db.query(WfTemplate).filter(WfTemplate.tenant_id == _tenant(user, db)).order_by(WfTemplate.name):
        out.append({"key": f"{CUSTOM}{t.id}", "id": t.id, "name": t.name, "module": t.category,
                    "description": t.description or "", "trigger_type": t.trigger_type,
                    "trigger_event": t.trigger_event, "schedule_cron": t.schedule_cron, "setup": [],
                    "steps": _steps(t.graph), "custom": True,
                    "created_at": t.created_at.isoformat() if t.created_at else None})
    return out


def _from_spec(db: Session, tid: int, user_id: int, spec: dict) -> WfWorkflow:
    """New disabled workflow from a template / another workflow (deep-copied, no webhook secret)."""
    import copy
    wf = WfWorkflow(tenant_id=tid, name=spec["name"], description=spec.get("description"), enabled=False,
                    trigger_type=spec["trigger_type"], trigger_event=spec.get("trigger_event"),
                    trigger_filter=copy.deepcopy(spec.get("trigger_filter") or {}),
                    schedule_cron=spec.get("schedule_cron"), graph=copy.deepcopy(spec.get("graph") or {}),
                    created_by_id=user_id, updated_by_id=user_id)
    db.add(wf)
    db.flush()
    _snapshot(db, wf, user_id)
    db.commit()
    return wf


def _spec(o) -> dict:
    return {k: getattr(o, k) for k in ("name", "description", "trigger_type", "trigger_event", "trigger_filter",
                                       "schedule_cron", "graph")}


@router.post("/templates/{key}/use")
def use_template(key: str, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                 _: bool = Depends(can_edit)):
    """Create the caller's own (disabled) workflow from a template."""
    from .templates import get as get_template
    tid = _tenant(user, db)
    if key.startswith(CUSTOM):
        t = db.query(WfTemplate).filter(WfTemplate.tenant_id == tid,
                                        WfTemplate.id == _int_or_404(key[len(CUSTOM):])).first()
        spec = _spec(t) if t else None
    else:
        spec = get_template(key)
    if not spec:
        raise HTTPException(status_code=404, detail="Template not found")
    return _ser_wf(_from_spec(db, tid, user.id, spec))


def _int_or_404(v: str) -> int:
    try:
        return int(v)
    except ValueError:
        raise HTTPException(status_code=404, detail="Template not found")


@router.delete("/templates/custom/{template_id}")
def delete_custom_template(template_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                           _: bool = Depends(can_edit)):
    t = db.query(WfTemplate).filter(WfTemplate.tenant_id == _tenant(user, db), WfTemplate.id == template_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Template not found")
    db.delete(t)
    db.commit()
    return {"ok": True}


# ── workspace settings: allowed hosts for the HTTP step, secrets, connections ──

class HostsBody(BaseModel):
    hosts: List[str]


class SecretBody(BaseModel):
    value: str


def _admin_only(db: Session, user: GRCUser) -> None:
    if not _is_admin(db, user):
        raise HTTPException(status_code=403, detail="Only an administrator can change workflow settings")


def _settings_out(db: Session, tid: int, user: GRCUser) -> dict:
    from grc.models import IntegrationConnection
    from grc.modules.connectors.registry import get_provider_meta
    row = I.settings(db, tid)
    conns = []
    for c in db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tid).order_by(IntegrationConnection.connection_name).all():
        meta = get_provider_meta(c.integration_type)
        if meta and meta.category in ("collab", "ticketing"):
            conns.append({"id": c.id, "name": c.connection_name, "provider": c.integration_type,
                          "provider_label": getattr(meta, "label", c.integration_type), "category": meta.category})
    return {"http_allowed_hosts": (row.http_allowed_hosts or []) if row else [],
            "secrets": sorted(I.secret_values(db, tid)),   # names only, never values
            "connections": conns, "can_manage": _is_admin(db, user)}


@router.get("/settings")
def get_settings(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth), _: bool = Depends(can_view)):
    return _settings_out(db, _tenant(user, db), user)


@router.put("/settings/allowed-hosts")
def set_allowed_hosts(body: HostsBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                      _: bool = Depends(can_edit)):
    _admin_only(db, user)
    tid = _tenant(user, db)
    try:
        hosts = I.clean_hosts(body.hosts)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    row = I.settings(db, tid, create=True)
    row.http_allowed_hosts, row.updated_by_id, row.updated_at = hosts, user.id, datetime.utcnow()
    _audit(db, tid, user.id, "settings_changed", detail={"allowed_hosts": hosts})
    db.commit()
    return _settings_out(db, tid, user)


@router.put("/settings/secrets/{name}")
def set_secret(name: str, body: SecretBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
               _: bool = Depends(can_edit)):
    _admin_only(db, user)
    tid = _tenant(user, db)
    if not I.SECRET_NAME.match(name):
        raise HTTPException(status_code=400, detail="Secret names use lowercase letters, digits and _ (start with a letter)")
    if len(body.value or "") < I.MIN_SECRET_LEN or len(body.value) > I.MAX_SECRET_LEN or any(c in body.value for c in "\r\n"):
        raise HTTPException(status_code=400, detail=f"Secret value must be {I.MIN_SECRET_LEN}-{I.MAX_SECRET_LEN} characters with no line breaks")
    values = I.secret_values(db, tid)
    if name not in values and len(values) >= I.MAX_SECRETS:
        raise HTTPException(status_code=400, detail=f"At most {I.MAX_SECRETS} secrets")
    row = I.settings(db, tid, create=True)
    I.store_secrets(row, {**values, name: body.value})
    row.updated_by_id, row.updated_at = user.id, datetime.utcnow()
    _audit(db, tid, user.id, "settings_changed", detail={"secret_set": name})   # the name, never the value
    db.commit()
    return _settings_out(db, tid, user)


@router.delete("/settings/secrets/{name}")
def delete_secret(name: str, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(can_edit)):
    _admin_only(db, user)
    tid = _tenant(user, db)
    values = I.secret_values(db, tid)
    if name not in values:
        raise HTTPException(status_code=404, detail="Secret not found")
    row = I.settings(db, tid, create=True)
    I.store_secrets(row, {k: v for k, v in values.items() if k != name})
    row.updated_by_id, row.updated_at = user.id, datetime.utcnow()
    _audit(db, tid, user.id, "settings_changed", detail={"secret_deleted": name})
    db.commit()
    return _settings_out(db, tid, user)


@router.get("/audit")
def audit_log(workflow_id: Optional[int] = None, limit: int = 100, db: Session = Depends(get_db),
              user: GRCUser = Depends(require_auth), _: bool = Depends(can_view)):
    """Who did what, newest first (optionally for one workflow)."""
    tid = _tenant(user, db)
    q = db.query(WfAudit).filter(WfAudit.tenant_id == tid)
    if workflow_id:
        q = q.filter(WfAudit.workflow_id == workflow_id)
    rows = q.order_by(WfAudit.id.desc()).limit(max(1, min(limit, 500))).all()
    names = {u.id: (getattr(u, "display_name", None) or u.username)
             for u in db.query(GRCUser).filter(GRCUser.id.in_({r.user_id for r in rows if r.user_id})).all()}
    return [{"id": r.id, "at": r.at.isoformat() if r.at else None, "action": r.action, "workflow_id": r.workflow_id,
             "workflow_name": r.workflow_name, "run_id": r.run_id, "user_id": r.user_id,
             "user_name": names.get(r.user_id, "Workflow engine" if r.user_id is None else f"user #{r.user_id}"),
             "detail": r.detail or {}} for r in rows]


MINUTES_SAVED_PER_STEP = 2  # ponytail: rough estimate of manual effort per automated action step


@router.get("/stats")
def stats(days: int = 30, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
          _: bool = Depends(can_view)):
    """Dashboard numbers over the last `days` (top-level runs; simulations counted apart)."""
    from collections import Counter, defaultdict
    from datetime import timedelta
    tid = _tenant(user, db)
    days = max(1, min(days, 365))
    since = datetime.utcnow() - timedelta(days=days)
    # ponytail: aggregates in Python over at most 20k runs; move to SQL GROUP BY if tenants exceed that
    runs = (db.query(WfRun).filter(WfRun.tenant_id == tid, WfRun.parent_run_id.is_(None), WfRun.created_at >= since)
            .order_by(WfRun.id.desc()).limit(20000).all())
    real = [r for r in runs if not r.dry_run]
    status = Counter(r.status for r in real)
    per_day = defaultdict(lambda: {"completed": 0, "failed": 0, "other": 0})
    for r in real:
        k = r.status if r.status in ("completed", "failed") else "other"
        per_day[r.created_at.date().isoformat()][k] += 1
    series = []
    for i in range(days - 1, -1, -1):
        d = (datetime.utcnow() - timedelta(days=i)).date().isoformat()
        series.append({"date": d, **per_day.get(d, {"completed": 0, "failed": 0, "other": 0})})
    durations = [(r.finished_at - r.started_at).total_seconds() for r in real
                 if r.status == "completed" and r.started_at and r.finished_at]
    finished = status["completed"] + status["failed"]
    names = {w.id: w.name for w in db.query(WfWorkflow.id, WfWorkflow.name).filter(WfWorkflow.tenant_id == tid).all()}
    by_wf = defaultdict(lambda: {"runs": 0, "failed": 0})
    for r in real:
        by_wf[r.workflow_id]["runs"] += 1
        by_wf[r.workflow_id]["failed"] += r.status == "failed"
    rows = [{"workflow_id": k, "name": names.get(k, f"#{k} (deleted)"), **v,
             "success_rate": round(100 * (v["runs"] - v["failed"]) / v["runs"]) if v["runs"] else None} for k, v in by_wf.items()]
    done_ids = [r.id for r in real if r.status == "completed"]
    action_steps = 0
    for i in range(0, len(done_ids), 1000):
        action_steps += db.query(WfStep.id).filter(WfStep.run_id.in_(done_ids[i:i + 1000]), WfStep.node_type == "action",
                                                   WfStep.status == "completed").count()
    return {
        "days": days, "total_runs": len(real), "simulations": len(runs) - len(real),
        "completed": status["completed"], "failed": status["failed"],
        "in_progress": status["running"] + status["waiting"] + status["queued"], "cancelled": status["cancelled"],
        "success_rate": round(100 * status["completed"] / finished) if finished else None,
        "avg_duration_seconds": round(sum(durations) / len(durations)) if durations else None,
        "pending_approvals": db.query(WfApproval.id).filter(WfApproval.tenant_id == tid, WfApproval.status == "pending").count(),
        "enabled_workflows": db.query(WfWorkflow.id).filter(WfWorkflow.tenant_id == tid, WfWorkflow.enabled.is_(True)).count(),
        "minutes_saved_estimate": action_steps * MINUTES_SAVED_PER_STEP,
        "per_day": series,
        "most_failing": sorted([r for r in rows if r["failed"]], key=lambda r: (-r["failed"], r["name"]))[:5],
        "most_run": sorted(rows, key=lambda r: (-r["runs"], r["name"]))[:5],
    }


EXPORT_FORMAT = "caiva-workflow"
MAX_IMPORT_NODES, MAX_IMPORT_EDGES, MAX_IMPORT_BYTES = 200, 500, 1_000_000
_PEOPLE_KEYS = ("user_ids", "approver_user_ids", "user_id", "requested_by", "decided_by")


def _walk_people(graph: dict, fn) -> None:
    """Call fn(container, key) for every place a user id can sit in a graph's node configs."""
    for n in graph.get("nodes") or []:
        c = n.get("config") or {}
        for holder in (c, c.get("params") or {}, (c.get("check") or {}).get("params") or {}):
            for k in _PEOPLE_KEYS:
                if k in holder:
                    fn(holder, k)


@router.get("/{wf_id}/sample-events")
def sample_events(wf_id: int, limit: int = 10, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(can_view)):
    """Recent real events of this workflow's trigger, to use as test data (workspace-scoped)."""
    tid = _tenant(user, db)
    wf = _wf(db, tid, wf_id)
    if wf.trigger_type != "event" or not wf.trigger_event:
        return []
    rows = (db.query(WfEvent).filter(WfEvent.tenant_id == tid, WfEvent.name == wf.trigger_event)
            .order_by(WfEvent.id.desc()).limit(max(1, min(limit, 25))).all())
    return [{"id": e.id, "created_at": e.created_at.isoformat() if e.created_at else None, "payload": e.payload or {}}
            for e in rows]


@router.get("/{wf_id}/export")
def export_workflow(wf_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(can_view)):
    """Portable JSON: definition + settings, people referenced by email (ids differ between
    environments). Never contains the webhook secret, access lists or run data."""
    import copy
    tid = _tenant(user, db)
    wf = _wf(db, tid, wf_id)
    graph = copy.deepcopy(wf.graph or {})
    ids: set = set()

    def collect(holder, k):
        v = holder[k]
        ids.update(i for i in (v if isinstance(v, list) else [v]) if isinstance(i, int) and not isinstance(i, bool))
    _walk_people(graph, collect)
    people = {str(u.id): u.email for u in db.query(GRCUser).filter(GRCUser.id.in_(ids)).all()} if ids else {}
    _audit(db, tid, user.id, "exported", wf)
    db.commit()
    return {"format": EXPORT_FORMAT, "format_version": 1, "exported_at": datetime.utcnow().isoformat(),
            "workflow": {"name": wf.name, "description": wf.description, "trigger_type": wf.trigger_type,
                         "trigger_event": wf.trigger_event, "trigger_filter": wf.trigger_filter or {},
                         "schedule_cron": wf.schedule_cron, "timezone": wf.timezone, "business_hours": wf.business_hours,
                         "max_concurrent_runs": wf.max_concurrent_runs, "graph": graph},
            "people": people}


def _depth(v, d: int = 0) -> int:
    """How deeply nested a JSON value is (stops counting past 20)."""
    if d > 20 or not isinstance(v, (dict, list)):
        return d
    items = v.values() if isinstance(v, dict) else v
    return max((_depth(x, d + 1) for x in items), default=d + 1)


@router.post("/import")
async def import_workflow(request: Request, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                          _: bool = Depends(can_edit)):
    """Create a DISABLED workflow from an export file. The file is untrusted: size, shape, node
    types, actions and settings are checked; people are matched by email; anything that can't be
    mapped (unknown person, sub-workflow ids) is cleared and listed so the user can fix it."""
    import copy
    tid = _tenant(user, db)
    raw = await request.body()
    if len(raw) > MAX_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="File is too large (max 1 MB)")
    try:
        doc = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        raise HTTPException(status_code=400, detail="Not a valid JSON file")
    if not isinstance(doc, dict) or doc.get("format") != EXPORT_FORMAT or not isinstance(doc.get("workflow"), dict):
        raise HTTPException(status_code=400, detail="Not a CAIVA workflow export")
    src = doc["workflow"]
    graph = src.get("graph")
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("edges"), list):
        raise HTTPException(status_code=400, detail="The workflow has no valid steps")
    if len(graph["nodes"]) > MAX_IMPORT_NODES or len(graph["edges"]) > MAX_IMPORT_EDGES:
        raise HTTPException(status_code=400, detail="Too many steps in this workflow")
    nodes, edges = [], []
    for n in graph["nodes"]:
        if not isinstance(n, dict) or not isinstance(n.get("id"), str) or not 0 < len(n["id"]) <= 64:
            raise HTTPException(status_code=400, detail="Every step needs a short text id")
        if n.get("type") not in engine.NODE_TYPES:
            raise HTTPException(status_code=400, detail=f"Unknown step type '{n.get('type')}'")
        cfg = n.get("config") if isinstance(n.get("config"), dict) else {}
        if n["type"] == "action" and (cfg.get("action") not in A.ACTIONS or A.ACTIONS[cfg["action"]]["hidden"]):
            raise HTTPException(status_code=400, detail=f"Unknown action '{cfg.get('action')}'")
        if _depth(cfg) > 12:
            raise HTTPException(status_code=400, detail="A step's settings are nested too deeply")
        pos = n.get("position") if isinstance(n.get("position"), dict) else {}
        try:
            xy = {"x": float(pos.get("x") or 0), "y": float(pos.get("y") or 0)}
        except (TypeError, ValueError):
            xy = {"x": 0.0, "y": 0.0}
        nodes.append({"id": n["id"], "type": n["type"], "label": str(n.get("label") or "")[:200], "config": copy.deepcopy(cfg),
                      "position": xy})
    for e in graph["edges"]:
        if not isinstance(e, dict):
            raise HTTPException(status_code=400, detail="Invalid connection")
        edges.append({"source": str(e.get("source") or "")[:64], "target": str(e.get("target") or "")[:64],
                      "label": str(e.get("label") or "")[:64]})
    new_graph = {"nodes": nodes, "edges": edges}
    if graph.get("direction") in ("TB", "LR"):
        new_graph["direction"] = graph["direction"]

    people = doc.get("people") if isinstance(doc.get("people"), dict) else {}
    by_email = {u.email.lower(): u.id for u in db.query(GRCUser).filter(GRCUser.email.isnot(None)).all() if u.email}
    unmapped: set = set()

    def remap_one(v):
        if isinstance(v, int) and not isinstance(v, bool):
            email = str(people.get(str(v)) or "").lower()
            if email in by_email:
                return by_email[email]
            unmapped.add(email or f"user #{v}")
            return None
        return v  # templates like {{payload.assigned_to}} stay as they are

    def remap(holder, k):
        v = holder[k]
        if isinstance(v, list):
            holder[k] = [x for x in (remap_one(i) for i in v) if x is not None]
        else:
            nv = remap_one(v)
            holder[k] = nv if nv is not None else ""
    _walk_people(new_graph, remap)
    cleared_subflows = 0
    for n in new_graph["nodes"]:
        if n["type"] == "subflow" and n["config"].get("workflow_id") is not None:
            n["config"]["workflow_id"] = None  # ids belong to the other environment
            cleared_subflows += 1

    body = WorkflowBody(name=str(src.get("name") or "Imported workflow")[:190] + " (imported)",
                        description=str(src.get("description") or "")[:2000] or None,
                        trigger_type=src.get("trigger_type") or "manual", trigger_event=src.get("trigger_event"),
                        trigger_filter=tf if isinstance(tf := src.get("trigger_filter"), dict) and _depth(tf) <= 6
                        and len(json.dumps(tf)) <= 20_000 else {},
                        schedule_cron=src.get("schedule_cron"), graph=new_graph)
    wf = WfWorkflow(tenant_id=tid, name=body.name, enabled=False, trigger_type="manual",
                    graph={"nodes": [], "edges": []}, created_by_id=user.id)
    db.add(wf)
    db.flush()
    settings = {k: src.get(k) for k in ("timezone", "business_hours", "max_concurrent_runs") if src.get(k) is not None}
    try:
        _apply(wf, body.model_copy(update=settings), user.id, db)
    except HTTPException:
        db.rollback()
        raise
    _snapshot(db, wf, user.id)
    warnings = []
    if unmapped:
        warnings.append(f"Not found here, please pick again: {', '.join(sorted(unmapped))}")
    if cleared_subflows:
        warnings.append(f"{cleared_subflows} 'Run workflow' step(s) need their workflow picked again")
    _audit(db, tid, user.id, "imported", wf, detail={"warnings": warnings})
    db.commit()
    return {**_ser_wf(wf), "warnings": warnings, "errors": engine.validate(_ser_wf(wf))}


# ── single workflow (keep these after the static paths above) ──────────────

@router.get("/{wf_id}")
def get_workflow(wf_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                 _: bool = Depends(can_view)):
    wf = _wf(db, _tenant(user, db), wf_id)
    last = db.query(WfRun).filter(WfRun.workflow_id == wf.id).order_by(WfRun.id.desc()).first()
    return {**_ser_wf(wf, last), "can_edit": _allowed(db, user, wf, "edit"), "can_run": _allowed(db, user, wf, "run")}


@router.put("/{wf_id}")
def update_workflow(wf_id: int, body: WorkflowBody, db: Session = Depends(get_db),
                    user: GRCUser = Depends(require_auth), _: bool = Depends(can_edit)):
    tid = _tenant(user, db)
    wf = _wf(db, tid, wf_id)
    _require(db, user, wf, "edit")
    was_enabled, old_access, old_version = wf.enabled, wf.access, wf.version
    _apply(wf, body, user.id, db)
    sent = sorted(body.model_fields_set)
    if wf.enabled != was_enabled:
        _audit(db, tid, user.id, "enabled" if wf.enabled else "disabled", wf)
    if wf.access != old_access:
        _audit(db, tid, user.id, "access_changed", wf, detail={"access": wf.access or {}})
    if wf.version != old_version or set(sent) - {"enabled", "access"}:
        _audit(db, tid, user.id, "updated", wf, detail={"fields": [f for f in sent if f not in ("enabled", "access")],
                                                       "version": wf.version})
    db.commit()
    return _ser_wf(wf)


@router.delete("/{wf_id}")
def delete_workflow(wf_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(can_edit)):
    tid = _tenant(user, db)
    wf = _wf(db, tid, wf_id)
    _require(db, user, wf, "edit")
    if wf.system_key:
        raise HTTPException(status_code=400, detail="Built-in workflows cannot be deleted (disable it instead)")
    _audit(db, tid, user.id, "deleted", wf, detail={"name": wf.name})
    active = db.query(WfRun).filter(WfRun.workflow_id == wf.id, WfRun.status.in_(["queued", "running", "waiting"]))
    for r in active.all():
        engine.cancel(db, r)
    db.query(WfWorkflowVersion).filter(WfWorkflowVersion.workflow_id == wf.id).delete(synchronize_session=False)
    db.delete(wf)
    db.commit()
    return {"ok": True}


@router.post("/{wf_id}/validate")
def validate_workflow(wf_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                      _: bool = Depends(can_view)):
    wf = _wf(db, _tenant(user, db), wf_id)
    sub = _subflow_errors(db, wf, user)
    found = engine.issues(_ser_wf(wf))
    nodes = (wf.graph or {}).get("nodes") or []
    for msg in sub:  # same "'<label>': ..." shape
        found.append({"message": msg, "node_ids": [n.get("id") for n in nodes if msg.startswith(f"'{n.get('label') or n.get('id')}'")]})
    return {"errors": [i["message"] for i in found], "issues": found}


def _ser_version(v: WfWorkflowVersion, full: bool = False) -> dict:
    d = {"version": v.version, "name": v.name, "created_by_id": v.created_by_id,
         "created_at": v.created_at.isoformat() if v.created_at else None, "trigger_type": v.trigger_type,
         "trigger_event": v.trigger_event, "schedule_cron": v.schedule_cron,
         "steps": max(len((v.graph or {}).get("nodes") or []) - 1, 0)}
    if full:
        d.update(description=v.description, trigger_filter=v.trigger_filter or {}, graph=v.graph or {})
    return d


@router.get("/{wf_id}/versions")
def list_versions(wf_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(can_view)):
    wf = _wf(db, _tenant(user, db), wf_id)
    rows = (db.query(WfWorkflowVersion).filter(WfWorkflowVersion.workflow_id == wf.id)
            .order_by(WfWorkflowVersion.version.desc()).all())
    return [_ser_version(v) for v in rows]


def _version(db: Session, wf: WfWorkflow, version: int) -> WfWorkflowVersion:
    v = (db.query(WfWorkflowVersion).filter(WfWorkflowVersion.workflow_id == wf.id, WfWorkflowVersion.version == version)
         .first())
    if not v:
        raise HTTPException(status_code=404, detail="Version not found")
    return v


@router.get("/{wf_id}/versions/{version}")
def get_version(wf_id: int, version: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                _: bool = Depends(can_view)):
    wf = _wf(db, _tenant(user, db), wf_id)
    return _ser_version(_version(db, wf, version), full=True)


@router.post("/{wf_id}/versions/{version}/restore")
def restore_version(wf_id: int, version: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(can_edit)):
    """Make an older definition current again (as a NEW version, so nothing is lost). If the workflow
    is enabled and the old definition no longer validates, it is switched off rather than refused."""
    import copy
    tid = _tenant(user, db)
    wf = _wf(db, tid, wf_id)
    _require(db, user, wf, "edit")
    v = _version(db, wf, version)
    body = WorkflowBody(**copy.deepcopy(_definition(v)))
    _audit(db, tid, user.id, "version_restored", wf, detail={"from_version": version})
    disabled = False
    if wf.enabled and engine.validate({**_ser_wf(wf), **_definition(v)}):
        wf.enabled, disabled = False, True
    _apply(wf, body, user.id, db)
    db.commit()
    return {**_ser_wf(wf), "restored_from": version, "disabled": disabled}


class RunBody(BaseModel):
    payload: Optional[Dict[str, Any]] = None
    dry_run: bool = False


@router.post("/{wf_id}/run")
def run_now(wf_id: int, body: RunBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
            _: bool = Depends(can_run)):
    """Manual run (works for any trigger type: a test run with sample payload)."""
    tid = _tenant(user, db)
    wf = _wf(db, tid, wf_id)
    _require(db, user, wf, "run")
    # validate as a manual workflow: the trigger's event/schedule settings don't matter for a test run
    errs = engine.validate({**_ser_wf(wf), "trigger_type": "manual"}) + _subflow_errors(db, wf, user)
    if errs:
        raise HTTPException(status_code=400, detail={"message": "Fix these before running", "errors": errs})
    run = engine.start_run(db, wf, trigger_type="manual", payload=body.payload or {}, user_id=user.id,
                           dry_run=body.dry_run)
    _audit(db, tid, user.id, "simulated" if body.dry_run else "run", wf, run_id=run.id)
    db.commit()
    return _ser_run(run, wf.name)


class SaveTemplateBody(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None


@router.post("/{wf_id}/save-as-template")
def save_as_template(wf_id: int, body: SaveTemplateBody, db: Session = Depends(get_db),
                     user: GRCUser = Depends(require_auth), _: bool = Depends(can_edit)):
    """Keep this workflow's trigger + steps as a reusable template for the workspace."""
    import copy
    tid = _tenant(user, db)
    wf = _wf(db, tid, wf_id)
    _require(db, user, wf, "edit")
    name = (body.name or "").strip() or (wf.name or "").strip()  # blank -> the workflow's own name
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    t = WfTemplate(tenant_id=tid, name=name[:200], description=(body.description or wf.description or "").strip(),
                   category=((body.category or "").strip() or "My templates")[:100],
                   trigger_type=wf.trigger_type, trigger_event=wf.trigger_event,
                   trigger_filter=copy.deepcopy(wf.trigger_filter or {}), schedule_cron=wf.schedule_cron,
                   graph=copy.deepcopy(wf.graph or {}), created_by_id=user.id)
    db.add(t)
    _audit(db, tid, user.id, "saved_as_template", wf, detail={"template": t.name, "category": t.category})
    db.commit()
    return {"key": f"{CUSTOM}{t.id}", "id": t.id, "name": t.name, "category": t.category}


@router.post("/{wf_id}/duplicate")
def duplicate_workflow(wf_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                       _: bool = Depends(can_edit)):
    tid = _tenant(user, db)
    src = _wf(db, tid, wf_id)
    _require(db, user, src, "edit")
    spec = _spec(src)
    spec["name"] = f"{spec['name']} (copy)"[:200]
    copy_ = _from_spec(db, tid, user.id, spec)
    _audit(db, tid, user.id, "duplicated", copy_, detail={"from": src.id})
    db.commit()
    return _ser_wf(copy_)


@router.post("/{wf_id}/webhook-secret")
def rotate_secret(wf_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(can_edit)):
    """Create/rotate the webhook signing secret. Returned ONCE; store it in the sender."""
    tid = _tenant(user, db)
    wf = _wf(db, tid, wf_id)
    _require(db, user, wf, "edit")
    if wf.system_key:
        raise HTTPException(status_code=400, detail="Built-in workflows have no webhook")
    wf.webhook_secret = secrets.token_hex(32)
    _audit(db, tid, user.id, "webhook_secret_rotated", wf)  # the secret itself is never logged
    db.commit()
    return {"secret": wf.webhook_secret,
            "path": f"/workflows/hooks/{{tenant_slug}}/{wf.id}",
            "headers": {"X-Caiva-Timestamp": "<unix seconds>",
                        "X-Caiva-Signature": "sha256=<hex hmac_sha256(secret, timestamp + '.' + body)>"}}
