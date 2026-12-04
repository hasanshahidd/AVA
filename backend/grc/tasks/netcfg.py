"""Network config backup: daily pull of every network device's running config (grc/modules/netcfg)."""
from celery import shared_task

from .connectors import _tenant_loop


@shared_task(name="netcfg.backup_all")
def netcfg_backup_all() -> dict:
    from ..modules.netcfg.service import backup_tenant
    return _tenant_loop(backup_tenant, "network config backup")
