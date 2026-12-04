"""Hourly and daily rollups of interface samples and flow buckets, retention per tier, and resolution choice.

Tiers: raw 5-minute rows (sample / flow retention, days) -> hourly rollups (hourly_retention_days, default 90)
-> daily rollups (daily_retention_days, default 2 years). A Celery beat task (netmon.rollup_all, every 15 min)
re-computes the last finished periods (delete + insert per period, so a re-run or late data gives the same
rows) and purges each tier. History APIs call `pick(hours)`: up to 24 h raw, up to 30 days hourly, beyond daily.

ponytail: rates are averaged per sample and bytes = rate x poll interval (POLL_SECONDS), so a missed poll leaves
a gap rather than being interpolated. Daily rows are built from hourly rows (sample-weighted averages).
ponytail: one SQL pass per tier per run; for very large tenants, TimescaleDB continuous aggregates replace this.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import case, func, literal
from sqlalchemy.orm import Session

POLL_SECONDS = 300
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
RAW_MAX_HOURS = 24
HOURLY_MAX_HOURS = 24 * 30
LABELS = {"raw": "5-minute samples", "hour": "hourly averages", "day": "daily averages"}


def pick(hours: float) -> str:
    """The resolution for a window: raw up to 24 h, hourly up to 30 days, daily beyond."""
    return "raw" if hours <= RAW_MAX_HOURS else "hour" if hours <= HOURLY_MAX_HOURS else "day"


def floor(ts: datetime, res: str) -> datetime:
    ts = ts.replace(minute=0, second=0, microsecond=0)
    return ts.replace(hour=0) if res == "day" else ts


# ─── interfaces ──────────────────────────────────────────────────────────────

def rollup_ifaces(db: Session, tid: int, res: str, start: datetime, end: datetime) -> int:
    """(Re)build NetIfRollup rows of `res` for periods in [start, end). Returns rows written."""
    from sqlalchemy import insert, select
    from grc.models import NetIfRollup as R, NetIfSample as S
    db.query(R).filter(R.tenant_id == tid, R.res == res, R.ts >= start, R.ts < end).delete(synchronize_session=False)
    if res == "hour":
        t = func.date_trunc("hour", S.ts)
        up = func.avg(case((S.oper_up.is_(True), 100.0), (S.oper_up.is_(False), 0.0)))
        sel = (select(literal(tid), literal("hour"), t, S.connection_id, S.if_index, func.max(S.asset_id), func.max(S.if_name),
                      func.count(S.in_bps), func.avg(S.in_bps), func.avg(S.out_bps), func.max(S.in_bps), func.max(S.out_bps),
                      func.avg(S.in_util), func.avg(S.out_util), func.max(S.in_util), func.max(S.out_util),
                      func.sum(S.in_bps) * POLL_SECONDS / 8, func.sum(S.out_bps) * POLL_SECONDS / 8,
                      func.avg(S.err_pct), func.max(S.err_pct), up)
               .where(S.tenant_id == tid, S.ts >= start, S.ts < end)
               .group_by(t, S.connection_id, S.if_index))
    else:
        H = R.__table__.alias("h")
        t = func.date_trunc("day", H.c.ts)
        n = func.sum(H.c.samples)
        w = lambda c: func.sum(c * H.c.samples) / func.nullif(n, 0)  # noqa: E731 - sample-weighted average
        wu = func.greatest(H.c.samples, 1)
        sel = (select(literal(tid), literal("day"), t, H.c.connection_id, H.c.if_index, func.max(H.c.asset_id), func.max(H.c.if_name),
                      n, w(H.c.in_bps_avg), w(H.c.out_bps_avg), func.max(H.c.in_bps_max), func.max(H.c.out_bps_max),
                      w(H.c.in_util_avg), w(H.c.out_util_avg), func.max(H.c.in_util_max), func.max(H.c.out_util_max),
                      func.sum(H.c.in_bytes), func.sum(H.c.out_bytes), w(H.c.err_pct_avg), func.max(H.c.err_pct_max),
                      func.sum(H.c.up_pct * wu) / func.sum(case((H.c.up_pct.isnot(None), wu))))
               .where(H.c.tenant_id == tid, H.c.res == "hour", H.c.ts >= start, H.c.ts < end)
               .group_by(t, H.c.connection_id, H.c.if_index))
    cols = ["tenant_id", "res", "ts", "connection_id", "if_index", "asset_id", "if_name", "samples", "in_bps_avg",
            "out_bps_avg", "in_bps_max", "out_bps_max", "in_util_avg", "out_util_avg", "in_util_max", "out_util_max",
            "in_bytes", "out_bytes", "err_pct_avg", "err_pct_max", "up_pct"]
    return db.execute(insert(R).from_select(cols, sel)).rowcount or 0


# ─── flows ───────────────────────────────────────────────────────────────────

_KEY = ("exporter_asset_id", "exporter_ip", "if_in", "if_out", "src_ip", "dst_ip", "protocol", "app_port")


def rollup_flows(db: Session, tid: int, res: str, start: datetime, end: datetime) -> int:
    """(Re)build NetFlowRollup rows of `res` for each period in [start, end), top conversations per exporter kept."""
    from grc.models import NetFlowBucket, NetFlowRollup as R
    from grc.modules.netflow.store import TOP_N, top_rows
    step = DAY if res == "day" else HOUR
    src = R if res == "day" else NetFlowBucket
    db.query(R).filter(R.tenant_id == tid, R.res == res, R.ts >= start, R.ts < end).delete(synchronize_session=False)
    n, t = 0, start
    while t < end:
        cols = [getattr(src, k) for k in _KEY]
        q = db.query(*cols, func.sum(src.bytes), func.sum(src.packets), func.sum(src.flows)).filter(
            src.tenant_id == tid, src.ts >= t, src.ts < t + step)
        if src is R:
            q = q.filter(R.res == "hour")
        acc: Dict[Tuple, List[float]] = {tuple(r[:8]): [float(r[8] or 0), float(r[9] or 0), int(r[10] or 0)]
                                         for r in q.group_by(*cols).all()}
        rows = top_rows(acc, TOP_N * 2)            # a longer period keeps more conversations than one 5-minute bucket
        db.add_all([R(tenant_id=tid, res=res, ts=t, **r) for r in rows])
        n += len(rows)
        t += step
    db.flush()
    return n


# ─── schedule + retention ────────────────────────────────────────────────────

def _start(db: Session, model, tid: int, res: str, now: datetime, fallback: datetime) -> datetime:
    """Re-do the last period already rolled up (late data), else start from the oldest data still kept."""
    last = db.query(func.max(model.ts)).filter(model.tenant_id == tid, model.res == res).scalar()
    return max(floor(last, res), floor(fallback, res)) if last else floor(fallback, res)


def run(db: Session, tid: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """Roll up finished hours and days, then purge each tier. Idempotent."""
    from grc.models import NetFlowRollup, NetIfRollup
    from .alarms import settings
    now = now or datetime.utcnow()
    s = settings(db, tid)
    hour_end, day_end = floor(now, "hour"), floor(now, "day")
    raw_days = max(int(s["sample_retention_days"]), int(s["flow_retention_days"]))
    out = {
        "if_hour": rollup_ifaces(db, tid, "hour", _start(db, NetIfRollup, tid, "hour", now, now - timedelta(days=raw_days)), hour_end),
        "flow_hour": rollup_flows(db, tid, "hour", _start(db, NetFlowRollup, tid, "hour", now, now - timedelta(days=raw_days)), hour_end),
    }
    out["if_day"] = rollup_ifaces(db, tid, "day", _start(db, NetIfRollup, tid, "day", now, now - timedelta(days=raw_days + 1)), day_end)
    out["flow_day"] = rollup_flows(db, tid, "day", _start(db, NetFlowRollup, tid, "day", now, now - timedelta(days=raw_days + 1)), day_end)
    out.update(purge(db, tid, now, s))
    db.commit()
    return out


def purge(db: Session, tid: int, now: datetime, s: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    from grc.models import NetFlowRollup, NetIfRollup
    from .alarms import settings
    s = s or settings(db, tid)
    keep = {"hour": timedelta(days=int(s["hourly_retention_days"])), "day": timedelta(days=int(s["daily_retention_days"]))}
    out = {}
    for name, M in (("if", NetIfRollup), ("flow", NetFlowRollup)):
        for res, k in keep.items():
            out[f"purged_{name}_{res}"] = db.query(M).filter(M.tenant_id == tid, M.res == res, M.ts < now - k).delete(
                synchronize_session=False)
    return out


# ─── reading ─────────────────────────────────────────────────────────────────

def has_rollups(db: Session, model, tids: List[int], res: str) -> bool:
    return db.query(model.id).filter(model.tenant_id.in_(tids), model.res == res).first() is not None


def if_series(db: Session, tids: List[int], connection_id: int, if_index: int, hours: int,
              now: Optional[datetime] = None) -> Dict[str, Any]:
    """Points for one interface over the window, at the resolution `pick` chooses. Rollup points carry the
    period's averages in the usual keys plus its peak utilization."""
    from grc.models import NetIfRollup as R, NetIfSample as S
    now = now or datetime.utcnow()
    res = pick(hours)
    if res != "raw" and not has_rollups(db, R, tids, res):
        res = "raw"                     # before the first rollup run (new install): the raw samples still answer
    since = now - timedelta(hours=hours)
    if res == "raw":
        rows = (db.query(S.ts, S.in_bps, S.out_bps, S.in_util, S.out_util, S.err_pct, S.oper_up)
                .filter(S.tenant_id.in_(tids), S.connection_id == connection_id, S.if_index == if_index, S.ts >= since)
                .order_by(S.ts).all())
        pts = [{"ts": r.ts.isoformat() + "Z", "in_bps": r.in_bps, "out_bps": r.out_bps, "in_util": r.in_util,
                "out_util": r.out_util, "err_pct": r.err_pct, "up": r.oper_up} for r in rows]
    else:
        rows = (db.query(R).filter(R.tenant_id.in_(tids), R.res == res, R.connection_id == connection_id,
                                   R.if_index == if_index, R.ts >= floor(since, res)).order_by(R.ts).all())
        pts = [{"ts": r.ts.isoformat() + "Z", "in_bps": r.in_bps_avg, "out_bps": r.out_bps_avg, "in_util": r.in_util_avg,
                "out_util": r.out_util_avg, "err_pct": r.err_pct_avg, "up": None if r.up_pct is None else r.up_pct >= 50,
                "up_pct": r.up_pct, "max_util": max(r.in_util_max or 0, r.out_util_max or 0),
                "in_bytes": r.in_bytes, "out_bytes": r.out_bytes} for r in rows]
    return {"points": pts, "resolution": res, "label": LABELS[res], "hours": hours}
