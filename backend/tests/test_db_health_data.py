"""DB health data platform: metric recording + downsampling + ranges, query-stat deltas with counter
reset, plan snapshots + comparison, Grafana JSON API shapes, MCP JSON-RPC and tenant isolation."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from grc.models import get_db
from grc.modules.db_health import metrics, router_data
from grc.routers.auth_router import require_auth
from tests.pg_scratch import scratch_session

NOW = datetime.utcnow()


def _app(db):
    app = FastAPI()
    app.include_router(router_data.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: SimpleNamespace(id=1, username="tester")
    for dep in router_data.router.dependencies:
        app.dependency_overrides[dep.dependency] = lambda: True
    app.dependency_overrides[router_data._require_execute] = lambda: True
    return TestClient(app)


def _plan(root_cost, second_op, second_cost, insights=()):
    return {"engine": "postgres_sql", "source": "EXPLAIN", "insights": list(insights), "raw": None, "nodes": [
        {"id": 1, "parent": None, "op": "Hash Join", "object": None, "rows": 100, "cost": root_cost, "warnings": []},
        {"id": 2, "parent": 1, "op": "Seq Scan", "object": "orders", "rows": 50000, "cost": 800.0, "warnings": []},
        {"id": 3, "parent": 1, "op": second_op, "object": "customers", "rows": 10, "cost": second_cost, "warnings": []}]}


def test_compare_plans_verdicts():
    a = _plan(1000.0, "Index Scan", 100.0, ["ok"])
    worse = router_data.compare_plans(a, _plan(1500.0, "Seq Scan", 600.0, ["Full table scan on customers"]))
    assert worse["verdict"] == "regressed" and worse["cost_change_pct"] == 50.0
    assert [n["op"] for n in worse["only_in_a"]] == ["Index Scan"] and [n["op"] for n in worse["only_in_b"]] == ["Seq Scan"]
    assert {m["path"] for m in worse["matched"]} == {"Hash Join", "Hash Join > Seq Scan [orders]"}
    root = next(m for m in worse["matched"] if m["path"] == "Hash Join")
    assert root["cost_delta"] == 500.0 and root["rows_delta"] == 0
    assert worse["insights"] == {"added": ["Full table scan on customers"], "removed": ["ok"]}
    assert router_data.compare_plans(_plan(1500.0, "Seq Scan", 600.0), a)["verdict"] == "improved"
    same = router_data.compare_plans(a, _plan(1100.0, "Index Scan", 100.0))
    assert same["verdict"] == "same" and not same["only_in_a"] and not same["only_in_b"] and len(same["matched"]) == 3
    assert router_data.compare_plans({"nodes": []}, {"nodes": []})["verdict"] == "same"


def _run(db, conn_id, ago, status, connections, q1=None, tenant_id=1, extra=()):
    from grc.models import DbHealthRun
    res = [{"key": "connections", "label": "Connections", "unit": "%", "thresholds": {}, "status": "ok",
            "value": connections, "detail": {}},
           {"key": "flag", "label": "Flag", "unit": "", "thresholds": {}, "status": "ok", "value": True, "detail": {}},
           {"key": "replication_lag", "label": "Lag", "unit": "s", "thresholds": {}, "status": "n_a", "value": None,
            "detail": {"note": "no replicas"}}, *extra]
    if q1:
        calls, total = q1
        res.append({"key": "top_queries", "label": "Slowest", "unit": "ms", "thresholds": {"warn": 500, "crit": 5000},
                    "status": "ok", "value": round(total / max(calls, 1), 1), "detail": {"queries": [
                        {"queryid": "q1", "calls": calls, "total_ms": total, "mean_ms": total / max(calls, 1), "rows": 1,
                         "query": "SELECT * FROM orders WHERE id = 42 AND name = 'bob'"},
                        {"query_id": "q2", "calls": 1, "total_ms": 1.0, "mean_ms": 1.0, "rows": 1, "query": "SELECT 1"}]}})
    t = NOW - ago
    r = DbHealthRun(tenant_id=tenant_id, connection_id=conn_id, engine="postgres_sql", status=status, results=res,
                    summary={}, trigger="schedule", started_at=t, finished_at=t)
    db.add(r)
    db.commit()
    return r, metrics.record_run(db, r)


def test_data_platform_end_to_end(monkeypatch):
    from grc.models import DbHealthMetric, DbHealthPlan, DbHealthQueryStat, IntegrationConnection, Tenant
    with scratch_session(full_schema=True) as db:
        db.add_all([Tenant(id=1, name="t1", slug="t1"), Tenant(id=2, name="t2", slug="t2")])
        db.flush()
        c = IntegrationConnection(tenant_id=1, connection_name="pg", integration_type="postgres_sql",
                                  category="database", console_url="db-01", is_active=True)
        db.add(c)
        db.commit()
        tenant = [[1]]
        monkeypatch.setattr(router_data, "get_user_tenants", lambda user, db: tenant[0])
        cl = _app(db)

        # ── recording + query deltas (yesterday first so deltas chain in time order) ──
        day, m = timedelta(days=1), timedelta(minutes=1)
        _run(db, c.id, day + 10 * m, "ok", 10, q1=(1, 10.0))
        _run(db, c.id, day + 5 * m, "ok", 20, q1=(3, 40.0))
        snap = {"key": "config_changes", "label": "Config", "unit": "changes", "thresholds": {}, "status": "ok",
                "value": 0, "detail": {"note": "baseline recorded", "_snapshot": {"work_mem": "4MB"}}}
        r1, n = _run(db, c.id, 10 * m, "ok", 30, q1=(10, 100.0), extra=[snap])
        assert n == 3                                   # connections, top_queries, config_changes (bool / None skipped)
        r2, _ = _run(db, c.id, 5 * m, "crit", 40, q1=(15, 160.0))
        r3, _ = _run(db, c.id, 2 * m, "ok", 50, q1=(3, 30.0))   # counters reset (restart)
        q1 = db.query(DbHealthQueryStat).filter_by(query_id="q1").order_by(DbHealthQueryStat.ts).all()
        assert [(s.delta_calls, s.delta_ms) for s in q1] == [(0, 0), (2, 30), (7, 60), (5, 60), (3, 30)]
        assert q1[-1].query == "SELECT * FROM orders WHERE id = ? AND name = ?"
        assert db.query(DbHealthQueryStat).filter_by(query_id="q2").count() == 5

        # ── metric ranges + validation ──
        pts = cl.get(f"/db-health/connections/{c.id}/metrics", params={"key": "connections", "range": "1h"}).json()
        assert pts["key"] == "connections" and [p["v"] for p in pts["points"]] == [30, 40, 50]
        assert pts["points"][0]["t"].endswith("Z")
        assert len(cl.get(f"/db-health/connections/{c.id}/metrics", params={"key": "connections", "range": "24h"}).json()["points"]) == 3
        week = cl.get(f"/db-health/connections/{c.id}/metrics", params={"key": "connections", "range": "7d"}).json()["points"]
        assert 2 <= len(week) <= 5 and min(p["v"] for p in week) >= 10 and max(p["v"] for p in week) <= 50
        assert cl.get(f"/db-health/connections/{c.id}/metrics", params={"key": "connections", "range": "2h"}).status_code == 422

        # ── query analytics ──
        top = cl.get(f"/db-health/connections/{c.id}/queries", params={"range": "1h"}).json()
        assert top["total_ms"] == 150 and top["items"][0]["query_id"] == "q1"
        it = top["items"][0]
        assert it["calls"] == 15 and it["total_ms"] == 150 and it["mean_ms"] == 10 and it["share_pct"] == 100.0
        assert len(it["points"]) == 24 and sum(p["v"] for p in it["points"]) == 150
        det = cl.get(f"/db-health/connections/{c.id}/queries/q1", params={"range": "1h"}).json()
        assert sum(p["calls"] for p in det["points"]) == 15
        cmp_ = det["compare"]
        assert cmp_["current"]["mean_ms"] == 10 and cmp_["previous"] == {"calls": 2, "total_ms": 30, "mean_ms": 15}
        assert cmp_["mean_ms_change_pct"] == -33.3 and cmp_["calls_change_pct"] == 650.0
        assert cl.get(f"/db-health/connections/{c.id}/queries/nope").status_code == 404

        # ── saved plans ──
        from grc.modules.compliance_plugins.services import credentials
        from grc.modules.db_health import explain
        monkeypatch.setattr(credentials, "resolve_credentials_for_connection", lambda conn: {})
        plans = iter([{**_plan(1000.0, "Index Scan", 100.0), "raw": "x" * 300_000}, _plan(1500.0, "Seq Scan", 600.0)])
        monkeypatch.setattr(explain, "plan_for", lambda conn, creds, qid, q: next(plans))
        pa = cl.post(f"/db-health/connections/{c.id}/plans", json={"label": "before", "query_id": "q1"}).json()
        assert pa["plan"]["raw"] is None and pa["plan"]["raw_dropped"] and pa["created_by"] == "tester"
        pb = cl.post(f"/db-health/connections/{c.id}/plans", json={"label": "after", "query_id": "q1"}).json()
        assert cl.post(f"/db-health/connections/{c.id}/plans", json={"label": " "}).status_code == 422
        listed = cl.get(f"/db-health/connections/{c.id}/plans").json()["items"]
        assert [p["label"] for p in listed] == ["after", "before"] and listed[1]["total_cost"] == 1000.0
        diff = cl.get(f"/db-health/plans/{pa['id']}/compare/{pb['id']}").json()
        assert diff["verdict"] == "regressed" and diff["a"]["label"] == "before"

        # ── Grafana ──
        assert cl.get("/db-health/grafana/").status_code == 200
        names = cl.post("/db-health/grafana/search", json={"target": ""}).json()
        assert f"conn:{c.id}:connections" in names and all(n.startswith(f"conn:{c.id}:") for n in names)
        assert cl.post("/db-health/grafana/search", json={"target": "replication"}).json() == [f"conn:{c.id}:replication_lag"]
        rng = {"from": (NOW - timedelta(hours=1)).isoformat() + "Z", "to": (NOW + m).isoformat() + "Z"}
        series = cl.post("/db-health/grafana/query", json={"range": rng, "maxDataPoints": 100, "targets": [
            {"refId": "A", "target": f"conn:{c.id}:connections"}, {"refId": "B", "target": "bogus"}]}).json()
        assert len(series) == 1 and series[0]["target"] == f"conn:{c.id}:connections"
        assert [p[0] for p in series[0]["datapoints"]] == [30, 40, 50]
        assert all(isinstance(p[1], int) and p[1] > 1_600_000_000_000 for p in series[0]["datapoints"])
        ann = cl.post("/db-health/grafana/annotations", json={"range": rng, "annotation": {"name": "health"}}).json()
        assert [(a["run_id"], a["title"]) for a in ann] == [(r2.id, "pg: ok -> crit"), (r3.id, "pg: crit -> ok")]
        assert isinstance(ann[0]["time"], int) and "db-health" in ann[0]["tags"]

        # ── MCP ──
        def rpc(method, params=None, id_=1):
            return cl.post("/db-health/mcp", json={"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}})

        init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}).json()
        assert init["result"]["protocolVersion"] == "2025-06-18" and init["result"]["capabilities"] == {"tools": {}}
        assert cl.post("/db-health/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
        assert rpc("ping").json()["result"] == {}
        tools = {t["name"]: t for t in rpc("tools/list").json()["result"]["tools"]}
        assert set(tools) == {"list_health", "get_connection_health", "get_run", "get_trend", "investigate", "top_queries"}
        assert tools["get_run"]["inputSchema"]["required"] == ["run_id"]

        def call(name, **args):
            res = rpc("tools/call", {"name": name, "arguments": args}).json()["result"]
            assert res["content"][0]["type"] == "text"
            return res, json.loads(res["content"][0]["text"])

        res, run = call("get_run", run_id=r1.id)
        assert not res["isError"] and run["id"] == r1.id and "_snapshot" not in res["content"][0]["text"]
        _, health = call("list_health")
        assert health["items"][0]["id"] == c.id and health["items"][0]["last_run"]["status"] == "ok"
        assert "settings" not in health["items"][0]
        _, ch = call("get_connection_health", connection_id=c.id)
        assert ch["last_run"]["id"] == r3.id
        _, tr = call("get_trend", connection_id=c.id, key="connections", range="1h")
        assert [p["v"] for p in tr["points"]] == [30, 40, 50]
        _, inv = call("investigate", run_id=r2.id, key="top_queries")
        assert inv["source"] == "rules" and inv["fix"]
        _, tq = call("top_queries", connection_id=c.id, range="1h")
        assert tq["items"][0]["query_id"] == "q1"
        bad, err = call("get_run", run_id=999999)
        assert bad["isError"] and err["error"] == "Run not found"
        unknown = rpc("tools/call", {"name": "drop_database", "arguments": {}}).json()
        assert unknown["error"]["code"] == -32602 and "Unknown tool" in unknown["error"]["message"]
        assert rpc("tools/call", {"name": "get_run", "arguments": {"bogus": 1}}).json()["error"]["code"] == -32602
        assert rpc("resources/list").json()["error"]["code"] == -32601

        # ── tenant isolation: another tenant sees nothing of tenant 1 ──
        tenant[0] = [2]
        assert cl.get(f"/db-health/connections/{c.id}/metrics", params={"key": "connections"}).status_code == 404
        assert cl.get(f"/db-health/connections/{c.id}/queries").status_code == 404
        assert cl.get(f"/db-health/connections/{c.id}/plans").status_code == 404
        assert cl.get(f"/db-health/plans/{pa['id']}/compare/{pb['id']}").status_code == 404
        assert cl.post("/db-health/grafana/search", json={}).json() == []
        assert cl.post("/db-health/grafana/query", json={"range": rng, "targets": [{"target": f"conn:{c.id}:connections"}]}).json() == []
        assert cl.post("/db-health/grafana/annotations", json={"range": rng}).json() == []
        assert call("list_health")[1]["items"] == []
        assert call("get_run", run_id=r1.id)[0]["isError"]
        assert call("top_queries", connection_id=c.id)[0]["isError"]
        tenant[0] = [1]

        # ── retention ──
        old = NOW - timedelta(days=40)
        db.add(DbHealthMetric(tenant_id=1, connection_id=c.id, key="connections", ts=old, value=1))
        db.add(DbHealthMetric(tenant_id=2, connection_id=99, key="connections", ts=old, value=1))
        db.commit()
        assert metrics.prune(db, 1) == {"metrics": 1, "query_stats": 0}
        assert db.query(DbHealthMetric).filter(DbHealthMetric.ts < NOW - timedelta(days=30)).count() == 1   # tenant 2 kept
        assert db.query(DbHealthPlan).count() == 2


def test_downsampling_keeps_shape():
    from grc.models import DbHealthMetric, Tenant
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        until = datetime(2026, 11, 27, 12, 0, 0)
        since = until - timedelta(hours=24)
        step = 86400 / 2000
        db.add_all([DbHealthMetric(tenant_id=1, connection_id=7, key="cpu", ts=since + timedelta(seconds=i * step), value=i)
                    for i in range(2000)])
        db.add(DbHealthMetric(tenant_id=1, connection_id=7, key="cpu", ts=since - timedelta(seconds=1), value=1e9))
        db.add(DbHealthMetric(tenant_id=1, connection_id=7, key="other", ts=until, value=1e9))
        db.commit()
        pts = metrics.series(db, 7, "cpu", since, until)
        assert 490 <= len(pts) <= 500
        assert [t for t, _ in pts] == sorted(t for t, _ in pts) and pts[0][0] == since
        assert abs(sum(v for _, v in pts) / len(pts) - 999.5) < 5        # averages, nothing outside the range
        assert pts[0][1] == 1.5 and max(v for _, v in pts) < 2000
        assert len(metrics.series(db, 7, "cpu", since, until, max_points=10)) == 10
