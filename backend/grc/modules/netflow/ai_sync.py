"""Daily: cloud AI services seen in the flow data become AI items on the internal devices that used them
(F13, plan §8.12), through the one AI ingest entry (source "netflow").

Each run is a full "netflow" collection of the last WINDOW_HOURS for every device that has flow AI traffic or
carried a netflow item before (so a service a device stopped using is counted missing and, after the ingest's
MISSES_TO_DROP runs, removed). A run with no flow data at all, or no resolvable AI address, is not a collection
and changes nothing. Items are "likely" unless a proxy log confirmed that device -> service ("confirmed").
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from .ai_dest import Resolver, ai_traffic, resolve_map

logger = logging.getLogger(__name__)

WINDOW_HOURS = 24


def _host_of(db: Session, tenant_id: int, asset_id: int):
    """The inventory host behind an address: a tracked child (which shares its host's address) maps to its host."""
    from grc.models import ITAsset
    a = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tenant_id).first()
    if a is not None and a.parent_asset_id:
        return db.query(ITAsset).filter(ITAsset.id == a.parent_asset_id, ITAsset.tenant_id == tenant_id).first() or a
    return a


def sync_ai_items(db: Session, tenant_id: int, *, resolver: Optional[Resolver] = None,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """Ingest the window's AI traffic per internal device, commit, then sync AI findings (a rejected service
    raises a "netflow:ai" finding). Honours the tenant's ai_discovery_enabled switch. Returns counts."""
    from grc.models import NetFlowSeen
    from grc.modules.ai_inventory.saas_usage import proxy_confirmed
    from grc.modules.ai_inventory.service import ai_discovery_enabled, hosts_with_ai, ingest_ai_items, sync_after_commit
    if not ai_discovery_enabled(db, tenant_id):
        return {"skipped": "ai_discovery_disabled"}
    now = now or datetime.utcnow()
    since = now - timedelta(hours=WINDOW_HOURS)
    if db.query(NetFlowSeen.id).filter(NetFlowSeen.tenant_id == tenant_id, NetFlowSeen.last_seen >= since).first() is None:
        return {"skipped": "no_flow_data"}
    amap = resolve_map(resolver)
    if not amap:
        return {"skipped": "ai_domains_unresolved"}
    confirmed = proxy_confirmed(db, tenant_id, since.date())
    per_host: Dict[int, Dict[str, Dict[str, Any]]] = {}
    hosts: Dict[int, Any] = {}
    for r in ai_traffic(db, [tenant_id], WINDOW_HOURS, now=now, amap=amap):
        host = _host_of(db, tenant_id, r["asset"]["id"]) if r["asset"] else None
        if host is None:
            continue   # an address that is not in the inventory has no host to carry the item
        hosts[host.id] = host
        it = per_host.setdefault(host.id, {}).get(r["key"])
        if it is None:
            it = per_host[host.id][r["key"]] = {"key": r["key"], "bytes": 0, "last_seen": r["last_seen"],
                                                "confidence": "likely"}
        it["bytes"] += r["bytes"]
        it["last_seen"] = max(it["last_seen"], r["last_seen"])
        if (host.id, r["key"]) in confirmed:
            it["confidence"] = "confirmed"
    for h in hosts_with_ai(db, tenant_id):
        if any("netflow" in (i.get("sources") or {}) for i in h.platform_properties.get("ai_items") or []):
            hosts.setdefault(h.id, h)
    out = {"hosts": 0, "items": sum(len(v) for v in per_host.values()), "failed": 0}
    for hid, host in hosts.items():
        try:
            with db.begin_nested():
                ingest_ai_items(db, host, [{**i, "last_seen": i["last_seen"].rstrip("Z")} for i in per_host.get(hid, {}).values()],
                                "netflow", now=now)
            out["hosts"] += 1
        except Exception:  # noqa: BLE001 - one device never stops the rest
            out["failed"] += 1
            logger.warning("netflow AI sync failed for asset %s", hid, exc_info=True)
    db.commit()
    sync_after_commit(db, hosts.values())
    return out
