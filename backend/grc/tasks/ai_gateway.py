"""Beat task for the customer AI gateway (grc/ai_gateway/customer): request-log and captured prompt/reply retention."""
from celery import shared_task

from .connectors import _tenant_loop


@shared_task(name="ai_gateway.purge_all")
def ai_gateway_purge_all() -> dict:
    """Daily: delete captured prompts and replies past each tenant's payload retention (default 30 days) and
    request-log rows past its log retention (default 90 days)."""
    from ..ai_gateway.customer.stats import purge
    return _tenant_loop(purge, "AI gateway request-log purge")
