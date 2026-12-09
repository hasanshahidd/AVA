"""Annotate and online evaluation (plan §8.27 O6), on top of F17 (grc/modules/ai_evaluations).

- Review queues: named queues; a turn is in one queue at a time, queued, then reviewed by filling the queue's score
  configs (the built-in label good | bad | unsure and 0-10 score, or F17 scorers as numeric / boolean / category) and a
  note. A queue may name a dataset that reviewed turns are added to, and Discovery kinds the hourly job feeds into it.
  The single queue before named queues became "General" (label + score), created on first use with its turns.
- "Add to dataset": the turn's captured prompt (input) and reply (expected output) become a new version of an F17
  dataset (or a new dataset). Needs captured text: with capture off there is nothing to copy.
- Eval jobs: score new turns that have captured text with F17 scorers and an F17 judge (same metric code, same judge
  path through the AI guardrails). Caps: per job turns per run, a sample share and USD per day (at most F17's
  tenant max_experiment_usd); per tenant all jobs together spend at most max_experiment_usd a day. A judge model
  without a known price is refused (its spend cannot be capped), and stopped after one turn should its price go.
  One run per job at a time: a run takes the job's lease (running_until, renewed each turn). "Evaluate session"
  scores one session's turns on demand on the same path, lease and caps (it does not move the job's cursor).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import AiObsEvalJob, AiObsPayload, AiObsReviewQueue, AiObsTurn

logger = logging.getLogger(__name__)

LABELS = ("good", "bad", "unsure")
MAX_JOB_TURNS = 200
LEASE = timedelta(minutes=5)
CATEGORY = "Observed"
GENERAL = "General"
# the review form's own score configs (the General queue's defaults); F17 scorers are the others
REVIEW_CONFIGS = {
    "label": {"key": "label", "name": "Label", "score_type": "category", "categories": list(LABELS), "healthy": ["good"]},
    "score": {"key": "score", "name": "Score (0-10)", "score_type": "numeric", "min": 0, "max": 10},
}
FEED_KINDS = ("error", "slow", "expensive", "rule", "evaluation")     # stats.discovery reason kinds
MAX_FEED = 200                     # turns one queue takes per hourly feed
MAX_CONFIGS = 12


class Invalid(ValueError):
    pass


def turn_text(db: Session, turn: AiObsTurn) -> Dict[str, str]:
    rows = (db.query(AiObsPayload.role, AiObsPayload.text).filter(AiObsPayload.turn_id == turn.id)
            .order_by(AiObsPayload.id).all())
    prompts = [t for r, t in rows if r == "prompt"]
    replies = [t for r, t in rows if r == "reply"]
    return {"input": "\n\n".join(prompts[-1:]) if prompts else "", "output": replies[-1] if replies else ""}


def _now() -> str:
    return datetime.utcnow().isoformat() + "Z"


def review(turn: AiObsTurn, action: str, who: str, label: Optional[str] = None, score: Optional[float] = None,
           note: Optional[str] = None, queue: Optional[AiObsReviewQueue] = None, scores: Optional[Dict[str, Any]] = None,
           configs: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """queue (into `queue`), done (fill `configs`, the queue's score configs; label and score are two of them; returns
    the values) or clear."""
    if action == "queue":
        turn.review_status = "queued"
        turn.queue_id = queue.id if queue is not None else turn.queue_id
        kept = {k: v for k, v in (turn.review or {}).items() if not k.startswith("removed_")}
        turn.review = {**kept, "queued_by": who, "queued_at": _now()}
    elif action == "done":
        given = {**(scores or {}), **({"label": label} if label is not None else {}),
                 **({"score": score} if score is not None else {})}
        values = check_values(configs if configs is not None else list(REVIEW_CONFIGS.values()), given)
        rest = {k: v for k, v in values.items() if k not in REVIEW_CONFIGS}
        turn.review_status = "reviewed"
        turn.review = {"label": values.get("label"), "score": values.get("score"), "scores": rest or None,
                       "note": (note or "").strip()[:1000] or None, "by": who, "at": _now()}
        return values
    elif action == "clear":
        # a marker with no label: the hourly auto-feed never queues again a turn someone took out of review
        turn.review_status, turn.queue_id, turn.review = None, None, {"removed_by": who, "removed_at": _now()}
    else:
        raise Invalid("Unknown review action.")
    return {}


def check_values(configs: List[Dict[str, Any]], given: Dict[str, Any]) -> Dict[str, Any]:
    """The reviewer's value for each score config, checked by its type. Every config is required except the 0-10
    review score (optional, as it always was)."""
    out: Dict[str, Any] = {}
    for c in configs:
        v, name, kind = given.get(c["key"]), c["name"], c.get("score_type") or "numeric"
        if v is None:
            if c["key"] != "score":
                raise Invalid(f"Fill in {name}.")
            continue
        if kind == "boolean" and not isinstance(v, bool):
            raise Invalid(f"{name} is pass or fail.")
        if kind == "category" and v not in c.get("categories", []):
            raise Invalid(f"{name} is one of: {', '.join(c.get('categories', []))}.")
        if kind == "numeric" and (isinstance(v, bool) or not isinstance(v, (int, float))
                                  or not c.get("min", 0) <= v <= c.get("max", 1)):
            raise Invalid(f"{name} is {c.get('min', 0)} to {c.get('max', 1)}.")
        out[c["key"]] = v
    return out


def healthy(configs: List[Dict[str, Any]], values: Dict[str, Any]) -> bool:
    """Every filled config is healthy: a healthy label, a pass, a numeric scorer meeting its threshold (the 0-10
    review score has no threshold, so it never decides)."""
    from grc.modules.ai_evaluations.metrics import passes
    for c in configs:
        v, kind = values.get(c["key"]), c.get("score_type") or "numeric"
        if v is None or (kind == "numeric" and "threshold" not in c):
            continue
        if kind == "category" and v not in c.get("healthy", []):
            return False
        if kind == "boolean" and v is not True:
            return False
        if kind == "numeric" and not passes(c.get("direction", "higher"), v, float(c["threshold"])):
            return False
    return True


# ─── review queues ───────────────────────────────────────────────────────────

def score_configs(db: Session, tid: int) -> Dict[str, Dict[str, Any]]:
    """Every score config a queue can bind: the review label and score, then every F17 scorer (0-1 when numeric)."""
    from grc.modules.ai_evaluations.service import all_scorers
    out = {k: dict(v) for k, v in REVIEW_CONFIGS.items()}
    for s in all_scorers(db, tid):
        out[s["key"]] = {"key": s["key"], "name": s["name"], "score_type": s.get("score_type") or "numeric",
                         "categories": list(s.get("categories") or []), "healthy": list(s.get("healthy") or []),
                         "min": 0, "max": 1, "threshold": s["threshold"], "direction": s["direction"]}
    return out


def queue_configs(db: Session, tid: int, q: AiObsReviewQueue) -> List[Dict[str, Any]]:
    known = score_configs(db, tid)
    return [known[k] for k in q.score_configs or [] if k in known]


def general_queue(db: Session, tid: int) -> AiObsReviewQueue:
    """The General queue, created on first use: the turns of the single queue before named queues move into it."""
    Q, T = AiObsReviewQueue, AiObsTurn
    q = db.query(Q).filter(Q.tenant_id == tid, Q.name == GENERAL).first()
    if q is not None:
        return q
    q = Q(tenant_id=tid, name=GENERAL, score_configs=list(REVIEW_CONFIGS))
    try:
        with db.begin_nested():
            db.add(q)
    except IntegrityError:                                # another request created it first
        return db.query(Q).filter(Q.tenant_id == tid, Q.name == GENERAL).one()
    db.query(T).filter(T.tenant_id == tid, T.review_status.isnot(None), T.queue_id.is_(None)) \
        .update({"queue_id": q.id}, synchronize_session=False)
    return q


def get_queue(db: Session, tid: int, queue_id: Optional[int]) -> Optional[AiObsReviewQueue]:
    """The queue (None when it is not this tenant's); no id = General."""
    if not queue_id:
        return general_queue(db, tid)
    return db.query(AiObsReviewQueue).filter(AiObsReviewQueue.tenant_id == tid, AiObsReviewQueue.id == queue_id).first()


def queue_view(q: AiObsReviewQueue, counts: Optional[Dict[Any, int]] = None) -> Dict[str, Any]:
    counts = counts or {}
    return {"id": q.id, "name": q.name, "general": q.name == GENERAL, "score_configs": list(q.score_configs or []),
            "dataset_id": q.dataset_id, "auto_feed": list(q.auto_feed or []),
            "queued": counts.get((q.id, "queued"), 0), "reviewed": counts.get((q.id, "reviewed"), 0)}


def check_queue(db: Session, tid: int, body: Dict[str, Any], row: Optional[AiObsReviewQueue] = None) -> Dict[str, Any]:
    from grc.modules.ai_evaluations import service as ev
    name = GENERAL if row is not None and row.name == GENERAL else str(body.get("name") or "").strip()[:120]
    if not name:
        raise Invalid("Name the queue.")
    Q = AiObsReviewQueue
    clash = db.query(Q.id).filter(Q.tenant_id == tid, func.lower(Q.name) == name.lower())
    if (clash.filter(Q.id != row.id) if row is not None else clash).first() is not None:
        raise Invalid("Another queue has this name.")
    known = score_configs(db, tid)
    picked = list(dict.fromkeys(k for k in body.get("score_configs") or [] if k in known))
    if not picked:
        raise Invalid("Choose at least one score the reviewer fills in.")
    if len(picked) > MAX_CONFIGS:
        raise Invalid(f"At most {MAX_CONFIGS} scores per queue.")
    ds_id = body.get("dataset_id") or None
    if ds_id is not None:
        ds = ev.get_dataset(db, tid, ds_id) if isinstance(ds_id, int) and not isinstance(ds_id, bool) else None
        if ds is None or ds.builtin:
            raise Invalid("Choose one of your own datasets (the built-in one cannot be changed).")
    feed = body.get("auto_feed") or []
    if not isinstance(feed, list) or any(k not in FEED_KINDS for k in feed):
        raise Invalid("Auto-feed takes Discovery's kinds: errors, slow, expensive, rule hits, failed evaluation.")
    return {"name": name, "score_configs": picked, "dataset_id": ds_id, "auto_feed": list(dict.fromkeys(feed)) or None}


def queue_session(db: Session, tid: int, session_id: int, queue: AiObsReviewQueue, who: str) -> Dict[str, int]:
    """Queue every turn of a session that is not in review already (queued or reviewed, in any queue)."""
    T = AiObsTurn
    turns = db.query(T).filter(T.tenant_id == tid, T.session_id == session_id).order_by(T.id).all()
    fresh = [t for t in turns if not t.review_status]
    for t in fresh:
        review(t, "queue", who, queue=queue)
    return {"queued": len(fresh), "skipped": len(turns) - len(fresh)}


def auto_feed(db: Session, tid: int) -> Dict[int, int]:
    """Hourly: queue the last day's Discovery turns of each auto-feed queue's kinds (the first queue by id wins a
    turn). Turns in review already, or taken out of review by someone, are skipped. Commits."""
    from .stats import discovery
    queues = [q for q in db.query(AiObsReviewQueue).filter(AiObsReviewQueue.tenant_id == tid)
              .order_by(AiObsReviewQueue.id).all() if q.auto_feed]
    if not queues:
        return {}
    rows = discovery(db, tid, "24h", limit=MAX_FEED * 5)["rows"]
    ids = [r["id"] for r in rows]
    turns = {t.id: t for t in db.query(AiObsTurn).filter(AiObsTurn.tenant_id == tid, AiObsTurn.id.in_(ids or [-1]))}
    out: Dict[int, int] = {}
    for q in queues:
        n = 0
        for r in rows:
            t = turns.get(r["id"])
            if n >= MAX_FEED or t is None or t.review_status or (t.review or {}).get("removed_at"):
                continue
            if {x["kind"] for x in r["reasons"]} & set(q.auto_feed):
                review(t, "queue", f"auto-feed ({q.name})", queue=q)
                n += 1
        out[q.id] = n
    db.commit()
    return out


def add_to_dataset(db: Session, tid: int, turn: AiObsTurn, user_id: Optional[int], dataset_id: Optional[int],
                   new_name: Optional[str], with_expected: bool = True) -> Dict[str, Any]:
    """with_expected False: the prompt only (a turn reviewed as unhealthy: its reply is no expected answer)."""
    from grc.modules.ai_evaluations import service as ev
    text = turn_text(db, turn)
    if not text["input"]:
        raise Invalid("This turn has no captured prompt. Turn on text capture in AI Observability settings to build "
                      "datasets from live traffic.")
    item = {"id": f"turn-{turn.id}", "category": CATEGORY, "input": text["input"][:ev.MAX_TEXT],
            "expected_output": (text["output"][:ev.MAX_TEXT] or None) if with_expected else None, "context": []}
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


def evaluate_session(db: Session, tid: int, job: AiObsEvalJob, session_id: int, scorer: Optional[str] = None
                     ) -> Dict[str, Any]:
    """Score one session's turns that have captured text now (the job's scorers, or one picked scorer) under the
    job's lease, judge and caps: at most max_turns_per_run turns. Commits after every turn."""
    mine = claim(db, job)
    if mine is None:
        return {"stopped": "Another run of this job is in progress."}
    lease = [mine]
    try:
        T = AiObsTurn
        turns = (db.query(T).filter(T.tenant_id == tid, T.session_id == session_id, T.has_content.is_(True))
                 .order_by(T.id).limit(job.max_turns_per_run).all())
        return _run(db, tid, job, lease, turns, scorer)
    finally:
        db.rollback()
        if lease[0] is not None:
            _swap_lease(db, job, lease[0], None)
            db.commit()


def can_spend(db: Session, tid: int, job: AiObsEvalJob) -> Optional[str]:
    """Why the job cannot spend today (its own cap or the tenant's), else None."""
    cap = tenant_cap(db, tid)
    spent = job.spent_usd if job.spent_day == datetime.utcnow().strftime("%Y-%m-%d") else 0.0
    if spent >= min(job.max_usd_per_day, cap):
        return "Today's cost cap of this job is reached."
    if tenant_spent_today(db, tid) >= cap:
        return "Today's cost cap for all evaluation jobs is reached."
    return None


def _run(db: Session, tid: int, job: AiObsEvalJob, lease: List[Optional[datetime]],
         turns: Optional[List[AiObsTurn]] = None, scorer: Optional[str] = None) -> Dict[str, Any]:
    """turns None: the scheduled run (new turns after the job's cursor); else exactly these turns (on demand)."""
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
    scheduled = turns is None
    keys = {scorer} if scorer else set(job.scorers or [])
    specs = [s for s in ev.all_scorers(db, tid) if s["key"] in keys]
    turns = (_candidates(db, tid, job) if scheduled else turns) if result["stopped"] is None else []
    overrides = pricing.tenant_overrides(db, tid)
    for t in turns:
        text = turn_text(db, t)
        if scheduled:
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
        slim = {k: {x: m.get(x) for x in ("status", "score", "passed", "reason", "error", "label")}
                for k, m in scored.items()}
        if not scheduled and t.evaluation and t.evaluation.get("job_id") == job.id:
            slim = {**(t.evaluation.get("metrics") or {}), **slim}   # one picked scorer keeps the job's other scores
        verdicts = [m["passed"] for m in slim.values() if m.get("status") == "scored"]
        passed = all(verdicts) if verdicts else None
        t.evaluation = {"job_id": job.id, "at": datetime.utcnow().isoformat() + "Z", "judge_model": job.judge_model,
                        "metrics": slim, "passed": passed}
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
    if scheduled:
        job.last_run_at, job.last_result = datetime.utcnow(), result
    db.commit()
    return result
