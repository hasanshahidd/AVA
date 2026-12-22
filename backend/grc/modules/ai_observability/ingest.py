"""OTLP batches -> sources, sessions, turns (one trace each), spans and metric points (plan §8.27 O2).

Spans: the OpenTelemetry Gen-AI conventions (gen_ai.operation.name, gen_ai.request/response.model,
gen_ai.usage.*, gen_ai.tool.name, gen_ai.agent.name) plus the names coding agents use (Claude Code's
input_tokens / cost_usd / tool_name attributes). A missing cost is priced from grc.modules.ai_models.pricing.
Logs: Claude-Code-style events (user_prompt, api_request, api_error, tool_result) become turns and spans for a
source that sends no traces, so a tool exporting only logs and metrics still has sessions.
Metrics: stored as deltas (cumulative sums are differenced per series), so sums over time are true.

Text (prompts, replies, tool arguments): each string is cut to 64 KB, secrets are masked (always), personal data
per tenant setting, and it is stored only when the tenant turned capture on (default off). The data-leak rule
reads the masking counts either way; no text ever lands in a span, a hit or an audit row. A batch scans at most
512 KB of text (16 texts a span): past that, texts are counted as unscanned and not stored.

Bounds per batch: 50 resources, 5000 spans / points, 500 new sessions, 1000 new turns; per tenant 500 sources
(more fold into one "overflow" source and raise one workflow event). Timestamps are clamped to now +/- 24 hours.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from . import keys as K
from .models import AiObsMetricPoint, AiObsPayload, AiObsRuleHit, AiObsSession, AiObsSource, AiObsSpan, AiObsTurn
from .otlp import attrs, is_cumulative, is_error_status, nanos

logger = logging.getLogger(__name__)

TEXT_CAP = 64 * 1024              # characters per string, before masking
MAX_SPANS = 5000                  # per batch
MAX_POINTS = 5000
MAX_MODELS = 50                   # models_seen per source
MAX_RESOURCES = 50                # resource blocks per batch
MAX_SOURCES = 500                 # per tenant; new ones past this fold into the overflow source
MAX_SOURCES_PER_KEY = 50          # per ingest key; likewise
MAX_NEW_SESSIONS = 500            # per batch
MAX_NEW_TURNS = 1000              # per batch
TEXT_BUDGET = 512 * 1024          # characters scanned per batch
MAX_TEXTS_PER_SPAN = 16
MAX_EVENTS_PER_SPAN = 32
CLOCK_SKEW = timedelta(hours=24)
OVERFLOW_FP = "overflow"
OVERFLOW_EVENT = "ai.otel_source_overflow"
COST_METRICS = ("cost.usage", "cost_usage")
LEAK_PII = ["EMAIL_ADDRESS", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "PK_CNIC", "PK_NTN", "PK_PASSPORT"]
KINDS = ("invoke_agent", "chat", "execute_tool", "other")
ANSWER_KINDS = ("invoke_agent", "chat")      # a failed one of these is a failed answer (an error)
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
    """The OTLP time, clamped to now +/- 24 h (a wrong clock must not land rows outside retention or charts)."""
    now = datetime.utcnow()
    if not ns:
        return now
    try:
        t = datetime.utcfromtimestamp(ns / 1e9)
    except (OverflowError, OSError, ValueError):
        return now
    return min(max(t, now - CLOCK_SKEW), now + CLOCK_SKEW)


def _mask(v: Optional[str]) -> Optional[str]:
    """Names (span, tool, error type) are shown in views: mask any secret pasted into them."""
    if not v:
        return v
    from grc.ai_gateway.masking import mask_secrets
    return mask_secrets(v)[0]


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


def scan_text(text: str, pii_mask: bool, cap: int = TEXT_CAP, kinds: Optional[Counter] = None,
              found: Optional[Dict[str, Tuple[str, str]]] = None) -> Tuple[str, bool, int, int]:
    """(masked text, truncated, secrets masked, personal-data hits). Secrets always masked; personal data
    replaced only with pii_mask. Detector failures leave the secret rules' result (never the raw text).
    kinds: counts each personal-data kind found ("CNIC", "IBAN", "card number"...), for the rule hit's text.
    found: {value digest: ("secret" | "pii", kind)} of what the data-leak rule counts (leaks.py: real secrets and
    real personal data only; masking stays wider)."""
    from grc.ai_gateway.masking import mask_secrets
    from . import leaks
    cap = min(cap, TEXT_CAP)
    cut = len(text) > cap
    text = text[:cap]
    masked, n = mask_secrets(text)
    if found is not None and n:          # only a text the mask touched can hold one
        found.update({d: ("secret", k) for d, k in leaks.secrets(text).items()})
    pii = 0
    try:
        from grc.ai_gateway import detectors
        hits = detectors.find(masked, LEAK_PII)
        pii = len(hits)
        if kinds is not None:
            kinds.update(detectors.readable(h.entity) for h in hits)
        if found is not None:
            found.update({d: ("pii", k) for d, k in leaks.personal(masked, hits, detectors.readable).items()})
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
    for ev in (events if isinstance(events, list) else [])[:MAX_EVENTS_PER_SPAN]:
        if not isinstance(ev, dict):
            continue
        role = _EVENT_ROLE.get(str(ev.get("name") or ""))
        ea = attrs(ev.get("attributes"))
        t = _as_text(_first(ea, "content", "message", "gen_ai.event.content"))
        if role and t:
            out.append((role, t))
    return out[:MAX_TEXTS_PER_SPAN]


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
        self.counts = {"spans": 0, "turns": 0, "points": 0, "events": 0, "texts_unscanned": 0, "dropped": 0}
        self.text_left = TEXT_BUDGET
        self.span_ids: Dict[int, set] = {}                 # turn id -> stored span ids (exporter retries)
        self.new_sessions = self.new_turns = 0
        self.source_count: Optional[int] = None
        self.key_source_count = 0
        self.unscanned: Dict[int, int] = defaultdict(int)  # source id -> texts past the scan budget
        self.month_add: Dict[int, Dict[str, float]] = defaultdict(lambda: {"span": 0.0, "metric": 0.0})
        self.moved_from: set = set()                       # trace-id fallback sessions a turn left
        self.month = datetime.utcnow().strftime("%Y-%m")
        self.max_new_turns, self.max_new_sessions = MAX_NEW_TURNS, MAX_NEW_SESSIONS   # session-file usage raises them

    # ── sources ──
    def source(self, res: Dict[str, Any], now: datetime) -> AiObsSource:
        """One source per (service, host, agent, ingest key): a key never takes over another key's source."""
        service = _s(res.get("service.name"), 200) or "unknown_service"
        host = _s(_first(res, "host.name", "host.hostname"), 255)
        ip = _s(_first(res, "host.ip", "net.host.ip"), 64)
        agent = _s(_first(res, "gen_ai.agent.name", "agent.name"), 200)
        legacy = hashlib.sha256(f"{service}|{(host or '').lower()}|{agent or ''}".encode()).hexdigest()
        fp = hashlib.sha256(f"{service}|{(host or '').lower()}|{agent or ''}|{self.key_id or ''}".encode()).hexdigest()
        if fp in self.sources:
            return self.sources[fp]
        db, S = self.db, AiObsSource
        src = db.query(S).filter(S.tenant_id == self.tid, S.fingerprint == fp).first()
        if src is None:      # stored before the key was part of the fingerprint: adopt it only if it is this key's
            src = (db.query(S).filter(S.tenant_id == self.tid, S.fingerprint == legacy,
                                      or_(S.key_id.is_(None), S.key_id == self.key_id)).first())
            if src is not None:
                src.fingerprint = fp
        if src is None:
            if self._sources_full():
                return self._overflow(now)
            src = S(tenant_id=self.tid, fingerprint=fp, service_name=service, host_name=host, agent_name=agent,
                    first_seen=now, last_seen=now, models_seen=[], approval="unreviewed", has_traces=False,
                    key_id=self.key_id)
            db.add(src)
            db.flush()
            self.new_sources.add(src.id)
            self.source_count = (self.source_count or 0) + 1
            self.key_source_count += 1
        src.service_version = _s(res.get("service.version"), 64) or src.service_version
        src.host_ip = ip or src.host_ip
        return self._touch(fp, src, now)

    def _touch(self, fp: str, src: AiObsSource, now: datetime) -> AiObsSource:
        src.last_seen = max(src.last_seen or now, now)
        src.stream = (self.stream or src.stream)
        if src.key_id is None:
            src.key_id = self.key_id
        if src.month != self.month:
            self._start_month(src)
        self.models_before.setdefault(src.id, tuple(src.models_seen or []))
        self.sources[fp] = src
        return src

    def _start_month(self, src: AiObsSource) -> None:
        """A new month (or counters never kept): start them from what is already stored this month. One conditional
        UPDATE, so a concurrent batch that started the month first is left alone."""
        S, T, M = AiObsSource, AiObsTurn, AiObsMetricPoint
        start = datetime.strptime(self.month, "%Y-%m")
        spans = (select(func.coalesce(func.sum(T.cost_usd), 0.0))
                 .where(T.source_id == src.id, T.started_at >= start).scalar_subquery())
        metrics = (select(func.coalesce(func.sum(M.value), 0.0))
                   .where(M.source_id == src.id, M.ts >= start, or_(*[M.name.like(f"%{x}") for x in COST_METRICS]))
                   .scalar_subquery())
        self.db.query(S).filter(S.id == src.id, or_(S.month.is_(None), S.month != self.month)).update(
            {S.month: self.month, S.month_span_usd: spans, S.month_metric_usd: metrics}, synchronize_session=False)
        self.db.expire(src, ["month", "month_span_usd", "month_metric_usd"])

    def _sources_full(self) -> bool:
        S = AiObsSource
        if self.source_count is None:
            self.source_count = self.db.query(func.count(S.id)).filter(S.tenant_id == self.tid).scalar() or 0
            if self.key_id is not None:
                self.key_source_count = (self.db.query(func.count(S.id)).filter(
                    S.tenant_id == self.tid, S.key_id == self.key_id, S.fingerprint != OVERFLOW_FP).scalar() or 0)
        return self.source_count >= MAX_SOURCES or self.key_source_count >= MAX_SOURCES_PER_KEY

    def _overflow(self, now: datetime) -> AiObsSource:
        """The one source new senders fold into once the tenant has MAX_SOURCES (or the key MAX_SOURCES_PER_KEY);
        announced once."""
        S = AiObsSource
        src = self.db.query(S).filter(S.tenant_id == self.tid, S.fingerprint == OVERFLOW_FP).first()
        if src is None:
            src = S(tenant_id=self.tid, fingerprint=OVERFLOW_FP, service_name="overflow", first_seen=now,
                    last_seen=now, models_seen=[], approval="unreviewed", has_traces=False)
            self.db.add(src)
            self.db.flush()
            from grc.modules.ai_inventory.service import _emit
            _emit(self.db, self.tid, [(OVERFLOW_EVENT, {
                "source_id": src.id, "limit": MAX_SOURCES, "limit_per_key": MAX_SOURCES_PER_KEY,
                "message": f"More than {MAX_SOURCES} telemetry sources (or {MAX_SOURCES_PER_KEY} for one ingest key): "
                           "new ones are grouped under 'overflow'.",
                "link": "/ai/observability?tab=rules"}, "otel:overflow")])
        return self._touch(OVERFLOW_FP, src, now)

    def saw_model(self, src: AiObsSource, model: Optional[str]) -> None:
        if model and model not in (src.models_seen or []) and len(src.models_seen or []) < MAX_MODELS:
            src.models_seen = [*(src.models_seen or []), model]       # a new list: JSON columns track reassignment

    # ── sessions and turns ──
    def session(self, src: AiObsSource, key: str, at: datetime, user: Optional[str]) -> Optional[AiObsSession]:
        key = key[:128]
        ck = (src.id, key)
        s = self.sessions.get(ck)
        if s is None:
            s = (self.db.query(AiObsSession).filter(AiObsSession.tenant_id == self.tid, AiObsSession.source_id == src.id,
                                                   AiObsSession.session_key == key).first())
            if s is None:
                if key in (src.deleted_keys or []):
                    return None                     # an administrator deleted this session: a re-read never records it
                if self.new_sessions >= self.max_new_sessions:
                    return None
                self.new_sessions += 1
                s = AiObsSession(tenant_id=self.tid, source_id=src.id, session_key=key, started_at=at, last_at=at)
                self.db.add(s)
                self.db.flush()
            self.sessions[ck] = s
        if user and not s.user_hash:
            s.user_hash = K.user_hash(self.tid, user)
        return s

    def turn(self, src: AiObsSource, trace_id: str, session_key: str, at: datetime,
             user: Optional[str]) -> Optional[AiObsTurn]:
        """The trace's turn; None (counted as dropped) once the batch's new-turn or new-session cap is reached."""
        ck = (src.id, trace_id)
        t = self.turns.get(ck)
        if t is None:
            t = (self.db.query(AiObsTurn).filter(AiObsTurn.tenant_id == self.tid, AiObsTurn.source_id == src.id,
                                                AiObsTurn.trace_id == trace_id).first())
            if t is None:
                s = self.session(src, session_key, at, user) if self.new_turns < self.max_new_turns else None
                if s is None:
                    self.counts["dropped"] += 1
                    return None
                self.new_turns += 1
                t = AiObsTurn(tenant_id=self.tid, session_id=s.id, source_id=src.id, trace_id=trace_id, started_at=at,
                              ended_at=at)
                self.db.add(t)
                self.db.flush()
                self.span_ids[t.id] = set()
                self.counts["turns"] += 1
            self.turns[ck] = t
        if session_key[:128] != trace_id:
            self._reparent(src, t, session_key, at, user)
        return t

    def _reparent(self, src: AiObsSource, t: AiObsTurn, session_key: str, at: datetime, user: Optional[str]) -> None:
        """A turn first stored under its trace id (no session id yet) moves to its real session when one arrives."""
        cur = self.db.get(AiObsSession, t.session_id)
        if cur is None or cur.session_key != t.trace_id:
            return
        s = self.session(src, session_key, at, user)
        if s is None or s.id == cur.id:
            return
        t.session_id = s.id
        self.db.query(AiObsRuleHit).filter(AiObsRuleHit.turn_id == t.id).update({"session_id": s.id},
                                                                                 synchronize_session=False)
        self.moved_from.add(cur.id)
        self.dirty_turns.add(t.id)

    def rekey(self, src: AiObsSource, t: AiObsTurn, trace_id: str) -> None:
        """A log-built turn (trace id log:<prompt id>) whose trace arrived: drop its log steps, keep the trace's."""
        self.db.query(AiObsPayload).filter(AiObsPayload.turn_id == t.id).delete(synchronize_session=False)
        self.db.query(AiObsSpan).filter(AiObsSpan.turn_id == t.id).delete(synchronize_session=False)
        self.turns.pop((src.id, t.trace_id), None)
        t.trace_id = trace_id
        t.has_content = False
        self.turns[(src.id, trace_id)] = t
        self.span_ids[t.id] = set()
        self.dirty_turns.add(t.id)

    # ── spans ──
    def add_span(self, t: AiObsTurn, f: Dict[str, Any], texts: List[Tuple[str, str]]) -> Optional[AiObsSpan]:
        db = self.db
        seen = self.span_ids.get(t.id)
        if seen is None:
            seen = self.span_ids[t.id] = {r[0] for r in db.query(AiObsSpan.span_id).filter(AiObsSpan.turn_id == t.id)}
        if f["span_id"] in seen:
            return None                                      # an exporter retry: the span is already stored
        seen.add(f["span_id"])
        sp = AiObsSpan(tenant_id=self.tid, turn_id=t.id, **f)
        db.add(sp)
        leak = {"secrets": 0, "pii": 0, "kinds": Counter(), "found": {}}
        for role, raw in texts[:MAX_TEXTS_PER_SPAN]:
            if self.text_left <= 0:
                self.counts["texts_unscanned"] += 1          # past the batch budget: counted, never scanned or kept
                self.unscanned[t.source_id] += 1
                continue
            masked, cut, n, pii = scan_text(raw, self.cfg["pii_mask"], self.text_left, leak["kinds"], leak["found"])
            self.text_left -= min(len(raw), TEXT_CAP, self.text_left)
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


def _resources(data: Dict[str, Any], field: str) -> List[Any]:
    items = data.get(field)
    return items[:MAX_RESOURCES] if isinstance(items, list) else []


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
    raw_name = _s(sp.get("name"), 200) or "span"
    kind = _kind(a, raw_name)
    name = _mask(raw_name)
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
    if kind == "execute_tool" and not tool and raw_name.lower().startswith("execute_tool "):
        tool = raw_name[13:].strip()[:200] or None
    err = is_error_status(sp.get("status")) or a.get("success") is False
    return {"span_id": (str(sp.get("spanId") or "")[:32] or hashlib.sha1(json.dumps(sp, default=str).encode()).hexdigest()[:16]),
            "parent_span_id": str(sp.get("parentSpanId") or "")[:32] or None, "kind": kind, "name": name,
            "started_at": _dt(start), "duration_ms": min(dur, 2 ** 31 - 1), "model": model,
            "provider": provider, "agent_name": _s(a.get("gen_ai.agent.name"), 200), "tool_name": _mask(tool),
            "tokens_in": tin, "tokens_out": tout,
            "cache_read": _int(_first(a, "gen_ai.usage.cache_read_input_tokens", "gen_ai.usage.cache_read_tokens",
                                      "cache_read_tokens")),
            "cache_write": _int(_first(a, "gen_ai.usage.cache_creation_input_tokens", "cache_creation_tokens")),
            "cost_usd": cost, "cost_source": cost_src, "status": "error" if err else "ok",
            "error_type": _mask(_s(a.get("error.type"), 120)) if err else None}


def _session_key(a: Dict[str, Any], res: Dict[str, Any], fallback: str) -> str:
    return str(_first(a, "session.id", "gen_ai.conversation.id", "conversation.id")
               or _first(res, "session.id") or fallback)


def _user(a: Dict[str, Any], res: Dict[str, Any]) -> Optional[str]:
    return _s(_first(a, "user.email", "user.account_uuid", "user.id", "enduser.id")
              or _first(res, "user.email", "user.account_uuid", "user.id", "enduser.id"), 320)


def ingest_traces(b: Batch, data: Dict[str, Any]) -> None:
    now = datetime.utcnow()
    budget = MAX_SPANS
    for rs in _resources(data, "resourceSpans"):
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
            _merge_logged(b, src, trace_id, spans)
            t = b.turn(src, trace_id, _session_key(sa, res, trace_id), _dt(first), _user(ua, res))
            if t is None:
                continue
            has_chat = any(_kind(a, str(sp.get("name") or "")) == "chat" for sp, a in spans)
            for sp, a in spans:
                f = span_fields(sp, a, b.overrides)
                if f["kind"] == "other" and sp is root[0] and has_chat:
                    f["kind"] = "invoke_agent"
                b.saw_model(src, f["model"])
                b.add_span(t, f, texts_of(a, sp.get("events")))


def _merge_logged(b: Batch, src: AiObsSource, trace_id: str, spans) -> None:
    """The same prompt already stored from logs (turn log:<prompt id>) becomes this trace's turn: never counted twice."""
    pid = next((_s(a.get("prompt.id"), 100) for _, a in spans if a.get("prompt.id")), None)
    if not pid or (src.id, trace_id) in b.turns:
        return
    T = AiObsTurn
    logged = b.turns.get((src.id, f"log:{pid}")) or (
        b.db.query(T).filter(T.tenant_id == b.tid, T.source_id == src.id, T.trace_id == f"log:{pid}").first())
    if logged is None or b.db.query(T.id).filter(T.tenant_id == b.tid, T.source_id == src.id,
                                                 T.trace_id == trace_id).first():
        return
    b.rekey(src, logged, trace_id)


# ─── logs (Claude-Code-style events) ─────────────────────────────────────────

def _event_name(rec: Dict[str, Any], a: Dict[str, Any]) -> str:
    body = rec.get("body")
    name = a.get("event.name") or (body.get("stringValue") if isinstance(body, dict) else None) or ""
    return str(name).rsplit(".", 1)[-1].lower()


def ingest_logs(b: Batch, data: Dict[str, Any]) -> None:
    now = datetime.utcnow()
    budget = MAX_SPANS
    for rl in _resources(data, "resourceLogs"):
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
    if t is None:
        return
    dur = _int(a.get("duration_ms")) or 0
    eid = hashlib.sha1(f"{ev}|{ts}|{json.dumps(a, sort_keys=True, default=str)}".encode()).hexdigest()[:16]
    if ev == "user_prompt":
        f = {"span_id": eid, "parent_span_id": None, "kind": "invoke_agent", "name": "user_prompt", "started_at": at,
             "duration_ms": 0, "model": None, "provider": None, "agent_name": None, "tool_name": None, "tokens_in": None,
             "tokens_out": None, "cache_read": None, "cache_write": None, "cost_usd": None, "cost_source": None,
             "status": "ok", "error_type": None}
        if _int(a.get("prompt_length")) is not None:     # sent even when the prompt text is not
            t.prompt_length = _int(a["prompt_length"])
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
    pending = []
    for rm in _resources(data, "resourceMetrics"):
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
                    pt = _parse_point(src, name, kind, p, cumulative)
                    if pt is not None:
                        pending.append(pt)
    last, stored = _known(b, pending)
    for pt in pending:
        _store_point(b, pt, last, stored)


def _parse_point(src: AiObsSource, name: str, kind: str, p: Dict[str, Any], cumulative: bool) -> Optional[Dict[str, Any]]:
    a = attrs(p.get("attributes"))
    raw = _float(p.get("sum")) if kind == "histogram" else _float(_first(p, "asDouble", "asInt"))
    if raw is None:
        return None
    start = nanos(p.get("startTimeUnixNano")) or 0
    series = hashlib.sha256(json.dumps([src.id, name, sorted((k, str(v)) for k, v in a.items()), start if cumulative else 0],
                                       default=str).encode()).hexdigest()
    return {"src": src, "name": name, "a": a, "raw": raw, "series": series, "cumulative": cumulative,
            "ts": _dt(nanos(p.get("timeUnixNano")))}


def _known(b: Batch, pending: List[Dict[str, Any]]) -> Tuple[Dict[str, float], set]:
    """One read for the whole batch: each series' latest raw value and the (series, time) points already stored."""
    M = AiObsMetricPoint
    series = list({pt["series"] for pt in pending})
    last: Dict[str, float] = {}
    stored: set = set()
    if not series:
        return last, stored
    since = min(pt["ts"] for pt in pending)
    for i in range(0, len(series), 500):
        chunk = series[i:i + 500]
        latest = (b.db.query(M.series, func.max(M.ts).label("ts")).filter(M.tenant_id == b.tid, M.series.in_(chunk))
                  .group_by(M.series).subquery())
        for sr, raw in (b.db.query(M.series, M.raw).join(latest, and_(M.series == latest.c.series, M.ts == latest.c.ts))
                        .filter(M.raw.isnot(None))):
            last[sr] = raw
        stored |= {(sr, ts) for sr, ts in b.db.query(M.series, M.ts).filter(M.tenant_id == b.tid, M.series.in_(chunk),
                                                                            M.ts >= since)}
    return last, stored


def _store_point(b: Batch, pt: Dict[str, Any], last: Dict[str, float], stored: set) -> None:
    series, raw, src = pt["series"], pt["raw"], pt["src"]
    if (series, pt["ts"]) in stored:
        return                                               # an exporter retry: the point is already stored
    stored.add((series, pt["ts"]))
    value = raw
    if pt["cumulative"]:
        prev = last.get(series)
        value = raw - prev if prev is not None and raw >= prev else raw
        last[series] = raw
    a = pt["a"]
    model = _s(a.get("model"), 200)
    b.saw_model(src, model)
    if any(pt["name"].endswith(x) for x in COST_METRICS) and pt["ts"].strftime("%Y-%m") == b.month:
        b.month_add[src.id]["metric"] += value
    b.db.add(AiObsMetricPoint(tenant_id=b.tid, source_id=src.id, name=pt["name"], ts=pt["ts"], value=value,
                              raw=raw if pt["cumulative"] else None, series=series, kind=_s(a.get("type"), 16),
                              model=model, session_key=_s(a.get("session.id"), 128)))
    b.counts["points"] += 1


# ─── aggregates ──────────────────────────────────────────────────────────────

IDLE_GAP = timedelta(minutes=15)    # no step for this long = nobody was working (left open, resumed days later)


def active_ms(rows) -> int:
    """Time the turn was actually busy: its steps merged, plus the short waits between them. A gap longer than IDLE_GAP
    is idle time and does not count; the turn's own wrapper step spans everything, so it counts only when alone."""
    steps = [r for r in rows if r.kind != "invoke_agent"] or list(rows)
    spans = sorted((r.started_at, r.started_at + timedelta(milliseconds=r.duration_ms or 0)) for r in steps)
    total, cur_s, cur_e = timedelta(0), spans[0][0], spans[0][1]
    for s, e in spans[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
            continue
        total += cur_e - cur_s
        if s - cur_e <= IDLE_GAP:
            total += s - cur_e
        cur_s, cur_e = s, e
    total += cur_e - cur_s
    return min(int(total.total_seconds() * 1000), 2 ** 31 - 1)


def refresh_turn(db: Session, t: AiObsTurn) -> None:
    S = AiObsSpan
    rows = db.query(S.kind, S.started_at, S.duration_ms, S.model, S.tokens_in, S.tokens_out, S.cache_read,
                    S.cache_write, S.cost_usd, S.status).filter(S.turn_id == t.id).all()
    if not rows:
        return
    t.spans = len(rows)
    t.started_at = min(r.started_at for r in rows)
    t.ended_at = max(r.started_at + timedelta(milliseconds=r.duration_ms or 0) for r in rows)
    t.duration_ms = active_ms(rows)
    t.tool_calls = sum(1 for r in rows if r.kind == "execute_tool")
    # model calls carry the usage; an agent span's totals repeat it, so those count only when there is no chat step
    usage = [r for r in rows if r.kind == "chat"] or rows
    t.tokens_in = sum(r.tokens_in or 0 for r in usage)
    t.tokens_out = sum(r.tokens_out or 0 for r in usage)
    t.cache_read = sum(r.cache_read or 0 for r in usage)
    t.cache_write = sum(r.cache_write or 0 for r in usage)
    costs = [r.cost_usd for r in usage if r.cost_usd is not None]
    t.cost_usd = round(sum(costs), 8) if costs else None
    # an error is a failed answer (a model call or the turn itself: API error, crash); a failed tool step (a command
    # exiting 1) is the AI's work going on, counted apart
    t.errors = sum(1 for r in rows if r.status == "error" and r.kind in ANSWER_KINDS)
    t.failed_steps = sum(1 for r in rows if r.status == "error" and r.kind not in ANSWER_KINDS)
    t.status = "error" if t.errors else "ok"
    by_model: Dict[str, int] = defaultdict(int)
    for r in rows:
        if r.model:
            by_model[r.model] += (r.tokens_in or 0) + (r.tokens_out or 0) + 1
    t.model = max(by_model, key=by_model.get) if by_model else None


def refresh_session(db: Session, s: AiObsSession) -> None:
    T = AiObsTurn
    # prompts: turns a person began (a background task's or another session's message is not one)
    r = (db.query(func.count(T.id).filter(T.by_person.isnot(False)), func.min(T.started_at), func.max(T.ended_at), func.coalesce(func.sum(T.duration_ms), 0),
                  func.coalesce(func.sum(T.tokens_in), 0), func.coalesce(func.sum(T.tokens_out), 0),
                  func.coalesce(func.sum(T.cache_read), 0), func.coalesce(func.sum(T.cache_write), 0), func.sum(T.cost_usd),
                  func.coalesce(func.sum(T.errors), 0), func.coalesce(func.sum(T.rule_hits), 0),
                  func.coalesce(func.sum(T.failed_steps), 0))
         .filter(T.session_id == s.id).one())
    s.turns, s.duration_ms, s.tokens_in, s.tokens_out = int(r[0]), int(r[3]), int(r[4]), int(r[5])
    if r[1] is not None:
        s.started_at, s.last_at = r[1], r[2]
    s.cache_read, s.cache_write = int(r[6]), int(r[7])
    s.cost_usd = round(float(r[8]), 8) if r[8] is not None else None
    s.errors, s.rule_hits, s.failed_steps = int(r[9]), int(r[10]), int(r[11])


def _add_counters(b: Batch) -> None:
    """Month spend and unscanned texts, added in SQL (col = col + x): concurrent batches of one source never lose
    each other's share. The month guard skips a source whose month another batch has started since."""
    S = AiObsSource
    now = datetime.utcnow()
    for sid, add in b.month_add.items():
        if add["span"] or add["metric"]:
            b.db.query(S).filter(S.id == sid, S.month == b.month).update({
                S.month_span_usd: func.coalesce(S.month_span_usd, 0.0) + add["span"],
                S.month_metric_usd: func.coalesce(S.month_metric_usd, 0.0) + add["metric"]}, synchronize_session=False)
    for sid, n in b.unscanned.items():
        b.db.query(S).filter(S.id == sid).update({S.texts_unscanned: func.coalesce(S.texts_unscanned, 0) + n,
                                                  S.unscanned_at: now}, synchronize_session=False)
    for src in b.sources.values():
        if src.id in b.month_add or src.id in b.unscanned:
            b.db.expire(src, ["month_span_usd", "month_metric_usd", "texts_unscanned", "unscanned_at"])


def finish(b: Batch) -> None:
    """Recompute the aggregates of every turn and session the batch touched; add to the month's spend."""
    b.db.flush()
    sessions = set(b.moved_from)
    for t in b.turns.values():
        if t.id in b.dirty_turns:
            before = t.cost_usd or 0.0
            refresh_turn(b.db, t)
            if t.started_at.strftime("%Y-%m") == b.month:
                b.month_add[t.source_id]["span"] += (t.cost_usd or 0.0) - before
            sessions.add(t.session_id)
    b.db.flush()
    _add_counters(b)
    for sid in sessions:
        s = b.db.get(AiObsSession, sid)
        if s is None:
            continue
        refresh_session(b.db, s)
        if sid in b.moved_from and not s.turns:
            b.db.delete(s)                                   # the trace-id session its only turn left
    b.db.flush()


INGESTERS = {"traces": ingest_traces, "logs": ingest_logs, "metrics": ingest_metrics}
