"""Beat task: every hour, read the provider usage report of each watched account (usage.pull_all)."""
from __future__ import annotations

from celery import shared_task


@shared_task(name="ai_keys.pull_usage_all")
def pull_usage_all() -> dict:
    from grc.tasks.connectors import _tenant_loop
    from .usage import pull_all
    return _tenant_loop(pull_all, "AI key provider usage pull")
