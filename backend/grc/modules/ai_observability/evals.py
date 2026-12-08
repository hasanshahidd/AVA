"""Annotate and online evaluation (plan §8.27 O6), on top of F17 (grc/modules/ai_evaluations).

- Review queue: a turn is queued, then reviewed with a label (good | bad | unsure), an optional 0-10 score and a note.
- "Add to dataset": the turn's captured prompt (input) and reply (expected output) become a new version of an F17
  dataset (or a new dataset). Needs captured text: with capture off there is nothing to copy.
- Eval jobs: score new turns that have captured text with F17 scorers and an F17 judge (same metric code, same judge
  path through the AI guardrails). Caps: per job turns per run, a sample share and USD per day (at most F17's
  tenant max_experiment_usd); per tenant all jobs together spend at most max_experiment_usd a day. A judge model
  without a known price is refused (its spend cannot be capped), and stopped after one turn should its price go.
  One run per job at a time: a run takes the job's lease (running_until, renewed each turn).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .models import AiObsEvalJob, AiObsPayload, AiObsTurn

logger = logging.getLogger(__name__)

LABELS = ("good", "bad", "unsure")
MAX_JOB_TURNS = 200
LEASE = timedelta(minutes=5)
CATEGORY = "Observed"


class Invalid(ValueError):
    pass


def turn_text(db: Session, turn: AiObsTurn) -> Dict[str, str]:
    rows = (db.query(AiObsPayload.role, AiObsPayload.text).filter(AiObsPayload.turn_id == turn.id)
            .order_by(AiObsPayload.id).all())
    prompts = [t for r, t in rows if r == "prompt"]
    replies = [t for r, t in rows if r == "reply"]
    return {"input": "\n\n".join(prompts[-1:]) if prompts else "", "output": replies[-1] if replies else ""}


def review(turn: AiObsTurn, action: str, who: str, label: Optional[str] = None, score: Optional[float] = None,
           note: Optional[str] = None) -> None:
    if action == "queue":
        turn.review_status = "queued"
        turn.review = {**(turn.review or {}), "queued_by": who, "queued_at": datetime.utcnow().isoformat() + "Z"}
    elif action == "done":
        if label not in LABELS:
            raise Invalid("Choose good, bad or unsure.")
        if score is not None and not 0 <= score <= 10:
            raise Invalid("The score is 0 to 10.")
        turn.review_status = "reviewed"
        turn.review = {"label": label, "score": score, "note": (note or "").strip()[:1000] or None, "by": who,
                       "at": datetime.utcnow().isoformat() + "Z"}
    elif action == "clear":
        turn.review_status, turn.review = None, None
    else:
        raise Invalid("Unknown review action.")


def add_to_dataset(db: Session, tid: int, turn: AiObsTurn, user_id: Optional[int], dataset_id: Optional[int],
                   new_name: Optional[str]) -> Dict[str, Any]:
    from grc.modules.ai_evaluations import service as ev
    text = turn_text(db, turn)
    if not text["input"]:
        raise Invalid("This turn has no captured prompt. Turn on text capture in AI Observability settings to build "
                      "datasets from live traffic.")
    item = {"id": f"turn-{turn.id}", "category": CATEGORY, "input": text["input"][:ev.MAX_TEXT],
            "expected_output": text["output"][:ev.MAX_TEXT] or None, "context": []}
    try:
        if dataset_id:
            ds = ev.get_dataset(db, tid, dataset_id)
            if ds is None:
                raise Invalid("Dataset not found.")
            if ds.builtin:
                raise Invalid("The built-in dataset cannot be changed: choose or create your own.")
            latest = ev.latest_version(db, ds)
            items = [i for i in (latest.items if latest else []) if i.get("id") != item["id"]]
            v = ev.add_version(db, ds, ev.clean_items(items + [item]), user_id, f"Added turn {turn.id} from AI Observability")
        else:
            ds = ev.create_dataset(db, tid, user_id, new_name, "Turns collected from live AI traffic (AI Observability).",
                                   ev.clean_items([item]), f"Turn {turn.id} from AI Observability")
            v = ev.latest_version(db, ds)
    except ev.Invalid as e:
        raise Invalid(str(e))
    return {"dataset_id": ds.id, "dataset_name": ds.name, "version": v.version, "items": v.item_count}


# ─── eval jobs ───────────────────────────────────────────────────────────────

def job_view(j: AiObsEvalJob) -> Dict[str, Any]:
    return {"id": j.id, "name": j.name, "enabled": j.enabled, "source_id": j.source_id,
            "judge_connection_id": j.judge_connection_id, "judge_model": j.judge_model, "scorers": list(j.scorers or []),
            "sample_pct": j.sample_pct, "max_turns_per_run": j.max_turns_per_run, "max_usd_per_day": j.max_usd_per_day,
            "spent_today_usd": j.spent_usd if j.spent_day == datetime.utcnow().strftime("%Y-%m-%d") else 0.0,
            "last_run_at": j.last_run_at.isoformat() + "Z" if j.last_run_at else None, "last_result": j.last_result}


def check_job(db: Session, tid: int, body: Dict[str, Any]) -> Dict[str, Any]:
    from grc.modules.ai_evaluations.service import all_scorers
    from grc.modules.ai_models.service import get as get_connection
    name = str(body.get("name") or "").strip()[:120]
    if not name:
        raise Invalid("Name the job.")
    if get_connection(db, tid, body.get("judge_connection_id")) is None:
        raise Invalid("Choose one of your AI model connections as the judge.")
    model = str(body.get("judge_model") or "").strip()[:200]
    if not model:
        raise Invalid("Enter the judge model.")
    known = {s["key"] for s in all_scorers(db, tid)}
    scorers = [k for k in body.get("scorers") or [] if k in known][:12]
    if not scorers:
        raise Invalid("Choose at least one scorer.")
    sample, turns, usd = body.get("sample_pct", 100), body.get("max_turns_per_run", 20), body.get("max_usd_per_day", 1.0)
    if not (isinstance(sample, int) and 1 <= sample <= 100):
        raise Invalid("Sample 1 to 100 % of new turns.")
    if not (isinstance(turns, int) and 1 <= turns <= MAX_JOB_TURNS):
        raise Invalid(f"Score 1 to {MAX_JOB_TURNS} turns per run.")
    cap = tenant_cap(db, tid)
    if not (isinstance(usd, (int, float)) and not isinstance(usd, bool) and 0 < usd <= cap):
        raise Invalid(f"The daily cap is more than $0 and at most ${cap:,.2f} (the AI evaluations cost limit).")
    from grc.modules.ai_models import pricing
    conn = get_connection(db, tid, body.get("judge_connection_id"))
    if pricing.price(getattr(conn, "provider", None) or "", model, pricing.tenant_overrides(db, tid)) is None:
        raise Invalid(f"{model} has no known price, so the job's spend cannot be capped: set its price in "
                      f"Administration > AI model connections first.")
    return {"name": name, "enabled": body.get("enabled") is not False, "source_id": body.get("source_id") or None,
            "judge_connection_id": body["judge_connection_id"], "judge_model": model, "scorers": scorers,
            "sample_pct": sample, "max_turns_per_run": turns, "max_usd_per_day": float(usd)}


def tenant_cap(db: Session, tid: int) -> float:
    """F17's tenant cost limit (max_experiment_usd): one job's daily cap, and all jobs' spend per day."""
    from grc.modules.ai_evaluations.service import eval_settings
    return float(eval_settings(db, tid)["max_experiment_usd"])


def tenant_spent_today(db: Session, tid: int) -> float:
    J = AiObsEvalJob
    return float(db.query(func.coalesce(func.sum(J.spent_usd), 0.0))
                 .filter(J.tenant_id == tid, J.spent_day == datetime.utcnow().strftime("%Y-%m-%d")).scalar() or 0.0)


def claim(db: Session, job: AiObsEvalJob) -> Optional[datetime]:
    """Take the job's run lease (atomic: one run per job across workers). Commits. Returns the lease's expiry, which
    is also its token (renew and release only while running_until still holds it), or None when another run has it."""
    J, now = AiObsEvalJob, datetime.utcnow()
    until = now + LEASE
    n = (db.query(J).filter(J.id == job.id, or_(J.running_until.is_(None), J.running_until < now))
         .update({"running_until": until}, synchronize_session=False))
    db.commit()
    db.refresh(job)
    return until if n == 1 else None


def _swap_lease(db: Session, job: AiObsEvalJob, mine: datetime, new: Optional[datetime]) -> bool:
    """Renew (new) or release (None) the lease only if it is still ours; False when another run took it over."""
    J = AiObsEvalJob
    return db.query(J).filter(J.id == job.id, J.running_until == mine).update(
        {"running_until": new}, synchronize_session=False) == 1


def _candidates(db: Session, tid: int, job: AiObsEvalJob) -> List[AiObsTurn]:
    T = AiObsTurn
    q = db.query(T).filter(T.tenant_id == tid, T.id > (job.last_turn_id or 0), T.has_content.is_(True))
    if job.source_id:
        q = q.filter(T.source_id == job.source_id)
    out = []
    for t in q.order_by(T.id).limit(job.max_turns_per_run * 20).all():
        if (t.id * 37) % 100 < job.sample_pct:          # deterministic sample by turn id
            out.append(t)
        if len(out) >= job.max_turns_per_run:
            break
    return out


def run_job(db: Session, tid: int, job: AiObsEvalJob) -> Dict[str, Any]:
    """Score the job's next new turns under its lease. Commits after every turn. Returns the run's result."""
    mine = claim(db, job)
    if mine is None:
        return {"stopped": "Another run of this job is in progress."}
    lease = [mine]                                    # the current token: each renewal replaces it
    try:
        return _run(db, tid, job, lease)
    finally:
        db.rollback()                                 # a failed run must still give the lease back, if still its own
        if lease[0] is not None:
            _swap_lease(db, job, lease[0], None)
            db.commit()


def _run(db: Session, tid: int, job: AiObsEvalJob, lease: List[Optional[datetime]]) -> Dict[str, Any]:
    from grc.modules.ai_evaluations import metrics, runner, service as ev
    from grc.modules.ai_models import pricing
    from grc.modules.ai_models.service import get as get_connection
    today = datetime.utcnow().strftime("%Y-%m-%d")
    cap = tenant_cap(db, tid)
    if job.spent_day != today:
        job.spent_day, job.spent_usd = today, 0.0
    result = {"scored": 0, "passed": 0, "failed": 0, "skipped": 0, "errors": 0, "cost_usd": 0.0, "stopped": None}
    conn = get_connection(db, tid, job.judge_connection_id)
    if conn is None:
        result["stopped"] = "The judge's model connection no longer exists."
    elif job.spent_usd >= min(job.max_usd_per_day, cap):
        result["stopped"] = "Today's cost cap is reached."
    elif tenant_spent_today(db, tid) >= cap:
        result["stopped"] = "Today's cost cap for all evaluation jobs is reached."
    specs = [s for s in ev.all_scorers(db, tid) if s["key"] in set(job.scorers or [])]
    turns = _candidates(db, tid, job) if result["stopped"] is None else []
    overrides = pricing.tenant_overrides(db, tid)
    for t in turns:
        text = turn_text(db, t)
        job.last_turn_id = t.id
        if not text["input"] or not text["output"]:
            result["skipped"] += 1
            db.commit()
            continue
        meter = runner._Meter(conn, job.judge_model, overrides)
        judge = runner.make_judge(conn, job.judge_model, meter)
        case = {"input": text["input"], "output": text["output"], "expected_output": None, "context": [], "system": None}
        scored = {}
        for spec in specs:
            if spec["kind"] == "criteria" and not spec.get("steps"):
                try:
                    spec["steps"] = metrics.geval_steps(spec, judge)
                except metrics.JudgeError as e:
                    scored[spec["key"]] = {"status": "error", "error": str(e)}
                    continue
            scored[spec["key"]] = metrics.score(spec, case, judge)
        verdicts = [m["passed"] for m in scored.values() if m.get("status") == "scored"]
        passed = all(verdicts) if verdicts else None
        t.evaluation = {"job_id": job.id, "at": datetime.utcnow().isoformat() + "Z", "judge_model": job.judge_model,
                        "metrics": {k: {x: m.get(x) for x in ("status", "score", "passed", "reason", "error")}
                                    for k, m in scored.items()}, "passed": passed}
        result["scored"] += 1
        result["passed" if passed else "failed" if passed is False else "errors"] += 1
        cost = meter.usd or 0.0
        result["cost_usd"] = round(result["cost_usd"] + cost, 6)
        job.spent_usd = round((job.spent_usd or 0.0) + cost, 6)
        until = datetime.utcnow() + LEASE
        lease[0] = until if _swap_lease(db, job, lease[0], until) else None
        db.commit()
        if lease[0] is None:
            result["stopped"] = "The run took longer than its lease and another run took the job over."
            break
        if meter.usd is None and meter.tin:
            result["stopped"] = "The judge model has no price, so its spend cannot be capped: set its price first."
            break
        if job.spent_usd >= min(job.max_usd_per_day, cap):
            result["stopped"] = "Today's cost cap is reached."
            break
        if tenant_spent_today(db, tid) >= cap:
            result["stopped"] = "Today's cost cap for all evaluation jobs is reached."
            break
    job.last_run_at, job.last_result = datetime.utcnow(), result
    db.commit()
    return result
