"""One call through the customer AI gateway: key -> route -> budget and rate limit -> prompt guardrails -> the
model (grc.modules.ai_models.adapters, so the egress check always applies) -> answer guardrails -> one log row.

Guardrails use the same engine as CAIVA's own AI calls under the feature key ``customer_gateway``:
- non-stream calls and embeddings: enforced on the prompt and on the answer;
- streams while an answer-side rule blocks or redacts for this feature: the answer is buffered, checked (enforced),
  then sent as a stream;
- other streams: passed through as they arrive; the prompt is still enforced and the answer is scanned afterwards in
  observe mode (logged as "observed", nothing changed).

Async parts run on the event loop; every database or blocking step runs in a worker thread with its own session.
"""
from __future__ import annotations

import base64
import json
import logging
import struct
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import anyio
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from grc.modules.ai_models import adapters, pricing
from grc.modules.ai_models.adapters import ModelCallError

from .. import gateway, rails
from ..catalog import GUARDRAIL_BY_KEY, GUARDRAILS
from ..gateway import GuardrailBlocked
from ..settings import applies
from . import content
from . import keys as K
from .limits import add_tokens, budget_state, check_rate, month_usage
from .models import AiGatewayKey, AiGatewayRequest, AiGatewayRoute

logger = logging.getLogger(__name__)

FEATURE = "customer_gateway"
UPSTREAM_TIMEOUT_S = 300.0
# The request detail's timeline (ms since the request was received), in order.
STEPS = ("input_guardrails", "upstream_sent", "first_token", "last_token", "output_guardrails", "returned")
MAX_EMBED_INPUTS = 2048
OUTPUT_RAILS = tuple(g["key"] for g in GUARDRAILS if g["group"] == "output")
_FINISH = ("stop", "length", "tool_calls", "content_filter", "function_call")
_CHAT_FIELDS = {"model", "messages", "stream", "stream_options", "temperature", "max_tokens", "max_completion_tokens",
                "tools", "user", "n"}
_EMBED_FIELDS = {"model", "input", "encoding_format", "dimensions", "user"}
_ROLES = {"system", "developer", "user", "assistant", "tool"}


# ─── errors ──────────────────────────────────────────────────────────────────

class GatewayError(Exception):
    """An OpenAI-shaped error answer. ``error_class`` is what the request log stores."""

    def __init__(self, status: int, code: str, message: str, *, kind: str = "invalid_request_error",
                 param: Optional[str] = None, retry_after: Optional[int] = None, error_class: Optional[str] = None,
                 outcome: str = "error", hits: Optional[List[dict]] = None):
        super().__init__(message)
        self.status, self.code, self.kind, self.param, self.retry_after = status, code, kind, param, retry_after
        self.error_class, self.outcome, self.hits = error_class or code, outcome, hits or []
        self.caller: Optional["Caller"] = None
        self.target: Optional["Target"] = None


def _bad(message: str, param: Optional[str] = None, code: str = "invalid_value") -> GatewayError:
    return GatewayError(400, code, message, param=param, error_class="bad_request")


_UPSTREAM = {"rate_limited": (429, "rate_limit_error"), "bad_request": (400, "invalid_request_error"),
             "unsupported": (400, "invalid_request_error"), "timeout": (504, "api_error")}


def upstream_error(e: ModelCallError) -> GatewayError:
    status, kind = _UPSTREAM.get(e.kind, (502, "api_error"))
    retry = int(e.retry_after) + 1 if e.retry_after is not None else None
    return GatewayError(status, f"upstream_{e.kind}", f"The model provider: {e}", kind=kind, retry_after=retry,
                        error_class=f"upstream_{e.kind}")


def error_response(e: GatewayError, rid: str) -> JSONResponse:
    headers = {"X-Request-Id": rid, **({"Retry-After": str(e.retry_after)} if e.retry_after else {})}
    return JSONResponse({"error": {"message": str(e), "type": e.kind, "param": e.param, "code": e.code}},
                        status_code=e.status, headers=headers)


# ─── the call's state ────────────────────────────────────────────────────────

@dataclass
class Caller:
    """The authenticated key, copied out of its session (usable from any thread)."""
    rid: str
    slug: str
    tenant_id: int
    key_id: int
    key_name: str
    app_tag: Optional[str]
    tpm_limit: Optional[int]
    user_ref: Optional[str]
    endpoint: str
    capture: bool = True        # the key's own capture switch (the tenant's is read when the row is written)


@dataclass
class Target:
    route_name: str
    model: str
    provider: str
    connection_id: int
    conn: Any = field(repr=False)


@dataclass
class Rec:
    """What the request log row will say."""
    endpoint: str
    stream: bool = False
    status_code: int = 200
    outcome: str = "ok"
    error_class: Optional[str] = None
    error_message: Optional[str] = None
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    upstream_model: Optional[str] = None
    latency_ms: Optional[int] = None
    ttft_ms: Optional[int] = None
    guardrail_mode: Optional[str] = None
    hits: List[dict] = field(default_factory=list)
    route_name: Optional[str] = None         # the asked-for model when no route matched
    finish_reason: Optional[str] = None
    marks: Dict[str, int] = field(default_factory=dict)
    request_body: Any = None                 # what the app sent (captured, masked, when capture is on)
    reply_body: Any = None                   # what the app got back

    def mark(self, step: str, started: float) -> None:
        self.marks.setdefault(step, _elapsed(started))

    def fail(self, e: GatewayError) -> None:
        self.status_code, self.outcome, self.error_class = e.status, e.outcome, e.error_class
        self.error_message = str(e)[:300]
        self.hits += e.hits

    def usage(self, result: Dict[str, Any]) -> None:
        u = result.get("usage") or {}
        self.tokens_in, self.tokens_out = u.get("input"), u.get("output")
        self.upstream_model = result.get("raw_model")
        fr = result.get("finish_reason")
        self.finish_reason = fr[:20] if isinstance(fr, str) else None


def _reply(text: Optional[str], tool_calls: Any) -> Dict[str, Any]:
    calls = [{"id": t.get("id"), "name": t.get("name"), "arguments": t.get("arguments")}
             for t in tool_calls or [] if isinstance(t, dict)]
    return {"content": text or None, **({"tool_calls": calls} if calls else {})}


def _reply_of(obj) -> Dict[str, Any]:
    """The reply as the app received it (after answer-side redaction)."""
    msg = obj.choices[0].message
    return _reply(msg.content, [{"id": t.id, "name": t.function.name, "arguments": t.function.arguments}
                                for t in msg.tool_calls or []])


def new_rid() -> str:
    return "gw_" + uuid.uuid4().hex[:24]


def _staged(hits: List[dict], stage: str) -> List[dict]:
    return [{**h, "stage": stage} for h in hits or []]


def decision(hits: List[dict]) -> str:
    d = rails.decision_of(hits)
    return "observed" if d == "allowed" and any(h.get("action") == "observed" for h in hits) else d


# ─── request bodies ──────────────────────────────────────────────────────────

def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _unsupported(body: dict, allowed: set) -> None:
    extra = sorted(set(body) - allowed)
    if extra:
        raise _bad(f"The CAIVA AI gateway does not forward '{extra[0]}'.", extra[0], "unsupported_parameter")


def parse_chat(body: Any) -> Dict[str, Any]:
    if not isinstance(body, dict):
        raise _bad("The request body must be a JSON object.")
    _unsupported(body, _CHAT_FIELDS)
    model, msgs = body.get("model"), body.get("messages")
    if not isinstance(model, str) or not model.strip():
        raise _bad("'model' is required: the gateway route name.", "model")
    if not isinstance(msgs, list) or not msgs:
        raise _bad("'messages' must be a non-empty list.", "messages")
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in _ROLES:
            raise _bad("Each message needs a role: system, developer, user, assistant or tool.", "messages")
        if not isinstance(m.get("content"), (str, list, type(None))):
            raise _bad("A message's content is text or a list of parts.", "messages")
    if body.get("n") not in (None, 1):
        raise _bad("The gateway returns one choice: 'n' must be 1.", "n", "unsupported_value")
    temp = body.get("temperature")
    if temp is not None and not (_num(temp) and 0 <= temp <= 2):
        raise _bad("'temperature' is a number from 0 to 2.", "temperature")
    max_tokens = body.get("max_completion_tokens", body.get("max_tokens"))
    if max_tokens is not None and not (isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0):
        raise _bad("'max_tokens' is a positive whole number.", "max_tokens")
    tools = body.get("tools")
    if tools is not None and not (isinstance(tools, list) and all(isinstance(t, dict) for t in tools)):
        raise _bad("'tools' is a list of tool definitions.", "tools")
    stream = body.get("stream", False)
    if not isinstance(stream, bool):
        raise _bad("'stream' is true or false.", "stream")
    opts = body.get("stream_options")
    if opts is not None and not isinstance(opts, dict):
        raise _bad("'stream_options' is an object.", "stream_options")
    user = body.get("user")
    return {"model": model.strip(), "messages": msgs, "stream": stream, "temperature": temp, "max_tokens": max_tokens,
            "tools": tools or None, "include_usage": bool((opts or {}).get("include_usage")),
            "user": user if isinstance(user, str) else None}


def parse_embeddings(body: Any) -> Dict[str, Any]:
    if not isinstance(body, dict):
        raise _bad("The request body must be a JSON object.")
    _unsupported(body, _EMBED_FIELDS)
    model, inp = body.get("model"), body.get("input")
    if not isinstance(model, str) or not model.strip():
        raise _bad("'model' is required: the gateway route name.", "model")
    inputs = [inp] if isinstance(inp, str) else inp
    if not isinstance(inputs, list) or not inputs or not all(isinstance(t, str) and t for t in inputs):
        raise _bad("'input' is a non-empty text or a list of non-empty texts (token arrays are not accepted).", "input")
    if len(inputs) > MAX_EMBED_INPUTS:
        raise _bad(f"At most {MAX_EMBED_INPUTS} inputs per request.", "input")
    fmt = body.get("encoding_format", "float")
    if fmt not in ("float", "base64"):
        raise _bad("'encoding_format' is float or base64.", "encoding_format")
    dims = body.get("dimensions")
    if dims is not None and not (isinstance(dims, int) and not isinstance(dims, bool) and dims > 0):
        raise _bad("'dimensions' is a positive whole number.", "dimensions")
    user = body.get("user")
    return {"model": model.strip(), "inputs": inputs, "encoding_format": fmt, "dimensions": dims,
            "user": user if isinstance(user, str) else None}


# ─── key, route, budget, rate (worker thread) ────────────────────────────────

def _auth_error(code: str = "invalid_api_key", message: str = "Invalid API key.") -> GatewayError:
    return GatewayError(401, code, message, kind="authentication_error", error_class=code)


def open_call(authorization: Optional[str], request_slug: Optional[str], endpoint: str, route_name: Optional[str],
              rid: str, user_ref: Optional[str], *, embeddings: bool = False) -> Tuple[Caller, Optional[Target]]:
    """Authenticate the key and, with a route name, admit the call. Raises GatewayError (with .caller set once
    the key is known, so the refusal is logged against it)."""
    raw = K.bearer(authorization)
    if raw is None:
        raise _auth_error(message="Send the gateway key as 'Authorization: Bearer cvk_...'.")
    slug = K.slug_of(raw)
    if slug is None or (request_slug and request_slug != slug):
        raise _auth_error()
    db = K.open_session(slug)
    if db is None:
        raise _auth_error()
    try:
        k = K.find(db, raw)
        if k is None:
            raise _auth_error()
        caller = Caller(rid=rid, slug=slug, tenant_id=k.tenant_id, key_id=k.id, key_name=k.name, app_tag=k.app_tag,
                        tpm_limit=k.tpm_limit, user_ref=(user_ref or None) and user_ref[:200], endpoint=endpoint,
                        capture=k.capture is not False)
        try:
            st = K.state(k)
            if st != "active":
                raise _auth_error(f"key_{st}", f"This gateway key was {st}.")
            target = _admit(db, slug, k, route_name, embeddings) if route_name is not None else None
        except GatewayError as e:
            e.caller = caller
            raise
        return caller, target
    finally:
        db.close()


def _admit(db, slug: str, k: AiGatewayKey, route_name: str, embeddings: bool) -> Target:
    from grc.modules.ai_models.service import get as get_connection
    route = db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == k.tenant_id,
                                            AiGatewayRoute.name == route_name).first()
    if route is None or not route.enabled:
        raise GatewayError(404, "model_not_found", f"The model '{route_name}' does not exist on this gateway.",
                           kind="not_found_error", param="model", error_class="route_not_found")
    if k.allowed_routes is not None and route.name not in k.allowed_routes:
        raise GatewayError(403, "model_not_allowed", f"This key may not use the model '{route.name}'.",
                           kind="permission_error", param="model", error_class="route_not_allowed")
    conn = get_connection(db, k.tenant_id, route.connection_id)
    if conn is None:
        raise GatewayError(502, "route_misconfigured", f"The route '{route.name}' has no model connection.",
                           kind="api_error", error_class="route_misconfigured")
    if embeddings and conn.provider == "anthropic":
        raise _bad(f"The route '{route.name}' goes to Anthropic, which has no embeddings API.", "model",
                   "unsupported_model")
    target = Target(route.name, route.model, conn.provider, conn.id, conn)
    if k.budget_mode == "block" and (k.budget_tokens or k.budget_usd):
        used = month_usage(db, k.tenant_id, [k.id]).get(k.id, {})
        if budget_state(k, used)["exceeded"]:
            raise _with_target(GatewayError(429, "budget_exceeded", "This key has used its monthly budget.",
                                            kind="insufficient_quota", error_class="budget_exceeded"), target)
    wait = check_rate(db, slug, k)
    if wait is not None:
        raise _with_target(GatewayError(429, "rate_limit_exceeded", "This key is over its per-minute limit.",
                                        kind="rate_limit_error", retry_after=wait, error_class="rate_limited"), target)
    db.expunge(conn)            # the adapter reads it after this session is closed
    return target


def _with_target(e: GatewayError, t: Target) -> GatewayError:
    e.target = t
    return e


# ─── guardrails (worker thread) ──────────────────────────────────────────────

@contextmanager
def _scope(c: Caller):
    from grc.services.ai_usage import usage_scope
    with usage_scope(tenant_slug=c.slug, feature_key=FEATURE, module_key="ai_gateway", request_id=c.rid,
                     actor_type="api_key", actor_username=f"gateway key {c.key_name}"[:150],
                     endpoint=f"/ai-gateway/v1/{c.endpoint}"):
        yield


def _blocked(e: GuardrailBlocked, hits: List[dict], stage: str) -> GatewayError:
    label = GUARDRAIL_BY_KEY.get(e.guardrail, {}).get("label", e.guardrail)
    what = "request" if stage == "prompt" else "answer"
    return GatewayError(400, "guardrail_blocked", f"The AI guardrail \"{label}\" stopped this {what}: {e.reason}",
                        error_class="guardrail_blocked", outcome="blocked", hits=_staged(hits, stage))


def guard_prompt(c: Caller, messages: List[dict], model: str, tools: Optional[List[dict]] = None):
    """(call, messages, tools, prompt hits) after the prompt-side rules; raises GatewayError when one blocks."""
    with _scope(c):
        try:
            call, new = gateway.begin({"model": model, "messages": messages, **({"tools": tools} if tools else {})})
        except GuardrailBlocked as e:
            raise _blocked(e, (gateway.last_result() or {}).get("hits") or [], "prompt")
    hits = list(call.hits) if call is not None else []
    return call, new["messages"], new.get("tools"), _staged(hits, "prompt")


def guard_answer(c: Caller, call, response: Any, *, observe: bool = False):
    """(response, answer hits). observe=True: the post-hoc scan of a passed-through stream (changes nothing)."""
    if call is None:
        return response, []
    if observe:
        call.hits, call.observe, call.stream = [], True, False   # this record holds the answer side only
    n = len(call.hits)
    with _scope(c):
        try:
            out = gateway.finish(call, response)
        except GuardrailBlocked as e:
            raise _blocked(e, call.hits[n:], "answer")
    return out, _staged(call.hits[n:], "answer")


def answer_rules_enforced(slug: str) -> bool:
    """True when an answer-side rule blocks or redacts for the customer gateway (streams are then buffered)."""
    settings = gateway.tenant_settings(slug)[0]
    return any((row := applies(settings, k, FEATURE)) and row["mode"] in ("block", "redact") for k in OUTPUT_RAILS)


# ─── answers ─────────────────────────────────────────────────────────────────

def _completion(rid: str, created: int, route: str, result: Dict[str, Any]):
    """The OpenAI SDK object the guardrail engine reads (gateway.finish)."""
    from openai.types.chat import ChatCompletion
    u = result.get("usage") or {}
    pin, pout = u.get("input") or 0, u.get("output") or 0
    calls = [{"id": t.get("id") or f"call_{i}", "type": "function",
              "function": {"name": t.get("name") or "", "arguments": t.get("arguments") or ""}}
             for i, t in enumerate(result.get("tool_calls") or [])]
    finish = result.get("finish_reason")
    return ChatCompletion.model_validate({
        "id": rid, "object": "chat.completion", "created": created, "model": route,
        "choices": [{"index": 0, "finish_reason": finish if finish in _FINISH else "stop",
                     "message": {"role": "assistant", "content": result.get("text") or None,
                                 **({"tool_calls": calls} if calls else {})}}],
        "usage": {"prompt_tokens": pin, "completion_tokens": pout, "total_tokens": pin + pout}})


def _usage_json(result: Dict[str, Any]) -> Optional[dict]:
    u = result.get("usage") or {}
    if u.get("input") is None and u.get("output") is None:
        return None
    pin, pout = u.get("input") or 0, u.get("output") or 0
    return {"prompt_tokens": pin, "completion_tokens": pout, "total_tokens": pin + pout}


def _chat_json(obj, result: Dict[str, Any]) -> dict:
    out = obj.model_dump(exclude_none=True)
    out["usage"] = _usage_json(result)
    if out["usage"] is None:
        out.pop("usage")
    return out


def _sse(data: Any) -> bytes:
    return f"data: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


def _chunk(rid: str, created: int, route: str, delta: dict, finish: Optional[str] = None) -> bytes:
    return _sse({"id": rid, "object": "chat.completion.chunk", "created": created, "model": route,
                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})


def _tail(rid: str, created: int, route: str, finish: Optional[str], result: Dict[str, Any], include_usage: bool):
    out = [_chunk(rid, created, route, {}, finish if finish in _FINISH else "stop")]
    usage = _usage_json(result)
    if include_usage and usage:
        out.append(_sse({"id": rid, "object": "chat.completion.chunk", "created": created, "model": route,
                         "choices": [], "usage": usage}))
    return out + [b"data: [DONE]\n\n"]


def _buffered_chunks(rid: str, created: int, route: str, obj, result: Dict[str, Any], include_usage: bool) -> List[bytes]:
    msg = obj.choices[0].message
    out = [_chunk(rid, created, route, {"role": "assistant", "content": ""})]
    if msg.content:
        out.append(_chunk(rid, created, route, {"content": msg.content}))
    for i, tc in enumerate(msg.tool_calls or []):
        out.append(_chunk(rid, created, route, {"tool_calls": [{"index": i, "id": tc.id, "type": "function", "function": {
            "name": tc.function.name, "arguments": tc.function.arguments}}]}))
    return out + _tail(rid, created, route, obj.choices[0].finish_reason, result, include_usage)


# ─── the log row (worker thread) ─────────────────────────────────────────────

def finalize(c: Optional[Caller], t: Optional[Target], rec: Rec) -> None:
    """Write the request's log row (and its captured prompt and reply), count its tokens for the rate limit, run
    the alert checks. Runs after the answer went out. Never raises."""
    if c is None:            # an unknown key: there is no tenant to log it under
        return
    db = None
    try:
        db = K.open_session(c.slug)
        if db is None:
            return
        tenant = K.tenant_row(db)
        cost = None
        if t is not None and rec.tokens_in is not None:
            cost = pricing.cost_usd(t.provider, t.model, {"input": rec.tokens_in, "output": rec.tokens_out or 0},
                                    pricing.tenant_overrides(db, c.tenant_id), raw_model=rec.upstream_model)
        cfg = K.settings_of(tenant)
        row = AiGatewayRequest(
            tenant_id=c.tenant_id, request_id=c.rid, created_at=datetime.utcnow(), endpoint=rec.endpoint, key_id=c.key_id,
            key_name=c.key_name, app_tag=c.app_tag, user_ref=c.user_ref,
            route_name=t.route_name if t else (rec.route_name or None) and rec.route_name[:100],
            connection_id=t.connection_id if t else None, provider=t.provider if t else None,
            model=t.model if t else None, upstream_model=(rec.upstream_model or None) and rec.upstream_model[:200],
            stream=rec.stream, status_code=rec.status_code, outcome=rec.outcome, error_class=rec.error_class,
            error_message=rec.error_message, tokens_in=rec.tokens_in, tokens_out=rec.tokens_out, cost_usd=cost,
            latency_ms=rec.latency_ms, ttft_ms=rec.ttft_ms, guardrail_mode=rec.guardrail_mode,
            guardrail_decision=decision(rec.hits) if rec.guardrail_mode else None, guardrail_hits=rec.hits or None,
            finish_reason=rec.finish_reason, timings={k: rec.marks[k] for k in STEPS if k in rec.marks} or None)
        db.add(row)
        if cfg["capture"] and c.capture and rec.request_body is not None:
            db.flush()
            content.store(db, row, rec.request_body, rec.reply_body, pii=cfg["pii_mask"])
        db.query(AiGatewayKey).filter(AiGatewayKey.id == c.key_id).update({"last_used_at": datetime.utcnow()},
                                                                         synchronize_session=False)
        db.commit()
        add_tokens(c.slug, c.key_id, c.tpm_limit, (rec.tokens_in or 0) + (rec.tokens_out or 0))
        from .alerts import after_call
        after_call(db, c.key_id, failed=rec.outcome == "error")
    except Exception:  # noqa: BLE001 - logging must never turn an answer into an error
        logger.exception("AI gateway: could not log request %s", c.rid)
        if db is not None:
            db.rollback()
    finally:
        if db is not None:
            db.close()


# ─── endpoints' bodies (event loop) ──────────────────────────────────────────

def _elapsed(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _send(resp, caller: Optional[Caller], target: Optional[Target], rec: Rec, started: float):
    """The answer, with the log row written after it went out (masking the captured text takes time)."""
    rec.mark("returned", started)
    rec.latency_ms = rec.marks["returned"]
    resp.background = BackgroundTask(finalize, caller, target, rec)
    return resp


def _failed(e: GatewayError, caller, target, rec: Rec, rid: str, started: float):
    rec.fail(e)
    return _send(error_response(e, rid), caller or e.caller, target or e.target, rec, started)


async def models(authorization: Optional[str], request_slug: Optional[str], user_ref: Optional[str]):
    rid, started, rec = new_rid(), time.monotonic(), Rec("models")
    caller = None
    try:
        caller, _ = await run_in_threadpool(open_call, authorization, request_slug, "models", None, rid, user_ref)
        data = await run_in_threadpool(_allowed_routes, caller)
    except GatewayError as e:
        return _failed(e, caller, None, rec, rid, started)
    return _send(JSONResponse({"object": "list", "data": data}, headers={"X-Request-Id": rid}), caller, None, rec, started)


def _allowed_routes(c: Caller) -> List[dict]:
    db = K.open_session(c.slug)
    try:
        k = db.get(AiGatewayKey, c.key_id)
        rows = (db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == c.tenant_id, AiGatewayRoute.enabled.is_(True))
                .order_by(AiGatewayRoute.name).all())
        return [{"id": r.name, "object": "model", "created": int((r.created_at or datetime.utcnow()).timestamp()),
                 "owned_by": "caiva-gateway"} for r in rows if k.allowed_routes is None or r.name in k.allowed_routes]
    finally:
        db.close()


async def embeddings(authorization: Optional[str], request_slug: Optional[str], user_ref: Optional[str], body: Any):
    rid, started, rec = new_rid(), time.monotonic(), Rec("embeddings")
    caller = target = None
    try:
        parsed, perr = _try(parse_embeddings, body)
        rec.route_name = body.get("model") if isinstance(body, dict) and isinstance(body.get("model"), str) else None
        if parsed:
            rec.request_body = {"input": parsed["inputs"]}
        caller, target = await run_in_threadpool(open_call, authorization, request_slug, "embeddings",
                                                 parsed["model"] if parsed else None, rid,
                                                 user_ref or (parsed or {}).get("user"), embeddings=True)
        if perr:
            raise perr
        rec.guardrail_mode = "enforced"
        call, msgs, _tools, hits = await run_in_threadpool(
            guard_prompt, caller, [{"role": "user", "content": t} for t in parsed["inputs"]], target.model)
        rec.hits = hits
        rec.mark("input_guardrails", started)
        inputs = [m["content"] for m in msgs]
        rec.mark("upstream_sent", started)
        try:
            result = await run_in_threadpool(lambda: adapters.embed(target.conn, inputs, model=target.model,
                                                                    dimensions=parsed["dimensions"], timeout=UPSTREAM_TIMEOUT_S))
        except ModelCallError as e:
            raise upstream_error(e)
        rec.mark("last_token", started)
        rec.usage(result)
        _resp, ahits = await run_in_threadpool(guard_answer, caller, call, None)
        rec.hits += ahits
        rec.mark("output_guardrails", started)
    except GatewayError as e:
        return _failed(e, caller, target, rec, rid, started)
    b64 = parsed["encoding_format"] == "base64"
    data = [{"object": "embedding", "index": i,
             "embedding": base64.b64encode(struct.pack(f"<{len(v)}f", *v)).decode() if b64 else v}
            for i, v in enumerate(result["vectors"])]
    rec.reply_body = {"vectors": len(data), "dimensions": len(result["vectors"][0]) if result["vectors"] else 0}
    n = rec.tokens_in or 0
    return _send(JSONResponse({"object": "list", "data": data, "model": target.route_name,
                               "usage": {"prompt_tokens": n, "total_tokens": n}}, headers={"X-Request-Id": rid}),
                 caller, target, rec, started)


def _try(fn, body):
    try:
        return fn(body), None
    except GatewayError as e:
        return None, e


async def chat(authorization: Optional[str], request_slug: Optional[str], user_ref: Optional[str], body: Any):
    rid, started, rec = new_rid(), time.monotonic(), Rec("chat")
    created = int(time.time())
    caller = target = None
    try:
        parsed, perr = _try(parse_chat, body)
        rec.stream = bool(parsed and parsed["stream"])
        rec.route_name = body.get("model") if isinstance(body, dict) and isinstance(body.get("model"), str) else None
        if parsed:
            rec.request_body = {"messages": parsed["messages"], **({"tools": parsed["tools"]} if parsed["tools"] else {})}
        caller, target = await run_in_threadpool(open_call, authorization, request_slug, "chat/completions",
                                                 parsed["model"] if parsed else None, rid,
                                                 user_ref or (parsed or {}).get("user"))
        if perr:
            raise perr
        rec.guardrail_mode = "enforced"
        call, msgs, tools, hits = await run_in_threadpool(guard_prompt, caller, parsed["messages"], target.model,
                                                          parsed["tools"])
        rec.hits = hits
        rec.mark("input_guardrails", started)
        kw = dict(model=target.model, temperature=parsed["temperature"], max_tokens=parsed["max_tokens"], tools=tools)
        if not parsed["stream"]:
            return await _chat_once(caller, target, rec, call, msgs, kw, rid, created, started)
        if await run_in_threadpool(answer_rules_enforced, caller.slug):
            return await _chat_buffered(caller, target, rec, call, msgs, kw, rid, created, started, parsed["include_usage"])
        return await _chat_passthrough(caller, target, rec, call, msgs, kw, rid, created, started, parsed["include_usage"])
    except GatewayError as e:
        if e.error_class == "guardrail_blocked" and rec.marks.get("last_token") is not None:
            rec.reply_body = {"blocked": True}      # a blocked answer is not kept: it held what a rule stopped
        return _failed(e, caller, target, rec, rid, started)


async def _chat_once(caller, target, rec, call, msgs, kw, rid, created, started):
    rec.mark("upstream_sent", started)
    try:
        result = await run_in_threadpool(lambda: adapters.chat(target.conn, msgs, timeout=UPSTREAM_TIMEOUT_S, **kw))
    except ModelCallError as e:
        raise upstream_error(e)
    rec.mark("first_token", started)
    rec.mark("last_token", started)
    rec.usage(result)
    out, ahits = await run_in_threadpool(guard_answer, caller, call, _completion(rid, created, target.route_name, result))
    rec.hits += ahits
    rec.mark("output_guardrails", started)
    rec.reply_body = _reply_of(out)
    return _send(JSONResponse(_chat_json(out, result), headers={"X-Request-Id": rid}), caller, target, rec, started)


async def _collect(target, msgs, kw, rec: Rec, started: float) -> Dict[str, Any]:
    done: Dict[str, Any] = {}
    try:
        async for ev in adapters.chat(target.conn, msgs, stream=True, timeout=UPSTREAM_TIMEOUT_S, **kw):
            if ev["type"] == "done":
                done = ev
            else:
                rec.mark("first_token", started)
    except ModelCallError as e:
        raise upstream_error(e)
    rec.mark("last_token", started)
    return done


async def _chat_buffered(caller, target, rec, call, msgs, kw, rid, created, started, include_usage):
    rec.guardrail_mode = "buffered"
    rec.mark("upstream_sent", started)
    result = await _collect(target, msgs, kw, rec, started)
    rec.usage(result)
    out, ahits = await run_in_threadpool(guard_answer, caller, call, _completion(rid, created, target.route_name, result))
    rec.hits += ahits
    rec.mark("output_guardrails", started)
    rec.reply_body = _reply_of(out)
    chunks = _buffered_chunks(rid, created, target.route_name, out, result, include_usage)
    rec.ttft_ms = _elapsed(started)    # the app's first token arrives with the whole answer
    return _send(StreamingResponse(iter(chunks), media_type="text/event-stream",
                                   headers={"X-Request-Id": rid, "Cache-Control": "no-cache"}), caller, target, rec, started)


async def _chat_passthrough(caller, target, rec, call, msgs, kw, rid, created, started, include_usage):
    rec.guardrail_mode = "observed"
    rec.mark("upstream_sent", started)
    agen = adapters.chat(target.conn, msgs, stream=True, timeout=UPSTREAM_TIMEOUT_S, **kw)
    try:
        first = await agen.__anext__()          # connect / HTTP errors still answer as a proper error status
    except ModelCallError as e:
        raise upstream_error(e)
    route = target.route_name

    async def body():
        final: Dict[str, Any] = {}
        ev: Optional[Dict[str, Any]] = first
        try:
            yield _chunk(rid, created, route, {"role": "assistant", "content": ""})
            while ev is not None:
                if ev["type"] == "delta":
                    rec.ttft_ms = rec.ttft_ms or _elapsed(started)
                    rec.mark("first_token", started)
                    yield _chunk(rid, created, route, {"content": ev["text"]})
                elif ev["type"] == "tool_call":
                    rec.ttft_ms = rec.ttft_ms or _elapsed(started)
                    rec.mark("first_token", started)
                    fn = {k: v for k, v in (("name", ev.get("name")), ("arguments", ev.get("arguments_delta"))) if v is not None}
                    yield _chunk(rid, created, route, {"tool_calls": [{"index": ev.get("index", 0), **(
                        {"id": ev["id"], "type": "function"} if ev.get("id") else {}), "function": fn}]})
                else:
                    final = ev
                    rec.mark("last_token", started)
                try:
                    ev = await agen.__anext__()
                except StopAsyncIteration:
                    ev = None
            rec.usage(final)
            rec.reply_body = _reply(final.get("text"), final.get("tool_calls"))
            for part in _tail(rid, created, route, final.get("finish_reason"), final, include_usage):
                yield part
            rec.mark("returned", started)
        except ModelCallError as e:
            err = upstream_error(e)
            rec.fail(err)
            yield _sse({"error": {"message": str(err), "type": err.kind, "param": None, "code": err.code}})
            yield b"data: [DONE]\n\n"
        except BaseException:   # the client went away (cancelled) or the server is stopping
            rec.status_code, rec.outcome, rec.error_class = 499, "error", "client_closed"
            rec.error_message = "The client closed the stream before the answer ended."
            raise
        finally:
            with anyio.CancelScope(shield=True):
                await agen.aclose()
                rec.mark("returned", started)
                rec.latency_ms = rec.marks["returned"]
                if final:
                    try:
                        _o, ahits = await run_in_threadpool(guard_answer, caller, call,
                                                            _completion(rid, created, route, final), observe=True)
                        rec.hits += ahits
                        rec.mark("output_guardrails", started)
                    except Exception:  # noqa: BLE001 - the post-hoc scan must not lose the log row
                        logger.exception("AI gateway: post-hoc answer scan failed for %s", rid)
                await run_in_threadpool(finalize, caller, target, rec)

    return StreamingResponse(body(), media_type="text/event-stream", headers={"X-Request-Id": rid, "Cache-Control": "no-cache"})
