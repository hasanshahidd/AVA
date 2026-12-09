"""Beat tasks of AI Observability: the daily retention purge, the hourly online evaluation jobs and the hourly
findings sweep (hits stored without a finding whose host is linked now)."""
from __future__ import annotations

import logging

from celery import shared_task
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@shared_task(name="ai_observability.purge_all")
def purge_all() -> dict:
    from grc.tasks.connectors import _tenant_loop
    from .retention import purge
    return _tenant_loop(purge, "AI observability purge")


def run_jobs(db: Session, tid: int) -> dict:
    """Every enabled eval job of a tenant, one after the other; one job's failure never stops the others. Then the
    review queues' auto-feed (after the jobs, so turns that just failed their evaluation are fed this hour)."""
    from .evals import auto_feed, run_job
    from .models import AiObsEvalJob
    out = {}
    for job in db.query(AiObsEvalJob).filter(AiObsEvalJob.tenant_id == tid, AiObsEvalJob.enabled.is_(True)).all():
        try:
            out[job.id] = run_job(db, tid, job)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("AI observability: eval job %s failed", job.id)
    try:
        out["auto_feed"] = auto_feed(db, tid)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("AI observability: review queue auto-feed failed")
    return out


@shared_task(name="ai_observability.evals_all")
def evals_all() -> dict:
    from grc.tasks.connectors import _tenant_loop
    return _tenant_loop(run_jobs, "AI observability eval jobs")


@shared_task(name="ai_observability.sweep_findings")
def sweep_findings() -> dict:
    from grc.tasks.connectors import _tenant_loop
    from .rules import sweep
    return _tenant_loop(sweep, "AI observability findings sweep")


@shared_task(name="ai_observability.run_job")
def run_one(tenant_slug: str, tenant_id: int, job_id: int) -> dict:
    from grc.db import open_tenant_session
    from .evals import run_job
    from .models import AiObsEvalJob
    db = open_tenant_session(tenant_slug)
    try:
        job = db.query(AiObsEvalJob).filter(AiObsEvalJob.tenant_id == tenant_id, AiObsEvalJob.id == job_id).first()
        return run_job(db, tenant_id, job) if job is not None else {"stopped": "job not found"}
    finally:
        db.close()


@shared_task(name="ai_observability.evaluate_session")
def evaluate_session(tenant_slug: str, tenant_id: int, job_id: int, session_id: int, scorer: str | None = None) -> dict:
    from grc.db import open_tenant_session
    from .evals import evaluate_session as run
    from .models import AiObsEvalJob
    db = open_tenant_session(tenant_slug)
    try:
        job = db.query(AiObsEvalJob).filter(AiObsEvalJob.tenant_id == tenant_id, AiObsEvalJob.id == job_id).first()
        return run(db, tenant_id, job, session_id, scorer) if job is not None else {"stopped": "job not found"}
    finally:
        db.close()
