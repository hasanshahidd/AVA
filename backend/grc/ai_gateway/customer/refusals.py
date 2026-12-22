"""Refused gateway calls and blocked PCs.

A call is refused before it reaches a route when its key is missing or malformed, unknown, revoked or expired, or when
the PC it comes from is blocked. Such a call writes no request row (a flood of them would bury the log); it is counted
in grc_ai_gateway_refusals: one row per (UTC minute, PC address, key prefix, reason) with a counter, so a PC trying a
wrong key a thousand times a minute is one row with count 1000 (a known key and an unknown one that shares its
prefix keep separate rows).

Only the key's display prefix is kept (``cvk_<tenant>.<first 4>``, as the Keys screen shows it; for anything that is
not a gateway key, its first 6 characters), never the key. A call that names no tenant (no well-formed key, and no
tenant in the address or the X-Tenant-Slug header) cannot be recorded: there is no tenant database to write it to.

A blocked PC is an address, plus the inventory asset that had it when it was blocked: a blocked asset stays blocked
on any address it answers on (callers.host_of).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import callers
from . import keys as K
from .models import AiGatewayBlockedHost, AiGatewayRefusal

logger = logging.getLogger(__name__)

REASONS = {"invalid_key": "Not a gateway key", "unknown_key": "Unknown key", "key_revoked": "Revoked key",
           "key_expired": "Expired key", "pc_blocked": "PC blocked",
           "mcp_server": "MCP server not allowed", "mcp_tool": "MCP tool not allowed"}   # mcp.py
OTHER_PREFIX = 6
KEY_STATS_DAYS = 30            # "N refused attempts" on the Keys screen
MAX_BLOCKED = 1000

F = AiGatewayRefusal
B = AiGatewayBlockedHost


def prefix_of(raw: Optional[str]) -> str:
    """What is kept of a presented key: a gateway key's display prefix, else its first few characters."""
    if not raw:
        return ""
    if K.slug_of(raw):
        return K.display(raw)[0][:40]
    return raw[:OTHER_PREFIX] + "…"


# ─── blocking (the call path) ────────────────────────────────────────────────

def is_blocked(db: Session, slug: str, tenant_id: int, ip: Optional[str]) -> bool:
    """True when this address, or the inventory asset that has it, is blocked."""
    ip = callers._ip(ip)
    if ip is None:
        return False
    rows = db.query(B.client_ip, B.host_asset_id).filter(B.tenant_id == tenant_id).all()
    if not rows:
        return False
    if any(r[0] == ip for r in rows):
        return True
    assets = {r[1] for r in rows if r[1] is not None}
    return bool(assets) and callers.host_of(db, slug, tenant_id, ip) in assets


# ─── recording ───────────────────────────────────────────────────────────────

def record(db: Session, slug: str, tenant_id: int, reason: str, ip: Optional[str], prefix: str,
           key_id: Optional[int], endpoint: str, now: Optional[datetime] = None) -> None:
    """Count one refused call. Commits. Never raises: a refusal is answered whether or not it could be counted."""
    now = now or datetime.utcnow()
    ip = callers._ip(ip) or ""
    minute = now.replace(second=0, microsecond=0)
    try:
        host = callers.host_of(db, slug, tenant_id, ip) if ip else None      # first: it may roll the session back
        for _ in range(2):          # a concurrent first attempt of the same minute may insert the row first: then add to it
            same_key = F.key_id.is_(None) if key_id is None else F.key_id == key_id   # an unknown key sharing a prefix stays apart
            row = (db.query(F).filter(F.tenant_id == tenant_id, F.minute == minute, F.client_ip == ip, F.key_prefix == prefix,
                                      F.reason == reason, same_key).with_for_update().first())
            if row is not None:
                row.count, row.last_at = (row.count or 0) + 1, now
                db.commit()
                return
            try:
                db.add(F(tenant_id=tenant_id, minute=minute, client_ip=ip, key_prefix=prefix, reason=reason, key_id=key_id,
                         host_asset_id=host, endpoint=(endpoint or "")[:24] or None, count=1, first_at=now, last_at=now))
                db.commit()
                return
            except IntegrityError:
                db.rollback()
    except Exception:  # noqa: BLE001 - counting must never turn a refusal into a 500
        logger.exception("AI gateway: could not record a refused call")
        db.rollback()


def record_for(slug: Optional[str], reason: str, ip: Optional[str], raw: Optional[str], endpoint: str) -> None:
    """Count a refused call whose key named no tenant, under the tenant the request itself named (if any)."""
    if not slug:
        return
    db = K.open_session(slug)
    if db is None:
        return
    try:
        t = K.tenant_row(db)
        if t is not None:
            record(db, slug, t.id, reason, ip, prefix_of(raw), None, endpoint)
    finally:
        db.close()


# ─── read side ───────────────────────────────────────────────────────────────

def view(r: AiGatewayRefusal, hosts: Dict[int, str], keys: Dict[int, str]) -> Dict[str, Any]:
    from .stats import iso, machine_label
    return {"id": r.id, "first_at": iso(r.first_at), "last_at": iso(r.last_at), "count": int(r.count or 0),
            "reason": r.reason, "reason_label": REASONS.get(r.reason, r.reason), "key_prefix": r.key_prefix or None,
            "key_id": r.key_id, "key_name": keys.get(r.key_id) if r.key_id else None, "endpoint": r.endpoint,
            "client_ip": r.client_ip or None,
            "host": {"id": r.host_asset_id, "name": hosts.get(r.host_asset_id)} if r.host_asset_id else None,
            "machine": machine_label(r.client_ip, hosts.get(r.host_asset_id) if r.host_asset_id else None)}


def listed(db: Session, tenant_id: int, since: Optional[datetime], page: int, page_size: int,
           reason: Optional[str] = None, key_id: Optional[int] = None, host_id: Optional[int] = None,
           q: Optional[str] = None) -> Dict[str, Any]:
    from grc.ai_gateway.customer.models import AiGatewayKey
    from .stats import host_names
    f = [F.tenant_id == tenant_id]
    if since:
        f.append(F.last_at >= since)
    for col, v in ((F.reason, reason), (F.key_id, key_id), (F.host_asset_id, host_id)):
        if v not in (None, ""):
            f.append(col == v)
    if q and q.strip():
        like = f"%{q.strip()[:100].lower()}%"
        f.append(func.lower(F.client_ip).like(like) | func.lower(F.key_prefix).like(like))
    base = db.query(F).filter(*f)
    total = base.count()
    attempts = int(db.query(func.coalesce(func.sum(F.count), 0)).filter(*f).scalar() or 0)
    rows = base.order_by(F.last_at.desc(), F.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    hosts = host_names(db, tenant_id, (r.host_asset_id for r in rows))
    keys = dict(db.query(AiGatewayKey.id, AiGatewayKey.name).filter(AiGatewayKey.tenant_id == tenant_id))
    blocked = blocked_index(db, tenant_id)
    items = []
    for r in rows:
        v = view(r, hosts, keys)
        v["blocked"] = (r.client_ip or None) in blocked["ips"] or (r.host_asset_id in blocked["assets"])
        items.append(v)
    return {"items": items, "total": total, "attempts": attempts, "page": page, "page_size": page_size,
            "reasons": REASONS}


def by_key(db: Session, tenant_id: int, key_ids: Iterable[int], now: Optional[datetime] = None) -> Dict[int, Dict[str, Any]]:
    """{key id: {count, last_at, last_from}} over the last KEY_STATS_DAYS days."""
    from .stats import host_names, iso, machine_label
    ids = list(key_ids)
    if not ids:
        return {}
    since = (now or datetime.utcnow()) - timedelta(days=KEY_STATS_DAYS)
    f = [F.tenant_id == tenant_id, F.key_id.in_(ids), F.last_at >= since]
    counts = dict(db.query(F.key_id, func.sum(F.count)).filter(*f).group_by(F.key_id).all())
    if not counts:
        return {}
    latest: Dict[int, AiGatewayRefusal] = {}
    for r in db.query(F).filter(*f).order_by(F.last_at.desc()).limit(len(ids) * 5):
        latest.setdefault(r.key_id, r)
    hosts = host_names(db, tenant_id, (r.host_asset_id for r in latest.values()))
    return {kid: {"count": int(n or 0), "days": KEY_STATS_DAYS,
                  "last_at": iso(latest[kid].last_at) if kid in latest else None,
                  "last_from": machine_label(latest[kid].client_ip, hosts.get(latest[kid].host_asset_id)) if kid in latest else None}
            for kid, n in counts.items()}


def blocked_index(db: Session, tenant_id: int) -> Dict[str, set]:
    rows = db.query(B.client_ip, B.host_asset_id).filter(B.tenant_id == tenant_id).all()
    return {"ips": {r[0] for r in rows if r[0]}, "assets": {r[1] for r in rows if r[1] is not None}}


def blocked_list(db: Session, tenant_id: int) -> List[Dict[str, Any]]:
    from .stats import host_names, iso, machine_label
    rows = db.query(B).filter(B.tenant_id == tenant_id).order_by(B.blocked_at.desc()).all()
    hosts = host_names(db, tenant_id, (r.host_asset_id for r in rows))
    since = datetime.utcnow() - timedelta(days=KEY_STATS_DAYS)
    refused = {}
    for r in rows:
        cond = F.client_ip == r.client_ip if r.client_ip else None
        if r.host_asset_id is not None:
            cond = F.host_asset_id == r.host_asset_id if cond is None else cond | (F.host_asset_id == r.host_asset_id)
        refused[r.id] = int(db.query(func.coalesce(func.sum(F.count), 0)).filter(
            F.tenant_id == tenant_id, F.reason == "pc_blocked", F.last_at >= since, cond).scalar() or 0) if cond is not None else 0
    return [{"id": r.id, "client_ip": r.client_ip, "host": {"id": r.host_asset_id, "name": hosts.get(r.host_asset_id)}
             if r.host_asset_id else None, "machine": machine_label(r.client_ip, hosts.get(r.host_asset_id) or r.label),
             "note": r.note, "blocked_by": r.blocked_by, "blocked_at": iso(r.blocked_at),
             "refused_30d": refused[r.id]} for r in rows]


def block(db: Session, slug: str, tenant_id: int, ip: Optional[str], host_id: Optional[int], note: Optional[str],
          who: str) -> AiGatewayBlockedHost:
    """Block an address (and the asset that has it). Raises ValueError. Never commits."""
    from .stats import host_names
    ip = callers._ip(ip) if ip else None
    if ip is None and host_id is None:
        raise ValueError("Give the PC's address or pick its inventory asset.")
    if host_id is None and ip is not None:
        host_id = callers.host_of(db, slug, tenant_id, ip)
    if host_id is not None and not host_names(db, tenant_id, [host_id]):
        raise ValueError("No such inventory asset.")
    f = [B.tenant_id == tenant_id]
    dup = db.query(B).filter(*f, (B.client_ip == ip) if ip else (B.host_asset_id == host_id)).first()
    if dup is not None:
        return dup
    if db.query(func.count(B.id)).filter(*f).scalar() >= MAX_BLOCKED:
        raise ValueError(f"At most {MAX_BLOCKED} blocked PCs.")
    row = B(tenant_id=tenant_id, client_ip=ip, host_asset_id=host_id,
            label=(host_names(db, tenant_id, [host_id]).get(host_id) if host_id else None),
            note=(note or "").strip()[:300] or None, blocked_by=who[:200], blocked_at=datetime.utcnow())
    db.add(row)
    db.flush()
    return row
