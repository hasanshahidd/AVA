"""AI destinations in the flow data (F13, plan §8.12): which internal devices talked to a cloud AI service.

The AI catalogue's domains are forward-resolved (each domain plus its www. / api. names, from the CAIVA server,
cached CACHE_SECONDS) into an address -> catalogue key map, and matched against NetFlowSeen (every internal ->
external pair the collector has seen, with first / last time and volume), not the top-N buckets, so a small
conversation is never lost to "other".

Accuracy: AI services sit behind shared CDNs and resolve differently per region, so a match is "likely", never
"confirmed" (a proxy log confirms it). An address that resolves for two different catalogue keys says nothing
about which one was used and is left out. Only public (global) addresses are kept, so a DNS filter answering
0.0.0.0 or a private sinkhole never matches.
"""
from __future__ import annotations

import ipaddress
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from grc.modules.ai_inventory.catalogue import ENTRIES, entry

from .store import ip_directory

CACHE_SECONDS = 3600
PREFIXES = ("", "www.", "api.")
Resolver = Callable[[str], Iterable[str]]

_cache: Dict[str, Any] = {"at": 0.0, "map": {}}
_lock = threading.Lock()


def system_resolve(name: str) -> List[str]:
    """Every address the server's resolver gives for a name ([] when it does not resolve)."""
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)})
    except (OSError, UnicodeError):
        return []


def _norm(ip: Any) -> Optional[str]:
    try:
        a = ipaddress.ip_address(str(ip).split("%")[0].strip())
    except ValueError:
        return None
    return a.compressed if a.is_global else None


def resolve_map(resolver: Optional[Resolver] = None, *, now: Optional[float] = None) -> Dict[str, str]:
    """Public address -> catalogue key for every catalogue domain. Cached CACHE_SECONDS; an empty result (DNS
    down) is not cached, so the next call tries again."""
    now = time.time() if now is None else now
    with _lock:
        if _cache["map"] and now - _cache["at"] < CACHE_SECONDS:
            return _cache["map"]
    names = [(p + d, e["key"]) for e in ENTRIES if not e.get("web") for d in e["domains"] for p in PREFIXES]
    with ThreadPoolExecutor(max_workers=16) as pool:
        answers = list(pool.map(lambda n: (n[1], list((resolver or system_resolve)(n[0]) or [])), names))
    keys: Dict[str, set] = {}
    for key, addrs in answers:
        for a in addrs:
            n = _norm(a)
            if n:
                keys.setdefault(n, set()).add(key)
    out = {ip: next(iter(ks)) for ip, ks in keys.items() if len(ks) == 1}
    if out:
        with _lock:
            _cache["at"], _cache["map"] = now, out
    return out


def clear_cache() -> None:
    with _lock:
        _cache["at"], _cache["map"] = 0.0, {}


def _iso(t: Optional[datetime]) -> Optional[str]:
    return t.isoformat() + "Z" if t else None


def ai_traffic(db: Session, tids: List[int], hours: int = 24, *, resolver: Optional[Resolver] = None,
               now: Optional[datetime] = None, amap: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """One row per (tenant, internal address, AI service) with traffic in the last `hours`: the inventory asset
    that owns the address, the service, its destination addresses, bytes (total for each pair since CAIVA first
    saw it) and first / last time. Largest first."""
    from grc.models import NetFlowSeen
    amap = resolve_map(resolver) if amap is None else amap
    if not amap or not tids:
        return []
    since = (now or datetime.utcnow()) - timedelta(hours=hours)
    seen = (db.query(NetFlowSeen).filter(NetFlowSeen.tenant_id.in_(tids), NetFlowSeen.last_seen >= since,
                                         NetFlowSeen.dst_ip.in_(sorted(amap))).all())
    names = ip_directory(db, tids)
    by: Dict[tuple, Dict[str, Any]] = {}
    for r in seen:
        key = amap.get(_norm(r.dst_ip) or "")
        if key is None:
            continue
        cur = by.get((r.tenant_id, r.src_ip, key))
        if cur is None:
            e = entry(key) or {}
            cur = by[(r.tenant_id, r.src_ip, key)] = {
                "tenant_id": r.tenant_id, "src_ip": r.src_ip, "asset": names.get(r.src_ip), "key": key,
                "name": e.get("name"), "provider": e.get("provider"), "category": e.get("category"),
                "destinations": [], "bytes": 0, "first_seen": r.first_seen, "last_seen": r.last_seen,
                "confidence": "likely"}
        cur["destinations"].append(r.dst_ip)
        cur["bytes"] += int(r.bytes or 0)
        cur["first_seen"] = min(cur["first_seen"], r.first_seen)
        cur["last_seen"] = max(cur["last_seen"], r.last_seen)
    out = sorted(by.values(), key=lambda x: -x["bytes"])
    for x in out:
        x["destinations"] = sorted(set(x["destinations"]))
        x["first_seen"], x["last_seen"] = _iso(x["first_seen"]), _iso(x["last_seen"])
    return out


def services(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """ai_traffic rows rolled up per AI service: devices (asset or bare address), bytes, last seen."""
    by: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        e = entry(r["key"]) or {}
        s = by.setdefault(r["key"], {"key": r["key"], "name": r["name"], "provider": r["provider"],
                                     "data_note": e.get("data_note"), "devices": [], "bytes": 0, "last_seen": None})
        dev = {"asset": r["asset"], "ip": r["src_ip"]}
        if dev not in s["devices"]:
            s["devices"].append(dev)
        s["bytes"] += r["bytes"]
        s["last_seen"] = max(filter(None, (s["last_seen"], r["last_seen"])), default=None)
    return sorted(by.values(), key=lambda x: -x["bytes"])
