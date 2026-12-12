"""Connector auto-sync timers: how often each connection syncs on its own.

Three levels, the most specific wins: the connection's own timer, then its category's timer,
then the tenant default ("all connectors"). Choices: 5, 15, 30 minutes, 1, 4, 12, 24 hours, or
Off (0). The default is 1 hour, the cadence the old hourly fan-out used, so nothing changes until
an Administrator chooses.

Storage (no schema change): the tenant default and per-category timers live in
Tenant.settings["connector_sync"] = {"default": 60, "categories": {"siem": 15}}, beside the other
tenant settings (risk_telemetry, ...). A connection's own timer lives in its non-secret
provider_config["_sync_interval_minutes"]. `sync_schedule` (a cron string) is NOT reused: every
existing row carries its "0 */4 * * *" default, so "never chosen" could not be told apart from a
real choice, and honouring it would silently move every connector from hourly to 4-hourly.

The beat tick (tasks/connectors.sync_all_active, every minute) dispatches a connection when it is
active, connected / error / pending, not already syncing (a Redis flag with expiry), and due:
its interval has passed since its last attempt. After 3 failures in a row the wait doubles per
further failure, up to 24 hours, so a connection whose credentials fail is not hammered.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

CHOICES = (5, 15, 30, 60, 240, 720, 1440, 0)   # minutes; 0 = Off
DEFAULT_MINUTES = 60
SETTINGS_KEY = "connector_sync"
CONFIG_KEY = "_sync_interval_minutes"
# The categories the scheduler syncs (the same list the old hourly fan-out used).
CATEGORIES = ("ticketing", "siem", "pentest", "collab", "transcribe", "cmdb", "edr", "identity", "directory")
DISPATCH_STATUSES = ("connected", "error", "pending")   # never "deactivated"; NULL (legacy rows) too
BACKOFF_AFTER = 3                 # failures in a row before the wait starts doubling
MAX_WAIT_MINUTES = 24 * 60
RUNNING_TTL = 2 * 60 * 60         # a sync flagged "running" longer than this is presumed dead


# ── settings ────────────────────────────────────────────────────────────────

def config_from_settings(settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    raw = (settings or {}).get(SETTINGS_KEY) or {}
    default = raw.get("default")
    cats = raw.get("categories") or {}
    return {"default": default if default in CHOICES else DEFAULT_MINUTES,
            "categories": {c: v for c, v in cats.items() if c in CATEGORIES and v in CHOICES}}


def load_config(db: Session, tenant_id: int) -> Dict[str, Any]:
    from ...models import Tenant
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return config_from_settings(t.settings if t else None)


def check_minutes(value: Any, what: str) -> int:
    if isinstance(value, bool) or value not in CHOICES:
        raise ValueError(f"{what}: choose one of {', '.join(str(c) for c in CHOICES)} minutes (0 = Off).")
    return int(value)


def validate_config(body: Dict[str, Any]) -> Dict[str, Any]:
    """{"default": minutes, "categories": {category: minutes}}; a category left out inherits the default."""
    unknown = set(body) - {"default", "categories"}
    if unknown:
        raise ValueError(f"Unknown setting(s): {', '.join(sorted(unknown))}")
    cats = body.get("categories") or {}
    if not isinstance(cats, dict):
        raise ValueError("categories must be an object of category: minutes.")
    bad = set(cats) - set(CATEGORIES)
    if bad:
        raise ValueError(f"Unknown category: {', '.join(sorted(bad))}")
    return {"default": check_minutes(body.get("default", DEFAULT_MINUTES), "All connectors"),
            "categories": {c: check_minutes(v, c) for c, v in cats.items() if v is not None}}


# ── per connection ──────────────────────────────────────────────────────────

def override(conn) -> Optional[int]:
    v = (conn.provider_config or {}).get(CONFIG_KEY) if isinstance(conn.provider_config, dict) else None
    return v if v in CHOICES and not isinstance(v, bool) else None


def resolve(conn, cfg: Dict[str, Any]) -> tuple:
    """(minutes, source): connection > category > tenant default. None when the category is not auto-synced."""
    if (conn.category or "") not in CATEGORIES:
        return None, None
    own = override(conn)
    if own is not None:
        return own, "connection"
    if conn.category in cfg["categories"]:
        return cfg["categories"][conn.category], "category"
    return cfg["default"], "default"


def wait_minutes(interval: int, failures: int) -> int:
    if (failures or 0) < BACKOFF_AFTER:
        return interval
    return max(interval, min(interval * 2 ** (failures - BACKOFF_AFTER + 1), MAX_WAIT_MINUTES))


def next_sync_at(conn, interval: Optional[int], last_attempt: Optional[datetime]) -> Optional[datetime]:
    """When the connection is next due; None when Off / not auto-synced. A never-synced connection is due now."""
    if not interval:
        return None
    last = max([t for t in (conn.last_sync_at, last_attempt) if t is not None], default=None)
    if last is None:
        return datetime.utcnow()
    return last + timedelta(minutes=wait_minutes(interval, conn.consecutive_failures or 0))


def last_attempts(db: Session, ids: Iterable[int]) -> Dict[int, datetime]:
    """Newest sync start per connection: a sync that crashed leaves last_sync_at unset, its history row does not."""
    from ...models import SyncHistory
    ids = list(ids)
    if not ids:
        return {}
    return dict(db.query(SyncHistory.connection_id, func.max(SyncHistory.started_at))
                .filter(SyncHistory.connection_id.in_(ids)).group_by(SyncHistory.connection_id).all())


def view(conn, cfg: Dict[str, Any], last_attempt: Optional[datetime]) -> Dict[str, Any]:
    minutes, source = resolve(conn, cfg)
    nxt = next_sync_at(conn, minutes, last_attempt)
    return {"interval_minutes": minutes, "source": source, "override_minutes": override(conn),
            "next_sync_at": nxt.isoformat() if nxt else None,
            "last_sync_at": conn.last_sync_at.isoformat() if conn.last_sync_at else None,
            "last_status": conn.last_sync_status,
            "last_ok": None if not conn.last_sync_status else conn.last_sync_status == "success"}


def views(db: Session, tenant_id: int, conns: List[Any]) -> Dict[int, Dict[str, Any]]:
    cfg = load_config(db, tenant_id)
    lasts = last_attempts(db, [c.id for c in conns])
    return {c.id: view(c, cfg, lasts.get(c.id)) for c in conns}


# ── scheduler ───────────────────────────────────────────────────────────────

def due_connections(db: Session, tenant_id: int, now: datetime) -> List[int]:
    from ...models import IntegrationConnection
    rows = (db.query(IntegrationConnection)
            .filter(IntegrationConnection.tenant_id == tenant_id,
                    IntegrationConnection.is_active.is_(True),
                    IntegrationConnection.category.in_(CATEGORIES),
                    # the native help desk anchor is in-process, not a pollable provider
                    IntegrationConnection.integration_type.is_distinct_from("native_helpdesk"))
            .all())
    rows = [c for c in rows if c.status is None or c.status in DISPATCH_STATUSES]
    cfg = load_config(db, tenant_id)
    lasts = last_attempts(db, [c.id for c in rows])
    out = []
    for c in rows:
        nxt = next_sync_at(c, resolve(c, cfg)[0], lasts.get(c.id))
        if nxt is not None and nxt <= now:
            out.append(c.id)
    return out


def redis_client():
    try:
        import redis
        from ...config import REDIS_URL
        return redis.Redis.from_url(REDIS_URL, socket_timeout=3)
    except Exception:  # noqa: BLE001
        return None


def _key(slug: str, connector_id: int) -> str:
    return f"connectors:sync_running:{slug}:{connector_id}"


def claim(r, slug: str, connector_id: int) -> bool:
    """Flag the connection as syncing; False when a sync is already queued or running."""
    if r is None:
        return True
    try:
        return bool(r.set(_key(slug, connector_id), "1", nx=True, ex=RUNNING_TTL))
    except Exception:  # noqa: BLE001 - Redis down: dispatch unguarded rather than never
        return True


def mark_running(r, slug: str, connector_id: int) -> None:
    try:
        if r is not None:
            r.set(_key(slug, connector_id), "1", ex=RUNNING_TTL)
    except Exception:  # noqa: BLE001
        pass


def release(r, slug: str, connector_id: int) -> None:
    try:
        if r is not None:
            r.delete(_key(slug, connector_id))
    except Exception:  # noqa: BLE001
        pass


def dispatch_due(db: Session, slug: str, tenant_id: int, now: datetime, r, send: Callable[[str, int], Any]) -> int:
    """Send every due, not-running connection of one tenant to `send` (run_connector_sync.delay)."""
    sent = 0
    for cid in due_connections(db, tenant_id, now):
        if not claim(r, slug, cid):
            continue
        try:
            send(slug, cid)
            sent += 1
        except Exception:  # noqa: BLE001 - one failed dispatch never stops the rest
            release(r, slug, cid)
            logger.exception("auto-sync: dispatch failed for %s connection %s", slug, cid)
    return sent
