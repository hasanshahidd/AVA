"""Beat tasks for traffic analysis and business-service SLAs (grc/modules/netflow, grc/modules/netsvc)."""
from celery import shared_task

from .connectors import _tenant_loop


@shared_task(name="netflow.purge_all")
def netflow_purge_all() -> dict:
    """Daily: drop flow buckets past the retention setting and destinations not seen for 90 days."""
    from ..modules.netflow.store import purge
    return _tenant_loop(purge, "flow purge")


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
