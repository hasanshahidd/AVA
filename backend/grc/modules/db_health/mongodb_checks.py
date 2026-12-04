"""MongoDB health checks (PMM style). Read-only admin commands; works with the clusterMonitor role.

Same check contract as postgres_checks: fn(t, th) -> (status, value, detail), where t is a MongoTarget.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Tuple

from .engine import denied, level as _level, run_catalogue
from .postgres_checks import MAX_OBJECTS, advise, capped, rule

Result = Tuple[str, Any, Dict[str, Any]]
GRANT = "grant the clusterMonitor role"

# End of life per MongoDB's software lifecycle schedule (https://www.mongodb.com/legal/support-policy/lifecycles).
EOL = {"4.4": date(2024, 2, 29), "5.0": date(2024, 10, 31), "6.0": date(2025, 7, 31),
       "7.0": date(2027, 8, 31), "8.0": date(2029, 10, 31)}

_HEALTHY_STATES = {"PRIMARY", "SECONDARY", "ARBITER"}


class MongoTarget:
    def __init__(self, client):
        self.client = client

    def cmd(self, name: str, **kw) -> Dict[str, Any]:
        return self.client.admin.command(name, **kw)

    def db_stats(self, db: str) -> Dict[str, Any]:
        return self.client[db].command("dbStats")

    def collections(self, db: str) -> List[Dict[str, Any]]:
        return list(self.client[db].list_collections())

    def indexes(self, db: str, coll: str) -> List[Dict[str, Any]]:
        return list(self.client[db][coll].list_indexes())

    def close(self) -> None:
        self.client.close()


def connect(creds: Dict[str, Any]) -> MongoTarget:
    from pymongo import MongoClient
    ms = int(float(creds.get("timeout") or 5) * 1000)
    client = MongoClient(
        host=creds.get("mongodb_host"), port=int(creds.get("mongodb_port") or 27017),
        username=creds.get("mongodb_username") or None, password=creds.get("mongodb_password") or None,
        authSource=creds.get("mongodb_auth_db") or "admin", tls=bool(creds.get("mongodb_tls")),
        serverSelectionTimeoutMS=ms, connectTimeoutMS=ms, socketTimeoutMS=ms,
        # directConnection: measure the configured member itself, not the primary it would discover;
        # primaryPreferred lets the ping (and every check) run on a secondary too.
        directConnection=True, readPreference="primaryPreferred")
    try:
        client.admin.command("ping")   # MongoClient is lazy: make a bad login fail here
    except Exception:
        client.close()
        raise
    return MongoTarget(client)


def _flatten(d: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def settings(t: MongoTarget) -> Dict[str, Any]:
    return _flatten(t.cmd("getCmdLineOpts").get("parsed") or {})


def availability(t, th) -> Result:
    ss = t.cmd("serverStatus")
    repl = ss.get("repl") or {}
    role = ("primary" if repl.get("isWritablePrimary", repl.get("ismaster")) else
            "secondary" if repl.get("secondary") else "standalone" if not repl else "other")
    return "ok", round(float(ss.get("uptime", 0)) / 3600, 1), {"role": role, "set": repl.get("setName")}


def version_support(t, th, today: Optional[date] = None) -> Result:
    version = str(t.cmd("buildInfo")["version"])
    mm = ".".join(version.split(".")[:2])
    eol = EOL.get(mm)
    if eol is None:
        older = tuple(map(int, mm.split("."))) < min(tuple(map(int, k.split("."))) for k in EOL)
        return ("crit" if older else "ok"), mm, {"version": version, "note": "end-of-life date not in CAIVA's table"}
    days = (eol - (today or date.today())).days
    status = "crit" if days < 0 else ("warn" if days <= th["warn_days"] else "ok")
    return status, mm, {"version": version, "end_of_life": eol.isoformat(), "days_left": days}


def connections(t, th) -> Result:
    c = t.cmd("serverStatus")["connections"]
    cur, avail = int(c["current"]), int(c["available"])
    pct = round(100.0 * cur / max(cur + avail, 1), 1)
    return _level(pct, th), pct, {"current": cur, "available": avail}


def _member_config(t) -> Dict[str, Dict[str, Any]]:
    """host -> replSetGetConfig member (hidden, secondaryDelaySecs / slaveDelay); {} when not readable."""
    try:
        conf = t.cmd("replSetGetConfig").get("config") or {}
    except Exception:  # noqa: BLE001  (fall back to whatever the status members carry)
        return {}
    return {m.get("host"): m for m in conf.get("members") or []}


def replication_lag(t, th) -> Result:
    try:
        rs = t.cmd("replSetGetStatus")
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "code", None) == 76 or "replset" in str(exc).lower():   # NoReplicationEnabled
            return "n_a", None, {"note": "not a replica set"}
        raise
    members = rs.get("members") or []
    cfg = _member_config(t)
    primary = next((m for m in members if m.get("stateStr") == "PRIMARY"), None)
    out, worst = [], 0
    for m in members:
        c = {**m, **cfg.get(m.get("name"), {})}
        delay = int(c.get("secondaryDelaySecs", c.get("slaveDelay")) or 0)
        hidden = bool(c.get("hidden"))
        lag = None
        if primary and m.get("stateStr") == "SECONDARY" and m.get("optimeDate") and primary.get("optimeDate"):
            # A delayed member is meant to trail by its delay: only lag beyond it counts.
            lag = max(int((primary["optimeDate"] - m["optimeDate"]).total_seconds()) - delay, 0)
            if not hidden:          # hidden members serve no reads (backup / analytics): reported, not scored
                worst = max(worst, lag)
        row = {"name": m.get("name"), "state": m.get("stateStr"), "health": m.get("health"), "lag_s": lag}
        if delay:
            row["delay_s"] = delay
        if hidden:
            row["hidden"] = True
        out.append(row)
    unhealthy = [m for m in members if m.get("stateStr") not in _HEALTHY_STATES or m.get("health") == 0]
    if not primary:
        return "crit", None, {"set": rs.get("set"), "members": out, "note": "no primary"}
    status = "crit" if unhealthy else _level(worst, th)
    return status, worst, {"set": rs.get("set"), "members": out,
                           "note": f"{len(unhealthy)} member(s) not healthy" if unhealthy else ""}


_HELLO = {"hello", "isMaster", "ismaster"}


def _change_stream(cmd: Any) -> bool:
    return isinstance(cmd, dict) and any(isinstance(s, dict) and "$changeStream" in s for s in cmd.get("pipeline") or [])


def _internal(o: Dict[str, Any]) -> bool:
    """Server-internal or by-design long-lived ops (replication, TTL, awaitable hello, change streams)."""
    cmd = o.get("command") or {}
    desc, ns = str(o.get("desc") or ""), str(o.get("ns") or "")
    return (o.get("op") == "none" or desc.startswith(("TTLMonitor", "rsSync"))
            or (ns.startswith("admin.$cmd") and bool(_HELLO & set(cmd)))
            or (ns == "local.oplog.rs" and o.get("op") == "getmore")
            or _change_stream(cmd) or _change_stream(o.get("originatingCommand"))
            or _change_stream((o.get("cursor") or {}).get("originatingCommand")))


def long_running(t, th) -> Result:
    ops = [o for o in t.cmd("currentOp", active=True).get("inprog", [])
           if (o.get("secs_running") or 0) > th["warn"] and not _internal(o)]
    ops.sort(key=lambda o: -(o.get("secs_running") or 0))
    worst = ops[0]["secs_running"] if ops else 0
    # Only the command name and namespace are kept: filter / update documents carry customer data.
    rows = [{"opid": o.get("opid"), "op": o.get("op"), "ns": o.get("ns"), "secs": o.get("secs_running"),
             "command": next(iter(o.get("command") or {}), None)} for o in ops[:20]]
    return (_level(worst, th) if ops else "ok"), len(ops), {"longest_s": worst, "ops": rows}


def cache_usage(t, th) -> Result:
    wt = t.cmd("serverStatus").get("wiredTiger")
    if not wt:
        return "n_a", None, {"note": "storage engine is not WiredTiger"}
    used = int(wt["cache"]["bytes currently in the cache"])
    mx = int(wt["cache"]["maximum bytes configured"])
    pct = round(100.0 * used / max(mx, 1), 1)
    return _level(pct, th), pct, {"bytes_in_cache": used, "max_bytes": mx}


MAX_DBS = 200   # one dbStats round trip each: keep the check inside the run's time budget


def database_size(t, th) -> Result:
    names = [d["name"] for d in t.cmd("listDatabases", nameOnly=True).get("databases", [])]
    dbs = [{"name": n, "bytes": int(t.db_stats(n).get("dataSize") or 0)} for n in names[:MAX_DBS]]
    dbs.sort(key=lambda x: -x["bytes"])
    detail: Dict[str, Any] = {"databases": dbs[:20]}
    if len(names) > MAX_DBS:
        detail["note"] = f"only the first {MAX_DBS} of {len(names)} databases were measured"
    return "ok", round(sum(d["bytes"] for d in dbs) / 1024 ** 3, 2), detail


_INDEX_OPTS = ("unique", "sparse", "expireAfterSeconds", "partialFilterExpression", "collation", "hidden")


def schema(t: MongoTarget) -> Dict[str, str]:
    """db.collection -> MD5 of its type, options (validator ...) and index specs. Documents are never read.
    ponytail: one listIndexes round trip per collection; capped at MAX_OBJECTS collections."""
    pairs = []
    for db in [d["name"] for d in t.cmd("listDatabases", nameOnly=True).get("databases", [])]:
        if db in ("local", "config"):
            continue
        for c in t.collections(db):
            if len(pairs) > MAX_OBJECTS:
                break
            name = c.get("name", "")
            if name.startswith("system."):
                continue
            idx = [] if c.get("type", "collection") != "collection" else sorted(
                ({"name": i.get("name"), "key": list((i.get("key") or {}).items()),   # key order matters
                  **{k: i[k] for k in _INDEX_OPTS if k in i}} for i in t.indexes(db, name)), key=lambda i: str(i["name"]))
            sig = json.dumps({"type": c.get("type", "collection"), "options": c.get("options") or {}, "indexes": idx},
                             sort_keys=False, default=str)
            pairs.append((f"{db}.{name}", hashlib.md5(sig.encode()).hexdigest()))
    return capped(pairs)


def advisors(t, th) -> Result:
    """Security rules (PMM Advisors style) from the startup options (getCmdLineOpts)."""
    try:
        p = _flatten(t.cmd("getCmdLineOpts").get("parsed") or {})
    except Exception as exc:  # noqa: BLE001
        if denied(exc):
            raise
        return "n_a", None, {"note": f"startup options not readable: {str(exc)[:200]}"}
    auth = p.get("security.authorization") == "enabled" or bool(p.get("security.keyFile"))
    bind = str(p.get("net.bindIp") or "")
    bind_all = bool(p.get("net.bindIpAll")) or any(a.strip() in ("0.0.0.0", "::", "*") for a in bind.split(","))
    tls = str(p.get("net.tls.mode") or p.get("net.ssl.mode") or "disabled")
    js = p.get("security.javascriptEnabled", True)
    return advise([
        rule("mongo_auth_disabled", "Authorization is disabled", "high", auth,
             {"security.authorization": p.get("security.authorization"), "keyFile": bool(p.get("security.keyFile"))},
             "set security.authorization: enabled and create users"),
        rule("mongo_bind_all", "Listening on all interfaces", "high" if not auth else "medium", not bind_all,
             {"net.bindIp": bind or None, "net.bindIpAll": p.get("net.bindIpAll")}, "bind only to the interfaces clients use"),
        rule("mongo_tls_disabled", "TLS is not required", "medium", tls in ("requireTLS", "requireSSL"),
             f"net.tls.mode = {tls}", "set net.tls.mode: requireTLS with a certificate"),
        rule("mongo_javascript", "Server-side JavaScript enabled", "low", js is False or str(js).lower() == "false",
             f"security.javascriptEnabled = {js}", "set security.javascriptEnabled: false if no $where / mapReduce is used"),
        rule("mongo_journal_off", "Journaling disabled", "high",
             None if "storage.journal.enabled" not in p else bool(p["storage.journal.enabled"]),
             f"storage.journal.enabled = {p.get('storage.journal.enabled')}", "enable storage.journal.enabled"),
    ])


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability":    ("Instance up", "hours up", availability, {}),
    "version_support": ("Version still supported", "version", version_support, {"warn_days": 180}),
    "connections":     ("Connections in use", "%", connections, {"warn": 80, "crit": 90}),
    "replication_lag": ("Replica set lag", "seconds", replication_lag, {"warn": 60, "crit": 300}),
    "long_running":    ("Long-running operations (seconds)", "operations", long_running, {"warn": 300, "crit": 1800}),
    "cache_usage":     ("WiredTiger cache used", "%", cache_usage, {"warn": 95, "crit": 99}),
    "database_size":   ("Data size", "GB", database_size, {}),
    "advisors":        ("Security / configuration advisors", "failed rules", advisors, {}),
}


def run_checks(t, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, t, overrides, GRANT)
