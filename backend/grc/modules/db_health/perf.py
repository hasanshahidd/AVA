"""Performance samples (PerformanceMonitor / DBA Dash style): CPU, memory, sessions, threads, I/O, waits.

An engine supports it with
  perf(target) -> {"gauges": {PerfPoint field: value}, "counters": {name: cumulative},
                   "waits": {type: cumulative ms | sessions now} | None, "waits_cumulative": bool}
  PERF_SUPPORTS = {"cpu": bool, "memory": bool, "waits": bool, "io": bool, "sessions": bool}
Counter names: read_bytes, write_bytes, reads, writes, read_ms, write_ms, xacts, deadlocks, exec_ms,
cache_req, cache_miss (and cpu_idle / cpu_total from hostmetrics). Extra gauges: blocked, blocked_wait_s, bp_mb,
cache_hit_pct, cpu_host. Engines without CPU / memory over SQL get them from hostmetrics (host login or local). Rates come from the previous
stored sample's raw counters; a counter that went down (restart / stats reset) gives no rate for that sample.
Raw counters are stored in DbHealthPerf.raw and never leave this module.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from .metrics import _bucket, _iso, _num, window

logger = logging.getLogger(__name__)

MIN_INTERVAL_S = 10
MAX_POINTS = 300
TOP_WAITS = 8
RANGES = ("1h", "6h", "24h", "7d")
FIELDS = ("cpu_sql", "cpu_other", "mem_used_pct", "mem_used_mb", "mem_total_mb", "active_sessions", "total_sessions",
          "threads_used", "threads_max", "read_mb_s", "write_mb_s", "read_lat_ms", "write_lat_ms", "iops", "tps")
# Served from DbHealthPerfExt (new table: no ALTER on existing tenant databases).
EXT_FIELDS = ("blocked", "blocked_wait_s", "deadlocks_min", "bp_mb", "cache_hit_pct", "exec_ms_s", "cpu_host")
NO_SUPPORT = {"cpu": False, "memory": False, "waits": False, "io": False, "sessions": False}
MB = 1024 * 1024


def _engine(conn):
    from .service import ENGINES
    return ENGINES.get(conn.integration_type)


def supports(conn) -> Dict[str, bool]:
    mod = _engine(conn)
    return {**NO_SUPPORT, **(getattr(mod, "PERF_SUPPORTS", None) or {})} if mod is not None and hasattr(mod, "perf") \
        else dict(NO_SUPPORT)


class PerfUnsupported(ValueError):
    """The engine has no performance collector (422), as opposed to a refused / blocked target."""


# Failed sample attempts per connection (monotonic time): a target that is down or refuses the login is not
# contacted again for FAIL_BACKOFF_S, so an open "Live" drawer cannot hammer it (account lockout policies).
# ponytail: per worker process; move to Redis if several API workers serve the same tenant.
FAIL_BACKOFF_S = 60
_FAILED: Dict[int, float] = {}


def latest(db: Session, connection_id: int, with_raw: bool = True):
    from sqlalchemy.orm import defer
    from grc.models import DbHealthPerf as P
    q = db.query(P).filter(P.connection_id == connection_id)
    if not with_raw:
        q = q.options(defer(P.raw))
    return q.order_by(P.ts.desc(), P.id.desc()).first()


def _delta(new: Dict[str, Any], old: Dict[str, Any], key: str) -> Optional[float]:
    a, b = _num(new.get(key)), _num(old.get(key))
    if a is None or b is None or a < b:            # missing, or counter reset: no rate this time
        return None
    return a - b


def compute(data: Dict[str, Any], prev_raw: Optional[Dict[str, Any]], dt: Optional[float]) -> Dict[str, Any]:
    """Gauges + rates from cumulative counters -> {field: value, ..., "waits": {...} | None, "raw": {...}}."""
    gauges = data.get("gauges") or {}
    out: Dict[str, Any] = {f: _num(gauges.get(f)) for f in FIELDS}
    ext: Dict[str, Any] = {f: _num(gauges.get(f)) for f in ("blocked", "blocked_wait_s", "bp_mb", "cache_hit_pct", "cpu_host")}
    cnt = {k: _num(v) for k, v in (data.get("counters") or {}).items()}
    waits = {str(k)[:120]: _num(v) for k, v in (data.get("waits") or {}).items() if _num(v) is not None}
    cumulative = bool(data.get("waits_cumulative"))
    raw = {"counters": cnt, "waits": waits if cumulative else {}}
    old = (prev_raw or {}).get("counters") or {}
    ok = bool(prev_raw) and dt is not None and dt > 0
    d = {k: _delta(cnt, old, k) if ok else None for k in ("read_bytes", "write_bytes", "reads", "writes", "read_ms",
                                                          "write_ms", "xacts", "deadlocks", "exec_ms", "cache_req",
                                                          "cache_miss", "cpu_idle", "cpu_total")}

    def rate(v, scale=1.0):
        return round(v / dt / scale, 3) if v is not None else None

    out["read_mb_s"] = out["read_mb_s"] if out["read_mb_s"] is not None else rate(d["read_bytes"], MB)
    out["write_mb_s"] = out["write_mb_s"] if out["write_mb_s"] is not None else rate(d["write_bytes"], MB)
    ios = None if None in (d["reads"], d["writes"]) else d["reads"] + d["writes"]
    out["iops"] = out["iops"] if out["iops"] is not None else rate(ios)
    if out["read_lat_ms"] is None and d["read_ms"] is not None and d["reads"]:
        out["read_lat_ms"] = round(d["read_ms"] / d["reads"], 3)
    if out["write_lat_ms"] is None and d["write_ms"] is not None and d["writes"]:
        out["write_lat_ms"] = round(d["write_ms"] / d["writes"], 3)
    out["tps"] = out["tps"] if out["tps"] is not None else rate(d["xacts"])
    ext["deadlocks_min"] = round(d["deadlocks"] / dt * 60, 3) if d["deadlocks"] is not None else None
    ext["exec_ms_s"] = rate(d["exec_ms"])
    if ext["cache_hit_pct"] is None and d["cache_req"] and d["cache_miss"] is not None:
        ext["cache_hit_pct"] = round(max(0.0, 100.0 * (1 - d["cache_miss"] / d["cache_req"])), 2)
    if ext["cpu_host"] is None and d["cpu_total"] and d["cpu_idle"] is not None:
        ext["cpu_host"] = round(max(0.0, min(100.0, 100.0 * (1 - d["cpu_idle"] / d["cpu_total"]))), 1)
    # engine without its own CPU figure: the host's total CPU is shown as "other / host"
    if out["cpu_sql"] is None and out["cpu_other"] is None and ext["cpu_host"] is not None:
        out["cpu_other"] = ext["cpu_host"]
    if out["mem_used_pct"] is None and out["mem_used_mb"] is not None and out["mem_total_mb"]:
        out["mem_used_pct"] = round(out["mem_used_mb"] / out["mem_total_mb"] * 100, 1)
    if data.get("waits") is None:
        out["waits"] = None
    elif cumulative:
        ow = (prev_raw or {}).get("waits") or {}
        out["waits"] = None if not ok else {k: round((v - ow[k]) / dt, 3) for k, v in waits.items()
                                            if _num(ow.get(k)) is not None and v > ow[k]}   # reset / idle: left out
    else:
        out["waits"] = waits
    out["raw"] = raw
    out["ext"] = ext
    return out


def sample(db: Session, conn, target=None, now: Optional[datetime] = None):
    """Collect one sample (read-only) and store it. Rate limited: a sample newer than MIN_INTERVAL_S is
    returned as is, without connecting. Raises ValueError when the engine has no perf collector."""
    from grc.models import DbHealthPerf
    import time as _time
    mod = _engine(conn)
    if mod is None or not hasattr(mod, "perf"):
        raise PerfUnsupported(f"performance samples are not available for {conn.integration_type}")
    now = now or datetime.utcnow()
    prev = latest(db, conn.id)
    if prev is not None and (now - prev.ts).total_seconds() < MIN_INTERVAL_S:
        return prev
    own = target is None
    if own:
        failed = _FAILED.get(conn.id)
        if failed is not None and _time.monotonic() - failed < FAIL_BACKOFF_S:
            raise RuntimeError(f"the last attempt failed; retrying in at most {FAIL_BACKOFF_S} s")
        from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
        from .service import guard
        try:
            creds = resolve_credentials_for_connection(conn)
            guard(conn, creds)                         # SSRF guard before any new connect
            target = mod.connect(creds)
        except Exception:
            _FAILED[conn.id] = _time.monotonic()
            raise
    try:
        data = mod.perf(target)
    except Exception:
        if own:
            _FAILED[conn.id] = _time.monotonic()
        raise
    finally:
        if own:
            target.close()
    _FAILED.pop(conn.id, None)
    source = None
    if not supports(conn)["cpu"]:                      # PostgreSQL, MySQL ...: CPU / memory from the host
        from . import hostmetrics
        try:
            from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
            host = hostmetrics.collect(db, conn, resolve_credentials_for_connection(conn))
        except Exception:  # noqa: BLE001
            host = None
        if host:
            source = host["source"]
            g = data.setdefault("gauges", {})
            for k, val in host["gauges"].items():
                if g.get(k) is None:
                    g[k] = val
            data.setdefault("counters", {}).update(host["counters"])
    dt = (now - prev.ts).total_seconds() if prev is not None else None
    v = compute(data, prev.raw if prev is not None else None, dt)
    ext = v.pop("ext")
    row = DbHealthPerf(tenant_id=conn.tenant_id, connection_id=conn.id, ts=now, raw=v.pop("raw"), **v)
    db.add(row)
    db.flush()
    from grc.models import DbHealthPerfExt
    db.add(DbHealthPerfExt(perf_id=row.id, tenant_id=conn.tenant_id, connection_id=conn.id, ts=now,
                           data={**ext, "host_source": source}))
    db.commit()
    from . import perfalerts
    perfalerts.evaluate(db, conn, now)             # never raises
    return row


def ext_of(db: Session, perf_ids: List[int]) -> Dict[int, Dict[str, Any]]:
    from grc.models import DbHealthPerfExt
    if not perf_ids:
        return {}
    return {e.perf_id: (e.data or {}) for e in db.query(DbHealthPerfExt).filter(DbHealthPerfExt.perf_id.in_(perf_ids)).all()}


def after_run(db: Session, conn, target) -> None:
    """Hook at the end of a normal run, on the still-open target. Never raises."""
    mod = _engine(conn)
    if mod is None or not hasattr(mod, "perf"):
        return
    try:
        sample(db, conn, target)
    except Exception:  # noqa: BLE001 - perf sampling never fails the run
        db.rollback()
        logger.exception("db health perf sample failed for connection %s", conn.id)


def point(p, ext: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """PerfPoint (no raw counters, no waits) with the extra metrics."""
    e = ext or {}
    return {"t": _iso(p.ts), **{f: (round(getattr(p, f), 3) if getattr(p, f) is not None else None) for f in FIELDS},
            **{f: _num(e.get(f)) for f in EXT_FIELDS}}


def _avg(vals: List[Optional[float]]) -> Optional[float]:
    v = [x for x in vals if x is not None]
    return round(sum(v) / len(v), 3) if v else None


def series(db: Session, conn, range_: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    from grc.models import DbHealthPerf as P, DbHealthQueryStat as S
    from .metrics import series as metric_series
    if range_ not in RANGES:
        raise ValueError(f"range must be one of {', '.join(RANGES)}")
    since, until = window(range_, now)
    # ponytail: buckets in Python (waits JSON); 7d at one sample / 10 s is ~60k rows; move to SQL if that hurts
    from sqlalchemy.orm import defer
    rows = (db.query(P).options(defer(P.raw)).filter(P.connection_id == conn.id, P.ts >= since, P.ts <= until)
            .order_by(P.ts, P.id).all())
    step = (until - since).total_seconds() / MAX_POINTS
    buckets: Dict[int, List[Any]] = {}
    for r in rows:
        buckets.setdefault(min(int((r.ts - since).total_seconds() // step), MAX_POINTS - 1), []).append(r)
    exts = ext_of(db, [r.id for r in rows])
    points, wait_pts, totals = [], [], {}
    for i in sorted(buckets):
        grp, t = buckets[i], _iso(since + timedelta(seconds=i * step))
        points.append({"t": t, **{f: _avg([getattr(r, f) for r in grp]) for f in FIELDS},
                       **{f: _avg([_num(exts.get(r.id, {}).get(f)) for r in grp]) for f in EXT_FIELDS}})
        types = {k for r in grp for k in (r.waits or {})}
        if any(r.waits is not None for r in grp):
            w = {k: round(sum((r.waits or {}).get(k, 0) for r in grp) / len(grp), 3) for k in types}
            for k, v in w.items():
                totals[k] = totals.get(k, 0) + v
            wait_pts.append((t, w))
    top = [k for k, _ in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_WAITS]]
    wpoints = []
    for t, w in wait_pts:
        p = {"t": t, **{k: w.get(k, 0) for k in top}}
        if len(totals) > len(top):
            p["Other"] = round(sum(v for k, v in w.items() if k not in top), 3)
        wpoints.append(p)
    units = getattr(_engine(conn), "PERF_WAITS_UNIT", "ms_per_s")
    b, qstep = _bucket(S.ts, since, until, MAX_POINTS)
    qms = (db.query(b.label("b"), func.sum(S.delta_ms)).filter(S.connection_id == conn.id, S.ts > since, S.ts <= until)
           .group_by("b").order_by("b").all())
    src = next((exts[r.id].get("host_source") for r in reversed(rows) if exts.get(r.id, {}).get("host_source")), None)
    return {"range": range_, "supported": supports(conn), "host_source": src, "points": points,
            "waits": {"types": top + (["Other"] if len(totals) > len(top) else []), "units": units,
                      "points": wpoints},
            "blocking": [{"t": _iso(t), "v": round(v, 3)} for t, v in metric_series(db, conn.id, "blocking", since, until,
                                                                                    MAX_POINTS)],
            "query_ms": [{"t": _iso(since + timedelta(seconds=float(i) * qstep)), "v": round(float(v or 0), 1)}
                         for i, v in qms]}


def prune(db: Session, tenant_id: int, cut: datetime) -> Dict[str, int]:
    from grc.models import DbHealthAlert, DbHealthPerf, DbHealthPerfExt
    db.query(DbHealthPerfExt).filter(DbHealthPerfExt.tenant_id == tenant_id, DbHealthPerfExt.ts < cut).delete(
        synchronize_session=False)
    return {"perf": db.query(DbHealthPerf).filter(DbHealthPerf.tenant_id == tenant_id, DbHealthPerf.ts < cut)
            .delete(synchronize_session=False),
            "alerts": db.query(DbHealthAlert).filter(DbHealthAlert.tenant_id == tenant_id, DbHealthAlert.ts < cut)
            .delete(synchronize_session=False)}
