"""PostgreSQL health checks. Every query is read-only and works with the `pg_monitor` role.

Each check is `fn(q, th) -> (status, value, detail)`:
  q(sql) -> rows   runs one read-only query (5 s statement timeout)
  th               this check's thresholds (defaults below, overridable per connection)
A check that raises is recorded as `error` (or `n_a` when the login lacks a grant) and never
stops the other checks.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

Result = Tuple[str, Any, Dict[str, Any]]

# Community end-of-life dates (https://www.postgresql.org/support/versioning/).
EOL = {12: date(2024, 11, 21), 13: date(2025, 11, 13), 14: date(2026, 11, 12), 15: date(2027, 11, 11),
       16: date(2028, 11, 9), 17: date(2029, 11, 8), 18: date(2030, 11, 14)}


from .engine import level as _level, mask, run_catalogue


def connect(creds: Dict[str, Any]):
    from grc.modules.asset_discovery.services.platform_collectors.postgres import connect as pg_connect
    return pg_connect(creds)


def settings(conn) -> Dict[str, Any]:
    cur = conn.cursor()
    cur.execute("SELECT name, setting FROM pg_settings")
    return dict(cur.fetchall())


# --- helpers shared by every engine's schema() and advisors (ponytail: move to engine.py when it is free to edit)

MAX_OBJECTS = 20000


def capped(pairs: Iterable[Tuple[Any, Any]]) -> Dict[str, str]:
    """[(object_key, signature)] -> schema map, sorted and capped at MAX_OBJECTS ("__truncated__" marks the cap).
    Only object names and hashes / DDL timestamps go in: never row data."""
    items = sorted((str(k), "" if v is None else str(v)) for k, v in pairs)
    out = dict(items[:MAX_OBJECTS])
    if len(items) > MAX_OBJECTS:
        out["__truncated__"] = f"{len(items)}+ objects, only the first {MAX_OBJECTS} are tracked"
    return out


def rule(rid: str, title: str, severity: str, passed: Optional[bool], evidence: Any, fix: str) -> Optional[Dict[str, Any]]:
    """One advisor rule; passed=None (could not tell) drops the rule."""
    if passed is None:
        return None
    return {"id": rid, "title": title, "severity": severity, "passed": bool(passed), "evidence": evidence, "fix": fix}


def advise(rules: List[Optional[Dict[str, Any]]], not_checked: Optional[List[str]] = None) -> Result:
    """Advisor rules -> (status, failed count, detail): crit on a failed high rule, warn on a failed medium one."""
    rules = [r for r in rules if r]
    failed = {r["severity"] for r in rules if not r["passed"]}
    status = "crit" if "high" in failed else ("warn" if "medium" in failed else "ok")
    detail: Dict[str, Any] = {"rules": rules}
    if not_checked:
        detail["not_checked"] = not_checked
    return status, sum(not r["passed"] for r in rules), detail


def _cursor_q(conn) -> Callable[[str], list]:
    """q(sql) -> rows on one cursor, 5 s per statement."""
    cur = conn.cursor()
    cur.execute("SET statement_timeout = 5000")

    def q(sql: str) -> list:
        cur.execute(sql)
        return cur.fetchall()
    return q


_EXCL = ("{ns} NOT IN ('pg_catalog', 'information_schema') AND {ns} NOT LIKE 'pg\\_toast%'"
         " AND {ns} NOT LIKE 'pg\\_temp%'")


def schema(conn) -> Dict[str, str]:
    """Object signatures of the connected database (DBA Dash style schema change tracking). pg_catalog is
    used instead of information_schema.columns: the latter hides tables the login has no privilege on."""
    q = _cursor_q(conn)
    ex, lim = _EXCL.format(ns="n.nspname"), f" LIMIT {MAX_OBJECTS + 1}"
    rows: List[Tuple[Any, Any]] = []
    rows += q("SELECT 'table:' || n.nspname || '.' || c.relname, md5(string_agg(a.attname || ':' ||"
              " format_type(a.atttypid, a.atttypmod) || ':' || CASE WHEN a.attnotnull THEN 'NO' ELSE 'YES' END,"
              " ',' ORDER BY a.attnum)) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
              " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
              f" WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND {ex} GROUP BY 1" + lim)
    rows += q("SELECT 'index:' || schemaname || '.' || indexname, md5(indexdef) FROM pg_indexes"
              f" WHERE {_EXCL.format(ns='schemaname')}" + lim)
    rows += q("SELECT 'function:' || n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')',"
              " md5(coalesce(p.prosrc, '')) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
              f" WHERE {ex}" + lim)
    rows += q("SELECT 'role:' || r.rolname, md5(concat_ws(':', r.rolsuper, r.rolinherit, r.rolcreaterole, r.rolcreatedb,"
              " r.rolcanlogin, r.rolreplication, r.rolbypassrls, (SELECT string_agg(b.rolname, ',' ORDER BY b.rolname)"
              " FROM pg_auth_members m JOIN pg_roles b ON b.oid = m.roleid WHERE m.member = r.oid)))"
              " FROM pg_roles r WHERE r.rolname NOT LIKE 'pg\\_%'" + lim)
    rows += q("SELECT 'grants:' || n.nspname || '.' || c.relname, md5(c.relacl::text) FROM pg_class c"
              " JOIN pg_namespace n ON n.oid = c.relnamespace"
              f" WHERE c.relacl IS NOT NULL AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S') AND {ex}" + lim)
    return capped(rows)


def _since_reset_days(q) -> float:
    reset = q("SELECT extract(epoch FROM now() - coalesce(min(stats_reset), pg_postmaster_start_time())) / 86400"
              " FROM pg_stat_database")[0][0]
    return max(float(reset or 0), 1 / 24)


def availability(q, th) -> Result:
    up_h, standby = q("SELECT extract(epoch FROM now() - pg_postmaster_start_time()) / 3600, pg_is_in_recovery()")[0]
    return "ok", round(float(up_h), 1), {"role": "standby" if standby else "primary"}


def version_support(q, th, today: Optional[date] = None) -> Result:
    major = int(q("SHOW server_version_num")[0][0]) // 10000
    eol = EOL.get(major)
    if eol is None:
        return ("crit" if major < min(EOL) else "ok"), major, {"note": "end-of-life date not in CAIVA's table"}
    days = (eol - (today or date.today())).days
    status = "crit" if days < 0 else ("warn" if days <= th["warn_days"] else "ok")
    return status, major, {"end_of_life": eol.isoformat(), "days_left": days}


def connections(q, th) -> Result:
    used, mx = q("SELECT count(*), current_setting('max_connections')::int FROM pg_stat_activity")[0]
    pct = round(100.0 * used / mx, 1)
    return _level(pct, th), pct, {"used": used, "max": mx}


def blocking(q, th) -> Result:
    rows = q("SELECT pid, usename, extract(epoch FROM now() - query_start)::int, pg_blocking_pids(pid), left(query, 1000)"
             " FROM pg_stat_activity WHERE cardinality(pg_blocking_pids(pid)) > 0 ORDER BY 3 DESC LIMIT 20")
    worst = max((r[2] or 0 for r in rows), default=0)
    return (_level(worst, th) if rows else "ok"), len(rows), {
        "longest_wait_s": worst,
        "sessions": [{"pid": r[0], "user": r[1], "waiting_s": r[2], "blocked_by": list(r[3]), "query": mask(r[4])} for r in rows]}


def long_running(q, th) -> Result:
    rows = q("SELECT pid, usename, state, extract(epoch FROM now() - coalesce(xact_start, query_start))::int, left(query, 1000)"
             " FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()"
             " AND state IN ('active', 'idle in transaction', 'idle in transaction (aborted)')"
             f" AND now() - coalesce(xact_start, query_start) > make_interval(secs => {int(th['warn'])})"
             " ORDER BY 4 DESC LIMIT 20")
    worst = max((r[3] or 0 for r in rows), default=0)
    return (_level(worst, th) if rows else "ok"), len(rows), {
        "longest_s": worst,
        "sessions": [{"pid": r[0], "user": r[1], "state": r[2], "seconds": r[3], "query": mask(r[4])} for r in rows]}


def wraparound(q, th) -> Result:
    name, age = q("SELECT datname, age(datfrozenxid) FROM pg_database ORDER BY 2 DESC LIMIT 1")[0]
    pct = round(100.0 * age / 2_000_000_000, 1)   # Postgres stops writes near 2^31 transactions
    return _level(pct, th), pct, {"database": name, "xid_age": age}


def replication_lag(q, th) -> Result:
    if q("SELECT pg_is_in_recovery()")[0][0]:
        # Everything received is replayed -> caught up, even if the primary has been idle for hours.
        lag, caught_up = q("SELECT extract(epoch FROM now() - pg_last_xact_replay_timestamp())::int,"
                           " pg_last_wal_receive_lsn() IS NOT DISTINCT FROM pg_last_wal_replay_lsn()")[0]
        if caught_up:
            return "ok", 0, {"role": "standby", "note": "all received WAL is replayed"}
        if lag is None:
            return "warn", None, {"role": "standby", "note": "nothing replayed yet"}
        return _level(lag, th), lag, {"role": "standby"}
    rows = q("SELECT client_addr::text, state, extract(epoch FROM replay_lag)::int FROM pg_stat_replication")
    # A replica that disconnected disappears from pg_stat_replication but leaves its slot inactive:
    # that is broken replication, not "no replication".
    dead = [r[0] for r in q("SELECT slot_name FROM pg_replication_slots WHERE NOT active AND slot_type = 'physical'")]
    if dead:
        return "crit", None, {"role": "primary", "inactive_slots": dead, "note": "replica(s) disconnected: slot inactive",
                              "replicas": [{"client": r[0], "state": r[1], "lag_s": r[2]} for r in rows]}
    if not rows:
        return "n_a", None, {"note": "no replication configured"}
    worst = max((r[2] or 0 for r in rows), default=0)
    return _level(worst, th), worst, {"role": "primary",
                                      "replicas": [{"client": r[0], "state": r[1], "lag_s": r[2]} for r in rows]}


def dead_tuples(q, th) -> Result:
    rows = q("SELECT schemaname || '.' || relname, n_dead_tup, n_live_tup,"
             " round(100.0 * n_dead_tup / greatest(n_live_tup + n_dead_tup, 1), 1), last_autovacuum"
             " FROM pg_stat_user_tables WHERE n_dead_tup >= 10000 ORDER BY 4 DESC LIMIT 10")
    worst = float(rows[0][3]) if rows else 0.0
    return _level(worst, th), worst, {"tables": [
        {"table": r[0], "dead": r[1], "live": r[2], "dead_pct": float(r[3]),
         "last_autovacuum": r[4].isoformat() if r[4] else None} for r in rows]}


def wal_archiving(q, th) -> Result:
    if q("SELECT current_setting('archive_mode')")[0][0] == "off":
        return "n_a", None, {"note": "archive_mode is off: point-in-time recovery is not possible"}
    archived, failed, last_ok, last_fail = q(
        "SELECT archived_count, failed_count, last_archived_time, last_failed_time FROM pg_stat_archiver")[0]
    failing = bool(last_fail and (not last_ok or last_fail > last_ok))
    return ("crit" if failing else "ok"), failed, {
        "archived": archived, "last_archived": last_ok.isoformat() if last_ok else None,
        "last_failed": last_fail.isoformat() if last_fail else None}


def top_queries(q, th) -> Result:
    """Slowest statements by mean time from pg_stat_statements. Postgres stores them normalised
    ($1, $2 ...), so no literal values (customer data) are read or stored."""
    if not q("SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'"):
        return "n_a", None, {"note": "enable it for query analytics: shared_preload_libraries = 'pg_stat_statements' "
                                     "and CREATE EXTENSION pg_stat_statements"}
    cols = {r[0] for r in q("SELECT attname FROM pg_attribute WHERE attrelid = 'pg_stat_statements'::regclass")}
    total, mean = ("total_exec_time", "mean_exec_time") if "total_exec_time" in cols else ("total_time", "mean_time")
    rt = "shared_blk_read_time" if "shared_blk_read_time" in cols else "blk_read_time"   # renamed in PG17
    rows = q(f"SELECT queryid::text, calls, round({total}::numeric, 1), round({mean}::numeric, 1), rows, left(query, 1000),"
             f" shared_blks_read, round({rt}::numeric, 1)"
             f" FROM pg_stat_statements WHERE calls > 0 ORDER BY {mean} DESC LIMIT 10")
    worst = float(rows[0][3]) if rows else 0.0
    return _level(worst, th), worst, {"queries": [
        {"queryid": r[0], "calls": r[1], "total_ms": float(r[2]), "mean_ms": float(r[3]), "rows": r[4], "query": mask(r[5]),
         **({"reads": _f(r, 6), "io_ms": _f(r, 7)} if len(r) > 6 else {})}
        for r in rows]}


def _f(row, i: int) -> Optional[float]:
    """Optional trailing numeric column (I/O counters) -> float or None."""
    return float(row[i]) if len(row) > i and row[i] is not None else None


_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})")
_WAIT = re.compile(r"Process (\d+) waits for (\S+) on (.+?); blocked by process (\d+)\.")
_PROC = re.compile(r"^\s*Process (\d+): (.*)$")
LOG_TAIL = 2 * 1024 * 1024


def parse_log_deadlocks(text: str) -> List[Dict[str, Any]]:
    """'deadlock detected' blocks of a stderr-format server log -> shared deadlock shape, newest first.
    The process that logged the ERROR was cancelled, so it is the victim. Query text is masked."""
    lines = text.splitlines()
    out = []
    for i, line in enumerate(lines):
        if "ERROR:" not in line or "deadlock detected" not in line:
            continue
        tm, me = _TS.match(line), re.search(r"\[(\d+)\]", line)
        body: List[str] = []
        for nxt in lines[i + 1:i + 200]:
            if "DETAIL:" in nxt and not body:
                body.append(nxt.split("DETAIL:", 1)[1])
            elif body and nxt[:1] in ("\t", " ") and not _TS.match(nxt):
                body.append(nxt)                              # DETAIL continuation lines are tab-indented
            elif body or _TS.match(nxt):
                break
        resources: Dict[str, Dict[str, Any]] = {}
        procs: Dict[str, Dict[str, Any]] = {}

        def proc(pid: str) -> Dict[str, Any]:
            return procs.setdefault(pid, {"id": pid, "query": None, "waits_for": [], "holds": []})
        cur, sql = None, []
        for x in body + ["Process 0: "]:                      # sentinel flushes the last query
            w, m = _WAIT.search(x), _PROC.match(x)
            if w:
                a, mode, res, b = w.groups()
                r = resources.setdefault(res, {"name": res, "mode": mode, "held_by": [], "waited_by": []})
                r["waited_by"].append(a)
                r["held_by"].append(b)
                proc(a)["waits_for"].append(res)
                proc(b)["holds"].append(res)
            elif m:
                if cur:
                    proc(cur)["query"] = mask("\n".join(sql).strip())
                cur, sql = m.group(1), [m.group(2)]
            elif cur:
                sql.append(x.strip())
        procs.pop("0", None)
        out.append({"time": tm.group(1).replace(" ", "T") if tm else None, "victim": me.group(1) if me else None,
                    "processes": list(procs.values()), "resources": list(resources.values())})
    return out[::-1]


def _log_deadlocks(q) -> Dict[str, Any]:
    hint = "grant pg_read_server_files to see statements (and set log_lock_waits = on)"
    try:
        allowed = q("SELECT pg_has_role(current_user, 'pg_read_server_files', 'member')"
                    " OR (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)")[0][0]
    except Exception:  # noqa: BLE001  (PostgreSQL < 11 has no pg_read_server_files)
        allowed = False
    if not allowed:
        return {"note": hint}
    try:
        path = q("SELECT pg_current_logfile()")[0][0]
        if not path:
            return {"note": "logging_collector is off: there is no server log file to read"}
        lit = path.replace("'", "''")
        text = q(f"SELECT pg_read_file('{lit}', greatest(coalesce((SELECT size FROM pg_ls_logdir()"
                 f" WHERE name = '{lit.rsplit('/', 1)[-1]}'), 0) - {LOG_TAIL}, 0), {LOG_TAIL})")[0][0]
    except Exception as exc:  # noqa: BLE001  (statements are a bonus: the count still stands)
        return {"note": f"server log not readable: {str(exc).strip()[:200]}"}
    found = parse_log_deadlocks(text or "")
    return {"deadlocks": found[:10], "log_file": path,
            "note": "" if found else "no deadlock in the last 2 MB of the current server log"}


def deadlocks(q, th) -> Result:
    """Deadlocks per day since statistics were reset; the statements come from the current server log when
    the login may read it (pg_read_server_files or superuser)."""
    n = int(q("SELECT coalesce(sum(deadlocks), 0) FROM pg_stat_database")[0][0])
    per_day = round(n / _since_reset_days(q), 2)
    detail: Dict[str, Any] = {"deadlocks_total": n, "note": ""}
    if n:
        detail.update(_log_deadlocks(q))
    return _level(per_day, th), per_day, detail


_ADV_SETTINGS = ("ssl", "password_encryption", "log_connections", "listen_addresses", "track_counts", "fsync", "autovacuum")


def _is(s: Dict[str, str], name: str, good: str) -> Optional[bool]:
    return None if name not in s else s[name] == good


def advisors(q, th) -> Result:
    """Security / configuration rules (PMM Advisors style) from settings and catalogs."""
    s = dict(q("SELECT name, setting FROM pg_settings WHERE name IN (" + ", ".join(f"'{n}'" for n in _ADV_SETTINGS) + ")"))
    supers = [r[0] for r in q("SELECT rolname FROM pg_roles WHERE rolsuper AND rolcanlogin AND rolname <> 'postgres'")]
    public_create = q("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'public')"
                      " AND has_schema_privilege('public', 'public', 'CREATE')")[0][0]
    not_checked: List[str] = []
    try:
        trust: Optional[List[str]] = [" ".join(str(c) for c in r) for r in q(
            "SELECT type, array_to_string(database, ','), array_to_string(user_name, ',') FROM pg_hba_file_rules"
            " WHERE auth_method = 'trust' AND type <> 'local'")]
    except Exception:  # noqa: BLE001  (superuser / pg_read_all_settings only)
        trust = None
        not_checked.append("pg_hba.conf trust rules: pg_hba_file_rules is not readable by this login")
    listen = s.get("listen_addresses")
    listen_all = (listen or "").strip() in ("*", "0.0.0.0", "::")
    return advise([
        rule("pg_ssl_off", "SSL is off", "high", _is(s, "ssl", "on"), f"ssl = {s.get('ssl')}",
             "configure ssl_cert_file / ssl_key_file and set ssl = on"),
        rule("pg_password_md5", "Passwords hashed with MD5", "medium",
             None if "password_encryption" not in s else s["password_encryption"] not in ("md5", "on"),
             f"password_encryption = {s.get('password_encryption')}",
             "set password_encryption = 'scram-sha-256', reset passwords, use scram-sha-256 in pg_hba.conf"),
        rule("pg_extra_superusers", "Login roles with superuser other than postgres", "high", not supers, supers[:20],
             "ALTER ROLE ... NOSUPERUSER; grant pg_monitor or specific privileges instead"),
        rule("pg_trust_remote", "Remote 'trust' authentication while listening on all interfaces", "high",
             None if trust is None else not (trust and listen_all),
             {"listen_addresses": listen, "trust_rules": (trust or [])[:20]},
             "replace trust with scram-sha-256 in every host rule of pg_hba.conf"),
        rule("pg_listen_all", "Listening on all interfaces", "low", None if listen is None else not listen_all,
             f"listen_addresses = {listen}", "listen only on the interfaces clients use and firewall the port"),
        rule("pg_public_create", "PUBLIC may CREATE in schema public", "medium", not public_create,
             "has_schema_privilege('public', 'public', 'CREATE')",
             "REVOKE CREATE ON SCHEMA public FROM PUBLIC (the default since PostgreSQL 15)"),
        rule("pg_log_connections", "Connections are not logged", "low", _is(s, "log_connections", "on"),
             f"log_connections = {s.get('log_connections')}", "set log_connections = on (and log_disconnections)"),
        rule("pg_track_counts", "track_counts is off (autovacuum cannot work)", "medium", _is(s, "track_counts", "on"),
             f"track_counts = {s.get('track_counts')}", "set track_counts = on"),
        rule("pg_autovacuum", "autovacuum is off", "medium", _is(s, "autovacuum", "on"),
             f"autovacuum = {s.get('autovacuum')}", "set autovacuum = on"),
        rule("pg_fsync", "fsync is off (a crash can corrupt data)", "high", _is(s, "fsync", "on"),
             f"fsync = {s.get('fsync')}", "set fsync = on"),
    ], not_checked)


def cache_hit(q, th) -> Result:
    hit, read = q("SELECT coalesce(sum(blks_hit), 0), coalesce(sum(blks_read), 0) FROM pg_stat_database")[0]
    total = int(hit) + int(read)
    if total < 10000:
        return "ok", None, {"note": "not enough activity yet"}
    miss = round(100.0 * int(read) / total, 2)
    return _level(miss, th), miss, {"hit_pct": round(100 - miss, 2)}


def temp_files(q, th) -> Result:
    total = int(q("SELECT coalesce(sum(temp_bytes), 0) FROM pg_stat_database")[0][0])
    gb_day = round(total / 1024 ** 3 / _since_reset_days(q), 2)
    return _level(gb_day, th), gb_day, {"note": "queries spilling sorts / hashes to disk: raise work_mem or fix the query" if gb_day else ""}


def invalid_indexes(q, th) -> Result:
    rows = q("SELECT n.nspname || '.' || c.relname, t.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid"
             " JOIN pg_class t ON t.oid = i.indrelid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE NOT i.indisvalid")
    return _level(len(rows), th), len(rows), {"indexes": [{"index": r[0], "table": r[1]} for r in rows[:50]]}


def database_size(q, th) -> Result:
    rows = q("SELECT datname, pg_database_size(datname) FROM pg_database WHERE datallowconn ORDER BY 2 DESC")
    total = sum(r[1] for r in rows)
    return "ok", round(total / 1024 ** 3, 2), {"databases": [{"name": r[0], "bytes": r[1]} for r in rows[:20]]}


# key -> (label, unit, fn, default thresholds). Order is display order.
CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability":    ("Instance up", "hours up", availability, {}),
    "version_support": ("Version still supported", "major", version_support, {"warn_days": 180}),
    "connections":     ("Connections vs. max_connections", "%", connections, {"warn": 80, "crit": 90}),
    "blocking":        ("Blocked sessions (wait seconds)", "sessions", blocking, {"warn": 30, "crit": 300}),
    "long_running":    ("Long-running / idle-in-transaction (seconds)", "sessions", long_running, {"warn": 300, "crit": 1800}),
    "wraparound":      ("Transaction ID wraparound", "% of limit", wraparound, {"warn": 50, "crit": 75}),
    "replication_lag": ("Replication lag", "seconds", replication_lag, {"warn": 60, "crit": 300}),
    "dead_tuples":     ("Dead rows (vacuum health)", "% dead", dead_tuples, {"warn": 20, "crit": 50}),
    "wal_archiving":   ("WAL archiving", "failures", wal_archiving, {}),
    "top_queries":     ("Slowest queries (mean ms)", "ms", top_queries, {"warn": 500, "crit": 5000}),
    "deadlocks":       ("Deadlocks per day", "per day", deadlocks, {"warn": 1, "crit": 10}),
    "cache_hit":       ("Buffer cache misses", "% of reads", cache_hit, {"warn": 5, "crit": 15}),
    "temp_files":      ("Temp files written", "GB / day", temp_files, {"warn": 5, "crit": 50}),
    "invalid_indexes": ("Invalid indexes", "indexes", invalid_indexes, {"warn": 1, "crit": 5}),
    "database_size":   ("Database size", "GB", database_size, {}),
    "advisors":        ("Security / configuration advisors", "failed rules", advisors, {}),
}


# Performance samples (see perf.py). CPU and memory are not exposed by SQL; waits are sessions per wait type now.
# CPU / host memory are not exposed over SQL: perf.py adds them from hostmetrics (host login or local).
PERF_SUPPORTS = {"cpu": False, "memory": True, "waits": True, "io": True, "sessions": True}
PERF_WAITS_UNIT = "sessions"


def perf(conn) -> Dict[str, Any]:
    conn.set_session(readonly=True, autocommit=True)
    q = _cursor_q(conn)
    active, total = q("SELECT count(*) FILTER (WHERE state = 'active'), count(*) FROM pg_stat_activity"
                      " WHERE backend_type = 'client backend'")[0]
    waits = dict(q("SELECT wait_event_type, count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'"
                   " AND state = 'active' AND wait_event_type IS NOT NULL AND pid <> pg_backend_pid() GROUP BY 1"))
    # blk_read_time / blk_write_time stay 0 unless track_io_timing = on
    reads, read_ms, write_ms, xacts, block = q(
        "SELECT coalesce(sum(blks_read), 0), coalesce(sum(blk_read_time), 0), coalesce(sum(blk_write_time), 0),"
        " coalesce(sum(xact_commit + xact_rollback), 0), current_setting('block_size')::int FROM pg_stat_database")[0]
    reads = float(reads)
    hits, deadlocks = q("SELECT coalesce(sum(blks_hit), 0), coalesce(sum(deadlocks), 0) FROM pg_stat_database")[0]
    blocked, blocked_wait = q(
        "SELECT count(*), coalesce(max(extract(epoch FROM now() - state_change)), 0) FROM pg_stat_activity"
        " WHERE cardinality(pg_blocking_pids(pid)) > 0")[0]
    bp_mb = q("SELECT setting::bigint * current_setting('block_size')::bigint / 1048576.0 FROM pg_settings"
              " WHERE name = 'shared_buffers'")
    counters = {"reads": reads, "read_bytes": reads * int(block or 8192), "read_ms": float(read_ms),
                "write_ms": float(write_ms), "xacts": float(xacts), "deadlocks": float(deadlocks),
                "cache_req": float(hits) + reads, "cache_miss": reads}
    try:   # PostgreSQL 16+: writes per backend type (older versions: no write figures)
        wb, wn = q("SELECT coalesce(sum(writes * op_bytes), 0), coalesce(sum(writes), 0) FROM pg_stat_io")[0]
        counters.update({"write_bytes": float(wb), "writes": float(wn)})
    except Exception:  # noqa: BLE001
        pass
    try:   # needs pg_stat_statements (also used by the Slowest queries check)
        col = "total_exec_time" if int(q("SHOW server_version_num")[0][0]) >= 130000 else "total_time"
        counters["exec_ms"] = float(q(f"SELECT coalesce(sum({col}), 0) FROM pg_stat_statements")[0][0])
    except Exception:  # noqa: BLE001
        pass
    return {"gauges": {"active_sessions": active, "total_sessions": total, "blocked": blocked,
                       "blocked_wait_s": round(float(blocked_wait), 1) if blocked else 0,
                       "bp_mb": float(bp_mb[0][0]) if bp_mb else None},
            "counters": counters, "waits": {k: int(v) for k, v in waits.items()}, "waits_cumulative": False}


def run_checks(conn, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    """Run every check on an open psycopg2 connection: read-only session, 5 s per statement."""
    conn.set_session(readonly=True, autocommit=True)
    q = _cursor_q(conn)
    return run_catalogue(CHECKS, q, overrides, "grant pg_monitor to the monitoring login")


def running(conn) -> List[Dict[str, Any]]:
    """Statements running now (DBA Dash "Running queries"): read-only, at most 50, query text masked."""
    conn.set_session(readonly=True, autocommit=True)
    q = _cursor_q(conn)
    rows = q("WITH a AS (SELECT *, pg_blocking_pids(pid) AS blockers FROM pg_stat_activity"
             " WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()),"
             " b AS (SELECT DISTINCT unnest(blockers) AS pid FROM a)"
             " SELECT pid, usename, datname, state,"
             " greatest(extract(epoch FROM now() - CASE WHEN state = 'active' THEN query_start ELSE state_change END), 0) AS dur,"
             " nullif(concat_ws(': ', wait_event_type, wait_event), ''), blockers, left(query, 2000),"
             " client_addr::text, application_name FROM a"
             " WHERE state = 'active' OR pid IN (SELECT pid FROM b)"
             " OR (state LIKE 'idle in transaction%' AND state_change < now() - interval '30 seconds')"
             " ORDER BY dur DESC NULLS LAST LIMIT 50")
    return [{"session": str(r[0]), "user": r[1], "database": r[2], "state": r[3],
             "duration_s": round(float(r[4]), 1) if r[4] is not None else None, "wait": r[5],
             "blocked_by": ", ".join(str(x) for x in (r[6] or [])) or None, "query": mask(r[7], 500),
             "client": r[8], "program": r[9]} for r in rows]
