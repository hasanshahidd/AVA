"""Beat task for the customer AI gateway (grc/ai_gateway/customer): request-log retention."""
from celery import shared_task

from .connectors import _tenant_loop


@shared_task(name="ai_gateway.purge_all")
def ai_gateway_purge_all() -> dict:
    """Daily: delete request-log rows past each tenant's retention (default 90 days) and drop redacted samples
    older than 30 days."""
    from ..ai_gateway.customer.stats import purge
    return _tenant_loop(purge, "AI gateway request-log purge")
