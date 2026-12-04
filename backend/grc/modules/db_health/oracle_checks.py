"""Oracle Database health checks (ideas from oracle-health-checks). Read-only transaction, 5 s per call;
needs SELECT_CATALOG_ROLE. GV$ views are used where that makes the check cover every RAC instance.

Each check is `fn(q, th) -> (status, value, detail)` with q(sql) -> rows (see engine.py).
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Tuple

from .engine import level as _level, mask, run_catalogue, sql_target
from .postgres_checks import MAX_OBJECTS, advise, capped, rule

Result = Tuple[str, Any, Dict[str, Any]]
GRANT = "grant SELECT_CATALOG_ROLE"

# End of Premier Support (free error correction) from Oracle's Lifetime Support Policy, only where we are
# confident: 11.2 Jan 2015, 12.1 Jul 2018 (12.2 ended earlier, so the later 12.1 date is used), 18c Jun 2021,
# 19c Dec 2029 (extended Premier Support). 21c and 23ai are left out: their dates moved more than once and
# report "not in table".
EOL = {11: date(2015, 1, 31), 12: date(2018, 7, 31), 18: date(2021, 6, 30), 19: date(2029, 12, 31)}


def connect(creds: Dict[str, Any]):
    import oracledb  # type: ignore
    host, user = creds.get("oracle_host"), creds.get("oracle_username")
    service, sid = creds.get("oracle_service_name"), creds.get("oracle_sid")
    if not host or not user or not (service or sid):
        raise RuntimeError("Oracle host, username, and service_name/sid are required")
    port = int(creds.get("oracle_port") or 1521)
    dsn = oracledb.makedsn(host, port, service_name=service) if service else oracledb.makedsn(host, port, sid=sid)
    try:
        conn = oracledb.connect(user=user, password=creds.get("oracle_password"), dsn=dsn, tcp_connect_timeout=10)
    except Exception as exc:  # noqa: BLE001
        if "ORA-01033" in str(exc):
            # The engine reports errors starting with "standby:" as n_a, not as an outage.
            raise RuntimeError("standby: database is MOUNTED (physical standby, or starting up / shutting down);"
                               " a non-SYSDBA login cannot open a session - monitor it from the primary"
                               " (v$dataguard_stats)") from exc
        raise
    conn.call_timeout = 5000
    return sql_target(conn, "SET TRANSACTION READ ONLY")


def settings(q) -> Dict[str, Any]:
    return dict(q("SELECT name, value FROM v$parameter"))


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def availability(q, th) -> Result:
    inst = q("SELECT inst_id, instance_name, status, ROUND((SYSDATE - startup_time) * 24, 1), host_name FROM gv$instance")
    role, open_mode, log_mode = q("SELECT database_role, open_mode, log_mode FROM v$database")[0]
    # A physical standby is normally MOUNTED (or OPEN READ ONLY with Active Data Guard).
    ok_states = ("OPEN",) if role == "PRIMARY" else ("OPEN", "MOUNTED")
    down = [i for i in inst if i[2] not in ok_states]
    return ("crit" if down else "ok"), min(float(i[3]) for i in inst), {
        "role": role, "open_mode": open_mode, "archivelog": log_mode == "ARCHIVELOG",
        "instances": [{"inst_id": i[0], "name": i[1], "status": i[2], "hours_up": float(i[3]), "host": i[4]} for i in inst]}


def version_support(q, th, today: Optional[date] = None) -> Result:
    ver = str(q("SELECT version FROM v$instance")[0][0])
    major = int(ver.split(".")[0])
    eol = EOL.get(major)
    if eol is None:
        return ("crit" if major < min(EOL) else "ok"), major, {"version": ver, "note": "end-of-life date not in CAIVA's table"}
    days = (eol - (today or date.today())).days
    status = "crit" if days < 0 else ("warn" if days <= th["warn_days"] else "ok")
    return status, major, {"version": ver, "end_of_life": eol.isoformat(), "days_left": days,
                           "note": "end of Premier Support; Extended / Sustaining Support may still apply"}


def fra_usage(q, th) -> Result:
    rows = q("SELECT name, space_limit, space_used, space_reclaimable FROM v$recovery_file_dest")
    if not rows or not rows[0][1]:
        return "n_a", None, {"note": "no fast recovery area configured"}
    name, limit, used, reclaim = rows[0]
    pct = round(100.0 * (used - reclaim) / limit, 1)
    return _level(pct, th), pct, {"destination": name, "limit_gb": round(limit / 1024 ** 3, 1),
                                  "used_gb": round(used / 1024 ** 3, 1), "reclaimable_gb": round(reclaim / 1024 ** 3, 1)}


def archive_dest(q, th) -> Result:
    rows = q("SELECT dest_id, dest_name, status, error FROM v$archive_dest_status WHERE status <> 'INACTIVE'")
    if not rows:
        return "n_a", None, {"note": "no active archive destinations (database not in ARCHIVELOG mode?)"}
    bad = [r for r in rows if r[2] not in ("VALID", "DEFERRED") or r[3]]
    return ("crit" if bad else "ok"), len(bad), {"destinations": [
        {"id": r[0], "name": r[1], "status": r[2], "error": mask(r[3]) or None} for r in rows]}


def tablespace_usage(q, th) -> Result:
    """Used vs. the size data files may grow to (MAXSIZE when autoextend is on). UNDO is left out:
    expired undo extents look used but are reusable."""
    rows = q("SELECT d.tablespace_name, d.alloc, d.maxb, NVL(f.free, 0) FROM"
             " (SELECT tablespace_name, SUM(bytes) alloc,"
             " SUM(GREATEST(bytes, DECODE(autoextensible, 'YES', maxbytes, bytes))) maxb"
             " FROM dba_data_files GROUP BY tablespace_name) d"
             " LEFT JOIN (SELECT tablespace_name, SUM(bytes) free FROM dba_free_space GROUP BY tablespace_name) f"
             " ON f.tablespace_name = d.tablespace_name"
             " WHERE d.tablespace_name NOT IN (SELECT tablespace_name FROM dba_tablespaces WHERE contents = 'UNDO')")
    ts = sorted(({"tablespace": r[0], "used_gb": round((r[1] - r[3]) / 1024 ** 3, 2), "max_gb": round(r[2] / 1024 ** 3, 2),
                  "used_pct": round(100.0 * (r[1] - r[3]) / r[2], 1) if r[2] else 0.0} for r in rows),
                key=lambda t: -t["used_pct"])
    worst = ts[0]["used_pct"] if ts else 0.0
    return _level(worst, th), worst, {"tablespaces": ts[:20]}


def temp_usage(q, th) -> Result:
    rows = q("SELECT tablespace_name, tablespace_size, free_space FROM dba_temp_free_space")
    ts = sorted(({"tablespace": r[0], "size_gb": round(r[1] / 1024 ** 3, 2),
                  "used_pct": round(100.0 * (r[1] - r[2]) / r[1], 1) if r[1] else 0.0} for r in rows),
                key=lambda t: -t["used_pct"])
    worst = ts[0]["used_pct"] if ts else 0.0
    top = q("SELECT * FROM (SELECT s.inst_id, s.sid, s.username, SUM(u.blocks * t.block_size) bytes_used"
            " FROM gv$tempseg_usage u JOIN gv$session s ON s.saddr = u.session_addr AND s.inst_id = u.inst_id"
            " JOIN dba_tablespaces t ON t.tablespace_name = u.tablespace"
            " GROUP BY s.inst_id, s.sid, s.username ORDER BY 4 DESC) WHERE ROWNUM <= 5") if worst >= th["warn"] else []
    return _level(worst, th), worst, {"tablespaces": ts, "sessions": [
        {"inst_id": r[0], "sid": r[1], "user": r[2], "mb": round(r[3] / 1024 ** 2, 1)} for r in top]}


def invalid_objects(q, th) -> Result:
    rows = q("SELECT * FROM (SELECT owner, object_type, object_name, COUNT(*) OVER () total FROM dba_objects"
             " WHERE status = 'INVALID' ORDER BY owner, object_type, object_name) WHERE ROWNUM <= 50")
    n = int(rows[0][3]) if rows else 0
    return _level(n, th), n, {"objects": [{"owner": r[0], "type": r[1], "name": r[2]} for r in rows]}


def failed_jobs(q, th) -> Result:
    rows = q("SELECT * FROM (SELECT owner, job_name, log_date, error#"
             " FROM dba_scheduler_job_run_details WHERE status = 'FAILED' AND log_date > SYSTIMESTAMP - INTERVAL '1' DAY"
             " ORDER BY log_date DESC) WHERE ROWNUM <= 20")
    return _level(len(rows), th), len(rows), {"jobs": [
        {"job": f"{r[0]}.{r[1]}", "time": _iso(r[2]), "error": r[3]} for r in rows]}   # additional_info can quote data


def session_limits(q, th) -> Result:
    rows = q("SELECT inst_id, resource_name, current_utilization, max_utilization, limit_value FROM gv$resource_limit"
             " WHERE resource_name IN ('sessions', 'processes')")
    res = []
    for inst, name, cur, mx, limit in rows:
        lim = str(limit).strip()
        pct = round(100.0 * cur / int(lim), 1) if lim.isdigit() and int(lim) else None
        res.append({"inst_id": inst, "resource": name, "current": cur, "max_seen": mx, "limit": lim, "pct": pct})
    worst = max((r["pct"] for r in res if r["pct"] is not None), default=0.0)
    return _level(worst, th), worst, {"limits": res}


def blocking(q, th) -> Result:
    rows = q("SELECT s.inst_id, s.sid, s.username, ROUND(s.wait_time_micro / 1000000), s.blocking_instance,"
             " s.blocking_session, s.event, (SELECT SUBSTR(a.sql_text, 1, 1000) FROM gv$sqlarea a"
             " WHERE a.sql_id = s.sql_id AND a.inst_id = s.inst_id AND ROWNUM = 1)"
             " FROM gv$session s WHERE s.blocking_session IS NOT NULL ORDER BY 4 DESC")
    worst = max((int(r[3] or 0) for r in rows), default=0)
    return (_level(worst, th) if rows else "ok"), len(rows), {"longest_wait_s": worst, "sessions": [
        {"pid": f"{r[0]}:{r[1]}", "user": r[2], "waiting_s": int(r[3] or 0), "blocked_by": [f"{r[4]}:{r[5]}"],
         "event": r[6], "query": mask(r[7])} for r in rows[:20]]}


def long_running(q, th) -> Result:
    rows = q("SELECT * FROM (SELECT s.inst_id, s.sid, s.username, s.status, s.last_call_et,"
             " (SELECT SUBSTR(a.sql_text, 1, 1000) FROM gv$sqlarea a WHERE a.sql_id = s.sql_id AND a.inst_id = s.inst_id"
             " AND ROWNUM = 1) sql_text FROM gv$session s WHERE s.type = 'USER' AND s.status = 'ACTIVE'"
             f" AND s.audsid <> SYS_CONTEXT('USERENV', 'SESSIONID') AND s.last_call_et > {int(th['warn'])}"
             " ORDER BY s.last_call_et DESC) WHERE ROWNUM <= 20")
    worst = max((int(r[4] or 0) for r in rows), default=0)
    return (_level(worst, th) if rows else "ok"), len(rows), {"longest_s": worst, "sessions": [
        {"pid": f"{r[0]}:{r[1]}", "user": r[2], "state": r[3], "seconds": int(r[4] or 0), "query": mask(r[5])}
        for r in rows]}


def top_queries(q, th) -> Result:
    # elapsed_time is microseconds; SYS recursive SQL is left out.
    rows = q("SELECT * FROM (SELECT sql_id, executions, elapsed_time / 1000 total_ms, elapsed_time / 1000 / executions mean_ms,"
             " rows_processed, SUBSTR(sql_text, 1, 1000) sql_text FROM v$sqlarea WHERE executions > 0"
             " AND parsing_schema_name <> 'SYS' ORDER BY elapsed_time / executions DESC) WHERE ROWNUM <= 10")
    worst = round(float(rows[0][3]), 1) if rows else 0.0
    return _level(worst, th), worst, {"queries": [
        {"query_id": r[0], "calls": int(r[1]), "total_ms": round(float(r[2]), 1), "mean_ms": round(float(r[3]), 1),
         "rows": int(r[4] or 0), "query": mask(r[5])} for r in rows]}


_GRAPH_ROW = re.compile(r"^\s*([A-Z]{2}-[0-9A-Fa-f]+(?:-[0-9A-Fa-f]+)*)\s+(.*)$")


def parse_deadlock_trace(text: str, ospid: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The 'Deadlock graph' of an ORA-00060 trace file -> shared deadlock shape (SQL masked). Rows waited on
    are kept as object numbers only; row ids and bind values are never read. The trace file belongs to the
    victim, so the session whose server ospid matches the file name (<sid>_ora_<ospid>.trc) is the victim."""
    m = re.search(r"Deadlock graph:\s*\n(.*?)\n\s*\n", text, re.S)
    if not m:
        return None
    serial = "serial" in m.group(1).lower()
    resources, procs = [], {}

    def proc(sid: str) -> Dict[str, Any]:
        return procs.setdefault(sid, {"id": sid, "query": None, "waits_for": [], "holds": []})
    for line in m.group(1).splitlines():
        g = _GRAPH_ROW.match(line)
        if not g:
            continue
        toks = g.group(2).split()
        nums = [t for t in toks if t.isdigit()]
        need = 6 if serial else 4                      # blocker process, session (, serial); waiter the same
        if len(nums) < need:
            continue
        holder, waiter = nums[1], nums[need // 2 + 1]
        modes = [t for t in toks if not t.isdigit()]
        resources.append({"name": g.group(1), "mode": modes[0] if modes else None, "held_by": [holder], "waited_by": [waiter]})
        proc(holder)["holds"].append(g.group(1))
        proc(waiter)["waits_for"].append(g.group(1))
    for sid, objn in re.findall(r"Session (\d+): obj - rowid = \S+ - \S+\s*\n\s*\(dictionary objn - (\d+)", text):
        proc(sid)["row_wait_obj"] = int(objn)
    vid = None
    for sid, body in re.findall(r"^Session (\d+):\s*\n(.*?)(?=^Session \d+:|^-----)", text, re.S | re.M):
        cur = re.search(r"current SQL:\s*\n\s*(.+)", body)
        if cur:
            proc(sid)["query"] = mask(cur.group(1).strip())
        server = re.search(r"ospid:\s*(\d+)", body)            # first ospid is the server process, then the client's
        if ospid and server and server.group(1) == ospid:
            vid = sid
    this_sql = re.search(r"Current SQL Statement for this session[^\n]*\n(.+)", text)
    if vid and this_sql and not proc(vid)["query"]:
        proc(vid)["query"] = mask(this_sql.group(1).strip())
    tm = re.search(r"^\*\*\* (\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})", text, re.M)
    return {"time": tm.group(1).replace(" ", "T") if tm else None, "victim": vid,
            "processes": list(procs.values()), "resources": resources}


def _trace_graph(q, fname: str) -> Optional[Dict[str, Any]]:
    """The last deadlock in one trace file, read through V$DIAG_TRACE_FILE_CONTENTS (12.2+)."""
    rows = q("SELECT payload FROM v$diag_trace_file_contents WHERE trace_filename = :f AND line_number >="
             " (SELECT MAX(line_number) FROM v$diag_trace_file_contents WHERE trace_filename = :f"
             " AND payload LIKE '%DEADLOCK DETECTED%') ORDER BY line_number FETCH FIRST 400 ROWS ONLY", {"f": fname})
    text = "".join(s if s.endswith("\n") else s + "\n" for s in (str(p or "") for (p,) in rows))
    pid = re.search(r"_(\d+)\.trc$", fname)
    return parse_deadlock_trace(text, pid.group(1) if pid else None)


def deadlocks(q, th) -> Result:
    """ORA-00060 entries in the alert log over 7 days, with the deadlock graph from each named trace file."""
    rows = q("SELECT originating_timestamp, SUBSTR(message_text, 1, 1000) FROM v$diag_alert_ext"
             " WHERE message_text LIKE '%ORA-00060%' AND originating_timestamp > SYSTIMESTAMP - INTERVAL '7' DAY"
             " ORDER BY originating_timestamp DESC")
    per_day = round(len(rows) / 7, 2)
    found, note = [], ""
    for ts, msg in rows[:10]:
        d: Dict[str, Any] = {"time": _iso(ts), "victim": None, "processes": [], "resources": [], "text": mask(msg)}
        fm = re.search(r"([^\s/\\]+\.trc)", msg or "")
        if fm and not note:
            try:
                g = _trace_graph(q, fm.group(1))
                if g:
                    d.update({k: v for k, v in g.items() if k != "time"}, trace_file=fm.group(1))
            except Exception as exc:  # noqa: BLE001  (the count stands without the graph)
                note = ("deadlock graph not readable (needs Oracle 12.2+ and SELECT on V$DIAG_TRACE_FILE_CONTENTS): "
                        + str(exc).strip()[:150])
        found.append(d)
    return _level(per_day, th), per_day, {"count_7d": len(rows), "deadlocks": found, "note": note}


_MAINTAINED = ("'SYS', 'SYSTEM', 'XDB', 'MDSYS', 'CTXSYS', 'ORDSYS', 'ORDDATA', 'ORDPLUGINS', 'OLAPSYS', 'WMSYS', 'DBSNMP',"
               " 'OUTLN', 'APPQOSSYS', 'AUDSYS', 'GSMADMIN_INTERNAL', 'LBACSYS', 'DVSYS', 'DVF', 'OJVMSYS', 'EXFSYS',"
               " 'SYSMAN', 'SI_INFORMTN_SCHEMA', 'DBSFWUSER', 'REMOTE_SCHEDULER_AGENT', 'GGSYS', 'ANONYMOUS', 'PUBLIC'")


def schema(q) -> Dict[str, str]:
    """owner.object_name.type -> last_ddl_time for every object not maintained by Oracle."""
    has_flag = q("SELECT COUNT(*) FROM all_tab_columns WHERE owner = 'SYS' AND table_name = 'DBA_OBJECTS'"
                 " AND column_name = 'ORACLE_MAINTAINED'")[0][0]
    where = "oracle_maintained = 'N'" if has_flag else f"owner NOT IN ({_MAINTAINED}) AND owner NOT LIKE 'APEX%'"
    return capped(q("SELECT owner || '.' || object_name || '.' || object_type, TO_CHAR(last_ddl_time, 'YYYY-MM-DD HH24:MI:SS')"
                    f" FROM dba_objects WHERE {where} AND object_name NOT LIKE 'BIN$%' AND ROWNUM <= {MAX_OBJECTS + 1}"))


_ADV_PARAMS = ("audit_trail", "remote_os_authent", "sec_case_sensitive_logon", "o7_dictionary_accessibility",
               "remote_login_passwordfile")
_UTL = ("UTL_FILE", "UTL_TCP", "UTL_HTTP", "UTL_SMTP", "UTL_INADDR", "DBMS_JAVA")


def advisors(q, th) -> Result:
    """Security / configuration rules (PMM Advisors / CIS style) from v$parameter and the DBA_ views."""
    p = {str(k).lower(): str(v or "").upper() for k, v in q(
        "SELECT name, value FROM v$parameter WHERE name IN (" + ", ".join(f"'{n}'" for n in _ADV_PARAMS) + ")")}
    not_checked: List[str] = []
    try:
        defpwd: Optional[List[str]] = [r[0] for r in q(
            "SELECT d.username FROM dba_users_with_defpwd d JOIN dba_users u ON u.username = d.username"
            " WHERE u.account_status = 'OPEN'")]
    except Exception:  # noqa: BLE001  (needs SELECT on SYS.DBA_USERS_WITH_DEFPWD)
        defpwd = None
        not_checked.append("default passwords: grant SELECT on SYS.DBA_USERS_WITH_DEFPWD")
    unified = q("SELECT value FROM v$option WHERE parameter = 'Unified Auditing'")
    unified_on = bool(unified) and str(unified[0][0]).upper() == "TRUE"
    public = [r[0] for r in q("SELECT table_name FROM dba_tab_privs WHERE grantee = 'PUBLIC' AND privilege = 'EXECUTE'"
                              " AND table_name IN (" + ", ".join(f"'{n}'" for n in _UTL) + ")")]
    dbas = [r[0] for r in q("SELECT grantee FROM dba_role_privs WHERE granted_role = 'DBA' AND grantee NOT IN ('SYS', 'SYSTEM')")]
    flp = q("SELECT limit FROM dba_profiles WHERE profile = 'DEFAULT' AND resource_name = 'FAILED_LOGIN_ATTEMPTS'")
    is_ = lambda n, bad: None if n not in p else p[n] != bad  # noqa: E731
    return advise([
        rule("ora_default_passwords", "Open accounts with default passwords", "high",
             None if defpwd is None else not defpwd, (defpwd or [])[:20], "change the passwords or lock the accounts"),
        rule("ora_audit_none", "Auditing is off", "medium",
             None if "audit_trail" not in p else (p["audit_trail"] != "NONE" or unified_on),
             {"audit_trail": p.get("audit_trail"), "unified_auditing": unified_on},
             "set audit_trail = DB (or enable unified auditing policies)"),
        rule("ora_remote_os_authent", "remote_os_authent is TRUE", "high", is_("remote_os_authent", "TRUE"),
             f"remote_os_authent = {p.get('remote_os_authent')}", "ALTER SYSTEM SET remote_os_authent = FALSE SCOPE = SPFILE"),
        rule("ora_case_insensitive_logon", "Case-insensitive passwords", "medium", is_("sec_case_sensitive_logon", "FALSE"),
             f"sec_case_sensitive_logon = {p.get('sec_case_sensitive_logon')}", "ALTER SYSTEM SET sec_case_sensitive_logon = TRUE"),
        rule("ora_o7_dictionary", "O7_DICTIONARY_ACCESSIBILITY is TRUE", "high", is_("o7_dictionary_accessibility", "TRUE"),
             f"O7_DICTIONARY_ACCESSIBILITY = {p.get('o7_dictionary_accessibility')}",
             "ALTER SYSTEM SET O7_DICTIONARY_ACCESSIBILITY = FALSE SCOPE = SPFILE"),
        rule("ora_public_utl", "PUBLIC may EXECUTE network / file packages", "medium", not public, public,
             "REVOKE EXECUTE ON <package> FROM PUBLIC and grant it to the schemas that need it"),
        rule("ora_extra_dba", "Accounts with the DBA role besides SYS / SYSTEM", "medium", not dbas, dbas[:20],
             "grant the specific privileges each account needs instead of DBA"),
        rule("ora_failed_logins", "DEFAULT profile allows unlimited failed logins", "medium",
             None if not flp else str(flp[0][0]).upper() != "UNLIMITED", f"FAILED_LOGIN_ATTEMPTS = {flp[0][0] if flp else None}",
             "ALTER PROFILE DEFAULT LIMIT FAILED_LOGIN_ATTEMPTS 10"),
    ], not_checked)


def _interval_s(v: Optional[str]) -> Optional[int]:
    m = re.match(r"\+?(\d+) (\d+):(\d+):(\d+)", v or "")
    if not m:
        return None
    d, h, mi, s = map(int, m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def replication_lag(q, th) -> Result:
    """Data Guard transport / apply lag, measured on the standby."""
    rows = dict(q("SELECT name, value FROM v$dataguard_stats WHERE name IN ('transport lag', 'apply lag')"))
    if not rows:
        return "n_a", None, {"note": "not a Data Guard standby (lag is measured on the standby)"}
    lags = {k: _interval_s(v) for k, v in rows.items()}
    known = [v for v in lags.values() if v is not None]
    if not known:
        return "warn", None, {"lag": rows, "note": "lag not reported yet"}
    worst = max(known)
    return _level(worst, th), worst, {"transport_lag_s": lags.get("transport lag"), "apply_lag_s": lags.get("apply lag")}


def database_size(q, th) -> Result:
    data, temp, used = q("SELECT (SELECT SUM(bytes) FROM dba_data_files), (SELECT NVL(SUM(bytes), 0) FROM dba_temp_files),"
                         " (SELECT SUM(bytes) FROM dba_segments) FROM dual")[0]
    return "ok", round(data / 1024 ** 3, 2), {"datafiles_bytes": data, "tempfiles_bytes": temp, "segments_bytes": used}


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability":     ("Instance open", "hours up", availability, {}),
    "version_support":  ("Version still supported", "major", version_support, {"warn_days": 180}),
    "session_limits":   ("Sessions / processes vs. limit", "%", session_limits, {"warn": 80, "crit": 90}),
    "tablespace_usage": ("Tablespace used (worst, incl. autoextend)", "%", tablespace_usage, {"warn": 85, "crit": 95}),
    "temp_usage":       ("Temporary tablespace used", "%", temp_usage, {"warn": 80, "crit": 95}),
    "fra_usage":        ("Fast recovery area used", "%", fra_usage, {"warn": 80, "crit": 90}),
    "archive_dest":     ("Archive log destinations in error", "destinations", archive_dest, {}),
    "replication_lag":  ("Data Guard lag", "seconds", replication_lag, {"warn": 60, "crit": 300}),
    "blocking":         ("Blocked sessions (wait seconds)", "sessions", blocking, {"warn": 30, "crit": 300}),
    "long_running":     ("Long-running calls (seconds)", "sessions", long_running, {"warn": 300, "crit": 1800}),
    "invalid_objects":  ("Invalid objects", "objects", invalid_objects, {"warn": 1, "crit": 50}),
    "failed_jobs":      ("Failed scheduler jobs (24 h)", "runs", failed_jobs, {"warn": 1, "crit": 5}),
    "top_queries":      ("Slowest queries (mean ms)", "ms", top_queries, {"warn": 500, "crit": 5000}),
    "database_size":    ("Database size (data files)", "GB", database_size, {}),
    "advisors":         ("Security / configuration advisors", "failed rules", advisors, {}),
    # Last: V$DIAG_ALERT_EXT parses the XML alert log and is slow; after a call timeout (DPY-4024 /
    # DPI-1080) the session may be unusable for whatever would run after it.
    "deadlocks":        ("Deadlocks per day (7 days, ORA-00060)", "per day", deadlocks, {"warn": 1, "crit": 10}),
}


def run_checks(target, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, target, overrides, GRANT)
