"""AI Observability API (/ai-observability, plan §8.27): Insights, Sessions, session detail, agent graph and
behaviour, sources, rules and evidence, review / discovery / datasets / eval jobs, ingest keys, settings and the
onboarding snippets.

Read with assets:ai_governance:view. Keys, settings, rules, approvals, reviews, datasets, eval jobs and deletes need
admin:settings:edit (the AI gateway's pattern). Captured text is read only with admin:settings:edit, and every read
and every deletion writes an audit row that never holds the text. Every query is scoped to the caller's tenant.
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from grc.models import get_db
from grc.routers.admin_router import check_permission, require_permission

from . import evals, keys as K, link, retention, rules, stats
from .models import AiObsEvalJob, AiObsKey, AiObsPayload, AiObsRuleHit, AiObsSession, AiObsSource, AiObsSpan, AiObsTurn

VIEW = "assets:ai_governance:view"
EDIT = "admin:settings:edit"
router = APIRouter(prefix="/ai-observability", tags=["AI observability"])
require_view = require_permission(VIEW)
require_edit = require_permission(EDIT)
Range = Literal["15m", "1h", "24h", "2d", "3d", "7d", "14d", "30d", "60d", "90d"]
MAX_DELETE_IDS = 1000
AUDIT_IDS = 5000
PLACEHOLDER_KEY = "<your CAIVA ingest key>"
RUN_EVERY_SECONDS = 300            # one manual run per eval job per 5 minutes
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(v: Any) -> Any:
    """A cell a spreadsheet would run as a formula is prefixed with a quote (CSV formula injection)."""
    return "'" + v if isinstance(v, str) and v.startswith(_FORMULA_START) else v


def _tenant(db: Session) -> int:
    t = K.tenant_row(db)
    if t is None:
        raise HTTPException(404, "No tenant")
    return t.id


def _who(user) -> str:
    return getattr(user, "email", None) or getattr(user, "username", None) or f"user {user.id}"


def _audit(request: Request, db: Session, user, tid: int, action: str, rtype: str, rid, name: str, summary: str,
           before=None, after=None) -> None:
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action=action, resource_type=rtype, resource_id=rid,
                         resource_name=name, resource_url="/ai/observability", summary=summary, before=before, after=after,
                         ip_address=request.client.host if request.client else None)


# ─── monitoring ──────────────────────────────────────────────────────────────

@router.get("/insights", description="Cards, trends, latency by model, requests and errors, by model, data health")
def insights(range: Range = "24h", source_id: Optional[int] = None, host_id: Optional[int] = None, gateway: bool = False,   # gateway calls live under AI gateway -> Activity (owner 2026-12-14)
             stream: Optional[str] = Query(None, max_length=64), agent: Optional[str] = Query(None, max_length=200),
             app: Optional[str] = Query(None, max_length=200), model: Optional[str] = Query(None, max_length=200),
             db: Session = Depends(get_db), user=Depends(require_view)):
    return stats.insights(db, _tenant(db), range, source_id, gateway, stream=stream, agent=agent, host_id=host_id,
                          app=app, model=model)


@router.get("/sessions", description="Sessions from AI apps on PCs (gateway=true adds AI gateway calls), searchable and paged")
def sessions(range: Range = "24h", q: Optional[str] = Query(None, max_length=200), source_id: Optional[int] = None,
             host_id: Optional[int] = None, status: Optional[Literal["ok", "error"]] = None, gateway: bool = False,   # gateway calls live under AI gateway -> Activity (owner 2026-12-14)
             page: int = Query(1, ge=1),
             page_size: int = Query(25, ge=1, le=100), sort: str = Query("-last_activity", max_length=20),
             stream: Optional[str] = Query(None, max_length=64), agent: Optional[str] = Query(None, max_length=200),
             since: Optional[datetime] = Query(None, description="custom dates (with until): override range"),
             until: Optional[datetime] = None, app: Optional[str] = Query(None, max_length=200), model: Optional[str] = Query(None, max_length=200),
             db: Session = Depends(get_db), user=Depends(require_view)):
    since, until = _naive(since), _naive(until)
    if since and until and since > until:
        raise HTTPException(422, "since must be on or before until.")
    tid = _tenant(db)
    text = check_permission(user, db, EDIT)
    out = stats.sessions_list(db, tid, rng=range, q=q, source_id=source_id, status=status, include_gateway=gateway,
                              page=page, page_size=page_size, sort=sort, with_text=text, stream=stream, agent=agent,
                              host_id=host_id, since_at=since, until_at=until, app=app, model=model)
    return {**out, "capture_text": K.settings_of(K.tenant_row(db))["capture_text"], "can_read_content": text}


@router.get("/local-usage", description="One host's AI usage read off its AI programs' session files (agent / agentless)")
def local_usage_for_host(host_id: int, key: Optional[str] = Query(None, max_length=64),
                         since: Optional[datetime] = None, until: Optional[datetime] = None,
                         host_user: Optional[str] = Query(None, max_length=128), offset: int = Query(0, ge=0),
                         limit: int = Query(25, ge=1, le=100), db: Session = Depends(get_db), user=Depends(require_view)):
    from .local_usage import host_usage
    return host_usage(db, _tenant(db), host_id, key, _naive(since), _naive(until), host_user, offset, limit)


@router.get("/summary", description="AI usage for the AI Overview: apps, people and PCs, per day, rule hits and the "
            "open findings they raised (read-only)")
def summary_view(range: Range = "30d", db: Session = Depends(get_db), user=Depends(require_view)):
    from .summary import summary
    return summary(db, _tenant(db), range)


@router.get("/net-usage", description="AI services used (network watch): one host's, or every host's without host_id")
def net_usage_view(host_id: Optional[int] = None, since: Optional[datetime] = None, until: Optional[datetime] = None,
                   db: Session = Depends(get_db), user=Depends(require_view)):
    from .net_usage import usage
    return usage(db, _tenant(db), host_id, _naive(since), _naive(until))


@router.get("/pcs", description="PCs with any AI evidence (apps, keys, AI traffic, gateway calls), most recent first; "
            "search by name or IP")
def pcs_list(q: Optional[str] = Query(None, max_length=100), limit: int = Query(50, ge=1, le=50),
             offset: int = Query(0, ge=0), days: int = Query(30, ge=1, le=90), db: Session = Depends(get_db),
             user=Depends(require_view)):
    from .pcs import pc_list
    return pc_list(db, _tenant(db), q, limit, offset, days)


@router.get("/pcs/{host_id}", description="One PC: keys found on it, its AI traffic, its gateway calls, its AI apps "
            "and chats (no key, no captured text)")
def pc_view(host_id: int, days: int = Query(30, ge=1, le=90), db: Session = Depends(get_db), user=Depends(require_view)):
    from .pcs import pc_detail
    out = pc_detail(db, _tenant(db), host_id, days)
    if out is None:
        raise HTTPException(404, "No such PC")
    return out


def _naive(v: Optional[datetime]) -> Optional[datetime]:
    """A query date in UTC without its zone (the tables store naive UTC)."""
    if v is None or v.tzinfo is None:
        return v
    from datetime import timezone
    return v.astimezone(timezone.utc).replace(tzinfo=None)


def _session(db: Session, tid: int, sid: int) -> AiObsSession:
    s = db.query(AiObsSession).filter(AiObsSession.tenant_id == tid, AiObsSession.id == sid).first()
    for _ in range(8):      # a copy filed under its chat opens the chat
        if s is None or not s.merged_into:
            break
        s = db.query(AiObsSession).filter(AiObsSession.tenant_id == tid, AiObsSession.id == s.merged_into).first()
    if s is None:
        raise HTTPException(404, "Session not found")
    return s


@router.get("/sessions/{sid}", description="One session: cards, ribbon, turns with their steps, hotspots, rule hits")
def session_detail(sid: str, db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    if sid.startswith("gw:"):
        out = stats.gateway_session_detail(db, tid, sid)
        if out is None:
            raise HTTPException(404, "Session not found")
        return out
    if not sid.isdigit():
        raise HTTPException(404, "Session not found")
    s = _session(db, tid, int(sid))
    out = stats.session_detail(db, tid, s, check_permission(user, db, EDIT))
    _with_findings(db, tid, out["rule_hits"])
    out["background"] = len(background_tasks(db, tid, s, False))
    out["tool_calls"] = sum(t["tool_calls"] or 0 for t in out["turns"])
    out["files"] = len((s.activity or {}).get("files") or {})    # distinct files touched (the most used 200 are kept)
    return out


def _turn(db: Session, tid: int, turn_id: int) -> AiObsTurn:
    t = db.query(AiObsTurn).filter(AiObsTurn.tenant_id == tid, AiObsTurn.id == turn_id).first()
    if t is None:
        raise HTTPException(404, "Turn not found")
    return t


@router.get("/turns/{turn_id}/content", description="The turn's captured prompt, reply and tool text (admins; audited)")
def turn_content(turn_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    t = _turn(db, tid, turn_id)
    if not check_permission(user, db, EDIT):
        return {"status": "restricted", "items": []}
    rows = db.query(AiObsPayload).filter(AiObsPayload.tenant_id == tid, AiObsPayload.deleted_at.is_(None), AiObsPayload.turn_id == t.id).order_by(AiObsPayload.id).all()
    if not rows:
        s = db.get(AiObsSession, t.session_id)
        return {"status": "deleted" if s is not None and s.content_deleted_at else "not_captured", "items": [],
                "deleted_by": s.content_deleted_by if s is not None else None,
                "deleted_at": stats.iso(s.content_deleted_at) if s is not None else None}
    _audit(request, db, user, tid, "view", "ai_observability_turn", t.id, t.trace_id,
           f"Viewed the captured text of AI observability turn {t.id}")
    db.commit()
    return {"status": "available", "items": [{"span_id": p.span_id, "role": p.role, "text": p.text, "truncated": p.truncated,
                                              "secrets_masked": p.secrets_masked, "pii_masked": p.pii_masked} for p in rows]}


CHAT_PAGE = 20


@router.get("/sessions/{sid}/conversation", description="A page of the session as a chat: each turn's prompt, answer "
                                                         "and tool calls in order, with its timing (admins; audited)")
def session_conversation(sid: int, request: Request, offset: int = Query(0, ge=0), limit: int = Query(CHAT_PAGE, ge=1, le=50),
                         since: Optional[datetime] = None, until: Optional[datetime] = None,
                         only: Optional[Literal["errors", "rule_hits"]] = None, q: Optional[str] = Query(None, max_length=200),
                         tail: bool = Query(False, description="the last page (the most recent turns), as a chat opens"),
                         db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    s = _session(db, tid, sid)
    can_read = check_permission(user, db, EDIT)
    T = AiObsTurn
    base = db.query(T).filter(T.tenant_id == tid, T.session_id == s.id)
    # each turn keeps its number in the whole session, whatever the filter
    numbered = {tid_: i for i, (tid_,) in enumerate(base.with_entities(T.id).order_by(T.started_at, T.id), 1)}
    # a person's prompts are numbered on their own; a turn begun by a background task or another session has none
    prompt_no, n = {}, 0
    for tid_, by_person in base.with_entities(T.id, T.by_person).order_by(T.started_at, T.id):
        if by_person is not False:
            n += 1
            prompt_no[tid_] = n
    since, until = _naive(since), _naive(until)
    if since:
        base = base.filter(T.started_at >= since)
    if until:
        base = base.filter(T.started_at <= until)
    if only == "errors":
        base = base.filter(T.errors > 0)
    elif only == "rule_hits":
        base = base.filter(T.rule_hits > 0)
    if q and q.strip() and can_read:      # text search needs the right to read the text
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        in_session = db.query(T.id).filter(T.tenant_id == tid, T.session_id == s.id)
        hit = db.query(AiObsPayload.turn_id).filter(AiObsPayload.tenant_id == tid, AiObsPayload.deleted_at.is_(None), AiObsPayload.turn_id.in_(in_session),
                                                     AiObsPayload.text.ilike(like, escape="\\"))
        base = base.filter(T.id.in_(hit))
    total = base.count()
    if tail:
        offset = max(0, total - limit)
    turns = base.order_by(T.started_at, T.id).offset(offset).limit(limit).all()
    ids = [t.id for t in turns]
    texts: Dict[int, list] = {}
    tools: Dict[tuple, Any] = {}
    used: Dict[int, Dict[str, int]] = {}
    for sp in db.query(AiObsSpan.turn_id, AiObsSpan.tool_name).filter(
            AiObsSpan.tenant_id == tid, AiObsSpan.turn_id.in_(ids or [-1]), AiObsSpan.kind == "execute_tool"):
        d = used.setdefault(sp.turn_id, {})
        d[sp.tool_name or "tool"] = d.get(sp.tool_name or "tool", 0) + 1
    subs: Dict[str, list] = {}
    if can_read and ids:
        for p in (db.query(AiObsPayload).filter(AiObsPayload.tenant_id == tid, AiObsPayload.deleted_at.is_(None), AiObsPayload.turn_id.in_(ids))
                  .order_by(AiObsPayload.id)):
            if p.agent and not p.agent.startswith("@"):
                continue                              # a sub-agent's own line: shown under the step that started it
            texts.setdefault(p.turn_id, []).append(p)
        started = {p.agent[1:] for ps in texts.values() for p in ps if p.agent and p.agent.startswith("@")}
        if started:                                   # their lines may sit in a later turn (they ran on in the background)
            in_session = db.query(T.id).filter(T.tenant_id == tid, T.session_id == s.id)
            for p in (db.query(AiObsPayload).filter(AiObsPayload.tenant_id == tid, AiObsPayload.deleted_at.is_(None), AiObsPayload.turn_id.in_(in_session),
                                                    AiObsPayload.agent.in_(sorted(started))).order_by(AiObsPayload.id)):
                subs.setdefault(p.agent, []).append(p)
        call_ids = {p.span_id for ps in list(texts.values()) + list(subs.values()) for p in ps
                    if p.role.startswith("tool") and p.span_id}
        for sp in db.query(AiObsSpan.turn_id, AiObsSpan.span_id, AiObsSpan.tool_name, AiObsSpan.status, AiObsSpan.duration_ms) \
                .filter(AiObsSpan.tenant_id == tid, AiObsSpan.turn_id.in_(ids), AiObsSpan.kind == "execute_tool"):
            tools[sp.span_id] = sp
        missing = sorted(call_ids - set(tools))
        for chunk in (missing[i:i + 500] for i in range(0, len(missing), 500)):
            in_session = db.query(T.id).filter(T.tenant_id == tid, T.session_id == s.id)
            for sp in db.query(AiObsSpan.turn_id, AiObsSpan.span_id, AiObsSpan.tool_name, AiObsSpan.status,
                               AiObsSpan.duration_ms).filter(AiObsSpan.tenant_id == tid, AiObsSpan.turn_id.in_(in_session),
                                                             AiObsSpan.span_id.in_(chunk), AiObsSpan.kind == "execute_tool"):
                tools[sp.span_id] = sp
        if texts:
            _audit(request, db, user, tid, "view", "ai_observability_session", s.id, s.session_key,
                   f"Viewed the captured text of {len(texts)} turn(s) of AI observability session {s.id}")
            db.commit()

    def item(p):
        sp = tools.get(p.span_id) if p.role.startswith("tool") else None
        return {"id": p.id, "role": p.role, "text": p.text, "truncated": p.truncated, "secrets_masked": p.secrets_masked,
                "pii_masked": p.pii_masked, "span_id": p.span_id, "tool": sp.tool_name if sp is not None else None,
                "tool_status": sp.status if sp is not None else None, "tool_ms": sp.duration_ms if sp is not None else None,
                "at": stats.iso(p.at), "agent": (p.agent or "").lstrip("@") or None}

    return {"total": total, "turns_in_session": len(numbered), "offset": offset, "can_read_content": can_read,
            "content_deleted": bool(s.content_deleted_at),
            "turns": [{"id": t.id, "idx": numbered.get(t.id, offset + i + 1), "prompt_no": prompt_no.get(t.id),
                       "by_person": t.by_person is not False, "started_at": stats.iso(t.started_at),
                       "ended_at": stats.iso(t.ended_at), "duration_ms": t.duration_ms,
                       "first_token_ms": t.first_token_ms, "model": t.model, "tokens_in": t.tokens_in,
                       "tokens_out": t.tokens_out, "cache_read": t.cache_read, "cache_write": t.cache_write,
                       "cost_usd": t.cost_usd, "status": t.status, "errors": t.errors, "rule_hits": t.rule_hits,
                       "tool_calls": t.tool_calls,
                       "tools_used": sorted(({"name": k, "count": v} for k, v in used.get(t.id, {}).items()),
                                            key=lambda x: -x["count"]),
                       "items": [item(p) for p in in_order(texts.get(t.id, []))]}
                      for i, t in enumerate(turns)],
            "agents": {a: {"id": a, "items": [item(p) for p in in_order(ps)]} for a, ps in subs.items()}}


@router.get("/sessions/{sid}/calls/{call_id}", description="One tool call of a session (e.g. the one a background task "
                                                          "notice names): what it was asked, its result, and the sub-agent "
                                                          "it started, with the turn it belongs to (admins; audited)")
def session_call(sid: int, call_id: str, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    from grc.modules.ai_observability.local_usage import _sid
    tid = _tenant(db)
    s = _session(db, tid, sid)
    if not call_id or len(call_id) > 200:
        raise HTTPException(400, "Unknown call id.")
    T, span_id = AiObsTurn, _sid(call_id)
    in_session = db.query(T.id).filter(T.tenant_id == tid, T.session_id == s.id)
    sp = (db.query(AiObsSpan).filter(AiObsSpan.tenant_id == tid, AiObsSpan.turn_id.in_(in_session),
                                     AiObsSpan.span_id == span_id).first())
    if sp is None:
        raise HTTPException(404, "This step was not read (it may be older than the days read so far).")
    ps = (db.query(AiObsPayload).filter(AiObsPayload.tenant_id == tid, AiObsPayload.deleted_at.is_(None), AiObsPayload.turn_id.in_(in_session),
                                        AiObsPayload.span_id == span_id).order_by(AiObsPayload.id).all())
    started = next((p.agent[1:] for p in ps if p.agent and p.agent.startswith("@")), None)
    subs = (db.query(AiObsPayload).filter(AiObsPayload.tenant_id == tid, AiObsPayload.deleted_at.is_(None), AiObsPayload.turn_id.in_(in_session),
                                          AiObsPayload.agent == started).order_by(AiObsPayload.id).all()) if started else []
    tools = {x.span_id: x for x in db.query(AiObsSpan).filter(
        AiObsSpan.tenant_id == tid, AiObsSpan.turn_id.in_(in_session), AiObsSpan.kind == "execute_tool",
        AiObsSpan.span_id.in_({p.span_id for p in ps + subs if p.span_id} or {""}))}
    ordered = db.query(T.id).filter(T.tenant_id == tid, T.session_id == s.id).order_by(T.started_at, T.id).all()
    idx = next((i for i, (tid_,) in enumerate(ordered, 1) if tid_ == sp.turn_id), None)
    _audit(request, db, user, tid, "view", "ai_observability_session", s.id, s.session_key,
           f"Viewed one step's captured text of AI observability session {s.id}")
    db.commit()

    def item(p):
        x = tools.get(p.span_id) if p.role.startswith("tool") else None
        return {"id": p.id, "role": p.role, "text": p.text, "truncated": p.truncated, "secrets_masked": p.secrets_masked,
                "pii_masked": p.pii_masked, "span_id": p.span_id, "tool": x.tool_name if x is not None else None,
                "tool_status": x.status if x is not None else None, "tool_ms": x.duration_ms if x is not None else None,
                "at": stats.iso(p.at), "agent": (p.agent or "").lstrip("@") or None}
    run = next((_run(t) for t in background_tasks(db, tid, s, False) if t["started_span_id"] == span_id), None)
    return {"call_id": span_id, "tool": sp.tool_name, "status": sp.status, "duration_ms": sp.duration_ms,
            "started_at": stats.iso(sp.started_at), "turn_idx": idx, "items": [item(p) for p in in_order(ps)],
            "run": run,      # a background task or sub-agent: how it went (its call's own duration is only its launch)
            "agent": {"id": started, "items": [item(p) for p in in_order(subs)], "run": run} if started else None}


def _run(task: Dict[str, Any]) -> Dict[str, Any]:
    return {k: task[k] for k in ("status", "started_at", "ended_at", "duration_ms", "finished_turn_idx")}


_BG_STATUS = {"completed": "done", "failed": "failed", "killed": "stopped", "stopped": "stopped"}
_BG_ID = re.compile(r"\bwith ID: ([A-Za-z0-9_-]{4,40})")       # "Command running in background with ID: b01i11aq7."
# a call asked to run in the background: Claude Code run_in_background, Gemini CLI is_background, Copilot Chat isBackground
_BG_FLAG = re.compile(r'"(?:run_in_background|is_background|isBackground)"\s*:\s*true')
# Codex: a command still running when its call returned ("Script running with cell ID 1", older "Process running with
# session ID 7"); a later wait / write_stdin call on that id gets its end ("Script completed", "Process exited with code 0")
_CX_RUNNING = re.compile(r"^(?:Script running with cell ID|Process running with session ID) (\w+)")
_CX_ON = re.compile(r'"(?:cell_id|session_id)"\s*:\s*"?(\w+)')
_CX_CODE = re.compile(r"(?:Process exited with code|Exit code:) (-?\d+)")
RUNNING_FOR = timedelta(days=1)       # no finish notice and the session quiet longer than this: "unknown", not "running"


def _chunks(xs, n: int = 500):
    xs = sorted(xs)
    return (xs[i:i + n] for i in range(0, len(xs), n))


def _bg_title(text: Optional[str]) -> Optional[str]:
    """What a background call was asked: its description, command or task (the stored, masked tool input)."""
    if not text:
        return None
    try:
        a = json.loads(text)
    except ValueError:
        a = None
    v = next((a[k] for k in ("description", "command", "prompt") if isinstance(a, dict) and isinstance(a.get(k), str)
              and a[k].strip()), None) if isinstance(a, dict) else text
    return v.strip()[:200] if isinstance(v, str) else None


def _codex_jobs(db: Session, live: tuple) -> Dict[str, tuple]:
    """Codex commands that ran on after their call returned: call span id -> (the payload that ended it, its notice
    fields), or None while no wait call has seen it end."""
    P = AiObsPayload
    started = {}
    for p in db.query(P.span_id, P.text).filter(*live, P.role == "tool_output",
                                                 P.text.like("% running with % ID %")).order_by(P.id):
        m = _CX_RUNNING.match(p.text or "")
        if m:
            started.setdefault(m.group(1), p.span_id)       # a cell id is not reused within a session
    out: Dict[str, Optional[tuple]] = {sid_: None for sid_ in started.values()}
    if not started:
        return out
    polls = {p.span_id: _CX_ON.search(p.text or "") for p in db.query(P.span_id, P.text).filter(
        *live, P.role == "tool_input", P.text.like("%cell_id%") | P.text.like("%session_id%"))}
    polls = {k: m.group(1) for k, m in polls.items() if m and m.group(1) in started}
    for chunk in _chunks(polls):
        for p in db.query(P.span_id, P.text, P.at, P.turn_id, P.id).filter(*live, P.role == "tool_output",
                                                                             P.span_id.in_(chunk)).order_by(P.at, P.id):
            t, job = (p.text or "")[:2000], started[polls[p.span_id]]
            if out.get(job) is not None or not (t.startswith("aborted") or "Script completed" in t[:200]
                                                or "Process exited with code" in t[:200]):
                continue                                    # still running when this wait returned
            code = _CX_CODE.search(t)
            status = "stopped" if t.startswith("aborted") else "failed" if code and code.group(1) != "0" else "completed"
            out[job] = (p, {"status": status})
    return out


def background_tasks(db: Session, tid: int, s: AiObsSession, can_read: bool) -> List[Dict[str, Any]]:
    """The jobs a session started that ran on beside the chat: commands run in the background, and sub-agents. Each
    finishes with a <task-notification> notice (matched by its tool-use-id, else its task id). Found from the steps
    (kept with text capture off too: the background flag on the call's name, the notice as a "task <status>" step);
    what each was asked and its summary come from the stored text. Sources read before the steps kept these
    (read_rev < READ_REV) are also searched in the text."""
    from grc.modules.ai_observability.local_usage import ASYNC_LAUNCH, BG_SUFFIX, READ_REV, _key_of, _sid, task_notice
    T, P, S = AiObsTurn, AiObsPayload, AiObsSpan
    order = [r[0] for r in db.query(T.id).filter(T.tenant_id == tid, T.session_id == s.id).order_by(T.started_at, T.id)]
    if not order:
        return []
    numbered = {t: i for i, t in enumerate(order, 1)}
    in_session = db.query(T.id).filter(T.tenant_id == tid, T.session_id == s.id)
    live = P.tenant_id == tid, P.deleted_at.is_(None), P.turn_id.in_(in_session)
    src = db.get(AiObsSource, s.source_id)
    key = _key_of(src) if src is not None else None
    in_session_steps = S.tenant_id == tid, S.turn_id.in_(in_session)
    calls = db.query(S.span_id, S.name).filter(*in_session_steps, S.kind == "execute_tool",
                                               or_(S.name.like(f"%{BG_SUFFIX}"), S.tool_name.in_(("Agent", "Task"))))
    bg, agent_calls = set(), set()             # calls run in the background; sub-agent calls (either way)
    for sid_, name in calls:
        (bg if name.endswith(BG_SUFFIX) else agent_calls).add(sid_)
    ends = {}                                    # call id -> its "task <status>" step (the notice, no text needed)
    for sp in db.query(S.parent_span_id, S.name, S.started_at, S.turn_id).filter(*in_session_steps, S.kind == "other",
                                                                                  S.name.like("task %")):
        if sp.parent_span_id:
            ends[sp.parent_span_id] = sp
    if key is None or (src.read_rev or 0) < READ_REV:      # read before the steps kept the flag: the text tells
        bg |= {p.span_id for p in db.query(P.span_id, P.text).filter(*live, P.role == "tool_input",
                                                                      P.text.ilike("%background%"))
               if _BG_FLAG.search(p.text or "")}
    codex = _codex_jobs(db, live) if key in (None, "codex") else {}     # only Codex writes these (two text scans)
    bg |= set(codex)
    agents = {p.span_id: p.agent[1:] for p in db.query(P.span_id, P.agent).filter(*live, P.role == "tool_output",
                                                                                   P.agent.like("@%"))}
    notices = []
    for p in db.query(P.id, P.turn_id, P.at, P.text).filter(*live, P.role == "event", P.text.like("%<task-notification>%")):
        n = task_notice(p.text)
        if n:
            notices.append((p, n))
    notices.sort(key=lambda r: (r[0].at or datetime.min, r[0].id))         # the latest notice of a task wins
    ids = bg | agent_calls | set(agents) | set(ends) | {_sid(n["tool-use-id"]) for _, n in notices if n.get("tool-use-id")}
    spans, texts, outs = {}, {}, {}
    for chunk in _chunks(ids):
        for sp in db.query(S).filter(*in_session_steps, S.kind == "execute_tool", S.span_id.in_(chunk)):
            spans[sp.span_id] = sp
        # what it was asked (whole: it is JSON); of the result only its start (the task id) and the item's id
        for p in (db.query(P.span_id, P.text).filter(*live, P.role == "tool_input", P.span_id.in_(chunk))
                  if can_read else ()):
            texts[p.span_id] = p.text
        for p in db.query(P.id, P.span_id, func.substr(P.text, 1, 400)).filter(*live, P.role == "tool_output",
                                                                               P.span_id.in_(chunk)):
            outs[p.span_id] = (p[0], p[2])
    task_of = {}                                                           # a task's own id -> the call that started it
    for sid_, sp in spans.items():
        m = _BG_ID.search((outs.get(sid_) or (None, ""))[1] or "")
        for k in (agents.get(sid_), m.group(1) if m else None):
            if k:
                task_of[k] = sid_
    done = {k: (sp.started_at, sp.turn_id, None, {"status": sp.name[5:]}) for k, sp in ends.items()}
    done.update({k: (v[0].at, v[0].turn_id, v[0].id, v[1]) for k, v in codex.items() if v})
    for p, n in notices:
        sid_ = _sid(n["tool-use-id"]) if n.get("tool-use-id") else task_of.get(n.get("task-id") or "")
        if sid_ in spans:
            done[sid_] = (p.at, p.turn_id, p.id, n)
    # sub-agents launched in the background (stored before the call's step kept that): they end with their notice
    launched = {k for k, (_i, t) in outs.items() if (t or "").lstrip().startswith(ASYNC_LAUNCH)}
    now, out = datetime.utcnow(), []
    for sid_, sp in spans.items():
        agent = agents.get(sid_)
        ended, status, fin, item, summary = None, None, None, None, None
        if sid_ in done:
            ended, turn_id, item, n = done[sid_]
            status = _BG_STATUS.get((n.get("status") or "").lower(), "unknown")
            fin, summary = numbered.get(turn_id), n.get("summary")
        elif sid_ not in bg and sid_ not in launched and (sid_ in outs or sp.duration_ms):
            # a sub-agent run in the foreground: it ended with its call's result (that item, when text is kept)
            ended = sp.started_at + timedelta(milliseconds=sp.duration_ms or 0)
            status, fin = ("failed" if sp.status == "error" else "done"), numbered.get(sp.turn_id)
            item = outs[sid_][0] if sid_ in outs else None
        else:
            status = "running" if now - s.last_at <= RUNNING_FOR else "unknown"
        end = ended or (now if status == "running" else None)
        out.append({"id": sid_, "kind": "agent" if agent or sp.tool_name in ("Agent", "Task") else "command",
                    "name": sp.tool_name or sp.name, "title": _bg_title(texts.get(sid_)) if can_read else None,
                    "summary": summary[:200] if can_read and summary else None,
                    "started_at": stats.iso(sp.started_at), "ended_at": stats.iso(ended),
                    "duration_ms": max(0, int((end - sp.started_at).total_seconds() * 1000)) if end else None,
                    "status": status, "started_turn_idx": numbered.get(sp.turn_id), "finished_turn_idx": fin,
                    "agent_id": agent, "started_span_id": sid_, "finished_item_id": item if can_read else None})
    return sorted(out, key=lambda r: (r["started_at"] or "", r["id"]))


@router.get("/sessions/{sid}/background", description="The session's background jobs (commands run in the background, "
                                                       "sub-agents): when each started and finished and how it ended "
                                                       "(what each was asked: admins; audited)")
def session_background(sid: int, request: Request, db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    s = _session(db, tid, sid)
    can_read = check_permission(user, db, EDIT)
    tasks = background_tasks(db, tid, s, can_read)
    if can_read and any(t["title"] or t["summary"] for t in tasks):
        _audit(request, db, user, tid, "view", "ai_observability_session", s.id, s.session_key,
               f"Viewed the background tasks' captured text of AI observability session {s.id}")
        db.commit()
    return {"tasks": tasks}


def in_order(ps: list) -> list:
    """A chat's lines in the order they were written; lines stored before their time was kept stay in storage order
    (each placed by the time of the line stored just before it)."""
    # a line stored twice (once before the line keys changed, without a time; once on the re-read, with its time):
    # only the timed copy is shown
    timed = {(p.turn_id, p.role, p.text) for p in ps if p.at is not None}
    ps = [p for p in ps if p.at is not None or (p.turn_id, p.role, p.text) not in timed]
    out, last = [], None
    for p in ps:                                       # ps come in storage order
        last = p.at or last
        out.append((last, p.id, p))
    return [p for _, _, p in sorted(out, key=lambda r: (r[0] is not None, r[0] or datetime.min, r[1]))]


def _deleted(request: Request, db: Session, user, tid: int, ids: List[int], level: str, n: int) -> dict:
    what = "captured text" if level == "content" else "session"
    _audit(request, db, user, tid, "delete", "ai_observability_session", ids[0] if len(ids) == 1 else None,
           f"{n} AI observability session(s)", f"Deleted the {what} of {n} AI observability session(s)",
           before={"level": level, "count": n, "session_ids": ids[:AUDIT_IDS], "ids_truncated": len(ids) > AUDIT_IDS})
    db.commit()
    return {"deleted": n, "level": level}


@router.delete("/sessions/{sid}", description="Delete one session's captured text (level=content) or the whole "
                                              "session (level=session). Cannot be undone")
def delete_session(sid: int, request: Request, level: Literal["content", "session"] = "content",
                   db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    s = _session(db, tid, sid)
    n = retention.delete(db, tid, [s.id], level, _who(user))
    if n == 0:
        raise HTTPException(409, "This session has no captured text.")
    return _deleted(request, db, user, tid, [s.id], level, n)


@router.delete("/sessions/{sid}/items/{item_id}", description="Delete one message or tool step's captured text from "
                                                             "a session's chat (it stays deleted when the PC is read "
                                                             "again). Cannot be undone")
def delete_session_item(sid: int, item_id: int, request: Request, db: Session = Depends(get_db),
                        user=Depends(require_edit)):
    tid = _tenant(db)
    s = _session(db, tid, sid)
    in_session = db.query(AiObsTurn.id).filter(AiObsTurn.tenant_id == tid, AiObsTurn.session_id == s.id)
    p = (db.query(AiObsPayload).filter(AiObsPayload.tenant_id == tid, AiObsPayload.id == item_id,
                                       AiObsPayload.turn_id.in_(in_session), AiObsPayload.deleted_at.is_(None)).first())
    if p is None:
        raise HTTPException(404, "That message is not in this session (or was already deleted).")
    role, now = p.role, datetime.utcnow()
    if p.at is not None:                               # its untimed older copy (hidden while this one shows) goes too
        for old in db.query(AiObsPayload).filter(AiObsPayload.tenant_id == tid, AiObsPayload.turn_id == p.turn_id,
                                                 AiObsPayload.role == p.role, AiObsPayload.text == p.text,
                                                 AiObsPayload.at.is_(None), AiObsPayload.deleted_at.is_(None)):
            old.text, old.truncated, old.deleted_at = "", False, now
    # the row stays as an empty marker: a later read of the same file finds it and does not bring the text back
    p.text, p.truncated, p.deleted_at = "", False, now
    _audit(request, db, user, tid, "delete", "ai_observability_session", s.id, s.session_key,
           f"Deleted one {role.replace('_', ' ')} from the captured text of AI observability session {s.id}")
    db.commit()
    return {"deleted": item_id}


class ReadOlder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    since: datetime
    host_id: Optional[int] = None
    source_id: Optional[int] = None


@router.post("/read-older", description="After the user confirms: the PCs read their AI history back to since (agent: "
                                        "at its next check-in; agentless: a read starts now). Per PC, what was asked")
def read_older(body: ReadOlder, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    from .local_usage import ask_range
    tid = _tenant(db)
    since = _naive(body.since)
    try:
        pcs = ask_range(db, tid, since, body.host_id, body.source_id, _who(user))
    except Exception:  # noqa: BLE001
        raise HTTPException(500, "The request could not be saved. Try again.")
    _audit(request, db, user, tid, "update", "ai_observability_sources", None, "older AI history",
           f"Asked {len(pcs)} PC(s) to read their AI history back to {since:%Y-%m-%d %H:%M} UTC")
    db.commit()
    return {"since": stats.iso(since), "pcs": pcs}


class StopOlder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host_id: Optional[int] = None
    source_id: Optional[int] = None


@router.post("/read-older/stop", description="Stop reading the older days asked for (what was read stays)")
def stop_read_older(body: StopOlder, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    from grc.modules.ai_observability.local_usage import cancel_range
    tid = _tenant(db)
    n = cancel_range(db, tid, body.host_id, body.source_id)
    _audit(request, db, user, tid, "update", "ai_observability_sources", None, "older AI history",
           f"Stopped reading older AI history on {n} program(s)")
    db.commit()
    return {"stopped": n}


class BulkDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["content", "session"]
    ids: List[int] = Field(..., min_length=1, max_length=MAX_DELETE_IDS)


@router.post("/sessions/delete", description="Delete the captured text, or the whole sessions, of the given ids")
def delete_sessions(body: BulkDelete, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    ids = sorted(set(body.ids))
    n = retention.delete(db, tid, ids, body.level, _who(user))
    return _deleted(request, db, user, tid, ids, body.level, n)


@router.get("/graph", description="Agents, sub-agents, models and tools, with call counts, sessions, people and rule hits")
def agent_graph(range: Range = "24h", source_id: Optional[int] = None, host_id: Optional[int] = None, gateway: bool = False,   # gateway calls live under AI gateway -> Activity (owner 2026-12-14)
                stream: Optional[str] = Query(None, max_length=64), agent: Optional[str] = Query(None, max_length=200),
                app: Optional[str] = Query(None, max_length=200), model: Optional[str] = Query(None, max_length=200),
                db: Session = Depends(get_db), user=Depends(require_view)):
    from . import agent_map
    tid = _tenant(db)
    g = stats.graph(db, tid, range, source_id, gateway, stream=stream, agent=agent, host_id=host_id, app=app, model=model)
    return agent_map.enrich(db, tid, range, g, source_id, stream=stream, agent=agent, host_id=host_id)


@router.get("/behaviour", description="Per agent: tool preferences, loops and failure patterns")
def agent_behaviour(range: Range = "24h", source_id: Optional[int] = None, host_id: Optional[int] = None,
                    stream: Optional[str] = Query(None, max_length=64), agent: Optional[str] = Query(None, max_length=200),
                    app: Optional[str] = Query(None, max_length=200), model: Optional[str] = Query(None, max_length=200),
                    db: Session = Depends(get_db), user=Depends(require_view)):
    return stats.behaviour(db, _tenant(db), range, source_id, stream=stream, agent=agent, host_id=host_id,
                           app=app, model=model)


# ─── filters: PC search, apps and models ─────────────────────────────────────

@router.get("/filter-options", description="The App and Model filters (one PC's, or the estate's), the PC count and the picked PC")
def filter_options(host_id: Optional[int] = None, stream: Optional[str] = Query(None, max_length=64),
                   db: Session = Depends(get_db), user=Depends(require_view)):
    return stats.filter_options(db, _tenant(db), host_id, stream)


@router.get("/filter-options/pcs", description="PCs with AI apps whose name or IP holds q (at most limit), with the total")
def filter_pcs(q: Optional[str] = Query(None, max_length=100), limit: int = Query(stats.PC_SEARCH_LIMIT, ge=1, le=50),
               stream: Optional[str] = Query(None, max_length=64), db: Session = Depends(get_db), user=Depends(require_view)):
    return stats.pc_search(db, _tenant(db), q, limit, stream)


# ─── sources ─────────────────────────────────────────────────────────────────

@router.get("/sources", description="Every telemetry source with its host, AI item, approval and month spend")
def list_sources(db: Session = Depends(get_db), user=Depends(require_view)):
    return {"sources": stats.sources_listed(db, _tenant(db)), "can_edit": check_permission(user, db, EDIT)}


@router.get("/waiting-pcs", description="PCs whose new agent checks in but has not sent any AI history yet")
def list_waiting_pcs(db: Session = Depends(get_db), user=Depends(require_view)):
    return {"pcs": stats.waiting_pcs(db, _tenant(db))}


class SourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval: Optional[Literal["approved", "rejected", "unreviewed"]] = None
    budget_usd: Optional[float] = Field(None, ge=0, le=10**7)       # 0 = no budget of its own


@router.put("/sources/{source_id}", description="Set a source's monthly budget (approve / reject its app under "
                                                "AI Observability > AI tools: approval here is gone, 410)")
def update_source(source_id: int, body: SourceIn, request: Request, db: Session = Depends(get_db),
                  user=Depends(require_edit)):
    tid = _tenant(db)
    s = db.query(AiObsSource).filter(AiObsSource.tenant_id == tid, AiObsSource.id == source_id).first()
    if s is None:
        raise HTTPException(404, "Source not found")
    if body.approval is not None:      # one approval store: the AI inventory decision for the app
        raise HTTPException(410, "Approvals moved: approve or reject this app under AI Observability > AI tools.")
    before = {"budget_usd": s.budget_usd}
    if body.budget_usd is not None:
        s.budget_usd = body.budget_usd or None
    _audit(request, db, user, tid, "update", "ai_observability_source", s.id, s.service_name,
           f"Changed the AI observability source {s.service_name}", before,
           {"budget_usd": s.budget_usd})
    db.commit()
    return stats.source_view(s)


class HostIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host_asset_id: Optional[int] = None          # default: the suggested host


@router.post("/sources/{source_id}/confirm-host",
             description="Confirm the source's host (the suggested one, or another asset): links its AI item and "
                         "raises the findings its stored hits are waiting for")
def confirm_host(source_id: int, body: HostIn, request: Request, db: Session = Depends(get_db),
                 user=Depends(require_edit)):
    from grc.models import ITAsset
    tid = _tenant(db)
    s = db.query(AiObsSource).filter(AiObsSource.tenant_id == tid, AiObsSource.id == source_id).first()
    if s is None:
        raise HTTPException(404, "Source not found")
    hid = body.host_asset_id or s.suggested_host_id
    host = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.id == hid).first() if hid else None
    if host is None:
        raise HTTPException(422, "Choose the host asset this source runs on.")
    before = {"host_asset_id": s.host_asset_id, "host_link": s.host_link, "suggested_host_id": s.suggested_host_id}
    linked = link.confirm_host(db, s, host, _who(user))
    _audit(request, db, user, tid, "update", "ai_observability_source", s.id, s.service_name,
           f"Confirmed {host.host_name or host.name} as the host of the AI observability source {s.service_name}",
           before, {"host_asset_id": host.id, "host_link": "confirmed"})
    db.commit()
    if linked:
        from grc.modules.ai_inventory.service import sync_after_commit
        sync_after_commit(db, linked)
    findings = rules.sweep(db, tid, s.id)
    db.refresh(s)
    return {**stats.source_view(s, host), "findings_written": findings}


# ─── rules, evidence ─────────────────────────────────────────────────────────

def _with_findings(db: Session, tid: int, rows: List[Dict[str, Any]]) -> None:
    """Add finding_id / finding_status (the Vulnerabilities register row) to hit views that raised a finding."""
    from grc.models import Vulnerability
    vids = {r["vuln_id"] for r in rows if r.get("vuln_id")}
    found = {v: (i, st) for i, v, st in db.query(Vulnerability.id, Vulnerability.vuln_id, Vulnerability.status)
             .filter(Vulnerability.tenant_id == tid, Vulnerability.vuln_id.in_(vids or ["-"]))} if vids else {}
    for r in rows:
        f = found.get(r.get("vuln_id"))
        r["finding_id"], r["finding_status"] = (f[0], f[1]) if f else (None, None)


EVIDENCE_FIELDS = [("created_at", "When (UTC)"), ("rule", "Rule"), ("severity", "Severity"), ("source", "Source"),
                   ("host_name", "Host"), ("ai_item_ref", "AI item"), ("subject", "Model / tool / data"),
                   ("detail", "Detail"), ("session_id", "Session"), ("turn_id", "Turn"), ("vuln_id", "Finding")]


def evidence_rows(db: Session, tid: int, since: Optional[datetime], rule: Optional[str], source_id: Optional[int],
                  limit: int = 5000, host_id: Optional[int] = None) -> List[Dict[str, Any]]:
    q = db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == tid, AiObsRuleHit.superseded.is_(False))
    if since is not None:
        q = q.filter(AiObsRuleHit.created_at >= since)
    if rule:
        q = q.filter(AiObsRuleHit.rule == rule)
    sids = stats.scope_ids(db, tid, source_id, None, host_id)
    if sids is not None:
        q = q.filter(AiObsRuleHit.source_id.in_(sids or [-1]))
    srcs = {s.id: s for s in stats.sources(db, tid)}
    out = []
    for h in q.order_by(AiObsRuleHit.created_at.desc()).limit(limit).all():
        s = srcs.get(h.source_id)
        out.append({**stats.hit_view(h), "source": stats.source_label(s) if s else None, "host_name": s.host_name if s else None})
    return out


@router.get("/evidence", description="Rule hits as evidence (metadata only); format=csv downloads them")
def evidence(range: Optional[Range] = "30d",
             rule: Optional[Literal["model_allowlist", "risky_tool", "data_leak", "budget", "unscanned", "ai_service"]] = None,
             source_id: Optional[int] = None, host_id: Optional[int] = None, format: Literal["json", "csv"] = "json",
             db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    since = stats.window(range)[0] if range else None
    rows = evidence_rows(db, tid, since, rule, source_id, host_id=host_id)
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([label for _, label in EVIDENCE_FIELDS])
        for r in rows:
            w.writerow([csv_safe(r.get(k)) if r.get(k) is not None else "" for k, _ in EVIDENCE_FIELDS])
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=ai-observability-evidence.csv"})
    _with_findings(db, tid, rows)
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["rule"]] = counts.get(r["rule"], 0) + 1
    return {"rows": rows, "total": len(rows), "by_rule": counts, "can_edit": check_permission(user, db, EDIT)}


# ─── settings and rules ──────────────────────────────────────────────────────

class RulesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_allowlist: Dict[str, Any]
    risky_tools: Dict[str, Any]
    data_leak: Dict[str, Any]
    budget: Dict[str, Any]
    ai_service: Optional[Dict[str, Any]] = None       # optional: a client that predates it keeps the default


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_text: StrictBool
    pii_mask: StrictBool
    retention_days: int = Field(..., ge=K.RETENTION_MIN, le=K.RETENTION_MAX)
    payload_retention_days: int = Field(..., ge=K.PAYLOAD_RETENTION_MIN, le=K.PAYLOAD_RETENTION_MAX)
    rules: RulesIn


def _settings_out(db: Session, user) -> dict:
    from .net_usage import services_view
    return {**K.settings_of(K.tenant_row(db)), "can_edit": check_permission(user, db, EDIT),
            "fixed": {"retention_min_days": K.RETENTION_MIN, "retention_max_days": K.RETENTION_MAX,
                      "payload_retention_min_days": K.PAYLOAD_RETENTION_MIN,
                      "payload_retention_max_days": K.PAYLOAD_RETENTION_MAX, "text_cap_kb": 64,
                      "secrets_always_masked": True, "default_rpm": K.DEFAULT_RPM, "max_body_mb": 10,
                      "risky_tools_default": K.RISKY_TOOLS_DEFAULT, "ai_services": services_view()}}


@router.get("/settings")
def get_settings(db: Session = Depends(get_db), user=Depends(require_view)):
    return _settings_out(db, user)


@router.put("/settings")
def put_settings(body: SettingsIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    t = K.tenant_row(db)
    before = K.settings_of(t)
    value = body.model_dump()
    if value["rules"].get("ai_service") is None:          # not sent: keep the approved AI services as they are
        value["rules"]["ai_service"] = before["rules"]["ai_service"]
    try:
        after = K.save_settings(t, value)
    except ValueError as e:
        raise HTTPException(422, str(e))
    _audit(request, db, user, tid, "update", "ai_observability_settings", None, "AI observability settings",
           "Changed the AI observability settings and rules", before, after)
    db.commit()
    rules.close_allowed_models(db, tid, after["rules"]["model_allowlist"])
    return _settings_out(db, user)


# ─── ingest keys ─────────────────────────────────────────────────────────────

def key_view(k: AiObsKey) -> Dict[str, Any]:
    return {"id": k.id, "name": k.name, "prefix": k.key_prefix, "last4": k.key_last4, "rpm_limit": k.rpm_limit or K.DEFAULT_RPM,
            "allowed_hosts": list(k.allowed_hosts or []),
            "state": "revoked" if k.revoked_at else "active", "revoked_at": stats.iso(k.revoked_at),
            "last_used_at": stats.iso(k.last_used_at), "created_at": stats.iso(k.created_at)}


@router.get("/keys")
def list_keys(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    rows = db.query(AiObsKey).filter(AiObsKey.tenant_id == tid).order_by(AiObsKey.created_at.desc()).all()
    return {"keys": [key_view(k) for k in rows], "can_edit": check_permission(user, db, EDIT)}


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)
    rpm_limit: Optional[int] = Field(None, ge=1, le=100_000)
    # host names / IPs whose telemetry links to the matching asset automatically (others are suggestions)
    allowed_hosts: List[str] = Field(default_factory=list, max_length=200)


@router.post("/keys", status_code=201, description="Create an ingest key. The answer holds the key once")
def create_key(body: KeyIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Name the key.")
    raw = K.new_key(K.tenant_row(db).slug)
    prefix, last4 = K.display(raw)
    hosts = sorted({h.strip().lower()[:255] for h in body.allowed_hosts if h and h.strip()})
    k = AiObsKey(tenant_id=tid, name=name, key_hash=K.digest(raw), key_prefix=prefix, key_last4=last4,
                 rpm_limit=body.rpm_limit, allowed_hosts=hosts or None, created_by=user.id)
    db.add(k)
    db.flush()
    _audit(request, db, user, tid, "create", "ai_observability_key", k.id, k.name,
           f"Created the AI observability ingest key {k.name}",
           after={"name": k.name, "prefix": prefix, "allowed_hosts": hosts})
    db.commit()
    return {**key_view(k), "key": raw}


@router.post("/keys/{key_id}/revoke", description="Revoke an ingest key at once (cannot be undone)")
def revoke_key(key_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    k = db.query(AiObsKey).filter(AiObsKey.tenant_id == tid, AiObsKey.id == key_id).first()
    if k is None:
        raise HTTPException(404, "Key not found")
    if k.revoked_at is None:
        k.revoked_at, k.revoked_by = datetime.utcnow(), user.id
        _audit(request, db, user, tid, "revoke", "ai_observability_key", k.id, k.name,
               f"Revoked the AI observability ingest key {k.name}", before={"name": k.name, "prefix": k.key_prefix})
        db.commit()
    return key_view(k)


# ─── onboarding ──────────────────────────────────────────────────────────────

def _endpoint(request: Request) -> str:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "your-caiva-host"
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    return f"{proto}://{host}/api/otel"


def onboarding_guides(endpoint: str) -> List[Dict[str, Any]]:
    auth = f"Authorization=Bearer {PLACEHOLDER_KEY}"
    common = {"OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf", "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
              "OTEL_EXPORTER_OTLP_HEADERS": f"{auth},stream-name=default"}
    res = {"OTEL_RESOURCE_ATTRIBUTES": "host.name=<this machine's host name>"}

    def g(key: str, name: str, env: Dict[str, str], note: str, gen_ai: bool = True, kind: str = "env") -> Dict[str, Any]:
        return {"key": key, "name": name, "env": env, "note": note, "gen_ai": gen_ai, "kind": kind}
    return [
        g("claude-code", "Claude Code", {"CLAUDE_CODE_ENABLE_TELEMETRY": "1", "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1",
                                         "OTEL_METRICS_EXPORTER": "otlp", "OTEL_LOGS_EXPORTER": "otlp",
                                         "OTEL_TRACES_EXPORTER": "otlp", **common, **res},
          "Set these as process environment variables before starting claude (a value only in the settings file may "
          "not reach the exporter). Prompt text is sent only with OTEL_LOG_USER_PROMPTS=1, and stored only when text "
          "capture is on in Settings."),
        g("github-copilot", "GitHub Copilot (VS Code and CLI)", {"COPILOT_OTEL_ENABLED": "true", **common, **res},
          "Start VS Code (or the copilot CLI) from a shell with these variables set; VS Code must inherit them. "
          "Prompt and tool text are exported only with COPILOT_OTEL_CAPTURE_CONTENT=true. Enterprises can also set "
          "the destination centrally in the Copilot policy."),
        g("cursor", "Cursor (Enterprise)", {"Endpoint": endpoint, "Bearer token": PLACEHOLDER_KEY},
          "Cursor exports organisation usage from its admin dashboard, not from environment variables: Settings > "
          "OpenTelemetry export, enter the endpoint and token above (OTLP/HTTP protobuf; metrics and logs).",
          kind="settings"),
        g("openai-sdk", "OpenAI SDK (Python)", {"OTEL_SERVICE_NAME": "<your app name>",
                                                 "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "false",
                                                 "OTEL_TRACES_EXPORTER": "otlp", "OTEL_LOGS_EXPORTER": "otlp", **common, **res},
          "pip install opentelemetry-distro opentelemetry-instrumentation-openai-v2, then run your app with "
          "opentelemetry-instrument python app.py."),
        g("anthropic-sdk", "Anthropic SDK (Python)", {"OTEL_SERVICE_NAME": "<your app name>",
                                                       "OTEL_TRACES_EXPORTER": "otlp", **common, **res},
          "Add an OpenTelemetry Gen-AI instrumentation for the Anthropic SDK and run with opentelemetry-instrument."),
        g("langchain", "LangChain / LangGraph", {"OTEL_SERVICE_NAME": "<your app name>", "LANGSMITH_OTEL_ENABLED": "true",
                                                  "LANGSMITH_TRACING": "true", "OTEL_TRACES_EXPORTER": "otlp", **common, **res},
          "LangChain exports OpenTelemetry spans with these set; no code change."),
        g("litellm", "LiteLLM proxy", {"OTEL_SERVICE_NAME": "litellm", "OTEL_EXPORTER": "otlp_http",
                                       "OTEL_ENDPOINT": f"{endpoint}/v1/traces", "OTEL_HEADERS": auth},
          "Add callbacks: [\"otel\"] under litellm_settings in the proxy config."),
        g("collector", "OpenTelemetry Collector", {"OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
                                                   "OTEL_EXPORTER_OTLP_HEADERS": auth},
          "Use the otlphttp exporter with endpoint above and headers.Authorization set to the Bearer key.", False),
        g("crewai", "CrewAI", {"OTEL_SERVICE_NAME": "<your crew's name>", "OTEL_TRACES_EXPORTER": "otlp", **common, **res},
          "CrewAI has no export variable of its own: these are the standard OpenTelemetry variables. pip install "
          "opentelemetry-distro opentelemetry-exporter-otlp and an OpenTelemetry instrumentation for CrewAI (for "
          "example opentelemetry-instrumentation-crewai or openinference-instrumentation-crewai), then run your crew "
          "with opentelemetry-instrument python app.py, or call CrewAIInstrumentor().instrument() at start-up."),
    ]


@router.get("/onboarding", description="Copy-paste environment variables per tool (with a placeholder key)")
def onboarding(request: Request, db: Session = Depends(get_db), user=Depends(require_view)):
    endpoint = _endpoint(request)
    tid = _tenant(db)
    active = db.query(AiObsKey.id).filter(AiObsKey.tenant_id == tid, AiObsKey.revoked_at.is_(None)).count()
    return {"endpoint": endpoint, "paths": {k: f"{endpoint}/v1/{k}" for k in ("traces", "logs", "metrics")},
            "placeholder": PLACEHOLDER_KEY, "active_keys": active, "guides": onboarding_guides(endpoint),
            "auth": ["Authorization: Bearer <key>", "Authorization: Basic base64(<any user>:<key>)"],
            "stream_header": "stream-name"}


# ─── review, discovery, datasets ─────────────────────────────────────────────

FeedKind = Literal["error", "slow", "expensive", "rule", "evaluation"]


@router.get("/discovery", description="Unhealthy turns: errors, slow, expensive, rule hits, failed online evaluation")
def discovery(range: Range = "7d", source_id: Optional[int] = None, host_id: Optional[int] = None,
              kind: Optional[FeedKind] = None, db: Session = Depends(get_db), user=Depends(require_view)):
    return stats.discovery(db, _tenant(db), range, source_id, kind=kind, host_id=host_id)


@router.get("/quality", description="Online evaluation scores over time per scorer, and the turns that failed")
def quality(range: Range = "7d", job_id: Optional[int] = None, db: Session = Depends(get_db),
            user=Depends(require_view)):
    return stats.quality(db, _tenant(db), range, job_id)


def _queue(db: Session, tid: int, queue_id: Optional[int]):
    q = evals.get_queue(db, tid, queue_id)
    if q is None:
        raise HTTPException(404, "Review queue not found")
    return q


@router.get("/review-queues", description="The named review queues with their counts, and the score configs to bind")
def list_queues(db: Session = Depends(get_db), user=Depends(require_view)):
    from sqlalchemy import func
    from .models import AiObsReviewQueue
    tid = _tenant(db)
    general = evals.general_queue(db, tid)
    db.commit()
    T = AiObsTurn
    counts: Dict[Any, int] = {}
    for qid, st, n in (db.query(T.queue_id, T.review_status, func.count(T.id))
                       .filter(T.tenant_id == tid, T.review_status.isnot(None)).group_by(T.queue_id, T.review_status)):
        counts[(qid or general.id, st)] = counts.get((qid or general.id, st), 0) + n     # no queue = General
    rows = db.query(AiObsReviewQueue).filter(AiObsReviewQueue.tenant_id == tid).order_by(AiObsReviewQueue.id).all()
    rows.sort(key=lambda q: (q.id != general.id, q.name.lower()))
    return {"queues": [evals.queue_view(q, counts) for q in rows], "configs": list(evals.score_configs(db, tid).values()),
            "feed_kinds": list(evals.FEED_KINDS), "can_edit": check_permission(user, db, EDIT)}


@router.post("/review-queues", status_code=201)
def create_queue(body: Dict[str, Any], request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    from .models import AiObsReviewQueue
    tid = _tenant(db)
    evals.general_queue(db, tid)
    try:
        fields = evals.check_queue(db, tid, body)
    except evals.Invalid as e:
        raise HTTPException(422, str(e))
    q = AiObsReviewQueue(tenant_id=tid, created_by=user.id, **fields)
    db.add(q)
    db.flush()
    _audit(request, db, user, tid, "create", "ai_observability_review_queue", q.id, q.name,
           f"Created the AI observability review queue {q.name}", after=fields)
    db.commit()
    return evals.queue_view(q)


@router.put("/review-queues/{queue_id}")
def update_queue(queue_id: int, body: Dict[str, Any], request: Request, db: Session = Depends(get_db),
                 user=Depends(require_edit)):
    tid = _tenant(db)
    q = _queue(db, tid, queue_id)
    try:
        fields = evals.check_queue(db, tid, body, q)
    except evals.Invalid as e:
        raise HTTPException(422, str(e))
    before = evals.queue_view(q)
    for k, v in fields.items():
        setattr(q, k, v)
    _audit(request, db, user, tid, "update", "ai_observability_review_queue", q.id, q.name,
           f"Changed the AI observability review queue {q.name}", before, fields)
    db.commit()
    return evals.queue_view(q)


@router.delete("/review-queues/{queue_id}", description="Delete a queue; its turns move to General (never lost)")
def delete_queue(queue_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    q = _queue(db, tid, queue_id)
    if q.name == evals.GENERAL:
        raise HTTPException(409, "General is the default queue and cannot be deleted.")
    general = evals.general_queue(db, tid)
    moved = db.query(AiObsTurn).filter(AiObsTurn.tenant_id == tid, AiObsTurn.queue_id == q.id) \
        .update({"queue_id": general.id}, synchronize_session=False)
    _audit(request, db, user, tid, "delete", "ai_observability_review_queue", q.id, q.name,
           f"Deleted the AI observability review queue {q.name} ({moved} turn(s) moved to General)",
           before=evals.queue_view(q))
    db.delete(q)
    db.commit()
    return {"deleted": queue_id, "moved": moved}


@router.get("/review", description="A review queue's turns to review (queued) or reviewed; no queue = General")
def review_queue(status: Literal["queued", "reviewed"] = "queued", queue_id: Optional[int] = None,
                 db: Session = Depends(get_db), user=Depends(require_view)):
    from sqlalchemy import or_
    tid = _tenant(db)
    q = _queue(db, tid, queue_id)
    db.commit()
    T = AiObsTurn
    mine = or_(T.queue_id == q.id, T.queue_id.is_(None)) if q.name == evals.GENERAL else T.queue_id == q.id
    rows = (db.query(T).filter(T.tenant_id == tid, T.review_status == status, mine)
            .order_by(T.started_at.desc()).limit(500).all())
    srcs = {s.id: s for s in stats.sources(db, tid)}
    return {"rows": [{**stats.turn_view(t, 0), "session_id": t.session_id, "source_id": t.source_id,
                      "source": stats.source_label(srcs[t.source_id]) if t.source_id in srcs else None} for t in rows],
            "queue": evals.queue_view(q), "configs": evals.queue_configs(db, tid, q),
            "can_edit": check_permission(user, db, EDIT)}


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["queue", "done", "clear"]
    queue_id: Optional[int] = None                   # queue: the queue (default General)
    label: Optional[Literal["good", "bad", "unsure"]] = None
    score: Optional[float] = Field(None, ge=0, le=10)
    # done: the queue's other score configs, by key (a number, true / false or a label; evals.check_values checks them)
    scores: Optional[Dict[str, Any]] = Field(None, max_length=evals.MAX_CONFIGS)
    note: Optional[str] = Field(None, max_length=1000)


@router.post("/turns/{turn_id}/review", description="Queue, review (fill the queue's scores) or clear a turn. A queue "
                                                    "with a dataset gets the reviewed turn")
def review_turn(turn_id: int, body: ReviewIn, request: Request, db: Session = Depends(get_db),
                user=Depends(require_edit)):
    tid = _tenant(db)
    t = _turn(db, tid, turn_id)
    q = _queue(db, tid, body.queue_id if body.action == "queue" else t.queue_id)
    configs = evals.queue_configs(db, tid, q)
    try:
        values = evals.review(t, body.action, _who(user), body.label, body.score, body.note, queue=q,
                              scores=body.scores, configs=configs)
    except evals.Invalid as e:
        db.rollback()
        raise HTTPException(422, str(e))
    out = {**stats.turn_view(t, 0), "dataset": None, "dataset_note": None}
    if body.action == "done" and q.dataset_id:
        if not t.has_content:
            out["dataset_note"] = "Not added to the queue's dataset: this turn has no captured text."
        else:
            try:
                with db.begin_nested():
                    out["dataset"] = evals.add_to_dataset(db, tid, t, user.id, q.dataset_id, None,
                                                          with_expected=evals.healthy(configs, values))
                _audit(request, db, user, tid, "update", "ai_eval_dataset", out["dataset"]["dataset_id"],
                       out["dataset"]["dataset_name"], f"Added reviewed AI observability turn {t.id} to the evaluation "
                       f"dataset {out['dataset']['dataset_name']} (queue {q.name})",
                       after={"turn_id": t.id, "version": out["dataset"]["version"]})
            except evals.Invalid as e:                    # the review stands; the dataset step says why it was skipped
                out["dataset_note"] = f"Not added to the queue's dataset: {e}"
    db.commit()
    return out


class DatasetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: Optional[int] = None
    new_name: Optional[str] = Field(None, max_length=160)


@router.post("/turns/{turn_id}/dataset", description="Add the turn's captured prompt and reply to an evaluation dataset")
def turn_to_dataset(turn_id: int, body: DatasetIn, request: Request, db: Session = Depends(get_db),
                    user=Depends(require_edit)):
    tid = _tenant(db)
    if (body.dataset_id is None) == (not (body.new_name or "").strip()):
        raise HTTPException(422, "Choose a dataset or name a new one.")
    t = _turn(db, tid, turn_id)
    try:
        out = evals.add_to_dataset(db, tid, t, user.id, body.dataset_id, body.new_name)
    except evals.Invalid as e:
        db.rollback()
        raise HTTPException(422, str(e))
    _audit(request, db, user, tid, "update", "ai_eval_dataset", out["dataset_id"], out["dataset_name"],
           f"Added AI observability turn {t.id} to the evaluation dataset {out['dataset_name']}",
           after={"turn_id": t.id, "version": out["version"]})
    db.commit()
    return out


class SessionReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    queue_id: Optional[int] = None                   # default General


@router.post("/sessions/{sid}/review", description="Queue every turn of the session not in review yet into a queue")
def session_to_review(sid: int, body: SessionReviewIn, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    s = _session(db, tid, sid)
    q = _queue(db, tid, body.queue_id)
    out = evals.queue_session(db, tid, s.id, q, _who(user))
    db.commit()
    return {**out, "queue": q.name}


# ─── eval jobs ───────────────────────────────────────────────────────────────

@router.get("/eval-jobs")
def list_jobs(db: Session = Depends(get_db), user=Depends(require_view)):
    from grc.modules.ai_evaluations.service import all_scorers
    from grc.modules.ai_models.service import listed
    tid = _tenant(db)
    jobs = db.query(AiObsEvalJob).filter(AiObsEvalJob.tenant_id == tid).order_by(AiObsEvalJob.name).all()
    return {"jobs": [evals.job_view(j) for j in jobs], "can_edit": check_permission(user, db, EDIT),
            "scorers": [{"key": s["key"], "name": s["name"], "kind": s["kind"]} for s in all_scorers(db, tid)
                        if not s.get("needs_context")],
            "connections": [{"id": c.id, "name": c.name, "provider": c.provider, "models": list(c.models or [])}
                            for c in listed(db, tid)],
            "limits": {"max_turns_per_run": evals.MAX_JOB_TURNS, "max_usd_per_day": evals.tenant_cap(db, tid),
                       "spent_today_usd": evals.tenant_spent_today(db, tid)}}


def _job(db: Session, tid: int, job_id: int) -> AiObsEvalJob:
    j = db.query(AiObsEvalJob).filter(AiObsEvalJob.tenant_id == tid, AiObsEvalJob.id == job_id).first()
    if j is None:
        raise HTTPException(404, "Eval job not found")
    return j


@router.post("/eval-jobs", status_code=201)
def create_job(body: Dict[str, Any], request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    try:
        fields = evals.check_job(db, tid, body)
    except evals.Invalid as e:
        raise HTTPException(422, str(e))
    # start from the newest turn: a job scores traffic from now on, never the whole history at once
    last = db.query(AiObsTurn.id).filter(AiObsTurn.tenant_id == tid).order_by(AiObsTurn.id.desc()).first()
    j = AiObsEvalJob(tenant_id=tid, created_by=user.id, last_turn_id=last[0] if last else 0, **fields)
    db.add(j)
    db.flush()
    _audit(request, db, user, tid, "create", "ai_observability_eval_job", j.id, j.name,
           f"Created the AI observability eval job {j.name}", after=fields)
    db.commit()
    return evals.job_view(j)


@router.put("/eval-jobs/{job_id}")
def update_job(job_id: int, body: Dict[str, Any], request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    j = _job(db, tid, job_id)
    try:
        fields = evals.check_job(db, tid, body)
    except evals.Invalid as e:
        raise HTTPException(422, str(e))
    before = evals.job_view(j)
    for k, v in fields.items():
        setattr(j, k, v)
    _audit(request, db, user, tid, "update", "ai_observability_eval_job", j.id, j.name,
           f"Changed the AI observability eval job {j.name}", before, fields)
    db.commit()
    return evals.job_view(j)


@router.delete("/eval-jobs/{job_id}")
def delete_job(job_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    j = _job(db, tid, job_id)
    _audit(request, db, user, tid, "delete", "ai_observability_eval_job", j.id, j.name,
           f"Deleted the AI observability eval job {j.name}", before=evals.job_view(j))
    db.delete(j)
    db.commit()
    return {"deleted": job_id}


@router.post("/eval-jobs/{job_id}/run", description="Queue one run of the job now (same caps as the hourly run)")
def run_job_now(job_id: int, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    j = _job(db, tid, job_id)
    now = datetime.utcnow()
    if (j.running_until and j.running_until > now) or \
            (j.last_run_at and (now - j.last_run_at).total_seconds() < RUN_EVERY_SECONDS):
        raise HTTPException(429, "This job ran or is running in the last 5 minutes; try again later.")
    from .tasks import run_one
    try:
        run_one.delay(K.tenant_row(db).slug, tid, j.id)
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "The job queue is not reachable; the hourly run will pick the job up.")
    return {"queued": True}


class EvaluateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: int                                       # its judge, caps and lease (and its scorers, unless one is picked)
    scorer: Optional[str] = Field(None, max_length=40)


@router.post("/sessions/{sid}/evaluate", description="Score the session's turns now with an eval job's judge and "
                                                    "scorers (or one scorer), within the job's caps; runs queued")
def evaluate_session(sid: int, body: EvaluateIn, request: Request, db: Session = Depends(get_db),
                     user=Depends(require_edit)):
    from grc.modules.ai_evaluations.service import all_scorers
    tid = _tenant(db)
    s = _session(db, tid, sid)
    j = _job(db, tid, body.job_id)
    if body.scorer and body.scorer not in {x["key"] for x in all_scorers(db, tid) if not x.get("needs_context")}:
        raise HTTPException(422, "Choose one of the scorers (those that need context cannot score live turns).")
    n = db.query(AiObsTurn.id).filter(AiObsTurn.tenant_id == tid, AiObsTurn.session_id == s.id,
                                      AiObsTurn.has_content.is_(True)).count()
    if n == 0:
        raise HTTPException(422, "This session has no captured text, so a judge has nothing to read. Turn on text "
                                 "capture in Connect & keys to evaluate new sessions.")
    if j.running_until and j.running_until > datetime.utcnow():
        raise HTTPException(429, "This job is running now; try again when it finishes.")
    blocked = evals.can_spend(db, tid, j)
    if blocked:
        raise HTTPException(409, blocked)
    n = min(n, j.max_turns_per_run)
    from .tasks import evaluate_session as task
    try:
        task.delay(K.tenant_row(db).slug, tid, j.id, s.id, body.scorer)
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "The job queue is not reachable; try again in a moment.")
    _audit(request, db, user, tid, "run", "ai_observability_eval_job", j.id, j.name,
           f"Queued an evaluation of {n} turn(s) of AI observability session {s.id} with the eval job {j.name}",
           after={"session_id": s.id, "scorer": body.scorer, "turns": n})
    db.commit()
    return {"queued": True, "turns": n}
