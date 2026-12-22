"""The AI gateway: every chat-completion call in the backend passes through ``begin`` / ``finish`` / ``fail``.

Wired once into the OpenAI SDK shim in ``grc/config.py`` (``Completions.create`` sync + async), so every call
site - present and future - is covered without editing it; the feature name comes from an explicit
``usage_scope(feature_key=...)`` or from the calling file (``catalog.FEATURES``). Pentest code is passed
through untouched (``catalog.PASSTHROUGH_PATHS``).

Failure rule: if a check itself crashes while a guardrail that hides or blocks is on, the call is stopped
(fail closed); otherwise the crash is recorded and the call goes ahead.
"""
from __future__ import annotations

import logging
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import policy, rails
from .catalog import FEATURE_KEYS, PASSTHROUGH_PATHS, feature_for_path
from .settings import applies, default_settings, is_bank_tenant, resolve

logger = logging.getLogger(__name__)

_nested: ContextVar[bool] = ContextVar("ai_gateway_nested", default=False)
_last: ContextVar[Optional[dict]] = ContextVar("ai_gateway_last", default=None)
_cache: Dict[str, Tuple[float, Dict[str, Any], bool]] = {}
_cache_lock = threading.Lock()
_tables_ready: set = set()
SETTINGS_TTL = 30.0
_CLOSING_KEYS = ("pii", "secrets", "injection", "leak")


class GuardrailBlocked(RuntimeError):
    """Raised instead of calling (or returning) the model. Feature code treats it like any AI failure."""

    def __init__(self, guardrail: str, reason: str):
        super().__init__(f"AI guardrail '{guardrail}' stopped this request: {reason}")
        self.guardrail, self.reason = guardrail, reason


@dataclass
class Call:
    feature: str
    callsite: str
    ctx: Any
    settings: Dict[str, Any]
    model: Optional[str] = None
    response_format: Any = None
    stream: bool = False
    seen_text: str = ""            # what the model received from the user side (after redaction)
    system_text: str = ""
    hits: List[Dict] = field(default_factory=list)
    confidence: Optional[str] = None
    started: float = field(default_factory=time.perf_counter)
    observe: bool = False          # run and record every rule, enforce none (see begin)
    request: Any = None            # what was sent (messages, tools): kept for the call log's capture (capture.py)
    timings: Dict[str, int] = field(default_factory=dict)   # {step: ms since started}, the call log's timeline


def _mark(call: Call, step: str) -> None:
    call.timings[step] = max(0, int((time.perf_counter() - call.started) * 1000))


# ----------------------------------------------------------------------------------------- settings
def tenant_settings(slug: Optional[str]) -> Tuple[Dict[str, Any], bool]:
    """(settings, is_bank) for a tenant slug, cached briefly. No tenant -> the bank defaults (safest)."""
    if not slug:
        return default_settings(), True
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(slug)
        if hit and now - hit[0] < SETTINGS_TTL:
            return hit[1], hit[2]
    settings, bank = default_settings(), True
    try:
        from grc.db import open_tenant_session
        from grc.models import Tenant
        db = open_tenant_session(slug)
        try:
            t = db.query(Tenant).filter(Tenant.slug == slug).first() or db.query(Tenant).order_by(Tenant.id).first()
            settings, bank = resolve(t), is_bank_tenant(t)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - unreadable settings: keep the locked defaults, never weaker
        logger.exception("AI gateway: could not read guardrail settings for %s; using defaults", slug)
    with _cache_lock:
        _cache[slug] = (now, settings, bank)
    return settings, bank


def invalidate(slug: Optional[str]) -> None:
    with _cache_lock:
        _cache.pop(slug or "", None)


def last_result() -> Optional[dict]:
    """The gateway's verdict on the most recent call in this context: {decision, confidence, hits}."""
    return _last.get()


# ----------------------------------------------------------------------------------------- messages
def _texts(content: Any) -> List[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [p.get("text") or "" for p in content if isinstance(p, dict) and p.get("type") == "text"]
    return []


def _with_texts(content: Any, new: List[str]) -> Any:
    if isinstance(content, str):
        return new[0]
    it = iter(new)
    return [{**p, "text": next(it)} if isinstance(p, dict) and p.get("type") == "text" else p for p in content]


def _scan_messages(call: Call, messages: List[dict]) -> List[dict]:
    """Input rails over the user-side messages; returns new messages (redacted where a rail says redact)."""
    roles = {m.get("role") for m in messages if isinstance(m, dict)}
    checked = {"user", "tool", "function"} if roles & {"user", "tool", "function"} else roles
    call.system_text = "\n".join(t for m in messages if isinstance(m, dict) and m.get("role") in ("system", "developer")
                                 for t in _texts(m.get("content")))
    out, seen, last_user = [], [], ""
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in checked:
            out.append(m)
            continue
        new_parts = []
        for text in _texts(m.get("content")):
            call.hits.extend(rails.scan_injection(text, call.settings, call.feature, lambda t: _self_check(t)))
            red, h = rails.scan_own_rules(text, call.settings, call.feature)
            call.hits.extend(h)
            red, h = rails.scan_sensitive(red, call.settings, call.feature)
            call.hits.extend(h)
            new_parts.append(red)
            seen.append(red)
            if m.get("role") == "user":
                last_user = text
        out.append({**m, "content": _with_texts(m.get("content"), new_parts)} if new_parts else m)
    call.hits.extend(rails.scan_topic(last_user, call.settings, call.feature))
    call.seen_text = "\n".join(seen)
    return out


def _scan_tools(call: Call, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    tools = kwargs.get("tools")
    if not tools:
        return kwargs
    kept = []
    for t in tools:
        name = ((t or {}).get("function") or {}).get("name") or (t or {}).get("name") or "?"
        d = policy.decide(policy.build_input(call.settings, action="tool_call", feature=call.feature, tool=name))
        if d["allow"]:
            call.hits.extend(rails.hit(v["guardrail"], v["mode"], v["reason"]) for v in d["violations"])
            kept.append(t)
        else:   # a refused tool is taken off the offer (the call goes ahead without it)
            call.hits.append({**rails.hit("tool_allowlist", "block", f"Removed the tool \"{name}\" from the AI's options"),
                              "action": "redacted"})
    if len(kept) == len(tools):
        return kwargs
    new = {k: v for k, v in kwargs.items() if k not in ("tools", "tool_choice")}
    return {**new, "tools": kept, **({"tool_choice": kwargs["tool_choice"]} if "tool_choice" in kwargs else {})} if kept else new


# ----------------------------------------------------------------------------------------- limits
def _check_limits(call: Call) -> None:
    row = applies(call.settings, "audit", call.feature)
    limits = (row or {}).get("limits") or {}
    if not row or not any(v is not None for v in limits.values()) or not call.ctx.tenant_slug:
        return
    used = usage_totals(call.ctx.tenant_slug)
    for key, label, value in (("daily_calls", "AI calls today", used["calls_today"]),
                              ("monthly_tokens", "AI tokens this month", used["tokens_month"]),
                              ("monthly_cost_usd", "AI cost this month (USD)", used["cost_month"])):
        cap = limits.get(key)
        if cap is not None and value >= cap:
            call.hits.append(rails.hit("audit", row["mode"], f"Limit reached: {label} {value:g} of {cap:g}"))


def usage_totals(slug: str) -> Dict[str, float]:
    from sqlalchemy import func
    from grc.db import open_tenant_session
    from grc.models import AIUsageEvent
    now = datetime.utcnow()
    day, month = now.replace(hour=0, minute=0, second=0, microsecond=0), now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    from grc.services.ai_usage import CONNECTION_SOURCE
    own = AIUsageEvent.attribution_source != CONNECTION_SOURCE     # calls billed to a tenant's own key: not ours to cap
    db = open_tenant_session(slug)
    try:
        calls = db.query(func.count(AIUsageEvent.id)).filter(AIUsageEvent.occurred_at >= day, own).scalar() or 0
        tokens, cost = db.query(func.coalesce(func.sum(AIUsageEvent.total_tokens), 0),
                                func.coalesce(func.sum(AIUsageEvent.estimated_cost), 0)).filter(
            AIUsageEvent.occurred_at >= month, own).one()
        return {"calls_today": float(calls), "tokens_month": float(tokens or 0), "cost_month": float(cost or 0)}
    finally:
        db.close()


# ----------------------------------------------------------------------------------------- hooks
def begin(kwargs: Dict[str, Any], *, observe: bool = False) -> Tuple[Optional[Call], Dict[str, Any]]:
    """Input side. Returns the call handle (None = not guarded) and the kwargs to send. May raise GuardrailBlocked.

    observe=True (LLM evaluations, the customer gateway's post-hoc scans): every rule runs and is recorded as
    "observed" with what it would have done, but nothing is blocked, redacted or removed — the original kwargs go out.
    """
    if _nested.get():
        return None, kwargs
    from grc.services import ai_usage
    _module, _fn, callsite = ai_usage._callsite_attribution()
    rel = callsite.rsplit(":", 1)[0]
    if any(p in rel for p in PASSTHROUGH_PATHS):
        return None, kwargs
    ctx = ai_usage.current_context()
    feature = ctx.feature_key if ctx.feature_key in FEATURE_KEYS else feature_for_path(rel)
    call = Call(feature=feature, callsite=callsite, ctx=ctx, settings=tenant_settings(ctx.tenant_slug)[0],
                model=kwargs.get("model"), response_format=kwargs.get("response_format"), stream=bool(kwargs.get("stream")),
                observe=observe)
    try:
        _check_limits(call)
        new = {**kwargs, "messages": _scan_messages(call, list(kwargs.get("messages") or []))}
        new = _scan_tools(call, new)
    except Exception as exc:  # noqa: BLE001 - a crashed check: fail closed when a hiding/blocking rail is on
        _crashed(call, exc)
        new = kwargs
    if observe:
        _observe_only(call)
        new = kwargs
    call.request = {k: new[k] for k in ("messages", "tools") if new.get(k)}
    _mark(call, "input_guardrails")
    _stop_if_blocked(call)
    _mark(call, "upstream_sent")
    return call, new


def finish(call: Optional[Call], response: Any) -> Any:
    """Output side. Returns the (possibly redacted) response. May raise GuardrailBlocked."""
    if call is None:
        return response
    _mark(call, "last_token")
    original = response
    if call.stream:
        call.hits.append(rails.hit("audit", "log", "Streamed answer: output checks do not run on streams"))
        _record(call, "success", response)
        return response
    try:
        new_choices, changed = [], False
        for c in getattr(response, "choices", None) or []:
            msg = c.message
            for tc in getattr(msg, "tool_calls", None) or []:
                name = getattr(getattr(tc, "function", None), "name", None) or "?"
                d = policy.decide(policy.build_input(call.settings, action="tool_call", feature=call.feature, tool=name))
                call.hits.extend(rails.hit(v["guardrail"], v["mode"], v["reason"]) for v in d["violations"])
            content = msg.content if isinstance(getattr(msg, "content", None), str) else None
            call.hits.extend(rails.scan_format(content, call.response_format, bool(getattr(msg, "tool_calls", None)),
                                               call.settings, call.feature))
            if content:
                red, h = rails.scan_sensitive(content, call.settings, call.feature, output=True,
                                              seen_text=call.seen_text, system_text=call.system_text)
                call.hits.extend(h)
                call.hits.extend(rails.scan_facts(content, call.seen_text, call.settings, call.feature, _known(call)))
                if red != content:
                    changed = True
                    c = c.model_copy(update={"message": msg.model_copy(update={"content": red})})
            new_choices.append(c)
        finish_reason = getattr((getattr(response, "choices", None) or [None])[0], "finish_reason", None)
        call.confidence = rails.confidence(call.hits, finish_reason)
        conf = applies(call.settings, "confidence", call.feature)
        if conf and conf["mode"] == "warn" and call.confidence == "low":
            call.hits.append(rails.hit("confidence", "warn", "Low confidence answer"))
        if changed:
            response = response.model_copy(update={"choices": new_choices})
    except Exception as exc:  # noqa: BLE001
        _crashed(call, exc)
    if call.observe:
        _observe_only(call)
        response = original
    _mark(call, "output_guardrails")
    _stop_if_blocked(call, response)
    _record(call, "success", response)
    return response


def fail(call: Optional[Call], exc: BaseException) -> None:
    if call is not None:
        _record(call, "failed", None, error=exc)


def _crashed(call: Call, exc: BaseException) -> None:
    logger.exception("AI gateway check failed for %s", call.feature)
    closing = [k for k in _CLOSING_KEYS if (r := applies(call.settings, k, call.feature)) and r["mode"] in ("block", "redact")]
    mode = "block" if closing else "log"
    call.hits.append(rails.hit(closing[0] if closing else "audit", mode,
                               f"A guardrail check could not run ({type(exc).__name__})"))


def _observe_only(call: Call) -> None:
    """Observe mode: a rule that would block or redact is recorded as "observed" (with what it would have done)."""
    call.hits = [{**h, "action": "observed", "would": h["action"]} if h["action"] in ("blocked", "redacted") else h
                 for h in call.hits]


def _stop_if_blocked(call: Call, response: Any = None) -> None:
    blocked = [h for h in call.hits if h["action"] == "blocked"]
    _last.set({"decision": rails.decision_of(call.hits), "confidence": call.confidence, "hits": list(call.hits),
               "feature": call.feature})
    if blocked:
        _record(call, "blocked", response)
        raise GuardrailBlocked(blocked[0]["guardrail"], blocked[0]["detail"])


def _self_check(text: str) -> bool:
    """Optional NeMo `self check input` rail: one extra, recorded AI call. Only runs when turned on."""
    from grc.config import get_openai_model
    from grc.services import ai_usage
    from grc.services.openai_client import check_ai_available, get_openai_client
    from . import detectors
    if not check_ai_available():
        return False
    token = _nested.set(True)
    try:
        with ai_usage.usage_scope(module_key="ai_gateway", feature_key="guardrail_self_check"):
            r = get_openai_client().chat.completions.create(
                model=get_openai_model(), max_tokens=3, temperature=0,
                messages=[{"role": "user", "content": detectors.self_check_prompt(text)}])
        return (r.choices[0].message.content or "").strip().lower().startswith("yes")
    except Exception:  # noqa: BLE001 - an unavailable judge must not decide; the regex rail already ran
        logger.warning("AI gateway: self-check call failed", exc_info=True)
        return False
    finally:
        _nested.reset(token)


def _known(call: Call):
    def lookup(cves: List[str], ips: List[str]) -> Tuple[set, set]:
        slug = call.ctx.tenant_slug
        if not slug:
            return set(), set()
        from sqlalchemy import func
        from grc.db import open_tenant_session
        from grc.models import ITAsset, Vulnerability
        db = open_tenant_session(slug)
        try:
            kc = {r[0].upper() for r in db.query(func.upper(Vulnerability.cve_id)).filter(
                func.upper(Vulnerability.cve_id).in_(cves)).distinct()} if cves else set()
            ki = {r[0] for r in db.query(ITAsset.ip_address).filter(ITAsset.ip_address.in_(ips)).distinct()} if ips else set()
            return kc, ki
        finally:
            db.close()
    return lookup


# ----------------------------------------------------------------------------------------- policy API
def authorize_change(feature: str, approved_by: Optional[str] = None) -> Dict[str, Any]:
    """Ask the action policy whether an AI feature may apply a change itself. A refusal is recorded."""
    from grc.services import ai_usage
    ctx = ai_usage.current_context()
    settings = tenant_settings(ctx.tenant_slug)[0]
    d = policy.decide(policy.build_input(settings, action="apply_change", feature=feature, approved_by=approved_by))
    if d["violations"]:
        call = Call(feature=feature, callsite="policy", ctx=ctx, settings=settings,
                    hits=[rails.hit(v["guardrail"], v["mode"], v["reason"]) for v in d["violations"]])
        _record(call, "blocked" if not d["allow"] else "success", None, stage="policy")
    return d


# ----------------------------------------------------------------------------------------- audit
def ensure_table(db) -> None:
    bind = db.get_bind()
    key = str(getattr(bind, "url", id(bind)))
    if key not in _tables_ready:
        from .models import AICallPayload, AIGuardrailEvent
        AIGuardrailEvent.__table__.create(bind=bind, checkfirst=True)
        AICallPayload.__table__.create(bind=bind, checkfirst=True)
        try:
            from .capture import ensure_columns
            ensure_columns(bind)            # an older table (any dialect) gains the call-log columns
        except Exception:  # noqa: BLE001 - _record then stores the event without them
            logger.exception("AI gateway: could not add the call-log columns")
        _tables_ready.add(key)


def _record(call: Call, status: str, response: Any, *, error: Optional[BaseException] = None, stage: str = "call") -> None:
    if getattr(call, "_recorded", False):
        return
    call._recorded = True  # type: ignore[attr-defined]
    slug = call.ctx.tenant_slug
    if not slug:
        logger.warning("AI gateway: no tenant for %s; guardrail event not stored", call.feature)
        return
    _mark(call, {"failed": "failed", "blocked": "blocked"}.get(status, "returned"))
    try:
        from grc.db import open_tenant_session
        from grc.services.ai_usage import _estimate_cost, _extract_usage
        from . import capture
        from .models import AIGuardrailEvent
        usage = _extract_usage(response, "chat_completions")
        cost, _version = _estimate_cost(usage["response_model"] or call.model, usage)
        db = open_tenant_session(slug)
        try:
            ensure_table(db)
            row = event_row(AIGuardrailEvent, call, status, usage, cost, error, stage)
            row.trace = {"timings": dict(call.timings), "requested_model": call.model, "stream": call.stream,
                         "finish_reason": getattr((getattr(response, "choices", None) or [None])[0], "finish_reason", None)}
            db.add(row)
            try:
                db.commit()
            except Exception:  # noqa: BLE001 - e.g. the table still lacks the call-log columns: keep the event
                db.rollback()
                logger.exception("AI gateway: storing the event without the call-log fields")
                capture.insert_without_new_columns(db, row)
                db.commit()
                return
            if capture.wanted(call, stage):   # prompt and reply, masked on a background thread (plan §8.25)
                capture.submit(slug, getattr(row, "id", None), call.request, capture.reply_of(call, status, response))
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - recording must never break the product's AI feature
        logger.exception("AI gateway: could not store the guardrail event")


def event_row(model, call: Call, status: str, usage: Dict[str, Any], cost: Any, error: Optional[BaseException], stage: str):
    return model(
        request_id=call.ctx.request_id, actor_user_id=call.ctx.actor_user_id, actor_username=call.ctx.actor_username,
        feature_key=call.feature, callsite=(call.callsite or "")[:300], endpoint=call.ctx.endpoint,
        model=(usage.get("response_model") or call.model), decision=rails.decision_of(call.hits), stage=stage,
        status=status, error_type=type(error).__name__ if error else None,
        guardrails=sorted({h["guardrail"] for h in call.hits}), hits=call.hits,
        redactions=sum(h["count"] for h in call.hits if h["action"] == "redacted"), confidence=call.confidence,
        prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"],
        total_tokens=usage["total_tokens"], estimated_cost=cost,
        latency_ms=max(0, int((time.perf_counter() - call.started) * 1000)),
        module_key=call.ctx.module_key or _module(call.callsite),
    )


def _module(callsite: Optional[str]) -> Optional[str]:
    from grc.services.ai_usage import module_for_path
    rel = (callsite or "").rsplit(":", 1)[0]
    return module_for_path(rel) if rel.endswith(".py") else None


# ----------------------------------------------------------------------------------------- test a prompt
def run_test(*, slug: Optional[str], ctx: Any, settings: Dict[str, Any], feature: str, text: str,
             output: Optional[str]) -> Dict[str, Any]:
    """Run the input rails on ``text`` and the output rails on ``output`` without calling any AI model."""
    call = Call(feature=feature, callsite="admin:test-a-prompt", ctx=ctx, settings=settings)
    msgs = _scan_messages(call, [{"role": "user", "content": text}])
    input_hits = list(call.hits)
    out_text, output_hits = None, []
    if output is not None:
        out_text, output_hits = rails.scan_sensitive(output, settings, feature, output=True, seen_text=call.seen_text)
        output_hits += rails.scan_facts(output, call.seen_text, settings, feature, _known(call))
        output_hits += rails.scan_format(output, None, False, settings, feature)
        call.hits.extend(output_hits)
        call.confidence = rails.confidence(output_hits, "stop")
    test_call = Call(feature="guardrail_test", callsite=f"admin:test-a-prompt:{feature}", ctx=ctx, settings=settings,
                     hits=call.hits, confidence=call.confidence, started=call.started)
    _record(test_call, "blocked" if any(h["action"] == "blocked" for h in call.hits) else "success", None, stage="test")
    return {
        "decision": rails.decision_of(call.hits), "confidence": call.confidence,
        "input": {"decision": rails.decision_of(input_hits), "text": msgs[0]["content"], "hits": input_hits},
        "output": None if output is None else {"decision": rails.decision_of(output_hits), "text": out_text, "hits": output_hits},
    }
