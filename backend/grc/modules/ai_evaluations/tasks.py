"""Celery task for LLM evaluation experiments (runner.run does the work; this only re-enqueues).

No automatic retry: the runner records a failure on the experiment itself, and a redelivered message (worker lost,
acks_late) continues from the last committed prompt.
"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from grc.celery_app import celery_app
from grc.tasks.base import TenantTask

from . import runner

logger = logging.getLogger(__name__)

WAIT_SECONDS = 30      # poll for a free slot (tenant cap) this often


@celery_app.task(base=TenantTask, bind=True, name="grc.modules.ai_evaluations.tasks.run_experiment",
                 autoretry_for=(), max_retries=0)
def run_experiment(self, tenant_slug: str, experiment_id: int, db: Session = None) -> str:
    outcome = runner.run(db, tenant_slug, experiment_id)
    if outcome in (runner.WAIT, runner.CONTINUE):
        run_experiment.apply_async((tenant_slug, experiment_id),
                                   countdown=WAIT_SECONDS if outcome == runner.WAIT else 1)
    return outcome


def dispatch(tenant_slug: str, experiment_id: int) -> None:
    """Queue an experiment. Raises when the broker cannot be reached (the caller marks it failed)."""
    run_experiment.delay(tenant_slug, experiment_id)
