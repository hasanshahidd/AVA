"""Query plan viewer (DBA Dash / PerformanceMonitor style), strictly without running the query:

  PostgreSQL  EXPLAIN (FORMAT JSON) - never ANALYZE. For a pg_stat_statements entry (parameters $1..)
              Postgres 16+ builds a GENERIC_PLAN; a pasted SELECT is explained as written.
  SQL Server  the plan already in the plan cache (sys.dm_exec_query_plan) or SET SHOWPLAN_XML ON
              for a pasted SELECT (SHOWPLAN compiles only, it does not execute).
  MySQL       EXPLAIN FORMAT=JSON of the statement's QUERY_SAMPLE_TEXT (8.0.13+) or a pasted SELECT.
  Oracle      the cached plan (DBMS_XPLAN.DISPLAY_CURSOR / V$SQL_PLAN). EXPLAIN PLAN is not used: it
              writes PLAN_TABLE.
Sessions are read-only; pasted text must be a single SELECT / WITH statement.

Output: {"engine", "source", "nodes": [{id, parent, op, object, rows, cost, warnings, pct_cost?}], "insights": [str],
         "summary": {total_cost, est_rows, operators, warnings, scans, seeks, parallel, memory_grant_kb, top_operator}, "raw"}
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional

BIG = 10_000          # rows: above this a full scan / sort is worth a word
_SELECT = re.compile(r"^\s*(select|with)\b", re.I)


def _check_pasted(query: str) -> str:
    q = (query or "").strip().rstrip(";").strip()
    if not _SELECT.match(q) or ";" in q:
        raise ValueError("Paste a single SELECT (or WITH ... SELECT) statement")
    if re.search(r"\b(insert|update|delete|merge|alter|drop|create|truncate|grant|call|exec|execute)\b", q, re.I):
        raise ValueError("Only read-only SELECT statements can be explained")
    # MySQL evaluates constant subqueries and Postgres pre-evaluates stable functions while PLANNING:
    # refuse the functions that exist only to burn time or reach outside the database.
    if re.search(r"\b(sleep|pg_sleep\w*|benchmark|waitfor|dbms_lock|dbms_pipe|load_file|lo_import|pg_read_file\w*|dblink\w*|xp_\w+)\s*\(", q, re.I):
        raise ValueError("This statement calls a function that cannot be explained safely")
    return q


def _node(nodes, parent, op, obj=None, rows=None, cost=None, warnings=None) -> int:
    nid = len(nodes) + 1
    nodes.append({"id": nid, "parent": parent, "op": op, "object": obj, "rows": rows,
                  "cost": cost, "warnings": warnings or []})
    return nid


# Per engine: operator names that read a whole table / index (scan) vs a targeted lookup (seek).
_SCAN = {"postgres_sql": re.compile(r"^(Parallel )?Seq Scan"),
         "mssql_sql": re.compile(r"^(Table Scan|Clustered Index Scan|Index Scan|Columnstore Index Scan)"),
         "mysql_sql": re.compile(r"^(ALL|index) access"),
         "oracle_sql": re.compile(r"FULL|FAST FULL SCAN|SKIP SCAN")}
_SEEK = {"postgres_sql": re.compile(r"^(Parallel )?(Index Scan|Index Only Scan|Bitmap Index Scan)"),
         "mssql_sql": re.compile(r"Seek"),
         "mysql_sql": re.compile(r"^(ref|eq_ref|const|system|range|ref_or_null|index_merge|unique_subquery|index_subquery) access"),
         "oracle_sql": re.compile(r"INDEX (UNIQUE|RANGE) SCAN|BY INDEX ROWID")}
_PARALLEL = re.compile(r"Gather|Parallelism|^Parallel |\bPX ")


def _num(x) -> Optional[float]:
    try:
        return float(x) if x is not None and x != "" else None
    except (TypeError, ValueError):
        return None


def summarize(nodes: List[Dict[str, Any]], engine: Optional[str], memory_grant_kb: Optional[float] = None) -> Dict[str, Any]:
    """Plan-level numbers from the nodes alone (works for saved plans whose raw was dropped).
    Also sets node["pct_cost"]: the operator's own cost (subtree cost minus its children) as % of the total."""
    costs = {n["id"]: _num(n.get("cost")) for n in nodes}
    kids: Dict[Any, float] = {}
    for n in nodes:
        if n.get("parent") is not None and costs[n["id"]] is not None:
            kids[n["parent"]] = kids.get(n["parent"], 0.0) + costs[n["id"]]
    roots = [n for n in nodes if n.get("parent") is None]
    root_costs = [costs[n["id"]] for n in roots if costs[n["id"]] is not None]
    known = [c for c in costs.values() if c is not None]
    total = sum(root_costs) if root_costs else (max(known) if known else None)
    # ponytail: MySQL prefix_cost follows join order, not the tree, so its own-cost split is approximate.
    top, top_own = None, -1.0
    for n in nodes:
        c = costs[n["id"]]
        if c is None:
            continue
        own = max(0.0, c - kids.get(n["id"], 0.0))
        if total:
            n["pct_cost"] = round(min(100.0, own / total * 100), 1)
        if own > top_own:
            top, top_own = n, own
    rows = next((_num(n.get("rows")) for n in nodes if n.get("rows") is not None), None)
    scan, seek = _SCAN.get(engine or ""), _SEEK.get(engine or "")
    ops = [str(n.get("op") or "") for n in nodes]
    return {"total_cost": None if total is None else round(total, 4),
            "est_rows": rows,
            "operators": len(nodes),
            "warnings": sum(len(n.get("warnings") or []) for n in nodes),
            "scans": sum(1 for o in ops if scan and scan.search(o)),
            "seeks": sum(1 for o in ops if seek and seek.search(o)),
            "parallel": any(_PARALLEL.search(o) for o in ops),
            "memory_grant_kb": memory_grant_kb,
            "top_operator": (top["op"] + (f" [{top['object']}]" if top.get("object") else "")) if top else None}


# ── PostgreSQL ────────────────────────────────────────────────────────────────

def pg_nodes(plan_json: Any) -> Dict[str, Any]:
    plan = plan_json[0]["Plan"] if isinstance(plan_json, list) else plan_json["Plan"]
    nodes: List[Dict[str, Any]] = []
    insights: List[str] = []

    def walk(p, parent):
        op = p.get("Node Type", "?")
        obj = p.get("Relation Name") or p.get("Index Name")
        rows = p.get("Plan Rows")
        warn = []
        if op == "Seq Scan" and (rows or 0) >= BIG:
            warn.append(f"Full table scan of {obj} (~{rows:,} rows)")
            insights.append(f"Full table scan on {obj} (~{rows:,} rows estimated)"
                            + (f" filtering on {p['Filter']}: an index on those columns may help" if p.get("Filter") else ""))
        if op in ("Sort", "Incremental Sort") and (rows or 0) >= BIG * 10:
            warn.append("Large sort")
            insights.append(f"Sort of ~{rows:,} rows: may spill to disk (work_mem) - an index matching the ORDER BY avoids it")
        if op == "Nested Loop" and (rows or 0) >= BIG * 10:
            warn.append("Large nested loop")
            insights.append(f"Nested loop producing ~{rows:,} rows: check join columns are indexed and statistics are current")
        nid = _node(nodes, parent, op + (f" ({p['Join Type']})" if p.get("Join Type") else ""), obj, rows, p.get("Total Cost"), warn)
        for c in p.get("Plans", []):
            walk(c, nid)

    walk(plan, None)
    return {"nodes": nodes, "insights": insights or ["No obvious problem in the estimated plan."],
            "summary": summarize(nodes, "postgres_sql")}


def pg_plan(conn, query_id: Optional[str], query: Optional[str]) -> Dict[str, Any]:
    conn.set_session(readonly=True, autocommit=True)
    cur = conn.cursor()
    cur.execute("SET statement_timeout = 5000")
    if query:
        sql, source = f"EXPLAIN (FORMAT JSON) {_check_pasted(query)}", "pasted query"
    else:
        cur.execute("SELECT query FROM pg_stat_statements WHERE queryid::text = %s LIMIT 1", (str(query_id),))
        row = cur.fetchone()
        if not row:
            raise ValueError("That statement is no longer in pg_stat_statements")
        cur.execute("SHOW server_version_num")
        if int(cur.fetchone()[0]) < 160000:
            raise ValueError("Plans for parameterised statements need PostgreSQL 16+ (GENERIC_PLAN); paste the query with values instead")
        sql, source = f"EXPLAIN (GENERIC_PLAN, FORMAT JSON) {_check_pasted(row[0])}", "pg_stat_statements (generic plan)"
    cur.execute(sql)
    raw = cur.fetchone()[0]
    raw = json.loads(raw) if isinstance(raw, str) else raw
    return {"engine": "postgres_sql", "source": source, **pg_nodes(raw), "raw": raw}


# ── SQL Server ────────────────────────────────────────────────────────────────

_NS = {"p": "http://schemas.microsoft.com/sqlserver/2004/07/showplan"}


def mssql_nodes(xml_text: str) -> Dict[str, Any]:
    root = ET.fromstring(xml_text)
    nodes: List[Dict[str, Any]] = []
    insights: List[str] = []
    for mi in root.iter(f"{{{_NS['p']}}}MissingIndexGroup"):
        idx = mi.find("p:MissingIndex", _NS)
        if idx is not None:
            cols = [c.get("Name", "").strip("[]") for c in idx.iter(f"{{{_NS['p']}}}Column")]
            insights.append(f"Missing index on {idx.get('Table', '').strip('[]')} ({', '.join(cols)}): "
                            f"estimated {float(mi.get('Impact', 0)):.0f}% improvement")

    def walk(el, parent):
        for rel in el.findall("p:RelOp", _NS):
            obj_el = rel.find("p:*/p:Object", _NS)
            obj = obj_el.get("Table", "").strip("[]") if obj_el is not None else None
            rows = float(rel.get("EstimateRows", 0) or 0)
            op = rel.get("PhysicalOp", "?")
            warn = []
            w = rel.find("p:Warnings", _NS)
            if w is not None:
                for child in w:
                    tag = child.tag.split("}")[-1]
                    if tag == "PlanAffectingConvert":
                        warn.append(f"Implicit conversion: {child.get('Expression', '')[:120]}")
                    elif tag == "SpillToTempDb":
                        warn.append("Spills to tempdb")
                    elif tag == "NoJoinPredicate":
                        warn.append("No join predicate (cartesian product)")
                    elif tag == "ColumnsWithNoStatistics":
                        warn.append("Columns without statistics")
                    else:
                        warn.append(tag)
            if op in ("Table Scan", "Clustered Index Scan", "Index Scan") and rows >= BIG:
                warn.append(f"{op} of ~{int(rows):,} rows")
            for x in warn:
                insights.append(f"{op}{' on ' + obj if obj else ''}: {x}")
            nid = _node(nodes, parent, op, obj, int(rows), float(rel.get("EstimatedTotalSubtreeCost", 0) or 0), warn)
            for child in rel:
                walk(child, nid)
        for child in el:
            if child.tag.split("}")[-1] != "RelOp":
                walk(child, parent) if child.find(".//p:RelOp", _NS) is not None else None

    grant = None
    for qp in root.iter(f"{{{_NS['p']}}}QueryPlan"):
        mg = qp.find("p:MemoryGrantInfo", _NS)
        kb = (_num(mg.get("GrantedMemory")) or _num(mg.get("SerialDesiredMemory"))) if mg is not None else _num(qp.get("MemoryGrant"))
        if kb:
            grant = (grant or 0) + kb
        w = qp.find("p:Warnings", _NS)
        for child in (w if w is not None else []):
            tag = child.tag.split("}")[-1]
            if tag == "MemoryGrantWarning":
                insights.append(f"Excessive memory grant: requested {child.get('RequestedMemory', '?')} KB, "
                                f"used {child.get('MaxUsedMemory', '?')} KB")
            elif tag != "PlanAffectingConvert":          # converts are reported per operator
                insights.append(f"Plan warning: {tag}")
    if grant and grant >= 1_048_576:
        insights.append(f"Large memory grant (~{grant / 1024:,.0f} MB): check sorts / hashes on big inputs and statistics")

    walk(root, None)
    return {"nodes": nodes, "insights": insights or ["No obvious problem in the cached plan."],
            "summary": summarize(nodes, "mssql_sql", grant)}


def mssql_plan(q, query_id: Optional[str], query: Optional[str]) -> Dict[str, Any]:
    if query:
        sql = _check_pasted(query)
        cur = q.raw.cursor()                     # SET returns no result set: plain execute
        cur.execute("SET SHOWPLAN_XML ON")
        try:
            raw = q(sql)[0][0]
        finally:
            cur.execute("SET SHOWPLAN_XML OFF")
        source = "SHOWPLAN (estimated, not executed)"
    else:
        if not re.fullmatch(r"0x[0-9A-Fa-f]{1,16}", str(query_id or "")):
            raise ValueError("Unknown statement id")
        rows = q("SELECT TOP 1 CAST(qp.query_plan AS nvarchar(max)) FROM sys.dm_exec_query_stats qs"
                 " CROSS APPLY sys.dm_exec_query_plan(qs.plan_handle) qp"
                 f" WHERE qs.query_hash = CONVERT(binary(8), '{query_id}', 1) AND qp.query_plan IS NOT NULL")
        if not rows:
            raise ValueError("The plan is no longer in the plan cache")
        raw, source = rows[0][0], "plan cache"
    return {"engine": "mssql_sql", "source": source, **mssql_nodes(raw), "raw": raw}


# ── MySQL ─────────────────────────────────────────────────────────────────────

def mysql_nodes(plan: Dict[str, Any]) -> Dict[str, Any]:
    nodes: List[Dict[str, Any]] = []
    insights: List[str] = []

    def walk(obj, parent):
        if isinstance(obj, list):
            for x in obj:
                walk(x, parent)
            return
        if not isinstance(obj, dict):
            return
        if "table_name" in obj:
            rows = obj.get("rows_examined_per_scan")
            warn = []
            if obj.get("access_type") == "ALL":
                warn.append("Full table scan")
                insights.append(f"Full table scan on {obj['table_name']} (~{rows or '?'} rows)"
                                + (f" with condition {obj['attached_condition'][:120]}: an index may help" if obj.get("attached_condition") else ""))
            nid = _node(nodes, parent, f"{obj.get('access_type', '?')} access", obj["table_name"], rows,
                        (obj.get("cost_info") or {}).get("prefix_cost"), warn)
        else:
            label = next((k for k in ("ordering_operation", "grouping_operation", "duplicates_removal", "nested_loop",
                                      "query_block") if k in obj), None)
            nid = parent
            warn = []
            if obj.get("using_filesort"):
                warn.append("Uses filesort")
                insights.append("Sorting without an index (filesort): an index matching ORDER BY / GROUP BY avoids it")
            if obj.get("using_temporary_table"):
                warn.append("Uses a temporary table")
                insights.append("A temporary table is created: common with GROUP BY / DISTINCT on unindexed columns")
            if label or warn:
                nid = _node(nodes, parent, (label or "step").replace("_", " "), None, None,
                            (obj.get("cost_info") or {}).get("query_cost"), warn)
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                walk(v, nid)

    walk(plan, None)
    return {"nodes": nodes, "insights": insights or ["No obvious problem in the estimated plan."],
            "summary": summarize(nodes, "mysql_sql")}


def mysql_plan(q, query_id: Optional[str], query: Optional[str]) -> Dict[str, Any]:
    if query:
        sql, source = _check_pasted(query), "pasted query"
    else:
        rows = q("SELECT query_sample_text FROM performance_schema.events_statements_summary_by_digest"
                 " WHERE digest = %s LIMIT 1", (str(query_id),))
        if not rows or not rows[0][0]:
            raise ValueError("MySQL kept no sample of that statement (needs 8.0.13+); paste the query instead")
        sql, source = _check_pasted(rows[0][0]), "statement sample (performance_schema)"
    raw = json.loads(q(f"EXPLAIN FORMAT=JSON {sql}")[0][0])
    return {"engine": "mysql_sql", "source": source, **mysql_nodes(raw), "raw": raw}


# ── Oracle ────────────────────────────────────────────────────────────────────

def oracle_nodes(rows: List[tuple]) -> Dict[str, Any]:
    """rows: (id, parent_id, operation, options, object_name, cardinality, cost) from V$SQL_PLAN."""
    nodes: List[Dict[str, Any]] = []
    insights: List[str] = []
    for (pid, parent, op, opts, obj, card, cost) in rows:
        name = f"{op} {opts or ''}".strip()
        warn = []
        if name == "TABLE ACCESS FULL" and (card or 0) >= BIG:
            warn.append(f"Full table scan (~{card:,} rows)")
            insights.append(f"Full table scan on {obj} (~{card:,} rows): an index on the filter columns may help")
        if name == "MERGE JOIN CARTESIAN":
            warn.append("Cartesian join")
            insights.append("Cartesian join: a join condition is probably missing")
        nodes.append({"id": pid + 1, "parent": None if parent is None else parent + 1, "op": name, "object": obj,
                      "rows": card, "cost": cost, "warnings": warn})
    return {"nodes": nodes, "insights": insights or ["No obvious problem in the cached plan."],
            "summary": summarize(nodes, "oracle_sql")}


def oracle_plan(q, query_id: Optional[str], query: Optional[str]) -> Dict[str, Any]:
    if query:
        raise ValueError("Oracle plans come from the cursor cache only (EXPLAIN PLAN writes PLAN_TABLE); pick a statement from the slowest queries")
    if not re.fullmatch(r"[0-9a-z]{13}", str(query_id or "")):
        raise ValueError("Unknown SQL_ID")
    rows = q("SELECT id, parent_id, operation, options, object_name, cardinality, cost FROM v$sql_plan"
             " WHERE sql_id = :sid AND child_number = (SELECT MIN(child_number) FROM v$sql_plan WHERE sql_id = :sid) ORDER BY id",
             {"sid": query_id})
    if not rows:
        raise ValueError("The plan is no longer in the cursor cache")
    return {"engine": "oracle_sql", "source": "cursor cache (V$SQL_PLAN)", **oracle_nodes(rows), "raw": None}


def plan_for(conn_row, creds: Dict[str, Any], query_id: Optional[str], query: Optional[str]) -> Dict[str, Any]:
    from .service import ENGINES
    itype = conn_row.integration_type
    if itype not in ("postgres_sql", "mssql_sql", "mysql_sql", "oracle_sql"):
        raise ValueError("Query plans are available for PostgreSQL, SQL Server, MySQL and Oracle")
    if not query_id and not query:
        raise ValueError("Pick a statement or paste a query")
    if query:
        if itype == "oracle_sql":
            raise ValueError("Oracle plans come from the cursor cache only (EXPLAIN PLAN writes PLAN_TABLE); pick a statement from the slowest queries")
        _check_pasted(query)                     # reject before contacting the database
    target = ENGINES[itype].connect(creds)
    try:
        if itype == "postgres_sql":
            return pg_plan(target, query_id, query)
        return {"mssql_sql": mssql_plan, "mysql_sql": mysql_plan, "oracle_sql": oracle_plan}[itype](target, query_id, query)
    finally:
        target.close()
