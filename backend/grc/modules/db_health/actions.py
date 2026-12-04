"""Remediation actions (PerformanceMonitor / DBA Dash): the ONLY part of DB & Device Health that changes
anything on a target. Guard rails, all enforced server-side:

  * off by default: provider_config["db_health"]["actions_enabled"] must be switched on per login;
  * permission compliance:discover:execute (same as contacting a target at all);
  * typed confirmation: the request must repeat the login's name;
  * targets are integers / validated identifiers only, never free SQL;
  * every action is kept in provider_config["db_health"]["action_log"] (last 50) and in CAIVA's request
    audit log (POST);
  * the AI investigation may SUGGEST an action, a person always performs it.

The monitoring login is usually read-only; an action then fails with the database's own permission error
(e.g. Postgres needs pg_signal_backend), which is shown as is.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Callable, Dict, List

# engine -> action -> (label, description, fn(target, arg) -> str)
_INT = re.compile(r"^\d{1,10}$")


def _int(v: Any, what: str) -> int:
    if not _INT.match(str(v or "")):
        raise ValueError(f"{what} must be a number")
    return int(v)


def _pg(sql: str) -> Callable:
    def run(conn, arg):
        pid = _int(arg, "pid")
        conn.set_session(autocommit=True)
        cur = conn.cursor()
        cur.execute(sql, (pid,))
        ok = cur.fetchone()[0]
        return "done" if ok else "no such backend (already gone?)"
    return run


def _sql(template: str, what: str) -> Callable:
    def run(q, arg):
        n = _int(arg, what)
        cur = q.raw.cursor()
        cur.execute(template.format(n=n))
        return "done"
    return run


def _oracle_kill(q, arg):
    m = re.fullmatch(r"(\d{1,10}),(\d{1,10})", str(arg or "").replace(" ", ""))
    if not m:
        raise ValueError("Oracle needs 'sid,serial#'")
    q.raw.cursor().execute(f"ALTER SYSTEM KILL SESSION '{int(m.group(1))},{int(m.group(2))}' IMMEDIATE")
    return "done"


def _mssql_start_job(q, arg):
    name = str(arg or "").strip()
    if not re.fullmatch(r"[\w .\-\[\]()]{1,128}", name):
        raise ValueError("job name contains unsupported characters")
    rows = q("SELECT name FROM msdb.dbo.sysjobs WHERE name = %s", (name,))
    if not rows:
        raise ValueError("no SQL Server Agent job with that name")
    q.raw.cursor().execute("EXEC msdb.dbo.sp_start_job @job_name = %s", (name,))
    return "job started"


def _mongo_kill(t, arg):
    op = _int(arg, "opid")
    t.cmd("killOp", op=op)
    return "done"


def _redis_kill(t, arg):
    cid = _int(arg, "client id")
    t.execute_command("CLIENT", "KILL", "ID", cid)          # the Redis target is the redis-py client
    return "done"


ACTIONS: Dict[str, Dict[str, tuple]] = {
    "postgres_sql": {
        "cancel_query": ("Cancel query", "pg_cancel_backend(pid): stops the running statement, keeps the session", _pg("SELECT pg_cancel_backend(%s)")),
        "terminate_session": ("Terminate session", "pg_terminate_backend(pid): ends the session and rolls back its transaction", _pg("SELECT pg_terminate_backend(%s)")),
    },
    "mssql_sql": {
        "kill_session": ("Kill session", "KILL <spid>: ends the session and rolls back its transaction", _sql("KILL {n}", "spid")),
        "start_job": ("Start Agent job (e.g. a backup job)", "msdb.dbo.sp_start_job: runs an existing SQL Server Agent job now", _mssql_start_job),
    },
    "mysql_sql": {
        "kill_query": ("Kill query", "KILL QUERY <id>: stops the statement, keeps the connection", _sql("KILL QUERY {n}", "connection id")),
        "kill_session": ("Kill connection", "KILL <id>: ends the connection and rolls back its transaction", _sql("KILL {n}", "connection id")),
    },
    "oracle_sql": {
        "kill_session": ("Kill session", "ALTER SYSTEM KILL SESSION 'sid,serial#' IMMEDIATE", _oracle_kill),
    },
    "mongodb_db": {"kill_op": ("Kill operation", "killOp: stops one running operation", _mongo_kill)},
    "redis_db": {"client_kill": ("Disconnect client", "CLIENT KILL ID <id>", _redis_kill)},
}


def available(engine: str) -> List[Dict[str, str]]:
    return [{"action": k, "label": v[0], "description": v[1]} for k, v in ACTIONS.get(engine, {}).items()]


def perform(db, conn, action: str, target: Any, confirm: str, user: str) -> Dict[str, Any]:
    """Run one action after every guard; logs success and failure. Raises ValueError for guard failures."""
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from .service import ENGINES, settings
    from .service import guard
    s = settings(conn)
    entry = {"at": datetime.utcnow().isoformat() + "Z", "by": user, "action": str(action)[:64], "target": str(target)[:128]}
    try:
        if not s.get("actions_enabled"):
            raise ValueError("Actions are switched off for this login (Schedule and thresholds > Actions)")
        spec = ACTIONS.get(conn.integration_type, {}).get(action)
        if not spec:
            raise ValueError(f"'{action}' is not available for {conn.integration_type}")
        if (confirm or "").strip() != conn.connection_name:
            raise ValueError("Type the login's exact name to confirm")
        creds = resolve_credentials_for_connection(conn)
        guard(conn, creds)
        target_conn = ENGINES[conn.integration_type].connect(creds)
        try:
            entry["result"] = spec[2](target_conn, target)
            entry["ok"] = True
        finally:
            try:
                target_conn.close()
            except Exception:  # noqa: BLE001
                pass
    except ValueError as exc:      # refused by a guard: logged, then reported as 422
        entry["result"], entry["ok"] = str(exc).strip()[:300], False
        _log(db, conn, entry)
        raise
    except Exception as exc:  # noqa: BLE001 - unreachable / the database refused: report it, keep the log
        entry["result"], entry["ok"] = str(exc).strip()[:300], False
    _log(db, conn, entry)
    return entry


def _log(db, conn, entry: Dict[str, Any]) -> None:
    # ponytail: read-modify-write of provider_config can race a concurrent settings save; row lock if it matters
    cfg = dict(conn.provider_config or {})
    dh = dict(cfg.get("db_health") or {})
    dh["action_log"] = ([entry] + list(dh.get("action_log") or []))[:50]
    cfg["db_health"] = dh
    conn.provider_config = cfg
    db.commit()


def suggest(engine: str, check: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Actions the investigation may propose for a check (a person must still click and confirm)."""
    det = check.get("detail") or {}
    out: List[Dict[str, Any]] = []
    sessions = det.get("sessions") or []
    if check.get("key") in ("blocking", "long_running") and sessions:
        s0 = sessions[0]
        tgt = s0.get("pid") or s0.get("spid") or s0.get("id") or s0.get("session_id")
        if engine == "oracle_sql" and s0.get("sid") is not None and s0.get("serial") is not None:
            tgt = f"{s0['sid']},{s0['serial']}"
        act = {"postgres_sql": "cancel_query", "mysql_sql": "kill_query", "mssql_sql": "kill_session",
               "oracle_sql": "kill_session"}.get(engine)
        if act and tgt is not None:
            out.append({"action": act, "target": str(tgt), "why": "the longest-waiting / longest-running session in the evidence"})
    if check.get("key") == "long_running" and engine == "mongodb_db":
        ops = det.get("ops") or []
        if ops and ops[0].get("opid") is not None:
            out.append({"action": "kill_op", "target": str(ops[0]["opid"]), "why": "the longest-running operation"})
    return out
