"""CTEM mobilise — assign a dangerous finding to a responsible person, in-platform.

Assign fix = pick ONE person who owns the remediation until the scanner says the
finding is gone. They get an owner stamp + a remediation plan + an in-app/email
notify. An approver is OPTIONAL (a go-ahead gate), never required and never the
close. The scanner re-scan is the only proof-of-fixed — the plan is never set to
`verified` here.

Runs on the CAIVA Workflows engine as the built-in workflow "CTEM remediations"
(system_key=ctem_mobilise), one run per scope x finding (correlation_id):
  notify assignee (in-app + email) -> approver named? -> approval
     approved -> plan approved + change window -> notify assignee
     rejected -> notify assignee
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Sequence

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TRIGGER = "ctem.finding_mobilised"
KIND = "ctem_mobilise"
SYSTEM_KEY = "ctem_mobilise"
DEFINITION_NAME = "CTEM remediations"


class MobiliseError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def correlation_id(scope_id: int, vuln_id: int) -> str:
    return f"ctem-mobilise:{int(scope_id)}:{int(vuln_id)}"


def _user_label(user) -> str:
    return (getattr(user, "display_name", None) or getattr(user, "username", None)
            or getattr(user, "email", None) or f"User #{getattr(user, 'id', '?')}")


def _n(id_, type_, label, config=None, x=0, y=0):
    return {"id": id_, "type": type_, "label": label, "config": config or {}, "position": {"x": x, "y": y}}


def _e(s, t, label=""):
    return {"source": s, "target": t, "label": label}


ASSIGNEE = "{{payload.assignee_user_id}}"
LINK = "/vulnerabilities/ctem-scopes"

GRAPH = {
    "nodes": [
        _n("trigger", "trigger", "Finding mobilised", y=0),
        _n("notify_assignee", "action", "Tell the assignee", {"action": "notify.in_app", "params": {
            "user_ids": ASSIGNEE, "title": "Fix assigned: {{payload.title}}", "message": "{{payload.assignee_message}}",
            "level": "info", "link": LINK}}, y=120),
        _n("email_assignee", "action", "Email the assignee", {"action": "notify.email", "params": {
            "user_ids": ASSIGNEE, "subject": "Fix assigned: {{payload.title}}", "body": "{{payload.assignee_message}}"}},
           y=240),
        _n("has_approver", "condition", "Approver named?", {"match": "all", "rules": [
            {"field": "payload.approver_user_id", "op": "exists"}]}, y=360),
        _n("approval", "approval", "Go-ahead", {
            "approver_user_ids": "{{payload.approver_user_id}}", "title": "Go-ahead needed: {{payload.title}}",
            "message": "{{payload.summary}}",
            "meta": {"kind": KIND, "scope_id": "{{payload.scope_id}}", "vulnerability_id": "{{payload.vulnerability_id}}"}},
           x=-200, y=480),
        _n("approve_plan", "action", "Approve the plan", {"action": "ctem.approve_plan", "params": {
            "vulnerability_id": "{{payload.vulnerability_id}}", "approved_by_id": "{{vars.approval.decided_by_id}}"}},
           x=-320, y=600),
        _n("notify_approved", "action", "Tell the assignee: approved", {"action": "notify.in_app", "params": {
            "user_ids": ASSIGNEE, "title": "Fix approved: {{payload.title}}", "level": "success", "link": LINK,
            "message": "'{{payload.title}}' is approved for you to fix. Do the work on the host. "
                       "Proof of fixed is the next scan, not this approval."}}, x=-320, y=720),
        _n("notify_rejected", "action", "Tell the assignee: rejected", {"action": "notify.in_app", "params": {
            "user_ids": ASSIGNEE, "title": "Fix rejected: {{payload.title}}", "level": "warning", "link": LINK,
            "message": "The CTEM assignment for '{{payload.title}}' was rejected."}}, x=-80, y=600),
        _n("end", "end", "Done", x=200, y=480),
    ],
    "edges": [
        _e("trigger", "notify_assignee"), _e("notify_assignee", "email_assignee"),
        _e("email_assignee", "has_approver"), _e("email_assignee", "has_approver", "error"),  # no SMTP is not fatal
        _e("has_approver", "approval", "true"), _e("has_approver", "end", "false"),
        _e("approval", "approve_plan", "approved"), _e("approval", "notify_rejected", "rejected"),
        _e("approve_plan", "notify_approved"), _e("notify_approved", "end"), _e("notify_rejected", "end"),
    ],
}


def ensure_workflow(db: Session, tenant_id: int):
    """The tenant's built-in CTEM workflow (created / upgraded to the current graph)."""
    from ..modules.workflows.models import WfWorkflow
    wf = db.query(WfWorkflow).filter(WfWorkflow.tenant_id == tenant_id, WfWorkflow.system_key == SYSTEM_KEY).first()
    if wf is None:
        wf = WfWorkflow(tenant_id=tenant_id, name=DEFINITION_NAME, system_key=SYSTEM_KEY, enabled=True,
                        trigger_type="manual", graph=GRAPH,
                        description="Built-in: assigns a CTEM finding to a person, optional go-ahead approval, "
                                    "notifications. Proof of fixed stays the scanner re-scan.")
        db.add(wf)
        db.flush()
    elif wf.graph != GRAPH:
        wf.graph = GRAPH
        wf.version = (wf.version or 1) + 1
    return wf


def _ensure_plan(db: Session, vuln) -> bool:
    """Create a recommended plan so the mobilised counter can see this finding.
    Never auto-approves — that is the approval's job."""
    from ..models import VulnRemediationPlan
    if db.query(VulnRemediationPlan).filter(VulnRemediationPlan.tenant_id == vuln.tenant_id,
                                            VulnRemediationPlan.vulnerability_id == vuln.id).first():
        return False
    db.add(VulnRemediationPlan(
        tenant_id=vuln.tenant_id, vulnerability_id=vuln.id, fix_type="patch",
        title=f"Remediate {vuln.vuln_id or vuln.id}",
        summary=("Created when this finding was assigned as an in-platform CTEM task. Approval is the "
                 "workflow gate; a scanner re-scan is still the proof the weak spot is gone."),
        fix_artifact="Fix on the host, then wait for the next re-scan (CAIVA's own or Nessus) to verify.",
        rationale="Finding mobilised via the CTEM workflow.", source="workflow", status="recommended"))
    db.flush()
    return True


def _task_status(run) -> str:
    """Old contract: running = live task, completed = approved, failed = rejected/cancelled."""
    if run.status in ("queued", "running", "waiting"):
        return "running"
    if run.status == "completed":
        decision = ((run.vars or {}).get("approval") or {}).get("decision")
        return {"approved": "completed", "rejected": "failed"}.get(decision, "running")
    return "failed"


def _latest_run(db: Session, tenant_id: int, scope_id: int, vuln_id: int):
    from ..modules.workflows.models import WfRun
    return (db.query(WfRun).filter(WfRun.tenant_id == tenant_id,
                                   WfRun.correlation_id == correlation_id(scope_id, vuln_id))
            .order_by(WfRun.id.desc()).first())


def _pending_approval(db: Session, run_id: int):
    from ..modules.workflows.models import WfApproval
    return db.query(WfApproval).filter(WfApproval.run_id == run_id, WfApproval.status == "pending").first()


def _fix_package(vuln) -> tuple:
    fix_package, tail = "", ""
    try:
        what = " · ".join(x for x in ((vuln.cve_id or "").strip() or None, (vuln.severity or "").strip() or None) if x)
        if what:
            fix_package = f" ({what})"
        ctrl_lines = []
        for _cl in (getattr(vuln, "control_links", None) or [])[:5]:
            _c = (getattr(_cl, "framework_control", None) or getattr(_cl, "normalized_control", None)
                  or getattr(_cl, "parsed_framework_control", None) or getattr(_cl, "internal_control", None))
            if _c is None:
                continue
            code = getattr(_c, "code", None) or getattr(_c, "control_id", None) or ""
            name = getattr(_c, "name", None) or getattr(_c, "title", None) or ""
            line = f"{code} — {name}".strip(" —")
            if line and line not in ctrl_lines:
                ctrl_lines.append(line)
        if ctrl_lines:
            tail += " Control(s) that address it: " + "; ".join(ctrl_lines) + "."
        guidance = (getattr(vuln, "remediation_guidance", None) or "").strip()
        if guidance:
            tail += f" Recommended fix: {guidance[:400]}"
    except Exception:  # noqa: BLE001
        logger.exception("mobilise: fix-package enrichment failed (non-fatal)")
    return fix_package, tail


def mobilise_finding(db: Session, *, tenant_id: int, scope, vuln_id: int, assignee_user_id: int,
                     approver_user_id: Optional[int] = None, actor_user_id: int) -> Dict[str, Any]:
    """Assign the finding and start the CTEM workflow run (notify, optional approval).

    Idempotent: a live task for this scope x finding is returned as-is.
    Commits (the workflow engine persists each step).
    """
    from datetime import datetime

    from ..models import GRCUser, Vulnerability
    from ..modules.workflows import engine
    from . import ctem_scopes as scopes_svc

    asset_ids = scopes_svc.resolve_scope_assets(db, tenant_id, scope.membership_rule)
    in_scope = set(scopes_svc.scope_vulnerability_ids(db, tenant_id, scope.membership_rule))
    if vuln_id not in in_scope:
        raise MobiliseError(409, "This finding is not in this scope")
    vuln = db.query(Vulnerability).filter(Vulnerability.id == vuln_id, Vulnerability.tenant_id == tenant_id).first()
    if not vuln:
        raise MobiliseError(404, "Finding not found")
    assignee = db.query(GRCUser).filter(GRCUser.id == assignee_user_id).first()
    if not assignee:
        raise MobiliseError(404, "Assignee not found")
    approver = None
    if approver_user_id is not None:
        approver = db.query(GRCUser).filter(GRCUser.id == approver_user_id).first()
        if not approver:
            raise MobiliseError(404, "Approver not found")

    live = _latest_run(db, tenant_id, scope.id, vuln_id)
    if live and _task_status(live) == "running":
        pending = _pending_approval(db, live.id)
        return {"created": False, "workflow_instance_id": live.id,
                "approval_request_id": pending.id if pending else None, "vulnerability_id": vuln.id,
                "assignee_user_id": vuln.assigned_to, "status": _task_status(live)}

    vuln.assigned_to = assignee.id
    vuln.updated_at = datetime.utcnow()
    if (vuln.status or "open") == "open":
        vuln.status = "in_progress"
    plan_created = _ensure_plan(db, vuln)

    title = vuln.title or vuln.vuln_id or f"Finding #{vuln.id}"
    fix_package, tail = _fix_package(vuln)
    if approver:
        assignee_msg = (f"You are assigned to fix '{title}'{fix_package} in CTEM scope '{scope.name}'. "
                        f"It is waiting on a go-ahead from {_user_label(approver)}. "
                        f"A scanner re-scan is what proves the weak spot is gone." + tail)
    else:
        assignee_msg = (f"You are assigned to fix '{title}'{fix_package} in CTEM scope '{scope.name}'. "
                        f"Do the work on the host. A scanner re-scan is what proves the weak spot is gone." + tail)
    payload = {"kind": KIND, "vulnerability_id": vuln.id, "scope_id": scope.id, "scope_name": scope.name,
               "assignee_user_id": assignee.id, "approver_user_id": approver.id if approver else None,
               "user_id": actor_user_id, "title": title, "assignee_message": assignee_msg,
               "summary": (f"'{title}' is assigned to {_user_label(assignee)} to fix (scope: {scope.name}). "
                           f"Proof of fixed stays a re-scan (CAIVA's own or Nessus).")}

    wf = ensure_workflow(db, tenant_id)
    run = engine.start_run(db, wf, trigger_type="manual", payload=payload, event_name=TRIGGER,
                           user_id=actor_user_id, correlation_id=correlation_id(scope.id, vuln.id))
    pending = _pending_approval(db, run.id)
    return {"created": True, "workflow_instance_id": run.id, "approval_request_id": pending.id if pending else None,
            "vulnerability_id": vuln.id, "assignee_user_id": assignee.id,
            "approver_user_id": approver.id if approver else None, "plan_created": plan_created,
            "member_assets": len(asset_ids), "status": _task_status(run)}


def task_index(db: Session, tenant_id: int, vuln_ids: Sequence[int]) -> Dict[int, Dict[str, Any]]:
    """Live/latest CTEM task per finding, keyed by vulnerability_id."""
    if not vuln_ids:
        return {}
    try:
        from ..modules.workflows.models import WfRun, WfWorkflow
        wf_ids = [w.id for w in db.query(WfWorkflow.id).filter(WfWorkflow.tenant_id == tenant_id,
                                                                WfWorkflow.system_key == SYSTEM_KEY)]
        if not wf_ids:
            return {}
        runs = (db.query(WfRun).filter(WfRun.tenant_id == tenant_id, WfRun.workflow_id.in_(wf_ids),
                                       WfRun.parent_run_id.is_(None))
                .order_by(WfRun.id.desc()).all())
    except Exception:  # noqa: BLE001 — hermetic tests without workflow tables
        logger.debug("ctem mobilise task_index unavailable")
        return {}
    wanted = {int(v) for v in vuln_ids}
    by_vuln: Dict[int, Dict[str, Any]] = {}
    for r in runs:
        try:
            vid = int((r.payload or {}).get("vulnerability_id"))
        except (TypeError, ValueError):
            continue
        if vid not in wanted or vid in by_vuln:
            continue
        pending = _pending_approval(db, r.id) if r.status == "waiting" else None
        by_vuln[vid] = {"instance_id": r.id, "status": _task_status(r),
                        "assignee_user_id": (r.payload or {}).get("assignee_user_id"),
                        "approver_user_id": (r.payload or {}).get("approver_user_id"),
                        "approval_id": pending.id if pending else None}
    return by_vuln
