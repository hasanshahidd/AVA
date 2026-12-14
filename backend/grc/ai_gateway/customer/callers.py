"""The PC or server behind a gateway call: its address, and the inventory asset that has that address.

The address is the TCP peer. X-Forwarded-For is believed only when the peer is a trusted proxy (loopback, i.e. the
nginx / Next.js proxy on the CAIVA box, plus AI_GATEWAY_TRUSTED_PROXIES); then the right-most hop that is not a
trusted proxy is taken, so a caller cannot spoof its address past our own proxies (same rule as
itsm_integrations.service.client_ip). A private-range peer is NOT trusted: bank PCs are private addresses too.

Matching runs when the log row is written (after the answer went out), is cached per tenant and address for a few
minutes, and never raises: an unmatched or failed match is just "Unknown machine"."""
from __future__ import annotations

import ipaddress
import logging
import os
import time
from typing import Dict, Optional, Tuple

from sqlalchemy import String, cast, or_
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TRUSTED_PROXIES = {"127.0.0.1", "::1"} | {
    p.strip() for p in (os.environ.get("AI_GATEWAY_TRUSTED_PROXIES") or "").split(",") if p.strip()}
CACHE_TTL_S = 300
CACHE_MAX = 10_000
_cache: Dict[Tuple[str, str], Tuple[Optional[int], float]] = {}


def _ip(v: Optional[str]) -> Optional[str]:
    """A normalised IP address, or None (a host name, garbage, or a scoped IPv6 address)."""
    try:
        out = str(ipaddress.ip_address((v or "").strip()))
    except ValueError:
        return None
    return None if "%" in out else out


def is_server(ip: Optional[str]) -> bool:
    """A loopback address: the call came from the CAIVA box itself (a test, a script or a service on it)."""
    try:
        return ipaddress.ip_address((ip or "").strip()).is_loopback
    except ValueError:
        return False


def client_ip(request) -> Optional[str]:
    peer = getattr(getattr(request, "client", None), "host", None)
    if peer not in TRUSTED_PROXIES:
        return _ip(peer)
    hops = [h.strip() for h in (request.headers.get("x-forwarded-for") or "").split(",") if h.strip()]
    for h in reversed(hops):
        if h not in TRUSTED_PROXIES:
            return _ip(h)
    return _ip(peer)


def _lookup(db: Session, tenant_id: int, ip: str) -> Optional[int]:
    from grc.models import ITAsset as A
    live = [A.tenant_id == tenant_id, or_(A.status.is_(None), A.status != "decommissioned")]
    order = (A.last_seen_at.desc().nullslast(), A.id.desc())
    row = db.query(A.id).filter(*live, A.ip_address == ip).order_by(*order).first()
    if row is None:      # any address the machine has answered on (JSON list of strings)
        row = db.query(A.id).filter(*live, cast(A.known_ips, String).like(f'%"{ip}"%')).order_by(*order).first()
    return row[0] if row else None


def host_of(db: Session, slug: str, tenant_id: int, ip: Optional[str]) -> Optional[int]:
    """The asset id with this address in the tenant's inventory, or None. Never raises."""
    ip = _ip(ip)
    if ip is None:
        return None
    now = time.monotonic()
    hit = _cache.get((slug, ip))
    if hit is not None and hit[1] > now:
        return hit[0]
    try:
        asset = _lookup(db, tenant_id, ip)
    except Exception:  # noqa: BLE001 - a failed match must never lose the log row
        logger.warning("AI gateway: could not match %s to an asset", ip, exc_info=True)
        db.rollback()        # the caller matches before it adds anything: nothing of its own is lost
        return None
    if len(_cache) >= CACHE_MAX:
        _cache.clear()
    _cache[(slug, ip)] = (asset, now + CACHE_TTL_S)
    return asset
