"""The MCP gateway: remote MCP servers behind the customer AI gateway (plan gap 6).

Apps connect to ``/ai-gateway/mcp/<server name>`` (https://<host>/api/ai-gateway/mcp/<name> behind nginx) with
their gateway key (``Authorization: Bearer cvk_...``). The gateway speaks MCP's Streamable HTTP transport
(JSON-RPC 2.0 over POST; the answer is JSON or an SSE stream) to the app and to the server:
- a key reaches a server only with a grant (mcp_models.AiGatewayMcpGrant), and only the tools ticked on it;
- ``tools/list`` answers with the allowed tools only (and refreshes the server's tool list on the MCP tab);
- ``tools/call`` of a tool that is not ticked is refused without reaching the server;
- the arguments pass the input guardrails (secrets, personal data) and the result the answer-side ones (leaks)
  plus the prompt-attack check (a tool result is text the AI will read), under the feature "customer_mcp";
- every tools/call is logged (key, PC, tool, outcome, time, guardrail hits, arguments and result masked);
  a refused server or tool is also counted in the refused-call log (refusals.py).

Not proxied: local (stdio) MCP servers, which run as a program on the PC and have no address; and the older
HTTP+SSE transport (2024-11-05, a GET stream plus a separate POST address).
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx

from grc.modules.helpdesk_native.rca.ai import egress

from .. import gateway, rails
from ..settings import applies
from . import callers, content, refusals
from . import keys as K
from .mcp_models import AiGatewayMcpCall, AiGatewayMcpGrant, AiGatewayMcpServer
from .models import AiGatewayKey

logger = logging.getLogger(__name__)

FEATURE = "customer_mcp"
PROTOCOL_VERSION = "2025-06-18"
UPSTREAM_TIMEOUT_S = 30.0          # per connect / read; DEADLINE_S bounds the whole call
DEADLINE_S = 60.0                  # one tool call may hold a worker thread this long, no more
MAX_PARALLEL_PER_TENANT = 8        # one bank's slow MCP server can't tie up the gateway for the others
# MCP methods the gateway passes. tools/call is checked against the key's allow-list; anything else
# (resources/*, prompts/*, completion/*, custom methods) would bypass that list and the guardrails, so it is refused.
PASSED_METHODS = frozenset({"initialize", "ping", "tools/list", "tools/call"})
MAX_UPSTREAM_BYTES = 8 * 1024 * 1024
MAX_TOOLS = 500
MAX_PAGES = 20
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
HEADER_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
PASS_HEADERS = ("mcp-session-id", "mcp-protocol-version", "last-event-id")    # both ways, as they are
_NOT_SCANNED = {"type", "mimeType", "data", "blob", "uri", "annotations"}    # structure and binary, not text
_CLOSING = ("pii", "secrets", "injection", "leak")
REFUSE_SERVER, REFUSE_TOOL = "mcp_server", "mcp_tool"


class UpstreamError(Exception):
    """The MCP server could not be reached or answered something that is not JSON-RPC (safe text)."""


class Refused(Exception):
    def __init__(self, status: int, reason: str, message: str, server: Optional[AiGatewayMcpServer] = None):
        super().__init__(message)
        self.status, self.reason, self.server = status, reason, server


# ─── checks ──────────────────────────────────────────────────────────────────

def checked_url(value: Any, allow_private: bool) -> str:
    """The server's address. https, or http on an allowed private network; no credentials, query parts are kept.
    A literal IP is checked against the egress rules now; every connection is checked again when made."""
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > 500 or any(c.isspace() for c in text):
        raise ValueError("Give the MCP server's address (at most 500 characters, no spaces).")
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - a port that is not a number raises here
    except ValueError as exc:
        raise ValueError("The address is not a valid URL.") from exc
    if parts.scheme not in (("http", "https") if allow_private else ("https",)) or not parts.hostname:
        raise ValueError("The address must start with https:// (http:// only with 'Server is on our private network').")
    if parts.username or parts.password:
        raise ValueError("Put the credential in the authentication field, not in the address.")
    if parts.fragment:
        raise ValueError("The address takes no fragment (#).")
    try:
        literal = ipaddress.ip_address(parts.hostname)
    except ValueError:
        literal = None
    reason = egress.refused(literal, private_ok=allow_private) if literal is not None else None
    if reason:
        raise ValueError(f"CAIVA may not connect there: it is {reason}.")
    return text


def snapshot(tools: Any) -> List[Dict[str, str]]:
    """[{name, description}] of a tools/list result (names unique, at most MAX_TOOLS)."""
    out, seen = [], set()
    for t in tools if isinstance(tools, list) else []:
        name = t.get("name") if isinstance(t, dict) else None
        if isinstance(name, str) and name and name not in seen and len(out) < MAX_TOOLS:
            seen.add(name)
            desc = t.get("description") if isinstance(t.get("description"), str) else ""
            out.append({"name": name[:200], "description": desc[:300]})
    return out


# ─── upstream (worker thread) ────────────────────────────────────────────────

def _client(server: AiGatewayMcpServer, timeout: float) -> httpx.Client:
    return egress.http_client(timeout, private_ok=bool(server.allow_private_network))


@dataclass
class Upstream:
    status: int
    sse: bool
    messages: List[Any]
    headers: Dict[str, str] = field(default_factory=dict)     # PASS_HEADERS the server sent


def _events(lines, want_id: Any) -> List[Any]:
    """JSON-RPC messages of an SSE stream; stops after the response to want_id (the server may keep it open)."""
    out, data = [], []
    for line in lines:
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
            continue
        if line or not data:
            continue
        msg = json.loads("\n".join(data))
        data = []
        out.append(msg)
        if want_id is not None and isinstance(msg, dict) and msg.get("id") == want_id and "method" not in msg:
            return out
    if data:
        out.append(json.loads("\n".join(data)))
    return out


def method_passed(method: Any) -> bool:
    return method is None or method in PASSED_METHODS or (isinstance(method, str) and method.startswith("notifications/"))


class Busy(Exception):
    pass


_slots: Dict[int, threading.BoundedSemaphore] = {}
_slots_lock = threading.Lock()


def post_limited(tenant_id: int, server: AiGatewayMcpServer, message: dict, headers: Dict[str, str]) -> Upstream:
    """post(), at most MAX_PARALLEL_PER_TENANT at once per tenant. Raises Busy when the tenant is at the limit."""
    with _slots_lock:
        sem = _slots.setdefault(tenant_id, threading.BoundedSemaphore(MAX_PARALLEL_PER_TENANT))
    if not sem.acquire(blocking=False):
        raise Busy(f"Too many MCP calls at once for this organization (limit {MAX_PARALLEL_PER_TENANT}). Try again shortly.")
    try:
        return post(server, message, headers)
    finally:
        sem.release()


def post(server: AiGatewayMcpServer, message: dict, headers: Dict[str, str]) -> Upstream:
    """One JSON-RPC message to the server. Raises UpstreamError (or ValueError when its credential is unreadable)."""
    deadline = time.monotonic() + DEADLINE_S
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers,
         **server.auth()}
    want = message.get("id") if "method" in message else None
    not_rpc = "The MCP server answered with something that is not JSON-RPC."
    try:
        with _client(server, UPSTREAM_TIMEOUT_S) as client, client.stream(
                "POST", server.url, content=json.dumps(message), headers=h) as r:
            back = {k: r.headers[k] for k in PASS_HEADERS if k in r.headers}
            if "text/event-stream" in (r.headers.get("content-type") or "") and r.status_code < 400:
                return Upstream(r.status_code, True, _events(_capped_lines(r, deadline), want), back)
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_UPSTREAM_BYTES:
                    raise UpstreamError("The MCP server's answer is larger than 8 MB.")
                if time.monotonic() > deadline:
                    raise UpstreamError(f"The MCP server took longer than {int(DEADLINE_S)} seconds.")
    except httpx.HTTPError as exc:
        raise UpstreamError(f"The MCP server could not be reached ({type(exc).__name__}).") from exc
    except (json.JSONDecodeError, RecursionError) as exc:
        raise UpstreamError(not_rpc) from exc
    try:
        msgs = [json.loads(body)] if body.strip() else []
    except (ValueError, RecursionError):
        if r.status_code < 400:
            raise UpstreamError(not_rpc)
        msgs = []                 # an error page: the status says enough
    return Upstream(r.status_code, False, msgs, back)


def _capped_lines(r: httpx.Response, deadline: float):
    size = 0
    for line in r.iter_lines():
        size += len(line) + 1
        if size > MAX_UPSTREAM_BYTES:
            raise UpstreamError("The MCP server's answer is larger than 8 MB.")
        if time.monotonic() > deadline:
            raise UpstreamError(f"The MCP server took longer than {int(DEADLINE_S)} seconds.")
        yield line


def response_to(up: Upstream, mid: Any) -> Optional[dict]:
    return next((m for m in up.messages if isinstance(m, dict) and m.get("id") == mid and "method" not in m), None)


def _result(up: Upstream, mid: Any, what: str) -> dict:
    if up.status >= 400:
        raise UpstreamError(f"The MCP server refused {what} (HTTP {up.status}).")
    msg = response_to(up, mid)
    if msg is None or not isinstance(msg.get("result"), dict):
        err = (msg or {}).get("error") if isinstance((msg or {}).get("error"), dict) else {}
        raise UpstreamError(f"The MCP server refused {what}: {str(err.get('message') or 'no answer')[:200]}")
    return msg["result"]


def fetch_tools(server: AiGatewayMcpServer) -> List[Dict[str, str]]:
    """initialize, notifications/initialized, then every page of tools/list. Raises UpstreamError / ValueError."""
    init = post(server, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
        "clientInfo": {"name": "caiva-ai-gateway", "version": "1.0"}}}, {})
    res = _result(init, 1, "the connection")
    h = {k: v for k, v in (("mcp-session-id", init.headers.get("mcp-session-id")),
                           ("mcp-protocol-version", res.get("protocolVersion"))) if isinstance(v, str) and v}
    post(server, {"jsonrpc": "2.0", "method": "notifications/initialized"}, h)
    tools: List[Any] = []
    cursor = None
    for page in range(MAX_PAGES):
        up = post(server, {"jsonrpc": "2.0", "id": 2 + page, "method": "tools/list",
                           "params": {"cursor": cursor} if cursor else {}}, h)
        r = _result(up, 2 + page, "the tool list")
        tools += r.get("tools") if isinstance(r.get("tools"), list) else []
        cursor = r.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            break
    return snapshot(tools)


# ─── key and server (worker thread) ──────────────────────────────────────────

def admit(slug: str, key_id: int, name: str) -> Tuple[AiGatewayMcpServer, set]:
    """(server, allowed tool names) for this key. Raises Refused."""
    db = K.open_session(slug)
    try:
        k = db.get(AiGatewayKey, key_id)
        s = (db.query(AiGatewayMcpServer).filter(AiGatewayMcpServer.tenant_id == k.tenant_id,
                                                 AiGatewayMcpServer.name == name).first() if k else None)
        if s is None or not s.enabled:
            raise Refused(404, REFUSE_SERVER, f"There is no MCP server '{name[:64]}' on this gateway.")
        g = db.query(AiGatewayMcpGrant).filter(AiGatewayMcpGrant.key_id == key_id,
                                               AiGatewayMcpGrant.server_id == s.id).first()
        db.expunge(s)        # read after this session is closed
        if g is None:
            raise Refused(403, REFUSE_SERVER, f"This key may not use the MCP server '{s.name}'.", s)
        return s, set(g.allowed_tools or [])
    finally:
        db.close()


def save_tools(slug: str, server_id: int, tools: List[Dict[str, str]], error: Optional[str] = None) -> None:
    """Store the server's tool list as last seen (a complete tools/list through the gateway, or a refresh)."""
    db = K.open_session(slug)
    if db is None:
        return
    try:
        s = db.get(AiGatewayMcpServer, server_id)
        if s is not None:
            if error is None:
                s.tools, s.tools_at = tools, datetime.utcnow()
            s.tools_error = (error or None) and error[:300]
            db.commit()
    except Exception:  # noqa: BLE001 - a stale tool list must never break the call
        logger.exception("MCP gateway: could not store the tool list of server %s", server_id)
        db.rollback()
    finally:
        db.close()


# ─── guardrails (worker thread) ──────────────────────────────────────────────

def _walk(v: Any, fn: Callable[[str], str], key: Optional[str] = None) -> Any:
    if isinstance(v, str):
        return v if key in _NOT_SCANNED or not v else fn(v)
    if isinstance(v, dict):
        return {k: _walk(x, fn, k) for k, x in v.items()}
    if isinstance(v, list):
        return [_walk(x, fn, key) for x in v]
    return v


def _merge(hits: List[dict], stage: str) -> List[dict]:
    """One hit per guardrail and action, counts added, details joined."""
    out: Dict[Tuple[str, str], dict] = {}
    for h in hits:
        k = (h["guardrail"], h["action"])
        if k not in out:
            out[k] = {**h, "stage": stage}
            continue
        o = out[k]
        o["count"] += h.get("count", 1)
        if h["detail"] not in o["detail"]:
            o["detail"] = f"{o['detail']}; {h['detail']}"[:300]
    return list(out.values())


def guard(slug: str, obj: Any, stage: str) -> Tuple[Any, List[dict], Optional[dict]]:
    """(obj after redaction, hits, the blocking hit or None). stage "arguments": secrets and personal data (the
    text leaves for the tool); stage "result": leaks plus prompt attacks (the text goes to the AI)."""
    settings = gateway.tenant_settings(slug)[0]
    hits: List[dict] = []

    def scan(text: str) -> str:
        if stage == "arguments":         # the organisation's own rules first, as on chat prompts (gateway._scan_messages)
            text, h0 = rails.scan_own_rules(text, settings, FEATURE)
            red, h = rails.scan_sensitive(text, settings, FEATURE)
            h = h0 + h
        else:
            red, h = rails.scan_sensitive(text, settings, FEATURE, output=True)
            h = h + rails.scan_injection(text, settings, FEATURE)
        hits.extend(h)
        return red
    try:
        new = _walk(obj, scan)
    except Exception as exc:  # noqa: BLE001 - fail closed when a hiding or blocking rule is on (as gateway._crashed)
        logger.exception("MCP gateway: a guardrail check failed")
        closing = [k for k in _CLOSING if (r := applies(settings, k, FEATURE)) and r["mode"] in ("block", "redact")]
        hits.append(rails.hit(closing[0] if closing else "audit", "block" if closing else "log",
                              f"A guardrail check could not run ({type(exc).__name__})"))
        new = obj
    merged = _merge(hits, stage)
    return new, merged, next((h for h in merged if h["action"] == "blocked"), None)


# ─── the log (worker thread, after the answer went out) ─────────────────────

@dataclass
class Log:
    rid: str
    slug: str
    tenant_id: int
    key_id: int
    key_name: str
    client_ip: Optional[str]
    capture: bool
    server_id: Optional[int] = None
    server_name: Optional[str] = None
    tool: Optional[str] = None
    outcome: str = "allowed"               # allowed | refused | blocked | error
    reason: Optional[str] = None
    refusal: Optional[str] = None          # refusals reason code, when the refused-call log counts it too
    call_row: bool = True                  # a tools/call (logged); other refused messages are only counted
    latency_ms: Optional[int] = None
    hits: List[dict] = field(default_factory=list)
    arguments: Any = None
    result: Any = None


def _stored(obj: Any, pii: bool) -> Optional[str]:
    if obj is None:
        return None
    try:
        return content.prepare(obj, pii)[0]
    except Exception:  # noqa: BLE001 - never stored unmasked
        logger.exception("MCP gateway: masking failed; the text is not stored")
        return json.dumps(content.MASKING_FAILED)


def write(log: Log) -> None:
    """The call's row and, for a refused server or tool, a refused-call count. Never raises."""
    db = None
    try:
        db = K.open_session(log.slug)
        if db is None:
            return
        if log.call_row:
            host = callers.host_of(db, log.slug, log.tenant_id, log.client_ip)    # first: it may roll back
            cfg = K.settings_of(K.tenant_row(db))
            keep = cfg["capture"] and log.capture
            pii = cfg["pii_mask"] or bool((applies(gateway.tenant_settings(log.slug)[0], "pii", FEATURE) or {})
                                          .get("mode") == "redact")
            db.add(AiGatewayMcpCall(
                tenant_id=log.tenant_id, request_id=log.rid, created_at=datetime.utcnow(), key_id=log.key_id,
                key_name=log.key_name, server_id=log.server_id, server_name=log.server_name,
                tool=(log.tool or None) and log.tool[:200], client_ip=log.client_ip, host_asset_id=host,
                outcome=log.outcome, reason=(log.reason or None) and log.reason[:300], latency_ms=log.latency_ms,
                guardrail_hits=log.hits or None, arguments_json=_stored(log.arguments, pii) if keep else None,
                result_json=_stored(log.result, pii) if keep else None))
            db.commit()
        if log.refusal:
            prefix = db.query(AiGatewayKey.key_prefix).filter(AiGatewayKey.id == log.key_id).scalar() or ""
            refusals.record(db, log.slug, log.tenant_id, log.refusal, log.client_ip, prefix, log.key_id, "mcp")
    except Exception:  # noqa: BLE001 - logging must never turn an answer into an error
        logger.exception("MCP gateway: could not log call %s", log.rid)
        if db is not None:
            db.rollback()
    finally:
        if db is not None:
            db.close()


# ─── read side ───────────────────────────────────────────────────────────────

def server_view(s: AiGatewayMcpServer) -> Dict[str, Any]:
    from .stats import iso
    return {"id": s.id, "name": s.name, "url": s.url, "description": s.description, "auth_header": s.auth_header,
            "auth_set": bool(s.auth_enc), "auth_hint": s.auth_hint, "allow_private_network": bool(s.allow_private_network),
            "enabled": bool(s.enabled), "tools": s.tools or [], "tools_at": iso(s.tools_at), "tools_error": s.tools_error,
            "path": f"/ai-gateway/mcp/{s.name}", "created_at": iso(s.created_at)}


def call_view(r: AiGatewayMcpCall, hosts: Dict[int, str], detail: bool = False) -> Dict[str, Any]:
    from .stats import iso, machine_label
    host = hosts.get(r.host_asset_id) if r.host_asset_id else None
    out = {"id": r.id, "request_id": r.request_id, "created_at": iso(r.created_at), "key_id": r.key_id,
           "key_name": r.key_name, "server_id": r.server_id, "server_name": r.server_name, "tool": r.tool,
           "client_ip": r.client_ip, "host": {"id": r.host_asset_id, "name": host} if r.host_asset_id else None,
           "machine": machine_label(r.client_ip, host), "outcome": r.outcome, "reason": r.reason,
           "latency_ms": r.latency_ms, "guardrail_hits": r.guardrail_hits or []}
    if detail:
        out["arguments"] = json.loads(r.arguments_json) if r.arguments_json else None
        out["result"] = json.loads(r.result_json) if r.result_json else None
        out["captured"] = r.arguments_json is not None or r.result_json is not None
    return out


def purge(db, tenant_id: int, before: datetime) -> int:
    """Tool calls older than the request-log retention (stats.purge)."""
    n = db.query(AiGatewayMcpCall).filter(AiGatewayMcpCall.tenant_id == tenant_id,
                                          AiGatewayMcpCall.created_at < before).delete(synchronize_session=False)
    db.commit()
    return n
