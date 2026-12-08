"""Beat task for the AI gateway: request-log and captured prompt/reply retention, for the customer gateway
(grc/ai_gateway/customer) and for CAIVA's own AI calls (grc/ai_gateway/capture.py)."""
from celery import shared_task

from .connectors import _tenant_loop


@shared_task(name="ai_gateway.purge_all")
def ai_gateway_purge_all() -> dict:
    """Daily: delete captured prompts and replies past each tenant's payload retention (default 30 days) and
    request-log rows (customer gateway and CAIVA's own calls) past its log retention (default 90 days)."""
    from ..ai_gateway.capture import purge as purge_own
    from ..ai_gateway.customer.stats import purge
    return {"gateway": _tenant_loop(purge, "AI gateway request-log purge"),
            "own_calls": _tenant_loop(purge_own, "AI call capture purge")}
