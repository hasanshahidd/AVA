"""MongoDB, Redis and endpoint health engines: status logic, threshold edges and n_a paths with fakes
(no real servers, except a local plain-HTTP server on 127.0.0.1)."""
import http.server
import ssl
import threading
import time
from datetime import date, datetime, timedelta

import pytest
from redis.exceptions import ResponseError

from grc.modules.db_health import endpoint_checks as ec
from grc.modules.db_health import mongodb_checks as mc
from grc.modules.db_health import redis_checks as rc


# --- MongoDB -------------------------------------------------------------------------------------------

class NoReplSet(Exception):
    code = 76


class FakeMongo:
    def __init__(self, **cmds):
        self.cmds = cmds

    def cmd(self, name, **kw):
        v = self.cmds[name]
        if isinstance(v, Exception):
            raise v
        return v

    def db_stats(self, db):
        return {"dataSize": {"admin": 1024 ** 3, "app": 3 * 1024 ** 3}[db]}

    def close(self):
        pass


def _ss(current=10, available=90, repl=None, wt=True):
    ss = {"uptime": 7200, "connections": {"current": current, "available": available}}
    if repl is not None:
        ss["repl"] = repl
    if wt:
        ss["wiredTiger"] = {"cache": {"bytes currently in the cache": 96, "maximum bytes configured": 100}}
    return ss


def test_mongo_checks():
    now = datetime(2026, 11, 27, 12)
    rs = {"set": "rs0", "members": [
        {"name": "a", "stateStr": "PRIMARY", "health": 1, "optimeDate": now},
        {"name": "b", "stateStr": "SECONDARY", "health": 1, "optimeDate": now - timedelta(seconds=90)},
        {"name": "c", "stateStr": "ARBITER", "health": 1}]}
    ops = {"inprog": [
        {"opid": 1, "op": "query", "ns": "app.users", "secs_running": 2000,
         "command": {"find": "users", "filter": {"email": "alice@example.com"}}},
        {"opid": 2, "op": "command", "ns": "admin.$cmd", "secs_running": 3, "command": {"hello": 1}}]}
    m = FakeMongo(serverStatus=_ss(85, 15, repl={"isWritablePrimary": True, "setName": "rs0"}),
                  buildInfo={"version": "7.0.12"}, replSetGetStatus=rs, currentOp=ops,
                  listDatabases={"databases": [{"name": "admin"}, {"name": "app"}]})
    rows = {r["key"]: r for r in mc.run_checks(m)}
    assert list(rows) == list(mc.CHECKS)
    assert rows["availability"]["value"] == 2.0 and rows["availability"]["detail"]["role"] == "primary"
    assert (rows["connections"]["status"], rows["connections"]["value"]) == ("warn", 85.0)
    assert (rows["replication_lag"]["status"], rows["replication_lag"]["value"]) == ("warn", 90)
    lr = rows["long_running"]
    assert (lr["status"], lr["value"]) == ("crit", 1) and lr["detail"]["ops"][0]["command"] == "find"
    assert "alice" not in str(lr["detail"]) and "filter" not in str(lr["detail"])
    assert (rows["cache_usage"]["status"], rows["cache_usage"]["value"]) == ("warn", 96.0)
    assert (rows["database_size"]["status"], rows["database_size"]["value"]) == ("ok", 4.0)
    assert not [r for r in rows.values() if r["status"] == "error"]

    # unhealthy member -> crit; standalone -> n_a, no WiredTiger -> n_a
    rs["members"][2]["stateStr"] = "(not reachable/healthy)"
    assert mc.replication_lag(m, {"warn": 60, "crit": 300})[0] == "crit"
    alone = FakeMongo(serverStatus=_ss(wt=False), replSetGetStatus=NoReplSet("not running with --replSet"))
    assert mc.replication_lag(alone, {"warn": 60, "crit": 300})[0] == "n_a"
    assert mc.cache_usage(alone, {"warn": 95, "crit": 99})[0] == "n_a"
    assert mc.availability(alone, {})[2]["role"] == "standalone"
    assert mc.connections(FakeMongo(serverStatus=_ss(90, 10)), {"warn": 80, "crit": 90})[0] == "crit"   # edge
    assert mc.long_running(FakeMongo(currentOp={"inprog": []}), {"warn": 300, "crit": 1800})[:2] == ("ok", 0)


def test_mongo_connect_direct(monkeypatch):
    import pymongo
    seen = {}

    class Client:
        def __init__(self, **kw):
            seen.update(kw)
            self.admin = self

        def command(self, name):
            seen["ping"] = name

        def close(self):
            pass

    monkeypatch.setattr(pymongo, "MongoClient", Client)
    mc.connect({"mongodb_host": "db2", "mongodb_port": 27018})
    assert seen["directConnection"] is True and seen["readPreference"] == "primaryPreferred" and seen["ping"] == "ping"


def test_mongo_delayed_hidden_and_internal_ops():
    now = datetime(2026, 11, 27, 12)
    th = {"warn": 60, "crit": 300}
    rs = {"set": "rs0", "members": [
        {"name": "a:27017", "stateStr": "PRIMARY", "health": 1, "optimeDate": now},
        {"name": "b:27017", "stateStr": "SECONDARY", "health": 1, "optimeDate": now - timedelta(seconds=3630)},
        {"name": "c:27017", "stateStr": "SECONDARY", "health": 1, "optimeDate": now - timedelta(seconds=900)},
        {"name": "d:27017", "stateStr": "SECONDARY", "health": 1, "optimeDate": now - timedelta(seconds=5)}]}
    conf = {"config": {"members": [{"host": "b:27017", "secondaryDelaySecs": 3600, "hidden": False},
                                   {"host": "c:27017", "hidden": True}]}}
    st, val, det = mc.replication_lag(FakeMongo(replSetGetStatus=rs, replSetGetConfig=conf), th)
    assert (st, val) == ("ok", 30)                                 # b: 3630 - 3600 delay; hidden c not scored
    by = {m["name"]: m for m in det["members"]}
    assert by["b:27017"]["delay_s"] == 3600 and by["c:27017"]["hidden"] and by["c:27017"]["lag_s"] == 900
    # replSetGetConfig not readable: falls back to fields on the status members (older servers: slaveDelay)
    rs["members"][1]["slaveDelay"] = 3600
    rs["members"][2]["hidden"] = True
    assert mc.replication_lag(FakeMongo(replSetGetStatus=rs, replSetGetConfig=RuntimeError("unauthorized")), th)[:2] == ("ok", 30)
    del rs["members"][1]["slaveDelay"]
    assert mc.replication_lag(FakeMongo(replSetGetStatus=rs, replSetGetConfig=RuntimeError("x")), th)[0] == "crit"

    cs = [{"$changeStream": {}}]
    long = {"secs_running": 5000}
    ops = {"inprog": [
        {**long, "opid": 1, "op": "none", "desc": "ReplWriterWorker-1"},
        {**long, "opid": 2, "op": "command", "desc": "rsSync-0", "ns": "local.replset"},
        {**long, "opid": 3, "op": "command", "desc": "TTLMonitor", "ns": "app.sessions"},
        {**long, "opid": 4, "op": "command", "desc": "conn12", "ns": "admin.$cmd", "command": {"hello": 1, "maxAwaitTimeMS": 10000}},
        {**long, "opid": 5, "op": "getmore", "desc": "conn13", "ns": "local.oplog.rs", "command": {"getMore": 1}},
        {**long, "opid": 6, "op": "command", "desc": "conn14", "ns": "app.orders", "command": {"aggregate": "orders", "pipeline": cs}},
        {**long, "opid": 7, "op": "getmore", "desc": "conn15", "ns": "app.orders", "command": {"getMore": 9},
         "cursor": {"originatingCommand": {"aggregate": "orders", "pipeline": cs}}},
        {**long, "opid": 8, "op": "command", "desc": "conn16", "ns": "app.orders", "command": {"aggregate": "orders", "pipeline": []}}]}
    st, n, det = mc.long_running(FakeMongo(currentOp=ops), {"warn": 300, "crit": 1800})
    assert (st, n) == ("crit", 1) and det["ops"][0]["opid"] == 8


def test_mongo_database_size_capped():
    class Many(FakeMongo):
        def db_stats(self, db):
            self.calls = getattr(self, "calls", 0) + 1
            return {"dataSize": 1024 ** 3}

    m = Many(listDatabases={"databases": [{"name": f"t{i}"} for i in range(250)]})
    st, val, det = mc.database_size(m, {})
    assert (st, val, m.calls, len(det["databases"])) == ("ok", 200.0, 200, 20) and "200 of 250" in det["note"]
    assert "note" not in mc.database_size(FakeMongo(listDatabases={"databases": [{"name": "app"}]}), {})[2]


def test_mongo_version_and_settings_and_denied():
    th = {"warn_days": 180}
    v = lambda s: FakeMongo(buildInfo={"version": s})  # noqa: E731
    assert mc.version_support(v("6.0.19"), th, date(2026, 11, 27))[0] == "crit"
    assert mc.version_support(v("7.0.1"), th, date(2027, 6, 1))[0] == "warn"
    assert mc.version_support(v("8.0.4"), th, date(2026, 11, 27))[0] == "ok"
    assert mc.version_support(v("4.2.0"), th, date(2026, 11, 27))[0] == "crit"
    assert mc.version_support(v("9.0.0"), th, date(2026, 11, 27))[0] == "ok"
    s = mc.settings(FakeMongo(getCmdLineOpts={"parsed": {"net": {"port": 27017, "tls": {"mode": "disabled"}}}}))
    assert s == {"net.port": 27017, "net.tls.mode": "disabled"}
    denied = FakeMongo(serverStatus=RuntimeError("not authorized on admin to execute command"))
    row = next(r for r in mc.run_checks(denied) if r["key"] == "availability")
    assert row["status"] == "n_a" and "clusterMonitor" in row["detail"]["note"]


# --- Redis ---------------------------------------------------------------------------------------------

class FakeRedis:
    def __init__(self, config=None, slow=None, **info):
        self.sections, self.config, self.slow = info, config, slow or []

    def info(self, section):
        return self.sections.get(section, {})

    def config_get(self, pattern):
        if self.config is None:
            raise ResponseError("unknown command 'CONFIG'")
        return self.config if pattern == "*" else {pattern: self.config.get(pattern)}

    def slowlog_get(self, n):
        if self.slow == "denied":
            raise ResponseError("NOPERM this user has no permissions to run the 'slowlog' command")
        return self.slow[:n]

    def close(self):
        pass


def test_redis_checks():
    recent = int(time.time()) - 600
    r = FakeRedis(
        config={"maxclients": "100", "requirepass": "s3cret", "masterauth": "x", "maxmemory": "100"},
        slow=[{"id": 1, "start_time": recent, "duration": 250_000, "command": "SET user:42 alice@example.com"},
              {"id": 2, "start_time": recent + 1, "duration": 500, "command": "PING"},
              {"id": 0, "start_time": recent - 2 * 86400, "duration": 9_000_000, "command": "KEYS *"}],
        server={"uptime_in_seconds": 36000, "redis_version": "7.2.4", "redis_mode": "standalone"},
        replication={"role": "master", "connected_slaves": 1,
                     "slave0": {"ip": "10.0.0.2", "port": 6379, "state": "online", "lag": 1}},
        memory={"used_memory": 85, "maxmemory": 100, "maxmemory_policy": "noeviction"},
        clients={"connected_clients": 95},
        stats={"evicted_keys": 30, "rejected_connections": 0, "keyspace_hits": 400, "keyspace_misses": 600},
        persistence={"rdb_last_bgsave_status": "ok", "aof_last_write_status": "ok", "aof_enabled": 0,
                     "rdb_changes_since_last_save": 12, "rdb_last_save_time": int(time.time()) - 7200})
    rows = {r_["key"]: r_ for r_ in rc.run_checks(r)}
    assert list(rows) == list(rc.CHECKS) and not [x for x in rows.values() if x["status"] == "error"]
    assert rows["availability"]["value"] == 10.0 and rows["availability"]["detail"]["role"] == "master"
    assert (rows["memory"]["status"], rows["memory"]["value"]) == ("warn", 85.0)
    assert (rows["clients"]["status"], rows["clients"]["value"]) == ("crit", 95.0)
    ev = rows["evictions"]                                   # 30 keys over 10 h of uptime
    assert (ev["status"], ev["value"], ev["detail"]["total"], ev["detail"]["uptime_h"]) == ("warn", 3.0, 30, 10.0)
    assert rows["rejected_connections"]["status"] == "ok"
    assert rows["replication"]["status"] == "ok" and rows["replication"]["detail"]["replicas"][0]["ip"] == "10.0.0.2"
    p = rows["persistence"]
    assert (p["status"], p["value"]) == ("ok", 12) and p["detail"]["last_save_age_h"] == 2.0
    assert (rows["hit_ratio"]["status"], rows["hit_ratio"]["value"]) == ("warn", 60.0)
    sl = rows["slowlog"]
    assert (sl["status"], sl["value"], sl["detail"]["older_ignored"]) == ("warn", 250.0, 1)   # 2-day-old KEYS ignored
    assert sl["detail"]["entries"][0] == {"time": recent, "duration_ms": 250.0, "command": "SET", "args": 2}
    assert "alice" not in str(sl["detail"]) and "user:42" not in str(sl["detail"])
    assert rows["version_support"]["detail"]["version"] == "7.2.4" and rows["version_support"]["status"] == "ok"
    assert "not in" in rows["version_support"]["detail"]["note"]
    assert rc.settings(r) == {"maxclients": "100", "maxmemory": "100"}


def test_redis_edges_and_n_a():
    th = {"warn": 80, "crit": 90}
    assert rc.memory(FakeRedis(memory={"used_memory": 5, "maxmemory": 0}), th)[0] == "n_a"
    assert rc.memory(FakeRedis(memory={"used_memory": 80, "maxmemory": 100}), th)[0] == "warn"   # edge
    assert rc.memory(FakeRedis(memory={"used_memory": 79, "maxmemory": 100}), th)[0] == "ok"
    no_config = FakeRedis(clients={"connected_clients": 5})
    st, _, det = rc.clients(no_config, th)
    assert st == "n_a" and "CONFIG GET" in det["note"]
    with pytest.raises(ResponseError):
        rc.settings(no_config)
    assert rc.slowlog(FakeRedis(slow="denied"), {"warn": 100, "crit": 1000})[0] == "n_a"
    assert rc.slowlog(FakeRedis(), {"warn": 100, "crit": 1000})[:2] == ("ok", 0.0)
    assert rc.slowlog(FakeRedis(slow=[{"duration": 1_000_000, "command": b"KEYS *"}]), {"warn": 100, "crit": 1000})[0] == "crit"
    assert rc.hit_ratio(FakeRedis(stats={"keyspace_hits": 10, "keyspace_misses": 900}), {"warn": 50, "crit": 80})[0] == "n_a"
    assert rc.persistence(FakeRedis(persistence={"rdb_last_bgsave_status": "err"}), {})[0] == "crit"
    rth = {"warn": 10, "crit": 60}
    assert rc.replication(FakeRedis(replication={"role": "master", "connected_slaves": 0}), rth)[0] == "n_a"
    assert rc.replication(FakeRedis(replication={"role": "slave", "master_link_status": "down"}), rth)[0] == "crit"
    assert rc.replication(FakeRedis(replication={"role": "slave", "master_link_status": "up",
                                                 "master_last_io_seconds_ago": 12}), rth)[:2] == ("warn", 12)
    rej = {"warn": 1, "crit": 10}
    up = {"uptime_in_seconds": 7200}
    assert rc.rejected_connections(FakeRedis(stats={"rejected_connections": 2}, server=up), rej)[:2] == ("warn", 1.0)
    assert rc.rejected_connections(FakeRedis(stats={"rejected_connections": 1}, server=up), rej)[:2] == ("ok", 0.5)
    assert rc.rejected_connections(FakeRedis(stats={"rejected_connections": 25}, server={}), rej)[:2] == ("crit", 25.0)
    assert rc.evictions(FakeRedis(stats={"evicted_keys": 0}, server=up), {"warn": 1, "crit": 100})[:2] == ("ok", 0.0)

    # min-replicas-to-write: too few replicas means writes are refused
    need = FakeRedis(config={"min-replicas-to-write": "2"},
                     replication={"role": "master", "connected_slaves": 1, "slave0": {"ip": "x", "lag": 0}})
    assert rc.replication(need, rth)[:2] == ("crit", 1)
    need.sections["replication"] = {"role": "master", "connected_slaves": 0}
    assert rc.replication(need, rth)[:2] == ("crit", 0)
    assert rc.replication(FakeRedis(config={"min-replicas-to-write": "0"},
                                    replication={"role": "master", "connected_slaves": 0}), rth)[0] == "n_a"

    # slowlog window
    now = 1_800_000_000
    entries = [{"start_time": now - 90000, "duration": 5_000_000, "command": "KEYS *"},
               {"start_time": now - 60, "duration": 150_000, "command": "HGETALL h"}]
    st, val, det = rc.slowlog(FakeRedis(slow=entries), {"warn": 100, "crit": 1000}, now=now)
    assert (st, val, det["older_ignored"], len(det["entries"])) == ("warn", 150.0, 1, 1)
    assert rc.slowlog(FakeRedis(slow=entries[:1]), {"warn": 100, "crit": 1000}, now=now)[:2] == ("ok", 0.0)


def test_redis_version_support():
    v = lambda s: FakeRedis(server={"redis_version": s, "redis_mode": "standalone"})  # noqa: E731
    assert rc.version_support(v("6.0.16"), {})[:2] == ("crit", "6.0.16")
    assert rc.version_support(v("5.0.7"), {})[0] == "crit"
    assert rc.version_support(v("6.2.14"), {})[0] == "ok"
    st, _, det = rc.version_support(v("8.0.2"), {})
    assert st == "ok" and "not in" in det["note"]
    assert rc.version_support(v(""), {})[0] == "ok"


# --- Endpoints -----------------------------------------------------------------------------------------

@pytest.fixture()
def web():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/loop"):
                self.send_response(302)
                self.send_header("Location", f"/loop{int(self.path[5:] or 0) + 1}")
                self.end_headers()
                return
            code = {"/missing": 404, "/moved": 301}.get(self.path, 200)
            self.send_response(code)
            if code == 301:
                self.send_header("Location", "/")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _rows(**creds):
    return {r["key"]: r for r in ec.run_checks(ec.connect(creds))}


@pytest.fixture(autouse=True)
def _allow_loopback(monkeypatch):
    """The test web server runs on 127.0.0.1, which the SSRF guard blocks in production
    (test_db_health_features.test_endpoint_probe_never_touches_loopback covers the guard)."""
    monkeypatch.setattr("grc.modules.db_health.netguard.check_host", lambda host, allow_private: None)


def test_endpoint_http(web):
    rows = _rows(endpoint_kind="http", endpoint_url=web + "/")
    assert (rows["reachable"]["status"], rows["reachable"]["value"]) == ("ok", 200)
    assert rows["response_time"]["status"] == "ok" and rows["response_time"]["value"] >= 0
    assert rows["tls_expiry"]["status"] == "n_a"
    assert _rows(endpoint_kind="http", endpoint_url=web + "/moved")["reachable"]["value"] == 200   # followed
    miss = _rows(endpoint_kind="http", endpoint_url=web + "/missing")
    assert (miss["reachable"]["status"], miss["reachable"]["value"]) == ("crit", 404)
    assert _rows(endpoint_kind="http", endpoint_url=web + "/missing", endpoint_expect_status="404")["reachable"]["status"] == "ok"
    loop = _rows(endpoint_kind="http", endpoint_url=web + "/loop")["reachable"]
    assert loop["status"] == "crit" and "redirect" in loop["detail"]["note"]
    for bad in ("file:///etc/passwd", "ftp://example.com/", "gopher://x"):
        r = _rows(endpoint_kind="http", endpoint_url=bad)
        assert r["reachable"]["status"] == "crit" and r["response_time"]["status"] == "n_a"
    down = _rows(endpoint_kind="http", endpoint_url="http://127.0.0.1:1/", timeout=2)
    assert down["reachable"]["status"] == "crit" and down["response_time"]["status"] == "n_a"
    assert ec.response_time(ec.connect({"endpoint_kind": "http", "endpoint_url": web}), {"warn": 0, "crit": 5000})[0] == "warn"


def test_endpoint_tcp_and_ping(web, monkeypatch):
    port = int(web.rsplit(":", 1)[1])
    assert _rows(endpoint_kind="tcp", endpoint_host="127.0.0.1", endpoint_port=port)["reachable"]["status"] == "ok"
    assert _rows(endpoint_kind="tcp", endpoint_host="127.0.0.1", endpoint_port=1, timeout=2)["reachable"]["status"] == "crit"
    assert _rows(endpoint_kind="smtp", endpoint_host="x")["reachable"]["status"] == "crit"

    class Done:
        def __init__(self, rc, out=""):
            self.returncode, self.stdout = rc, out

    calls = []
    monkeypatch.setattr(ec.shutil, "which", lambda b: "/bin/ping")
    monkeypatch.setattr(ec.subprocess, "run", lambda args, **kw: calls.append(args) or Done(0, "Reply: time=12ms"))
    rows = _rows(endpoint_kind="ping", endpoint_host="10.0.0.1")
    assert rows["reachable"]["status"] == "ok" and rows["response_time"]["value"] == 12.0
    assert calls[0][-1] == "10.0.0.1" and ("-n" in calls[0] or "-c" in calls[0])
    monkeypatch.setattr(ec.subprocess, "run", lambda args, **kw: Done(1))
    assert _rows(endpoint_kind="ping", endpoint_host="10.0.0.1")["reachable"]["status"] == "crit"
    assert _rows(endpoint_kind="ping", endpoint_host="-f")["reachable"]["status"] == "crit"   # option injection
    monkeypatch.setattr(ec.shutil, "which", lambda b: None)
    assert _rows(endpoint_kind="ping", endpoint_host="10.0.0.1")["reachable"]["status"] == "n_a"


def test_endpoint_tls_expiry(monkeypatch):
    th = {"warn": 30, "crit": 7}

    class Sock:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    def ctx_for(days=None, error=None):
        class TLS(Sock):
            def getpeercert(self):
                when = time.gmtime(time.time() + days * 86400 + 3600)
                return {"notAfter": time.strftime("%b %d %H:%M:%S %Y GMT", when), "subject": ((("commonName", "x"),),)}

        class Ctx:
            def wrap_socket(self, raw, server_hostname):
                if error:
                    raise error
                return TLS()
        return lambda: Ctx()

    monkeypatch.setattr(ec.socket, "create_connection", lambda addr, timeout: Sock())
    import ipaddress
    monkeypatch.setattr("grc.modules.db_health.netguard.check_host", lambda h, allow_private: [ipaddress.ip_address("93.184.216.34")])
    e = lambda: ec.connect({"endpoint_kind": "http", "endpoint_url": "https://example.test/"})  # noqa: E731
    for days, want in ((90, "ok"), (30, "warn"), (8, "warn"), (7, "crit"), (-1, "crit")):
        monkeypatch.setattr(ec.ssl, "create_default_context", ctx_for(days))
        st, val, det = ec.tls_expiry(e(), th)
        assert (st, val) == (want, days) and det["subject"] == "commonName=x", (days, st, val)
    err = ssl.SSLCertVerificationError(1, "verify failed")
    err.verify_message = "self-signed certificate"
    monkeypatch.setattr(ec.ssl, "create_default_context", ctx_for(error=err))
    st, val, det = ec.tls_expiry(e(), th)
    assert st == "crit" and val is None and "self-signed" in det["note"]
