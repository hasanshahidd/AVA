"""MCP gateway API (plan gap 6; mcp.py has the rules).

router  /ai-gateway/mcp-servers   the "Agent tools (MCP)" tab: servers, per-key tool allow-lists, the tool-call log.
                                  Read with assets:ai_governance:view; changes with admin:settings:edit (as the rest of
                                  the gateway). Masked arguments and results are read by admin:settings:edit only,
                                  each read audited.
public  /ai-gateway/mcp/{server}  what apps connect to (Streamable HTTP), with their gateway key; no CAIVA session.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from grc.models import get_db
from grc.routers.admin_router import check_permission

from . import callers, mcp, proxy, router_v1, stats
from . import keys as K
from .mcp_models import AiGatewayMcpCall, AiGatewayMcpGrant, AiGatewayMcpServer
from .models import AiGatewayKey
from .router import EDIT, _audit, _tenant, require_edit, require_view

router = APIRouter(prefix="/ai-gateway/mcp-servers", tags=["AI gateway: MCP"])
public = APIRouter(prefix="/ai-gateway/mcp", tags=["AI gateway: MCP (apps)"])
MAX_SERVERS = 200


# ─── servers ─────────────────────────────────────────────────────────────────

class ServerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., max_length=64)
    url: str = Field(..., max_length=500)
    description: Optional[str] = Field(None, max_length=300)
    auth_header: Optional[str] = Field(None, max_length=64)
    auth_value: Optional[str] = Field(None, max_length=4000)    # None: keep the saved one (same address and header)
    clear_auth: StrictBool = False
    allow_private_network: StrictBool = False
    enabled: StrictBool = True


def _server(db: Session, tid: int, server_id: int) -> AiGatewayMcpServer:
    s = db.query(AiGatewayMcpServer).filter(AiGatewayMcpServer.tenant_id == tid, AiGatewayMcpServer.id == server_id).first()
    if s is None:
        raise HTTPException(404, "MCP server not found")
    return s


def _apply(s: AiGatewayMcpServer, body: ServerIn) -> None:
    name = body.name.strip().lower()
    if not mcp.NAME_RE.match(name):
        raise HTTPException(422, "The name is lower-case letters, digits, - and _ (it becomes the address apps use).")
    header = (body.auth_header or "").strip() or None
    if header and not mcp.HEADER_RE.match(header):
        raise HTTPException(422, "The header name is letters, digits and - only (for example Authorization).")
    try:
        url = mcp.checked_url(body.url, body.allow_private_network)
    except ValueError as e:
        raise HTTPException(422, str(e))
    keep = None if body.clear_auth or url != s.url or header != s.auth_header else s.auth_enc
    s.name, s.url, s.description = name, url, (body.description or "").strip() or None
    s.allow_private_network, s.enabled = body.allow_private_network, body.enabled
    if body.auth_value:
        if not header:
            raise HTTPException(422, "Name the header the credential goes in (for example Authorization).")
        s.seal(header, body.auth_value.strip())
    elif keep is None:          # a new address or header never takes the old credential along
        s.seal(None, None)
        s.auth_header = header
    s.updated_at = datetime.utcnow()


def _audited(s: AiGatewayMcpServer) -> dict:
    return {"name": s.name, "url": s.url, "auth_header": s.auth_header, "auth_set": bool(s.auth_enc),
            "allow_private_network": s.allow_private_network, "enabled": s.enabled}


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Another MCP server already has this name.")


@router.get("", description="MCP servers, the keys and which servers and tools each key may use")
def list_servers(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    servers = db.query(AiGatewayMcpServer).filter(AiGatewayMcpServer.tenant_id == tid).order_by(AiGatewayMcpServer.name).all()
    keys = db.query(AiGatewayKey).filter(AiGatewayKey.tenant_id == tid).order_by(AiGatewayKey.name).all()
    grants = db.query(AiGatewayMcpGrant).filter(AiGatewayMcpGrant.tenant_id == tid).all()
    ids = {k.id for k in keys}
    return {"servers": [mcp.server_view(s) for s in servers],
            "keys": [{"id": k.id, "name": k.name, "prefix": k.key_prefix, "status": K.state(k)} for k in keys],
            "grants": [{"key_id": g.key_id, "server_id": g.server_id, "allowed_tools": g.allowed_tools or []}
                       for g in grants if g.key_id in ids],
            "can_edit": check_permission(user, db, EDIT)}


@router.post("", status_code=201, description="Register a remote MCP server (Streamable HTTP)")
def create_server(body: ServerIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    if db.query(AiGatewayMcpServer).filter(AiGatewayMcpServer.tenant_id == tid).count() >= MAX_SERVERS:
        raise HTTPException(422, f"At most {MAX_SERVERS} MCP servers.")
    s = AiGatewayMcpServer(tenant_id=tid, created_by=user.id, url="")
    _apply(s, body)
    db.add(s)
    _commit(db)
    _audit(request, db, user, tid, "create", "ai_gateway_mcp_server", s.id, s.name,
           f"Registered the MCP server {s.name}", after=_audited(s))
    db.commit()
    return mcp.server_view(s)


@router.put("/{server_id}")
def update_server(server_id: int, body: ServerIn, request: Request, db: Session = Depends(get_db),
                  user=Depends(require_edit)):
    tid = _tenant(db)
    s = _server(db, tid, server_id)
    before = _audited(s)
    _apply(s, body)
    _commit(db)
    _audit(request, db, user, tid, "update", "ai_gateway_mcp_server", s.id, s.name,
           f"Changed the MCP server {s.name}", before=before, after=_audited(s))
    db.commit()
    return mcp.server_view(s)


@router.delete("/{server_id}", description="Remove a server and every key's access to it (its calls stay logged)")
def delete_server(server_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    s = _server(db, tid, server_id)
    _audit(request, db, user, tid, "delete", "ai_gateway_mcp_server", s.id, s.name,
           f"Removed the MCP server {s.name}", before=_audited(s))
    db.query(AiGatewayMcpGrant).filter(AiGatewayMcpGrant.tenant_id == tid,
                                       AiGatewayMcpGrant.server_id == s.id).delete(synchronize_session=False)
    db.delete(s)
    db.commit()
    return {"deleted": 1}


@router.post("/{server_id}/refresh", description="Read the server's tools now (initialize + tools/list)")
def refresh_tools(server_id: int, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    s = _server(db, tid, server_id)
    slug = K.tenant_row(db).slug
    try:
        tools = mcp.fetch_tools(s)
    except (mcp.UpstreamError, ValueError) as e:
        mcp.save_tools(slug, s.id, [], str(e))
        raise HTTPException(502, str(e))
    mcp.save_tools(slug, s.id, tools)
    db.refresh(s)
    return mcp.server_view(s)


# ─── per-key access ──────────────────────────────────────────────────────────

class GrantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool                                        # may this key use the server at all
    allowed_tools: List[str] = Field(default_factory=list, max_length=mcp.MAX_TOOLS)


@router.put("/{server_id}/keys/{key_id}", description="Which of this server's tools a key may use")
def put_grant(server_id: int, key_id: int, body: GrantIn, request: Request, db: Session = Depends(get_db),
              user=Depends(require_edit)):
    tid = _tenant(db)
    s = _server(db, tid, server_id)
    k = db.query(AiGatewayKey).filter(AiGatewayKey.tenant_id == tid, AiGatewayKey.id == key_id).first()
    if k is None:
        raise HTTPException(404, "Key not found")
    tools = sorted({t for t in body.allowed_tools if isinstance(t, str) and 0 < len(t) <= 200})
    g = db.query(AiGatewayMcpGrant).filter(AiGatewayMcpGrant.key_id == k.id, AiGatewayMcpGrant.server_id == s.id).first()
    before = {"enabled": g is not None, "allowed_tools": (g.allowed_tools or []) if g else []}
    if not body.enabled:
        if g is not None:
            db.delete(g)
        tools = []
    elif g is None:
        db.add(AiGatewayMcpGrant(tenant_id=tid, key_id=k.id, server_id=s.id, allowed_tools=tools, updated_by=user.id))
    else:
        g.allowed_tools, g.updated_by = tools, user.id
    _audit(request, db, user, tid, "update", "ai_gateway_key", k.id, k.name,
           f"Changed the MCP tools of key {k.name} on server {s.name}", before=before,
           after={"enabled": body.enabled, "allowed_tools": tools, "server": s.name})
    db.commit()
    return {"key_id": k.id, "server_id": s.id, "enabled": body.enabled, "allowed_tools": tools}


# ─── the tool-call log ───────────────────────────────────────────────────────

@router.get("/calls", description="Every tools/call: key, PC, tool, allowed or refused, time taken")
def list_calls(range: Literal["24h", "7d", "30d"] = "24h", server_id: Optional[int] = None,
               key_id: Optional[int] = None, outcome: Optional[Literal["allowed", "refused", "blocked", "error"]] = None,
               q: Optional[str] = Query(None, max_length=100), page: int = Query(1, ge=1),
               page_size: int = Query(25, ge=1, le=100), db: Session = Depends(get_db), user=Depends(require_view)):
    C = AiGatewayMcpCall
    tid = _tenant(db)
    f = [C.tenant_id == tid, C.created_at >= datetime.utcnow() - stats.RANGES[range][0]]
    for col, v in ((C.server_id, server_id), (C.key_id, key_id), (C.outcome, outcome)):
        if v is not None:
            f.append(col == v)
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        f.append(C.tool.ilike(like) | C.key_name.ilike(like) | C.client_ip.ilike(like))
    base = db.query(C).filter(*f)
    total = base.count()
    rows = base.order_by(C.created_at.desc(), C.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    hosts = stats.host_names(db, tid, (r.host_asset_id for r in rows))
    return {"items": [mcp.call_view(r, hosts) for r in rows], "total": total, "page": page, "page_size": page_size,
            "can_read_content": check_permission(user, db, EDIT)}


@router.get("/calls/{call_id}", description="One tool call; its masked arguments and result for administrators")
def call_detail(call_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    r = db.query(AiGatewayMcpCall).filter(AiGatewayMcpCall.tenant_id == tid, AiGatewayMcpCall.id == call_id).first()
    if r is None:
        raise HTTPException(404, "Tool call not found")
    hosts = stats.host_names(db, tid, [r.host_asset_id])
    if not check_permission(user, db, EDIT):
        return {**mcp.call_view(r, hosts), "content_status": "restricted"}
    out = mcp.call_view(r, hosts, detail=True)
    if out["captured"]:
        _audit(request, db, user, tid, "view", "ai_gateway_mcp_call", r.id, r.request_id,
               f"Viewed the arguments and result of MCP tool call {r.request_id}")
        db.commit()
    return {**out, "content_status": "available" if out["captured"] else "not_captured"}


# ─── what apps call (Streamable HTTP) ───────────────────────────────────────

def _rpc_error(mid: Any, code: int, message: str, status: int = 200, headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}, status_code=status,
                        headers=headers)


def _tool_error(text: str) -> dict:
    """A tools/call result the AI reads (MCP reports a tool that could not run inside the result)."""
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _blocked_text(hit: dict, what: str) -> str:
    from ..catalog import GUARDRAIL_BY_KEY
    label = GUARDRAIL_BY_KEY.get(hit["guardrail"], {}).get("label", hit["guardrail"])
    return f"The CAIVA AI guardrail \"{label}\" stopped this tool call's {what}: {hit['detail']}"


def _answer(up: mcp.Upstream, rid: str) -> Response:
    """The server's answer in the form it came (JSON or an SSE stream), with its session headers."""
    headers = {**{k: v for k, v in up.headers.items()}, "X-Request-Id": rid}
    if up.sse:
        body = "".join(f"event: message\ndata: {json.dumps(m, separators=(',', ':'))}\n\n" for m in up.messages)
        return Response(body, status_code=up.status, media_type="text/event-stream",
                        headers={**headers, "Cache-Control": "no-cache"})
    if not up.messages:
        return Response(status_code=up.status, headers=headers)
    return JSONResponse(up.messages[0], status_code=up.status, headers=headers)


def _with_result(up: mcp.Upstream, mid: Any, fn) -> None:
    """Replace the result of the response to mid (in place of the parsed message list, a fresh dict)."""
    up.messages = [{**m, "result": fn(m["result"])} if isinstance(m, dict) and m.get("id") == mid and "method" not in m
                   and isinstance(m.get("result"), dict) else m for m in up.messages]


@public.post("/{server}", description="MCP Streamable HTTP: one JSON-RPC message per POST, with your gateway key")
async def mcp_post(server: str, request: Request, authorization: Optional[str] = Header(default=None),
                   x_user: Optional[str] = Header(default=None)):
    rid, started = proxy.new_rid(), time.monotonic()
    try:
        raw = await router_v1._body(request)
    except proxy.GatewayError as e:
        return _rpc_error(None, -32600, str(e), e.status)
    ip = callers.client_ip(request)
    try:
        c = await run_in_threadpool(proxy.authenticate, authorization, router_v1._request_slug(request), "mcp", rid,
                                    router_v1._user(x_user), ip)
    except proxy.GatewayError as e:          # counted in the refused-call log by authenticate
        return _rpc_error(None, -32001, str(e), e.status)
    try:
        msg = json.loads(raw)
    except (ValueError, RecursionError):
        return _rpc_error(None, -32700, "Parse error: the body is not JSON.", 400)
    if isinstance(msg, list):     # shortcut: batches (dropped from MCP in 2025-06-18) are refused, not split
        return _rpc_error(None, -32600, "Send one JSON-RPC message per request.", 400)
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Not a JSON-RPC 2.0 message.", 400)
    mid, method = msg.get("id"), msg.get("method")
    is_call = method == "tools/call"
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    tool = params.get("name") if is_call and isinstance(params.get("name"), str) else None
    log = mcp.Log(rid=rid, slug=c.slug, tenant_id=c.tenant_id, key_id=c.key_id, key_name=c.key_name, client_ip=ip,
                  capture=c.capture, tool=tool, call_row=is_call, arguments=params.get("arguments") if is_call else None)

    def done(resp: Response) -> Response:
        log.latency_ms = round((time.monotonic() - started) * 1000)
        if log.call_row or log.refusal:
            resp.background = BackgroundTask(mcp.write, log)
        return resp

    try:
        srv, allowed = await run_in_threadpool(mcp.admit, c.slug, c.key_id, server)
    except mcp.Refused as e:
        log.outcome, log.reason, log.refusal = "refused", str(e), e.reason
        log.server_id, log.server_name = (e.server.id, e.server.name) if e.server else (None, server[:64])
        return done(_rpc_error(mid, -32001, str(e), e.status))
    log.server_id, log.server_name = srv.id, srv.name
    if not mcp.method_passed(method):
        log.outcome, log.refusal = "refused", mcp.REFUSE_TOOL
        log.reason = f"The MCP method '{str(method)[:100]}' is not passed by the CAIVA gateway (tools only)."
        return done(_rpc_error(mid, -32601, log.reason))
    if is_call:
        if tool is None or tool not in allowed:
            log.outcome, log.refusal = "refused", mcp.REFUSE_TOOL
            log.reason = f"The tool '{(tool or '')[:200]}' is not allowed for this key."
            return done(_rpc_error(mid, -32602, f"The tool '{(tool or '')[:200]}' is not available through the CAIVA "
                                                "gateway for this key."))
        args, log.hits, hit = await run_in_threadpool(mcp.guard, c.slug, params.get("arguments") or {}, "arguments")
        log.arguments = args
        if hit:
            log.outcome, log.reason = "blocked", _blocked_text(hit, "arguments")
            return done(JSONResponse({"jsonrpc": "2.0", "id": mid, "result": _tool_error(log.reason)}))
        msg = {**msg, "params": {**params, "arguments": args}}
    headers = {k: request.headers[k] for k in mcp.PASS_HEADERS if k in request.headers}
    try:
        up = await run_in_threadpool(mcp.post_limited, c.tenant_id, srv, msg, headers)
    except mcp.Busy as e:
        log.outcome, log.reason = "error", str(e)
        return done(_rpc_error(mid, -32000, str(e), 429))
    except (mcp.UpstreamError, ValueError) as e:
        log.outcome, log.reason = "error", str(e)
        return done(_rpc_error(mid, -32603, str(e), 502))
    if method == "tools/list":
        res = (mcp.response_to(up, mid) or {}).get("result")
        if isinstance(res, dict) and not params.get("cursor") and not res.get("nextCursor"):
            await run_in_threadpool(mcp.save_tools, c.slug, srv.id, mcp.snapshot(res.get("tools")))
        _with_result(up, mid, lambda r: {**r, "tools": [t for t in r.get("tools") or []
                                                         if isinstance(t, dict) and t.get("name") in allowed]})
    if is_call:
        resp = mcp.response_to(up, mid)
        if resp is None or up.status >= 400:
            log.outcome = "error"
            log.reason = (str(((resp or {}).get("error") or {}).get("message") or "")[:300]
                          or f"The MCP server answered HTTP {up.status} with no result.")
        elif isinstance(resp.get("error"), dict):
            log.outcome, log.reason = "error", str(resp["error"].get("message") or "")[:300] or "The tool failed."
        else:
            result, hits, hit = await run_in_threadpool(mcp.guard, c.slug, resp.get("result"), "result")
            log.hits += hits
            if hit:
                log.outcome, log.reason = "blocked", _blocked_text(hit, "result")
                result = _tool_error(log.reason)
            log.result = result
            _with_result(up, mid, lambda r: result)
    return done(_answer(up, rid))


@public.api_route("/{server}", methods=["GET", "DELETE"], include_in_schema=False)
async def mcp_other(server: str):
    """No server-to-app stream and no session delete through the gateway: MCP lets a server answer 405 to both."""
    return Response(status_code=405, headers={"Allow": "POST"})
