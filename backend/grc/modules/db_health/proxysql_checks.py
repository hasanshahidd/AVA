"""ProxySQL health checks (PMM style) over the admin interface (default port 6032). Only stats_* and runtime_*
tables are read; stats_mysql_query_digest_reset (which clears the digest on read) is never touched.

Integration type "proxysql_db"; credential keys proxysql_host, proxysql_port, proxysql_username, proxysql_password.
Each check is `fn(q, th) -> (status, value, detail)` with q(sql) -> rows (see engine.py).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from .engine import level as _level, mask, run_catalogue, sql_target

Result = Tuple[str, Any, Dict[str, Any]]
GRANT = "use an admin-admin_credentials or admin-stats_credentials user"


def connect(creds: Dict[str, Any]):
    import pymysql  # type: ignore
    host, user = creds.get("proxysql_host"), creds.get("proxysql_username")
    if not host or not user:
        raise RuntimeError("ProxySQL host and username are required")
    # No autocommit / SET SESSION: the admin interface does not support them; timeouts bound every call.
    conn = pymysql.connect(host=host, port=int(creds.get("proxysql_port") or 6032), user=user,
                           password=creds.get("proxysql_password"), connect_timeout=10, read_timeout=10)
    return sql_target(conn)


def settings(q) -> Dict[str, Any]:
    return dict(q("SELECT variable_name, variable_value FROM runtime_global_variables"))


def availability(q, th) -> Result:
    up = q("SELECT Variable_Value FROM stats_mysql_global WHERE Variable_Name = 'ProxySQL_Uptime'")
    return "ok", round(int(up[0][0]) / 3600, 1) if up else None, {}


def version_support(q, th) -> Result:
    rows = q("SELECT variable_value FROM runtime_global_variables WHERE variable_name = 'admin-version'")
    ver = str(rows[0][0]) if rows else ""
    if ver.startswith("1."):
        return "warn", ver, {"version": ver, "note": "ProxySQL 1.x is no longer maintained: upgrade to 2.x"}
    return "ok", ver, {"version": ver, "note": "end-of-life date not in CAIVA's table"}


def backends(q, th) -> Result:
    """runtime_mysql_servers: SHUNNED (failing health checks) and OFFLINE_SOFT (drained) warn; anything
    else not ONLINE (OFFLINE_HARD) is crit."""
    rows = q("SELECT hostgroup_id, hostname, port, status FROM runtime_mysql_servers")
    bad = [{"hostgroup": r[0], "host": r[1], "port": r[2], "status": r[3]} for r in rows if r[3] != "ONLINE"]
    crit = [b for b in bad if b["status"] not in ("SHUNNED", "OFFLINE_SOFT")]
    status = "crit" if crit else ("warn" if bad else "ok")
    return status, len(bad), {"backends": bad[:50], "total": len(rows)}


def connection_pool(q, th) -> Result:
    rows = q("SELECT hostgroup, srv_host, srv_port, status, ConnUsed, ConnFree, ConnOK, ConnERR, Queries, Latency_us"
             " FROM stats_mysql_connection_pool")
    pool = sorted(({"hostgroup": r[0], "host": r[1], "port": r[2], "status": r[3], "used": int(r[4] or 0),
                    "free": int(r[5] or 0), "conn_ok": int(r[6] or 0), "conn_err": int(r[7] or 0), "queries": int(r[8] or 0),
                    "latency_ms": round(int(r[9] or 0) / 1000, 1)} for r in rows), key=lambda p: -p["latency_ms"])
    worst = pool[0]["latency_ms"] if pool else 0.0
    return _level(worst, th), worst, {"backends": pool[:50]}


def top_queries(q, th) -> Result:
    """Slowest digests by mean time (sum_time is microseconds)."""
    rows = q("SELECT digest, count_star, sum_time, hostgroup, schemaname, digest_text FROM stats_mysql_query_digest"
             " WHERE count_star > 0 ORDER BY sum_time * 1.0 / count_star DESC LIMIT 10")
    queries = [{"query_id": r[0], "calls": int(r[1]), "total_ms": round(int(r[2]) / 1000, 1),
                "mean_ms": round(int(r[2]) / int(r[1]) / 1000, 1), "hostgroup": r[3], "schema": r[4],
                "query": mask(r[5])} for r in rows]
    worst = queries[0]["mean_ms"] if queries else 0.0
    return _level(worst, th), worst, {"queries": queries}


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability":    ("ProxySQL up", "hours up", availability, {}),
    "version_support": ("Version", "version", version_support, {}),
    "backends":        ("Backends not ONLINE", "backends", backends, {}),
    "connection_pool": ("Backend latency (worst)", "ms", connection_pool, {"warn": 100, "crit": 1000}),
    "top_queries":     ("Slowest query digests (mean ms)", "ms", top_queries, {"warn": 500, "crit": 5000}),
}


def run_checks(target, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, target, overrides, GRANT)
