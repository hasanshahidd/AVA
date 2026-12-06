"""Database health features: query plans (parsers + safety), alerts, investigation, network map,
config change tracking, masking, endpoint API validation."""
from types import SimpleNamespace

import pytest

from grc.modules.db_health import alerts, engine, explain
from grc.modules.db_health.investigate import investigate
from tests.pg_scratch import scratch_session


def test_mask_and_settings():
    assert engine.mask("SELECT * FROM t WHERE name = 'Ali''s' AND id = 42 AND col2 > 3.5") == "SELECT * FROM t WHERE name = ? AND id = ? AND col2 > ?"
    assert engine.clean_settings({"work_mem": "4MB", "requirepass": "x", "ssl_key_file": "k", "masterauth": "y"}) == {"work_mem": "4MB"}
    first = engine.config_changes({"a": "1"}, None)
    assert first["status"] == "ok" and first["detail"]["note"] == "baseline recorded"
    ch = engine.config_changes({"a": "2", "b": "1"}, {"a": "1"})
    assert (ch["status"], ch["value"]) == ("warn", 2) and ch["detail"]["changes"][0] == {"setting": "a", "before": "1", "after": "2"}
    assert engine.level_low(5, {"warn": 30, "crit": 7}) == "crit" and engine.level_low(20, {"warn": 30, "crit": 7}) == "warn"


def test_pasted_query_must_be_a_single_select():
    assert explain._check_pasted(" select 1; ") == "select 1"
    for bad in ("DELETE FROM t", "SELECT 1; DROP TABLE t", "WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x", "update t set a=1"):
        with pytest.raises(ValueError):
            explain._check_pasted(bad)


def test_pg_plan_insights():
    plan = [{"Plan": {"Node Type": "Sort", "Plan Rows": 2_000_000, "Total Cost": 9.5, "Plans": [
        {"Node Type": "Seq Scan", "Relation Name": "orders", "Plan Rows": 2_000_000, "Total Cost": 5.0, "Filter": "(status = 'x')"}]}}]
    out = explain.pg_nodes(plan)
    assert [n["op"] for n in out["nodes"]] == ["Sort", "Seq Scan"] and out["nodes"][1]["parent"] == 1
    assert any("Full table scan on orders" in i for i in out["insights"]) and any("Sort of" in i for i in out["insights"])


MSSQL_PLAN = """<ShowPlanXML xmlns="http://schemas.microsoft.com/sqlserver/2004/07/showplan"><BatchSequence><Batch><Statements>
<StmtSimple><QueryPlan>
<MissingIndexes><MissingIndexGroup Impact="87.5"><MissingIndex Database="[db]" Schema="[dbo]" Table="[Orders]">
<ColumnGroup Usage="EQUALITY"><Column Name="[CustomerId]" ColumnId="2"/></ColumnGroup></MissingIndex></MissingIndexGroup></MissingIndexes>
<RelOp PhysicalOp="Nested Loops" EstimateRows="10" EstimatedTotalSubtreeCost="3.1"><NestedLoops>
<RelOp PhysicalOp="Clustered Index Scan" EstimateRows="250000" EstimatedTotalSubtreeCost="2.9">
<Warnings><PlanAffectingConvert ConvertIssue="Seek Plan" Expression="CONVERT_IMPLICIT(nvarchar(50),[CustomerId],0)"/></Warnings>
<IndexScan><Object Database="[db]" Schema="[dbo]" Table="[Orders]" Index="[PK_Orders]"/></IndexScan></RelOp>
</NestedLoops></RelOp></QueryPlan></StmtSimple></Statements></Batch></BatchSequence></ShowPlanXML>"""


def test_mssql_plan_insights():
    out = explain.mssql_nodes(MSSQL_PLAN)
    assert [n["op"] for n in out["nodes"]] == ["Nested Loops", "Clustered Index Scan"] and out["nodes"][1]["parent"] == 1
    assert out["nodes"][1]["object"] == "Orders"
    assert any("Missing index on Orders (CustomerId)" in i for i in out["insights"])
    assert any("Implicit conversion" in i for i in out["insights"])


def test_mysql_and_oracle_plan_insights():
    out = explain.mysql_nodes({"query_block": {"cost_info": {"query_cost": "100"}, "ordering_operation": {
        "using_filesort": True, "table": {"table_name": "orders", "access_type": "ALL", "rows_examined_per_scan": 90000,
                                          "attached_condition": "(`db`.`orders`.`status` = 'x')"}}}})
    assert any(n["object"] == "orders" and "Full table scan" in n["warnings"] for n in out["nodes"])
    assert any("filesort" in i for i in out["insights"])
    ora = explain.oracle_nodes([(0, None, "SELECT STATEMENT", None, None, 5, 900), (1, 0, "TABLE ACCESS", "FULL", "ORDERS", 500000, 899)])
    assert ora["nodes"][1]["parent"] == 1 and any("Full table scan on ORDERS" in i for i in ora["insights"])
    with pytest.raises(ValueError):
        explain.oracle_plan(lambda *a: [], None, "select 1 from dual")      # EXPLAIN PLAN would write


def test_alert_transitions(monkeypatch):
    assert alerts.transition(None, "crit") == "alert" and alerts.transition("crit", "crit") is None
    assert alerts.transition("warn", "crit") == "alert" and alerts.transition("crit", "ok") == "recovered"
    assert alerts.transition("ok", "warn") is None and alerts.transition("ok", "warn", on="warn") == "alert"
    assert alerts.transition("warn", "crit", on="warn") == "alert" and alerts.transition("warn", "ok", on="warn") == "recovered"
    with pytest.raises(ValueError):
        alerts.validate({"webhook": "http://insecure"})
    with pytest.raises(ValueError):
        alerts.validate({"emails": ["not-an-email"]})
    assert alerts.validate({"emails": [" a@b.c "], "on": "warn"}) == {"emails": ["a@b.c"], "webhook": None, "slack": None,
                                                                    "teams": None, "in_app_user_ids": [], "on": "warn"}

    sent = []
    import ipaddress

    class Pinned:
        def __init__(self, host, ips, port):
            sent.append(SimpleNamespace(host=host, ips=[str(i) for i in ips]))

        def request(self, method, path, body, headers):
            sent[-1].data = body

        def getresponse(self):
            return SimpleNamespace(status=200)

        def close(self):
            pass
    monkeypatch.setattr(alerts, "_Pinned", Pinned)
    monkeypatch.setattr("grc.modules.db_health.netguard.check_host", lambda host, allow_private: [ipaddress.ip_address("93.184.216.34")])
    conn = SimpleNamespace(id=1, tenant_id=1, connection_name="pg", integration_type="postgres_sql", console_url="db")
    run = SimpleNamespace(id=9, status="crit", error=None, results=[{"key": "connections", "label": "Connections", "status": "crit", "value": 95, "unit": "%"}])
    assert alerts.notify_if_worse(None, conn, run, SimpleNamespace(status="ok"), {"webhook": "https://h.example/x"}) == "alert"
    assert b"Connections" in sent[0].data and sent[0].ips == ["93.184.216.34"]     # pinned to the checked addresses
    assert alerts.notify_if_worse(None, conn, run, run, {"webhook": "https://h.example/x"}) is None    # nothing changed
    assert alerts.notify_if_worse(None, conn, run, None, None) is None


def test_investigate_rule_based():
    check = {"key": "connections", "label": "Connections vs. max", "status": "crit", "value": 95, "unit": "%",
             "thresholds": {"warn": 80, "crit": 90}, "detail": {"used": 95, "max": 100}}
    out = investigate("postgres_sql", check, [{"value": 70}, {"value": 95}], use_ai=False)
    assert out["source"] == "rules" and "CRITICAL" in out["problem"] and "pool" in out["fix"]
    assert any("70, 95" in e for e in out["evidence"])


def test_plan_rejects_writes_before_connecting(monkeypatch):
    from grc.modules.db_health import service
    monkeypatch.setitem(service.ENGINES, "postgres_sql", SimpleNamespace(connect=lambda c: pytest.fail("must not connect")))
    with pytest.raises(ValueError):
        explain.plan_for(SimpleNamespace(integration_type="postgres_sql"), {}, None, "DELETE FROM t")


@pytest.mark.parametrize("raw, leaked", [
    ("WHERE ssn='123-45-6789'", "123"),
    (r"WHERE x = 'O\'Brien secret'", "secret"),
    ('WHERE e = "bob@corp.com"', "bob"),
    ("WHERE card = 0x4111111111111111", "4111"),
    ("WHERE v = 1e10", "1e10"),
    ("SELECT $$secret$$, $t$x y$t$", "secret"),
    ("SELECT * FROM t WHERE name='123-45-6789 and more text", "6789"),
])
def test_mask_hides_literals(raw, leaked):
    assert leaked not in engine.mask(raw)


def test_mask_keeps_identifiers():
    assert engine.mask('SELECT a1, t2.c3 FROM "Orders" t2 LIMIT 10') == 'SELECT a1, t2.c3 FROM "Orders" t2 LIMIT ?'


def test_secret_settings_dropped():
    snap = {"primary_conninfo": "host=x user=r password=hunter2", "archive_command": "aws s3 cp --secret X",
            "some_url": "postgres://u:pw@h/db", "work_mem": "4MB"}
    assert engine.clean_settings(snap) == {"work_mem": "4MB"}



def test_alerts_ignore_unevaluated_runs_and_block_bad_webhooks():
    assert alerts.transition("crit", "error") is None and alerts.transition("error", "ok") is None
    for bad in ("https://localhost/x", "https://127.0.0.1/x", "https://169.254.169.254/latest", "https://u:p@example.com/x",
                "http://example.com/x"):
        with pytest.raises(ValueError):
            alerts.validate({"webhook": bad})


def test_netguard():
    from grc.modules.db_health.netguard import BlockedAddress, check_host
    for host in ("127.0.0.1", "localhost", "169.254.169.254", "0.0.0.0", "::1"):
        with pytest.raises(BlockedAddress):
            check_host(host, allow_private=True)
    check_host("10.1.2.3", allow_private=True)
    with pytest.raises(BlockedAddress):
        check_host("10.1.2.3", allow_private=False)


def test_endpoint_probe_never_touches_loopback(monkeypatch):
    from grc.modules.db_health import endpoint_checks as ec
    monkeypatch.setattr(ec, "_tcp", lambda e: pytest.fail("must not connect"))
    rows = {r["key"]: r for r in ec.run_checks(ec.connect({"endpoint_kind": "tcp", "endpoint_host": "127.0.0.1", "endpoint_port": 5432}))}
    assert rows["reachable"]["status"] == "crit" and "blocked" in rows["reachable"]["detail"]["note"]


def test_snmp_unread_table_is_an_error_not_healthy():
    from grc.modules.db_health import snmp_checks as sc

    class Lossy:
        def __init__(self, admin):
            self.admin = admin

        def get(self, oid):
            return 36_000_000

        def walk(self, base):
            if base == sc.IF + sc.COL["descr"]:
                return {"1": "Gi0/1", "2": "Gi0/2"}
            if base == sc.IF + sc.COL["admin"]:
                return self.admin
            if base == sc.IF + sc.COL["oper"]:
                return {"1": 1, "2": 2}
            return {}

    rows = {r["key"]: r for r in sc.run_checks(Lossy({"1": 1}))}            # one admin status lost
    assert rows["interfaces_down"]["status"] == "error" and rows["interface_errors"]["status"] == "error"

    class Empty(Lossy):
        def walk(self, base):
            return {}
    assert {r["key"]: r for r in sc.run_checks(Empty({}))}["interfaces_down"]["status"] == "error"


def test_explain_refuses_time_burning_functions():
    for q in ("SELECT SLEEP(30)", "SELECT * FROM t WHERE a = (SELECT pg_sleep(10))", "SELECT BENCHMARK(1e9, MD5(1))"):
        with pytest.raises(ValueError):
            explain._check_pasted(q)


def test_findings_lost_grant_does_not_resolve_and_verified_reopens(monkeypatch):
    from grc.models import DbHealthRun, IntegrationConnection, ITAsset, Tenant, Vulnerability
    from grc.modules.db_health import findings
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        a = ITAsset(tenant_id=1, name="sql", host_name="sql", asset_type="infrastructure")
        c = IntegrationConnection(tenant_id=1, connection_name="sql", integration_type="mssql_sql", category="database",
                                  console_url="sql", is_active=True)
        db.add_all([a, c])
        db.commit()

        def step(status, detail=None):
            r = DbHealthRun(tenant_id=1, connection_id=c.id, asset_id=a.id, engine="mssql_sql", status=status, summary={},
                            results=[{"key": "backup_full", "label": "Full backup", "status": status, "value": 1,
                                      "thresholds": {}, "detail": detail or {}}])
            db.add(r)
            db.commit()
            return findings.sync(db, c, r)

        step("crit")
        assert step("crit")["created"] == 1
        assert step("n_a", {"note": "grant", "denied": True})["resolved"] == 0       # lost grant: still open
        v = db.query(Vulnerability).one()
        assert v.status == "open"
        v.status = "verified"
        db.commit()
        step("crit")
        assert step("crit")["updated"] == 1 and db.query(Vulnerability).one().status == "open"


def test_alerts_are_per_check_not_per_login():
    """A login that is already critical (e.g. security advisors) still alerts when another check turns
    critical, and sends a recovery when that check is back to normal."""
    from grc.modules.db_health import alerts

    def run(**checks):
        return SimpleNamespace(status="crit" if "crit" in checks.values() else "ok", error=None,
                               results=[{"key": k, "label": k.title(), "status": v, "value": 1, "unit": ""} for k, v in checks.items()])
    base = run(advisors="crit", connections="ok")
    worse = run(advisors="crit", connections="crit")
    kind, new, cleared = alerts.check_transition(base, worse)
    assert kind == "alert" and [r["key"] for r in new] == ["connections"] and not cleared
    assert alerts.check_transition(worse, worse)[0] is None                         # no repeats
    kind, new, cleared = alerts.check_transition(worse, base)
    assert kind == "recovered" and [r["key"] for r in cleared] == ["connections"]
    conn = SimpleNamespace(id=1, connection_name="pg", integration_type="postgres_sql", console_url="db")
    assert "Connections became CRIT" in alerts.message(conn, SimpleNamespace(id=2, **vars(worse)), "alert", new=[worse.results[1]])["subject"]
    msg = alerts.message(conn, SimpleNamespace(id=3, **vars(base)), "recovered", cleared=[base.results[1]])
    assert "back to normal (still CRIT)" in msg["subject"]
    # a check that could not be evaluated (error / lost grant) is not "recovered"
    lost = run(advisors="crit", connections="error")
    assert alerts.check_transition(worse, lost)[0] is None
    denied = run(advisors="crit", connections="n_a")
    assert alerts.check_transition(worse, denied)[0] is None
    # warn -> crit on the same check is an alert; a failed connect alerts once and recovers on reconnect
    assert alerts.check_transition(run(connections="warn"), run(connections="crit"), on="warn")[0] == "alert"
    down = SimpleNamespace(status="crit", error="could not connect: x", results=[])
    assert alerts.check_transition(base, down)[0] == "alert" and alerts.check_transition(down, down)[0] is None
    assert alerts.check_transition(down, run(connections="ok"))[0] == "recovered"


def test_connect_any_falls_back_to_ipv4(monkeypatch):
    """A dual-stack name from a server with no IPv6 route: IPv4 is tried first, and a failing address is skipped."""
    import ipaddress
    import socket
    from grc.modules.db_health.netguard import connect_any
    tried = []

    def fake(addr, timeout):
        tried.append(addr[0])
        if ":" in addr[0] or addr[0] == "192.0.2.1":
            raise OSError(101, "Network is unreachable")
        return "sock:" + addr[0]
    monkeypatch.setattr(socket, "create_connection", fake)
    ips = [ipaddress.ip_address(a) for a in ("2001:db8::1", "192.0.2.1", "192.0.2.2")]
    assert connect_any(ips, 443, 5) == "sock:192.0.2.2" and tried == ["192.0.2.1", "192.0.2.2"]
    tried.clear()
    with pytest.raises(OSError, match="unreachable"):
        connect_any([ipaddress.ip_address("2001:db8::1")], 443, 5)
