"""DB health dashboards: perf delta math + counter reset, rate limit, bucketing, fleet tiles, alert history
without secrets, alert-rules, saved views validation and /queries order=io."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from grc.models import get_db
from grc.modules.db_health import alerts, metrics, perf, router_data, router_perf, service
from grc.routers.auth_router import require_auth
from tests.pg_scratch import scratch_session

NOW = datetime.utcnow().replace(microsecond=0)


def _app(db, monkeypatch, tids=(1,)):
    monkeypatch.setattr(router_perf, "get_user_tenants", lambda user, db: list(tids))
    monkeypatch.setattr(router_data, "get_user_tenants", lambda user, db: list(tids))
    app = FastAPI()
    for r in (router_perf, router_data):
        app.include_router(r.router)
        for dep in r.router.dependencies:
            app.dependency_overrides[dep.dependency] = lambda: True
        app.dependency_overrides[r._require_execute] = lambda: True
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: SimpleNamespace(id=1, username="tester")
    return TestClient(app)


def _setup_one(db, tenant, name, itype):
    from grc.models import IntegrationConnection
    c = IntegrationConnection(tenant_id=tenant, connection_name=name, integration_type=itype, category="database",
                              console_url=f"{name}-host", is_active=False)
    db.add(c)
    db.commit()
    return c


def _setup(db, *conns):
    from grc.models import IntegrationConnection, Tenant
    db.add_all([Tenant(id=1, name="t1", slug="t1"), Tenant(id=2, name="t2", slug="t2")])
    db.flush()
    out = []
    for tenant, name, itype, cfg in conns:
        c = IntegrationConnection(tenant_id=tenant, connection_name=name, integration_type=itype, category="database",
                                  console_url=f"{name}-host", is_active=True, provider_config=cfg)
        db.add(c)
        out.append(c)
    db.commit()
    return out


# ── pure delta math ───────────────────────────────────────────────────────────

def test_compute_rates_and_counter_reset():
    first = {"gauges": {"active_sessions": 3, "total_sessions": 10, "mem_used_mb": 512, "mem_total_mb": 2048},
             "counters": {"read_bytes": 0, "write_bytes": 0, "reads": 100, "writes": 50, "read_ms": 1000, "write_ms": 0,
                          "xacts": 1000},
             "waits": {"PAGEIOLATCH_SH": 1000.0, "LCK_M_X": 500.0}, "waits_cumulative": True}
    a = perf.compute(first, None, None)
    assert a["read_mb_s"] is None and a["tps"] is None and a["waits"] is None          # first sample is the baseline
    assert a["mem_used_pct"] == 25.0 and a["active_sessions"] == 3
    assert a["raw"]["counters"]["reads"] == 100 and a["raw"]["waits"]["LCK_M_X"] == 500.0
    second = {**first, "counters": {"read_bytes": 10 * 1024 * 1024, "write_bytes": 5 * 1024 * 1024, "reads": 300,
                                    "writes": 150, "read_ms": 3000, "write_ms": 400, "xacts": 1100},
              "waits": {"PAGEIOLATCH_SH": 2000.0, "LCK_M_X": 500.0}}
    b = perf.compute(second, a["raw"], 10.0)
    assert b["read_mb_s"] == 1.0 and b["write_mb_s"] == 0.5 and b["iops"] == 30.0 and b["tps"] == 10.0
    assert b["read_lat_ms"] == 10.0 and b["write_lat_ms"] == 4.0
    assert b["waits"] == {"PAGEIOLATCH_SH": 100.0}                                    # idle wait type left out
    # restart: reads / read_bytes / xacts went down -> no rate for those (and no IOPS: a half reset would dip it)
    third = {**first, "counters": {**second["counters"], "reads": 5, "read_bytes": 0, "read_ms": 1, "xacts": 3,
                                   "writes": 250, "write_ms": 500}, "waits": {"PAGEIOLATCH_SH": 10.0}}
    c = perf.compute(third, b["raw"], 10.0)
    assert c["read_mb_s"] is None and c["read_lat_ms"] is None and c["tps"] is None
    assert c["iops"] is None and c["write_lat_ms"] == 1.0 and c["waits"] == {}
    # gauge waits (Postgres: sessions waiting now) are passed through
    assert perf.compute({"waits": {"Lock": 2}, "waits_cumulative": False}, None, None)["waits"] == {"Lock": 2.0}
    assert perf.compute({"waits": None, "waits_cumulative": True}, a["raw"], 5.0)["waits"] is None


# ── sampling, rate limit, series ──────────────────────────────────────────────

class _FakeEngine:
    CHECKS = service.ENGINES["postgres_sql"].CHECKS
    PERF_SUPPORTS = {"cpu": True, "memory": False, "waits": True, "io": True, "sessions": True}

    def __init__(self):
        self.connects, self.reads = 0, 0

    def connect(self, creds):
        self.connects += 1
        return SimpleNamespace(close=lambda: None)

    def perf(self, target):
        self.reads += 1000
        return {"gauges": {"cpu_sql": 20, "cpu_other": 5, "active_sessions": 2, "total_sessions": 9},
                "counters": {"reads": self.reads, "read_bytes": self.reads * 8192, "xacts": self.reads},
                "waits": {"WRITELOG": float(self.reads)}, "waits_cumulative": True}


def test_sample_rate_limit_series_and_bucketing(monkeypatch):
    from grc.models import DbHealthPerf, DbHealthQueryStat
    eng = _FakeEngine()
    monkeypatch.setitem(service.ENGINES, "postgres_sql", eng)
    guarded = []
    monkeypatch.setattr(service, "guard", lambda conn, creds: guarded.append(conn.id))
    monkeypatch.setattr("grc.modules.compliance_plugins.services.credentials.resolve_credentials_for_connection",
                        lambda conn: {"postgres_password": "s3cret"})
    with scratch_session(full_schema=True) as db:
        c, snmp, other = _setup(db, (1, "pg", "postgres_sql", None), (1, "sw", "snmp_v2c", None),
                                (2, "foreign", "postgres_sql", None))
        t0 = NOW - timedelta(minutes=30)
        first = perf.sample(db, c, now=t0)
        assert eng.connects == 1 and guarded == [c.id] and first.read_mb_s is None
        assert perf.sample(db, c, now=t0 + timedelta(seconds=5)).id == first.id and eng.connects == 1   # rate limited
        second = perf.sample(db, c, now=t0 + timedelta(seconds=10))
        assert eng.connects == 2 and second.tps == 100.0 and second.waits == {"WRITELOG": 100.0}
        assert round(second.read_mb_s, 3) == round(1000 * 8192 / 10 / 1024 / 1024, 3)
        # run hook reuses the open target, never fails the run
        perf.after_run(db, c, SimpleNamespace())
        assert eng.connects == 2 and db.query(DbHealthPerf).count() == 3
        monkeypatch.setattr(eng, "perf", lambda t: 1 / 0)
        monkeypatch.setattr(perf, "MIN_INTERVAL_S", 0)
        perf.after_run(db, c, SimpleNamespace())                                   # swallowed
        monkeypatch.setattr(perf, "MIN_INTERVAL_S", 10)

        # many samples in one hour -> <= 300 buckets
        db.add_all([DbHealthPerf(tenant_id=1, connection_id=c.id, ts=NOW - timedelta(seconds=3 * i), cpu_sql=float(i % 50),
                                 waits={f"W{i % 12}": 1.0 + i % 12}, raw={"counters": {"reads": 1}}) for i in range(1, 1000)])
        db.add(DbHealthQueryStat(tenant_id=1, connection_id=c.id, query_id="q", ts=NOW - timedelta(minutes=5),
                                 delta_calls=1, delta_ms=42.0))
        db.commit()
        cl = _app(db, monkeypatch)
        out = cl.get(f"/db-health/connections/{c.id}/perf", params={"range": "1h"}).json()
        assert out["range"] == "1h" and out["supported"]["cpu"] and not out["supported"]["memory"]
        assert 1 < len(out["points"]) <= 300 and set(out["points"][0]) == {"t", *perf.FIELDS, *perf.EXT_FIELDS}
        assert [p["t"] for p in out["points"]] == sorted(p["t"] for p in out["points"])
        assert len(out["waits"]["types"]) == 9 and out["waits"]["types"][-1] == "Other" and out["waits"]["units"] == "ms_per_s"
        assert out["waits"]["types"][0] == "W11" and all("Other" in p for p in out["waits"]["points"])
        assert sum(p["v"] for p in out["query_ms"]) == 42.0 and out["blocking"] == []
        assert "\"raw\"" not in json.dumps(out) and "counters" not in json.dumps(out)
        assert cl.get(f"/db-health/connections/{c.id}/perf", params={"range": "30d"}).status_code == 422
        assert cl.get(f"/db-health/connections/{other.id}/perf").status_code == 404           # other tenant

        # API sample: rate limited (newest is < 10 s old) and 422 without a collector
        monkeypatch.setattr(eng, "perf", _FakeEngine.perf.__get__(eng))
        r = cl.post(f"/db-health/connections/{c.id}/perf/sample")
        assert r.status_code == 200 and set(r.json()) == {"t", *perf.FIELDS, *perf.EXT_FIELDS}
        assert cl.post(f"/db-health/connections/{snmp.id}/perf/sample").status_code == 422
        assert cl.post(f"/db-health/connections/{other.id}/perf/sample").status_code == 404

        # retention
        db.add(DbHealthPerf(tenant_id=1, connection_id=c.id, ts=NOW - timedelta(days=40)))
        db.commit()
        n = db.query(DbHealthPerf).count()
        metrics.prune(db, 1, days=30)
        assert db.query(DbHealthPerf).count() == n - 1


# ── fleet ─────────────────────────────────────────────────────────────────────

def _run(db, c, status, results, error=None, ago=timedelta(minutes=1)):
    from grc.models import DbHealthRun
    r = DbHealthRun(tenant_id=c.tenant_id, connection_id=c.id, engine=c.integration_type, status=status, results=results,
                    summary={}, trigger="schedule", error=error, started_at=NOW - ago, finished_at=NOW - ago)
    db.add(r)
    db.commit()
    return r


def _row(key, status, value, unit="", detail=None, label=None):
    return {"key": key, "label": label or key, "unit": unit, "thresholds": {}, "status": status, "value": value,
            "detail": detail or {}}


def test_fleet_tiles_offline_and_collectors(monkeypatch):
    from grc.models import DbHealthPerf
    with scratch_session(full_schema=True) as db:
        sql, pg, down, never, foreign = _setup(
            db, (1, "sql1", "mssql_sql", None), (1, "pg1", "postgres_sql", {"db_health": {"enabled": False}}),
            (1, "down", "mysql_sql", None), (1, "never", "redis_db", None), (2, "foreign", "postgres_sql", None))
        revoked = _setup_one(db, 1, "revoked", "postgres_sql")
        _run(db, revoked, "crit", [], error="could not connect: agent revoked")   # not monitored: not counted
        from grc.models import IntegrationConnection
        agent_pg = IntegrationConnection(tenant_id=1, connection_name="agent-pg", integration_type="postgres_sql",
                                         category="collector", console_url="pc", is_active=True)
        db.add(agent_pg)
        db.commit()
        _run(db, agent_pg, "crit", [], error="could not connect: PostgreSQL host and username are required")
        _run(db, sql, "crit", [_row("blocking", "crit", 12, "sessions", {"longest_wait_s": 400}),
                               _row("deadlocks", "crit", 276.0, "per day", {"count_7d": 1932}),
                               _row("connections", "ok", 40, "%"), _row("backup_full", "error", None)])
        _run(db, pg, "ok", [_row("blocking", "ok", 0), _row("deadlocks", "ok", 0.0, "per day", {"deadlocks_total": 0}),
                            _row("connections", "warn", 85, "%")])
        _run(db, down, "crit", [], error="could not connect: timed out")
        _run(db, foreign, "crit", [])
        db.add(DbHealthPerf(tenant_id=1, connection_id=sql.id, ts=NOW, cpu_sql=60.0, cpu_other=20.0, threads_used=450.0,
                            threads_max=512.0, mem_used_mb=7000.0, mem_total_mb=8192.0, mem_used_pct=85.4,
                            active_sessions=7.0, total_sessions=40.0, raw={"counters": {"reads": 99}}))
        db.commit()
        out = _app(db, monkeypatch).get("/db-health/fleet").json()
        assert out["tiles"] == {"servers": 5, "healthy": 1, "warning": 0, "critical": 1, "offline": 1,
                                "blocking": 12, "deadlocks": 1932}
        items = {i["name"]: i for i in out["items"]}
        assert set(items) == {"sql1", "pg1", "down", "never", "agent-pg"}
        assert items["agent-pg"]["paused"] and items["agent-pg"]["status"] == "none"   # agent-backed: opt-in, not offline
        assert "agent-pg" not in {a["name"] for a in out["attention"]}
        rows = {r["name"]: r for r in service.connection_rows(db, [1])}
        assert "revoked" not in rows                                  # deleted login: not listed
        assert rows["agent-pg"]["last_run"] is None and rows["pg1"]["last_run"]["status"] == "ok"   # paused: no stale offline
        from grc.models import DbHealthRun, ITAsset
        host = ITAsset(tenant_id=1, name="host", asset_type="infrastructure", status="active")
        db.add(host)
        db.flush()
        db.query(DbHealthRun).update({DbHealthRun.asset_id: host.id})
        db.commit()
        on_asset = {i["connection"]["name"] for i in service.for_asset(db, [1], host.id)}
        assert on_asset == {"sql1", "pg1", "down"}   # no revoked login, no paused agent login's old connect failure
        t = items["sql1"]["tiles"]
        assert t["cpu"] == {"value": 80.0, "sql": 60.0, "other": 20.0, "status": "warn", "source": "engine"}
        assert t["threads"] == {"free": 62.0, "used": 450.0, "max": 512.0, "status": "warn"}
        assert t["memory"]["pct"] == 85.4 and t["memory"]["status"] == "ok"
        assert t["sessions"] == {"active": 7.0, "total": 40.0, "status": "ok"}
        assert t["blocking"] == {"value": 12, "max_wait_s": 400, "now": None, "status": "crit"}
        assert t["deadlocks"] == {"value": 1932, "per_hr": 11.5, "status": "crit"}
        assert t["collectors"] == {"healthy": 3, "failing": 1, "status": "warn"}
        assert items["pg1"]["paused"] and items["pg1"]["tiles"]["cpu"]["value"] is None
        assert items["pg1"]["tiles"]["sessions"]["status"] == "warn"
        assert not items["down"]["online"] and items["down"]["tiles"]["collectors"]["status"] == "none"
        assert items["never"]["status"] == "none" and items["never"]["last_check"] is None
        att = out["attention"]
        assert [a["name"] for a in att] == ["down", "sql1"] and att[0]["status"] == "error"
        assert att[1]["summary"].startswith("Blocking 12, Deadlocks 1932 (11.5/hr)")
        assert "\"raw\"" not in json.dumps(out)


# ── alerts ────────────────────────────────────────────────────────────────────

def test_alert_history_without_secrets_and_rules(monkeypatch):
    from grc.models import DbHealthAlert
    from grc.modules.report_scheduler import mailer
    secret_url = "https://hooks.slack.com/services/T000/B000/XXXXSECRET"

    def boom(url, payload):
        raise RuntimeError(f"failed POST {url} for ops@corp.example")
    monkeypatch.setattr(alerts, "_post", boom)
    monkeypatch.setattr(mailer, "resolve_smtp", lambda db, tid: None)
    with scratch_session(full_schema=True) as db:
        notify = {"emails": ["ops@corp.example", "dba@corp.example"], "slack": secret_url, "webhook": None,
                  "teams": None, "in_app_user_ids": [], "on": "warn"}
        c, foreign = _setup(db, (1, "pg", "postgres_sql", {"db_health": {
            "notify": notify, "thresholds": {"connections": {"warn": 70}}}}), (2, "x", "postgres_sql", None))
        run = SimpleNamespace(id=9, status="crit", error=None, results=[
            {"key": "connections", "label": "Connections", "status": "crit", "value": 95, "unit": "%"}])
        assert alerts.notify_if_worse(db, c, run, SimpleNamespace(status="ok"), notify) == "alert"
        assert alerts.notify_if_worse(db, c, SimpleNamespace(id=10, status="ok", error=None, results=[]),
                                      SimpleNamespace(status="crit"), notify) == "recovered"
        db.add(DbHealthAlert(tenant_id=2, connection_id=foreign.id, event="alert", status="crit", channels=[]))
        db.commit()
        rows = db.query(DbHealthAlert).filter_by(tenant_id=1).order_by(DbHealthAlert.id).all()
        assert [r.event for r in rows] == ["alert", "recovered"]
        ch = {x["channel"]: x for x in rows[0].channels}
        assert ch["email"] == {"channel": "email", "ok": False, "count": 2, "error": "SMTP not configured"}
        assert ch["slack"]["ok"] is False and ch["slack"]["count"] == 1 and "<url>" in ch["slack"]["error"]
        assert rows[0].checks == [{"key": "connections", "label": "Connections", "status": "crit", "value": 95}]
        cl = _app(db, monkeypatch)
        hist = cl.get("/db-health/alerts/history").json()
        dump = json.dumps(hist)
        assert len(hist["items"]) == 2 and hist["next_before_id"] is None
        assert "hooks.slack.com" not in dump and "SECRET" not in dump and "@" not in dump
        assert hist["items"][0]["event"] == "recovered" and hist["items"][1]["connection_name"] == "pg"
        page = cl.get("/db-health/alerts/history", params={"limit": 1}).json()
        assert len(page["items"]) == 1 and page["next_before_id"] == page["items"][0]["id"]
        older = cl.get("/db-health/alerts/history", params={"limit": 1, "before_id": page["next_before_id"]}).json()
        assert older["items"][0]["event"] == "alert"
        assert cl.get("/db-health/alerts/history", params={"event": "alert"}).json()["items"][0]["event"] == "alert"
        assert cl.get("/db-health/alerts/history", params={"event": "x"}).status_code == 422

        rules = cl.get("/db-health/alert-rules").json()
        dump = json.dumps(rules)
        assert "hooks.slack.com" not in dump and "@" not in dump
        (r,) = [i for i in rules["items"] if i["connection_id"] == c.id]
        assert len(rules["items"]) == 1                                            # tenant 2 hidden
        assert r["enabled"] and r["on"] == "warn"
        assert r["channels"] == {"email": 2, "slack": True, "teams": False, "webhook": False, "in_app": 0}
        th = {t["key"]: t for t in r["thresholds"]}
        assert th["connections"] == {"key": "connections", "label": "Connections vs. max_connections", "warn": 70.0,
                                     "crit": 90, "custom": True}
        assert th["version_support"]["warn"] == 180 and "availability" not in th
    assert "@" not in alerts.scrub("mail to a@b.example failed") and "<url>" in alerts.scrub("x https://h/y?k=1")


# ── views ─────────────────────────────────────────────────────────────────────

def test_views_validation(monkeypatch):
    with scratch_session(full_schema=True) as db:
        c, foreign = _setup(db, (1, "pg", "postgres_sql", None), (2, "x", "postgres_sql", None))
        cl = _app(db, monkeypatch)
        ok = cl.post("/db-health/views", json={"name": " Prod ", "panels": [
            {"connection_id": c.id, "metric": "cpu"}, {"connection_id": c.id, "metric": "check:connections", "title": " Conn "}]})
        assert ok.status_code == 200, ok.text
        v = ok.json()
        assert v["name"] == "Prod" and v["created_by"] == "tester" and v["panels"][1] == {
            "connection_id": c.id, "metric": "check:connections", "title": "Conn"}
        bad = [{"name": "a", "panels": [{"connection_id": c.id, "metric": "disk"}]},
               {"name": "a", "panels": [{"connection_id": c.id, "metric": "check:nope"}]},
               {"name": "a", "panels": [{"connection_id": foreign.id, "metric": "cpu"}]},
               {"name": "a", "panels": [{"connection_id": c.id, "metric": "cpu"}] * 13},
               {"name": "", "panels": []}, {"name": "x" * 101, "panels": []}]
        for body in bad:
            assert cl.post("/db-health/views", json=body).status_code == 422, body
        assert cl.post("/db-health/views", json={"name": "Prod", "panels": []}).status_code == 409
        other = cl.post("/db-health/views", json={"name": "Other", "panels": []}).json()
        assert cl.put(f"/db-health/views/{other['id']}", json={"name": "Prod"}).status_code == 409
        up = cl.put(f"/db-health/views/{other['id']}", json={"panels": [{"connection_id": c.id, "metric": "waits"}]})
        assert up.status_code == 200 and up.json()["name"] == "Other" and up.json()["panels"][0]["metric"] == "waits"
        assert cl.put(f"/db-health/views/{other['id']}", json={"panels": [{"connection_id": foreign.id,
                                                                           "metric": "cpu"}]}).status_code == 422
        assert [x["name"] for x in cl.get("/db-health/views").json()["items"]] == ["Other", "Prod"]
        cl2 = _app(db, monkeypatch, tids=(2,))
        assert cl2.get("/db-health/views").json()["items"] == []
        assert cl2.delete(f"/db-health/views/{v['id']}").status_code == 404
        assert cl2.post("/db-health/views", json={"name": "Prod", "panels": []}).status_code == 200   # per tenant
        cl = _app(db, monkeypatch)
        assert cl.delete(f"/db-health/views/{v['id']}").json() == {"deleted": v["id"]}
        assert [x["name"] for x in cl.get("/db-health/views").json()["items"]] == ["Other"]


# ── query analytics by I/O ────────────────────────────────────────────────────

def _qrun(db, c, ago, queries):
    from grc.models import DbHealthRun
    t = NOW - ago
    r = DbHealthRun(tenant_id=1, connection_id=c.id, engine=c.integration_type, status="ok", summary={}, trigger="schedule",
                    started_at=t, finished_at=t, results=[{"key": "top_queries", "label": "Slowest", "unit": "ms",
                                                           "thresholds": {}, "status": "ok", "value": 1.0,
                                                           "detail": {"queries": queries}}])
    db.add(r)
    db.commit()
    metrics.record_run(db, r)


def test_queries_order_by_io(monkeypatch):
    from grc.models import DbHealthQueryIo
    with scratch_session(full_schema=True) as db:
        (c,) = _setup(db, (1, "pg", "postgres_sql", None))
        q = lambda qid, calls, ms, reads, io: {"queryid": qid, "calls": calls, "total_ms": ms, "mean_ms": 1, "rows": 1,  # noqa: E731
                                               "query": "SELECT 1", "reads": reads, "io_ms": io}
        m = timedelta(minutes=1)
        _qrun(db, c, 30 * m, [q("cpu", 10, 1000.0, 10, 1.0), q("disk", 10, 100.0, 100, 10.0), q("my", 1, 1.0, 5, None)])
        _qrun(db, c, 20 * m, [q("cpu", 20, 9000.0, 20, 2.0), q("disk", 20, 600.0, 5100, 810.0), q("my", 2, 2.0, 900, None)])
        _qrun(db, c, 10 * m, [q("cpu", 30, 9500.0, 30, 3.0), q("disk", 1, 10.0, 50, 5.0), q("my", 3, 3.0, 1000, None)])  # disk reset
        assert db.query(DbHealthQueryIo).filter_by(query_id="disk").order_by(DbHealthQueryIo.ts).with_entities(
            DbHealthQueryIo.delta_reads).all() == [(0,), (5000,), (50,)]
        cl = _app(db, monkeypatch)
        url = f"/db-health/connections/{c.id}/queries"
        by_time = cl.get(url, params={"range": "1h"}).json()
        assert by_time["order"] == "time" and [i["query_id"] for i in by_time["items"]][:2] == ["cpu", "disk"]
        by_io = cl.get(url, params={"range": "1h", "order": "io"}).json()["items"]
        assert [i["query_id"] for i in by_io] == ["disk", "cpu"]                     # "my" has no io_ms
        assert by_io[0]["io_ms"] == 805.0 and by_io[0]["reads"] == 5050 and by_io[0]["total_ms"] == 510.0
        by_reads = cl.get(url, params={"range": "1h", "order": "reads"}).json()["items"]
        assert [i["query_id"] for i in by_reads] == ["disk", "my", "cpu"]
        assert by_reads[1]["io_ms"] is None and by_reads[1]["reads"] == 995
        assert cl.get(url, params={"order": "cpu"}).status_code == 422


def test_compute_extra_metrics_and_host_cpu():
    """Deadlocks/min, execution ms/s, cache hit % and host CPU come from counter deltas; host CPU fills an
    engine without its own CPU figure."""
    prev = {"counters": {"deadlocks": 2, "exec_ms": 1000, "cache_req": 1000, "cache_miss": 10, "cpu_idle": 800, "cpu_total": 1000}}
    data = {"gauges": {"blocked": 3, "blocked_wait_s": 4.5, "bp_mb": 128},
            "counters": {"deadlocks": 5, "exec_ms": 3000, "cache_req": 2000, "cache_miss": 20, "cpu_idle": 860, "cpu_total": 1100}}
    v = perf.compute(data, prev, 60)
    e = v["ext"]
    assert e["deadlocks_min"] == 3.0 and e["exec_ms_s"] == round(2000 / 60, 3) and e["cache_hit_pct"] == 99.0
    assert e["cpu_host"] == 40.0 and v["cpu_other"] == 40.0 and v["cpu_sql"] is None
    assert e["blocked"] == 3 and e["bp_mb"] == 128
    reset = perf.compute({"counters": {"deadlocks": 1, "cpu_idle": 1, "cpu_total": 2}}, prev, 60)["ext"]
    assert reset["deadlocks_min"] is None and reset["cpu_host"] is None      # counter went down: no rate


def test_host_metrics_local_only_when_allowed_and_loopback(monkeypatch):
    from grc.modules.db_health import hostmetrics
    conn = SimpleNamespace(tenant_id=1, integration_type="postgres_sql", console_url=None, id=5)
    monkeypatch.setattr(hostmetrics, "_remote", lambda db, c, h: None)
    monkeypatch.setattr(hostmetrics, "_local", lambda: {"gauges": {}, "counters": {}, "source": "local"})
    monkeypatch.delenv("DB_HEALTH_LOCAL_HOST_METRICS", raising=False)
    assert hostmetrics.collect(None, conn, {"postgres_host": "127.0.0.1"}) is None            # off by default
    monkeypatch.setenv("DB_HEALTH_LOCAL_HOST_METRICS", "1")
    assert hostmetrics.collect(None, conn, {"postgres_host": "127.0.0.1"})["source"] == "local"
    assert hostmetrics.collect(None, conn, {"postgres_host": "/var/run/postgresql"})["source"] == "local"  # socket
    assert hostmetrics.collect(None, conn, {"postgres_host": "db.example.com"}) is None      # never for a remote host


def test_perf_alert_rules_validate_fire_once_and_recover(monkeypatch):
    """CPU > 80 for 5 min: fires once when every sample in the window breaches, never twice, recovers when clear."""
    import pytest
    from grc.models import DbHealthAlert, DbHealthPerf
    from grc.modules.db_health import perfalerts
    for bad in ("x", [{"metric": "disk"}], [{"metric": "cpu", "op": "=", "value": 1}], [{"metric": "cpu", "value": -1}],
                [{"metric": "cpu", "value": 1, "minutes": 999}], [{"metric": "cpu", "value": 1}] * 2,
                [{"metric": "cpu", "value": float("nan")}]):
        with pytest.raises(ValueError):
            perfalerts.validate(bad)
    rule = perfalerts.validate([{"metric": "cpu", "op": ">", "value": 80, "minutes": 5}])
    sent = []
    monkeypatch.setattr(alerts, "deliver", lambda db, conn, run, kind, msg, cfg: (sent.append((kind, msg["subject"])),
        db.add(DbHealthAlert(tenant_id=conn.tenant_id, connection_id=conn.id, event=kind, status=msg["status"],
                             subject=msg["subject"], checks=msg["checks"], channels=[])), db.commit()))
    with scratch_session(full_schema=True) as db:
        (c,) = _setup(db, (1, "pg", "postgres_sql", {"db_health": {"perf_alerts": rule, "notify": {"in_app_user_ids": [1]}}}))

        def at(mins_ago, cpu):
            db.add(DbHealthPerf(tenant_id=1, connection_id=c.id, ts=NOW - timedelta(minutes=mins_ago), cpu_sql=cpu, cpu_other=0.0))
            db.commit()
        at(4, 95.0)
        assert perfalerts.evaluate(db, c, NOW) == []                 # one sample is not "for 5 minutes" yet
        at(2, 92.0)
        assert perfalerts.evaluate(db, c, NOW) == ["alert"] and "CPU above 80" in sent[0][1]
        assert perfalerts.evaluate(db, c, NOW) == []                 # never sent twice
        later = NOW + timedelta(minutes=10)
        for m in (3, 1):
            db.add(DbHealthPerf(tenant_id=1, connection_id=c.id, ts=later - timedelta(minutes=m), cpu_sql=20.0, cpu_other=0.0))
        db.commit()
        assert perfalerts.evaluate(db, c, later) == ["recovered"]
        assert perfalerts.state([90, 10], {"op": ">", "value": 80}) is None     # mixed window: no change


def test_running_queries_permission_cache_and_masking(monkeypatch):
    from fastapi import HTTPException
    from grc.modules.db_health import engine, postgres_checks as pg
    with scratch_session(full_schema=True) as db:
        c, snmp, other = _setup(db, (1, "pg", "postgres_sql", None), (1, "sw", "snmp_v2c", None), (2, "x", "postgres_sql", None))
        calls = []

        class T:
            def close(self):
                pass
        monkeypatch.setattr(pg, "connect", lambda creds: T())
        monkeypatch.setattr(pg, "running", lambda t: (calls.append(1), [{"session": "7", "query": engine.mask("SELECT * FROM u WHERE pw = 'secret'")}])[1])
        monkeypatch.setattr("grc.modules.compliance_plugins.services.credentials.resolve_credentials_for_connection", lambda conn: {})
        monkeypatch.setattr(service, "guard", lambda conn, creds: None)
        router_perf._RUNNING.clear()
        cl = _app(db, monkeypatch)
        r = cl.get(f"/db-health/connections/{c.id}/running")
        assert r.status_code == 200 and "secret" not in r.text and r.json()["items"][0]["session"] == "7"
        assert cl.get(f"/db-health/connections/{c.id}/running").status_code == 200 and len(calls) == 1    # 5 s cache
        assert cl.get(f"/db-health/connections/{snmp.id}/running").status_code == 422
        assert cl.get(f"/db-health/connections/{other.id}/running").status_code == 404                 # other tenant
        # execute permission is required: without the override the dependency refuses
        app_dep = router_perf._require_execute
        cl.app.dependency_overrides[app_dep] = lambda: (_ for _ in ()).throw(HTTPException(403, "no"))
        assert cl.get(f"/db-health/connections/{c.id}/running").status_code == 403


def test_queries_exact_window_validation(monkeypatch):
    with scratch_session(full_schema=True) as db:
        (c,) = _setup(db, (1, "pg", "postgres_sql", None))
        cl = _app(db, monkeypatch)
        base = f"/db-health/connections/{c.id}/queries"
        s, e = (NOW - timedelta(hours=1)).isoformat() + "Z", NOW.isoformat() + "Z"
        assert cl.get(base, params={"start": s, "end": e}).status_code == 200
        assert cl.get(base, params={"start": s}).status_code == 422
        assert cl.get(base, params={"start": e, "end": s}).status_code == 422
        assert cl.get(base, params={"start": (NOW - timedelta(days=9)).isoformat(), "end": e}).status_code == 422
