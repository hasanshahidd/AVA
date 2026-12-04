"""Run database health checks for saved database logins and keep the results.

Settings per connection live in IntegrationConnection.provider_config["db_health"]:
  {"enabled": bool, "schedule": cron, "thresholds": {check_key: {"warn": n, "crit": n}}}
Nothing is ever changed on the target: sessions are read-only and remediation is advice only.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from .engine import clean_settings, config_changes

import importlib

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": True, "schedule": "0 * * * *", "thresholds": {}}
RETENTION_DAYS = 30
_RANK = {"ok": 0, "n_a": 0, "error": 1, "warn": 2, "crit": 3}


# integration_type -> engine module (see engine.py for the contract)
ENGINES = {itype: importlib.import_module(f"{__package__}.{mod}") for itype, mod in {
    "postgres_sql": "postgres_checks", "mssql_sql": "mssql_checks", "mysql_sql": "mysql_checks",
    "oracle_sql": "oracle_checks", "mongodb_db": "mongodb_checks", "redis_db": "redis_checks",
    "snmp_v2c": "snmp_checks", "endpoint_check": "endpoint_checks", "proxysql_db": "proxysql_checks",
    "k8s_api": "k8s_checks", "linux_ssh": "os_checks", "windows_winrm": "os_checks",
}.items()}
# Every saved login type listed on the health page.
DB_ITYPES = tuple(ENGINES)
# Credential key that names the target host, per engine (asset matching).
_HOST_KEY = {"postgres_sql": "postgres_host", "mssql_sql": "mssql_host", "mysql_sql": "mysql_host",
             "oracle_sql": "oracle_host", "mongodb_db": "mongodb_host", "redis_db": "redis_host",
             "snmp_v2c": "snmp_host", "endpoint_check": "endpoint_host", "proxysql_db": "proxysql_host",
             "k8s_api": "k8s_server", "linux_ssh": "ssh_host", "windows_winrm": "winrm_endpoint"}


# Host / cluster logins already existed for inventory and CIS scans: health polling is opt-in for them,
# so adding this module never starts contacting every saved host on its own.
_OPT_IN = ("linux_ssh", "windows_winrm", "k8s_api")


def settings(conn) -> Dict[str, Any]:
    # An agent-backed login (category "collector") holds no credentials on the server: its agent keeps the
    # DB login on the host, so server-side polling can only fail ("host and username are required"). Opt-in.
    auto = conn.integration_type not in _OPT_IN and getattr(conn, "category", None) != "collector"
    base = {**DEFAULTS, "enabled": auto}
    return {**base, **((conn.provider_config or {}).get("db_health") or {})}


def validate_settings(itype: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Return clean settings or raise ValueError. Only known checks and numeric warn/crit (warn <= crit)."""
    from grc.modules.connectors.schedule import valid
    out: Dict[str, Any] = {}
    if "enabled" in body:
        out["enabled"] = bool(body["enabled"])
    if "schedule" in body:
        if not valid(str(body["schedule"])):
            raise ValueError("schedule must be a 5-field cron expression, e.g. '0 * * * *'")
        out["schedule"] = str(body["schedule"])
    if "actions_enabled" in body:
        out["actions_enabled"] = bool(body["actions_enabled"])
    if "calculated" in body:
        from .ops import validate_calculated
        out["calculated"] = validate_calculated(body["calculated"], ENGINES[itype].CHECKS)
    if "notify" in body:
        from .alerts import validate
        out["notify"] = validate(body["notify"])
    if "perf_alerts" in body:
        from .perfalerts import validate as validate_perf
        out["perf_alerts"] = validate_perf(body["perf_alerts"])
    if "thresholds" in body:
        catalogue = ENGINES[itype].CHECKS
        clean: Dict[str, Dict[str, float]] = {}
        for key, th in (body["thresholds"] or {}).items():
            if key not in catalogue:
                raise ValueError(f"unknown check '{key}'")
            allowed = set(catalogue[key][3])
            if not allowed:
                raise ValueError(f"check '{key}' has no thresholds")
            if not isinstance(th, dict) or set(th) - allowed:
                raise ValueError(f"check '{key}' accepts only {sorted(allowed)}")
            vals = {k: float(v) for k, v in th.items()}
            if any(v < 0 or not math.isfinite(v) for v in vals.values()):
                raise ValueError(f"check '{key}': thresholds must be finite numbers >= 0")
            merged, d = {**catalogue[key][3], **vals}, catalogue[key][3]
            if "warn" in merged and "crit" in merged:
                low_is_bad = d.get("warn", 0) > d.get("crit", 0)        # e.g. days until TLS expiry
                if (merged["warn"] < merged["crit"]) if low_is_bad else (merged["warn"] > merged["crit"]):
                    raise ValueError(f"check '{key}': warn must be {'>=' if low_is_bad else '<='} crit")
            clean[key] = vals
        out["thresholds"] = clean
    return out


def _asset_for(db: Session, tenant_id: int, host: Optional[str]):
    from grc.models import ITAsset
    if not host:
        return None
    return (db.query(ITAsset)
            .filter(ITAsset.tenant_id == tenant_id)
            .filter((ITAsset.host_name == host) | (ITAsset.ip_address == host) | (ITAsset.fqdn == host))
            .order_by(ITAsset.id).first())


def run_connection(db: Session, conn, trigger: str = "schedule"):
    """Run every check for one saved login and store the run. Never raises for target-side failures."""
    from grc.models import DbHealthRun
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    if conn.integration_type not in ENGINES:
        raise ValueError(f"health checks for {conn.integration_type} are not available yet")
    mod = ENGINES[conn.integration_type]
    prev = last_run(db, conn.id)
    run = DbHealthRun(tenant_id=conn.tenant_id, connection_id=conn.id, engine=conn.integration_type,
                      status="error", results=[], summary={}, trigger=trigger, started_at=datetime.utcnow())
    snap_run = _snapshot_run(db, conn.id)
    try:
        creds = resolve_credentials_for_connection(conn)
        host = target_host(conn, creds)
        asset = _asset_for(db, conn.tenant_id, host)
        run.asset_id = asset.id if asset else None
        guard(conn, creds)
        target = mod.connect(creds)
        try:
            results = mod.run_checks(target, settings(conn).get("thresholds"))
            if hasattr(mod, "settings"):
                try:
                    snap = clean_settings(mod.settings(target))
                except Exception:  # noqa: BLE001 - change tracking is best effort
                    snap = None
                results.append(config_changes(snap, _snapshot(snap_run)))
            if hasattr(mod, "schema"):
                try:   # DBA Dash: tables / columns / indexes / routines / permissions that changed
                    sch = {str(k): str(v) for k, v in mod.schema(target).items()}
                except Exception:  # noqa: BLE001 - best effort, like settings
                    sch = None
                results.append(config_changes(sch, _snapshot(snap_run, "schema_changes"), "schema_changes",
                                              "Schema / object changes since last check"))
            from .ops import calculated_rows         # user-defined calculated metrics (Cicada)
            results += calculated_rows(results, settings(conn).get("calculated"))
            run.results = results
            from .perf import after_run              # one perf sample on the open session; never fails the run
            after_run(db, conn, target)
        finally:
            target.close()
        counts: Dict[str, int] = {}
        for r in run.results:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        run.summary = counts
        run.status = max((r["status"] for r in run.results), key=lambda s: _RANK[s], default="ok")
        if run.status == "n_a":
            run.status = "ok"
        graded = [r for r in run.results if r.get("thresholds")]
        if graded and all(r["status"] == "n_a" for r in graded) and run.status == "ok":
            # Nothing could actually be evaluated (lost grants?): not "healthy".
            run.status = "warn"
            run.summary = {**counts, "note": "no graded check could be evaluated: check the monitoring login's grants"}
    except Exception as exc:  # noqa: BLE001 - unreachable DB / bad login is a result, not a crash
        msg = str(exc).strip()
        if msg.startswith("standby:"):
            # Mounted physical standby (Oracle ORA-01033): reachable but not openable without SYSDBA.
            run.status, run.summary = "ok", {"n_a": 1}
            run.results = [{"key": "availability", "label": "Instance up", "unit": "", "thresholds": {},
                            "status": "n_a", "value": None, "detail": {"note": msg[len("standby:"):].strip()[:300]}}]
        else:
            run.status, run.error = "crit", f"could not connect: {msg[:300]}"
    run.finished_at = datetime.utcnow()
    if snap_run is not None and any("_snapshot" in (r.get("detail") or {}) for r in run.results or []):
        # Only the newest run keeps the (possibly large) settings / schema snapshot.
        snap_run.results = [_strip(r) for r in snap_run.results or []]
    db.add(run)
    db.commit()
    try:   # time series + per-query deltas (PMM / PerformanceMonitor history)
        from .metrics import record_run
        record_run(db, run)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("db health metrics failed for connection %s", conn.id)
    try:
        from .findings import sync
        sync(db, conn, run)
    except Exception:  # noqa: BLE001 - findings never fail the run that was already stored
        db.rollback()
        logger.exception("db health findings sync failed for connection %s", conn.id)
    if (prev.status if prev else None) != run.status:
        try:   # Workflows: e.g. "health became critical -> open a Help Desk ticket"
            from grc.modules.workflows.hooks import emit
            emit(db, conn.tenant_id, "health.status_changed", {
                "connection_id": conn.id, "connection_name": conn.connection_name, "engine": conn.integration_type,
                "host": conn.console_url, "asset_id": run.asset_id, "old_status": prev.status if prev else None,
                "new_status": run.status, "run_id": run.id,
                "problems": [r["label"] for r in run.results or [] if r.get("status") in ("crit", "warn")]})
            db.commit()
        except Exception:  # noqa: BLE001 - automation never fails the run
            db.rollback()
            logger.exception("db health workflow event failed for connection %s", conn.id)
    try:
        from .alerts import notify_if_worse
        notify_if_worse(db, conn, run, prev, settings(conn).get("notify"))
    except Exception:  # noqa: BLE001 - alerting never fails the run
        logger.exception("db health alert failed for connection %s", conn.id)
    return run


def target_host(conn, creds: Dict[str, Any]) -> Optional[str]:
    host = creds.get(_HOST_KEY[conn.integration_type]) or conn.console_url
    if host and "://" in str(host):                       # WinRM endpoint / Kubernetes API URL -> host name
        from urllib.parse import urlparse
        host = urlparse(str(host)).hostname
    return host


_LOOPBACK_OK = ("postgres_sql", "mssql_sql", "mysql_sql", "oracle_sql")


def guard(conn, creds: Dict[str, Any]) -> None:
    """SSRF guard before any engine connects: never CAIVA's own host (loopback) or cloud metadata.
    ponytail: name is resolved again by the driver (rebinding window); pin IPs per driver if that matters."""
    from .netguard import Unresolvable, check_host
    host = target_host(conn, creds)
    if not host:
        return
    try:   # a password-protected SQL server on the CAIVA host itself is a normal setup; Redis & co. are not
        check_host(str(host), allow_private=True, allow_loopback=conn.integration_type in _LOOPBACK_OK)
    except Unresolvable:
        pass                                   # the driver reports "could not connect" itself


def _strip(row: Dict[str, Any]) -> Dict[str, Any]:
    det = row.get("detail")
    if isinstance(det, dict) and "_snapshot" in det:
        return {**row, "detail": {k: v for k, v in det.items() if k != "_snapshot"}}
    return row


def _snapshot_run(db: Session, connection_id: int):
    """Newest run still holding a snapshot (an error run in between keeps the baseline)."""
    from grc.models import DbHealthRun
    for r in (db.query(DbHealthRun).filter(DbHealthRun.connection_id == connection_id)
              .order_by(DbHealthRun.id.desc()).limit(20)):
        if any("_snapshot" in (x.get("detail") or {}) for x in r.results or []):
            return r
    return None


def _snapshot(run, key: str = "config_changes") -> Optional[Dict[str, str]]:
    """Snapshot stored on a run's config_changes / schema_changes row (None when absent)."""
    for r in (run.results if run else None) or []:
        if r.get("key") == key:
            return (r.get("detail") or {}).get("_snapshot")
    return None


def last_run(db: Session, connection_id: int):
    from grc.models import DbHealthRun
    return (db.query(DbHealthRun).filter(DbHealthRun.connection_id == connection_id)
            .order_by(DbHealthRun.id.desc()).first())


def run_due(db: Session, tenant_id: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """Scheduler tick: run every enabled, supported login whose cron is due; prune old runs."""
    from grc.models import DbHealthRun, IntegrationConnection
    from grc.modules.connectors.schedule import is_due
    now = now or datetime.utcnow()
    out = {"ran": 0, "failed": 0}
    conns = db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tenant_id,
        IntegrationConnection.integration_type.in_(tuple(ENGINES)),
        IntegrationConnection.is_active.is_(True)).all()
    for c in conns:
        s = settings(c)
        prev = last_run(db, c.id)
        if not s["enabled"] or not is_due(s["schedule"], prev.started_at if prev else None, now):
            continue
        try:
            run_connection(db, c)
            out["ran"] += 1
        except Exception:  # noqa: BLE001
            db.rollback()
            out["failed"] += 1
            logger.exception("db health run failed for connection %s", c.id)
    db.query(DbHealthRun).filter(DbHealthRun.tenant_id == tenant_id,
                                 DbHealthRun.started_at < now - timedelta(days=RETENTION_DAYS)).delete()
    from .metrics import prune
    prune(db, tenant_id, days=RETENTION_DAYS)
    db.commit()
    return out


def serialise(run, with_results: bool = True) -> Dict[str, Any]:
    d = {"id": run.id, "connection_id": run.connection_id, "asset_id": run.asset_id, "engine": run.engine,
         "status": run.status, "summary": run.summary or {}, "error": run.error, "trigger": run.trigger,
         "started_at": run.started_at.isoformat() + "Z" if run.started_at else None,
         "finished_at": run.finished_at.isoformat() + "Z" if run.finished_at else None}
    if with_results:
        d["results"] = [_strip(r) for r in run.results or []]
    return d


def connection_rows(db: Session, tenant_ids: List[int]) -> List[Dict[str, Any]]:
    """Every saved database login with its settings and latest run (no results body). A deleted / revoked login
    (is_active false) is not monitored any more, so it is not listed."""
    from grc.models import IntegrationConnection
    from .alerts import public
    conns = db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id.in_(tenant_ids), IntegrationConnection.is_active.is_(True),
        IntegrationConnection.integration_type.in_(DB_ITYPES)).order_by(IntegrationConnection.id).all()
    rows = []
    for c in conns:
        prev = last_run(db, c.id)
        s = settings(c)
        if not s.get("enabled") and prev is not None and (prev.error or "").startswith("could not connect"):
            prev = None   # a paused login's old failed connect is not "offline" now (same rule as the fleet)
        rows.append({"id": c.id, "name": c.connection_name, "engine": c.integration_type, "host": c.console_url,
                     "active": bool(c.is_active), "supported": c.integration_type in ENGINES,
                     "settings": public(s), "last_run": serialise(prev, with_results=False) if prev else None})
    return rows


def trend(db: Session, connection_id: int, days: int) -> Dict[str, Any]:
    """Per-check value/status series from stored runs (oldest first) for sparklines.
    ponytail: derived from runs (30-day retention); add a metrics table if longer history is needed."""
    from grc.models import DbHealthRun
    since = datetime.utcnow() - timedelta(days=days)
    runs = (db.query(DbHealthRun).filter(DbHealthRun.connection_id == connection_id, DbHealthRun.started_at >= since)
            .order_by(DbHealthRun.started_at).all())
    checks: Dict[str, List[Dict[str, Any]]] = {}
    for r in runs:
        t = r.started_at.isoformat() + "Z"
        for c in r.results or []:
            checks.setdefault(c["key"], []).append({"t": t, "value": c.get("value"), "status": c.get("status")})
    return {"days": days, "runs": [{"t": r.started_at.isoformat() + "Z", "status": r.status} for r in runs], "checks": checks}


def for_asset(db: Session, tenant_ids: List[int], asset_id: int) -> List[Dict[str, Any]]:
    """Latest run (with results) of every database login whose latest run is linked to this asset."""
    from grc.models import DbHealthRun, IntegrationConnection
    out = []
    conn_ids = [i for (i,) in db.query(DbHealthRun.connection_id).filter(
        DbHealthRun.asset_id == asset_id, DbHealthRun.tenant_id.in_(tenant_ids)).distinct().all()]
    for cid in conn_ids:
        r = last_run(db, cid)
        c = db.get(IntegrationConnection, cid)
        if not (r and c and r.asset_id == asset_id and c.is_active):
            continue                                  # deleted / revoked login: not on the asset page
        if not settings(c).get("enabled") and (r.error or "").startswith("could not connect"):
            continue                                  # paused login: its old failed connect is not a live alarm
        out.append({"connection": {"id": c.id, "name": c.connection_name, "engine": c.integration_type},
                    "run": serialise(r)})
    return out


def _map_issue(r) -> Optional[str]:
    """One line for the inventory network map: why this device is not green (connect error, else the worst failing check)."""
    if r is None:
        return None
    if r.error:
        return "Unreachable" if r.error.startswith("could not connect") else r.error[:120]
    bad = [x for x in (r.results or []) if x.get("status") in ("warn", "crit")]
    if not bad:
        return None
    w = max(bad, key=lambda x: _RANK[x["status"]])
    v = w.get("value")
    return f"{w.get('label')}: {v} {w.get('unit') or ''}".strip() if v is not None else w.get("label")
