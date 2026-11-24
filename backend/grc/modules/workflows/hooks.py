"""Event sources: SQLAlchemy model hooks -> wf_events outbox.

Model events fire for every ORM insert/update, whether it came from an HTTP route or a
Celery task, so background results (scan finished, device discovered, KEV flag set)
reach workflows without touching each module. The outbox row is written on the same
connection inside a SAVEPOINT: if it fails (e.g. table missing) only the savepoint
rolls back, never the caller's change.

ponytail: query.update()/bulk inserts bypass ORM hooks; call emit() explicitly there if needed.
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Dict, Optional

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from .models import WfEvent

logger = logging.getLogger(__name__)


def _safe(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, dict):
        return {str(k): _safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_safe(x) for x in v]
    return str(v)


def _row(name: str, tenant_id: Optional[int], payload: Dict[str, Any], dedupe_key: Optional[str] = None) -> dict:
    return {"name": name, "tenant_id": tenant_id, "payload": _safe(payload), "dedupe_key": dedupe_key,
            "status": "pending", "runs_started": 0, "created_at": datetime.utcnow()}


def _write(connection, rows) -> None:
    if not rows:
        return
    try:
        with connection.begin_nested():
            connection.execute(WfEvent.__table__.insert(), rows)
    except Exception:  # noqa: BLE001 — an event must never break the business write
        logger.warning("workflows: could not record events %s", [r["name"] for r in rows], exc_info=True)


def emit(db: Session, tenant_id: Optional[int], name: str, payload: Dict[str, Any],
         dedupe_key: Optional[str] = None) -> bool:
    """Record an event explicitly (caller owns the commit). With dedupe_key, an event with
    the same name+key is recorded only once. Returns True if recorded."""
    if dedupe_key and db.query(WfEvent.id).filter(WfEvent.name == name, WfEvent.dedupe_key == dedupe_key,
                                                 WfEvent.tenant_id == tenant_id).first():
        return False
    db.add(WfEvent(**_row(name, tenant_id, payload, dedupe_key)))
    return True


def _changed(target, attr: str):
    """(changed, old, new) for one attribute inside after_update."""
    hist = inspect(target).attrs[attr].history
    if not hist.has_changes():
        return False, None, None
    old = hist.deleted[0] if hist.deleted else None
    new = getattr(target, attr)
    return old != new, old, new


# ── per-model event builders ───────────────────────────────────────────────

def _vuln_payload(v) -> dict:
    return {"vulnerability_id": v.id, "title": v.title, "severity": v.severity, "cvss_score": v.cvss_score,
            "cve_id": v.cve_id, "affected_host": v.affected_host, "status": v.status, "kev_flag": bool(v.kev_flag),
            "epss_score": v.epss_score, "assigned_to": v.assigned_to, "due_date": v.due_date}


def _vuln_insert(v):
    return [("vulnerability.created", _vuln_payload(v))]


def _vuln_update(v):
    out = []
    ch, old, new = _changed(v, "status")
    if ch:
        out.append(("vulnerability.status_changed", {**_vuln_payload(v), "old_status": old, "new_status": new}))
    ch, old, new = _changed(v, "kev_flag")
    if ch and new:
        out.append(("vulnerability.kev_flagged", _vuln_payload(v)))
    ch, old, new = _changed(v, "assigned_to")
    if ch and new:
        out.append(("vulnerability.assigned", {**_vuln_payload(v), "old_assigned_to": old}))
    ch, old, new = _changed(v, "severity")
    if ch:
        out.append(("vulnerability.severity_changed", {**_vuln_payload(v), "old_severity": old}))
    return out


def _asset_payload(a) -> dict:
    return {"asset_id": a.id, "name": a.name, "asset_type": a.asset_type, "host_name": a.host_name,
            "ip_address": a.ip_address, "criticality": a.criticality, "status": a.status,
            "internet_facing": a.internet_facing, "owner_id": a.owner_id, "lifecycle_state": a.lifecycle_state}


def _asset_insert(a):
    return [("asset.created", _asset_payload(a))]


def _asset_update(a):
    out = []
    ch, old, _ = _changed(a, "criticality")
    if ch:
        out.append(("asset.criticality_changed", {**_asset_payload(a), "old_criticality": old}))
    ch, old, _ = _changed(a, "lifecycle_state")
    if ch:
        out.append(("asset.lifecycle_changed", {**_asset_payload(a), "old_lifecycle_state": old}))
    return out


def _ticket_payload(t) -> dict:
    return {"ticket_id": t.id, "subject": t.subject, "process": t.process, "status_category": t.status_category,
            "priority_id": t.priority_id, "assigned_agent": t.assigned_agent, "raised_by": t.raised_by,
            "impact": t.impact, "urgency": t.urgency, "agreement_status": t.agreement_status}


def _ticket_insert(t):
    return [("ticket.created", _ticket_payload(t))]


def _ticket_update(t):
    out = []
    ch, old, _ = _changed(t, "status_id")
    if ch:
        _, old_cat, _ = _changed(t, "status_category")
        out.append(("ticket.status_changed", {**_ticket_payload(t), "old_status_category": old_cat}))
    ch, old, new = _changed(t, "assigned_agent")
    if ch and new:
        out.append(("ticket.assigned", {**_ticket_payload(t), "old_assigned_agent": old}))
    ch, _, new = _changed(t, "agreement_status")
    if ch and new == "Failed":
        out.append(("ticket.sla_breached", _ticket_payload(t)))
    return out


def _obs_payload(o) -> dict:
    return {"observation_id": o.id, "run_id": o.run_id, "source": o.source, "host_name": o.host_name,
            "ip_address": o.ip_address, "fqdn": o.fqdn, "mac_address": o.mac_address, "resolution": o.resolution,
            "resolved_asset_id": o.resolved_asset_id}


def _obs_insert(o):
    if (o.resolution or "pending") in ("pending", "review"):
        return [("discovery.device_found", _obs_payload(o))]
    return []


def _obs_update(o):
    ch, old, _ = _changed(o, "resolution")
    return [("discovery.device_resolved", {**_obs_payload(o), "old_resolution": old})] if ch else []


def _prun_payload(r) -> dict:
    return {"pentest_run_id": r.id, "mode": r.mode, "phase": r.phase, "status": r.status, "deep": r.deep,
            "total_assets": r.total_assets, "assets_done": r.assets_done, "created_by": r.created_by}


def _prun_update(r):
    out = []
    ch, old, new = _changed(r, "status")
    if ch:
        out.append(("pentest.run_status_changed", {**_prun_payload(r), "old_status": old}))
        if new == "paused_gate":
            out.append(("pentest.gate_waiting", _prun_payload(r)))
        elif new == "failed":
            out.append(("pentest.run_failed", _prun_payload(r)))
    ch, _, new = _changed(r, "phase")
    if ch and new == "done":
        out.append(("pentest.run_completed", _prun_payload(r)))
    return out


def _job_payload(j) -> dict:
    return {"scan_job_id": j.id, "asset_id": j.asset_id, "pentest_run_id": j.run_id, "lane": j.lane,
            "tool": j.find_tool, "target": j.target, "status": j.status, "findings_count": j.findings_count,
            "error": (j.error or "")[:500]}


def _job_update(j):
    ch, _, new = _changed(j, "status")
    if not ch:
        return []
    if new in ("completed", "succeeded"):
        return [("scan.job_completed", _job_payload(j))]
    if new == "failed":
        return [("scan.job_failed", _job_payload(j))]
    return []


def _adv_payload(a) -> dict:
    return {"advisory_id": a.id, "title": a.title, "severity": a.severity, "external_id": a.external_id,
            "url": a.url, "status": a.status, "asset_affected_count": a.asset_affected_count}


def _adv_insert(a):
    return [("advisory.created", _adv_payload(a))]


def _adv_update(a):
    ch, old, new = _changed(a, "asset_affected_count")
    if ch and (new or 0) > 0 and (old or 0) == 0:
        return [("advisory.assets_affected", _adv_payload(a))]
    return []


def _listen(model, on_insert=None, on_update=None) -> None:
    def make(builder):
        def handler(mapper, connection, target):
            try:
                rows = [_row(n, getattr(target, "tenant_id", None), p) for n, p in builder(target)]
            except Exception:  # noqa: BLE001
                logger.warning("workflows: event builder failed for %s", model.__name__, exc_info=True)
                return
            _write(connection, rows)
        return handler
    if on_insert:
        event.listen(model, "after_insert", make(on_insert))
    if on_update:
        event.listen(model, "after_update", make(on_update))


_installed = False


def install_hooks() -> None:
    """Idempotent. Called once when the workflows module is imported."""
    global _installed
    if _installed:
        return
    _installed = True
    from grc.models import DiscoveryObservation, HDTicket, ITAsset, PentestRun, PentestScanJob, Vulnerability
    from grc.modules.advisories.models import Advisory

    _listen(Vulnerability, _vuln_insert, _vuln_update)
    _listen(ITAsset, _asset_insert, _asset_update)
    _listen(HDTicket, _ticket_insert, _ticket_update)
    _listen(DiscoveryObservation, _obs_insert, _obs_update)
    _listen(PentestRun, None, _prun_update)
    _listen(PentestScanJob, None, _job_update)
    _listen(Advisory, _adv_insert, _adv_update)
