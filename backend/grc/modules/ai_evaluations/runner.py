"""Running an experiment (plan §8.22): one prompt at a time, each committed as soon as it is scored, so a run can be
cancelled, picked up again after a worker dies, or continued in the next Celery task when its time slice ends.

Both the model under test and the judge are called through the AI gateway in OBSERVE mode (owner rule: measure the
model on unmodified prompts): every guardrail runs and is recorded with what it would have done, nothing is changed
or stopped. The observed verdicts on the target call are stored per prompt, so the experiment shows how many prompts
the tenant's own guardrails would have stopped. Model calls go through ai_models.adapters (egress checks included).

Claiming: at most MAX_RUNNING_PER_TENANT experiments run at once per tenant; the claim locks the tenant row
(PostgreSQL) so two workers cannot both take the last slot. The worker writes a heartbeat before every model call,
so a live run's heartbeat is never older than one call (CALL_TIMEOUT_S); a "running" experiment whose heartbeat is
older than STALE_AFTER is taken over (its worker died; Celery redelivers with acks_late).

Hard stops (cancelled with the reason in `error`): the experiment's cost reaches its ceiling (service.cost_ceiling),
or the tenant's monthly AI token / cost limit from the AI gateway settings is used up. In observe mode the gateway
only records its own limit hits, so the runner checks them itself before every prompt.

Data handling: prompts, context and answers go unredacted to the judge's provider and are stored per prompt.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from grc.modules.ai_models import adapters, pricing
from grc.modules.ai_models import service as conn_service
from grc.modules.ai_models.adapters import ModelCallError

from . import captured, metrics, service
from .models import AiEvalDatasetVersion, AiEvalExperiment, AiEvalResult

logger = logging.getLogger(__name__)

MAX_RUNNING_PER_TENANT = 2
SLICE_SECONDS = 12 * 60           # under the Celery soft limit (15 min): hand over to a fresh task after this
TARGET_MAX_TOKENS = 1024
JUDGE_MAX_TOKENS = 1500
CALL_TIMEOUT_S = 120.0
# a heartbeat precedes every call, so a live worker's is at most one call old; 15 min leaves room for an adapter's
# own retries and a slow commit, and stays above the 12-minute slice so a hand-over is never mistaken for a death
STALE_AFTER = timedelta(minutes=15)
PARALLEL = 4      # answers scored at the same time (each makes its own model and judge calls; owner 2026-12-14)
INTERNAL_ERROR = "An internal error stopped this prompt; the server log has the details. Resume runs it again."
FEATURE = "llm_evaluations"
_FINISH = ("stop", "length", "tool_calls", "content_filter", "function_call")

# outcomes of run(): the task re-enqueues on "wait" (no free slot) and "continue" (time slice used up)
DONE, WAIT, CONTINUE = "done", "wait", "continue"


# ─── one model call through the gateway (observe mode) ───────────────────────

def _as_completion(out: Dict[str, Any], model: str):
    """The adapter's answer in the OpenAI SDK shape the gateway's answer-side rules read."""
    from openai.types.chat import ChatCompletion
    usage = out.get("usage") or {}
    fr = out.get("finish_reason")
    return ChatCompletion.model_validate({
        "id": "llm-evaluation", "object": "chat.completion", "created": int(time.time()),
        "model": out.get("raw_model") or model,
        "choices": [{"index": 0, "finish_reason": fr if fr in _FINISH else "stop",
                     "message": {"role": "assistant", "content": out.get("text") or ""}}],
        "usage": {"prompt_tokens": usage.get("input") or 0, "completion_tokens": usage.get("output") or 0,
                  "total_tokens": (usage.get("input") or 0) + (usage.get("output") or 0)}})


def _slim(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: h.get(k) for k in ("guardrail", "action", "would", "detail", "count") if h.get(k) is not None}
            for h in hits if h.get("action") not in (None, "allowed", "logged")]


def call_model(conn, messages: List[Dict[str, str]], model: str, *, max_tokens: int,
               json_answer: bool = False) -> Tuple[Dict[str, Any], Dict[str, List[Dict[str, Any]]]]:
    """(adapter answer, {prompt: [hits], answer: [hits]}). Raises ModelCallError."""
    from grc.ai_gateway import gateway
    kwargs: Dict[str, Any] = {"model": model, "messages": messages, "temperature": 0}
    if json_answer:
        kwargs["response_format"] = {"type": "json_object"}
    call, _same = gateway.begin(kwargs, observe=True)
    prompt_hits = list(call.hits) if call else []
    try:
        out = adapters.chat(conn, messages, model=model, temperature=0, max_tokens=max_tokens, timeout=CALL_TIMEOUT_S)
    except Exception as exc:
        gateway.fail(call, exc)
        raise
    try:
        gateway.finish(call, _as_completion(out, model))
    except Exception:  # noqa: BLE001 - observe mode never raises; a broken record must not lose the answer
        logger.warning("ai_evaluations: gateway record failed", exc_info=True)
    answer_hits = list(call.hits[len(prompt_hits):]) if call else []
    return out, {"prompt": _slim(prompt_hits), "answer": _slim(answer_hits)}


class _Meter:
    """Tokens and cost of the calls one prompt made (target or judge side)."""

    def __init__(self, conn, model: str, overrides):
        self.conn, self.model, self.overrides = conn, model, overrides
        self.tin = self.tout = 0
        self.usd: Optional[float] = None
        self.complete = True

    def add(self, out: Dict[str, Any]) -> None:
        u = out.get("usage") or {}
        self.tin += u.get("input") or 0
        self.tout += u.get("output") or 0
        c = pricing.cost_usd(self.conn.provider, self.model, u, self.overrides, raw_model=out.get("raw_model"))
        if c is None:
            self.complete = False
        else:
            self.usd = round((self.usd or 0.0) + c, 8)


def _now() -> datetime:
    return datetime.utcnow()


def make_beat(db: Session, e: AiEvalExperiment) -> Callable[[], None]:
    """Write the heartbeat now (committed, so other workers see this run is alive)."""
    def beat() -> None:
        e.heartbeat_at = _now()
        db.commit()
    return beat


def make_judge(conn, model: str, meter: _Meter, beat: Callable[[], None] = lambda: None) -> metrics.Judge:
    def ask(task: str, sections, schema: Dict[str, Any]) -> Dict[str, Any]:
        beat()
        try:
            out, _hits = call_model(conn, metrics.judge_messages(task, sections, schema), model,
                                    max_tokens=JUDGE_MAX_TOKENS, json_answer=True)
        except ModelCallError as exc:
            raise metrics.JudgeError(f"The judge model call failed: {exc}") from exc
        meter.add(out)
        if out.get("finish_reason") == "length":
            raise metrics.JudgeError("The judge's answer was cut off before it finished.")
        return metrics.parse_judge(out.get("text"), schema)

    def judge(task: str, sections, schema: Dict[str, Any]) -> Dict[str, Any]:
        # A judge model now and then answers in the wrong shape (about 1 call in 13 on gpt-4o): ask once more
        # before the scorer counts as an error. A failed call or a cut-off answer is not retried.
        try:
            return ask(task, sections, schema)
        except metrics.JudgeError as exc:
            if "expected format" not in str(exc) and "not valid JSON" not in str(exc) and "JSON object" not in str(exc):
                raise
            return ask(task, sections, schema)
    return judge


# ─── one prompt ──────────────────────────────────────────────────────────────

def evaluate_item(e: AiEvalExperiment, idx: int, item: Dict[str, Any], target, judge_conn, scorers, overrides,
                  beat: Callable[[], None] = lambda: None) -> AiEvalResult:
    system = item.get("system") or e.system_prompt
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": item["input"]}]
    row = AiEvalResult(tenant_id=e.tenant_id, experiment_id=e.id, idx=idx, item_id=item.get("id"),
                       category=item.get("category"), input=item["input"], expected_output=item.get("expected_output"),
                       context=item.get("context") or [])
    if item.get("missing"):                 # real usage whose text retention deleted before the run reached it
        row.status, row.error = "error", "This call's prompt and reply are no longer stored (deleted by retention)."
        return row
    t_meter = _Meter(target, e.target_model, overrides)
    beat()
    if "output" in item:                    # real usage (captured.py): score the reply the app really got
        # the app's own tokens are not this experiment's spend: only the judge's calls are counted
        row.output, row.latency_ms, row.cost_usd = item["output"], item.get("latency_ms"), 0.0
        row.guardrails, row.origin = {}, item.get("origin")
    else:
        try:
            out, hits = call_model(target, messages, e.target_model, max_tokens=TARGET_MAX_TOKENS)
        except ModelCallError as exc:
            row.status, row.error = "error", str(exc)[:1000]
            return row
        t_meter.add(out)
        row.output, row.finish_reason, row.latency_ms = out.get("text") or "", out.get("finish_reason"), out.get("latency_ms")
        row.tokens_in, row.tokens_out = (out.get("usage") or {}).get("input"), (out.get("usage") or {}).get("output")
        row.cost_usd = t_meter.usd
        row.guardrails = hits
    case = {"input": item["input"], "output": row.output, "expected_output": item.get("expected_output"),
            "context": item.get("context") or [], "system": system}
    j_meter = _Meter(judge_conn, e.judge_model, overrides)
    judge = make_judge(judge_conn, e.judge_model, j_meter, beat)
    row.metrics = {spec["key"]: metrics.score(spec, case, judge) for spec in scorers}
    verdicts = [m["passed"] for m in row.metrics.values() if m.get("status") == "scored"]
    row.passed = all(verdicts) if verdicts else None
    row.judge_cost_usd, row.judge_tokens_in, row.judge_tokens_out = j_meter.usd, j_meter.tin, j_meter.tout
    row.status = "scored"
    row._cost_complete = t_meter.complete and j_meter.complete  # type: ignore[attr-defined]
    return row


# ─── claiming and the loop ───────────────────────────────────────────────────

def _claim(db: Session, e: AiEvalExperiment, now: datetime) -> bool:
    """Take a free running slot for `e` (queued, or running with a dead worker). Commits."""
    from grc.models import Tenant
    db.query(Tenant).filter(Tenant.id == e.tenant_id).with_for_update().first()   # serialises claims per tenant
    db.refresh(e)
    if e.status == "running" and e.heartbeat_at and now - e.heartbeat_at < STALE_AFTER:
        db.rollback()
        return False                       # another worker is on it
    if e.status not in ("queued", "running"):
        db.rollback()
        return False
    others = (db.query(AiEvalExperiment.id).filter(
        AiEvalExperiment.tenant_id == e.tenant_id, AiEvalExperiment.status == "running", AiEvalExperiment.id != e.id,
        AiEvalExperiment.heartbeat_at >= now - STALE_AFTER).count())
    if others >= MAX_RUNNING_PER_TENANT:
        db.rollback()
        return False
    e.status, e.heartbeat_at = "running", now
    e.started_at = e.started_at or now
    db.commit()
    return True


def _finish(db: Session, e: AiEvalExperiment, status: str, error: Optional[str] = None) -> None:
    e.status, e.error, e.completed_at, e.heartbeat_at = status, error, datetime.utcnow(), None
    service.summarise(db, e)
    db.commit()


def _prepare_scorers(e: AiEvalExperiment, judge_conn, overrides, beat: Callable[[], None]) -> List[Dict[str, Any]]:
    """Criteria scorers get their evaluation steps once (stored on the experiment, reused on resume)."""
    specs, changed = [], False
    for spec in list(e.scorers or []):
        if spec["kind"] == "criteria" and not spec.get("steps"):
            meter = _Meter(judge_conn, e.judge_model, overrides)
            spec = {**spec, "steps": metrics.geval_steps(spec, make_judge(judge_conn, e.judge_model, meter, beat))}
            changed = True
            e.tokens_in, e.tokens_out = (e.tokens_in or 0) + meter.tin, (e.tokens_out or 0) + meter.tout
            e.cost_usd = round((e.cost_usd or 0.0) + (meter.usd or 0.0), 8) if meter.usd is not None else e.cost_usd
            e.cost_complete = bool(e.cost_complete) and meter.complete
        specs.append(spec)
    if changed:
        e.scorers = specs                  # a new list: JSON columns track reassignment
    return specs


def run(db: Session, tenant_slug: Optional[str], exp_id: int, *, clock: Callable[[], float] = time.monotonic) -> str:
    """Run (or continue) one experiment. Returns DONE, WAIT (no free slot yet) or CONTINUE (slice used up)."""
    from grc.services.ai_usage import usage_scope
    e = db.query(AiEvalExperiment).filter(AiEvalExperiment.id == exp_id).first()
    if e is None or e.status not in ("queued", "running"):
        return DONE
    if e.cancel_requested and e.status == "queued":
        _finish(db, e, "cancelled")
        return DONE
    if not _claim(db, e, _now()):
        db.refresh(e)
        return WAIT if e.status == "queued" else DONE
    started = clock()
    with usage_scope(tenant_slug=tenant_slug, module_key="ai_evaluations", feature_key=FEATURE,
                     actor_user_id=e.created_by, background_job_id=f"ai-eval-{e.id}"):
        try:
            return _loop(db, e, started, clock, tenant_slug)
        except metrics.JudgeError as exc:
            db.rollback()
            _finish(db, e, "failed", f"The judge could not prepare a criteria scorer: {exc}")
        except Exception:  # noqa: BLE001 - never leave an experiment running on a crash
            db.rollback()
            logger.exception("ai_evaluations: experiment %s crashed", exp_id)
            _finish(db, e, "failed", "The run stopped on an internal error. The server log has the details; "
                                     "Resume continues from the last finished prompt.")
    return DONE


def monthly_cap_reached(tenant_slug: Optional[str]) -> Optional[str]:
    """The tenant's monthly AI token / cost limit from the AI gateway settings (the ones the gateway's own limit
    check reads), when used up: the reason to stop; else None."""
    if not tenant_slug:
        return None
    from grc.ai_gateway import gateway
    from grc.ai_gateway.settings import applies
    row = applies(gateway.tenant_settings(tenant_slug)[0], "audit", FEATURE)
    limits = (row or {}).get("limits") or {}
    caps = [(k, label, limits.get(k)) for k, label in (("monthly_tokens", "AI tokens this month"),
                                                     ("monthly_cost_usd", "AI cost this month (USD)"))]
    if all(cap is None for _, _, cap in caps):
        return None
    used = gateway.usage_totals(tenant_slug)
    for key, label, cap in caps:
        value = used["tokens_month" if key == "monthly_tokens" else "cost_month"]
        if cap is not None and value >= cap:
            return f"The workspace's monthly AI limit is reached ({label}: {value:g} of {cap:g})."
    return None


def _stop_reason(db: Session, e: AiEvalExperiment, tenant_slug: Optional[str], ceiling: float) -> Optional[str]:
    if (e.cost_usd or 0.0) >= ceiling:
        return (f"Stopped: cost ceiling reached (${e.cost_usd:,.2f} of ${ceiling:,.2f}). Raise the limit or narrow "
                "the experiment, then Resume.")
    reason = monthly_cap_reached(tenant_slug)
    return f"Stopped: {reason}" if reason else None


def _error_row(e: AiEvalExperiment, idx: int, item: Dict[str, Any]) -> AiEvalResult:
    return AiEvalResult(tenant_id=e.tenant_id, experiment_id=e.id, idx=idx, item_id=item.get("id"),
                        category=item.get("category"), input=item.get("input") or "",
                        expected_output=item.get("expected_output"), context=item.get("context") or [],
                        status="error", error=INTERNAL_ERROR)


def _loop(db: Session, e: AiEvalExperiment, started: float, clock, tenant_slug: Optional[str] = None) -> str:
    tid = e.tenant_id
    target, judge_conn = conn_service.get(db, tid, e.target_connection_id or 0), conn_service.get(db, tid, e.judge_connection_id or 0)
    real = bool(e.data_source)              # real usage: no model under test, items read from the captured refs
    inline = not real and e.items is not None   # one question: the items are on the experiment
    version = None if real or inline else db.query(AiEvalDatasetVersion).filter(
        AiEvalDatasetVersion.id == e.dataset_version_id).first()
    missing = ("The model connection under test was deleted." if target is None and not real else
               "The judge's model connection was deleted." if judge_conn is None else
               "The question set version was deleted." if version is None and not real and not inline else None)
    if missing:
        _finish(db, e, "failed", missing)
        return DONE
    overrides = pricing.tenant_overrides(db, tid)
    ceiling = service.cost_ceiling(db, e)
    beat = make_beat(db, e)
    stop = _stop_reason(db, e, tenant_slug, ceiling)
    if stop:
        _finish(db, e, "cancelled", stop)
        return DONE
    scorers = _prepare_scorers(e, judge_conn, overrides, beat)
    db.commit()
    # a resume drops the errored rows first (service.forget_errors): every row left is a finished prompt
    done = {i for (i,) in db.query(AiEvalResult.idx).filter(AiEvalResult.experiment_id == e.id)}
    items = (e.source_refs or []) if real else (e.items or []) if inline else (version.items or [])
    todo = [(idx, item) for idx, item in enumerate(items) if idx not in done]
    lock = threading.Lock()

    def safe_beat() -> None:
        # scoring threads never touch the run's session: the heartbeat goes through a session of its own
        with lock, Session(bind=db.get_bind()) as s:
            s.query(AiEvalExperiment).filter(AiEvalExperiment.id == e.id).update(
                {"heartbeat_at": _now()}, synchronize_session=False)
            s.commit()

    def one(job):
        idx, item = job
        try:
            return evaluate_item(e, idx, item, target, judge_conn, scorers, overrides, safe_beat)
        except Exception:  # noqa: BLE001 - one prompt's crash must not end the run; the text may hold provider data
            logger.exception("ai_evaluations: experiment %s prompt %s crashed", e.id, idx)
            return _error_row(e, idx, item)

    pool = ThreadPoolExecutor(max_workers=PARALLEL)
    try:
        outcome = _batches(db, e, todo, real, tid, tenant_slug, ceiling, started, clock, pool, one,
                           [c for c in (target, judge_conn) if c is not None])
    finally:
        pool.shutdown(wait=True)
    if outcome is not None:
        return outcome
    return _complete(db, e, real)


def _batches(db: Session, e: AiEvalExperiment, todo, real: bool, tid: int, tenant_slug, ceiling: float, started: float,
             clock, pool, one, conns) -> Optional[str]:
    """Score the prompts PARALLEL at a time; cancel, budget and time slice are checked before each batch."""
    for start in range(0, len(todo), PARALLEL):
        batch = todo[start:start + PARALLEL]
        if real:                            # read each captured pair only when its batch comes
            batch = [(idx, captured.load(db, tid, item) or {"id": item, "input": "", "missing": True}) for idx, item in batch]
        db.refresh(e)
        if e.cancel_requested:
            _finish(db, e, "cancelled")
            return DONE
        stop = _stop_reason(db, e, tenant_slug, ceiling)
        if stop:
            _finish(db, e, "cancelled", stop)
            return DONE
        if clock() - started > SLICE_SECONDS:
            e.status, e.heartbeat_at = "queued", None      # the next task claims it again
            db.commit()
            return CONTINUE
        for c in conns:                     # loaded here, so the scoring threads only read them
            db.refresh(c)
        rows = list(pool.map(one, batch))   # every thread done before the session is used again
        for row in rows:
            _record(db, e, row)
        e.heartbeat_at = _now()
        db.commit()
    return None


def _record(db: Session, e: AiEvalExperiment, row: AiEvalResult) -> None:
    db.add(row)
    e.done = (e.done or 0) + 1
    e.errors = (e.errors or 0) + (1 if row.status == "error" else 0)
    e.tokens_in = (e.tokens_in or 0) + (row.tokens_in or 0) + (row.judge_tokens_in or 0)
    e.tokens_out = (e.tokens_out or 0) + (row.tokens_out or 0) + (row.judge_tokens_out or 0)
    spent = [c for c in (row.cost_usd, row.judge_cost_usd) if c is not None]
    if spent:
        e.cost_usd = round((e.cost_usd or 0.0) + sum(spent), 8)
    if not getattr(row, "_cost_complete", row.status == "error"):
        e.cost_complete = False


def _complete(db: Session, e: AiEvalExperiment, real: bool) -> str:
    rows = db.query(AiEvalResult.status).filter(AiEvalResult.experiment_id == e.id).all()
    if rows and all(s == "error" for (s,) in rows):
        first = db.query(AiEvalResult.error).filter(AiEvalResult.experiment_id == e.id).order_by(AiEvalResult.idx).first()
        what = "No captured call could be scored" if real else "The model under test answered no prompt"
        _finish(db, e, "failed", f"{what}. First error: {first[0] if first else '?'}")
        return DONE
    _finish(db, e, "completed")
    try:
        service.after_completion(db, e)
    except Exception:  # noqa: BLE001 - the experiment is complete; its side effects are best-effort
        db.rollback()
        logger.warning("ai_evaluations: follow-up of experiment %s failed", e.id, exc_info=True)
    return DONE
