"""One call through the customer AI gateway: key -> route -> budget and rate limit -> prompt guardrails -> the
model (grc.modules.ai_models.adapters, so the egress check always applies) -> answer guardrails -> one log row.

Guardrails use the same engine as CAIVA's own AI calls under the feature key ``customer_gateway``:
- non-stream calls and embeddings: enforced on the prompt and on the answer;
- streams while an answer-side rule blocks or redacts for this feature: the answer is buffered, checked (enforced),
  then sent as a stream;
- other streams: passed through as they arrive; the prompt is still enforced and the answer is scanned afterwards in
  observe mode (logged as "observed", nothing changed).

Failover ("If it fails, try", gap 7): a route lists backup targets (account + model). When the route's model fails
with no connection, a timeout, a 5xx or a 429 before anything was sent to the app, the next backup the calling key
may use is tried (_backups: same side only, the key's account and model ticks). Never once a stream has started.
The log row names the target that answered and keeps each failed try with its reason (attempts, failovers).

Async parts run on the event loop; every database or blocking step runs in a worker thread with its own session.
Every call with an active key ends in one log row, whatever fails (an unexpected error is logged as internal_error).
The key and the calling PC are checked before the body is parsed; a refused key or a blocked PC is counted in the
refusals table instead (one row per PC, key prefix and reason per minute: refusals.py), never a request row.
"""
from __future__ import annotations

import base64
import itertools
import json
import logging
import struct
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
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
from . import callers, content, refusals
from . import keys as K
from .limits import budget_state, check_rate, count_usage, in_flight, month_usage, settle_tokens
from .models import AiGatewayKey, AiGatewayRequest, AiGatewayReservation, AiGatewayRoute

logger = logging.getLogger(__name__)

FEATURE = "customer_gateway"
UPSTREAM_TIMEOUT_S = 300.0
# The request detail's timeline (ms since the request was received), in order.
STEPS = ("input_guardrails", "upstream_sent", "first_token", "last_token", "output_guardrails", "returned")
MAX_EMBED_INPUTS = 2048
BUFFER_MAX_CHARS = 1_000_000       # a buffered (checked-before-sent) stream holds at most this much answer text
_BILLED_ERRORS = ("upstream_timeout", "client_closed", "internal_error")   # usage estimated when the provider sent none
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


def _internal() -> GatewayError:
    return GatewayError(500, "internal_error", "The gateway failed on this request (it was logged).", kind="api_error",
                        error_class="internal_error")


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
    client_ip: Optional[str] = None   # the calling PC or server (callers.client_ip)


@dataclass
class Target:
    route_name: str
    model: str
    provider: str
    connection_id: int
    conn: Any = field(repr=False)
    max_tokens: Optional[int] = None                       # the app's max_tokens, capped by the key and the route
    reservation: Optional[Tuple[int, int, Optional[str]]] = None   # (row id, estimated tokens, Redis TPM window)
    backups: List["Target"] = field(default_factory=list, repr=False)   # usable "If it fails, try" targets, in order

    def switch_to(self, b: "Target") -> None:
        """Fail over: the call now goes to (and is logged and priced as) the backup b."""
        self.model, self.provider, self.connection_id, self.conn = b.model, b.provider, b.connection_id, b.conn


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
    est_in: int = 0                          # the prompt's estimated tokens (chars / 4)
    out_chars: int = 0                       # answer characters received (text + tool arguments)
    usage_estimated: bool = False
    attempts: List[dict] = field(default_factory=list)     # failed targets before the one that answered (failover)

    def mark(self, step: str, started: float) -> None:
        self.marks.setdefault(step, _elapsed(started))

    def fail(self, e: GatewayError) -> None:
        self.status_code, self.outcome, self.error_class = e.status, e.outcome, e.error_class
        self.error_message = str(e)[:300]
        self.hits += e.hits

    def usage(self, result: Dict[str, Any]) -> None:
        u = result.get("usage") or {}
        self.tokens_in, self.tokens_out = u.get("input"), u.get("output")
        self.out_chars = len(result.get("text") or "") + sum(len((t or {}).get("arguments") or "")
                                                            for t in result.get("tool_calls") or [])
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


def tokens_of(obj: Any) -> int:
    """A token estimate (chars / 4 of its JSON) for budgets and for calls the provider sent no usage for."""
    return (len(json.dumps(obj, ensure_ascii=False, default=str)) + 3) // 4


def _closed(rec: "Rec") -> None:
    rec.status_code, rec.outcome, rec.error_class = 499, "error", "client_closed"
    rec.error_message = "The client closed the stream before the answer ended."


def _staged(hits: List[dict], stage: str) -> List[dict]:
    return [{**h, "stage": stage} for h in hits or []]


def decision(hits: List[dict]) -> str:
    d = rails.decision_of(hits)
    return "observed" if d == "allowed" and any(h.get("action") == "observed" for h in hits) else d


# ─── request bodies ──────────────────────────────────────────────────────────

def parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw or b"null")
    except (ValueError, RecursionError):      # RecursionError: "[[[[..." nested deeper than the parser goes
        raise GatewayError(400, "invalid_json", "The request body is not valid JSON.", error_class="invalid_json")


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


_REFUSED = {"unknown_key": (401, "invalid_api_key", "Invalid API key.", "authentication_error"),
            "key_revoked": (401, "key_revoked", "This gateway key was revoked.", "authentication_error"),
            "key_expired": (401, "key_expired", "This gateway key has expired.", "authentication_error"),
            "pc_blocked": (403, "pc_blocked", "An administrator stopped gateway access from this PC.", "permission_error")}


def authenticate(authorization: Optional[str], request_slug: Optional[str], endpoint: str, rid: str,
                 user_ref: Optional[str], client_ip: Optional[str] = None) -> Caller:
    """The caller behind a presented key. A missing, malformed, unknown, revoked or expired key, or a blocked PC, is
    counted as a refusal (refusals.record; never the key, never the body) and raises GatewayError."""
    raw = K.bearer(authorization)
    slug = K.slug_of(raw)
    if slug is None or (request_slug and request_slug != slug):
        refusals.record_for(request_slug, "invalid_key", client_ip, raw, endpoint)
        raise _auth_error() if raw else _auth_error(message="Send the gateway key as 'Authorization: Bearer cvk_...'.")
    db = K.open_session(slug)
    if db is None:
        raise _auth_error()
    try:
        k = K.find(db, raw)
        tenant_id = k.tenant_id if k is not None else K.tenant_row(db).id
        st = K.state(k) if k is not None else None
        reason = ("pc_blocked" if refusals.is_blocked(db, slug, tenant_id, client_ip)
                  else "unknown_key" if k is None else None if st == "active" else f"key_{st}")
        if reason:
            refusals.record(db, slug, tenant_id, reason, client_ip, refusals.prefix_of(raw), k.id if k else None, endpoint)
            status, code, message, kind = _REFUSED[reason]
            raise GatewayError(status, code, message, kind=kind, error_class=code)
        return Caller(rid=rid, slug=slug, tenant_id=k.tenant_id, key_id=k.id, key_name=k.name, app_tag=k.app_tag,
                      tpm_limit=k.tpm_limit, user_ref=(user_ref or None) and user_ref[:200], endpoint=endpoint,
                      capture=k.capture is not False, client_ip=client_ip)
    finally:
        db.close()


def admit(c: Caller, route_name: str, *, embeddings: bool = False, prompt_tokens: int = 0,
          max_tokens: Optional[int] = None) -> Target:
    """Route, allow-list and connection; then, under the key's row lock, the in-flight cap, the budget and the rate
    limit, and a reservation of the call's estimate. Raises GatewayError (with .caller, and .target once the route
    is known)."""
    db = K.open_session(c.slug)
    try:
        if db is None:
            raise _auth_error()
        return _admit(db, c, route_name, embeddings, prompt_tokens, max_tokens)
    except GatewayError as e:
        e.caller = c
        raise
    finally:
        if db is not None:
            db.rollback()
            db.close()


def _admit(db, c: Caller, route_name: str, embeddings: bool, prompt_tokens: int, max_tokens: Optional[int]) -> Target:
    from grc.modules.ai_models.service import get as get_connection
    k = db.query(AiGatewayKey).filter(AiGatewayKey.id == c.key_id).with_for_update().one()   # one admission per key at a time
    route = db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == k.tenant_id,
                                            AiGatewayRoute.name == route_name).first()
    if route is None or not route.enabled:
        raise GatewayError(404, "model_not_found", f"The model '{route_name}' does not exist on this gateway.",
                           kind="not_found_error", param="model", error_class="route_not_found")
    if k.allowed_routes is not None and route.name not in k.allowed_routes:
        raise GatewayError(403, "model_not_allowed", f"This key may not use the model '{route.name}'.",
                           kind="permission_error", param="model", error_class="route_not_allowed")
    if k.connection_id is not None and route.connection_id != k.connection_id:   # a key spends one account only
        raise GatewayError(403, "model_on_other_account", f"This key is for {_account_name(db, k)}; the model "
                           f"'{route.name}' is on another account.", kind="permission_error", param="model",
                           error_class="route_other_account")
    conn = get_connection(db, k.tenant_id, route.connection_id)
    if conn is None:
        raise GatewayError(502, "route_misconfigured", f"The route '{route.name}' has no model connection.",
                           kind="api_error", error_class="route_misconfigured")
    if embeddings and conn.provider == "anthropic":
        raise _bad(f"The route '{route.name}' goes to Anthropic, which has no embeddings API.", "model",
                   "unsupported_model")
    caps = [v for v in (k.max_output_tokens, route.max_output_tokens) if v]
    out = min([max_tokens, *caps]) if max_tokens else min(caps, default=None)
    target = spread(route, Target(route.name, route.model, conn.provider, conn.id, conn, max_tokens=out,
                                  backups=_backups(db, k, route, conn, embeddings)))
    now = datetime.utcnow()
    calls, held_tokens, held_usd = in_flight(db, k, now)
    if k.max_concurrent and calls >= k.max_concurrent:
        raise _with_target(GatewayError(429, "concurrency_limit_exceeded",
                                        f"This key already has {calls} calls in flight, its limit.", kind="rate_limit_error",
                                        retry_after=1, error_class="concurrency_limited"), target)
    if k.budget_mode == "block" and (k.budget_tokens or k.budget_usd):
        used = month_usage(db, k.tenant_id, [k.id], now).get(k.id, {})
        held = {"tokens": used.get("tokens", 0) + held_tokens, "cost_usd": used.get("cost_usd", 0.0) + held_usd}
        if budget_state(k, held)["exceeded"]:
            raise _with_target(GatewayError(429, "budget_exceeded", "This key has used its monthly budget.",
                                            kind="insufficient_quota", error_class="budget_exceeded"), target)
    est = prompt_tokens + (out or 0)
    wait, window = check_rate(db, c.slug, k, est, (calls, held_tokens))
    if wait is not None:
        raise _with_target(GatewayError(429, "rate_limit_exceeded", "This key is over its per-minute limit.",
                                        kind="rate_limit_error", retry_after=wait, error_class="rate_limited"), target)
    usd = pricing.cost_usd(target.provider, target.model, {"input": prompt_tokens, "output": out or 0},
                           pricing.tenant_overrides(db, k.tenant_id), by_name=True) or 0.0
    resv = AiGatewayReservation(tenant_id=k.tenant_id, key_id=k.id, request_id=c.rid, tokens=est, cost_usd=usd,
                                window=window, created_at=now)
    db.add(resv)
    db.flush()
    target.reservation = (resv.id, est, window)
    for c in {id(x): x for x in (conn, *(b.conn for b in target.backups))}.values():
        db.expunge(c)           # the adapter reads it after this session is closed
    db.commit()
    return target


BALANCE_MODES = ("off", "even", "fastest")
# shortcut: turns and speeds are kept in this process (production runs one backend process); with several workers each
# keeps its own, which still spreads calls, just not in strict turns. Move to Redis if workers are added.
_turns: Dict[Tuple[int, int], "itertools.count"] = {}
_speed_ms: Dict[Tuple[int, str], float] = {}     # (connection id, model) -> smoothed time to answer
SPEED_WEIGHT = 0.3                               # weight of the newest call in the smoothed time


def spread(route: AiGatewayRoute, target: Target) -> Target:
    """Load balancing: the first try goes to the route's model or one of its usable backups, by turns ("even") or the
    quickest lately ("fastest"; one never timed yet goes first, so each gets measured). The others stay the failover
    order. Only targets failover may use are in the pool, so the side, key and embeddings rules hold."""
    mode = route.balance or "off"
    if mode == "off" or not target.backups:
        return target
    pool = [replace(target, backups=[]), *target.backups]
    if mode == "even":
        n = next(_turns.setdefault((route.tenant_id, route.id), itertools.count())) % len(pool)
        pool = pool[n:] + pool[:n]
    else:
        pool = sorted(pool, key=lambda t: _speed_ms.get((t.connection_id, t.model), 0.0))
    first = pool[0]
    return replace(target, model=first.model, provider=first.provider, connection_id=first.connection_id,
                   conn=first.conn, backups=pool[1:])


def note_speed(t: Target, ms: int) -> None:
    key = (t.connection_id, t.model)
    old = _speed_ms.get(key)
    _speed_ms[key] = ms if old is None else old + SPEED_WEIGHT * (ms - old)


def _backups(db, k: AiGatewayKey, route: AiGatewayRoute, conn, embeddings: bool) -> List[Target]:
    """The route's "If it fails, try" targets this key may use, in order. Checked here on every call, not only when
    saved (owner rule: CAIVA's own model and the organization's own accounts are never mixed, failover included):
    - same side as the route's account: CAIVA's own model only backs up CAIVA's own model, own accounts own accounts;
    - a key bound to one account spends only that account (so its backups are other models of that account);
    - the target is the account + model of an enabled route, and a key limited to some models must have one ticked;
    - embeddings only fail over to the same model (another model's vectors don't fit the caller's index), never to
      Anthropic (no embeddings API)."""
    from grc.modules.ai_models.models import CAIVA_SOURCE
    from grc.modules.ai_models.service import get as get_connection
    out: List[Target] = []
    seen = {(route.connection_id, route.model)}
    for fb in route.fallbacks or []:
        cid, model = (fb.get("connection_id"), fb.get("model")) if isinstance(fb, dict) else (None, None)
        if (cid, model) in seen or not isinstance(cid, int) or not isinstance(model, str):
            continue
        seen.add((cid, model))
        if k.connection_id is not None and cid != k.connection_id:
            continue
        names = {n for (n,) in db.query(AiGatewayRoute.name).filter(
            AiGatewayRoute.tenant_id == k.tenant_id, AiGatewayRoute.connection_id == cid, AiGatewayRoute.model == model,
            AiGatewayRoute.enabled.is_(True))}
        if not names or (k.allowed_routes is not None and not names & set(k.allowed_routes)):
            continue
        c = get_connection(db, k.tenant_id, cid)
        if c is None or (c.source == CAIVA_SOURCE) != (conn.source == CAIVA_SOURCE) or (
                embeddings and (c.provider == "anthropic" or model != route.model)):
            continue
        out.append(Target(route.name, model, c.provider, c.id, c))
    return out


RETRY_KINDS = ("network", "timeout", "rate_limited", "upstream")   # no connection, timeout, 429, the provider's 5xx


def retryable(e: ModelCallError) -> bool:
    """A failure another target may not share. A bad request, a refused key or an unknown model would fail anywhere."""
    return e.kind in RETRY_KINDS or e.status == 429 or (e.status or 0) >= 500


async def _failover(target: Target, rec: "Rec", attempt):
    """await attempt() against target; on a retryable failure, switch target to its next backup and try again. Only
    called before anything was sent to the app. Each failed try that led to another goes into rec.attempts; the last
    failure is raised as the call's error."""
    backups = list(target.backups)
    while True:
        t0 = time.monotonic()
        try:
            out = await attempt()
            note_speed(target, _elapsed(t0))
            return out
        except ModelCallError as e:
            if not backups or not retryable(e):
                raise upstream_error(e)
            rec.attempts.append({"connection_id": target.connection_id, "provider": target.provider,
                                 "model": target.model, "error_class": f"upstream_{e.kind}", "status": e.status,
                                 "message": str(e)[:200], "ms": _elapsed(t0)})
            logger.info("AI gateway: %s failed over from %s (%s)", rec.endpoint, target.model, e.kind)
            target.switch_to(backups.pop(0))


def _account_name(db, k: AiGatewayKey) -> str:
    from grc.modules.ai_models.models import CAIVA_SOURCE
    from grc.modules.ai_models.service import get as get_connection
    c = get_connection(db, k.tenant_id, k.connection_id)
    return ("an AI account that was removed" if c is None else "CAIVA's own model" if c.source == CAIVA_SOURCE
            else f"your AI account \"{c.name}\"")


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

def _estimate(rec: Rec) -> None:
    """The provider sent no usage (it gave none, the call timed out or the client left): count chars / 4 for a
    call it probably billed, so tokens and cost are not left blank."""
    if rec.tokens_in is not None or "upstream_sent" not in rec.marks:
        return
    if rec.outcome == "error" and not rec.out_chars and rec.error_class not in _BILLED_ERRORS:
        return
    rec.tokens_in, rec.tokens_out, rec.usage_estimated = rec.est_in, (rec.out_chars + 3) // 4, True


def _timeline(marks: Dict[str, int]) -> Optional[Dict[str, int]]:
    """The steps in the order they happened (STEPS order on ties)."""
    return dict(sorted(((k, marks[k]) for k in STEPS if k in marks), key=lambda kv: kv[1])) or None


def _pii_redacted(slug: str) -> bool:
    """True when the PII rule redacts gateway traffic: the stored copy is then PII-masked whatever the tenant's
    capture setting says (a refused prompt is stored as sent, before the rule ran)."""
    row = applies(gateway.tenant_settings(slug)[0], "pii", FEATURE)
    return bool(row and row.get("mode") == "redact")


def finalize(c: Optional[Caller], t: Optional[Target], rec: Rec) -> None:
    """Write the request's log row (and its captured prompt and reply), add it to the key's month counter, release
    its reservation, settle its tokens for the rate limit, run the alert checks. Runs after the answer went out.
    Never raises."""
    if c is None:            # a refused key: counted by refusals.record, not logged here
        return
    db = None
    try:
        db = K.open_session(c.slug)
        if db is None:
            return
        host_id = callers.host_of(db, c.slug, c.tenant_id, c.client_ip)    # first: it may roll the session back
        now = datetime.utcnow()
        _estimate(rec)
        tenant = K.tenant_row(db)
        cost = basis = None
        if t is not None and rec.tokens_in is not None:
            overrides = pricing.tenant_overrides(db, c.tenant_id)
            cost = pricing.cost_usd(t.provider, t.model, {"input": rec.tokens_in, "output": rec.tokens_out or 0},
                                    overrides, raw_model=rec.upstream_model, by_name=True)
            if cost is not None:
                basis = pricing.call_price(t.provider, t.model, overrides, rec.upstream_model, by_name=True)["set_by"]
        cfg = K.settings_of(tenant)
        row = AiGatewayRequest(
            tenant_id=c.tenant_id, request_id=c.rid, created_at=now, endpoint=rec.endpoint, key_id=c.key_id,
            key_name=c.key_name, app_tag=c.app_tag, user_ref=c.user_ref, client_ip=c.client_ip, host_asset_id=host_id,
            route_name=t.route_name if t else (rec.route_name or None) and rec.route_name[:100],
            connection_id=t.connection_id if t else None, provider=t.provider if t else None,
            model=t.model if t else None, upstream_model=(rec.upstream_model or None) and rec.upstream_model[:200],
            stream=rec.stream, status_code=rec.status_code, outcome=rec.outcome, error_class=rec.error_class,
            error_message=rec.error_message, tokens_in=rec.tokens_in, tokens_out=rec.tokens_out,
            usage_estimated=rec.usage_estimated, cost_usd=cost, cost_basis=basis, latency_ms=rec.latency_ms,
            ttft_ms=rec.ttft_ms,
            guardrail_mode=rec.guardrail_mode, guardrail_decision=decision(rec.hits) if rec.guardrail_mode else None,
            guardrail_hits=rec.hits or None, finish_reason=rec.finish_reason, timings=_timeline(rec.marks),
            attempts=rec.attempts or None, failovers=len(rec.attempts))
        db.add(row)
        tokens = (rec.tokens_in or 0) + (rec.tokens_out or 0)
        count_usage(db, c.tenant_id, c.key_id, tokens, cost or 0.0, now)
        resv = t.reservation if t is not None else None
        if resv:
            db.query(AiGatewayReservation).filter(AiGatewayReservation.id == resv[0]).delete(synchronize_session=False)
        if cfg["capture"] and c.capture and rec.request_body is not None:
            db.flush()
            content.store(db, row, rec.request_body, rec.reply_body, pii=cfg["pii_mask"] or _pii_redacted(c.slug))
        db.query(AiGatewayKey).filter(AiGatewayKey.id == c.key_id).update({"last_used_at": now},
                                                                         synchronize_session=False)
        db.commit()
        settle_tokens(c.slug, c.key_id, c.tpm_limit, resv[2] if resv else None, resv[1] if resv else 0, tokens)
        from .alerts import after_call
        after_call(db, c.key_id, failed=rec.outcome == "error", failed_over=bool(rec.attempts), route=row.route_name,
                   now=now)
    except Exception:  # noqa: BLE001 - logging must never turn an answer into an error
        logger.exception("AI gateway: could not log request %s", c.rid)
        if db is not None:
            db.rollback()
    finally:
        if db is not None:
            db.close()


# ─── endpoints' bodies (event loop) ──────────────────────────────────────────

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}     # nginx: do not buffer the stream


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


def _crashed(caller, target, rec: Rec, rid: str, started: float):
    logger.exception("AI gateway: request %s failed", rid)
    return _failed(_internal(), caller, target, rec, rid, started)


def _route_of(body: Any) -> Optional[str]:
    return body.get("model") if isinstance(body, dict) and isinstance(body.get("model"), str) else None


def _user_of(caller: Caller, user: Optional[str]) -> None:
    if not caller.user_ref and user:
        caller.user_ref = user[:200]


async def models(authorization: Optional[str], request_slug: Optional[str], user_ref: Optional[str],
                 client_ip: Optional[str] = None):
    rid, started, rec = new_rid(), time.monotonic(), Rec("models")
    caller = None
    try:
        caller = await run_in_threadpool(authenticate, authorization, request_slug, "models", rid, user_ref,
                                         client_ip)
        data = await run_in_threadpool(_allowed_routes, caller)
    except GatewayError as e:
        return _failed(e, caller, None, rec, rid, started)
    except Exception:  # noqa: BLE001 - every call with a known key ends in a log row
        return _crashed(caller, None, rec, rid, started)
    return _send(JSONResponse({"object": "list", "data": data}, headers={"X-Request-Id": rid}), caller, None, rec, started)


def _allowed_routes(c: Caller) -> List[dict]:
    db = K.open_session(c.slug)
    try:
        k = db.get(AiGatewayKey, c.key_id)
        rows = (db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == c.tenant_id, AiGatewayRoute.enabled.is_(True))
                .order_by(AiGatewayRoute.name).all())
        return [{"id": r.name, "object": "model", "created": int((r.created_at or datetime.utcnow()).timestamp()),
                 "owned_by": "caiva-gateway"} for r in rows
                if (k.allowed_routes is None or r.name in k.allowed_routes)
                and (k.connection_id is None or r.connection_id == k.connection_id)]
    finally:
        db.close()


async def embeddings(authorization: Optional[str], request_slug: Optional[str], user_ref: Optional[str], raw: bytes,
                     client_ip: Optional[str] = None):
    rid, started, rec = new_rid(), time.monotonic(), Rec("embeddings")
    caller = target = None
    try:
        caller = await run_in_threadpool(authenticate, authorization, request_slug, "embeddings", rid, user_ref,
                                         client_ip)
        body = parse_json(raw)
        rec.route_name = _route_of(body)
        parsed = parse_embeddings(body)
        _user_of(caller, parsed["user"])
        rec.request_body = {"input": parsed["inputs"]}
        rec.est_in = tokens_of(parsed["inputs"])
        target = await run_in_threadpool(lambda: admit(caller, parsed["model"], embeddings=True, prompt_tokens=rec.est_in))
        rec.guardrail_mode = "enforced"
        call, msgs, _tools, hits = await run_in_threadpool(
            guard_prompt, caller, [{"role": "user", "content": t} for t in parsed["inputs"]], target.model)
        rec.hits = hits
        rec.mark("input_guardrails", started)
        inputs = [m["content"] for m in msgs]
        rec.request_body = {"input": inputs}
        rec.mark("upstream_sent", started)
        with _scope(caller):     # the scope makes the adapter keep this call on AI usage under the gateway
            result = await _failover(target, rec, lambda: run_in_threadpool(lambda: adapters.embed(
                target.conn, inputs, model=target.model, dimensions=parsed["dimensions"], timeout=UPSTREAM_TIMEOUT_S)))
        rec.mark("last_token", started)
        rec.usage(result)
        _resp, ahits = await run_in_threadpool(guard_answer, caller, call, None)
        rec.hits += ahits
        rec.mark("output_guardrails", started)
        b64 = parsed["encoding_format"] == "base64"
        data = [{"object": "embedding", "index": i,
                 "embedding": base64.b64encode(struct.pack(f"<{len(v)}f", *v)).decode() if b64 else v}
                for i, v in enumerate(result["vectors"])]
    except GatewayError as e:
        return _failed(e, caller, target, rec, rid, started)
    except Exception:  # noqa: BLE001 - every call with a known key ends in a log row
        return _crashed(caller, target, rec, rid, started)
    rec.reply_body = {"vectors": len(data), "dimensions": len(result["vectors"][0]) if result["vectors"] else 0}
    n = rec.tokens_in or 0
    return _send(JSONResponse({"object": "list", "data": data, "model": target.route_name,
                               "usage": {"prompt_tokens": n, "total_tokens": n}}, headers={"X-Request-Id": rid}),
                 caller, target, rec, started)


async def chat(authorization: Optional[str], request_slug: Optional[str], user_ref: Optional[str], raw: bytes,
               client_ip: Optional[str] = None):
    rid, started, rec = new_rid(), time.monotonic(), Rec("chat")
    created = int(time.time())
    caller = target = None
    try:
        caller = await run_in_threadpool(authenticate, authorization, request_slug, "chat/completions", rid,
                                         user_ref, client_ip)
        body = parse_json(raw)
        rec.route_name = _route_of(body)
        parsed = parse_chat(body)
        rec.stream = parsed["stream"]
        _user_of(caller, parsed["user"])
        rec.request_body = {"messages": parsed["messages"], **({"tools": parsed["tools"]} if parsed["tools"] else {})}
        rec.est_in = tokens_of(rec.request_body)
        target = await run_in_threadpool(lambda: admit(caller, parsed["model"], prompt_tokens=rec.est_in,
                                                       max_tokens=parsed["max_tokens"]))
        rec.guardrail_mode = "enforced"
        call, msgs, tools, hits = await run_in_threadpool(guard_prompt, caller, parsed["messages"], target.model,
                                                          parsed["tools"])
        rec.hits = hits
        rec.mark("input_guardrails", started)
        rec.request_body = {"messages": msgs, **({"tools": tools} if tools else {})}   # what the provider got
        kw = dict(temperature=parsed["temperature"], max_tokens=target.max_tokens, tools=tools)   # model: target's
        if not parsed["stream"]:
            return await _chat_once(caller, target, rec, call, msgs, kw, rid, created, started)
        if await run_in_threadpool(answer_rules_enforced, caller.slug):
            return await _chat_buffered(caller, target, rec, call, msgs, kw, rid, created, started, parsed["include_usage"])
        return await _chat_passthrough(caller, target, rec, call, msgs, kw, rid, created, started, parsed["include_usage"])
    except GatewayError as e:
        if e.error_class == "guardrail_blocked" and rec.marks.get("last_token") is not None:
            rec.reply_body = {"blocked": True}      # a blocked answer is not kept: it held what a rule stopped
        return _failed(e, caller, target, rec, rid, started)
    except Exception:  # noqa: BLE001 - every call with a known key ends in a log row
        return _crashed(caller, target, rec, rid, started)


async def _chat_once(caller, target, rec, call, msgs, kw, rid, created, started):
    rec.mark("upstream_sent", started)
    with _scope(caller):
        result = await _failover(target, rec, lambda: run_in_threadpool(lambda: adapters.chat(
            target.conn, msgs, model=target.model, timeout=UPSTREAM_TIMEOUT_S, **kw)))
    rec.mark("first_token", started)
    rec.mark("last_token", started)
    rec.usage(result)
    out, ahits = await run_in_threadpool(guard_answer, caller, call, _completion(rid, created, target.route_name, result))
    rec.hits += ahits
    rec.mark("output_guardrails", started)
    rec.reply_body = _reply_of(out)
    return _send(JSONResponse(_chat_json(out, result), headers={"X-Request-Id": rid}), caller, target, rec, started)


async def _collect(target, msgs, kw, rec: Rec, started: float) -> Dict[str, Any]:
    """The whole answer of one target (raises ModelCallError: nothing was sent to the app, so _failover may retry)."""
    done: Dict[str, Any] = {}
    rec.out_chars = 0                # a failed-over try starts the count again
    agen = adapters.chat(target.conn, msgs, model=target.model, stream=True, timeout=UPSTREAM_TIMEOUT_S, **kw)
    try:
        async for ev in agen:
            if ev["type"] == "done":
                done = ev
                continue
            rec.mark("first_token", started)
            rec.out_chars += len(ev.get("text") or "") + len(ev.get("arguments_delta") or "")
            if rec.out_chars > BUFFER_MAX_CHARS:
                raise GatewayError(502, "answer_too_large", f"The model's answer passed {BUFFER_MAX_CHARS:,} characters, "
                                   "the most the gateway holds to check an answer before sending it.",
                                   kind="api_error", error_class="answer_too_large")
    finally:
        await agen.aclose()
    rec.mark("last_token", started)
    return done


async def _chat_buffered(caller, target, rec, call, msgs, kw, rid, created, started, include_usage):
    rec.guardrail_mode = "buffered"
    rec.mark("upstream_sent", started)
    with _scope(caller):            # the stream takes the scope when it is opened, inside _collect
        result = await _failover(target, rec, lambda: _collect(target, msgs, kw, rec, started))
    rec.usage(result)
    out, ahits = await run_in_threadpool(guard_answer, caller, call, _completion(rid, created, target.route_name, result))
    rec.hits += ahits
    rec.mark("output_guardrails", started)
    rec.reply_body = _reply_of(out)
    chunks = _buffered_chunks(rid, created, target.route_name, out, result, include_usage)
    rec.ttft_ms = _elapsed(started)    # the app's first token arrives with the whole answer
    return _send(StreamingResponse(iter(chunks), media_type="text/event-stream", headers={"X-Request-Id": rid, **SSE_HEADERS}),
                 caller, target, rec, started)


async def _chat_passthrough(caller, target, rec, call, msgs, kw, rid, created, started, include_usage):
    rec.guardrail_mode = "observed"
    rec.mark("upstream_sent", started)

    async def open_stream():
        with _scope(caller):
            gen = adapters.chat(target.conn, msgs, model=target.model, stream=True, timeout=UPSTREAM_TIMEOUT_S, **kw)
        return gen, await gen.__anext__()

    # connect / HTTP errors before the first event still answer as a proper error status, and may fail over; once
    # the body below starts sending, a failure ends the stream with an error event and never fails over
    agen, first = await _failover(target, rec, open_stream)
    route = target.route_name
    state: Dict[str, Any] = {"final": {}, "ended": False, "cleaned": False}

    async def cleanup():
        """Close the upstream stream, scan the answer, write the log row. Exactly once: from the body's finally,
        or from the response's background task when the client left before the body started (no finally then)."""
        if state["cleaned"]:
            return
        state["cleaned"] = True
        with anyio.CancelScope(shield=True):
            if not state["ended"] and rec.error_class is None:
                _closed(rec)
            try:
                await agen.aclose()
            except Exception:  # noqa: BLE001 - the row matters more than a clean close
                logger.warning("AI gateway: closing the upstream stream of %s failed", rid, exc_info=True)
            rec.mark("returned", started)
            rec.latency_ms = rec.marks["returned"]
            final = state["final"]
            if final:
                try:
                    _o, ahits = await run_in_threadpool(guard_answer, caller, call,
                                                        _completion(rid, created, route, final), observe=True)
                    rec.hits += ahits
                    rec.mark("output_guardrails", started)
                except Exception:  # noqa: BLE001 - the post-hoc scan must not lose the log row
                    logger.exception("AI gateway: post-hoc answer scan failed for %s", rid)
            await run_in_threadpool(finalize, caller, target, rec)

    async def body():
        ev: Optional[Dict[str, Any]] = first
        try:
            yield _chunk(rid, created, route, {"role": "assistant", "content": ""})
            while ev is not None:
                if ev["type"] == "delta":
                    rec.ttft_ms = rec.ttft_ms or _elapsed(started)
                    rec.mark("first_token", started)
                    rec.out_chars += len(ev.get("text") or "")
                    yield _chunk(rid, created, route, {"content": ev["text"]})
                elif ev["type"] == "tool_call":
                    rec.ttft_ms = rec.ttft_ms or _elapsed(started)
                    rec.mark("first_token", started)
                    rec.out_chars += len(ev.get("arguments_delta") or "")
                    fn = {k: v for k, v in (("name", ev.get("name")), ("arguments", ev.get("arguments_delta"))) if v is not None}
                    yield _chunk(rid, created, route, {"tool_calls": [{"index": ev.get("index", 0), **(
                        {"id": ev["id"], "type": "function"} if ev.get("id") else {}), "function": fn}]})
                else:
                    state["final"] = ev
                    rec.mark("last_token", started)
                try:
                    ev = await agen.__anext__()
                except StopAsyncIteration:
                    ev = None
            final = state["final"]
            rec.usage(final)
            rec.reply_body = _reply(final.get("text"), final.get("tool_calls"))
            for part in _tail(rid, created, route, final.get("finish_reason"), final, include_usage):
                yield part
            state["ended"] = True
            rec.mark("returned", started)
        except ModelCallError as e:
            err = upstream_error(e)
            rec.fail(err)
            state["ended"] = True
            yield _sse({"error": {"message": str(err), "type": err.kind, "param": None, "code": err.code}})
            yield b"data: [DONE]\n\n"
        except Exception:  # noqa: BLE001 - logged as internal_error; the client gets an error event
            logger.exception("AI gateway: stream %s failed", rid)
            err = _internal()
            rec.fail(err)
            state["ended"] = True
            yield _sse({"error": {"message": str(err), "type": err.kind, "param": None, "code": err.code}})
            yield b"data: [DONE]\n\n"
        except BaseException:   # the client went away (cancelled) or the server is stopping
            _closed(rec)
            raise
        finally:
            await cleanup()

    return StreamingResponse(body(), media_type="text/event-stream", headers={"X-Request-Id": rid, **SSE_HEADERS},
                             background=BackgroundTask(cleanup))
