"""DB & Device Health operations: calculated metrics (safe eval), templates, bulk import, SLO math, K8s checks."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from grc.modules.db_health import k8s_checks as kc
from grc.modules.db_health import ops
from grc.modules.db_health import router_ops as ro
from tests.pg_scratch import scratch_session

USER = NS(id=1)


# ---------------------------------------------------------------- calculated metrics
@pytest.mark.parametrize("expr, want", [
    ("connections / max_connections * 100", 40.0), ("-(b - a) + 2", 6.0), ("min(a, b, 3) + max(a, 1)", 8.0),
    ("abs(b - a) * 1.5", 6.0), ("round(a / 3, 2)", 2.0), ("round(10 / 4)", 2.0),
])
def test_safe_eval_accepts(expr, want):
    vals = {"connections": 40, "max_connections": 100, "a": 6, "b": 2}
    assert ops.evaluate(ops.parse_expr(expr), vals) == pytest.approx(want)


@pytest.mark.parametrize("expr", [
    "__import__('os').system('id')", "a.__class__", "(lambda: 1)()", "9**9**9", "2 ** 10", "open('x')",
    "a if b else c", "[a, b]", "a < b", "'x' * 3", "a // b", "a % b", "min(*a)", "round(a, ndigits=2)",
    "_secret", "A", "x" * 201, "", "a; b", "a and b", "True + 1", "globals()", "a[0]", "f'{a}'",
])
def test_safe_eval_rejects(expr):
    with pytest.raises(ValueError):
        ops.parse_expr(expr)


def test_calculated_rows_grading_and_errors():
    results = [{"key": "connections", "value": 90, "status": "warn"}, {"key": "max_connections", "value": 100, "status": "ok"},
               {"key": "zero", "value": 0, "status": "ok"}, {"key": "broken", "value": None, "status": "error"}]
    calc = ops.validate_calculated([
        {"key": "calc_conn_pct", "label": "Conn %", "expr": "connections / max_connections * 100", "unit": "%",
         "warn": 80, "crit": 95},
        {"key": "calc_headroom", "expr": "max_connections - connections", "warn": 20, "crit": 5, "low_is_bad": True},
        {"key": "calc_div0", "expr": "connections / zero"},
        {"key": "calc_missing", "expr": "broken + 1"},
        {"key": "calc_plain", "expr": "connections + 1"},
    ], ["connections", "max_connections", "zero", "broken"])
    rows = {r["key"]: r for r in ops.calculated_rows(results, calc)}
    assert rows["calc_conn_pct"]["status"] == "warn" and rows["calc_conn_pct"]["value"] == 90
    assert rows["calc_conn_pct"]["thresholds"] == {"warn": 80, "crit": 95} and rows["calc_conn_pct"]["unit"] == "%"
    assert rows["calc_headroom"]["status"] == "warn" and rows["calc_headroom"]["value"] == 10
    assert rows["calc_div0"]["status"] == "error" and rows["calc_div0"]["detail"]["note"] == "division by zero"
    assert rows["calc_missing"]["status"] == "error" and "broken" in rows["calc_missing"]["detail"]["note"]
    assert rows["calc_plain"]["status"] == "ok" and rows["calc_plain"]["thresholds"] == {}
    huge = ops.calculated_rows([{"key": "a", "value": 1e308, "status": "ok"}], [{"key": "calc_x", "expr": "a * a * 10"}])
    assert huge[0]["status"] == "error" and "finite" in huge[0]["detail"]["note"]


@pytest.mark.parametrize("bad", [
    "nope", [{"key": "conn", "expr": "a"}], [{"key": "calc_a", "expr": "a.b"}],
    [{"key": "calc_a", "expr": "a"}, {"key": "calc_a", "expr": "a"}], [{"key": "calc_a", "expr": "a", "warn": "x"}],
    [{"key": "calc_a", "expr": "a", "warn": 10, "crit": 5}], [{"key": "calc_a", "expr": "unknown_check"}],
    [{"key": f"calc_{i}", "expr": "a"} for i in range(21)],
])
def test_validate_calculated_rejects(bad):
    with pytest.raises(ValueError):
        ops.validate_calculated(bad, ["a"])


# ---------------------------------------------------------------- templates (Postgres)
def _setup(db, monkeypatch):
    from grc.models import GRCUser, IntegrationConnection, Tenant
    db.add_all([Tenant(id=1, name="t1", slug="t1"), Tenant(id=2, name="t2", slug="t2"),
                GRCUser(id=1, username="ops", email="ops@t.test", display_name="Ops", is_active=True)])
    db.flush()
    pg = IntegrationConnection(tenant_id=1, connection_name="pg", integration_type="postgres_sql", category="database",
                               console_url="db1", is_active=True,
                               provider_config={"db_health": {"schedule": "*/5 * * * *", "enabled": False,
                                                              "thresholds": {"connections": {"warn": 50, "crit": 90}}}})
    pg2 = IntegrationConnection(tenant_id=1, connection_name="pg2", integration_type="postgres_sql", category="database",
                                console_url="db2", is_active=True, provider_config={"db_health": {"enabled": False}})
    my = IntegrationConnection(tenant_id=1, connection_name="my", integration_type="mysql_sql", category="database",
                               console_url="db3", is_active=True)
    other = IntegrationConnection(tenant_id=2, connection_name="pg-other", integration_type="postgres_sql",
                                  category="database", console_url="db4", is_active=True)
    db.add_all([pg, pg2, my, other])
    db.commit()
    monkeypatch.setattr(ro, "get_user_tenants", lambda user, db: [1])
    return pg, pg2, my, other


def test_templates_create_apply_and_engine_mismatch(monkeypatch):
    with scratch_session(full_schema=True) as db:
        pg, pg2, my, other = _setup(db, monkeypatch)
        t = ro.create_template(ro.TemplateIn(name="prod pg", from_connection_id=pg.id), db, USER)
        assert t["engine"] == "postgres_sql" and t["settings"]["schedule"] == "*/5 * * * *"
        assert "enabled" not in t["settings"] and t["settings"]["thresholds"]["connections"] == {"warn": 50, "crit": 90}
        with pytest.raises(HTTPException) as e:
            ro.create_template(ro.TemplateIn(name="prod pg", from_connection_id=pg.id), db, USER)
        assert e.value.status_code == 409
        with pytest.raises(HTTPException) as e:
            ro.create_template(ro.TemplateIn(name="x", from_connection_id=other.id), db, USER)   # other tenant
        assert e.value.status_code == 404
        with pytest.raises(HTTPException) as e:
            ro.create_template(ro.TemplateIn(name="x", engine="postgres_sql", settings={
                "calculated": [{"key": "calc_x", "expr": "__import__('os')"}]}), db, USER)
        assert e.value.status_code == 422
        t2 = ro.create_template(ro.TemplateIn(name="calc", engine="postgres_sql", settings={
            "schedule": "0 */2 * * *", "calculated": [{"key": "calc_x", "expr": "connections * 2", "warn": 1, "crit": 2}]}),
            db, USER)
        assert t2["settings"]["calculated"][0]["key"] == "calc_x"
        assert [x["name"] for x in ro.list_templates(db, USER)["items"]] == ["calc", "prod pg"]

        res = ro.apply_template(t2["id"], ro.ApplyIn(connection_ids=[pg2.id, my.id, other.id, 999999]), db, USER)
        by = {i["connection_id"]: i for i in res["items"]}
        assert res["applied"] == 1 and by[pg2.id]["ok"]
        assert "engine mismatch" in by[my.id]["error"] and by[other.id]["error"] == "connection not found"
        db.refresh(pg2)
        cfg = pg2.provider_config["db_health"]
        assert cfg["enabled"] is False and cfg["schedule"] == "0 */2 * * *" and cfg["calculated"][0]["expr"] == "connections * 2"
        db.refresh(my)
        assert not (my.provider_config or {}).get("db_health")
        assert ro.delete_template(t2["id"], db, USER) == {"deleted": t2["id"]}
        with pytest.raises(HTTPException):
            ro.delete_template(t2["id"], db, USER)


# ---------------------------------------------------------------- bulk import
def test_import_row_validation():
    ok = ro.endpoint_row({"name": "web", "kind": "http", "target": "https://10.0.0.5:8443/health", "expect_status": "200"})
    assert ok["port"] == 8443 and ok["extra"]["endpoint_url"].startswith("https://") and ok["extra"]["endpoint_expect_status"] == "200"
    assert ro.endpoint_row({"kind": "modbus", "target": "10.0.0.9"})["port"] == 502
    for row, msg in [
        ({"kind": "http", "target": "https://user:pw@10.0.0.5/"}, "credentials"),
        ({"kind": "http", "target": "ftp://10.0.0.5/"}, "http"),
        ({"kind": "tcp", "target": "10.0.0.5"}, "port"),
        ({"kind": "tcp", "target": "10.0.0.5", "port": 70000}, "65535"),
        ({"kind": "tcp", "target": "10.0.0.5", "port": "abc"}, "number"),
        ({"kind": "ping", "target": "10.0.0.5/24"}, "host"),
        ({"kind": "smtp", "target": "10.0.0.5"}, "kind"),
        ({"kind": "ping", "target": "127.0.0.1"}, "loopback"),
        ({"kind": "http", "target": "http://169.254.169.254/latest/meta-data/"}, "metadata"),
        ({"kind": "ipmi", "target": "10.0.0.7", "password": "x"}, "credential"),
        ({"kind": "ping", "target": "10.0.0.7", "host": "8.8.8.8"}, "unsupported"),
    ]:
        with pytest.raises(ValueError, match=msg):
            ro.endpoint_row(row)


def test_bulk_import_dry_run_all_or_nothing_and_create(monkeypatch):
    from grc.models import DbHealthRun, IntegrationConnection
    with scratch_session(full_schema=True) as db:
        _setup(db, monkeypatch)
        csv_text = "name,kind,target,port\nweb,http,https://10.0.0.5/,\nssh,tcp,10.0.0.6,22\nplc,modbus,10.0.0.9,\n"
        before = db.query(IntegrationConnection).count()
        dry = ro.import_endpoints(ro.ImportIn(csv=csv_text, dry_run=True), db, USER)
        assert dry["created"] == 0 and [i["ok"] for i in dry["items"]] == [True, True, True]
        bad = ro.import_endpoints(ro.ImportIn(rows=[{"name": "a", "kind": "ping", "target": "10.0.0.8"},
                                                    {"name": "b", "kind": "ping", "target": "127.0.0.1"}]), db, USER)
        assert bad["created"] == 0 and bad["failed"] == 1 and bad["items"][1]["row"] == 2 and "127.0.0.1" in bad["items"][1]["error"]
        assert db.query(IntegrationConnection).count() == before        # nothing written for dry run or failure
        with pytest.raises(HTTPException):
            ro.import_endpoints(ro.ImportIn(rows=[{"kind": "ping", "target": "10.0.0.1"}] * 501), db, USER)
        res = ro.import_endpoints(ro.ImportIn(csv=csv_text), db, USER)
        ids = [i["connection_id"] for i in res["items"]]
        assert res["created"] == 3 and all(ids)
        rows = {c.connection_name: c for c in db.query(IntegrationConnection).filter(IntegrationConnection.id.in_(ids))}
        assert rows["ssh"].integration_type == "endpoint_check" and rows["ssh"].category == "endpoint"
        assert rows["ssh"].credentials_extra_json == {"endpoint_host": "10.0.0.6", "endpoint_port": 22,
                                                      "endpoint_kind": "tcp", "endpoint_url": None}
        assert rows["web"].console_port == 443 and rows["plc"].credentials_extra_json["endpoint_port"] == 502
        assert all(c.tenant_id == 1 and c.created_by_user_id == 1 for c in rows.values())
        assert db.query(DbHealthRun).count() == 0                       # no synchronous runs


# ---------------------------------------------------------------- SLOs
def _runs(db, conn_id, now, bad_hours=(), latency=None):
    from grc.models import DbHealthRun
    for h in range(100):
        t = now - timedelta(hours=h, minutes=1)
        bad = h in bad_hours
        res = [{"key": "availability", "status": "crit" if bad else "ok", "value": None if bad else 1}]
        if latency:
            res.append({"key": "response_time", "status": "ok", "value": latency(h)})
        db.add(DbHealthRun(tenant_id=1, connection_id=conn_id, engine="postgres_sql", status="crit" if bad else "ok",
                           results=res, summary={}, started_at=t))
    db.commit()


def test_slo_math(monkeypatch):
    now = datetime(2026, 11, 27, 12, 0, 0)
    with scratch_session(full_schema=True) as db:
        pg, pg2, my, other = _setup(db, monkeypatch)
        _runs(db, pg.id, now, bad_hours={0})
        slo = NS(id=1, tenant_id=1, connection_id=pg.id, name="avail", kind="availability", check_key=None,
                 threshold=None, target_pct=98.0, window_days=30)
        st = ops.slo_status(db, slo, now)
        assert (st["good"], st["total"]) == (99, 100) and st["achieved_pct"] == pytest.approx(99.0)
        assert st["budget_remaining_pct"] == pytest.approx(50.0)              # 1% bad of a 2% budget
        assert st["burn_rate"]["1h"] == pytest.approx(50.0) and st["burn_rate"]["6h"] == pytest.approx(8.333, abs=1e-3)
        assert st["burn_rate"]["3d"] == pytest.approx(0.694, abs=1e-3)
        assert st["status"] == "crit"                                          # fast burn: 1h >= 14.4 and 6h >= 6
        assert sum(p["total"] for p in st["points"]) == 100 and st["points"] == sorted(st["points"], key=lambda p: p["t"])

        _runs(db, pg2.id, now, bad_hours={3})                                  # outside the last hour
        st2 = ops.slo_status(db, NS(**{**slo.__dict__, "connection_id": pg2.id}), now)
        assert st2["burn_rate"]["1h"] == 0 and st2["status"] == "warn"          # slow burn: 6h >= 6

        st3 = ops.slo_status(db, NS(**{**slo.__dict__, "connection_id": pg2.id, "window_days": 1}), now)
        assert st3["total"] == 24                                              # window limits the samples
        healthy = ops.slo_status(db, NS(**{**slo.__dict__, "connection_id": pg2.id, "target_pct": 50.0}), now)
        assert healthy["status"] == "ok"
        assert ops.slo_status(db, NS(**{**slo.__dict__, "connection_id": my.id}), now)["status"] == "n_a"

        _runs(db, my.id, now, latency=lambda h: 150 if h % 4 == 0 else 50)
        lat = NS(id=2, tenant_id=1, connection_id=my.id, name="lat", kind="latency", check_key="response_time",
                 threshold=100.0, target_pct=90.0, window_days=30)
        ls = ops.slo_status(db, lat, now)
        assert (ls["good"], ls["total"]) == (75, 100) and ls["budget_remaining_pct"] == pytest.approx(-150.0)
        assert ls["status"] == "crit"                                          # budget exhausted

        # API: tenant scoping + validation
        created = ro.create_slo(ro.SloIn(connection_id=pg.id, name="a", target_pct=99.5), db, USER)
        assert created["kind"] == "availability" and created["threshold"] is None
        with pytest.raises(HTTPException):
            ro.create_slo(ro.SloIn(connection_id=pg.id, name="l", kind="latency"), db, USER)
        with pytest.raises(HTTPException):
            ro.create_slo(ro.SloIn(connection_id=other.id, name="x"), db, USER)
        assert [i["id"] for i in ro.list_slos(None, db, USER)["items"]] == [created["id"]]
        assert "points" in ro.get_slo(created["id"], db, USER)
        ro.delete_slo(created["id"], db, USER)
        with pytest.raises(HTTPException):
            ro.get_slo(created["id"], db, USER)


# ---------------------------------------------------------------- Kubernetes
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def _cond(**kw):
    return [NS(type=k, status=v) for k, v in kw.items()]


def _pod(name, phase, containers=(), created=NOW - timedelta(hours=1), ns="default"):
    return NS(metadata=NS(name=name, namespace=ns, creation_timestamp=created),
              status=NS(phase=phase, container_statuses=list(containers), init_container_statuses=None))


def _ctr(name, ready=True, restarts=0, waiting=None, finished=None):
    return NS(name=name, ready=ready, restart_count=restarts, env=[{"name": "DB_PASSWORD", "value": "s3cret"}],
              state=NS(waiting=NS(reason=waiting, message="secret-ish message") if waiting else None),
              last_state=NS(terminated=NS(finished_at=finished, reason="Error") if finished else None))


def _fake_cluster():
    nodes = [NS(metadata=NS(name="n1", namespace=None), status=NS(conditions=_cond(Ready="True"))),
             NS(metadata=NS(name="n2", namespace=None), status=NS(conditions=_cond(Ready="False", MemoryPressure="True"))),
             NS(metadata=NS(name="n3", namespace=None), status=NS(conditions=_cond(Ready="True", DiskPressure="True")))]
    pods = [_pod("ok", "Running", [_ctr("a")]),
            _pod("notready", "Running", [_ctr("a", ready=False)]),
            _pod("crash", "Running", [_ctr("a", ready=False, restarts=25, waiting="CrashLoopBackOff",
                                           finished=NOW - timedelta(minutes=10))]),
            _pod("oldrestart", "Running", [_ctr("a", restarts=30, finished=NOW - timedelta(hours=3))]),
            _pod("pull", "Pending", [_ctr("a", ready=False, waiting="ImagePullBackOff")]),
            _pod("newpending", "Pending", created=NOW - timedelta(minutes=2)),
            _pod("job", "Succeeded", [_ctr("a", ready=False)])]
    deps = [NS(metadata=NS(name="web", namespace="default"), spec=NS(replicas=3), status=NS(unavailable_replicas=2)),
            NS(metadata=NS(name="api", namespace="default"), spec=NS(replicas=2), status=NS(unavailable_replicas=None))]
    pvcs = [NS(metadata=NS(name="data", namespace="default"), status=NS(phase="Pending")),
            NS(metadata=NS(name="logs", namespace="default"), status=NS(phase="Bound"))]
    calls = []

    def lister(name, items):
        def f(*a, **k):
            calls.append((name, a))
            return NS(items=items)
        return f
    core = NS(list_node=lister("nodes", nodes), list_pod_for_all_namespaces=lister("pods", pods),
              list_namespaced_pod=lister("ns_pods", pods[:2]),
              list_persistent_volume_claim_for_all_namespaces=lister("pvcs", pvcs),
              list_namespaced_persistent_volume_claim=lister("ns_pvcs", pvcs))
    apps = NS(list_deployment_for_all_namespaces=lister("deps", deps), list_namespaced_deployment=lister("ns_deps", deps))
    version = NS(get_code=lambda **k: NS(git_version="v1.30.2", platform="linux/amd64"))
    return core, apps, version, calls


def test_k8s_checks_on_fake_api():
    core, apps, version, calls = _fake_cluster()
    t = kc.K8sTarget(core, apps, version, now=NOW)
    t.ping()
    rows = {r["key"]: r for r in kc.run_checks(t)}
    assert list(rows) == list(kc.CHECKS) and not [r for r in rows.values() if r["status"] == "error"], rows
    assert rows["availability"]["status"] == "ok" and rows["availability"]["detail"]["git_version"] == "v1.30.2"
    assert rows["nodes_not_ready"]["value"] == 1 and rows["nodes_not_ready"]["status"] == "warn"
    assert {p["name"] for p in rows["pods_not_ready"]["detail"]["pods"]} == {"notready", "crash", "pull"}
    assert rows["pods_not_ready"]["status"] == "warn"
    assert rows["restarts"]["value"] == 25 and rows["restarts"]["status"] == "crit"          # oldrestart: > 1h ago
    assert [c["container"] for c in rows["restarts"]["detail"]["containers"]] == ["a"]
    assert {c["reason"] for c in rows["crashloop"]["detail"]["containers"]} == {"CrashLoopBackOff", "ImagePullBackOff"}
    assert rows["crashloop"]["status"] == "crit"
    assert rows["deployments_unavailable"]["value"] == 1 and rows["deployments_unavailable"]["detail"]["deployments"][0]["name"] == "web"
    assert rows["pvc_pending"]["value"] == 1 and rows["node_pressure"]["status"] == "crit"
    assert {n["name"] for n in rows["node_pressure"]["detail"]["nodes"]} == {"n2", "n3"}
    dump = str(rows)
    assert "s3cret" not in dump and "DB_PASSWORD" not in dump and "secret-ish" not in dump
    assert [c[0] for c in calls].count("pods") == 1                       # listed once per run

    core, apps, version, calls = _fake_cluster()
    t = kc.K8sTarget(core, apps, version, namespaces=["prod", "web"], now=NOW)
    assert len(t.pods()) == 4 and [c for c in calls if c[0] == "ns_pods"] == [("ns_pods", ("prod",)), ("ns_pods", ("web",))]


def test_k8s_cap_and_connect_guards():
    many = [_pod(f"p{i}", "Running", [_ctr("a", ready=False)]) for i in range(80)]
    t = kc.K8sTarget(NS(list_pod_for_all_namespaces=lambda **k: NS(items=many), list_namespaced_pod=None), None, None, now=NOW)
    r = kc.pods_not_ready(t, {"warn": 1, "crit": 5})
    assert r[1] == 80 and len(r[2]["pods"]) == kc.CAP and r[2]["count"] == 80
    pytest.importorskip("kubernetes")
    exec_cfg = ("apiVersion: v1\nclusters: [{name: c, cluster: {server: 'https://10.0.0.1'}}]\n"
                "users: [{name: u, user: {exec: {command: /bin/sh, args: ['-c', 'id']}}}]\n"
                "contexts: [{name: x, context: {cluster: c, user: u}}]\ncurrent-context: x\n")
    with pytest.raises(ValueError, match="exec"):
        kc.connect({"kubeconfig": exec_cfg})
    with pytest.raises(ValueError, match="metadata"):
        kc.connect({"k8s_server": "https://169.254.169.254", "k8s_token": "t"})
    with pytest.raises(ValueError):
        kc.connect({})


def test_duplicate_endpoint_name_is_409_and_import_row_error(monkeypatch):
    """A second login with the same name is a clear 409 / row error, never a 500 from the unique constraint."""
    from fastapi import HTTPException
    from grc.models import IntegrationConnection, Tenant
    from grc.modules.db_health import router as r
    from grc.modules.db_health import router_ops as ro
    monkeypatch.setattr("grc.modules.db_health.netguard.check_host", lambda h, allow_private, allow_loopback=False: [])
    monkeypatch.setattr(r, "get_user_tenants", lambda u, db: [1])
    monkeypatch.setattr(ro, "_tenants", lambda db, u: [1])
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.add(IntegrationConnection(tenant_id=1, connection_name="caiva site", integration_type="endpoint_check",
                                     category="endpoint", console_url="www.example.com", is_active=True))
        db.commit()
        user = NS(id=1)
        with pytest.raises(HTTPException) as e:
            r.create_endpoint(r.EndpointIn(name="caiva site", kind="http", target="https://www.example.com/"), db, user)
        assert e.value.status_code == 409 and "already exists" in e.value.detail
        out = ro.import_endpoints(ro.ImportIn(csv="name,kind,target\ncaiva site,ping,www.example.com\nnew,ping,a.example.com\nnew,ping,b.example.com",
                                              dry_run=True), db, user)
        assert [x["ok"] for x in out["items"]] == [False, True, False], out["items"]
        assert "already exists" in out["items"][0]["error"] and "already exists" in out["items"][2]["error"]


def test_health_report_workbook_is_tenant_scoped_and_formula_safe():
    """Report: dashboard + linked tables; other tenants' logins never appear; '=' text stays text."""
    import io
    from openpyxl import load_workbook
    from grc.models import DbHealthRun, IntegrationConnection, Tenant
    from grc.modules.db_health import report
    with scratch_session(full_schema=True) as db:
        db.add_all([Tenant(id=1, name="t1", slug="t1"), Tenant(id=2, name="t2", slug="t2")])
        a = IntegrationConnection(tenant_id=1, connection_name="=HYPERLINK(\"x\")", integration_type="endpoint_check",
                                  category="endpoint", console_url="www.example.com", is_active=True)
        b = IntegrationConnection(tenant_id=2, connection_name="other tenant", integration_type="endpoint_check",
                                  category="endpoint", console_url="b.example.com", is_active=True)
        db.add_all([a, b]); db.commit()
        db.add(DbHealthRun(tenant_id=1, connection_id=a.id, engine="endpoint_check", status="crit",
                           summary={"crit": 1, "ok": 1}, results=[
                               {"key": "http", "label": "Endpoint reachable", "unit": "status", "status": "ok", "value": 200, "thresholds": {}, "detail": {}},
                               {"key": "latency", "label": "Response time", "unit": "ms", "status": "crit", "value": 9000,
                                "thresholds": {"warn": 1000, "crit": 5000}, "detail": {"note": "=1+1"}}]))
        db.commit()
        wb = load_workbook(io.BytesIO(report.build(db, [1])))
        assert wb.sheetnames == ["Dashboard", "Logins", "Checks", "Alerts", "Daily trend", "How to read", "Chart data"]
        assert wb["Chart data"].sheet_state == "hidden"
        logins = wb["Logins"]
        assert logins.max_row == 2 and logins["A2"].value == "=HYPERLINK(\"x\")" and logins["A2"].data_type == "s"
        assert logins["E2"].value == 0.5 and logins["A2"].hyperlink.target == "#'Checks'!A2"
        checks = wb["Checks"]
        assert checks["D3"].value == "Critical" and checks["I3"].data_type == "s"
        assert len(wb["Dashboard"]._charts) == 3
        assert "other tenant" not in str([c.value for row in wb["Logins"].iter_rows() for c in row])
        assert wb["Logins"].max_row == 2 and load_workbook(io.BytesIO(report.build(db, [1], status="ok")))["Logins"]["A2"].value == "No data for this selection"
