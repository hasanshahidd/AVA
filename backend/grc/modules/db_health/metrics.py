"""High-resolution metrics and query analytics for database health (PMM / PerformanceMonitor style).

record_run(db, run)        after a run is stored: one DbHealthMetric row per numeric check value and one
                           DbHealthQueryStat row per top_queries statement (with deltas of the DB's
                           cumulative counters, reset aware).
prune(db, tenant_id, days) retention.
series / top_queries / query_detail  read side; buckets are computed in SQL (Postgres) so a 30-day range
                           at one sample a minute returns <= max_points rows instead of 43 200.
"""
from __future__ import annotations

import calendar
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from .engine import mask

RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
MAX_POINTS = 500


def window(range_: str, now: Optional[datetime] = None) -> Tuple[datetime, datetime]:
    if range_ not in RANGES:
        raise ValueError(f"range must be one of {', '.join(RANGES)}")
    until = now or datetime.utcnow()
    return until - timedelta(seconds=RANGES[range_]), until


def _num(v) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _iso(t: datetime) -> str:
    return t.isoformat() + "Z"


def _epoch(t: datetime) -> float:
    return calendar.timegm(t.timetuple()) + t.microsecond / 1e6


def _bucket(ts_col, since: datetime, until: datetime, n: int):
    """SQL expression: bucket index 0..n-1 of ts within [since, until]; and the bucket width in seconds."""
    step = max((until - since).total_seconds() / n, 1e-6)
    return func.least(func.floor((func.extract("epoch", ts_col) - _epoch(since)) / step), n - 1), step


# ── write side ────────────────────────────────────────────────────────────────

def record_run(db: Session, run) -> int:
    """Store the numeric values and query samples of a finished run. Returns the number of metric rows."""
    from grc.models import DbHealthMetric
    if not run.finished_at and not run.started_at:
        return 0
    ts = run.finished_at or run.started_at
    n = 0
    for r in run.results or []:
        v = _num(r.get("value"))
        if v is not None and r.get("key"):
            db.add(DbHealthMetric(tenant_id=run.tenant_id, connection_id=run.connection_id, key=str(r["key"])[:60],
                                  ts=ts, value=v))
            n += 1
        if r.get("key") == "top_queries":
            _record_queries(db, run, ts, (r.get("detail") or {}).get("queries") or [])
    db.commit()
    return n


def _record_queries(db: Session, run, ts: datetime, queries: List[Dict[str, Any]]) -> None:
    from grc.models import DbHealthQueryStat as S
    rows = {}
    for q in queries:
        qid = q.get("query_id") if q.get("query_id") is not None else q.get("queryid")
        if qid is not None and str(qid).strip():
            rows[str(qid)[:100]] = q
    if not rows:
        return
    prev = {p.query_id: p for p in db.query(S).filter(S.connection_id == run.connection_id, S.query_id.in_(list(rows)),
                                                       S.ts < ts)
            .order_by(S.query_id, S.ts.desc()).distinct(S.query_id).all()}
    for qid, q in rows.items():
        calls, total = _num(q.get("calls")), _num(q.get("total_ms"))
        p = prev.get(qid)
        if p is None or calls is None or total is None:
            d_calls = d_ms = 0.0                       # first sample is the baseline
        elif calls >= (p.calls or 0) and total >= (p.total_ms or 0):
            d_calls, d_ms = calls - (p.calls or 0), total - (p.total_ms or 0)
        else:
            d_calls, d_ms = calls, total               # counters were reset (restart / stats reset / plan evicted)
        db.add(S(tenant_id=run.tenant_id, connection_id=run.connection_id, query_id=qid, ts=ts, calls=calls,
                 total_ms=total, mean_ms=_num(q.get("mean_ms")), rows=_num(q.get("rows")),
                 query=(mask(str(q["query"])) or "")[:300] if q.get("query") else None,
                 delta_calls=d_calls, delta_ms=d_ms))
    _record_io(db, run, ts, rows)


def _io_delta(new: Optional[float], old: Optional[float], first: bool) -> Optional[float]:
    if new is None:
        return None
    if first or old is None:
        return 0.0                                     # baseline
    return new - old if new >= old else new            # reset: the counter restarted from zero


def _record_io(db: Session, run, ts: datetime, rows: Dict[str, Dict[str, Any]]) -> None:
    """reads / io_ms per statement (engines that report them), same delta rules as calls / total_ms."""
    from grc.models import DbHealthQueryIo as IO
    rows = {k: q for k, q in rows.items() if _num(q.get("reads")) is not None or _num(q.get("io_ms")) is not None}
    if not rows:
        return
    prev = {p.query_id: p for p in db.query(IO).filter(IO.connection_id == run.connection_id, IO.query_id.in_(list(rows)),
                                                        IO.ts < ts)
            .order_by(IO.query_id, IO.ts.desc()).distinct(IO.query_id).all()}
    for qid, q in rows.items():
        reads, io_ms, p = _num(q.get("reads")), _num(q.get("io_ms")), prev.get(qid)
        db.add(IO(tenant_id=run.tenant_id, connection_id=run.connection_id, query_id=qid, ts=ts, reads=reads, io_ms=io_ms,
                  delta_reads=_io_delta(reads, p.reads if p else None, p is None),
                  delta_io_ms=_io_delta(io_ms, p.io_ms if p else None, p is None)))


def prune(db: Session, tenant_id: int, days: int = 30) -> Dict[str, int]:
    from grc.models import DbHealthMetric, DbHealthQueryIo, DbHealthQueryStat
    from .perf import prune as prune_perf
    cut = datetime.utcnow() - timedelta(days=days)
    out = {"metrics": db.query(DbHealthMetric).filter(DbHealthMetric.tenant_id == tenant_id, DbHealthMetric.ts < cut)
           .delete(synchronize_session=False),
           "query_stats": db.query(DbHealthQueryStat).filter(DbHealthQueryStat.tenant_id == tenant_id,
                                                             DbHealthQueryStat.ts < cut).delete(synchronize_session=False)}
    # perf samples, alert history and query I/O share the retention (not counted in the result)
    db.query(DbHealthQueryIo).filter(DbHealthQueryIo.tenant_id == tenant_id, DbHealthQueryIo.ts < cut).delete(
        synchronize_session=False)
    prune_perf(db, tenant_id, cut)
    db.commit()
    return out


# ── read side ─────────────────────────────────────────────────────────────────

def series(db: Session, connection_id: int, key: str, since: datetime, until: datetime,
           max_points: int = MAX_POINTS) -> List[Tuple[datetime, float]]:
    """Average per bucket, <= max_points (t = bucket start)."""
    from grc.models import DbHealthMetric as M
    b, step = _bucket(M.ts, since, until, max_points)
    rows = (db.query(b.label("b"), func.avg(M.value))
            .filter(M.connection_id == connection_id, M.key == key, M.ts >= since, M.ts <= until)
            .group_by("b").order_by("b").all())
    return [(since + timedelta(seconds=float(i) * step), float(v)) for i, v in rows]


def _pct(new: Optional[float], old: Optional[float]) -> Optional[float]:
    return round((new - old) / old * 100, 1) if new is not None and old else None


ORDERS = ("time", "io", "reads")


def top_queries(db: Session, connection_id: int, since: datetime, until: datetime, limit: int = 20,
                spark: int = 24, order: str = "time") -> Dict[str, Any]:
    """order: time (sum of delta_ms), io (time spent reading) or reads; io_ms / reads are window deltas
    (None when the engine does not report them)."""
    from grc.models import DbHealthQueryIo as IO, DbHealthQueryStat as S
    if order not in ORDERS:
        raise ValueError(f"order must be one of {', '.join(ORDERS)}")
    rng = (S.connection_id == connection_id, S.ts > since, S.ts <= until)
    io_rng = (IO.connection_id == connection_id, IO.ts > since, IO.ts <= until)
    tot_ms, tot_calls = func.sum(S.delta_ms), func.sum(S.delta_calls)
    io_ms, io_reads = func.sum(IO.delta_io_ms), func.sum(IO.delta_reads)
    grand = float(db.query(func.coalesce(tot_ms, 0)).filter(*rng).scalar() or 0)
    if order == "time":
        rows = (db.query(S.query_id, tot_ms, tot_calls).filter(*rng).group_by(S.query_id)
                .order_by(tot_ms.desc(), S.query_id).limit(limit).all())
    else:
        key = io_ms if order == "io" else io_reads
        ranked = [r[0] for r in db.query(IO.query_id).filter(*io_rng).group_by(IO.query_id)
                  .having(key.isnot(None)).order_by(key.desc(), IO.query_id).limit(limit).all()]
        by_id = {r[0]: r for r in db.query(S.query_id, tot_ms, tot_calls).filter(*rng, S.query_id.in_(ranked))
                 .group_by(S.query_id).all()} if ranked else {}
        rows = [by_id[i] for i in ranked if i in by_id]
        if not rows:                               # engine reports no I/O figures: show by time instead
            order = "time"
            rows = (db.query(S.query_id, tot_ms, tot_calls).filter(*rng).group_by(S.query_id)
                    .order_by(tot_ms.desc(), S.query_id).limit(limit).all())
    ids = [r[0] for r in rows]
    io = {qid: (m, r) for qid, m, r in db.query(IO.query_id, io_ms, io_reads).filter(*io_rng, IO.query_id.in_(ids))
          .group_by(IO.query_id).all()} if ids else {}
    text = dict(db.query(S.query_id, S.query).filter(S.connection_id == connection_id, S.query_id.in_(ids))
                .order_by(S.query_id, S.ts.desc()).distinct(S.query_id).all()) if ids else {}
    b, step = _bucket(S.ts, since, until, spark)
    pts: Dict[str, List[float]] = {i: [0.0] * spark for i in ids}
    if ids:
        for qid, i, v in (db.query(S.query_id, b.label("b"), tot_ms).filter(*rng, S.query_id.in_(ids))
                          .group_by(S.query_id, "b").all()):
            pts[qid][int(i)] = round(float(v or 0), 1)
    items = []
    for qid, ms, calls in rows:
        ms, calls = float(ms or 0), float(calls or 0)
        items.append({"query_id": qid, "query": text.get(qid), "calls": int(calls), "total_ms": round(ms, 1),
                      "mean_ms": round(ms / calls, 2) if calls else None,
                      "share_pct": round(ms / grand * 100, 1) if grand else 0.0,
                      "io_ms": round(float(io[qid][0]), 1) if qid in io and io[qid][0] is not None else None,
                      "reads": round(float(io[qid][1]), 1) if qid in io and io[qid][1] is not None else None,
                      "points": [{"t": _iso(since + timedelta(seconds=k * step)), "v": v} for k, v in enumerate(pts[qid])]})
    return {"from": _iso(since), "to": _iso(until), "order": order, "total_ms": round(grand, 1), "items": items}


def _totals(db: Session, connection_id: int, query_id: str, since: datetime, until: datetime) -> Dict[str, Any]:
    from grc.models import DbHealthQueryStat as S
    ms, calls = db.query(func.coalesce(func.sum(S.delta_ms), 0), func.coalesce(func.sum(S.delta_calls), 0)).filter(
        S.connection_id == connection_id, S.query_id == query_id, S.ts > since, S.ts <= until).one()
    ms, calls = float(ms), float(calls)
    return {"calls": int(calls), "total_ms": round(ms, 1), "mean_ms": round(ms / calls, 2) if calls else None}


def query_detail(db: Session, connection_id: int, query_id: str, since: datetime, until: datetime,
                 max_points: int = 200) -> Optional[Dict[str, Any]]:
    """mean_ms / calls per bucket plus the same window one day earlier ("today vs yesterday")."""
    from grc.models import DbHealthQueryStat as S
    last = (db.query(S).filter(S.connection_id == connection_id, S.query_id == query_id)
            .order_by(S.ts.desc()).first())
    if not last:
        return None
    b, step = _bucket(S.ts, since, until, max_points)
    rows = (db.query(b.label("b"), func.sum(S.delta_ms), func.sum(S.delta_calls))
            .filter(S.connection_id == connection_id, S.query_id == query_id, S.ts > since, S.ts <= until)
            .group_by("b").order_by("b").all())
    pts = [{"t": _iso(since + timedelta(seconds=float(i) * step)), "calls": int(c or 0),
            "mean_ms": round(float(ms) / float(c), 2) if c else None} for i, ms, c in rows]
    cur = _totals(db, connection_id, query_id, since, until)
    day = timedelta(days=1)
    prev = _totals(db, connection_id, query_id, since - day, until - day)
    return {"query_id": query_id, "query": last.query, "from": _iso(since), "to": _iso(until), "points": pts,
            "compare": {"current": cur, "previous": prev,
                        "mean_ms_change_pct": _pct(cur["mean_ms"], prev["mean_ms"]),
                        "calls_change_pct": _pct(cur["calls"], prev["calls"])}}
