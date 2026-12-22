"""Reject / allow a software item, and the standing "keep stopped" list each agent (1.5.4+) applies.

An AI tool's decision stays the AI approval (grc_ai_approvals, ai_inventory/approval.py) and its standing block stays
pc_block.py's "ai_block" list (unchanged for agents 1.5.0-1.5.3). Any other software item's decision is a
SoftwareDecision row: for the whole organization, or one PC's exception. "keep_stopped" puts it on that PC's "sw_block"
list: each entry carries the PC's own recorded install folders, signed, and the agent keeps exactly the programs in
those folders from running (stop + deny running + no network, re-applied every 5 minutes) until it is allowed again.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from . import signing, targets
from .models import SoftwareBlock, SoftwareDecision
from .protected import why_protected

STATUSES = ("rejected", "allowed")
BLOCK_STATES = ("blocked", "unblocked", "failed", "not_supported", "not_found", "needs_admin")
BLOCK_MIN = (1, 5, 4)


def _tenant_settings(db: Session, tenant_id: int) -> Dict[str, Any]:
    from grc.models import Tenant
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return (t.settings or {}) if t else {}


def _rows(db: Session, tenant_id: int, keys: Optional[Iterable[str]] = None) -> List[SoftwareDecision]:
    q = db.query(SoftwareDecision).filter(SoftwareDecision.tenant_id == tenant_id)
    if keys is not None:
        q = q.filter(SoftwareDecision.target_key.in_(list(keys)))
    return q.all()


def effective(rows: List[SoftwareDecision], key: str, asset_id: Optional[int]) -> Optional[SoftwareDecision]:
    """The PC's own exception, else the organization's decision."""
    own = next((r for r in rows if r.target_key == key and asset_id is not None and r.asset_id == asset_id), None)
    return own or next((r for r in rows if r.target_key == key and r.asset_id is None), None)


def decision_for(db: Session, tenant_id: int, key: str, asset_id: Optional[int]) -> Optional[SoftwareDecision]:
    return effective(_rows(db, tenant_id, [key]), key, asset_id)


def set_decision(db: Session, tenant_id: int, user_id: Optional[int], target_type: str, key: str, status: str,
                 keep_stopped: bool = False, reason: Optional[str] = None,
                 asset_id: Optional[int] = None, ai_tool_key: Optional[str] = None) -> Dict[str, Any]:
    """Reject (optionally keep stopped) or allow again, organization-wide or for one PC. Audit-logged. Commits.
    ai_tool_key: a website / browser extension of this AI tool (catalogue key): its AI approval is set too (rejected /
    approved, same PC scope and reason), so every AI page shows one status; the browser block is the enforcement of
    that decision. The tool's own block on PCs (AI settings) is left as it is."""
    key = targets.check(target_type, key)
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    if target_type == "ai":
        from grc.modules.ai_inventory.approval import set_approval
        rejected = status == "rejected"
        return set_approval(db, tenant_id, user_id, key, "rejected" if rejected else "approved", reason, asset_id,
                            block_on_pcs=bool(rejected and keep_stopped) or None,
                            block_mode=("deny_run" if keep_stopped else "") if rejected else None)
    from . import browser
    is_browser = target_type in browser.TYPES
    if ai_tool_key is not None:
        from grc.modules.ai_inventory.catalogue import entry
        if not is_browser:
            raise ValueError("ai_tool_key is for a website or browser extension of an AI tool")
        if entry((ai_tool_key or "").strip().lower()) is None:
            raise ValueError(f"unknown AI tool {ai_tool_key!r}")
        if status == "rejected" and not (reason or "").strip():
            raise ValueError("A rejection of an AI tool needs the reason.")
    if is_browser:
        name, publisher = browser.display_name(db, tenant_id, key), None
    else:
        found = targets.pcs_with(db, tenant_id, "software", key, [asset_id] if asset_id is not None else None)
        name = targets.display_name("software", key, found)
        publisher = (found[0][1]["publisher"] if found else key.partition("|")[2])[:255] or None
    row = next((r for r in _rows(db, tenant_id, [key]) if r.asset_id == asset_id), None)
    before = {"status": row.status, "keep_stopped": row.keep_stopped} if row else None
    if row is None:
        row = SoftwareDecision(tenant_id=tenant_id, asset_id=asset_id, target_key=key, name=name[:255],
                               publisher=publisher)
        db.add(row)
    row.status, row.keep_stopped = status, bool(keep_stopped and status == "rejected")
    row.reason = (reason or "").strip()[:2000] or None
    row.decided_by, row.decided_at = user_id, datetime.utcnow()
    db.flush()
    from grc.rich_audit import write_rich_audit_log
    where = f"PC #{asset_id}" if asset_id is not None else "all PCs"
    verb = (("Rejected and blocked in the browsers" if is_browser else "Rejected and kept stopped") if row.keep_stopped
            else "Rejected") if status == "rejected" else "Allowed again"
    write_rich_audit_log(db=db, tenant_id=tenant_id, user_id=user_id, action="software_enforce.decision_set",
                         resource_type="software_decision", resource_id=row.id, resource_name=name,
                         resource_url=f"/assets/{asset_id}" if asset_id else "/assets",
                         summary=f"{verb}: {name} ({where})", before=before,
                         after={"status": row.status, "keep_stopped": row.keep_stopped, "reason": row.reason},
                         snapshot={"target_key": key, "asset_id": asset_id})
    db.commit()
    if ai_tool_key is not None:
        from grc.modules.ai_inventory.approval import set_approval
        set_approval(db, tenant_id, user_id, ai_tool_key, "rejected" if status == "rejected" else "approved",
                     row.reason if status == "rejected" else None, asset_id)
    from . import agentless
    if is_browser:   # agentless PCs: their whole browser list now (agents poll)
        browser.sync_agentless(db, tenant_id, asset_id, user_id=user_id)
    else:            # agentless PCs: keep / put back now (agents poll)
        agentless.sync_keep(db, tenant_id, key, user_id=user_id)
    return view(row)


def view(r: SoftwareDecision) -> Dict[str, Any]:
    from .browser import is_browser_key, type_of
    return {"id": r.id, "target_type": type_of(r.target_key) if is_browser_key(r.target_key) else "software",
            "target_key": r.target_key, "name": r.name,
            "publisher": r.publisher, "asset_id": r.asset_id, "status": r.status, "keep_stopped": bool(r.keep_stopped),
            "reason": r.reason, "decided_at": r.decided_at.strftime("%Y-%m-%dT%H:%M:%SZ") if r.decided_at else None}


# ─── the standing list for one agent ─────────────────────────────────────────

def wanted_for_agent(db: Session, agent) -> Optional[List[Dict[str, Any]]]:
    """The job poll's "sw_block" for this agent (1.5.4+), or None (field left out: the agent changes nothing).
    Each entry: this PC's own recorded item, signed. Protected items and items with no install folder are left out
    (the screen says why). Never [] on an error: [] tells the agent to allow everything again."""
    from grc.models import ITAsset
    from grc.modules.ai_inventory.pc_block import _version_tuple
    if not agent.asset_id or _version_tuple(agent.agent_version) < BLOCK_MIN or not agent.api_token_hash:
        return None
    if signing.private_key() is None:
        return None
    from .browser import is_browser_key
    rows = _rows(db, agent.tenant_id)
    keys = sorted({r.target_key for r in rows if not is_browser_key(r.target_key)})   # browser keys: "br_block"
    host = db.query(ITAsset).filter(ITAsset.id == agent.asset_id, ITAsset.tenant_id == agent.tenant_id).first()
    if host is None:
        return None
    settings = _tenant_settings(db, agent.tenant_id)
    # the PC moved from the agentless login to the agent (one method per PC): what that login changed goes to the
    # agent inside the signed target ("inherit"), so the agent owns it and allow again undoes it exactly
    left = {b.target_key: list(b.applied) for b in db.query(SoftwareBlock).filter(
        SoftwareBlock.tenant_id == agent.tenant_id, SoftwareBlock.asset_id == agent.asset_id,
        SoftwareBlock.via == "agentless").all() if b.applied}
    out = []
    for key in keys:
        d = effective(rows, key, agent.asset_id)
        if d is None or d.status != "rejected" or not d.keep_stopped:
            continue
        name, _, publisher = key.partition("|")
        found = targets._entries(host, name, publisher)
        if not found:
            continue
        snap = targets.software_snapshot(host, found)
        if not snap["locations"] or why_protected(snap["name"], snap["publisher"], snap["locations"], settings):
            continue
        tj = targets.canonical({**snap, "inherit": left[key]} if key in left else snap)
        bk = targets.block_key(key)
        out.append({"key": bk, "name": snap["name"], "mode": "deny_run", "target": tj, "asset_id": agent.asset_id,
                    "sig": signing.sign(signing.block_message(agent.api_token_hash, agent.asset_id, bk, tj))})
    return out


def record_block_results(db: Session, agent, results: Iterable[Dict[str, Any]]) -> int:
    """Store what the agent reports for its "sw_block" entries (one row per PC and item); audit a change of state."""
    if not agent.asset_id:
        return 0
    from grc.rich_audit import write_rich_audit_log
    by_block = {targets.block_key(r.target_key): r for r in _rows(db, agent.tenant_id)}
    now = datetime.utcnow()
    n = 0
    for raw in list(results)[:200]:
        if not isinstance(raw, dict) or raw.get("state") not in BLOCK_STATES:
            continue
        d = by_block.get(str(raw.get("key") or ""))
        if d is None:
            continue
        row = (db.query(SoftwareBlock).filter(SoftwareBlock.tenant_id == agent.tenant_id,
                                              SoftwareBlock.asset_id == agent.asset_id,
                                              SoftwareBlock.target_key == d.target_key).first())
        changed = row is None or row.state != raw["state"]
        if row is None:
            row = SoftwareBlock(tenant_id=agent.tenant_id, asset_id=agent.asset_id, target_key=d.target_key)
            db.add(row)
        row.state = raw["state"]
        row.detail = str(raw.get("detail") or "").strip()[:500] or None
        row.programs = signing.file_names(raw.get("programs"))
        if row.via == "agentless":   # the agent took over what the agentless login changed (sent as "inherit")
            row.applied, row.target = None, None
        row.agent_id, row.updated_at, row.via = agent.id, now, "agent"
        db.flush()
        n += 1
        if changed:
            write_rich_audit_log(db=db, tenant_id=agent.tenant_id, user_id=None, action="software_enforce.block_result",
                                 resource_type="software_block", resource_id=row.id, resource_name=d.name,
                                 resource_url=f"/assets/{agent.asset_id}",
                                 summary=f"Keep stopped {d.name} on PC #{agent.asset_id}: {row.state}",
                                 after={"state": row.state, "detail": row.detail, "programs": row.programs},
                                 snapshot={"target_key": d.target_key, "asset_id": agent.asset_id, "agent_id": agent.id})
    db.commit()
    return n


def blocks(db: Session, tenant_id: int, key: Optional[str] = None, asset_id: Optional[int] = None) -> List[Dict[str, Any]]:
    q = db.query(SoftwareBlock).filter(SoftwareBlock.tenant_id == tenant_id)
    if key:
        q = q.filter(SoftwareBlock.target_key == key)
    if asset_id is not None:
        q = q.filter(SoftwareBlock.asset_id == asset_id)
    return [{"asset_id": b.asset_id, "target_key": b.target_key, "state": b.state, "detail": b.detail,
             "programs": b.programs or [],
             "updated_at": b.updated_at.strftime("%Y-%m-%dT%H:%M:%SZ") if b.updated_at else None}
            for b in q.order_by(SoftwareBlock.id).limit(2000).all()]
