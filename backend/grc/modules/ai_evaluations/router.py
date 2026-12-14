"""LLM evaluations API (/ai/evaluations, plan §8.22). Read with assets:ai_governance:view; start, cancel, delete and
change datasets / scorers with admin:settings:edit. The CI gate (POST /run, GET /run/{id}) takes a Help Desk REST
API key (X-API-Key) with the ai_evaluations:write / :read scope, whose service user must hold the same permission.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from grc.models import Tenant, get_db
from grc.modules.ai_models import service as conn_service
from grc.modules.itsm_integrations.api_core import Ctx, need
from grc.routers.admin_router import check_permission, require_permission

from . import captured, report, runner, service
from .models import AiEvalDataset, AiEvalDatasetVersion, AiEvalExperiment, AiEvalResult, AiEvalScorer

logger = logging.getLogger(__name__)

VIEW = "assets:ai_governance:view"
EDIT = "admin:settings:edit"
URL = "/ai/evaluations"
router = APIRouter(prefix="/ai/evaluations", tags=["LLM evaluations"])
require_view = require_permission(VIEW)
require_edit = require_permission(EDIT)
ci_write = need("ai_evaluations:write")
ci_read = need("ai_evaluations:read")
_RESULT_FILTERS = ("all", "failed", "passed", "error", "flagged", "reviewed")


# ─── bodies ──────────────────────────────────────────────────────────────────

class ScorerPick(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(..., max_length=40)
    threshold: Optional[float] = Field(None, ge=0, le=1)


class ExperimentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    # a dataset run names the model under test and the dataset; a real-usage run (data_source) names neither
    target_connection_id: Optional[int] = None
    target_model: Optional[str] = Field(None, max_length=200)
    system_prompt: Optional[str] = Field(None, max_length=service.MAX_TEXT)
    judge_connection_id: int
    judge_model: str = Field(..., max_length=200)
    dataset_id: Optional[int] = None
    dataset_version: Optional[int] = Field(None, ge=1)
    data_source: Optional[Literal["gateway", "observability"]] = None
    source_filter: Optional[Dict[str, Any]] = None
    # one question: the question typed in (instead of a question set)
    items: Optional[List["ItemIn"]] = Field(None, min_length=1, max_length=service.MAX_INLINE_ITEMS)
    scorers: List[ScorerPick] = Field(..., min_length=1, max_length=service.MAX_SCORERS)
    confirm_over_limit: bool = False      # run although the estimate is above the per-experiment cost limit


class CiRunIn(BaseModel):
    """Either repeat a saved experiment (from_experiment_id, optionally on another model) or give a full set-up."""
    model_config = ConfigDict(extra="forbid")
    from_experiment_id: Optional[int] = None
    name: Optional[str] = Field(None, max_length=200)
    target_connection_id: Optional[int] = None
    target_model: Optional[str] = Field(None, max_length=200)
    system_prompt: Optional[str] = Field(None, max_length=service.MAX_TEXT)
    judge_connection_id: Optional[int] = None
    judge_model: Optional[str] = Field(None, max_length=200)
    dataset_id: Optional[int] = None
    dataset_version: Optional[int] = Field(None, ge=1)
    scorers: Optional[List[ScorerPick]] = Field(None, max_length=service.MAX_SCORERS)
    confirm_over_limit: bool = False


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Optional[str] = Field(None, max_length=64)
    category: Optional[str] = Field(None, max_length=40)
    input: str = Field(..., max_length=service.MAX_TEXT)
    expected_output: Optional[str] = Field(None, max_length=service.MAX_TEXT)
    context: List[str] = Field(default_factory=list, max_length=service.MAX_CONTEXT)
    system: Optional[str] = Field(None, max_length=service.MAX_TEXT)


ExperimentIn.model_rebuild()


class DatasetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., max_length=service.MAX_NAME)
    description: Optional[str] = Field(None, max_length=1000)
    items: Optional[List[ItemIn]] = Field(None, max_length=service.MAX_ITEMS)
    note: Optional[str] = Field(None, max_length=300)


class RubricBand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min: int
    max: int
    outcome: str = Field(..., max_length=300)


class ScorerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., max_length=120)
    description: Optional[str] = Field(None, max_length=500)
    criteria: str = Field(..., max_length=4000)
    steps: List[str] = Field(default_factory=list, max_length=8)
    rubric: List[RubricBand] = Field(default_factory=list, max_length=10)
    uses: List[str] = Field(default_factory=lambda: ["input", "output"], max_length=5)
    threshold: float = Field(0.5, ge=0, le=1)
    direction: Literal["higher", "lower"] = "higher"
    score_type: Literal["numeric", "boolean", "category"] = "numeric"
    categories: List[str] = Field(default_factory=list, max_length=12)     # category: the labels
    healthy: List[str] = Field(default_factory=list, max_length=12)        # category: the labels that pass
    enabled: bool = True                                                   # off: not offered for new tests


class BuiltinScorerIn(BaseModel):
    """The tenant's edit of a built-in scorer."""
    model_config = ConfigDict(extra="forbid")
    criteria: Optional[str] = Field(None, max_length=4000)                 # criteria scorers only
    threshold: float = Field(..., ge=0, le=1)
    enabled: bool = True


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Optional[Literal["good", "bad"]] = None                       # None clears the mark
    reason: Optional[str] = Field(None, max_length=1000)


# ─── helpers ─────────────────────────────────────────────────────────────────

def _tenant(db: Session) -> int:
    row = db.query(Tenant).first()
    if row is None:
        raise HTTPException(404, "No tenant")
    return row.id


def _slug(request: Request, db: Session) -> Optional[str]:
    return getattr(getattr(request, "state", None), "tenant_slug", None) or db.info.get("tenant_slug")


def _audit(request: Request, db: Session, user, tid: int, action: str, rtype: str, rid, name: str, summary: str,
           after: Optional[Dict[str, Any]] = None) -> None:
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=getattr(user, "id", None), action=action, resource_type=rtype,
                         resource_id=rid, resource_name=name, resource_url=URL, summary=summary, after=after,
                         ip_address=request.client.host if request.client else None)


def _invalid(db: Session, exc: Exception):
    db.rollback()
    return HTTPException(422, str(exc))


def _experiment(db: Session, tid: int, exp_id: int) -> AiEvalExperiment:
    e = service.get_experiment(db, tid, exp_id)
    if e is None:
        raise HTTPException(404, "Experiment not found")
    return e


def _dataset(db: Session, tid: int, ds_id: int) -> AiEvalDataset:
    ds = service.get_dataset(db, tid, ds_id)
    if ds is None:
        raise HTTPException(404, "Dataset not found")
    return ds


def _dispatch(slug: Optional[str], exp_id: int) -> None:
    from .tasks import dispatch
    if not slug:
        raise RuntimeError("no tenant slug for this request")
    dispatch(slug, exp_id)


def _start(db: Session, e: AiEvalExperiment, slug: Optional[str]) -> None:
    """Queue the experiment; when the job queue cannot be reached, it is marked failed (Resume retries)."""
    try:
        _dispatch(slug, e.id)
    except Exception:  # noqa: BLE001
        logger.exception("ai_evaluations: could not queue experiment %s", e.id)
        e.status, e.completed_at = "failed", datetime.utcnow()
        e.error = ("The background job queue could not be reached, so the experiment did not start. Use Resume "
                   "once the worker is running.")
        db.commit()
        raise HTTPException(503, e.error)


def _create(request: Request, db: Session, user, tid: int, body: Dict[str, Any], source: str) -> AiEvalExperiment:
    try:
        checked = service.checked_experiment(db, tid, body)
        est = service.estimate(db, tid, checked)
        service.check_budget(db, tid, est, bool(body.get("confirm_over_limit")))
        e = service.new_experiment(db, tid, user, checked, source, est)
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "create", "ai_evaluation", e.id, e.name,
           f"Started the LLM evaluation {e.name} ({e.target_model}, {e.total} prompts)",
           {"target_model": e.target_model, "judge_model": e.judge_model, "dataset": e.dataset_name,
            "dataset_version": e.dataset_version, "scorers": [s["key"] for s in e.scorers], "source": source})
    db.commit()
    _start(db, e, _slug(request, db))
    return e


def _config(e: AiEvalExperiment) -> Dict[str, Any]:
    """A stored experiment's set-up as a create body (Re-run, CI from_experiment_id)."""
    return {"name": e.name, "description": e.description, "target_connection_id": e.target_connection_id,
            "target_model": e.target_model, "system_prompt": e.system_prompt,
            "judge_connection_id": e.judge_connection_id, "judge_model": e.judge_model, "dataset_id": e.dataset_id,
            "dataset_version": e.dataset_version, "data_source": e.data_source, "source_filter": e.source_filter,
            "items": e.items, "scorers": [{"key": s["key"], "threshold": s["threshold"]} for s in e.scorers or []]}


# ─── overview ────────────────────────────────────────────────────────────────

def _gateway_models(db: Session, tid: int) -> List[Dict[str, Any]]:
    """The AI gateway's model names (e.g. caiva-chat) and the connection + model each one calls."""
    from grc.ai_gateway.customer.models import AiGatewayRoute
    return [{"name": r.name, "connection_id": r.connection_id, "model": r.model}
            for r in db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == tid, AiGatewayRoute.enabled.is_(True))
            .order_by(AiGatewayRoute.name)]


@router.get("/meta", description="What the pages and the wizard need: connections, scorers, datasets, permissions")
def meta(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    service.ensure_builtin(db, tid)
    db.commit()
    return {"connections": [{k: v for k, v in conn_service.view(c).items()
                             if k in ("id", "name", "provider", "provider_label", "models", "ai_item_ref", "source")}
                            for c in conn_service.listed(db, tid)],
            "gateway_models": _gateway_models(db, tid),
            "scorers": service.all_scorers(db, tid),
            "datasets": service.dataset_list(db, tid),
            "real_usage": captured.options(db, tid),
            "settings": service.eval_settings(db, tid),
            "can_edit": check_permission(user, db, EDIT),
            "limits": {"max_running": runner.MAX_RUNNING_PER_TENANT, "max_items": service.MAX_ITEMS,
                       "max_scorers": service.MAX_SCORERS}}


@router.get("/real-usage/sessions", description="The AI Observability conversations in the period matching PC, app "
                                               "and person that have kept text, newest first (at most 200), to tick")
def real_usage_sessions(days: int = Query(7, ge=1, le=captured.MAX_DAYS), host: Optional[str] = Query(None, max_length=200),
                        app: Optional[str] = Query(None, max_length=200), person: Optional[str] = Query(None, max_length=200),
                        db: Session = Depends(get_db), user=Depends(require_edit)):
    try:
        f = captured.check_filter("observability", {"days": days, "host": host, "app": app, "person": person})
    except captured.Invalid as exc:
        raise HTTPException(422, str(exc))
    return {"sessions": captured.sessions(db, _tenant(db), f), "max": captured.MAX_SESSIONS}


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_experiment_usd: float = Field(..., gt=0, le=100_000)


@router.get("/settings", description="The per-experiment cost limit")
def get_settings(db: Session = Depends(get_db), user=Depends(require_view)):
    return service.eval_settings(db, _tenant(db))


@router.put("/settings")
def put_settings(body: SettingsIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    before = service.eval_settings(db, tid)
    try:
        out = service.set_eval_settings(db, tid, body.max_experiment_usd)
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "update", "ai_evaluation_settings", tid, "LLM evaluation settings",
           f"Set the LLM evaluation cost limit to ${out['max_experiment_usd']:,.2f} per experiment "
           f"(was ${before['max_experiment_usd']:,.2f})", out)
    db.commit()
    return out


@router.get("/experiments")
def list_experiments(status: Optional[str] = Query(None, max_length=16), q: Optional[str] = Query(None, max_length=100),
                     model: Optional[str] = Query(None, max_length=200), gate: Optional[str] = Query(None, max_length=12),
                     db: Session = Depends(get_db), user=Depends(require_view)):
    if status and status not in service.STATUSES:
        raise HTTPException(422, f"status is one of {', '.join(service.STATUSES)}")
    if gate and gate not in service.GATES:
        raise HTTPException(422, f"gate is one of {', '.join(service.GATES)}")
    return service.list_experiments(db, _tenant(db), status=status, q=q, model=model, gate=gate)


@router.get("/performance", description="Completed experiments over time with each metric's mean (the chart)")
def performance(days: int = Query(30, ge=1, le=365), model: Optional[str] = Query(None, max_length=200),
                db: Session = Depends(get_db), user=Depends(require_view)):
    points = service.performance(db, _tenant(db), days)
    return {"days": days, "points": [p for p in points if not model or p["model"] == model]}


@router.get("/latest", description="The latest completed evaluation per model of an AI inventory item or a connection")
def latest(ai_item_ref: Optional[str] = Query(None, max_length=200), connection_id: Optional[int] = None,
           db: Session = Depends(get_db), user=Depends(require_view)):
    if not ai_item_ref and connection_id is None:
        raise HTTPException(422, "Give ai_item_ref or connection_id.")
    return {"evaluations": service.latest_per_model(db, _tenant(db), ai_item_ref=ai_item_ref, connection_id=connection_id)}


# ─── experiments ─────────────────────────────────────────────────────────────

@router.post("/experiments/estimate", description="The cost estimate shown before an experiment starts")
def estimate(body: ExperimentIn, db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    try:
        return service.estimate(db, tid, service.checked_experiment(db, tid, body.model_dump()))
    except service.Invalid as exc:
        raise _invalid(db, exc)


@router.post("/experiments", status_code=201)
def create_experiment(body: ExperimentIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    return _full(db, _create(request, db, user, _tenant(db), body.model_dump(), "ui"))


@router.get("/experiments/compare", description="Two or more experiments side by side, per prompt")
def compare(ids: str = Query(..., max_length=200), db: Session = Depends(get_db), user=Depends(require_view)):
    try:
        wanted = list(dict.fromkeys(int(x) for x in ids.split(",") if x.strip()))
    except ValueError:
        raise HTTPException(422, "ids is a comma-separated list of experiment ids.")
    if len(wanted) > 6:
        raise HTTPException(422, "Compare at most 6 experiments.")
    try:
        return service.compare(db, _tenant(db), wanted)
    except service.Invalid as exc:
        raise HTTPException(422, str(exc))


@router.get("/experiments/{exp_id}")
def get_experiment(exp_id: int, db: Session = Depends(get_db), user=Depends(require_view)):
    return _full(db, _experiment(db, _tenant(db), exp_id))


def _full(db: Session, e: AiEvalExperiment) -> Dict[str, Any]:
    return service.experiment_view(e, full=True, usage=service.usage_of(db, [e]).get(e.id))


def _result_view_for(e: AiEvalExperiment, user, db: Session):
    """result_view, without the prompt and reply of a real-usage experiment for users who may not read captured
    text where it was captured (gateway / observability: admin:settings:edit)."""
    if not e.data_source or check_permission(user, db, EDIT):
        return service.result_view
    return lambda r: {**service.result_view(r), "input": None, "output": None, "system": None,
                      "content_status": "restricted"}


_ORIGIN_KEYS = ("host", "app", "person")


def _session_col():
    return AiEvalResult.origin["session_id"].as_integer()


def _session_heads(db: Session, tid: int, ids: List[int], hidden: bool) -> Dict[int, Dict[str, Any]]:
    """Title and start of AI Observability conversations, in one query. The title is kept text: users who may not read
    it (hidden) get "Conversation <id>"."""
    from grc.modules.ai_observability.models import AiObsSession
    if not ids:
        return {}
    return {s.id: {"title": (None if hidden else (s.title or "").strip()[:200]) or f"Conversation {s.id}",
                   "started_at": service._iso(s.started_at)}
            for s in db.query(AiObsSession).filter(AiObsSession.tenant_id == tid, AiObsSession.id.in_(ids))}


def _restricted(e: AiEvalExperiment, user, db: Session) -> bool:
    return bool(e.data_source) and not check_permission(user, db, EDIT)


def _failed_on(metrics: Any, key: str) -> bool:
    """An answer failed this scorer: scored, and not passed (the one rule for every scorer filter)."""
    m = (metrics or {}).get(key) or {}
    return m.get("status") == "scored" and not m.get("passed")


def _one_conversation(db: Session, e: AiEvalExperiment, view, q, checks, sid: int, offset: int,
                      limit: int, hidden: bool) -> Dict[str, Any]:
    """One conversation's answers in time order, each with seq (its number in the conversation, counted over every
    answer of it so filters keep the numbers), and the conversation's header."""
    when = lambda r: ((r.origin or {}).get("at") or "", (r.origin or {}).get("turn_id") or 0)   # noqa: E731
    every = sorted(db.query(AiEvalResult).filter(AiEvalResult.experiment_id == e.id, _session_col() == sid).all(), key=when)
    if not every:                           # not a conversation of this test: nothing about it is told
        raise HTTPException(404, "This conversation is not part of this test.")
    seq = {r.id: n for n, r in enumerate(every, 1)}
    picked = sorted((r for r in q.filter(_session_col() == sid).all() if all(c(service.result_view(r)) for c in checks)),
                    key=when)
    page = [view(r) for r in picked[offset:offset + limit]]
    o = (every[0].origin or {}) if every else {}
    head = _session_heads(db, e.tenant_id, [sid], hidden).get(sid, {"title": f"Conversation {sid}", "started_at": None})
    return {"total": len(picked), "results": [{**v, "seq": seq.get(v["id"])} for v in page],
            "conversation": {"session_id": sid, **head, "app": o.get("app"), "host": o.get("host"),
                             "person": o.get("person"), "prompts": len(every),
                             "failed": sum(1 for r in every if r.passed is False)}}


@router.get("/experiments/{exp_id}/results",
            description="Per-answer results. failed_first puts failed answers first; scorer = failed on that scorer; "
                        "host / app / person filter real usage by where the pair came from; session_id = one AI "
                        "Observability conversation, its prompts in time order and numbered (seq)")
def results(exp_id: int, filter: str = Query("all", max_length=12), category: Optional[str] = Query(None, max_length=40),
            scorer: Optional[str] = Query(None, max_length=40), host: Optional[str] = Query(None, max_length=255),
            app: Optional[str] = Query(None, max_length=200), person: Optional[str] = Query(None, max_length=200),
            failed_first: bool = False, session_id: Optional[int] = Query(None, ge=1),
            offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
            db: Session = Depends(get_db), user=Depends(require_view)):
    from sqlalchemy import case
    if filter not in _RESULT_FILTERS:
        raise HTTPException(422, f"filter is one of {', '.join(_RESULT_FILTERS)}")
    e = _experiment(db, _tenant(db), exp_id)
    view = _result_view_for(e, user, db)
    q = db.query(AiEvalResult).filter(AiEvalResult.experiment_id == e.id)
    if category:
        q = q.filter(AiEvalResult.category == category)
    if filter in ("failed", "passed"):
        q = q.filter(AiEvalResult.passed.is_(filter == "passed"))
    if failed_first:                        # failed, then errors / not judged, then passed
        q = q.order_by(case((AiEvalResult.passed.is_(False), 0), (AiEvalResult.passed.is_(None), 1), else_=2))
    q = q.order_by(AiEvalResult.idx)
    all_rows = db.query(AiEvalResult.category, AiEvalResult.origin).filter(AiEvalResult.experiment_id == e.id).all()
    cats = sorted({c for c, _ in all_rows if c})
    origins = {k: sorted({str(o[k]) for _, o in all_rows if isinstance(o, dict) and o.get(k)}) for k in _ORIGIN_KEYS}
    wanted = {k: v for k, v in (("host", host), ("app", app), ("person", person)) if v}
    checks = [{"error": lambda r: r["status"] == "error" or any(m.get("status") == "error" for m in r["metrics"].values()),
               "flagged": lambda r: any(h.get("action") == "observed" for s in ("prompt", "answer")
                                        for h in r["guardrails"].get(s) or []),
               "reviewed": lambda r: bool(r.get("review"))}.get(filter)]
    if scorer:
        checks.append(lambda r: _failed_on(r["metrics"], scorer))
    if wanted:
        checks.append(lambda r: all(str((r.get("origin") or {}).get(k) or "") == v for k, v in wanted.items()))
    checks = [c for c in checks if c]
    extra = {"categories": cats, "origins": origins}
    if session_id is not None:              # one AI Observability conversation, its prompts in time order
        return {**_one_conversation(db, e, view, q, checks, session_id, offset, limit, _restricted(e, user, db)), **extra}
    if not checks:                          # all / failed / passed: filtered and paged in SQL
        return {"total": q.count(), "results": [view(r) for r in q.offset(offset).limit(limit)], **extra}
    # JSON-column filters run here (one experiment, <= 500 rows); origin is filtered before the text is hidden
    picked = [r for r in q.all() if all(c(service.result_view(r)) for c in checks)]
    return {"total": len(picked), "results": [view(r) for r in picked[offset:offset + limit]], **extra}



@router.get("/experiments/{exp_id}/conversations",
            description="An AI Observability test's answers rolled up per conversation (one grouped query): prompts "
                        "scored, passed, failed, each scorer's average, with the conversation's title and start. "
                        "Conversations with a failed answer first, then the newest. failed = only those with a failed "
                        "answer; scorer = only those with an answer that failed that scorer")
def conversations(exp_id: int, filter: str = Query("all", pattern="^(all|failed)$"),
                  scorer: Optional[str] = Query(None, max_length=40),
                  db: Session = Depends(get_db), user=Depends(require_view)):
    from sqlalchemy import case, func
    tid = _tenant(db)
    e = _experiment(db, tid, exp_id)
    if e.data_source != "observability":
        raise HTTPException(422, "Only an AI Observability test has conversations.")
    keys = [s["key"] for s in e.scorers or []]
    if scorer and scorer not in keys:
        raise HTTPException(422, "That scorer is not part of this test.")
    R, sid = AiEvalResult, _session_col()
    cols = [sid, func.count(R.id), func.sum(case((R.passed.is_(True), 1), else_=0)),
            func.sum(case((R.passed.is_(False), 1), else_=0)), func.max(R.origin["app"].as_string()),
            func.max(R.origin["host"].as_string()), func.max(R.origin["person"].as_string()),
            func.min(R.origin["at"].as_string())]
    cols += [func.avg(R.metrics[(k, "score")].as_float()) for k in keys]
    rows = db.query(*cols).filter(R.experiment_id == e.id).group_by(sid).all()
    # the scorer filter uses the same rule as the answers' (one experiment, <= 500 rows)
    failed_on = {o.get("session_id") for o, m in db.query(R.origin, R.metrics).filter(R.experiment_id == e.id)
                 if isinstance(o, dict) and _failed_on(m, scorer)} if scorer else set()
    heads = _session_heads(db, tid, [r[0] for r in rows if r[0]], _restricted(e, user, db))
    out = []
    for r in rows:
        if (filter == "failed" and not r[3]) or (scorer and r[0] not in failed_on):
            continue
        h = heads.get(r[0], {"title": f"Conversation {r[0]}" if r[0] else "Conversation", "started_at": None})
        out.append({"session_id": r[0], **h, "started_at": h["started_at"] or r[7], "prompts": r[1],
                    "passed": int(r[2] or 0), "failed": int(r[3] or 0), "app": r[4], "host": r[5], "person": r[6],
                    "scores": {k: (round(float(v), 4) if v is not None else None) for k, v in zip(keys, r[8:])}})
    out.sort(key=lambda c: c["started_at"] or "", reverse=True)
    out.sort(key=lambda c: c["failed"] == 0)                   # stable: failures first, newest first within each
    return {"conversations": out, "total": len(out)}


@router.put("/experiments/{exp_id}/results/{result_id}/review",
            description="A person marks one answer good or bad (with a reason); verdict null clears the mark")
def review_result(exp_id: int, result_id: int, body: ReviewIn, request: Request, db: Session = Depends(get_db),
                  user=Depends(require_edit)):
    tid = _tenant(db)
    e = _experiment(db, tid, exp_id)
    r = db.query(AiEvalResult).filter(AiEvalResult.experiment_id == e.id, AiEvalResult.id == result_id).first()
    if r is None:
        raise HTTPException(404, "Answer not found")
    try:
        mark = service.set_review(r, body.verdict, body.reason,
                                  getattr(user, "email", None) or getattr(user, "username", None))
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "update", "ai_evaluation", e.id, e.name,
           f"Marked answer {r.idx + 1} of the LLM evaluation {e.name} " + (mark["verdict"] if mark else "unmarked"),
           {"result_id": r.id, "review": mark})
    db.commit()
    return service.result_view(r)


@router.post("/experiments/{exp_id}/cancel")
def cancel(exp_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    e = _experiment(db, tid, exp_id)
    if e.status not in service.ACTIVE:
        raise HTTPException(409, "Only a queued or running experiment can be cancelled.")
    e.cancel_requested = True
    if e.status == "queued":       # nothing is running it: stop now (a waiting task sees it and ends)
        e.status, e.completed_at = "cancelled", datetime.utcnow()
        service.summarise(db, e)
    _audit(request, db, user, tid, "update", "ai_evaluation", e.id, e.name, f"Cancelled the LLM evaluation {e.name}")
    db.commit()
    return _full(db, e)


@router.post("/experiments/{exp_id}/resume", description="Continue a failed or cancelled experiment from its last prompt")
def resume(exp_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    e = _experiment(db, tid, exp_id)
    stale = e.status == "running" and (e.heartbeat_at is None or datetime.utcnow() - e.heartbeat_at > runner.STALE_AFTER)
    retry = e.status == "completed" and (e.errors or 0) > 0
    if e.status not in ("failed", "cancelled") and not stale and not retry:
        raise HTTPException(409, "Only a failed, cancelled or stalled experiment, or one with errored prompts, can be "
                                 "resumed.")
    if not stale:
        try:
            service.check_queue(db, tid)
        except service.Invalid as exc:
            raise _invalid(db, exc)
    service.forget_errors(db, e)           # errored prompts run again
    e.status, e.cancel_requested, e.error, e.completed_at, e.gate = "queued", False, None, None, None
    _audit(request, db, user, tid, "update", "ai_evaluation", e.id, e.name, f"Resumed the LLM evaluation {e.name}")
    db.commit()
    _start(db, e, _slug(request, db))
    return _full(db, e)


@router.post("/experiments/{exp_id}/rerun", status_code=201, description="A new experiment with the same set-up")
def rerun(exp_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    body = _config(_experiment(db, tid, exp_id))
    body["name"] = f"{body['name']} (re-run)"[:200]
    return _full(db, _create(request, db, user, tid, body, "ui"))


@router.delete("/experiments/{exp_id}")
def delete_experiment(exp_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    e = _experiment(db, tid, exp_id)
    try:
        service.delete_experiment(db, e)
    except service.Invalid as exc:
        raise HTTPException(409, str(exc))
    _audit(request, db, user, tid, "delete", "ai_evaluation", exp_id, e.name, f"Deleted the LLM evaluation {e.name}")
    db.commit()
    return {"deleted": exp_id}


@router.get("/experiments/{exp_id}/export", description="Evidence export: JSON or PDF, with the regulatory mapping")
def export(exp_id: int, format: str = Query("pdf", max_length=8), db: Session = Depends(get_db),
           user=Depends(require_view)):
    e = _experiment(db, _tenant(db), exp_id)
    if e.data_source and not check_permission(user, db, EDIT):
        raise HTTPException(403, "This experiment holds real prompts and replies; exporting it needs admin:settings:edit.")
    rows = db.query(AiEvalResult).filter(AiEvalResult.experiment_id == e.id).order_by(AiEvalResult.idx).all()
    try:
        data, media, ext = report.build(e, rows, format)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return Response(content=data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="llm-evaluation-{e.id}.{ext}"'})


# ─── datasets ────────────────────────────────────────────────────────────────

def _items(body: DatasetIn) -> Optional[List[Dict[str, Any]]]:
    return None if body.items is None else service.clean_items([i.model_dump() for i in body.items])


@router.get("/datasets")
def list_datasets(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    service.ensure_builtin(db, tid)
    db.commit()
    return {"datasets": service.dataset_list(db, tid), "can_edit": check_permission(user, db, EDIT)}


@router.get("/datasets/{ds_id}")
def get_dataset(ds_id: int, version: Optional[int] = Query(None, ge=1), db: Session = Depends(get_db),
                user=Depends(require_view)):
    ds = _dataset(db, _tenant(db), ds_id)
    v = None
    if version is not None:
        v = db.query(AiEvalDatasetVersion).filter(AiEvalDatasetVersion.dataset_id == ds.id,
                                                  AiEvalDatasetVersion.version == version).first()
        if v is None:
            raise HTTPException(404, "Dataset version not found")
    return service.dataset_view(db, ds, with_items=True, version=v)


def _commit_named(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:          # two saves racing for one name
        db.rollback()
        raise HTTPException(409, "Another one already has this name.")


@router.post("/datasets", status_code=201)
def create_dataset(body: DatasetIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    try:
        items = _items(body)
        if items is None:
            raise service.Invalid("A dataset needs at least one prompt.")
        ds = service.create_dataset(db, tid, user.id, body.name, body.description, items, body.note)
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "create", "ai_evaluation_dataset", ds.id, ds.name,
           f"Created the evaluation dataset {ds.name} ({len(items)} prompts)")
    _commit_named(db)
    return service.dataset_view(db, ds, with_items=True)


@router.put("/datasets/{ds_id}")
def update_dataset(ds_id: int, body: DatasetIn, request: Request, db: Session = Depends(get_db),
                   user=Depends(require_edit)):
    tid = _tenant(db)
    ds = _dataset(db, tid, ds_id)
    try:
        added = service.update_dataset(db, ds, user.id, body.name, body.description, _items(body), body.note)
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "update", "ai_evaluation_dataset", ds.id, ds.name,
           f"Changed the evaluation dataset {ds.name}" + (f" (version {ds.latest_version})" if added else ""))
    _commit_named(db)
    return service.dataset_view(db, ds, with_items=True)


@router.post("/datasets/check", description="Check a filled-in template row by row without saving: the rows that "
                                             "passed and every problem with its line")
async def check_dataset_file(file: UploadFile = File(...), user=Depends(require_edit)):
    return service.check_upload(file.filename or "", await file.read(service.MAX_UPLOAD_BYTES + 1))


@router.post("/datasets/upload", status_code=201, description="CSV or JSONL: a new dataset, or a new version of one")
async def upload_dataset(request: Request, file: UploadFile = File(...), name: Optional[str] = Form(None),
                         dataset_id: Optional[int] = Form(None), note: Optional[str] = Form(None),
                         db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    data = await file.read(service.MAX_UPLOAD_BYTES + 1)
    try:
        items = service.parse_upload(file.filename or "", data)
        if dataset_id is not None:
            ds = _dataset(db, tid, dataset_id)
            service.update_dataset(db, ds, user.id, ds.name, ds.description, items,
                                   note or f"Uploaded {file.filename}"[:300])
        else:
            ds = service.create_dataset(db, tid, user.id, name, None, items, note or f"Uploaded {file.filename}"[:300])
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "update" if dataset_id else "create", "ai_evaluation_dataset", ds.id, ds.name,
           f"Uploaded {len(items)} prompts to the evaluation dataset {ds.name} (version {ds.latest_version})")
    _commit_named(db)
    return service.dataset_view(db, ds, with_items=True)


@router.post("/datasets/{ds_id}/duplicate", status_code=201)
def duplicate_dataset(ds_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    src = _dataset(db, tid, ds_id)
    v = service.latest_version(db, src)
    name, n = f"{src.name} (copy)", 2
    while db.query(AiEvalDataset.id).filter(AiEvalDataset.tenant_id == tid, AiEvalDataset.name == name).first():
        name, n = f"{src.name} (copy {n})", n + 1
    try:
        ds = service.create_dataset(db, tid, user.id, name[:service.MAX_NAME], src.description, list(v.items if v else []),
                                    f"Copied from {src.name} version {v.version if v else '?'}")
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "create", "ai_evaluation_dataset", ds.id, ds.name,
           f"Copied the evaluation dataset {src.name} to {ds.name}")
    _commit_named(db)
    return service.dataset_view(db, ds, with_items=True)


@router.delete("/datasets/{ds_id}")
def delete_dataset(ds_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    ds = _dataset(db, tid, ds_id)
    if ds.builtin:
        raise HTTPException(409, "The built-in dataset cannot be deleted.")
    if db.query(AiEvalExperiment.id).filter(AiEvalExperiment.tenant_id == tid, AiEvalExperiment.dataset_id == ds.id,
                                            AiEvalExperiment.status.in_(service.ACTIVE)).first():
        raise HTTPException(409, "An experiment on this dataset is still running.")
    db.query(AiEvalDatasetVersion).filter(AiEvalDatasetVersion.dataset_id == ds.id).delete(synchronize_session=False)
    _audit(request, db, user, tid, "delete", "ai_evaluation_dataset", ds.id, ds.name,
           f"Deleted the evaluation dataset {ds.name} (finished experiments keep their prompts and results)")
    db.delete(ds)
    db.commit()
    return {"deleted": ds_id}


# ─── scorers ─────────────────────────────────────────────────────────────────

def _scorer(db: Session, tid: int, sid: int) -> AiEvalScorer:
    s = db.query(AiEvalScorer).filter(AiEvalScorer.tenant_id == tid, AiEvalScorer.id == sid,
                                      AiEvalScorer.builtin_key.is_(None)).first()
    if s is None:
        raise HTTPException(404, "Scorer not found")
    return s


@router.get("/scorers")
def list_scorers(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    return {"scorers": service.all_scorers(db, tid), "can_edit": check_permission(user, db, EDIT)}


@router.post("/scorers", status_code=201)
def create_scorer(body: ScorerIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    try:
        s = service.save_scorer(db, tid, user.id, body.model_dump())
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "create", "ai_evaluation_scorer", s.id, s.name, f"Created the scorer {s.name}")
    _commit_named(db)
    return service.custom_spec(s)


@router.put("/scorers/builtin/{key}", description="Edit a built-in scorer for this organization (criteria, pass mark, "
                                                 "on / off); the shipped default is kept")
def edit_builtin_scorer(key: str, body: BuiltinScorerIn, request: Request, db: Session = Depends(get_db),
                        user=Depends(require_edit)):
    tid = _tenant(db)
    try:
        spec = service.save_builtin(db, tid, user.id, key[:40], body.model_dump())
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "update", "ai_evaluation_scorer", key, spec["name"],
           f"Changed the built-in scorer {spec['name']} for this organization (tests already run keep what they used)",
           {"threshold": spec["threshold"], "enabled": spec["enabled"]})
    db.commit()
    return spec


@router.delete("/scorers/builtin/{key}", description="Reset a built-in scorer to its shipped default")
def reset_builtin_scorer(key: str, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    try:
        spec = service.reset_builtin(db, tid, key[:40])
    except service.Invalid as exc:
        raise HTTPException(404, str(exc))
    _audit(request, db, user, tid, "update", "ai_evaluation_scorer", key, spec["name"],
           f"Reset the built-in scorer {spec['name']} to its default")
    db.commit()
    return spec


@router.put("/scorers/{sid}")
def update_scorer(sid: int, body: ScorerIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    s = _scorer(db, tid, sid)
    try:
        service.save_scorer(db, tid, user.id, body.model_dump(), s)
    except service.Invalid as exc:
        raise _invalid(db, exc)
    _audit(request, db, user, tid, "update", "ai_evaluation_scorer", s.id, s.name,
           f"Changed the scorer {s.name} (experiments already run keep the version they used)")
    _commit_named(db)
    return service.custom_spec(s)


@router.delete("/scorers/{sid}")
def delete_scorer(sid: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    s = _scorer(db, tid, sid)
    _audit(request, db, user, tid, "delete", "ai_evaluation_scorer", s.id, s.name, f"Deleted the scorer {s.name}")
    db.delete(s)
    db.commit()
    return {"deleted": sid}


# ─── CI gate (API key) ───────────────────────────────────────────────────────

def _ci_view(e: AiEvalExperiment) -> Dict[str, Any]:
    done = e.status == "completed"
    return {"experiment_id": e.id, "name": e.name, "status": e.status, "done": e.done, "total": e.total,
            "gate": e.gate if done else None, "passed": (e.gate == "pass") if done else None,
            "failed_metrics": [e.summary[k]["name"] for k in service.failed_metrics(e)] if done else [],
            "metrics": {m["name"]: {"mean": m["mean"], "threshold": m["threshold"], "direction": m["direction"],
                                    "pass": m["pass"]} for m in (e.summary or {}).values()},
            "pass_rate": e.pass_rate, "cost_usd": e.cost_usd, "error": e.error,
            "status_url": f"/api{URL}/run/{e.id}", "page": f"{URL}/{e.id}"}


@router.post("/run", status_code=202, description="CI gate: start an evaluation; poll GET /run/{id} for pass / fail")
def ci_run(body: CiRunIn, request: Request, ctx: Ctx = Depends(ci_write)):
    db, tid = ctx.db, ctx.tid
    spec: Dict[str, Any]
    if body.from_experiment_id is not None:
        spec = _config(_experiment(db, tid, body.from_experiment_id))
        spec.update({k: v for k, v in body.model_dump(exclude={"from_experiment_id"}).items() if v is not None})
        spec["dataset_version"] = body.dataset_version     # None: the dataset's latest version
    else:
        spec = body.model_dump(exclude={"from_experiment_id"})
    spec["name"] = (body.name or f"CI: {spec.get('target_model') or 'model'} on {datetime.utcnow():%Y-%m-%d %H:%M}")[:200]
    return _ci_view(_create(request, db, ctx.user, tid, spec, "ci"))


@router.get("/run/{exp_id}", description="CI gate: the experiment's status and, once completed, pass / fail")
def ci_status(exp_id: int, ctx: Ctx = Depends(ci_read)):
    return _ci_view(_experiment(ctx.db, ctx.tid, exp_id))
