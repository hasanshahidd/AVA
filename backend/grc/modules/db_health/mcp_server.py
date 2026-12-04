"""Read-only Model Context Protocol server for database health (PerformanceMonitor MCP idea).

Minimal MCP over HTTP JSON-RPC 2.0, served at POST /db-health/mcp by router_data.py with the usual CAIVA
auth (bearer token + tenant). Methods: initialize, ping, tools/list, tools/call; notifications get no
reply. Every tool reads stored data of the caller's tenant only and never touches a target database.
Settings snapshots (detail._snapshot and any other "_" key) and alert settings are never returned.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.orm import Session

from . import metrics, service

PROTOCOL_VERSION = "2025-06-18"
_RANGE = {"type": "string", "enum": list(metrics.RANGES)}
_INT = {"type": "integer"}


class ToolError(Exception):
    """Reported to the client as a tool result with isError=true."""


def _public_run(run, with_results: bool = True) -> Dict[str, Any]:
    d = service.serialise(run, with_results=with_results)
    if with_results:
        d["results"] = [{**r, "detail": {k: v for k, v in (r.get("detail") or {}).items() if not str(k).startswith("_")}}
                        for r in d["results"]]
    return d


def _connection_or_none(db: Session, tids: List[int], connection_id: int):
    from grc.models import IntegrationConnection as C
    return db.query(C).filter(C.id == connection_id, C.integration_type.in_(service.DB_ITYPES),
                              C.tenant_id.in_(tids)).first()


def _connection(db: Session, tids: List[int], connection_id: int):
    c = _connection_or_none(db, tids, connection_id)
    if not c:
        raise ToolError("Database connection not found")
    return c


def _run(db: Session, tids: List[int], run_id: int):
    from grc.models import DbHealthRun
    r = db.query(DbHealthRun).filter(DbHealthRun.id == run_id, DbHealthRun.tenant_id.in_(tids)).first()
    if not r:
        raise ToolError("Run not found")
    return r


def _window(range_: str):
    try:
        return metrics.window(range_)
    except ValueError as exc:
        raise ToolError(str(exc))


def list_health(db, tids):
    return {"items": [{**{k: v for k, v in row.items() if k != "settings"},
                       "enabled": row["settings"].get("enabled"), "schedule": row["settings"].get("schedule")}
                      for row in service.connection_rows(db, tids)]}


def get_connection_health(db, tids, connection_id: int):
    c = _connection(db, tids, connection_id)
    r = service.last_run(db, c.id)
    return {"connection": {"id": c.id, "name": c.connection_name, "engine": c.integration_type, "host": c.console_url},
            "last_run": _public_run(r) if r else None}


def get_run(db, tids, run_id: int):
    return _public_run(_run(db, tids, run_id))


def get_trend(db, tids, connection_id: int, key: str, range: str = "24h"):  # noqa: A002 - MCP argument name
    c = _connection(db, tids, connection_id)
    since, until = _window(range)
    return {"key": key, "points": [{"t": metrics._iso(t), "v": round(v, 4)}
                                   for t, v in metrics.series(db, c.id, key, since, until, max_points=100)]}


def investigate(db, tids, run_id: int, key: str):
    from .investigate import investigate as explain
    r = _run(db, tids, run_id)
    if key == "availability" and r.error:
        check = {"key": "availability", "label": "Reachable", "status": "crit", "value": None, "unit": "",
                 "thresholds": {}, "detail": {"note": r.error}}
    else:
        check = next((x for x in (r.results or []) if x.get("key") == key), None)
    if not check:
        raise ToolError("Check not in this run")
    return explain(r.engine, check, service.trend(db, r.connection_id, 7)["checks"].get(key, []), use_ai=False)


def top_queries(db, tids, connection_id: int, range: str = "24h"):  # noqa: A002
    c = _connection(db, tids, connection_id)
    since, until = _window(range)
    return metrics.top_queries(db, c.id, since, until, limit=10)


TOOLS: Dict[str, tuple] = {   # name -> (function, description, properties, required)
    "list_health": (list_health, "Every monitored database / device / endpoint with its latest health status.", {}, []),
    "get_connection_health": (get_connection_health, "Latest health run (all checks) of one connection.",
                              {"connection_id": _INT}, ["connection_id"]),
    "get_run": (get_run, "One stored health run with every check result.", {"run_id": _INT}, ["run_id"]),
    "get_trend": (get_trend, "Time series of one check value (e.g. connections, replication_lag) for a connection.",
                  {"connection_id": _INT, "key": {"type": "string"}, "range": _RANGE}, ["connection_id", "key"]),
    "investigate": (investigate, "Explain one check of a run: problem, likely cause, fix and evidence.",
                    {"run_id": _INT, "key": {"type": "string"}}, ["run_id", "key"]),
    "top_queries": (top_queries, "Statements that used the most database time in the range (query analytics).",
                    {"connection_id": _INT, "range": _RANGE}, ["connection_id"]),
}


def _tool_list(tools: Dict[str, tuple]) -> List[Dict[str, Any]]:
    return [{"name": n, "description": d, "annotations": {"readOnlyHint": not getattr(fn, "write", False)},
             "inputSchema": {"type": "object", "properties": props, "required": req, "additionalProperties": False}}
            for n, (fn, d, props, req) in tools.items()]


def _err(id_, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def handle(db: Session, tids: List[int], msg: Any, tools: Optional[Dict[str, tuple]] = None,
           server: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
    """One JSON-RPC message -> response dict, or None for a notification. Other modules reuse it with their own
    `tools` (a tool function with .write = True is announced as not read-only) and `server` info."""
    tools = TOOLS if tools is None else tools
    server = server or {"name": "caiva-db-health", "instructions": "Read-only database health data of your CAIVA workspace."}
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _err(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
    id_, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    if "id" not in msg:
        return None                                    # notifications/initialized, notifications/cancelled ...
    ok: Callable[[Any], Dict[str, Any]] = lambda result: {"jsonrpc": "2.0", "id": id_, "result": result}  # noqa: E731
    if method == "initialize":
        return ok({"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                   "serverInfo": {"name": server["name"], "version": "1.0.0"}, "instructions": server["instructions"]})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": _tool_list(tools)})
    if method != "tools/call":
        return _err(id_, -32601, f"Method not found: {method}")
    if not isinstance(params, dict) or not isinstance(params.get("name"), str):
        return _err(id_, -32602, "params must be an object with a tool name")
    name, args = params["name"], params.get("arguments") or {}
    if name not in tools:
        return _err(id_, -32602, f"Unknown tool: {name}")
    fn, _, props, req = tools[name]
    if not isinstance(args, dict) or set(args) - set(props) or [r for r in req if r not in args]:
        return _err(id_, -32602, f"Invalid arguments for {name}: expected {sorted(props)} (required {req})")
    try:
        for k, spec in props.items():
            if k in args and spec is _INT:
                args[k] = int(args[k])
        data, is_error = fn(db, tids, **args), False
    except (ToolError, ValueError, TypeError) as exc:
        data, is_error = {"error": str(exc)}, True
    return ok({"content": [{"type": "text", "text": json.dumps(data, default=str)}], "isError": is_error})
