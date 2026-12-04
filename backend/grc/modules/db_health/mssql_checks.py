"""Microsoft SQL Server health checks (ideas from PerformanceMonitor / DBA Dash). Read-only DMV, catalog
and msdb queries; needs VIEW SERVER STATE, VIEW ANY DEFINITION and db_datareader on msdb.

Each check is `fn(q, th) -> (status, value, detail)` with q(sql) -> rows (see engine.py).
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from .engine import level as _level, mask, run_catalogue, sql_target
from .postgres_checks import MAX_OBJECTS, _f, advise, capped, rule

Result = Tuple[str, Any, Dict[str, Any]]
GRANT = "grant VIEW SERVER STATE and VIEW ANY DEFINITION, and db_datareader on msdb"

# End of extended support by ProductMajorVersion (https://learn.microsoft.com/lifecycle/products/?terms=sql%20server).
# 17 (SQL Server 2025) is left out until its lifecycle page is checked; it reports "not in table".
EOL = {11: date(2022, 7, 12), 12: date(2024, 7, 9), 13: date(2026, 7, 14), 14: date(2027, 10, 12),
       15: date(2030, 1, 8), 16: date(2033, 1, 11)}

# Idle / background waits that say nothing about workload (subset of the usual Paul Randal list).
BENIGN_WAITS = (
    "BROKER_EVENTHANDLER", "BROKER_RECEIVE_WAITFOR", "BROKER_TASK_STOP", "BROKER_TO_FLUSH", "BROKER_TRANSMITTER",
    "CHECKPOINT_QUEUE", "CHKPT", "CLR_AUTO_EVENT", "CLR_MANUAL_EVENT", "CLR_SEMAPHORE", "DBMIRROR_DBM_EVENT",
    "DBMIRROR_EVENTS_QUEUE", "DBMIRROR_WORKER_QUEUE", "DBMIRRORING_CMD", "DIRTY_PAGE_POLL", "DISPATCHER_QUEUE_SEMAPHORE",
    "EXECSYNC", "FSAGENT", "FT_IFTS_SCHEDULER_IDLE_WAIT", "FT_IFTSHC_MUTEX", "HADR_CLUSAPI_CALL",
    "HADR_FILESTREAM_IOMGR_IOCOMPLETION", "HADR_LOGCAPTURE_WAIT", "HADR_NOTIFICATION_DEQUEUE", "HADR_TIMER_TASK",
    "HADR_WORK_QUEUE", "KSOURCE_WAKEUP", "LAZYWRITER_SLEEP", "LOGMGR_QUEUE", "MEMORY_ALLOCATION_EXT",
    "ONDEMAND_TASK_QUEUE", "PARALLEL_REDO_DRAIN_WORKER", "PARALLEL_REDO_LOG_CACHE", "PARALLEL_REDO_TRAN_LIST",
    "PARALLEL_REDO_WORKER_SYNC", "PARALLEL_REDO_WORKER_WAIT_WORK", "PREEMPTIVE_XE_GETTARGETSTATE",
    "PWAIT_ALL_COMPONENTS_INITIALIZED", "PWAIT_DIRECTLOGCONSUMER_GETNEXT", "QDS_ASYNC_QUEUE",
    "QDS_CLEANUP_STALE_QUERIES_TASK_MAIN_LOOP_SLEEP", "QDS_PERSIST_TASK_MAIN_LOOP_SLEEP", "QDS_SHUTDOWN_QUEUE",
    "REDO_THREAD_PENDING_WORK", "REQUEST_FOR_DEADLOCK_SEARCH", "RESOURCE_QUEUE", "SERVER_IDLE_CHECK",
    "SLEEP_BPOOL_FLUSH", "SLEEP_DBSTARTUP", "SLEEP_DCOMSTARTUP", "SLEEP_MASTERDBREADY", "SLEEP_MASTERMDREADY",
    "SLEEP_MASTERUPGRADED", "SLEEP_MSDBSTARTUP", "SLEEP_SYSTEMTASK", "SLEEP_TASK", "SLEEP_TEMPDBSTARTUP",
    "SNI_HTTP_ACCEPT", "SOS_WORK_DISPATCHER", "SP_SERVER_DIAGNOSTICS_SLEEP", "SQLTRACE_BUFFER_FLUSH",
    "SQLTRACE_INCREMENTAL_FLUSH_SLEEP", "SQLTRACE_WAIT_ENTRIES", "VDI_CLIENT_OTHER", "WAIT_FOR_RESULTS", "WAITFOR",
    "WAITFOR_TASKSHUTDOWN", "WAIT_XTP_RECOVERY", "WAIT_XTP_HOST_WAIT", "WAIT_XTP_OFFLINE_CKPT_NEW_LOG",
    "WAIT_XTP_CKPT_CLOSE", "XE_DISPATCHER_JOIN", "XE_DISPATCHER_WAIT", "XE_TIMER_EVENT", "XE_LIVE_TARGET_TVF",
)


def connect(creds: Dict[str, Any]):
    import pymssql  # type: ignore
    host, user = creds.get("mssql_host"), creds.get("mssql_username")
    if not host or not user:
        raise RuntimeError("MSSQL host and username are required")
    conn = pymssql.connect(server=host, port=str(int(creds.get("mssql_port") or 1433)), user=user,
                           password=creds.get("mssql_password"), database=creds.get("mssql_database") or "master",
                           login_timeout=10, timeout=10, autocommit=True)
    # pymssql has no read-only session flag; never wait long on a lock and always lose a deadlock.
    return sql_target(conn, "SET LOCK_TIMEOUT 5000; SET DEADLOCK_PRIORITY LOW")


def settings(q) -> Dict[str, Any]:
    return {r[0]: r[1] for r in q("SELECT name, CAST(value_in_use AS NVARCHAR(100)) FROM sys.configurations")}


def _hours(v) -> Optional[float]:
    return None if v is None else round(float(v), 1)


def availability(q, th) -> Result:
    up_h, hadr = q("SELECT DATEDIFF(MINUTE, sqlserver_start_time, GETDATE()) / 60.0,"
                   " CAST(SERVERPROPERTY('IsHadrEnabled') AS INT) FROM sys.dm_os_sys_info")[0]
    return "ok", _hours(up_h), {"always_on": bool(hadr)}


def version_support(q, th, today: Optional[date] = None) -> Result:
    ver, edition = q("SELECT CAST(SERVERPROPERTY('ProductVersion') AS VARCHAR(50)),"
                     " CAST(SERVERPROPERTY('Edition') AS VARCHAR(200))")[0]
    major = int(str(ver).split(".")[0])
    eol = EOL.get(major)
    if eol is None:
        return ("crit" if major < min(EOL) else "ok"), major, {"version": ver, "edition": edition,
                                                                "note": "end-of-life date not in CAIVA's table"}
    days = (eol - (today or date.today())).days
    status = "crit" if days < 0 else ("warn" if days <= th["warn_days"] else "ok")
    return status, major, {"version": ver, "edition": edition, "end_of_life": eol.isoformat(), "days_left": days}


def connections(q, th) -> Result:
    """Worker threads vs. max worker threads: running out of workers (THREADPOOL waits) is what stops new
    connections and requests; @@MAX_CONNECTIONS is 32767 and never the real limit."""
    workers, active, mx, sessions = q(
        "SELECT (SELECT SUM(current_workers_count) FROM sys.dm_os_schedulers WHERE status = 'VISIBLE ONLINE'),"
        " (SELECT SUM(active_workers_count) FROM sys.dm_os_schedulers WHERE status = 'VISIBLE ONLINE'),"
        " (SELECT max_workers_count FROM sys.dm_os_sys_info),"
        " (SELECT COUNT(*) FROM sys.dm_exec_sessions WHERE is_user_process = 1)")[0]
    pct = round(100.0 * (workers or 0) / max(mx or 0, 1), 1)
    return _level(pct, th), pct, {"workers": workers, "active_workers": active, "max_workers": mx,
                                  "user_sessions": sessions}


def blocking(q, th) -> Result:
    rows = q("SELECT TOP 20 r.session_id, s.login_name, r.wait_time / 1000, r.blocking_session_id, DB_NAME(r.database_id),"
             " r.wait_type, SUBSTRING(t.text, 1, 1000) FROM sys.dm_exec_requests r"
             " JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id"
             " OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t WHERE r.blocking_session_id > 0 ORDER BY r.wait_time DESC")
    worst = max((r[2] or 0 for r in rows), default=0)
    return (_level(worst, th) if rows else "ok"), len(rows), {"longest_wait_s": worst, "sessions": [
        {"pid": r[0], "user": r[1], "waiting_s": r[2], "blocked_by": [r[3]], "database": r[4], "wait_type": r[5],
         "query": mask(r[6])} for r in rows]}


def long_running(q, th) -> Result:
    """Active requests and sleeping sessions holding an open transaction, older than the warn threshold."""
    rows = q("SELECT TOP 20 s.session_id, s.login_name, s.status,"
             " DATEDIFF(SECOND, COALESCE(r.start_time, s.last_request_start_time), GETDATE()), SUBSTRING(t.text, 1, 1000)"
             " FROM sys.dm_exec_sessions s LEFT JOIN sys.dm_exec_requests r ON r.session_id = s.session_id"
             " LEFT JOIN sys.dm_exec_connections c ON c.session_id = s.session_id AND c.parent_connection_id IS NULL"
             " OUTER APPLY sys.dm_exec_sql_text(COALESCE(r.sql_handle, c.most_recent_sql_handle)) t"
             " WHERE s.is_user_process = 1 AND s.session_id <> @@SPID"
             " AND (r.session_id IS NOT NULL OR s.open_transaction_count > 0)"
             " AND ISNULL(r.wait_type, '') NOT IN ('WAITFOR', 'BROKER_RECEIVE_WAITFOR', 'SP_SERVER_DIAGNOSTICS_SLEEP')"
             f" AND DATEDIFF(SECOND, COALESCE(r.start_time, s.last_request_start_time), GETDATE()) > {int(th['warn'])}"
             " ORDER BY 4 DESC")
    worst = max((r[3] or 0 for r in rows), default=0)
    return (_level(worst, th) if rows else "ok"), len(rows), {"longest_s": worst, "sessions": [
        {"pid": r[0], "user": r[1], "state": r[2], "seconds": r[3], "query": mask(r[4])} for r in rows]}


def top_queries(q, th) -> Result:
    """Slowest cached statements by mean elapsed time, grouped by query_hash (plan cache since last restart)."""
    rows = q("SELECT TOP 10 CONVERT(VARCHAR(20), qs.query_hash, 1), SUM(qs.execution_count),"
             " SUM(qs.total_elapsed_time) / 1000.0, SUM(qs.total_elapsed_time) / 1000.0 / SUM(qs.execution_count),"
             " SUM(qs.total_rows), MIN(LEFT(SUBSTRING(t.text, qs.statement_start_offset / 2 + 1, CASE WHEN qs.statement_end_offset = -1"
             " THEN 1000 ELSE (qs.statement_end_offset - qs.statement_start_offset) / 2 + 1 END), 1000)),"
             " SUM(qs.total_physical_reads)"
             " FROM sys.dm_exec_query_stats qs CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) t"
             " WHERE qs.execution_count > 0 GROUP BY qs.query_hash ORDER BY 4 DESC")
    worst = round(float(rows[0][3]), 1) if rows else 0.0
    return _level(worst, th), worst, {"queries": [
        {"query_id": r[0], "calls": int(r[1]), "total_ms": round(float(r[2]), 1), "mean_ms": round(float(r[3]), 1),
         "rows": int(r[4] or 0), "query": mask(r[5]), **({"reads": _f(r, 6), "io_ms": None} if len(r) > 6 else {})} for r in rows]}


def parse_deadlock(event_xml: str) -> Dict[str, Any]:
    """One system_health xml_deadlock_report event -> the shared deadlock shape (query text masked)."""
    ev = ET.fromstring(event_xml)
    dl = ev.find(".//deadlock")
    if dl is None:
        raise ValueError("no deadlock graph in event")
    victim = dl.find("./victim-list/victimProcess")
    resources: List[Dict[str, Any]] = []
    holds: Dict[str, List[str]] = {}
    waits: Dict[str, List[str]] = {}
    for res in dl.findall("./resource-list/*"):
        name = res.get("objectname") or res.get("objectName") or f"{res.tag} {res.get('id', '')}".strip()
        if res.get("indexname"):
            name += f" ({res.get('indexname')})"
        held_by = [o.get("id") for o in res.findall("./owner-list/owner")]
        waited_by = [w.get("id") for w in res.findall("./waiter-list/waiter")]
        resources.append({"name": name, "mode": res.get("mode"), "held_by": held_by, "waited_by": waited_by})
        for p in held_by:
            holds.setdefault(p, []).append(name)
        for p in waited_by:
            waits.setdefault(p, []).append(name)
    processes = []
    for p in dl.findall("./process-list/process"):
        pid = p.get("id")
        processes.append({"id": pid, "login": p.get("loginname"), "database": p.get("currentdbname") or p.get("currentdb"),
                          "query": mask((p.findtext("inputbuf") or "").strip()),
                          "waits_for": waits.get(pid, []), "holds": holds.get(pid, [])})
    ts = ev.get("timestamp")
    return {"time": datetime.fromisoformat(ts).isoformat() if ts else None,
            "victim": victim.get("id") if victim is not None else None, "processes": processes, "resources": resources}


def deadlocks(q, th, now: Optional[datetime] = None) -> Result:
    """Deadlocks per day over the last 7 days from the always-on system_health Extended Events session."""
    rows = q("SELECT CAST(event_data AS NVARCHAR(MAX)) FROM sys.fn_xe_file_target_read_file('system_health*.xel', NULL, NULL, NULL)"
             " WHERE object_name = 'xml_deadlock_report'")
    since = (now or datetime.now(timezone.utc)) - timedelta(days=7)
    found, bad = [], 0
    for (xml_text,) in rows:
        try:
            d = parse_deadlock(xml_text)
        except (ET.ParseError, ValueError):
            bad += 1
            continue
        if d["time"] is None or datetime.fromisoformat(d["time"]) >= since:
            found.append(d)
    found.sort(key=lambda d: d["time"] or "", reverse=True)
    per_day = round(len(found) / 7, 2)
    note = "system_health keeps a few files only, so older deadlocks may have rolled off"
    if bad:
        note += f"; {bad} event(s) could not be parsed"
    return _level(per_day, th), per_day, {"deadlocks": found[:10], "count_7d": len(found), "note": note}


def _backup_age(q, th, kind: str, where: str, none_note: str) -> Result:
    rows = q("SELECT d.name, DATEDIFF(MINUTE, MAX(b.backup_finish_date), GETDATE()) / 60.0 FROM sys.databases d"
             f" LEFT JOIN msdb.dbo.backupset b ON b.database_name = d.name AND b.type = '{kind}'"
             " WHERE d.database_id > 4 AND d.state_desc = 'ONLINE' AND d.source_database_id IS NULL" + where +
             " GROUP BY d.name")
    if not rows:
        return "ok", 0, {"note": none_note}
    dbs = sorted(({"database": r[0], "hours": _hours(r[1])} for r in rows),
                 key=lambda d: (d["hours"] is not None, -(d["hours"] or 0)))
    worst = float("inf") if dbs[0]["hours"] is None else dbs[0]["hours"]
    return _level(worst, th), dbs[0]["hours"], {
        "databases": dbs[:50], "never": [d["database"] for d in dbs if d["hours"] is None],
        "note": "backups taken on another Always On replica are recorded in that replica's msdb"}


def backup_full(q, th) -> Result:
    return _backup_age(q, th, "D", "", "no online user databases")


def backup_log(q, th) -> Result:
    return _backup_age(q, th, "L", " AND d.recovery_model_desc = 'FULL'", "no FULL-recovery databases")


def failed_jobs(q, th) -> Result:
    rows = q("SELECT TOP 20 j.name, DATETIMEFROMPARTS(h.run_date / 10000, h.run_date / 100 % 100, h.run_date % 100,"
             " h.run_time / 10000, h.run_time / 100 % 100, h.run_time % 100, 0), h.sql_message_id"
             " FROM msdb.dbo.sysjobhistory h JOIN msdb.dbo.sysjobs j ON j.job_id = h.job_id"
             " WHERE h.step_id = 0 AND h.run_status = 0 AND DATETIMEFROMPARTS(h.run_date / 10000, h.run_date / 100 % 100,"
             " h.run_date % 100, h.run_time / 10000, h.run_time / 100 % 100, h.run_time % 100, 0) >= DATEADD(HOUR, -24, GETDATE())"
             " ORDER BY 2 DESC")
    # The job message is not stored: it can quote row values (e.g. a duplicate key) that mask() cannot see.
    return _level(len(rows), th), len(rows), {"jobs": [
        {"job": r[0], "time": r[1].isoformat() if hasattr(r[1], "isoformat") else r[1], "error": r[2]} for r in rows]}


_BAD_STATES = {"SUSPECT", "RECOVERY_PENDING", "EMERGENCY"}


def database_states(q, th) -> Result:
    """Damaged databases and suspect pages are crit; OFFLINE / RESTORING / STANDBY (log shipping and
    mirroring targets) are listed for information only."""
    rows = q("SELECT name, state_desc, is_in_standby FROM sys.databases WHERE state_desc <> 'ONLINE' OR is_in_standby = 1")
    # event_type 1-3 = still suspect (4/5/7 = restored, repaired, deallocated)
    suspect = q("SELECT DB_NAME(database_id), COUNT(*) FROM msdb.dbo.suspect_pages WHERE event_type IN (1, 2, 3)"
                " GROUP BY database_id")
    bad = [{"database": r[0], "state": r[1]} for r in rows if r[1] in _BAD_STATES]
    info = [{"database": r[0], "state": "STANDBY" if r[2] else r[1]} for r in rows if r[1] not in _BAD_STATES]
    n = len(bad) + len(suspect)
    return ("crit" if n else "ok"), n, {"damaged": bad, "informational": info,
                                        "suspect_pages": [{"database": r[0], "pages": r[1]} for r in suspect]}


def log_space(q, th) -> Result:
    used = q("DBCC SQLPERF(LOGSPACE)")       # Database Name, Log Size (MB), Log Space Used (%), Status
    reuse = dict(q("SELECT name, log_reuse_wait_desc FROM sys.databases"))
    dbs = sorted(({"database": r[0], "size_mb": round(float(r[1]), 1), "used_pct": round(float(r[2]), 1),
                   "log_reuse_wait": reuse.get(r[0])} for r in used), key=lambda d: -d["used_pct"])
    worst = dbs[0]["used_pct"] if dbs else 0.0
    return _level(worst, th), worst, {"databases": dbs[:20]}


def disk_space(q, th) -> Result:
    rows = q("SELECT DISTINCT vs.volume_mount_point, vs.total_bytes, vs.available_bytes FROM sys.master_files mf"
             " CROSS APPLY sys.dm_os_volume_stats(mf.database_id, mf.file_id) vs")
    vols = sorted(({"volume": r[0], "total_gb": round(r[1] / 1024 ** 3, 1), "free_gb": round(r[2] / 1024 ** 3, 1),
                    "used_pct": round(100.0 * (r[1] - r[2]) / r[1], 1) if r[1] else 0.0} for r in rows),
                  key=lambda v: -v["used_pct"])
    worst = vols[0]["used_pct"] if vols else 0.0
    return _level(worst, th), worst, {"volumes": vols}


def top_waits(q, th) -> Result:
    """Informational: where the instance spends its wait time since restart."""
    benign = ", ".join(f"'{w}'" for w in BENIGN_WAITS)
    rows = q("SELECT TOP 10 wait_type, wait_time_ms, waiting_tasks_count, signal_wait_time_ms,"
             " 100.0 * wait_time_ms / NULLIF(SUM(wait_time_ms) OVER (), 0) FROM sys.dm_os_wait_stats"
             f" WHERE waiting_tasks_count > 0 AND wait_type NOT IN ({benign}) AND wait_type NOT LIKE 'SLEEP%'"
             " ORDER BY wait_time_ms DESC")
    waits = [{"wait_type": r[0], "wait_s": round(r[1] / 1000, 1), "tasks": r[2], "signal_s": round(r[3] / 1000, 1),
              "pct": round(float(r[4] or 0), 1)} for r in rows]
    return "ok", (waits[0]["pct"] if waits else None), {"waits": waits}


def replication_lag(q, th) -> Result:
    """Always On: seconds the secondary's last commit trails the primary's (measured on the primary)."""
    rows = q("SELECT ar.replica_server_name, DB_NAME(s.database_id), s.synchronization_state_desc,"
             " s.synchronization_health_desc, DATEDIFF(SECOND, s.last_commit_time, p.last_commit_time),"
             " s.log_send_queue_size, s.redo_queue_size FROM sys.dm_hadr_database_replica_states s"
             " JOIN sys.availability_replicas ar ON ar.replica_id = s.replica_id"
             " LEFT JOIN sys.dm_hadr_database_replica_states p ON p.group_database_id = s.group_database_id"
             " AND p.is_primary_replica = 1 WHERE s.is_primary_replica = 0")
    if not rows:
        return "n_a", None, {"note": "no Always On secondary replicas visible from this instance"}
    reps = [{"replica": r[0], "database": r[1], "state": r[2], "health": r[3], "lag_s": r[4],
             "send_queue_kb": r[5], "redo_queue_kb": r[6]} for r in rows]
    worst = max((r["lag_s"] or 0 for r in reps), default=0)
    status = "crit" if any(r["health"] == "NOT_HEALTHY" for r in reps) else _level(worst, th)
    return status, worst, {"replicas": reps[:50]}


def database_size(q, th) -> Result:
    rows = q("SELECT DB_NAME(database_id), SUM(CAST(size AS BIGINT)) * 8192 FROM sys.master_files"
             " GROUP BY database_id ORDER BY 2 DESC")
    total = sum(r[1] for r in rows)
    return "ok", round(total / 1024 ** 3, 2), {"databases": [{"name": r[0], "bytes": r[1]} for r in rows[:20]]}


def schema(q) -> Dict[str, str]:
    """Object signatures (type + modify_date) of the connected database plus server logins and role members.
    A column / index change bumps its table's modify_date."""
    top = f"TOP {MAX_OBJECTS + 1}"
    rows = list(q(f"SELECT {top} CONCAT('object:', DB_NAME(), '.', s.name, '.', o.name, ':', RTRIM(o.type)),"
                  " CONVERT(VARCHAR(30), o.modify_date, 126) FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id"
                  " WHERE o.is_ms_shipped = 0"))
    rows += q(f"SELECT {top} CONCAT('login:', name), CONCAT(type_desc, ':', is_disabled, ':',"
              " CONVERT(VARCHAR(30), modify_date, 126)) FROM sys.server_principals WHERE name NOT LIKE '##%'")
    rows += q(f"SELECT {top} CONCAT('server_role_member:', r.name, ':', m.name), 'member' FROM sys.server_role_members rm"
              " JOIN sys.server_principals r ON r.principal_id = rm.role_principal_id"
              " JOIN sys.server_principals m ON m.principal_id = rm.member_principal_id")
    return capped(rows)


_ADV_CONFIG = ("xp_cmdshell", "clr enabled", "clr strict security", "remote admin connections",
               "Ole Automation Procedures", "cross db ownership chaining")


def advisors(q, th) -> Result:
    """Security / configuration rules (PMM Advisors style) from sys.configurations, sys.databases and logins."""
    cfg = {r[0]: int(r[1]) for r in q("SELECT name, CAST(value_in_use AS INT) FROM sys.configurations WHERE name IN ("
                                      + ", ".join(f"'{n}'" for n in _ADV_CONFIG) + ")")}
    sa = q("SELECT is_disabled FROM sys.server_principals WHERE sid = 0x01")
    dbs = q("SELECT name, is_trustworthy_on, is_auto_shrink_on, page_verify_option_desc, compatibility_level"
            " FROM sys.databases WHERE database_id > 4 AND state_desc = 'ONLINE'")
    guest, not_checked = [], []
    for name, *_ in dbs[:50]:
        try:
            if q(f"SELECT COUNT(*) FROM [{name.replace(']', ']]')}].sys.database_permissions WHERE grantee_principal_id = 2"
                 " AND permission_name = 'CONNECT' AND state IN ('G', 'W')")[0][0]:
                guest.append(name)
        except Exception:  # noqa: BLE001  (no access to that database)
            not_checked.append(f"guest access in {name}")
    clr_open = None if "clr enabled" not in cfg else not (cfg["clr enabled"] and not cfg.get("clr strict security", 1))
    on = lambda n: None if n not in cfg else not cfg[n]  # noqa: E731
    return advise([
        rule("mssql_xp_cmdshell", "xp_cmdshell is enabled", "high", on("xp_cmdshell"), f"xp_cmdshell = {cfg.get('xp_cmdshell')}",
             "EXEC sp_configure 'xp_cmdshell', 0; RECONFIGURE"),
        rule("mssql_sa_enabled", "The sa login is enabled", "high", bool(sa[0][0]) if sa else None,
             "sys.server_principals sid 0x01", "ALTER LOGIN [sa] DISABLE (and rename it)"),
        rule("mssql_clr_unsafe", "CLR enabled with clr strict security off", "high", clr_open,
             {k: cfg.get(k) for k in ("clr enabled", "clr strict security")},
             "EXEC sp_configure 'clr strict security', 1 (or disable CLR); RECONFIGURE"),
        rule("mssql_ole_automation", "Ole Automation Procedures enabled", "medium", on("Ole Automation Procedures"),
             f"Ole Automation Procedures = {cfg.get('Ole Automation Procedures')}",
             "EXEC sp_configure 'Ole Automation Procedures', 0; RECONFIGURE"),
        rule("mssql_cross_db_chaining", "Cross-database ownership chaining enabled", "medium",
             on("cross db ownership chaining"), f"cross db ownership chaining = {cfg.get('cross db ownership chaining')}",
             "EXEC sp_configure 'cross db ownership chaining', 0; RECONFIGURE"),
        rule("mssql_remote_dac", "Remote admin connections (DAC) allowed", "low", on("remote admin connections"),
             f"remote admin connections = {cfg.get('remote admin connections')}",
             "allow remote DAC only on clusters that need it"),
        rule("mssql_guest", "guest user enabled in user databases", "medium", not guest, guest[:20],
             "REVOKE CONNECT FROM guest in each listed database"),
        rule("mssql_trustworthy", "TRUSTWORTHY databases", "high", not [d for d in dbs if d[1]],
             [d[0] for d in dbs if d[1]][:20], "ALTER DATABASE ... SET TRUSTWORTHY OFF (use module signing instead)"),
        rule("mssql_auto_shrink", "AUTO_SHRINK on", "medium", not [d for d in dbs if d[2]], [d[0] for d in dbs if d[2]][:20],
             "ALTER DATABASE ... SET AUTO_SHRINK OFF"),
        rule("mssql_page_verify", "PAGE_VERIFY not CHECKSUM", "medium", not [d for d in dbs if d[3] != "CHECKSUM"],
             [f"{d[0]}: {d[3]}" for d in dbs if d[3] != "CHECKSUM"][:20], "ALTER DATABASE ... SET PAGE_VERIFY CHECKSUM"),
        rule("mssql_old_compat", "Compatibility level below 130 (SQL Server 2016)", "low",
             not [d for d in dbs if (d[4] or 0) < 130], [f"{d[0]}: {d[4]}" for d in dbs if (d[4] or 0) < 130][:20],
             "test and raise the compatibility level to get the current optimizer"),
    ], not_checked)


_RUN_AT = ("DATETIMEFROMPARTS(h.run_date / 10000, h.run_date / 100 % 100, h.run_date % 100,"
           " h.run_time / 10000, h.run_time / 100 % 100, h.run_time % 100, 0)")
_OUTCOME = {0: "failed", 1: "succeeded", 2: "retry", 3: "canceled", 4: "in progress"}


def job_timeline(q, th) -> Result:
    """Every Agent job run (job outcome row, step_id 0) of the last 24 h, oldest first."""
    rows = q(f"SELECT TOP 500 j.name, {_RUN_AT}, h.run_duration / 10000 * 3600 + h.run_duration / 100 % 100 * 60"
             " + h.run_duration % 100, h.run_status FROM msdb.dbo.sysjobhistory h JOIN msdb.dbo.sysjobs j ON j.job_id = h.job_id"
             f" WHERE h.step_id = 0 AND {_RUN_AT} >= DATEADD(HOUR, -24, GETDATE()) ORDER BY 2")
    runs = [{"job": r[0], "start": r[1].isoformat() if hasattr(r[1], "isoformat") else r[1], "duration_s": int(r[2] or 0),
             "outcome": _OUTCOME.get(r[3], str(r[3]))} for r in rows]
    failed = sum(r["outcome"] == "failed" for r in runs)
    return ("warn" if failed else "ok"), len(runs), {"runs": runs, "failed": failed}


def _secs(a, b) -> float:
    return max((b - a).total_seconds(), 0.0) if a and b else 0.0


def backup_chain(q, th) -> Result:
    """Per online user database: the restore chain since the last full backup (latest differential, then the log
    backups after it) and an estimated restore time = the sum of those backups' durations."""
    rows = q("SELECT d.name, d.recovery_model_desc, b.type, b.backup_start_date, b.backup_finish_date FROM sys.databases d"
             " LEFT JOIN msdb.dbo.backupset b ON b.database_name = d.name AND b.type IN ('D', 'I', 'L') AND b.is_copy_only = 0"
             " AND b.backup_finish_date >= (SELECT MAX(f.backup_finish_date) FROM msdb.dbo.backupset f"
             " WHERE f.database_name = d.name AND f.type = 'D' AND f.is_copy_only = 0)"
             " WHERE d.database_id > 4 AND d.state_desc = 'ONLINE' AND d.source_database_id IS NULL"
             " ORDER BY d.name, b.backup_start_date")
    by: Dict[str, Dict[str, Any]] = {}
    for name, model, kind, start, finish in rows:
        d = by.setdefault(name, {"model": model, "full": None, "diff": None, "logs": []})
        if kind == "D":
            d["full"] = (start, finish)
        elif kind == "I":
            d["diff"] = (start, finish)
        elif kind == "L":
            d["logs"].append((start, finish))
    out, broken = [], []
    for name, d in sorted(by.items()):
        base = d["diff"] or d["full"]
        logs = [lg for lg in d["logs"] if base and lg[0] > base[0]] if d["model"] != "SIMPLE" else []
        est = sum(_secs(*b) for b in [d["full"], d["diff"], *logs] if b)
        if d["full"] is None and d["model"] == "FULL":
            broken.append(name)
        out.append({"database": name, "recovery_model": d["model"],
                    "last_full": d["full"][1].isoformat() if d["full"] else None,
                    "last_diff": d["diff"][1].isoformat() if d["diff"] else None,
                    "log_backups_since": len(logs), "restore_estimate_s": round(est) if d["full"] else None})
    worst = max((x["restore_estimate_s"] or 0 for x in out), default=0)
    return ("crit" if broken else "ok"), worst, {
        "databases": out[:100], "no_full_backup": broken,
        "note": "estimate = time the chain's backups took to write; restores are often slower"}


def query_store(q, th) -> Result:
    """Regressed queries from Query Store: mean duration in the last 24 h vs. the 7 days before. Query Store
    views are per database, so only the database the login connects to is read."""
    try:
        on = [r[0] for r in q("SELECT name FROM sys.databases WHERE is_query_store_on = 1")]
    except Exception as exc:  # noqa: BLE001
        if "is_query_store_on" in str(exc):                     # before SQL Server 2016
            return "n_a", None, {"note": "Query Store needs SQL Server 2016 or later"}
        raise
    if not on:
        return "n_a", None, {"note": "Query Store is not on in any database"}
    db, state = (q("SELECT DB_NAME(), actual_state_desc FROM sys.database_query_store_options") or [(None, None)])[0]
    if state not in ("READ_WRITE", "READ_ONLY"):
        return "n_a", None, {"database": db, "query_store_on": on[:20],
                             "note": f"Query Store is off in {db}: point the login's database at one of the listed ones"}
    recent = "i.start_time >= DATEADD(HOUR, -24, SYSDATETIMEOFFSET())"
    rows = q("WITH s AS (SELECT p.query_id,"
             f" SUM(CASE WHEN {recent} THEN rs.avg_duration * rs.count_executions END)"
             f" / NULLIF(SUM(CASE WHEN {recent} THEN rs.count_executions END), 0) AS recent_us,"
             f" SUM(CASE WHEN NOT ({recent}) THEN rs.avg_duration * rs.count_executions END)"
             f" / NULLIF(SUM(CASE WHEN NOT ({recent}) THEN rs.count_executions END), 0) AS base_us,"
             f" SUM(CASE WHEN {recent} THEN rs.count_executions END) AS recent_execs"
             " FROM sys.query_store_runtime_stats rs"
             " JOIN sys.query_store_runtime_stats_interval i ON i.runtime_stats_interval_id = rs.runtime_stats_interval_id"
             " JOIN sys.query_store_plan p ON p.plan_id = rs.plan_id"
             " WHERE i.start_time >= DATEADD(DAY, -8, SYSDATETIMEOFFSET()) GROUP BY p.query_id)"
             " SELECT TOP 10 s.query_id, s.recent_us / 1000.0, s.base_us / 1000.0, s.recent_us / s.base_us, s.recent_execs,"
             " LEFT(t.query_sql_text, 1000) FROM s JOIN sys.query_store_query qq ON qq.query_id = s.query_id"
             " JOIN sys.query_store_query_text t ON t.query_text_id = qq.query_text_id"
             " WHERE s.base_us > 0 AND s.recent_us >= 1000 ORDER BY 4 DESC")   # >= 1 ms now: skip noise
    queries = [{"query_id": r[0], "recent_mean_ms": round(float(r[1]), 1), "baseline_mean_ms": round(float(r[2]), 1),
                "ratio": round(float(r[3]), 2), "recent_calls": int(r[4] or 0), "query": mask(r[5])} for r in rows]
    worst = queries[0]["ratio"] if queries else 0.0
    return _level(worst, th), worst, {"database": db, "queries": queries,
                                      "note": "Query Store views are per database: only the connected database is read"}


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability":    ("Instance up", "hours up", availability, {}),
    "version_support": ("Version still supported", "major", version_support, {"warn_days": 180}),
    "database_states": ("Damaged databases / suspect pages", "databases", database_states, {}),
    "backup_full":     ("Hours since last full backup (worst database)", "hours", backup_full, {"warn": 26, "crit": 50}),
    "backup_log":      ("Hours since last log backup (FULL recovery)", "hours", backup_log, {"warn": 2, "crit": 8}),
    "failed_jobs":     ("Failed Agent jobs (24 h)", "runs", failed_jobs, {"warn": 1, "crit": 5}),
    "connections":     ("Worker threads vs. max worker threads", "%", connections, {"warn": 80, "crit": 90}),
    "blocking":        ("Blocked sessions (wait seconds)", "sessions", blocking, {"warn": 30, "crit": 300}),
    "long_running":    ("Long-running requests / open transactions (seconds)", "sessions", long_running, {"warn": 300, "crit": 1800}),
    "replication_lag": ("Always On replica lag", "seconds", replication_lag, {"warn": 60, "crit": 300}),
    "log_space":       ("Transaction log used (worst database)", "%", log_space, {"warn": 80, "crit": 90}),
    "disk_space":      ("Disk used on data / log volumes", "%", disk_space, {"warn": 85, "crit": 95}),
    "top_queries":     ("Slowest queries (mean ms)", "ms", top_queries, {"warn": 500, "crit": 5000}),
    "top_waits":       ("Top wait types", "% of waits", top_waits, {}),
    "database_size":   ("Database size", "GB", database_size, {}),
    "advisors":        ("Security / configuration advisors", "failed rules", advisors, {}),
    "job_timeline":    ("Agent job runs (24 h)", "runs", job_timeline, {}),
    "backup_chain":    ("Backup chain / estimated restore time", "seconds", backup_chain, {}),
    "query_store":     ("Query Store regressions (24 h vs. 7 days)", "x slower", query_store, {"warn": 2, "crit": 5}),
    # Last: reading the system_health .xel files is the slowest call, and a timeout can leave the
    # pymssql connection unusable for whatever would run after it.
    "deadlocks":       ("Deadlocks per day (7 days)", "per day", deadlocks, {"warn": 1, "crit": 10}),
}


# Performance samples (see perf.py): waits are ms waited per second, benign waits left out.
PERF_SUPPORTS = {"cpu": True, "memory": True, "waits": True, "io": True, "sessions": True}
PERF_WAITS_UNIT = "ms_per_s"


def perf(q) -> Dict[str, Any]:
    g: Dict[str, Any] = {}
    cpu = q("SELECT TOP 1 x.r.value('(./Record/SchedulerMonitorEvent/SystemHealth/ProcessUtilization)[1]', 'int'),"
            " x.r.value('(./Record/SchedulerMonitorEvent/SystemHealth/SystemIdle)[1]', 'int')"
            " FROM (SELECT CONVERT(XML, record) AS r, [timestamp] FROM sys.dm_os_ring_buffers"
            " WHERE ring_buffer_type = N'RING_BUFFER_SCHEDULER_MONITOR' AND record LIKE N'%<SystemHealth>%') x"
            " ORDER BY x.[timestamp] DESC")
    if cpu and cpu[0][0] is not None:
        g["cpu_sql"] = float(cpu[0][0])
        g["cpu_other"] = max(0.0, 100.0 - float(cpu[0][1] or 0) - float(cpu[0][0]))
    total_mb, sql_mb = q("SELECT (SELECT total_physical_memory_kb / 1024.0 FROM sys.dm_os_sys_memory),"
                         " (SELECT physical_memory_in_use_kb / 1024.0 FROM sys.dm_os_process_memory)")[0]
    g["mem_total_mb"], g["mem_used_mb"] = total_mb, sql_mb          # memory used by SQL Server of the host's RAM
    g["threads_used"], g["threads_max"], g["active_sessions"], g["total_sessions"] = q(
        "SELECT (SELECT SUM(current_workers_count) FROM sys.dm_os_schedulers WHERE status = 'VISIBLE ONLINE'),"
        " (SELECT max_workers_count FROM sys.dm_os_sys_info),"
        " (SELECT COUNT(*) FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id"
        " WHERE s.is_user_process = 1 AND r.session_id <> @@SPID),"
        " (SELECT COUNT(*) FROM sys.dm_exec_sessions WHERE is_user_process = 1)")[0]
    rb, wb, rd, wr, rms, wms = q("SELECT SUM(num_of_bytes_read), SUM(num_of_bytes_written), SUM(num_of_reads),"
                                 " SUM(num_of_writes), SUM(io_stall_read_ms), SUM(io_stall_write_ms)"
                                 " FROM sys.dm_io_virtual_file_stats(NULL, NULL)")[0]
    batches = q("SELECT cntr_value FROM sys.dm_os_performance_counters"
                " WHERE counter_name = 'Batch Requests/sec' AND object_name LIKE '%SQL Statistics%'")
    pc = {(n or "").strip(): v for n, v in q(
        "SELECT counter_name, cntr_value FROM sys.dm_os_performance_counters WHERE"
        " (object_name LIKE '%Buffer Manager%' AND counter_name IN ('Database pages', 'Buffer cache hit ratio',"
        " 'Buffer cache hit ratio base')) OR (object_name LIKE '%Locks%' AND counter_name = 'Number of Deadlocks/sec'"
        " AND instance_name = '_Total')")}
    blocked, blocked_wait = q("SELECT COUNT(*), ISNULL(MAX(wait_time), 0) / 1000.0 FROM sys.dm_exec_requests"
                              " WHERE blocking_session_id > 0")[0]
    exec_ms = q("SELECT SUM(total_elapsed_time) / 1000.0 FROM sys.dm_exec_query_stats")
    benign = ", ".join(f"'{w}'" for w in BENIGN_WAITS)
    waits = q("SELECT TOP 50 wait_type, wait_time_ms FROM sys.dm_os_wait_stats"
              f" WHERE waiting_tasks_count > 0 AND wait_type NOT IN ({benign}) AND wait_type NOT LIKE 'SLEEP%'"
              " ORDER BY wait_time_ms DESC")
    g["blocked"], g["blocked_wait_s"] = blocked, float(blocked_wait or 0)
    if pc.get("Database pages") is not None:
        g["bp_mb"] = round(float(pc["Database pages"]) * 8 / 1024, 1)
    if pc.get("Buffer cache hit ratio base"):
        g["cache_hit_pct"] = round(100.0 * float(pc["Buffer cache hit ratio"]) / float(pc["Buffer cache hit ratio base"]), 2)
    return {"gauges": g,
            "counters": {"read_bytes": rb, "write_bytes": wb, "reads": rd, "writes": wr, "read_ms": rms, "write_ms": wms,
                         "xacts": batches[0][0] if batches else None, "deadlocks": pc.get("Number of Deadlocks/sec"),
                         "exec_ms": exec_ms[0][0] if exec_ms else None},
            "waits": {w: float(ms) for w, ms in waits}, "waits_cumulative": True}


def run_checks(target, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, target, overrides, GRANT)


def running(q) -> List[Dict[str, Any]]:
    """Requests running now (DBA Dash "Running queries"): read-only, at most 50, query text masked."""
    rows = q("SELECT TOP 50 r.session_id, s.login_name, DB_NAME(r.database_id), r.status, r.total_elapsed_time / 1000.0,"
             " r.wait_type, NULLIF(r.blocking_session_id, 0), LEFT(t.text, 2000), s.host_name, s.program_name, r.cpu_time"
             " FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id"
             " OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t"
             " WHERE s.is_user_process = 1 AND r.session_id <> @@SPID ORDER BY r.total_elapsed_time DESC")
    return [{"session": str(r[0]), "user": r[1], "database": r[2], "state": r[3],
             "duration_s": max(round(float(r[4]), 1), 0.0) if r[4] is not None else None, "wait": r[5],
             "blocked_by": str(r[6]) if r[6] else None, "query": mask(r[7], 500), "client": r[8], "program": r[9],
             "cpu_ms": r[10]} for r in rows]
