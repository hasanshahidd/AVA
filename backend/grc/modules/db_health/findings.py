"""Database health -> vulnerability findings (same lifecycle as software_inventory.cve_match).

* A check that is `crit` in this run AND the previous run of the same login opens (or re-opens)
  one finding: source "db_health", vuln_id "DBH-<connection>-<check>", linked to the run's asset.
  One bad sample never creates noise. A connect failure counts as the "availability" check.
* The finding resolves itself when that check is back to ok / n_a. warn keeps it open (still
  unhealthy); error (could not evaluate) changes nothing. accepted / false_positive stay as set.
* Touched assets are re-scored (debounced), so database health feeds the unified risk score through
  the posture factor, like every other open finding.
Runs without a linked asset create no findings: a finding must point at an asset.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SOURCE = "db_health"
_KIND = {"snmp_v2c": "Device", "endpoint_check": "Endpoint", "k8s_api": "Kubernetes", "linux_ssh": "Host", "windows_winrm": "Host"}
CONNECT = "availability"

# check -> (severity when persistently critical, advice). Advice only: CAIVA never changes the target.
RULES: Dict[str, tuple] = {
    # shared by every engine
    "availability":     ("high", "Restore availability: check the service or device, host, network path and the monitoring login."),
    "version_support":  ("high", "Upgrade to a version that still receives security fixes from the vendor."),
    "connections":      ("high", "Add connection pooling, find connection leaks in the application, or raise the connection limit with memory in mind."),
    "blocking":         ("medium", "Find the blocking session (listed in the detail), fix the long transaction or lock order; terminate it only under change control."),
    "long_running":     ("medium", "Close idle or forgotten transactions in the application and set statement / idle-transaction timeouts."),
    "replication_lag":  ("high", "Check replica I/O, network and long queries on the replica; a failover now would lose recent data."),
    "top_queries":      ("low", "Open the query plan for the listed statements, add or fix indexes, or cache results."),
    "deadlocks":        ("medium", "Open the deadlock detail: make the listed transactions take locks in the same order, keep them short, and add indexes so fewer rows are locked."),
    # PostgreSQL
    "wraparound":       ("critical", "Run VACUUM (FREEZE) on the oldest database now and check autovacuum is not blocked; Postgres stops writes at the limit."),
    "dead_tuples":      ("low", "Tune autovacuum for the listed tables (scale factor / cost limit) or schedule VACUUM."),
    "wal_archiving":    ("high", "Fix archive_command (permissions, space, destination); until then point-in-time recovery is not possible."),
    "cache_hit":        ("low", "Most reads come from disk: raise shared_buffers if memory allows, or fix queries that scan large tables."),
    "temp_files":       ("low", "Queries spill sorts and hashes to disk: raise work_mem for the affected role or fix the queries."),
    "invalid_indexes":  ("medium", "Rebuild the listed indexes (REINDEX INDEX CONCURRENTLY) - a failed concurrent build leaves them unused."),
    # SQL Server
    "backup_full":      ("high", "Run the full backup job for the listed databases and fix whatever made it fail; no recent backup means data loss on failure."),
    "backup_log":       ("high", "Restore regular transaction log backups for FULL-recovery databases, or the log keeps growing and point-in-time restore is lost."),
    "failed_jobs":      ("medium", "Open the job history for the listed jobs and fix the failing step."),
    "database_states":  ("critical", "A database is not ONLINE or has suspect pages: check the error log, run DBCC CHECKDB and restore from backup if needed."),
    "log_space":        ("high", "Fix what holds the log (log_reuse_wait in the detail): log backups, a long transaction or replication."),
    "disk_space":       ("high", "Free or add disk space on the listed volumes before data or log files can no longer grow."),
    # MySQL
    "buffer_pool_miss": ("low", "Raise innodb_buffer_pool_size if memory allows, or fix queries that read large tables."),
    # Oracle
    "fra_usage":        ("high", "Delete obsolete backups / archived logs with RMAN or grow db_recovery_file_dest_size before archiving stops (ORA-00257)."),
    "archive_dest":     ("high", "Fix the failing archive destination (space, permissions, standby network)."),
    "tablespace_usage": ("high", "Add a datafile or raise MAXSIZE for the listed tablespaces."),
    "temp_usage":       ("medium", "Find the session using TEMP (listed) and fix its sort / hash, or add tempfile space."),
    "invalid_objects":  ("low", "Recompile the listed objects (utlrp.sql) after checking why they became invalid."),
    "session_limits":   ("high", "Sessions or processes are near the limit: find leaks in the connection pool or raise the parameter."),
    # MongoDB
    "cache_usage":      ("medium", "The WiredTiger cache is full: add memory, or fix queries without a suitable index."),
    # Redis
    "memory":           ("high", "Memory is nearly full (Redis: near maxmemory; host: RAM): add memory, set key expiry / eviction, or find the process using it."),
    "clients":          ("high", "Client connections are near maxclients: find connection leaks or raise maxclients."),
    "evictions":        ("medium", "Keys are being evicted: add memory or reduce the data set so cached data is not lost."),
    "rejected_connections": ("high", "Connections are being rejected: raise maxclients or fix client connection leaks."),
    "replication":      ("high", "The replica lost its link to the primary: check network and primary health."),
    "persistence":      ("high", "Saving to disk failed (RDB / AOF): check disk space and permissions, or data is lost on restart."),
    "hit_ratio":        ("low", "Most lookups miss: review key expiry and what the application caches."),
    "slowlog":          ("low", "Review the slow commands (names listed): avoid KEYS / large range reads on big keys."),
    # SNMP network devices
    "interfaces_down":  ("medium", "Check cabling, the peer port and recent changes for the listed enabled-but-down interfaces."),
    "interface_errors": ("low", "Check duplex/speed mismatch, cabling and optics on the listed interfaces."),
    # Advisors / SQL Server extras / ProxySQL
    "advisors":         ("high", "Fix the failed security / configuration rules listed in the detail (each has its own fix)."),
    "backup_chain":     ("high", "Take a full backup of the listed databases and keep log backups going; without a complete chain the database cannot be restored."),
    "job_timeline":     ("medium", "Open the failed Agent job runs listed and fix the failing step."),
    "query_store":      ("low", "Compare the regressed queries' plans (Query Store) and force the previous good plan or fix indexes / statistics."),
    "backends":         ("high", "Bring the listed MySQL backends back ONLINE in ProxySQL (check the server and the monitor user)."),
    "connection_pool":  ("medium", "A backend answers slowly or with connection errors: check that server's load and network."),
    # Hosts (OS / SNMP host resources)
    "cpu":              ("medium", "CPU is saturated: find the busiest processes / queries and add capacity if it is steady load."),
    "cpu_load":         ("medium", "CPU is saturated: find the busiest processes and add capacity if it is steady load."),
    "disk":             ("high", "A volume is nearly full: free space or grow it before databases or logs can no longer write."),
    "storage":          ("high", "A volume or RAM is nearly full: free space or add capacity."),
    "load":             ("medium", "Load is higher than the CPU cores can serve: check runaway processes and I/O waits."),
    "services":         ("medium", "Start the listed automatic services that are stopped / failed and check why they stopped."),
    "agent_metrics":    ("medium", "The monitoring agent reports a full disk, low memory or high load: see the detail."),
    # Kubernetes
    "nodes_not_ready":  ("high", "Investigate the NotReady nodes (kubelet, network, resources) and drain them if needed."),
    "pods_not_ready":   ("medium", "Check events and logs of the listed pods (failing probes, pending scheduling)."),
    "restarts":         ("medium", "The listed containers restart often: read their previous logs and fix the crash."),
    "crashloop":        ("high", "Fix the listed CrashLoopBackOff / image pull errors (bad image, config, missing secret)."),
    "deployments_unavailable": ("medium", "The listed deployments have unavailable replicas: check rollout status and pod events."),
    "pvc_pending":      ("medium", "Persistent volume claims are not bound: check the storage class and capacity."),
    "node_pressure":    ("high", "Nodes report memory / disk / PID pressure: free resources or add nodes before pods are evicted."),
    # Endpoints
    "reachable":        ("high", "The service does not answer: check the service, firewall and DNS."),
    "response_time":    ("medium", "The service answers slowly: check server load and its dependencies."),
    "tls_expiry":       ("high", "Renew the TLS certificate before it expires (or fix the chain if verification failed)."),
}


def _crit(run, key: str) -> Optional[bool]:
    """True/False if this run evaluated the check, None if it could not (error or not present)."""
    if run is None:
        return None
    if run.error:                                   # could not connect: only availability is known
        return True if key == CONNECT else None
    for r in run.results or []:
        if r.get("key") == key:
            if r.get("status") == "error":
                return None
            return r.get("status") == "crit"
    return None


def _healthy(run, key: str) -> bool:
    if run.error:
        return False
    # n_a because the login lost a grant means "could not look": never resolve on that.
    return any(r.get("key") == key and r.get("status") in ("ok", "n_a") and not (r.get("detail") or {}).get("denied")
               for r in run.results or [])


def _check(run, key: str) -> Dict[str, Any]:
    return next((r for r in run.results or [] if r.get("key") == key), {})


def sync(db: Session, conn, run) -> Dict[str, int]:
    """Open / refresh / resolve this login's findings from its latest run. Commits."""
    from grc.models import DbHealthRun, Vulnerability, VulnerabilityAssetLink
    from grc.modules.risk_posture.service import TERMINAL_VULN_STATUSES as CLOSED
    stats = {"created": 0, "updated": 0, "resolved": 0}
    if not run.asset_id:
        return stats
    prev = (db.query(DbHealthRun).filter(DbHealthRun.connection_id == run.connection_id, DbHealthRun.id < run.id)
            .order_by(DbHealthRun.id.desc()).first())
    prefix = f"DBH-{conn.id}-"
    existing = {v.vuln_id: v for v in db.query(Vulnerability).filter(
        Vulnerability.tenant_id == run.tenant_id, Vulnerability.source == SOURCE,
        Vulnerability.vuln_id.like(prefix + "%")).all()}
    now = datetime.utcnow()
    # User-defined calculated metrics (calc_*) get findings too, with the user's label.
    rules = {**RULES, **{r["key"]: ("medium", f"Calculated metric '{r.get('label')}' crossed its critical threshold: review the checks it is built from.")
                         for r in (run.results or []) if str(r.get("key", "")).startswith("calc_")}}
    for key, (sev, advice) in rules.items():
        vid = f"{prefix}{key}"[:50]
        v = existing.get(vid)
        if _crit(run, key) and _crit(prev, key):
            c = _check(run, key)
            label = c.get("label") or key.replace("_", " ")
            what = run.error if run.error else (
                f"Value {c.get('value')} {c.get('unit', '')} is past the critical threshold {c.get('thresholds', {})}. "
                + (str((c.get("detail") or {}).get("note") or "")))
            if v is None:
                v = Vulnerability(tenant_id=run.tenant_id, vuln_id=vid, status="open", discovered_at=now, source=SOURCE,
                                  title=f"{_KIND.get(conn.integration_type, 'Database')} health: {label} critical on {conn.connection_name}"[:500], severity=sev)
                db.add(v)
                db.flush()
                db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=run.asset_id, link_source=SOURCE, auto_linked=True))
                stats["created"] += 1
            else:
                if v.status in ("resolved", "remediated", "closed", "verified"):   # came back
                    v.status, v.resolved_at = "open", None
                stats["updated"] += 1
            v.severity = sev
            v.description = (f"{label} has been critical on two consecutive health checks of {conn.connection_name} "
                             f"({conn.console_url}). {what}").strip()
            v.recommendation = advice
            v.affected_component = f"{conn.integration_type}: {label}"[:255]
            v.affected_host = (conn.console_url or "")[:255] or None
            v.last_seen = now
        elif v is not None and (v.status or "open") not in CLOSED and _healthy(run, key):
            v.status, v.resolved_at = "resolved", now
            v.resolution_notes = "Database health check back to normal."
            stats["resolved"] += 1
    db.commit()
    return stats
