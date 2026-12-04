"""Flow storage: decoded flows are summed per 5-minute bucket and conversation, only the top N conversations
per exporter and bucket are written (the rest becomes one "other" row), and every internal -> external pair
is remembered so a destination an internal address never used before can raise an informational event.

ponytail: TOP_N rows per exporter per bucket bound the table (200 x 288 buckets/day x exporters); a
conversation that is small in every bucket only shows up inside "other".
ponytail: flows are bucketed by the time they arrive, not by the flow's own start / end time.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

BUCKET = timedelta(minutes=5)
TOP_N = 200                       # conversations kept per exporter per bucket
MAX_KEYS = 50_000                 # distinct conversations held in memory per bucket; new ones beyond go to "other"
LEARNING = timedelta(hours=24)    # an address seen for less than this is still learning: no "new destination" events
NEW_EVENTS_PER_WRITE = 50
MAX_SEEN_PER_SOURCE = 2000        # remembered destinations per internal address

Key = Tuple[Optional[int], Optional[str], Optional[int], Optional[int], Optional[str], Optional[str], Optional[int], Optional[int]]
_ROW = ("exporter_asset_id", "exporter_ip", "if_in", "if_out", "src_ip", "dst_ip", "protocol", "app_port")


def bucket_start(ts: datetime) -> datetime:
    return ts.replace(minute=ts.minute - ts.minute % 5, second=0, microsecond=0)


def app_port(proto: int, sport: int, dport: int) -> int:
    """The service port of a TCP / UDP / SCTP flow: the lower of the two (clients use high ephemeral ports)."""
    if proto not in (6, 17, 132):
        return 0
    ports = [p for p in (sport, dport) if p]
    return min(ports) if ports else 0


def add(acc: Dict[Key, List[float]], f: Dict[str, Any], exporter_asset_id: Optional[int], exporter_ip: Optional[str]) -> None:
    key: Key = (exporter_asset_id, exporter_ip, f.get("if_in"), f.get("if_out"), f["src"], f["dst"], f.get("proto") or 0,
                app_port(f.get("proto") or 0, f.get("sport") or 0, f.get("dport") or 0))
    e = acc.get(key)
    if e is None and len(acc) >= MAX_KEYS:
        key = (exporter_asset_id, exporter_ip, None, None, None, None, None, None)
        e = acc.get(key)
    if e is None:
        e = acc[key] = [0.0, 0.0, 0]
    e[0] += f.get("bytes") or 0
    e[1] += f.get("packets") or 0
    e[2] += f.get("flows", 1)


def top_rows(acc: Dict[Key, List[float]], top_n: int = TOP_N) -> List[Dict[str, Any]]:
    """Per exporter: the top_n conversations by bytes, the rest summed into one row with src / dst NULL."""
    per: Dict[Tuple[Any, Any], List[Tuple[Key, List[float]]]] = {}
    for k, v in acc.items():
        per.setdefault(k[:2], []).append((k, v))
    rows: List[Dict[str, Any]] = []
    for (aid, ip), items in per.items():
        real = sorted((kv for kv in items if kv[0][4] is not None), key=lambda kv: -kv[1][0])
        rest = [kv[1] for kv in real[top_n:]] + [kv[1] for kv in items if kv[0][4] is None]
        for k, v in real[:top_n]:
            rows.append({**dict(zip(_ROW, k)), "bytes": v[0], "packets": v[1], "flows": int(v[2])})
        if rest:
            rows.append({"exporter_asset_id": aid, "exporter_ip": ip, "if_in": None, "if_out": None, "src_ip": None,
                         "dst_ip": None, "protocol": None, "app_port": None, "bytes": sum(r[0] for r in rest),
                         "packets": sum(r[1] for r in rest), "flows": int(sum(r[2] for r in rest))})
    return rows


def ip_directory(db: Session, tids: List[int]) -> Dict[str, Dict[str, Any]]:
    """Every inventory address -> {id, name} (an asset's primary and known IPs)."""
    from grc.models import ITAsset
    out: Dict[str, Dict[str, Any]] = {}
    for a in (db.query(ITAsset.id, ITAsset.name, ITAsset.ip_address, ITAsset.known_ips)
              .filter(ITAsset.tenant_id.in_(tids)).order_by(ITAsset.id).all()):
        for ip in [a.ip_address, *(a.known_ips if isinstance(a.known_ips, list) else [])]:
            if ip:
                out.setdefault(str(ip).split("/")[0].strip(), {"id": a.id, "name": a.name})
    return out


def write(db: Session, tid: int, ts: datetime, rows: Iterable[Dict[str, Any]], now: Optional[datetime] = None) -> int:
    """Store one bucket's rows and learn the destinations in them. Caller commits."""
    from grc.models import NetFlowBucket
    rows = list(rows)
    db.add_all([NetFlowBucket(tenant_id=tid, ts=ts, **r) for r in rows])
    learn(db, tid, rows, now or datetime.utcnow())
    db.flush()
    return len(rows)


def learn(db: Session, tid: int, rows: List[Dict[str, Any]], now: datetime) -> int:
    """Remember internal -> external pairs; a pair new to an address CAIVA has known for a day is an event.
    Returns how many events were raised."""
    from sqlalchemy import func
    from grc.models import NetEvent, NetFlowSeen
    from grc.modules.network_map.service import _ip, is_lan, is_outside
    pairs: Dict[Tuple[str, str], float] = {}
    for r in rows:
        s, d = r.get("src_ip"), r.get("dst_ip")
        if s and d and is_lan(_ip(s)) and is_outside(_ip(d)):
            pairs[(s, d)] = pairs.get((s, d), 0) + (r.get("bytes") or 0)
    if not pairs:
        return 0
    srcs = sorted({s for s, _ in pairs})
    known = {(x.src_ip, x.dst_ip): x for x in db.query(NetFlowSeen).filter(
        NetFlowSeen.tenant_id == tid, NetFlowSeen.src_ip.in_(srcs), NetFlowSeen.dst_ip.in_(sorted({d for _, d in pairs}))).all()}
    since = {s: (first, n) for s, first, n in db.query(NetFlowSeen.src_ip, func.min(NetFlowSeen.first_seen), func.count(NetFlowSeen.id))
             .filter(NetFlowSeen.tenant_id == tid, NetFlowSeen.src_ip.in_(srcs)).group_by(NetFlowSeen.src_ip).all()}
    names = ip_directory(db, [tid])
    events = 0
    for (s, d), b in sorted(pairs.items(), key=lambda kv: -kv[1]):
        row = known.get((s, d))
        if row is not None:
            row.last_seen, row.bytes = now, (row.bytes or 0) + b
            continue
        first, n = since.get(s, (None, 0))
        if n >= MAX_SEEN_PER_SOURCE:
            continue
        since[s] = (first or now, n + 1)
        asset = names.get(s)
        db.add(NetFlowSeen(tenant_id=tid, src_ip=s, dst_ip=d, asset_id=asset and asset["id"], first_seen=now, last_seen=now, bytes=b))
        if first is not None and first <= now - LEARNING and events < NEW_EVENTS_PER_WRITE:
            who = f"{asset['name']} ({s})" if asset else s
            db.add(NetEvent(tenant_id=tid, ts=now, kind="flow", source_ip=s, asset_id=asset and asset["id"], severity="info",
                            name="New external destination", message=f"{who} talked to {d} for the first time",
                            raw={"dst_ip": d, "bytes": b}))
            events += 1
    return events


def purge(db: Session, tid: int, now: Optional[datetime] = None) -> Dict[str, int]:
    from grc.models import NetFlowBucket, NetFlowSeen
    from grc.modules.netmon.alarms import settings
    now = now or datetime.utcnow()
    days = int(settings(db, tid).get("flow_retention_days") or 7)
    out = {"buckets": db.query(NetFlowBucket).filter(NetFlowBucket.tenant_id == tid, NetFlowBucket.ts < now - timedelta(days=days))
           .delete(synchronize_session=False),
           "seen": db.query(NetFlowSeen).filter(NetFlowSeen.tenant_id == tid, NetFlowSeen.last_seen < now - timedelta(days=90))
           .delete(synchronize_session=False)}
    db.commit()
    return out
