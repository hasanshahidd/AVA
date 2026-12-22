"""AI approval model (F7): approved / approved with conditions / rejected / unreviewed per catalogue key,
estate-wide or as a per-host override. `conditions` holds the conditions of an approval or the reason of a rejection
(both required). Lookup: host override -> estate-wide -> unreviewed.
A change is applied retroactively to every host carrying that key (items, risk, findings) and audit-logged."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.orm import Session

from .catalogue import entry
from .models import AiApproval

STATUSES = ("approved", "approved_with_conditions", "rejected", "unreviewed")
APPROVED = {"approved", "approved_with_conditions"}

ApprovalMap = Dict[Tuple[str, Optional[int]], AiApproval]


def approval_map(db: Session, tenant_id: int) -> ApprovalMap:
    """Every decision of the tenant keyed (catalogue_key, asset_id). Small table: read once per ingest."""
    return {(r.catalogue_key, r.asset_id): r for r in db.query(AiApproval).filter(AiApproval.tenant_id == tenant_id).all()}


def _view(row: Optional[AiApproval], scope: Optional[str]) -> Dict[str, Any]:
    if row is None:
        return {"status": "unreviewed", "scope": None, "conditions": None, "decided_by": None, "decided_at": None}
    return {"status": row.status, "scope": scope, "conditions": row.conditions, "decided_by": row.decided_by,
            "decided_at": row.decided_at.isoformat() if row.decided_at else None}


def approval_for(db: Session, tenant_id: int, key: str, asset_id: Optional[int], _map: Optional[ApprovalMap] = None) -> Dict[str, Any]:
    """The decision that applies to `key` on host `asset_id`. An explicit "unreviewed" row is no decision and falls through."""
    m = _map if _map is not None else approval_map(db, tenant_id)
    for k, scope in (((key, asset_id), "asset"), ((key, None), "estate")):
        if k[1] is None and scope == "asset":
            continue
        row = m.get(k)
        if row is not None and row.status != "unreviewed":
            return _view(row, scope)
    return _view(None, None)


def _host_id(db: Session, tenant_id: int, asset_id: Optional[int]) -> Optional[int]:
    """The host an override belongs to: the asset itself, or the host of a tracked AI child."""
    if asset_id is None:
        return None
    from grc.models import ITAsset
    a = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tenant_id).first()
    if a is None:
        raise ValueError("asset not found")
    pp = a.platform_properties if isinstance(a.platform_properties, dict) else {}
    if a.parent_asset_id and "ai_items" not in pp:
        return a.parent_asset_id
    return a.id


def set_approval(db: Session, tenant_id: int, user_id: Optional[int], catalogue_key: str, status: str,
                 conditions: Optional[str] = None, asset_id: Optional[int] = None,
                 block_on_pcs: Optional[bool] = None, block_mode: Optional[str] = None) -> Dict[str, Any]:
    """Record a decision, refresh every matching host (approval, scores, findings), audit-log it, commit.
    block_on_pcs: a rejection also blocks the tool on PCs when the tenant switch is on (pc_block.py); None keeps it.
    block_mode: "deny_run" (stop + keep stopped: also deny the program the right to run), "" back to the plain block,
    None keeps it. The router lets only holders of assets:software_enforcement:enforce set it."""
    key = (catalogue_key or "").strip().lower()
    if entry(key) is None:
        raise ValueError(f"unknown catalogue key {catalogue_key!r}")
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    conditions = (conditions or "").strip()[:4000] or None
    if status == "approved_with_conditions" and not conditions:
        raise ValueError("approved_with_conditions needs the conditions")
    if status == "rejected" and not conditions:
        raise ValueError("rejected needs the reason")
    if block_mode not in (None, "", "deny_run"):
        raise ValueError("block_mode must be deny_run or empty")
    host_id = _host_id(db, tenant_id, asset_id)
    now = datetime.utcnow()
    row = (db.query(AiApproval).filter(AiApproval.tenant_id == tenant_id, AiApproval.catalogue_key == key,
                                       AiApproval.asset_id.is_(None) if host_id is None else AiApproval.asset_id == host_id)
           .order_by(AiApproval.id).first())
    before = ({"status": row.status, "conditions": row.conditions, "block_on_pcs": row.block_on_pcs,
               "block_mode": row.block_mode} if row
              else {"status": "unreviewed", "conditions": None, "block_on_pcs": None, "block_mode": None})
    if row is None:
        row = AiApproval(tenant_id=tenant_id, catalogue_key=key, asset_id=host_id, created_at=now)
        db.add(row)
    row.status, row.conditions, row.decided_by, row.decided_at, row.updated_at = status, conditions, user_id, now, now
    if block_on_pcs is not None:
        row.block_on_pcs = bool(block_on_pcs)
    if block_mode is not None:
        row.block_mode = block_mode or None
    if status != "rejected":
        row.block_mode = None   # "allow again": approving drops the stronger block too
    db.flush()
    from .service import refresh_hosts, sync_ai_findings
    hosts = refresh_hosts(db, tenant_id, key, host_id=host_id, user_id=user_id)
    refreshed = len(hosts)
    from grc.rich_audit import write_rich_audit_log
    scope = f"host #{host_id}" if host_id else "estate-wide"
    write_rich_audit_log(db=db, tenant_id=tenant_id, user_id=user_id, action="ai_inventory.approval_set",
                         resource_type="ai_approval", resource_id=row.id, resource_name=entry(key)["name"],
                         summary=f"AI approval for {entry(key)['name']} ({scope}): {before['status']} -> {status}",
                         before=before, after={"status": status, "conditions": conditions,
                                               "block_on_pcs": row.block_on_pcs, "block_mode": row.block_mode},
                         snapshot={"catalogue_key": key, "asset_id": host_id, "hosts_refreshed": refreshed})
    db.commit()
    out = {"id": row.id, "catalogue_key": key, "asset_id": host_id, **_view(row, "asset" if host_id else "estate"),
           "hosts_refreshed": refreshed, "block_on_pcs": row.block_on_pcs is not False, "block_mode": row.block_mode}
    # Findings after the decision is committed; a failure here leaves the decision in place and the next
    # ingest of that host re-syncs its findings.
    for host in hosts:
        try:
            sync_ai_findings(db, host)
        except Exception:
            db.rollback()
            logging.getLogger(__name__).warning("AI findings sync failed for asset %s (non-fatal)", host.id,
                                                exc_info=True)
    try:
        from .saas_usage import identity_findings_for_key
        identity_findings_for_key(db, tenant_id, key)
    except Exception:
        db.rollback()
        logging.getLogger(__name__).warning("AI identity findings sync failed for %s (non-fatal)", key, exc_info=True)
    return out
