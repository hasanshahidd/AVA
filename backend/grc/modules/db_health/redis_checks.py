"""Redis health checks: INFO, CONFIG GET and SLOWLOG GET only (all read-only).

Same check contract as postgres_checks: fn(r, th) -> (status, value, detail), where r is a redis.Redis client.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from redis.exceptions import ResponseError

from .engine import level as _level, run_catalogue
from .postgres_checks import advise, rule

Result = Tuple[str, Any, Dict[str, Any]]
GRANT = "allow INFO, CONFIG GET and SLOWLOG for the monitoring ACL user"
_SECRETS = {"requirepass", "masterauth"}


def connect(creds: Dict[str, Any]):
    import redis
    t = float(creds.get("timeout") or 5)
    r = redis.Redis(host=creds.get("redis_host"), port=int(creds.get("redis_port") or 6379),
                    username=creds.get("redis_username") or None, password=creds.get("redis_password") or None,
                    db=int(creds.get("redis_db") or 0), ssl=bool(creds.get("redis_tls")),
                    socket_timeout=t, socket_connect_timeout=t, decode_responses=True)
    try:
        r.ping()
    except Exception:
        r.close()
        raise
    return r


def settings(r) -> Dict[str, Any]:
    # Raises when CONFIG is renamed / denied, so change tracking is skipped.
    return {k: v for k, v in r.config_get("*").items() if k not in _SECRETS}


def _denied(exc: Exception) -> Result:
    return "n_a", None, {"note": f"{GRANT}: {str(exc)[:200]}"}


def _server(i: Dict[str, Any]) -> str:
    """Valkey also reports redis_version (7.2.4 compatibility), so look for its own fields first."""
    return "valkey" if i.get("valkey_version") or str(i.get("server_name") or "").lower() == "valkey" else "redis"


def availability(r, th) -> Result:
    i = r.info("server")
    up = int(i.get("uptime_in_seconds", 0))
    return "ok", round(up / 3600, 1), {"role": r.info("replication").get("role"), "server": _server(i)}


def memory(r, th) -> Result:
    m = r.info("memory")
    used, mx = int(m.get("used_memory", 0)), int(m.get("maxmemory", 0))
    if not mx:
        return "n_a", None, {"used_bytes": used, "note": "maxmemory is 0 (unlimited): set it so Redis cannot exhaust host RAM"}
    pct = round(100.0 * used / mx, 1)
    return _level(pct, th), pct, {"used_bytes": used, "max_bytes": mx, "policy": m.get("maxmemory_policy")}


def clients(r, th) -> Result:
    n = int(r.info("clients").get("connected_clients", 0))
    try:
        mx = int(r.config_get("maxclients").get("maxclients") or 0)
    except ResponseError as exc:   # CONFIG renamed or not allowed for this ACL user
        return _denied(exc)
    pct = round(100.0 * n / max(mx, 1), 1)
    return _level(pct, th), pct, {"connected": n, "max": mx}


def _per_hour(r, field: str) -> Tuple[float, int, float]:
    """INFO counters are cumulative since start: turn one into a per-hour rate over the uptime."""
    n = int(r.info("stats").get(field, 0))
    up_h = int(r.info("server").get("uptime_in_seconds", 0)) / 3600
    # ponytail: average since start, a burst on a long-running server is diluted; diff runs if that matters
    return round(n / max(up_h, 1.0), 2), n, round(up_h, 1)


def evictions(r, th) -> Result:
    rate, n, up_h = _per_hour(r, "evicted_keys")
    return (_level(rate, th) if n else "ok"), rate, {
        "total": n, "uptime_h": up_h, "note": "keys evicted because maxmemory was reached" if n else ""}


def rejected_connections(r, th) -> Result:
    rate, n, up_h = _per_hour(r, "rejected_connections")
    return (_level(rate, th) if n else "ok"), rate, {
        "total": n, "uptime_h": up_h, "note": "connections refused at maxclients" if n else ""}


def replication(r, th) -> Result:
    rep = r.info("replication")
    if rep.get("role") == "slave":
        if rep.get("master_link_status") != "up":
            return "crit", None, {"role": "replica", "master": rep.get("master_host"), "note": "link to master is down"}
        lag = int(rep.get("master_last_io_seconds_ago", 0))
        return _level(lag, th), lag, {"role": "replica", "master": rep.get("master_host")}
    n = int(rep.get("connected_slaves", 0))
    try:
        need = int(r.config_get("min-replicas-to-write").get("min-replicas-to-write") or 0)
    except ResponseError:   # CONFIG not allowed: cannot tell whether replicas are required
        need = 0
    if need and n < need:
        return "crit", n, {"role": "master", "connected_replicas": n, "min_replicas_to_write": need,
                           "note": "fewer replicas than min-replicas-to-write: writes are refused"}
    if not n:
        return "n_a", None, {"note": "standalone: no replicas"}
    reps = [rep[f"slave{i}"] for i in range(n) if isinstance(rep.get(f"slave{i}"), dict)]
    worst = max((int(x.get("lag", 0)) for x in reps), default=0)
    return _level(worst, th), worst, {"role": "master", "replicas": [
        {"ip": x.get("ip"), "port": x.get("port"), "state": x.get("state"), "lag_s": x.get("lag")} for x in reps]}


def persistence(r, th) -> Result:
    p = r.info("persistence")
    failing = [k for k in ("rdb_last_bgsave_status", "aof_last_write_status") if p.get(k) == "err"]
    last = int(p.get("rdb_last_save_time") or 0)
    changes = int(p.get("rdb_changes_since_last_save", 0))
    return ("crit" if failing else "ok"), changes, {
        "failing": failing, "aof_enabled": bool(int(p.get("aof_enabled", 0))),
        "last_save_age_h": round((time.time() - last) / 3600, 1) if last else None}


def hit_ratio(r, th) -> Result:
    s = r.info("stats")
    hits, misses = int(s.get("keyspace_hits", 0)), int(s.get("keyspace_misses", 0))
    if hits + misses < 1000:
        return "n_a", None, {"note": "not enough lookups yet"}
    pct = round(100.0 * misses / (hits + misses), 1)
    return _level(pct, th), pct, {"hits": hits, "misses": misses}


def slowlog(r, th, now: Optional[float] = None) -> Result:
    """Slowest command logged in the last 24 hours; older entries (the log is never reset) are ignored."""
    try:
        entries = r.slowlog_get(10)
    except ResponseError as exc:
        return _denied(exc)
    since = (now or time.time()) - 86400
    rows, older = [], 0
    for e in entries:
        if e.get("start_time") is not None and int(e["start_time"]) < since:
            older += 1
            continue
        cmd = e.get("command") or ""
        parts = (cmd.decode(errors="replace") if isinstance(cmd, bytes) else str(cmd)).split()
        # Argument values hold customer data: keep only the command name and how many arguments it had.
        # ponytail: count is approximate when an argument contains spaces (redis-py joins them).
        rows.append({"time": e.get("start_time"), "duration_ms": round(int(e.get("duration", 0)) / 1000, 1),
                     "command": parts[0].upper() if parts else None, "args": max(len(parts) - 1, 0)})
    worst = max((x["duration_ms"] for x in rows), default=0.0)
    return _level(worst, th), worst, {"entries": rows, "older_ignored": older}


# Redis OSS release policy (https://redis.io/about/releases/): only the latest stable and the previous
# major's last minor get fixes, so everything before 6.2 is end of life. Dates for 6.2 and later are not
# tracked here (they move with each new major) and report "not in table".
OLDEST_SUPPORTED = (6, 2)


def version_support(r, th) -> Result:
    i = r.info("server")
    server = _server(i)
    if server == "valkey":   # Valkey forked from Redis 7.2: its own version, no Redis EOL table applies
        ver = str(i.get("valkey_version") or i.get("redis_version") or "")
        return "ok", ver, {"version": ver, "mode": i.get("server_mode") or i.get("redis_mode"), "server": server,
                           "note": "end-of-life date not in CAIVA's table"}
    ver = str(i.get("redis_version") or "")
    m = re.match(r"(\d+)\.(\d+)", ver)
    detail = {"version": ver, "mode": i.get("redis_mode"), "server": server}
    if m and (int(m.group(1)), int(m.group(2))) < OLDEST_SUPPORTED:
        return "crit", ver, {**detail, "note": "end of life: no more fixes, including security fixes"}
    return "ok", ver, {**detail, "note": "end-of-life date not in CAIVA's table"}


_DANGEROUS = ("FLUSHALL", "FLUSHDB", "CONFIG", "DEBUG", "KEYS")


def advisors(r, th) -> Result:
    """Security rules (PMM Advisors style) from CONFIG GET, ACL LIST and COMMAND INFO. Only whether a password
    is set is recorded: never a password or its hash."""
    try:
        c = r.config_get("*")
    except ResponseError as exc:   # CONFIG renamed or not allowed for this ACL user
        return _denied(exc)
    not_checked = []
    nopass = None
    try:
        default = next((ln for ln in r.acl_list() if str(ln).startswith("user default ")), None)
        if default is not None:
            nopass = " on " in f" {default} " and " nopass" in f" {default} "
    except Exception:  # noqa: BLE001  (Redis < 6 or ACL not allowed: fall back to requirepass)
        pass
    if nopass is None and "requirepass" in c:
        nopass = not c["requirepass"]
    try:
        # COMMAND INFO returns nil for a command that is renamed away / disabled.
        info = r.execute_command("COMMAND INFO", *_DANGEROUS)
        if isinstance(info, dict):                              # a client-side parser keyed it by name
            exposed = [n for n in _DANGEROUS if n.lower() in {str(k).lower() for k in info}]
        else:
            exposed = [n for n, x in zip(_DANGEROUS, info or []) if x]
    except Exception:  # noqa: BLE001
        exposed = None
        not_checked.append("dangerous commands: COMMAND INFO not allowed")
    bind = c.get("bind")
    bind_all = None if bind is None else (not bind.strip() or any(a.lstrip("-") in ("0.0.0.0", "*", "::", "::*")
                                                                     for a in bind.split()))
    return advise([
        rule("redis_no_auth", "No password for the default user", "high", None if nopass is None else not nopass,
             "default user is nopass" if nopass else "a password is set", "set requirepass or an ACL password for default"),
        rule("redis_protected_mode", "protected-mode is off", "medium",
             None if "protected-mode" not in c else c["protected-mode"] != "no",
             f"protected-mode = {c.get('protected-mode')}", "CONFIG SET protected-mode yes (and persist it in redis.conf)"),
        rule("redis_bind_all", "Listening on all interfaces", "high" if nopass else "medium",
             None if bind_all is None else not bind_all, f"bind = {bind!r}", "bind to the interfaces clients use"),
        rule("redis_dangerous_commands", "Dangerous commands not renamed / disabled", "low",
             None if exposed is None else not exposed, exposed,
             "rename-command FLUSHALL \"\" (etc.) in redis.conf, or deny them with ACLs (-@dangerous)"),
        rule("redis_tls", "TLS not enabled", "low", None if "tls-port" not in c else str(c["tls-port"]) not in ("0", ""),
             f"tls-port = {c.get('tls-port')}", "configure tls-port, tls-cert-file and tls-key-file"),
    ], not_checked)


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability":         ("Instance up", "hours up", availability, {}),
    "version_support":      ("Version", "version", version_support, {}),
    "memory":               ("Memory vs. maxmemory", "%", memory, {"warn": 80, "crit": 90}),
    "clients":              ("Clients vs. maxclients", "%", clients, {"warn": 80, "crit": 90}),
    "evictions":            ("Evicted keys (since start)", "per hour", evictions, {"warn": 1, "crit": 100}),
    "rejected_connections": ("Rejected connections (since start)", "per hour", rejected_connections, {"warn": 1, "crit": 10}),
    "replication":          ("Replication", "seconds", replication, {"warn": 10, "crit": 60}),
    "persistence":          ("Persistence (RDB / AOF)", "unsaved changes", persistence, {}),
    "hit_ratio":            ("Keyspace misses", "% of lookups", hit_ratio, {"warn": 50, "crit": 80}),
    "slowlog":              ("Slowest command (24 h)", "ms", slowlog, {"warn": 100, "crit": 1000}),
    "advisors":             ("Security / configuration advisors", "failed rules", advisors, {}),
}


def run_checks(r, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, r, overrides, GRANT)
