"""MySQL / MariaDB health checks (ideas from PMM). Read-only session; needs PROCESS, REPLICATION CLIENT
and SELECT on performance_schema.

Each check is `fn(q, th) -> (status, value, detail)` with q(sql) -> rows (see engine.py). The target
from connect() also has q.dicts(sql) -> [dict] for SHOW output whose column set differs between versions.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from .engine import level as _level, mask, run_catalogue, sql_target
from .postgres_checks import MAX_OBJECTS, _f, advise, capped, rule

Result = Tuple[str, Any, Dict[str, Any]]
GRANT = "grant PROCESS, REPLICATION CLIENT and SELECT on performance_schema"

# Oracle MySQL end of extended support (https://www.mysql.com/support/eol-notice.html,
# https://www.oracle.com/us/support/library/lifetime-support-technology-069183.pdf). Innovation releases
# (8.1-8.3, 9.x) are short-lived and not listed.
EOL = {(5, 7): date(2023, 10, 31), (8, 0): date(2026, 4, 30), (8, 4): date(2032, 4, 30)}

# MariaDB community end of life for the long-term releases (https://mariadb.org/about/#maintenance-policy).
# Short-term releases (11.0-11.3, 11.5+ ...) are left out and report "not in table".
MARIADB_EOL = {(10, 3): date(2023, 5, 25), (10, 4): date(2024, 6, 18), (10, 5): date(2025, 6, 24),
               (10, 6): date(2026, 7, 6), (10, 11): date(2028, 2, 16), (11, 4): date(2029, 5, 29)}


def connect(creds: Dict[str, Any]):
    import pymysql  # type: ignore
    host, user = creds.get("mysql_host"), creds.get("mysql_username")
    if not host or not user:
        raise RuntimeError("MySQL host and username are required")
    conn = pymysql.connect(host=host, port=int(creds.get("mysql_port") or 3306), user=user,
                           password=creds.get("mysql_password"), database=creds.get("mysql_database") or None,
                           connect_timeout=10, read_timeout=10, autocommit=True)
    t = sql_target(conn, "SET SESSION TRANSACTION READ ONLY")
    try:
        t("SET SESSION max_execution_time = 5000")       # MySQL 5.7.8+, milliseconds, SELECT only
    except Exception:  # noqa: BLE001
        try:
            t("SET SESSION max_statement_time = 5")      # MariaDB 10.1+, seconds
        except Exception:  # noqa: BLE001  (MySQL 5.6 has neither: read_timeout still bounds each call)
            pass

    def dicts(sql: str) -> List[Dict[str, Any]]:
        cur = conn.cursor(pymysql.cursors.DictCursor)
        cur.execute(sql)
        return list(cur.fetchall())
    t.dicts = dicts
    return t


def settings(q) -> Dict[str, Any]:
    return dict(q("SHOW GLOBAL VARIABLES"))


def _status(q, like: str) -> Dict[str, str]:
    return dict(q(f"SHOW GLOBAL STATUS LIKE '{like}'"))


def availability(q, th) -> Result:
    up = int(_status(q, "Uptime")["Uptime"])
    ro, ver = q("SELECT @@read_only, VERSION()")[0]
    return "ok", round(up / 3600, 1), {"read_only": bool(int(ro)), "version": ver}


def version_support(q, th, today: Optional[date] = None) -> Result:
    ver, comment = q("SELECT VERSION(), @@version_comment")[0]
    m = re.match(r"(\d+)\.(\d+)", str(ver))
    major = f"{m.group(1)}.{m.group(2)}" if m else str(ver)
    mariadb = "mariadb" in f"{ver} {comment}".lower()
    table, base = (MARIADB_EOL, {"engine": "MariaDB", "version": ver}) if mariadb else (EOL, {"version": ver})
    key = (int(m.group(1)), int(m.group(2))) if m else None
    eol = table.get(key)
    if eol is None:
        old = key is not None and key < min(table)
        return ("crit" if old else "ok"), major, {**base, "note": "end-of-life date not in CAIVA's table"}
    days = (eol - (today or date.today())).days
    status = "crit" if days < 0 else ("warn" if days <= th["warn_days"] else "ok")
    return status, major, {**base, "end_of_life": eol.isoformat(), "days_left": days}


def connections(q, th) -> Result:
    used = int(_status(q, "Threads_connected")["Threads_connected"])
    mx = int(q("SELECT @@max_connections")[0][0])
    pct = round(100.0 * used / mx, 1)
    return _level(pct, th), pct, {"used": used, "max": mx}


def _first(row: Dict[str, Any], *names):
    return next((row[n] for n in names if n in row), None)


def replication_lag(q, th) -> Result:
    try:
        rows = q.dicts("SHOW REPLICA STATUS")
    except Exception:  # noqa: BLE001  (before MySQL 8.0.22 / MariaDB 10.5.1)
        rows = q.dicts("SHOW SLAVE STATUS")
    if not rows:
        return "n_a", None, {"note": "not a replica (lag is measured on the replica)"}
    reps, broken = [], False
    for r in rows:
        io = _first(r, "Replica_IO_Running", "Slave_IO_Running")
        sql = _first(r, "Replica_SQL_Running", "Slave_SQL_Running")
        broken |= io != "Yes" or sql != "Yes"
        reps.append({"channel": _first(r, "Channel_Name", "Connection_name") or "",
                     "source": _first(r, "Source_Host", "Master_Host"), "io_running": io, "sql_running": sql,
                     "lag_s": _first(r, "Seconds_Behind_Source", "Seconds_Behind_Master"),
                     # error numbers only: the message text quotes row values and SQL that mask() cannot clean
                     "last_io_errno": _first(r, "Last_IO_Errno"), "last_sql_errno": _first(r, "Last_SQL_Errno")})
    lags = [int(r["lag_s"]) for r in reps if r["lag_s"] is not None]
    worst = max(lags, default=None)
    if broken:
        status = "crit"
    elif worst is None:
        status = "warn"
    else:
        status = _level(worst, th)
    return status, worst, {"replicas": reps}


def buffer_pool_miss(q, th) -> Result:
    s = _status(q, "Innodb_buffer_pool_read%")
    req, disk = int(s.get("Innodb_buffer_pool_read_requests", 0)), int(s.get("Innodb_buffer_pool_reads", 0))
    if req < 10000:
        return "ok", None, {"note": "not enough activity yet"}
    miss = round(100.0 * disk / req, 2)
    return _level(miss, th), miss, {"read_requests": req, "disk_reads": disk}


_WAIT_SQL = ("SELECT r.trx_mysql_thread_id, p.USER, TIMESTAMPDIFF(SECOND, r.trx_wait_started, NOW()),"
             " b.trx_mysql_thread_id, LEFT(r.trx_query, 1000) FROM {waits} w"
             " JOIN information_schema.innodb_trx r ON r.trx_id = w.{req}"
             " JOIN information_schema.innodb_trx b ON b.trx_id = w.{blk}"
             " LEFT JOIN information_schema.processlist p ON p.ID = r.trx_mysql_thread_id ORDER BY 3 DESC LIMIT 50")


def blocking(q, th) -> Result:
    try:
        rows = q(_WAIT_SQL.format(waits="performance_schema.data_lock_waits", req="REQUESTING_ENGINE_TRANSACTION_ID",
                                  blk="BLOCKING_ENGINE_TRANSACTION_ID"))
    except Exception:  # noqa: BLE001  (MySQL 5.7 / MariaDB)
        rows = q(_WAIT_SQL.format(waits="information_schema.innodb_lock_waits", req="requesting_trx_id",
                                  blk="blocking_trx_id"))
    sessions: Dict[Any, Dict[str, Any]] = {}
    for pid, user, wait_s, blocker, query in rows:
        s = sessions.setdefault(pid, {"pid": pid, "user": user, "waiting_s": wait_s or 0, "blocked_by": [],
                                      "query": mask(query)})
        if blocker not in s["blocked_by"]:
            s["blocked_by"].append(blocker)
    worst = max((s["waiting_s"] for s in sessions.values()), default=0)
    return (_level(worst, th) if sessions else "ok"), len(sessions), {
        "longest_wait_s": worst, "sessions": list(sessions.values())[:20]}


def long_running(q, th) -> Result:
    """Running statements, plus idle sessions (Sleep) holding an InnoDB transaction open, older than warn."""
    w = int(th["warn"])
    rows = q("SELECT ID, USER, COMMAND, TIME, STATE, LEFT(INFO, 1000) FROM information_schema.processlist"
             " WHERE COMMAND NOT IN ('Sleep', 'Daemon', 'Binlog Dump', 'Binlog Dump GTID') AND USER <> 'system user'"
             f" AND ID <> CONNECTION_ID() AND TIME > {w}"
             " UNION ALL SELECT p.ID, p.USER, p.COMMAND, TIMESTAMPDIFF(SECOND, t.trx_started, NOW()),"
             " 'idle in transaction', NULL FROM information_schema.innodb_trx t"
             " JOIN information_schema.processlist p ON p.ID = t.trx_mysql_thread_id"
             f" WHERE p.COMMAND = 'Sleep' AND p.ID <> CONNECTION_ID() AND TIMESTAMPDIFF(SECOND, t.trx_started, NOW()) > {w}"
             " ORDER BY 4 DESC LIMIT 20")
    worst = max((int(r[3] or 0) for r in rows), default=0)
    return (_level(worst, th) if rows else "ok"), len(rows), {"longest_s": worst, "sessions": [
        {"pid": r[0], "user": r[1], "state": r[4] if r[2] == "Sleep" else (f"{r[2]}: {r[4]}" if r[4] else r[2]),
         "seconds": int(r[3] or 0), "query": mask(r[5])} for r in rows]}


def top_queries(q, th) -> Result:
    if not int(q("SELECT @@performance_schema")[0][0]):
        return "n_a", None, {"note": "enable performance_schema (performance_schema = ON, needs a restart) for query analytics"}
    # Timers are picoseconds: / 1e9 -> ms.
    rows = q("SELECT DIGEST, COUNT_STAR, SUM_TIMER_WAIT / 1000000000, AVG_TIMER_WAIT / 1000000000, SUM_ROWS_SENT,"
             " LEFT(DIGEST_TEXT, 1000), SUM_ROWS_EXAMINED FROM performance_schema.events_statements_summary_by_digest"
             " WHERE COUNT_STAR > 0 AND DIGEST_TEXT IS NOT NULL ORDER BY AVG_TIMER_WAIT DESC LIMIT 10")
    worst = round(float(rows[0][3]), 1) if rows else 0.0
    return _level(worst, th), worst, {"queries": [
        {"query_id": r[0], "calls": int(r[1]), "total_ms": round(float(r[2]), 1), "mean_ms": round(float(r[3]), 1),
         "rows": int(r[4] or 0), "query": mask(r[5]), **({"reads": _f(r, 6), "io_ms": None} if len(r) > 6 else {})} for r in rows]}


_LOCK = re.compile(r"^(RECORD LOCKS .*?index (\S+) of table (\S+)|TABLE LOCK table (\S+)).*?lock[_ ]mode (.+?)( waiting)?$")


def _lock(line: str) -> Optional[Tuple[str, str]]:
    m = _LOCK.match(line.strip())
    if not m:
        return None
    table = (m.group(3) or m.group(4)).replace("`", "")
    return (f"{table} ({m.group(2)})" if m.group(2) else table), m.group(5).strip()


def parse_innodb_deadlock(status_text: str) -> Optional[Dict[str, Any]]:
    """The LATEST DETECTED DEADLOCK section of SHOW ENGINE INNODB STATUS -> shared deadlock shape.
    Record dumps (which carry row data) are never read; query text is masked."""
    m = re.search(r"LATEST DETECTED DEADLOCK\n-+\n(.*?)\n-{4,}\n[A-Z /]+\n-{4,}", status_text, re.S)
    if not m:
        return None
    sec = m.group(1)
    tm = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", sec)
    parts = re.split(r"^\*\*\* \((\d+)\) TRANSACTION:\s*$", sec, flags=re.M)
    procs: Dict[str, Dict[str, Any]] = {}
    resources: Dict[str, Dict[str, Any]] = {}
    for num, block in zip(parts[1::2], parts[2::2]):
        lines = block.splitlines()
        pid, login, query, mode = f"trx {num}", None, [], None
        for i, line in enumerate(lines):
            t = re.match(r"MySQL thread id (\d+), OS thread handle \S+, query id \d+ (.*)", line)
            if t:
                pid = t.group(1)
                tok = t.group(2).split()
                tok = tok[1:]                                      # host
                if tok and re.match(r"^[\d.:a-fA-F]+$", tok[0]) and ("." in tok[0] or ":" in tok[0]):
                    tok = tok[1:]                                  # ip
                login = tok[0] if tok else None
                for nxt in lines[i + 1:]:
                    if nxt.startswith("*** "):
                        break
                    query.append(nxt)
            elif line.startswith("*** ("):
                mode = "holds" if "HOLDS THE LOCK" in line else "waits_for" if "WAITING FOR THIS LOCK" in line else None
            elif mode:
                lk = _lock(line)
                if lk:
                    res = resources.setdefault(lk[0], {"name": lk[0], "mode": lk[1], "held_by": [], "waited_by": []})
                    procs.setdefault(num, {}).setdefault(mode, []).append(lk[0])
                    res["held_by" if mode == "holds" else "waited_by"].append(pid)
                    mode = None
        p = procs.setdefault(num, {})
        p.update(id=pid, login=login, database=None, query=mask("\n".join(query).strip()))
    victim = re.search(r"\*\*\* WE ROLL BACK TRANSACTION \((\d+)\)", sec)
    processes = [{"id": p["id"], "login": p["login"], "database": p["database"], "query": p["query"],
                  "waits_for": p.get("waits_for", []), "holds": p.get("holds", [])} for p in procs.values()]
    return {"time": datetime.strptime(tm.group(1), "%Y-%m-%d %H:%M:%S").isoformat() if tm else None,
            "victim": procs[victim.group(1)]["id"] if victim and victim.group(1) in procs else None,
            "processes": processes, "resources": list(resources.values())}


def deadlocks(q, th) -> Result:
    """InnoDB keeps only the latest deadlock: warn when it happened within warn_hours."""
    text = q("SHOW ENGINE INNODB STATUS")[0][2]
    d = parse_innodb_deadlock(text or "")
    if d is None:
        return "ok", 0, {"deadlocks": [], "note": "no deadlock since the server started"}
    now = q("SELECT NOW()")[0][0]                                 # the status text uses server local time
    recent = d["time"] is not None and datetime.fromisoformat(d["time"]) >= now - timedelta(hours=th["warn_hours"])
    return ("warn" if recent else "ok"), (1 if recent else 0), {
        "deadlocks": [d], "note": "only the latest deadlock is kept; set innodb_print_all_deadlocks = ON to log every one"}


def database_size(q, th) -> Result:
    rows = q("SELECT table_schema, SUM(data_length + index_length) FROM information_schema.tables"
             " WHERE table_schema NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys')"
             " GROUP BY table_schema ORDER BY 2 DESC")
    total = sum(int(r[1] or 0) for r in rows)
    return "ok", round(total / 1024 ** 3, 2), {"databases": [{"name": r[0], "bytes": int(r[1] or 0)} for r in rows[:20]]}


_SYS_SCHEMAS = "('mysql', 'sys', 'performance_schema', 'information_schema')"


def schema(q) -> Dict[str, str]:
    """Signatures of tables (ordered column:type:nullable), indexes and routines (MD5 of the body)."""
    q("SET SESSION group_concat_max_len = 1048576")          # default 1024 would cut wide tables' signatures
    lim = f" LIMIT {MAX_OBJECTS + 1}"
    rows = list(q("SELECT CONCAT('table:', TABLE_SCHEMA, '.', TABLE_NAME), MD5(GROUP_CONCAT(CONCAT_WS(':', COLUMN_NAME,"
                  " COLUMN_TYPE, IS_NULLABLE) ORDER BY ORDINAL_POSITION SEPARATOR ',')) FROM information_schema.columns"
                  f" WHERE TABLE_SCHEMA NOT IN {_SYS_SCHEMAS} GROUP BY TABLE_SCHEMA, TABLE_NAME" + lim))
    rows += q("SELECT CONCAT('index:', TABLE_SCHEMA, '.', TABLE_NAME, '.', INDEX_NAME), MD5(GROUP_CONCAT(CONCAT_WS(':',"
              " SEQ_IN_INDEX, COALESCE(COLUMN_NAME, ''), NON_UNIQUE, INDEX_TYPE) ORDER BY SEQ_IN_INDEX SEPARATOR ','))"
              f" FROM information_schema.statistics WHERE TABLE_SCHEMA NOT IN {_SYS_SCHEMAS}"
              " GROUP BY TABLE_SCHEMA, TABLE_NAME, INDEX_NAME" + lim)
    rows += q("SELECT CONCAT('routine:', ROUTINE_SCHEMA, '.', ROUTINE_NAME, ':', ROUTINE_TYPE), MD5(COALESCE(ROUTINE_DEFINITION, ''))"
              f" FROM information_schema.routines WHERE ROUTINE_SCHEMA NOT IN {_SYS_SCHEMAS}" + lim)
    return capped(rows)


def advisors(q, th) -> Result:
    """Security / configuration rules (PMM Advisors style) from global variables and mysql.user."""
    v = {str(k).lower(): str(val) for k, val in q("SHOW GLOBAL VARIABLES")}
    off = lambda n: None if n not in v else v[n].upper() not in ("ON", "1")  # noqa: E731
    not_checked: List[str] = []
    try:
        # authentication_string is only compared with '' here: no hash leaves the server.
        accts = q("SELECT user, host, (authentication_string IS NULL OR authentication_string = '')"
                  " AND plugin NOT IN ('auth_socket', 'unix_socket', 'mysql_no_login') FROM mysql.user")
    except Exception:  # noqa: BLE001
        accts = None
        not_checked.append("accounts: grant SELECT on mysql.user")
    nopw = None if accts is None else [f"{u}@{h}" for u, h, e in accts if int(e or 0) or not u]
    root_any = None if accts is None else [f"{u}@{h}" for u, h, _ in accts if u == "root" and h == "%"]
    wild = None if accts is None else [f"{u}@{h}" for u, h, _ in accts if h == "%" and u != "root"]
    validate = any(k.startswith(("validate_password", "simple_password_check")) for k in v)
    return advise([
        rule("mysql_local_infile", "local_infile is ON", "medium", off("local_infile"),
             f"local_infile = {v.get('local_infile')}", "SET PERSIST local_infile = OFF"),
        rule("mysql_secure_transport", "Unencrypted connections allowed", "medium",
             None if "require_secure_transport" not in v else v["require_secure_transport"].upper() in ("ON", "1"),
             f"require_secure_transport = {v.get('require_secure_transport')}", "SET PERSIST require_secure_transport = ON"),
        rule("mysql_no_password", "Accounts without a password (or anonymous)", "high",
             None if nopw is None else not nopw, (nopw or [])[:20], "set a password or DROP USER for each listed account"),
        rule("mysql_root_any_host", "root may log in from any host", "high", None if root_any is None else not root_any,
             root_any, "restrict root to localhost: RENAME USER 'root'@'%' TO 'root'@'localhost'"),
        rule("mysql_any_host", "Accounts allowed from any host ('%')", "low", None if wild is None else not wild,
             (wild or [])[:20], "limit each account's host to the application subnets"),
        rule("mysql_validate_password", "No password strength component", "low", validate,
             "validate_password / simple_password_check variables", "INSTALL COMPONENT 'file://component_validate_password'"),
        rule("mysql_skip_name_resolve", "Host name resolution on connect", "low",
             None if "skip_name_resolve" not in v else v["skip_name_resolve"].upper() in ("ON", "1"),
             f"skip_name_resolve = {v.get('skip_name_resolve')}", "set skip_name_resolve = ON (grants by IP)"),
        rule("mysql_binlog_off", "Binary log is off (no point-in-time recovery)", "medium",
             None if "log_bin" not in v else v["log_bin"].upper() in ("ON", "1"), f"log_bin = {v.get('log_bin')}",
             "enable log_bin (needs a restart)"),
        rule("mysql_secure_file_priv", "secure_file_priv is empty (FILE can read / write anywhere)", "medium",
             None if "secure_file_priv" not in v else v["secure_file_priv"] not in ("",),
             f"secure_file_priv = {v.get('secure_file_priv')!r}", "set secure_file_priv to a dedicated directory or NULL"),
    ], not_checked)


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability":     ("Instance up", "hours up", availability, {}),
    "version_support":  ("Version still supported", "version", version_support, {"warn_days": 180}),
    "connections":      ("Connections vs. max_connections", "%", connections, {"warn": 80, "crit": 90}),
    "replication_lag":  ("Replication threads / lag", "seconds", replication_lag, {"warn": 60, "crit": 300}),
    "buffer_pool_miss": ("InnoDB buffer pool misses", "% of reads", buffer_pool_miss, {"warn": 1, "crit": 5}),
    "blocking":         ("Blocked transactions (wait seconds)", "sessions", blocking, {"warn": 30, "crit": 300}),
    "long_running":     ("Long-running statements (seconds)", "sessions", long_running, {"warn": 300, "crit": 1800}),
    "top_queries":      ("Slowest queries (avg ms)", "ms", top_queries, {"warn": 500, "crit": 5000}),
    "deadlocks":        ("Deadlock in the last 24 h", "deadlocks", deadlocks, {"warn_hours": 24}),
    "database_size":    ("Database size", "GB", database_size, {}),
    "advisors":         ("Security / configuration advisors", "failed rules", advisors, {}),
}


# Performance samples (see perf.py). Waits from performance_schema (picoseconds -> ms), ms waited per second.
# CPU / host memory are not exposed over SQL: perf.py adds them from hostmetrics (host login or local).
PERF_SUPPORTS = {"cpu": False, "memory": True, "waits": True, "io": True, "sessions": True}
PERF_WAITS_UNIT = "ms_per_s"
_PERF_STATUS = ("Threads_running", "Threads_connected", "Innodb_data_read", "Innodb_data_written", "Innodb_data_reads",
                "Innodb_data_writes", "Questions", "Innodb_buffer_pool_read_requests", "Innodb_buffer_pool_reads")


def perf(q) -> Dict[str, Any]:
    s = dict(q("SHOW GLOBAL STATUS WHERE Variable_name IN (" + ", ".join(f"'{n}'" for n in _PERF_STATUS) + ")"))
    try:
        waits = {str(e)[5:] if str(e).startswith("wait/") else str(e): float(ms) for e, ms in q(
            "SELECT EVENT_NAME, SUM_TIMER_WAIT / 1000000000 FROM performance_schema.events_waits_summary_global_by_event_name"
            " WHERE SUM_TIMER_WAIT > 0 AND EVENT_NAME <> 'idle' ORDER BY SUM_TIMER_WAIT DESC LIMIT 50")}
    except Exception:  # noqa: BLE001  (performance_schema off / no SELECT grant): the rest still counts
        waits = None
    g: Dict[str, Any] = {"active_sessions": s.get("Threads_running"), "total_sessions": s.get("Threads_connected")}
    c: Dict[str, Any] = {"read_bytes": s.get("Innodb_data_read"), "write_bytes": s.get("Innodb_data_written"),
                         "reads": s.get("Innodb_data_reads"), "writes": s.get("Innodb_data_writes"),
                         "xacts": s.get("Questions"), "cache_req": s.get("Innodb_buffer_pool_read_requests"),
                         "cache_miss": s.get("Innodb_buffer_pool_reads")}
    for sql, apply in (    # each optional: missing table / grant leaves that figure out, the rest still counts
        ("SELECT @@innodb_buffer_pool_size / 1048576", lambda r: g.__setitem__("bp_mb", float(r[0][0]))),
        ("SELECT COUNT(*), COALESCE(MAX(TIMESTAMPDIFF(SECOND, trx_wait_started, NOW())), 0)"
         " FROM information_schema.innodb_trx WHERE trx_state = 'LOCK WAIT'",
         lambda r: g.update(blocked=r[0][0], blocked_wait_s=float(r[0][1] or 0))),
        ("SELECT `COUNT` FROM information_schema.INNODB_METRICS WHERE NAME = 'lock_deadlocks'",
         lambda r: c.__setitem__("deadlocks", r[0][0] if r else None)),
        ("SELECT SUM(SUM_TIMER_WAIT) / 1000000000 FROM performance_schema.events_statements_summary_global_by_event_name",
         lambda r: c.__setitem__("exec_ms", r[0][0] if r else None)),
    ):
        try:
            apply(q(sql))
        except Exception:  # noqa: BLE001
            pass
    return {"gauges": g, "counters": c,
            "waits": waits, "waits_cumulative": True}


def run_checks(target, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, target, overrides, GRANT)


def running(q) -> List[Dict[str, Any]]:
    """Statements running now (DBA Dash "Running queries"): read-only, at most 50, query text masked."""
    rows = q("SELECT ID, USER, DB, COALESCE(NULLIF(STATE, ''), COMMAND), TIME, LEFT(INFO, 2000), HOST"
             " FROM information_schema.PROCESSLIST WHERE COMMAND NOT IN ('Sleep', 'Daemon', 'Binlog Dump')"
             " AND ID <> CONNECTION_ID() ORDER BY TIME DESC LIMIT 50")
    waits: Dict[str, str] = {}
    try:   # MySQL 8: who blocks whom
        waits = {str(w): str(b) for w, b in q(
            "SELECT r.PROCESSLIST_ID, b.PROCESSLIST_ID FROM performance_schema.data_lock_waits w"
            " JOIN performance_schema.threads r ON r.THREAD_ID = w.REQUESTING_THREAD_ID"
            " JOIN performance_schema.threads b ON b.THREAD_ID = w.BLOCKING_THREAD_ID")}
    except Exception:  # noqa: BLE001
        pass
    return [{"session": str(r[0]), "user": r[1], "database": r[2], "state": r[3],
             "duration_s": max(float(r[4]), 0.0) if r[4] is not None else None, "wait": None, "blocked_by": waits.get(str(r[0])),
             "query": mask(r[5], 500), "client": (r[6] or "").split(":")[0] or None, "program": None} for r in rows]
