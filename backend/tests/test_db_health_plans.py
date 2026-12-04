"""Plan summaries (per engine) and the metrics / differences of a plan comparison."""
from grc.modules.db_health import explain, router_data
from tests.test_db_health_features import MSSQL_PLAN


def test_pg_summary_and_pct_cost():
    plan = [{"Plan": {"Node Type": "Gather", "Plan Rows": 100, "Total Cost": 1000.0, "Plans": [
        {"Node Type": "Hash Join", "Join Type": "Inner", "Plan Rows": 100, "Total Cost": 900.0, "Plans": [
            {"Node Type": "Seq Scan", "Relation Name": "orders", "Plan Rows": 2_000_000, "Total Cost": 700.0},
            {"Node Type": "Index Scan", "Relation Name": "customers", "Index Name": "pk", "Plan Rows": 10, "Total Cost": 50.0}]}]}}]
    out = explain.pg_nodes(plan)
    s = out["summary"]
    assert s["total_cost"] == 1000.0 and s["est_rows"] == 100 and s["operators"] == 4
    assert (s["scans"], s["seeks"], s["parallel"], s["warnings"]) == (1, 1, True, 1)
    assert s["top_operator"] == "Seq Scan [orders]" and s["memory_grant_kb"] is None
    pct = [n["pct_cost"] for n in out["nodes"]]
    assert pct == [10.0, 15.0, 70.0, 5.0]               # own cost: 1000-900, 900-750, 700, 50


def test_mssql_summary_memory_grant():
    xml = MSSQL_PLAN.replace("<QueryPlan>", '<QueryPlan><MemoryGrantInfo SerialDesiredMemory="2097152" GrantedMemory="0"/>'
                             '<Warnings><MemoryGrantWarning GrantWarningKind="Excessive Grant" RequestedMemory="2097152" MaxUsedMemory="512"/></Warnings>')
    out = explain.mssql_nodes(xml)
    s = out["summary"]
    assert s["memory_grant_kb"] == 2097152 and s["scans"] == 1 and s["seeks"] == 0 and s["warnings"] == 2
    assert s["top_operator"] == "Clustered Index Scan [Orders]" and not s["parallel"]
    assert any("Excessive memory grant" in i for i in out["insights"]) and any("Large memory grant" in i for i in out["insights"])


def test_mysql_summary():
    out = explain.mysql_nodes({"query_block": {"cost_info": {"query_cost": "100"}, "nested_loop": [
        {"table": {"table_name": "orders", "access_type": "ALL", "rows_examined_per_scan": 90000, "cost_info": {"prefix_cost": "80"}}},
        {"table": {"table_name": "customers", "access_type": "eq_ref", "rows_examined_per_scan": 1, "cost_info": {"prefix_cost": "95"}}}]}})
    s = out["summary"]
    assert s["total_cost"] == 100.0 and (s["scans"], s["seeks"]) == (1, 1) and s["operators"] == 4


def _plan(ops, costs, warnings=(), insights=(), engine="postgres_sql"):
    nodes = [{"id": 1, "parent": None, "op": "Hash Join", "object": None, "rows": 100, "cost": costs[0], "warnings": []}]
    for i, ((op, obj), c) in enumerate(zip(ops, costs[1:]), start=2):
        nodes.append({"id": i, "parent": 1, "op": op, "object": obj, "rows": 10, "cost": c, "warnings": list(warnings) if i == 2 else []})
    return {"engine": engine, "nodes": nodes, "insights": list(insights)}


def test_compare_metrics_and_differences_from_old_plans_without_summary():
    a = _plan([("Seq Scan", "orders"), ("Index Scan", "customers")], [1000.0, 800.0, 100.0])
    b = _plan([("Seq Scan", "orders"), ("Seq Scan", "customers")], [1500.0, 800.0, 600.0],
              warnings=["Full table scan"], insights=["Full table scan on customers"])
    out = router_data.compare_plans(a, b)
    m = {x["name"]: x for x in out["metrics"]}
    assert m["Estimated cost"] == {"name": "Estimated cost", "a": 1000.0, "b": 1500.0, "change_pct": 50.0, "better": "a"}
    assert m["Scans"]["a"] == 1 and m["Scans"]["b"] == 2 and m["Scans"]["better"] == "a"
    assert m["Warnings"]["better"] == "a" and m["Operators"]["better"] is None and "Memory grant KB" not in m
    assert m["Top operator"]["a"] == "Seq Scan [orders]" and m["Top operator"]["b"] == "Seq Scan [orders]"
    d = out["differences"]
    assert "Estimated cost up 50% (regressed)" in d and "Index Scan on customers replaced by Seq Scan" in d
    assert any(x.startswith("Plan shape changed") for x in d) and "Warning added: Full table scan on customers" in d
    assert out["verdict"] == "regressed" and "matched" in out          # old keys still there


def test_compare_uses_stored_summary_and_memory_grant():
    a = {"engine": "mssql_sql", "nodes": [], "summary": {"total_cost": 2.0, "memory_grant_kb": 4096, "parallel": False}}
    b = {"engine": "mssql_sql", "nodes": [], "summary": {"total_cost": 1.0, "memory_grant_kb": 1024, "parallel": True}}
    out = router_data.compare_plans(a, b)
    m = {x["name"]: x for x in out["metrics"]}
    assert m["Memory grant KB"]["better"] == "b" and m["Memory grant KB"]["change_pct"] == -75.0
    assert m["Parallelism"]["change_pct"] is None and "Plan went parallel" in out["differences"]
    assert "Plan shape unchanged" in out["differences"]
