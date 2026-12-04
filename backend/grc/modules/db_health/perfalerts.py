"""Alerts on performance samples ("CPU above 90 % for 5 minutes"), PMM / DBA Dash style.

Rules live in the login's settings: perf_alerts = [{"metric", "op": ">" | "<", "value", "minutes"}].
After every stored sample each rule is evaluated over its window: it fires when there are at least two samples
in the window and every one breaches; it recovers when the window has samples and none breaches. The state is
the newest alert-history row for that rule, so a restart never re-sends. Delivery, channels and history are the
same as for health-check alerts (alerts.deliver).
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

MAX_RULES = 10


def _cpu(p, e) -> Optional[float]:
    if p.cpu_sql is None and p.cpu_other is None:
        return e.get("cpu_host")
    return (p.cpu_sql or 0) + (p.cpu_other or 0)


# metric -> (label, unit, value of one sample (DbHealthPerf row, ext dict))
METRICS: Dict[str, tuple] = {
    "cpu": ("CPU", "%", _cpu),
    "memory": ("Memory used", "%", lambda p, e: p.mem_used_pct),
    "active_sessions": ("Active sessions", "sessions", lambda p, e: p.active_sessions),
    "blocked": ("Blocked sessions", "sessions", lambda p, e: e.get("blocked")),
    "cache_hit": ("Cache hit", "%", lambda p, e: e.get("cache_hit_pct")),
    "read_latency": ("Read latency", "ms", lambda p, e: p.read_lat_ms),
    "tps": ("Transactions per second", "tps", lambda p, e: p.tps),
}


def validate(rules: Any) -> List[Dict[str, Any]]:
    if not isinstance(rules, list):
        raise ValueError("perf_alerts must be a list")
    if len(rules) > MAX_RULES:
        raise ValueError(f"at most {MAX_RULES} performance alert rules")
    out, seen = [], set()
    for r in rules:
        if not isinstance(r, dict) or r.get("metric") not in METRICS:
            raise ValueError(f"perf_alerts: metric must be one of {', '.join(METRICS)}")
        op = r.get("op") or ">"
        if op not in (">", "<"):
            raise ValueError("perf_alerts: op must be '>' or '<'")
        try:
            value, minutes = float(r.get("value")), int(r.get("minutes") or 5)
        except (TypeError, ValueError):
            raise ValueError("perf_alerts: value and minutes must be numbers")
        if not math.isfinite(value) or value < 0 or not 1 <= minutes <= 120:
            raise ValueError("perf_alerts: value must be >= 0 and minutes 1-120")
        key = (r["metric"], op)
        if key in seen:
            raise ValueError("perf_alerts: one rule per metric and direction")
        seen.add(key)
        out.append({"metric": r["metric"], "op": op, "value": value, "minutes": minutes})
    return out


def rule_key(r: Dict[str, Any]) -> str:
    return f"perf:{r['metric']}:{'gt' if r['op'] == '>' else 'lt'}"


def describe(r: Dict[str, Any]) -> str:
    label, unit, _ = METRICS[r["metric"]]
    return f"{label} {'above' if r['op'] == '>' else 'below'} {r['value']:g} {unit} for {r['minutes']} min"


def _last_event(db, conn_id: int, key: str) -> Optional[str]:
    from grc.models import DbHealthAlert
    for a in (db.query(DbHealthAlert).filter(DbHealthAlert.connection_id == conn_id)
              .order_by(DbHealthAlert.id.desc()).limit(200).all()):
        if any(isinstance(c, dict) and c.get("key") == key for c in (a.checks or [])):
            return a.event
    return None


def state(values: List[float], r: Dict[str, Any]) -> Optional[bool]:
    """True = breached over the whole window, False = clear, None = not enough samples to say."""
    breach: Callable[[float], bool] = (lambda v: v > r["value"]) if r["op"] == ">" else (lambda v: v < r["value"])
    if not values:
        return None
    if all(breach(v) for v in values):
        return True if len(values) >= 2 else None
    return False if not any(breach(v) for v in values) else None


def evaluate(db, conn, now: Optional[datetime] = None) -> List[str]:
    """Evaluate every rule of this login; returns the events sent. Never raises."""
    sent: List[str] = []
    try:
        from grc.models import DbHealthPerf as P
        from . import alerts, perf
        from .service import settings
        s = settings(conn)
        rules, cfg = s.get("perf_alerts") or [], s.get("notify") or {}
        if not rules or not any(cfg.get(k) for k in ("emails", "webhook", "slack", "teams", "in_app_user_ids")):
            return sent
        now = now or datetime.utcnow()
        longest = max(r["minutes"] for r in rules)
        from sqlalchemy.orm import defer
        rows = (db.query(P).options(defer(P.raw)).filter(P.connection_id == conn.id, P.ts > now - timedelta(minutes=longest),
                                                         P.ts <= now).order_by(P.ts).all())
        ext = perf.ext_of(db, [r.id for r in rows])
        for r in rules:
            fn = METRICS[r["metric"]][2]
            since = now - timedelta(minutes=r["minutes"])
            vals = [v for v in (fn(p, ext.get(p.id, {})) for p in rows if p.ts > since) if v is not None]
            st = state(vals, r)
            key, last = rule_key(r), _last_event(db, conn.id, rule_key(r))
            if st is True and last != "alert":
                kind = "alert"
            elif st is False and last == "alert":
                kind = "recovered"
            else:
                continue
            label, unit, _ = METRICS[r["metric"]]
            now_v = round(vals[-1], 2)
            head = f"{describe(r)} (now {now_v:g} {unit})" if kind == "alert" else f"{label} back to normal (now {now_v:g} {unit})"
            subject = f"[CAIVA] {conn.connection_name}: {head}"
            body = (f"{conn.connection_name} ({conn.integration_type}, {conn.console_url}): {head}.\n\n"
                    f"Rule: {describe(r)}.\n\nOpen CAIVA > IT Asset > DB & Device Health > Performance for the charts.")
            status = "crit" if kind == "alert" else "ok"
            msg = {"subject": subject, "body": body, "event": kind, "connection_id": conn.id, "connection": conn.connection_name,
                   "status": status, "run_id": None, "checks": [{"key": key, "status": status, "value": now_v}]}
            run = SimpleNamespace(results=[{"key": key, "label": describe(r)}], status=status, error=None, id=None)
            alerts.deliver(db, conn, run, kind, msg, cfg)
            sent.append(kind)
    except Exception:  # noqa: BLE001 - alerting never breaks sampling
        db.rollback()
        logger.exception("db health performance alerts failed for connection %s", getattr(conn, "id", None))
    return sent
