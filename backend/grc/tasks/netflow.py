"""Beat tasks for traffic analysis and business-service SLAs (grc/modules/netflow, grc/modules/netsvc)."""
import logging

from celery import shared_task

from .connectors import _tenant_loop

logger = logging.getLogger(__name__)


def ai_daily(db, tid: int) -> dict:
    """AI Discovery's daily network / identity step (plan §8.12): flow AI services onto devices, AI app grants
    from identity connectors, then the 30-day SaaS-usage retention. Each step is isolated: one failing never
    skips the others."""
    from ..modules.ai_inventory.saas_usage import purge, sync_identity_grants
    from ..modules.netflow.ai_sync import sync_ai_items
    out = {}
    for name, step in (("netflow", sync_ai_items), ("identity", sync_identity_grants), ("saas_purge", purge)):
        try:
            out[name] = step(db, tid)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("AI daily step %s failed for tenant %s", name, tid)
            out[name] = "failed"
    return out


@shared_task(name="netflow.purge_all")
def netflow_purge_all() -> dict:
    """Daily: drop flow buckets past the retention setting and destinations not seen for 90 days, then the AI
    Discovery network / identity step (after the purge, so it reads only live destinations)."""
    from ..modules.netflow.store import purge
    return {"purge": _tenant_loop(purge, "flow purge"), "ai": _tenant_loop(ai_daily, "AI network / identity sync")}


@shared_task(name="netmon.rollup_all")
def netmon_rollup_all() -> dict:
    """Every 15 min: hourly / daily rollups of interface samples and flow buckets, and each tier's retention."""
    from ..modules.netmon.rollup import run
    return _tenant_loop(run, "network rollup")


@shared_task(name="netsvc.sla_all")
def netsvc_sla_all() -> dict:
    """Every 15 min: business-service availability vs SLA target -> raise / clear the SLA alarm."""
    from ..modules.netsvc.sla import evaluate
    return _tenant_loop(evaluate, "service SLA check")
