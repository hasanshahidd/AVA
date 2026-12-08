"""OTLP batches -> sources, sessions, turns (one trace each), spans and metric points (plan §8.27 O2).

Spans: the OpenTelemetry Gen-AI conventions (gen_ai.operation.name, gen_ai.request/response.model,
gen_ai.usage.*, gen_ai.tool.name, gen_ai.agent.name) plus the names coding agents use (Claude Code's
input_tokens / cost_usd / tool_name attributes). A missing cost is priced from grc.modules.ai_models.pricing.
Logs: Claude-Code-style events (user_prompt, api_request, api_error, tool_result) become turns and spans for a
source that sends no traces, so a tool exporting only logs and metrics still has sessions.
Metrics: stored as deltas (cumulative sums are differenced per series), so sums over time are true.

Text (prompts, replies, tool arguments): each string is cut to 64 KB, secrets are masked (always), personal data
per tenant setting, and it is stored only when the tenant turned capture on (default off). The data-leak rule
reads the masking counts either way; no text ever lands in a span, a hit or an audit row.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import keys as K
from .models import AiObsMetricPoint, AiObsPayload, AiObsSession, AiObsSource, AiObsSpan, AiObsTurn
from .otlp import attrs, is_cumulative, is_error_status, nanos

logger = logging.getLogger(__name__)

TEXT_CAP = 64 * 1024              # characters per string, before masking
MAX_SPANS = 5000                  # per batch
MAX_POINTS = 5000
MAX_MODELS = 50                   # models_seen per source
LEAK_PII = ["EMAIL_ADDRESS", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "PK_CNIC"]
KINDS = ("invoke_agent", "chat", "execute_tool", "other")
_CHAT_OPS = {"chat", "text_completion", "generate_content", "completion"}
_TEXT_ATTRS = {
    "gen_ai.prompt": "prompt", "gen_ai.input.messages": "prompt", "gen_ai.system_instructions": "prompt",
    "input.value": "prompt", "prompt": "prompt",
    "gen_ai.completion": "reply", "gen_ai.output.messages": "reply", "output.value": "reply",
    "gen_ai.tool.call.arguments": "tool_input", "tool_parameters": "tool_input", "tool_input": "tool_input",
    "gen_ai.tool.call.result": "tool_output", "tool_output": "tool_output",
}
_EVENT_ROLE = {"gen_ai.user.message": "prompt", "gen_ai.system.message": "prompt", "gen_ai.tool.message": "tool_output",
               "gen_ai.assistant.message": "reply", "gen_ai.choice": "reply"}


# ─── small readers ───────────────────────────────────────────────────────────

def _first(a: Dict[str, Any], *names: str) -> Any:
    for n in names:
        v = a.get(n)
        if v not in (None, "", []):
            return v
    return None


def _int(v: Any) -> Optional[int]:
    if isinstance(v, bool) or v is None:
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if 0 <= n < 10 ** 12 else None


def _float(v: Any) -> Optional[float]:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if 0 <= f < 10 ** 9 else None


def _s(v: Any, n: int) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, list):
        v = v[0] if v else None
        if v is None:
            return None
    s = str(v).strip()
    return s[:n] or None


def _dt(ns: Optional[int]) -> datetime:
    return datetime.utcfromtimestamp(ns / 1e9) if ns else datetime.utcnow()


def provider_of(model: Optional[str], given: Optional[str]) -> Optional[str]:
    g = (given or "").lower()
    for p in ("anthropic", "openai", "azure", "gemini", "google", "xai", "mistral"):
        if p in g:
            return {"google": "gemini", "azure": "azure_openai"}.get(p, p)
    m = (model or "").lower()
    if m.startswith("claude"):
        return "anthropic"
    if m.startswith(("gpt-", "o1", "o3", "o4", "chatgpt")):
        return "openai"
    if m.startswith("gemini"):
        return "gemini"
    if m.startswith("grok"):
        return "xai"
    return g or None


def _price(provider: Optional[str], model: Optional[str], tin: Optional[int], tout: Optional[int],
           overrides: Dict[str, Any]) -> Optional[float]:
    from grc.modules.ai_models import pricing
    if not provider or not model or tin is None or tout is None:
        return None
    return pricing.cost_usd(provider, model, {"input": tin, "output": tout}, overrides)


# ─── text: cap, mask, detect ─────────────────────────────────────────────────

def _as_text(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        return None


def scan_text(text: str, pii_mask: bool) -> Tuple[str, bool, int, int]:
    """(masked text, truncated, secrets masked, personal-data hits). Secrets always masked; personal data
    replaced only with pii_mask. Detector failures leave the secret rules' result (never the raw text)."""
    from grc.ai_gateway.masking import mask_secrets
    cut = len(text) > TEXT_CAP
    text = text[:TEXT_CAP]
    masked, n = mask_secrets(text)
    pii = 0
    try:
        from grc.ai_gateway import detectors
        hits = detectors.find(masked, LEAK_PII)
        pii = len(hits)
        if hits and pii_mask:
            masked = detectors.redact(masked, hits)
    except Exception:  # noqa: BLE001 - personal-data detection is best effort; secrets are already masked
        logger.warning("AI observability: personal-data detector failed", exc_info=True)
    return masked, cut, n, pii


def texts_of(a: Dict[str, Any], events: Any = None) -> List[Tuple[str, str]]:
    out = []
    for k, role in _TEXT_ATTRS.items():
        t = _as_text(a.get(k))
        if t:
            out.append((role, t))
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        role = _EVENT_ROLE.get(str(ev.get("name") or ""))
        ea = attrs(ev.get("attributes"))
        t = _as_text(_first(ea, "content", "message", "gen_ai.event.content"))
        if role and t:
            out.append((role, t))
    return out


class Batch:
    """One export request being stored: caches and what changed (for linking, rules and aggregates)."""

    def __init__(self, db: Session, tenant_id: int, key_id: Optional[int], stream: Optional[str]):
        self.db, self.tid, self.key_id, self.stream = db, tenant_id, key_id, stream
        self.cfg = K.settings_of(K.tenant_row(db))
        from grc.modules.ai_models import pricing
        self.overrides = pricing.tenant_overrides(db, tenant_id)
        self.sources: Dict[str, AiObsSource] = {}
        self.new_sources: set = set()
        self.turns: Dict[Tuple[int, str], AiObsTurn] = {}
        self.sessions: Dict[Tuple[int, str], AiObsSession] = {}
        self.dirty_turns: set = set()
        self.new_spans: List[Tuple[AiObsSpan, AiObsTurn, Dict[str, int]]] = []   # (span, turn, {secrets, pii})
        self.leaks: Dict[int, Dict[str, int]] = defaultdict(lambda: {"secrets": 0, "pii": 0})   # turn id -> counts
        self.models_before: Dict[int, Tuple] = {}
        self.counts = {"spans": 0, "turns": 0, "points": 0, "events": 0}

    # ── sources ──
    def source(self, res: Dict[str, Any], now: datetime) -> AiObsSource:
        service = _s(res.get("service.name"), 200) or "unknown_service"
        host = _s(_first(res, "host.name", "host.hostname"), 255)
        ip = _s(_first(res, "host.ip", "net.host.ip"), 64)
        agent = _s(_first(res, "gen_ai.agent.name", "agent.name"), 200)
        fp = hashlib.sha256(f"{service}|{(host or '').lower()}|{agent or ''}".encode()).hexdigest()
        if fp in self.sources:
            return self.sources[fp]
        db = self.db
        src = db.query(AiObsSource).filter(AiObsSource.tenant_id == self.tid, AiObsSource.fingerprint == fp).first()
        if src is None:
            src = AiObsSource(tenant_id=self.tid, fingerprint=fp, service_name=service, host_name=host, agent_name=agent,
                              first_seen=now, last_seen=now, models_seen=[], approval="unreviewed", has_traces=False)
            db.add(src)
            db.flush()
            self.new_sources.add(src.id)
        src.last_seen = max(src.last_seen or now, now)
        src.service_version = _s(res.get("service.version"), 64) or src.service_version
        src.host_ip = ip or src.host_ip
        src.stream = (self.stream or src.stream)
        src.key_id = self.key_id or src.key_id
        self.models_before.setdefault(src.id, tuple(src.models_seen or []))
        self.sources[fp] = src
        return src

    def saw_model(self, src: AiObsSource, model: Optional[str]) -> None:
        if model and model not in (src.models_seen or []) and len(src.models_seen or []) < MAX_MODELS:
            src.models_seen = [*(src.models_seen or []), model]       # a new list: JSON columns track reassignment

    # ── sessions and turns ──
    def session(self, src: AiObsSource, key: str, at: datetime, user: Optional[str]) -> AiObsSession:
        key = key[:128]
        ck = (src.id, key)
        s = self.sessions.get(ck)
        if s is None:
            s = (self.db.query(AiObsSession).filter(AiObsSession.tenant_id == self.tid, AiObsSession.source_id == src.id,
                                                   AiObsSession.session_key == key).first())
            if s is None:
                s = AiObsSession(tenant_id=self.tid, source_id=src.id, session_key=key, started_at=at, last_at=at)
                self.db.add(s)
                self.db.flush()
            self.sessions[ck] = s
        if user and not s.user_hash:
            s.user_hash = K.user_hash(self.tid, user)
        return s

    def turn(self, src: AiObsSource, trace_id: str, session_key: str, at: datetime, user: Optional[str]) -> AiObsTurn:
        ck = (src.id, trace_id)
        t = self.turns.get(ck)
        if t is None:
            t = (self.db.query(AiObsTurn).filter(AiObsTurn.tenant_id == self.tid, AiObsTurn.source_id == src.id,
                                                AiObsTurn.trace_id == trace_id).first())
            if t is None:
                s = self.session(src, session_key, at, user)
                t = AiObsTurn(tenant_id=self.tid, session_id=s.id, source_id=src.id, trace_id=trace_id, started_at=at,
                              ended_at=at)
                self.db.add(t)
                self.db.flush()
                self.counts["turns"] += 1
            self.turns[ck] = t
        return t

    # ── spans ──
    def add_span(self, t: AiObsTurn, f: Dict[str, Any], texts: List[Tuple[str, str]]) -> Optional[AiObsSpan]:
        db = self.db
        if db.query(AiObsSpan.id).filter(AiObsSpan.turn_id == t.id, AiObsSpan.span_id == f["span_id"]).first():
            return None                                      # an exporter retry: the span is already stored
        sp = AiObsSpan(tenant_id=self.tid, turn_id=t.id, **f)
        db.add(sp)
        leak = {"secrets": 0, "pii": 0}
        for role, raw in texts:
            masked, cut, n, pii = scan_text(raw, self.cfg["pii_mask"])
            leak["secrets"] += n
            leak["pii"] += pii
            if self.cfg["capture_text"]:
                db.add(AiObsPayload(tenant_id=self.tid, turn_id=t.id, span_id=f["span_id"], role=role, text=masked,
                                    truncated=cut, secrets_masked=n, pii_masked=self.cfg["pii_mask"]))
                t.has_content = True
        self.leaks[t.id]["secrets"] += leak["secrets"]
        self.leaks[t.id]["pii"] += leak["pii"]
        self.new_spans.append((sp, t, leak))
        self.dirty_turns.add(t.id)
        self.counts["spans"] += 1
        return sp


# ─── traces ──────────────────────────────────────────────────────────────────

def _kind(a: Dict[str, Any], name: str) -> str:
    op = str(a.get("gen_ai.operation.name") or "").lower()
    if op in ("invoke_agent", "create_agent"):
        return "invoke_agent"
    if op in _CHAT_OPS:
        return "chat"
    if op == "execute_tool":
        return "execute_tool"
    n = name.lower()
    if n.startswith("invoke_agent") or "interaction" in n or n.endswith(".agent"):
        return "invoke_agent"
    if n.startswith("chat") or "llm_request" in n or "completion" in n:
        return "chat"
    if n.startswith("execute_tool") or n.endswith(".tool") or "tool_call" in n:
        return "execute_tool"
    return "other"


def span_fields(sp: Dict[str, Any], a: Dict[str, Any], overrides: Dict[str, Any]) -> Dict[str, Any]:
    name = _s(sp.get("name"), 200) or "span"
    kind = _kind(a, name)
    start, end = nanos(sp.get("startTimeUnixNano")), nanos(sp.get("endTimeUnixNano"))
    dur = max(0, (end - start) // 1_000_000) if start and end and end >= start else (_int(a.get("duration_ms")) or 0)
    model = _s(_first(a, "gen_ai.response.model", "gen_ai.request.model", "model", "llm.model_name"), 200)
    provider = provider_of(model, _s(_first(a, "gen_ai.provider.name", "gen_ai.system"), 32))
    tin = _int(_first(a, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens", "input_tokens",
                      "llm.token_count.prompt"))
    tout = _int(_first(a, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens", "output_tokens",
                       "llm.token_count.completion"))
    cost = _float(_first(a, "gen_ai.usage.cost", "cost_usd", "llm.usage.cost"))
    cost_src = "sent" if cost is not None else None
    if cost is None and kind == "chat":
        cost = _price(provider, model, tin, tout, overrides)
        cost_src = "priced" if cost is not None else None
    tool = _s(_first(a, "gen_ai.tool.name", "tool_name", "tool.name"), 200)
    if kind == "execute_tool" and not tool and name.lower().startswith("execute_tool "):
        tool = name[13:].strip()[:200] or None
    err = is_error_status(sp.get("status")) or a.get("success") is False
    return {"span_id": (str(sp.get("spanId") or "")[:32] or hashlib.sha1(json.dumps(sp, default=str).encode()).hexdigest()[:16]),
            "parent_span_id": str(sp.get("parentSpanId") or "")[:32] or None, "kind": kind, "name": name,
            "started_at": _dt(start), "duration_ms": min(dur, 2 ** 31 - 1), "model": model,
            "provider": provider, "agent_name": _s(a.get("gen_ai.agent.name"), 200), "tool_name": tool,
            "tokens_in": tin, "tokens_out": tout,
            "cache_read": _int(_first(a, "gen_ai.usage.cache_read_input_tokens", "gen_ai.usage.cache_read_tokens",
                                      "cache_read_tokens")),
            "cache_write": _int(_first(a, "gen_ai.usage.cache_creation_input_tokens", "cache_creation_tokens")),
            "cost_usd": cost, "cost_source": cost_src, "status": "error" if err else "ok",
            "error_type": _s(_first(a, "error.type", "error"), 120) if err else None}


def _session_key(a: Dict[str, Any], res: Dict[str, Any], fallback: str) -> str:
    return str(_first(a, "session.id", "gen_ai.conversation.id", "conversation.id")
               or _first(res, "session.id") or fallback)


def _user(a: Dict[str, Any], res: Dict[str, Any]) -> Optional[str]:
    return _s(_first(a, "user.email", "user.account_uuid", "user.id", "enduser.id")
              or _first(res, "user.email", "user.account_uuid", "user.id", "enduser.id"), 320)


def ingest_traces(b: Batch, data: Dict[str, Any]) -> None:
    now = datetime.utcnow()
    budget = MAX_SPANS
    for rs in data.get("resourceSpans") or []:
        res = attrs(((rs or {}).get("resource") or {}).get("attributes"))
        src = b.source(res, now)
        src.has_traces = True
        by_trace: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = defaultdict(list)
        for ss in rs.get("scopeSpans") or rs.get("instrumentationLibrarySpans") or []:
            for sp in (ss or {}).get("spans") or []:
                if budget <= 0 or not isinstance(sp, dict):
                    break
                budget -= 1
                by_trace[str(sp.get("traceId") or "")[:64] or "no-trace"].append((sp, attrs(sp.get("attributes"))))
        for trace_id, spans in by_trace.items():
            ids = {str(sp.get("spanId") or "") for sp, _ in spans}
            root = next(((sp, a) for sp, a in spans if not sp.get("parentSpanId") or sp["parentSpanId"] not in ids), spans[0])
            sa = next((a for _, a in spans if _first(a, "session.id", "gen_ai.conversation.id")), root[1])
            ua = next((a for _, a in spans if _user(a, {})), root[1])
            first = min((nanos(sp.get("startTimeUnixNano")) or 0) for sp, _ in spans) or None
            t = b.turn(src, trace_id, _session_key(sa, res, trace_id), _dt(first), _user(ua, res))
            has_chat = any(_kind(a, str(sp.get("name") or "")) == "chat" for sp, a in spans)
            for sp, a in spans:
                f = span_fields(sp, a, b.overrides)
                if f["kind"] == "other" and sp is root[0] and has_chat:
                    f["kind"] = "invoke_agent"
                b.saw_model(src, f["model"])
                b.add_span(t, f, texts_of(a, sp.get("events")))


# ─── logs (Claude-Code-style events) ─────────────────────────────────────────

def _event_name(rec: Dict[str, Any], a: Dict[str, Any]) -> str:
    body = rec.get("body")
    name = a.get("event.name") or (body.get("stringValue") if isinstance(body, dict) else None) or ""
    return str(name).rsplit(".", 1)[-1].lower()


def ingest_logs(b: Batch, data: Dict[str, Any]) -> None:
    now = datetime.utcnow()
    budget = MAX_SPANS
    for rl in data.get("resourceLogs") or []:
        res = attrs(((rl or {}).get("resource") or {}).get("attributes"))
        src = b.source(res, now)
        for sl in rl.get("scopeLogs") or []:
            for rec in (sl or {}).get("logRecords") or []:
                if budget <= 0 or not isinstance(rec, dict):
                    break
                budget -= 1
                a = attrs(rec.get("attributes"))
                ev = _event_name(rec, a)
                b.counts["events"] += 1
                if src.has_traces or ev not in ("user_prompt", "api_request", "api_error", "tool_result"):
                    continue                                    # traces carry the same steps: never count twice
                _log_event(b, src, res, rec, a, ev)


def _log_event(b: Batch, src: AiObsSource, res: Dict[str, Any], rec: Dict[str, Any], a: Dict[str, Any], ev: str) -> None:
    ts = nanos(rec.get("timeUnixNano")) or nanos(rec.get("observedTimeUnixNano"))
    at = _dt(ts)
    skey = _session_key(a, res, f"{src.id}:{at:%Y-%m-%d}")
    pid = _s(a.get("prompt.id"), 100)
    if pid:
        trace = f"log:{pid}"
    elif ev == "user_prompt":
        trace = f"log:{skey[:60]}:{ts or 0}"
    else:   # attach to the session's latest prompt turn, else the event's own minute
        latest = (b.db.query(AiObsTurn.trace_id).join(AiObsSession, AiObsSession.id == AiObsTurn.session_id)
                  .filter(AiObsTurn.tenant_id == b.tid, AiObsTurn.source_id == src.id, AiObsSession.session_key == skey[:128],
                          AiObsTurn.started_at <= at, AiObsTurn.trace_id.like("log:%"))
                  .order_by(AiObsTurn.started_at.desc()).first())
        trace = latest[0] if latest else f"log:{skey[:60]}:{at:%Y%m%d%H%M}"
    t = b.turn(src, trace[:64], skey, at, _user(a, res))
    dur = _int(a.get("duration_ms")) or 0
    eid = hashlib.sha1(f"{ev}|{ts}|{json.dumps(a, sort_keys=True, default=str)}".encode()).hexdigest()[:16]
    if ev == "user_prompt":
        f = {"span_id": eid, "parent_span_id": None, "kind": "invoke_agent", "name": "user_prompt", "started_at": at,
             "duration_ms": 0, "model": None, "provider": None, "agent_name": None, "tool_name": None, "tokens_in": None,
             "tokens_out": None, "cache_read": None, "cache_write": None, "cost_usd": None, "cost_source": None,
             "status": "ok", "error_type": None}
        b.add_span(t, f, [("prompt", _as_text(a["prompt"]))] if a.get("prompt") else [])
        return
    if ev in ("api_request", "api_error"):
        fake = {"name": "chat", "status": {"code": 2} if ev == "api_error" else {}}
        f = span_fields(fake, {**a, "gen_ai.operation.name": "chat"}, b.overrides)
    else:
        fake = {"name": f"execute_tool {a.get('tool_name') or ''}".strip()}
        f = span_fields(fake, {**a, "gen_ai.operation.name": "execute_tool",
                                 "success": a.get("success") not in (False, "false")}, b.overrides)
    f.update(span_id=eid, started_at=at, duration_ms=dur)
    b.saw_model(src, f["model"])
    b.add_span(t, f, texts_of(a))


# ─── metrics ─────────────────────────────────────────────────────────────────

def _points(metric: Dict[str, Any]) -> Tuple[Optional[str], Iterable[Dict[str, Any]], bool]:
    for kind in ("sum", "gauge", "histogram"):
        body = metric.get(kind)
        if isinstance(body, dict):
            return kind, body.get("dataPoints") or [], is_cumulative(body.get("aggregationTemporality")) and kind != "gauge"
    return None, [], False


def ingest_metrics(b: Batch, data: Dict[str, Any]) -> None:
    now = datetime.utcnow()
    budget = MAX_POINTS
    last: Dict[str, float] = {}
    for rm in data.get("resourceMetrics") or []:
        res = attrs(((rm or {}).get("resource") or {}).get("attributes"))
        src = b.source(res, now)
        for sm in rm.get("scopeMetrics") or []:
            for metric in (sm or {}).get("metrics") or []:
                name = _s((metric or {}).get("name"), 200)
                kind, points, cumulative = _points(metric or {})
                if not name or kind is None:
                    continue
                for p in points:
                    if budget <= 0 or not isinstance(p, dict):
                        break
                    budget -= 1
                    _point(b, src, name, kind, p, cumulative, last)


def _point(b: Batch, src: AiObsSource, name: str, kind: str, p: Dict[str, Any], cumulative: bool,
           last: Dict[str, float]) -> None:
    a = attrs(p.get("attributes"))
    raw = _float(p.get("sum")) if kind == "histogram" else _float(_first(p, "asDouble", "asInt"))
    if raw is None:
        return
    start = nanos(p.get("startTimeUnixNano")) or 0
    series = hashlib.sha256(json.dumps([src.id, name, sorted((k, str(v)) for k, v in a.items()), start if cumulative else 0],
                                       default=str).encode()).hexdigest()
    value = raw
    if cumulative:
        prev = last.get(series)
        if prev is None:
            row = (b.db.query(AiObsMetricPoint.raw).filter(AiObsMetricPoint.series == series)
                   .order_by(AiObsMetricPoint.ts.desc()).first())
            prev = row[0] if row else None
        value = raw - prev if prev is not None and raw >= prev else raw
        last[series] = raw
    model = _s(a.get("model"), 200)
    b.saw_model(src, model)
    b.db.add(AiObsMetricPoint(tenant_id=b.tid, source_id=src.id, name=name,
                              ts=_dt(nanos(p.get("timeUnixNano"))), value=value, raw=raw if cumulative else None,
                              series=series, kind=_s(a.get("type"), 16), model=model,
                              session_key=_s(a.get("session.id"), 128)))
    b.counts["points"] += 1


# ─── aggregates ──────────────────────────────────────────────────────────────

def refresh_turn(db: Session, t: AiObsTurn) -> None:
    S = AiObsSpan
    rows = db.query(S.kind, S.started_at, S.duration_ms, S.model, S.tokens_in, S.tokens_out, S.cache_read,
                    S.cache_write, S.cost_usd, S.status).filter(S.turn_id == t.id).all()
    if not rows:
        return
    t.spans = len(rows)
    t.started_at = min(r.started_at for r in rows)
    t.ended_at = max(r.started_at + timedelta(milliseconds=r.duration_ms or 0) for r in rows)
    t.duration_ms = int((t.ended_at - t.started_at).total_seconds() * 1000)
    t.tool_calls = sum(1 for r in rows if r.kind == "execute_tool")
    t.tokens_in = sum(r.tokens_in or 0 for r in rows)
    t.tokens_out = sum(r.tokens_out or 0 for r in rows)
    t.cache_read = sum(r.cache_read or 0 for r in rows)
    t.cache_write = sum(r.cache_write or 0 for r in rows)
    costs = [r.cost_usd for r in rows if r.cost_usd is not None]
    t.cost_usd = round(sum(costs), 8) if costs else None
    t.errors = sum(1 for r in rows if r.status == "error")
    t.status = "error" if t.errors else "ok"
    by_model: Dict[str, int] = defaultdict(int)
    for r in rows:
        if r.model:
            by_model[r.model] += (r.tokens_in or 0) + (r.tokens_out or 0) + 1
    t.model = max(by_model, key=by_model.get) if by_model else None


def refresh_session(db: Session, s: AiObsSession) -> None:
    T = AiObsTurn
    r = (db.query(func.count(T.id), func.min(T.started_at), func.max(T.ended_at), func.coalesce(func.sum(T.duration_ms), 0),
                  func.coalesce(func.sum(T.tokens_in), 0), func.coalesce(func.sum(T.tokens_out), 0),
                  func.coalesce(func.sum(T.cache_read), 0), func.coalesce(func.sum(T.cache_write), 0), func.sum(T.cost_usd),
                  func.coalesce(func.sum(T.errors), 0), func.coalesce(func.sum(T.rule_hits), 0))
         .filter(T.session_id == s.id).one())
    s.turns, s.duration_ms, s.tokens_in, s.tokens_out = int(r[0]), int(r[3]), int(r[4]), int(r[5])
    if r[1] is not None:
        s.started_at, s.last_at = r[1], r[2]
    s.cache_read, s.cache_write = int(r[6]), int(r[7])
    s.cost_usd = round(float(r[8]), 8) if r[8] is not None else None
    s.errors, s.rule_hits = int(r[9]), int(r[10])


def finish(b: Batch) -> None:
    """Recompute the aggregates of every turn and session the batch touched."""
    b.db.flush()
    sessions = set()
    for t in b.turns.values():
        if t.id in b.dirty_turns:
            refresh_turn(b.db, t)
            sessions.add(t.session_id)
    b.db.flush()
    for sid in sessions:
        refresh_session(b.db, b.db.get(AiObsSession, sid))
    b.db.flush()


INGESTERS = {"traces": ingest_traces, "logs": ingest_logs, "metrics": ingest_metrics}
