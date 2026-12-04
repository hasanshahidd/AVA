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
from typing import Any, Dict, List, Optional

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
            "internet_facing": a.internet_facing, "owner_id": a.owner_id, "lifecycle_state": a.lifecycle_state,
            "origin_source": a.origin_source, "last_seen_at": a.last_seen_at}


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
            "impact": t.impact, "urgency": t.urgency, "agreement_status": t.agreement_status,
            "request_category": t.request_category}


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


def _adv_hits(a) -> List[tuple]:
    """(CVE, asset id, endpoint name) for every OPEN register finding of this advisory's CVEs.
    Read from the register (the same source and "open" rule recheck_advisory matches on); the
    applicability rows are not written yet when this runs inside the flush."""
    from sqlalchemy import func, select
    from sqlalchemy.orm import object_session
    from grc.models import ITAsset, Vulnerability, VulnerabilityAssetLink
    from grc.modules.advisories.applicability import _still_open
    cves = sorted({c.cve_id.upper() for c in a.cves if c.cve_id})
    if not cves:
        return []
    # ponytail: every asset with the finding, ignoring a narrowed manual match scope (rare)
    q = (select(func.upper(Vulnerability.cve_id), ITAsset.id, func.coalesce(ITAsset.host_name, ITAsset.name))
         .join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
         .join(ITAsset, ITAsset.id == VulnerabilityAssetLink.asset_id)
         .where(Vulnerability.tenant_id == a.tenant_id, func.upper(Vulnerability.cve_id).in_(cves),
                VulnerabilityAssetLink.link_source != "advisory", _still_open()).distinct())
    return list(object_session(a).connection().execute(q))


def _adv_matches(a, hits: Optional[List[tuple]] = None, only: Optional[set] = None, prefix: str = "") -> dict:
    """Payload fields naming the CVEs and endpoints, e.g. "CVE-2026-3055 on WEB-01, DB-02".
    `only` limits it to some asset ids (the newly affected ones), under keys starting with `prefix`."""
    hits = _adv_hits(a) if hits is None else hits
    by_cve: Dict[str, set] = {}
    ids, names = set(), set()
    for cve, aid, host in hits:
        if only is None or aid in only:
            by_cve.setdefault(cve, set()).add(host)
            ids.add(aid)
            names.add(host)
    out = {f"{prefix}asset_ids": sorted(ids), f"{prefix}affected_assets": ", ".join(sorted(names)),
           f"{prefix}matches": "; ".join(f"{c} on {', '.join(sorted(hs))}" for c, hs in sorted(by_cve.items()))}
    if not prefix:
        out["cve_ids"] = ", ".join(sorted({c.cve_id.upper() for c in a.cves if c.cve_id}))
    return out


def _adv_alerted(a, key: str) -> set:
    """Asset ids already alerted for this advisory since it last stopped affecting anything."""
    from sqlalchemy import select
    from sqlalchemy.orm import object_session
    q = (select(WfEvent.name, WfEvent.payload).where(WfEvent.tenant_id == a.tenant_id, WfEvent.dedupe_key == key,
                                                     WfEvent.name.in_(ADV_EVENTS)).order_by(WfEvent.id))
    told: set = set()
    for name, payload in object_session(a).connection().execute(q):
        if name == "advisory.assets_cleared":
            told = set()
        else:
            told |= set((payload or {}).get("asset_ids") or [])
    return told


ADV_EVENTS = ("advisory.assets_affected", "advisory.assets_cleared")


def _adv_update(a):
    """Alert when an advisory starts affecting endpoints, AND again whenever more endpoints are
    affected later (only the new ones are listed as new). When it no longer affects any endpoint,
    send 'cleared'; if it comes back after that, every endpoint counts as new again."""
    key = f"advisory:{a.id}"
    ch, old, new = _changed(a, "asset_affected_count")
    if ch and (old or 0) > 0 and not new:
        return [("advisory.assets_cleared", {**_adv_payload(a), "previous_count": old}, key)]
    if not (a.asset_affected_count or 0):
        return []
    hits = _adv_hits(a)
    told = _adv_alerted(a, key)
    fresh = {aid for _, aid, _ in hits} - told
    if not fresh:
        return []
    return [("advisory.assets_affected", {**_adv_payload(a), **_adv_matches(a, hits),
                                          **_adv_matches(a, hits, fresh, "new_"), "first_alert": not told}, key)]


def _vuln_exception_update(v):
    ch, old, new = _changed(v, "exception_status")
    if not ch or new in (None, "none"):
        return []
    p = {**_vuln_payload(v), "exception_status": new, "old_exception_status": old,
         "exception_expires_at": v.exception_expires_at, "exception_justification": v.exception_justification}
    return [(f"vulnerability.exception_{new}", p), ("vulnerability.exception_changed", p)]


def _retest_insert(r):
    p = {"retest_id": r.id, "vulnerability_id": r.vulnerability_id, "result": r.result, "tester_id": r.tester_id,
         "findings": (r.findings or "")[:1000]}
    out = [("vulnerability.retest_recorded", p)]
    if r.result == "pass":
        out.append(("vulnerability.retest_passed", p))
    elif r.result in ("fail", "partial"):
        out.append(("vulnerability.retest_failed", p))
    return out


def _cis_run_update(r):
    ch, old, new = _changed(r, "status")
    if not ch or old not in ("running", "pending", None) or new not in ("failed", "error"):
        return []
    p = {"plugin_run_id": r.id, "plugin_id": r.plugin_id, "asset_id": r.asset_id, "status": new,
         "result_summary": (r.result_summary or "")[:500] if isinstance(r.result_summary, str) else r.result_summary,
         "error_message": (r.error_message or "")[:500], "triggered_by": r.triggered_by}
    return [("cis.check_failed" if new == "failed" else "cis.check_error", p)]


def _agent_payload(a) -> dict:
    return {"agent_id": a.id, "status": a.status, "kind": a.kind, "asset_id": a.asset_id,
            "last_heartbeat_at": a.last_heartbeat_at, "revoke_reason": a.revoke_reason}


def _agent_update(a):
    ch, old, new = _changed(a, "status")
    if not ch:
        return []
    if new == "active" and old == "pending":
        return [("agent.enrolled", _agent_payload(a))]
    if new == "revoked":
        return [("agent.revoked", _agent_payload(a))]
    return []


def _snapshot_band(connection, s):
    from sqlalchemy import text
    try:
        row = connection.execute(text(
            "SELECT band FROM grc_asset_risk_snapshots WHERE tenant_id=:t AND asset_id=:a AND snapshot_date < :d "
            "ORDER BY snapshot_date DESC LIMIT 1"), {"t": s.tenant_id, "a": s.asset_id, "d": s.snapshot_date}).first()
        return row[0] if row else None
    except Exception:  # noqa: BLE001
        return None


_BAND_RANK = {"unknown": -1, "contained": 0, "watch": 1, "elevated": 2, "severe": 3}


def _band_event(s, old_band):
    if not s.band or old_band == s.band or old_band is None:
        return []
    p = {"asset_id": s.asset_id, "band": s.band, "old_band": old_band, "score": s.score,
         "dim_vuln": s.dim_vuln, "dim_cis": s.dim_cis}
    out = [("posture.band_changed", p)]
    if _BAND_RANK.get(s.band, -1) > _BAND_RANK.get(old_band, -1):
        out.append(("posture.band_worsened", p))
    return out


def _sync_history_update(h):
    ch, old, new = _changed(h, "status")
    if not ch or old != "running":
        return []
    p = {"sync_id": h.id, "connection_id": h.connection_id, "status": new, "sync_type": h.sync_type,
         "assets_new": h.assets_new, "vulns_new": h.vulns_new, "vulns_closed": h.vulns_closed,
         "errors_count": h.errors_count}
    return [("integration.sync_failed" if new == "failed" else "integration.sync_completed", p)]


def _cloud_update(c):
    ch, _, _ = _changed(c, "last_sync_at")
    if not ch or c.last_sync_status != "error":
        return []
    return [("cloud.sync_failed", {"cloud_connector_id": c.id, "name": getattr(c, "name", None),
                                   "error": (c.last_sync_error or "")[:500]})]


def _report_update(r):
    ch, _, _ = _changed(r, "last_run_at")
    if not ch:
        return []
    p = {"schedule_id": r.id, "name": r.name, "status": r.last_status, "error": (r.last_error or "")[:500],
         "recipients": r.recipients}
    return [("report.delivered" if r.last_status == "sent" else "report.delivery_failed", p)]


def _comm_insert(c):
    if c.sent_or_received != "Received":
        return []
    return [("ticket.customer_replied", {"ticket_id": c.reference_ticket_id, "sender": c.sender,
                                         "communication_id": c.id})]


def _ticket_itil_update(t):
    out = []
    ch, _, new = _changed(t, "known_error")
    if ch and new:
        out.append(("problem.known_error", _ticket_payload(t)))
    ch, old, new = _changed(t, "approval_state")
    if ch and t.process == "change":
        p = {**_ticket_payload(t), "approval_state": new, "old_approval_state": old,
             "change_type": getattr(t, "change_type", None), "change_risk": getattr(t, "change_risk", None)}
        out.append(("change.state_changed", p))
        if new in ("pending_approval", "approved", "rejected", "closed"):
            out.append((f"change.{new}", p))
    return out


def _drun_payload(r) -> dict:
    return {"discovery_run_id": r.id, "campaign_id": getattr(r, "campaign_id", None), "status": r.status,
            "hosts_seen": r.hosts_seen, "observations": r.observations, "assets_new": r.assets_new,
            "assets_updated": r.assets_updated, "error": (r.error or "")[:500]}


def _drun_update(r):
    ch, _, new = _changed(r, "status")
    if not ch:
        return []
    if new == "succeeded":
        return [("discovery.run_completed", _drun_payload(r))]
    if new == "failed":
        return [("discovery.run_failed", _drun_payload(r))]
    return []


def _exploit_insert(x):
    if x.status == "executed" and x.confirmed:
        return [("pentest.exploit_confirmed", {
            "exploit_result_id": x.id, "asset_id": x.asset_id, "pentest_run_id": x.run_id, "cve_id": x.cve_id,
            "severity": x.severity, "tool": x.tool, "access_proven": bool(x.access_proven),
            "exploit_class": x.exploit_class, "outcome": (x.outcome or "")[:500] if isinstance(x.outcome, str) else None})]
    return []


def _prf_payload(f) -> dict:
    return {"pentest_run_id": f.run_id, "asset_id": f.asset_id, "vulnerability_id": f.vulnerability_id,
            "severity": f.severity, "cve_id": f.cve_id, "title": f.title, "cvss": f.cvss,
            "exploit_status": f.exploit_status, "assigned_tool": f.assigned_tool}


def _prf_insert(f):
    return [("pentest.finding_exploitable", _prf_payload(f))] if f.exploitable else []


def _prf_update(f):
    ch, _, new = _changed(f, "exploitable")
    return [("pentest.finding_exploitable", _prf_payload(f))] if ch and new else []


def _listen(model, on_insert=None, on_update=None) -> None:
    def make(builder):
        def handler(mapper, connection, target):
            try:
                rows = [_row(n, getattr(target, "tenant_id", None), p, *k) for n, p, *k in builder(target)]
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
    from grc.models import (
        AssetRiskSnapshot, CloudConnector, CompliancePluginRun, ComplianceAgent, DiscoveryObservation, DiscoveryRun,
        HDCommunication, HDTicket, ITAsset, PentestExploitResult, PentestRun, PentestRunFinding, PentestScanJob,
        SyncHistory, Vulnerability, VulnerabilityRetest,
    )
    from grc.modules.advisories.models import Advisory
    from grc.modules.report_scheduler.models import ScheduledReport

    _listen(Vulnerability, _vuln_insert, lambda v: _vuln_update(v) + _vuln_exception_update(v))
    _listen(VulnerabilityRetest, _retest_insert, None)
    _listen(ITAsset, _asset_insert, _asset_update)
    _listen(HDTicket, _ticket_insert, lambda t: _ticket_update(t) + _ticket_itil_update(t))
    _listen(HDCommunication, _comm_insert, None)
    _listen(DiscoveryObservation, _obs_insert, _obs_update)
    _listen(DiscoveryRun, None, _drun_update)
    _listen(PentestRun, None, _prun_update)
    _listen(PentestScanJob, None, _job_update)
    _listen(PentestExploitResult, _exploit_insert, None)
    _listen(PentestRunFinding, _prf_insert, _prf_update)
    _listen(Advisory, _adv_insert, _adv_update)
    _listen(CompliancePluginRun, None, _cis_run_update)
    _listen(ComplianceAgent, None, _agent_update)
    _listen(SyncHistory, None, _sync_history_update)
    _listen(CloudConnector, None, _cloud_update)
    _listen(ScheduledReport, None, _report_update)

    # risk band needs the previous day's row, so it reads through the flush connection
    def band_insert(mapper, connection, s):
        _write(connection, [_row(n, s.tenant_id, p) for n, p in _band_event(s, _snapshot_band(connection, s))])

    def band_update(mapper, connection, s):
        ch, old, _ = _changed(s, "band")
        if ch:
            _write(connection, [_row(n, s.tenant_id, p) for n, p in _band_event(s, old)])

    event.listen(AssetRiskSnapshot, "after_insert", band_insert)
    event.listen(AssetRiskSnapshot, "after_update", band_update)
