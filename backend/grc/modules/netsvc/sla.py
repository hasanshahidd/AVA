"""Business service availability from network alarms.

A service needs every member asset: it is down while any member is unreachable (or one of its uplink ports is
down). Maintenance windows touching the service are taken out of both the downtime and the measured time, so
planned work never counts against the SLA. Overlapping outages of several members count once.

ponytail: an alarm that flapped (cleared and reopened within 15 minutes) is one interval from its first sighting,
so the short "up" gap inside it counts as down; per-occurrence history would need an alarm event log.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

Interval = Tuple[datetime, datetime]
WINDOWS = {"day": timedelta(days=1), "week": timedelta(days=7), "month": timedelta(days=30)}


def merge(iv: Iterable[Interval]) -> List[Interval]:
    out: List[Interval] = []
    for s, e in sorted(x for x in iv if x[1] > x[0]):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def clip(iv: Iterable[Interval], start: datetime, end: datetime) -> List[Interval]:
    return merge((max(s, start), min(e, end)) for s, e in iv)


def subtract(iv: List[Interval], cut: List[Interval]) -> List[Interval]:
    out: List[Interval] = []
    for s, e in iv:
        pieces = [(s, e)]
        for cs, ce in cut:
            pieces = [p for a, b in pieces for p in ((a, min(b, cs)), (max(a, ce), b)) if p[1] > p[0]]
        out += pieces
    return merge(out)


def _secs(iv: List[Interval]) -> float:
    return sum((e - s).total_seconds() for s, e in iv)


def availability(outages: Iterable[Interval], maint: Iterable[Interval], start: datetime, end: datetime) -> Dict[str, Any]:
    """% of the window the service was up, maintenance excluded from both sides."""
    m = clip(maint, start, end)
    down = subtract(clip(outages, start, end), m)
    counted = (end - start).total_seconds() - _secs(m)
    pct = 100.0 if counted <= 0 else max(0.0, 100.0 * (1 - _secs(down) / counted))
    return {"pct": round(pct, 4), "down_seconds": round(_secs(down)), "counted_seconds": round(max(counted, 0)),
            "maintenance_seconds": round(_secs(m)), "outages": len(down)}


def intervals(db: Session, tid: int, asset_ids: List[int], start: datetime, now: datetime) -> Tuple[List[Interval], List[Interval], List[int]]:
    """(member outages, maintenance windows touching the service, members down right now) over [start, now]."""
    from grc.models import NetAlarm, NetMaintenance
    ids = [int(i) for i in asset_ids or []]
    if not ids:
        return [], [], []
    rows = [a for a in db.query(NetAlarm).filter(
        NetAlarm.tenant_id == tid, NetAlarm.asset_id.in_(ids), NetAlarm.kind.in_(("unreachable", "link_down")),
        NetAlarm.first_seen < now, (NetAlarm.resolved_at.is_(None)) | (NetAlarm.resolved_at > start)).all()
        if a.kind == "unreachable" or (a.detail or {}).get("uplink")]   # an access port down is not the service down
    maint = [(w.starts_at, w.ended_early_at or w.ends_at) for w in db.query(NetMaintenance).filter(
        NetMaintenance.tenant_id == tid, NetMaintenance.starts_at < now, NetMaintenance.ends_at > start).all()
        if not w.asset_ids or set(w.asset_ids) & set(ids)]
    return [(a.first_seen, a.resolved_at or now) for a in rows], maint, sorted({a.asset_id for a in rows if a.resolved_at is None})


def report(db: Session, svc, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Availability over the last day / 7 days / 30 days, 30 daily bars and the SLA status."""
    now = now or datetime.utcnow()
    out, maint, down_now = intervals(db, svc.tenant_id, svc.asset_ids or [], now - WINDOWS["month"], now)
    windows = {k: availability(out, maint, now - d, now) for k, d in WINDOWS.items()}
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    daily = []
    for i in range(29, -1, -1):
        s = today - timedelta(days=i)
        a = availability(out, maint, s, min(s + timedelta(days=1), now))
        daily.append({"date": s.date().isoformat(), "pct": a["pct"], "down_seconds": a["down_seconds"]})
    target = float(svc.sla_target or 99.9)
    status = ("breached" if windows["month"]["pct"] < target
              else "at_risk" if down_now or windows["week"]["pct"] < target else "ok")
    return {**windows, "daily": daily, "status": status, "down_now": down_now, "target": target}


def evaluate(db: Session, tid: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Raise an SLA alarm for every service under its 30-day target, clear it when it is back above."""
    from grc.models import NetService
    from grc.modules.netmon import alarms
    now = now or datetime.utcnow()
    breached = 0
    for svc in db.query(NetService).filter(NetService.tenant_id == tid).all():
        r = report(db, svc, now)
        key = f"sla:s{svc.id}"
        if r["status"] == "breached":
            breached += 1
            alarms.raise_alarm(db, tid, key, kind="sla", source="poll", severity="major", now=now,
                               title=f"SLA breached: {svc.name} at {r['month']['pct']:.2f}% over 30 days (target {r['target']}%)",
                               detail={"service_id": svc.id, "availability": r["month"]["pct"], "target": r["target"]})
        else:
            alarms.clear_alarm(db, tid, key, reason=f"availability back to {r['month']['pct']:.2f}%", now=now)
    db.commit()
    return {"breached": breached}
