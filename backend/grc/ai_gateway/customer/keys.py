"""Virtual keys, the tenant they belong to, and the gateway's tenant settings.

A key is ``cvk_<tenant slug>.<43 random url-safe characters>`` (256 bits). The slug in the key is how a call finds
its tenant database (plan §8.23 "tenant from the key"); it is not a secret and grants nothing on its own. Only the
sha256 of the whole key is stored; the key is shown once, at creation. Lookup is by the digest, then a
constant-time comparison of the stored digest.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.orm import Session

from .models import AiGatewayKey

KEY_PREFIX = "cvk_"
_SECRET_BYTES = 32
_KEY_RE = re.compile(r"^cvk_([a-z0-9][a-z0-9_-]{0,39})\.([A-Za-z0-9_-]{40,64})$")

SETTINGS_KEY = "ai_gateway"
RETENTION_DEFAULT, RETENTION_MIN, RETENTION_MAX = 90, 7, 365                    # request log (metadata)
PAYLOAD_RETENTION_DEFAULT, PAYLOAD_RETENTION_MIN, PAYLOAD_RETENTION_MAX = 30, 1, 365   # prompt and reply (§8.24)
# Error-spike alert (owner ruling, shown read-only in Settings)
SPIKE_MIN_REQUESTS, SPIKE_ERROR_RATE, SPIKE_WINDOW_MIN, SPIKE_COOLDOWN_MIN = 20, 0.25, 15, 60
BUDGET_THRESHOLDS = (80, 100)


def new_key(slug: str) -> str:
    return f"{KEY_PREFIX}{slug}.{secrets.token_urlsafe(_SECRET_BYTES)}"


def digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def slug_of(raw: Optional[str]) -> Optional[str]:
    """The tenant slug a well-formed key names, else None."""
    m = _KEY_RE.match(raw or "")
    return m.group(1) if m else None


def display(raw: str) -> Tuple[str, str]:
    """(prefix shown in lists, last four)."""
    head, secret = raw.split(".", 1)
    return f"{head}.{secret[:4]}", raw[-4:]


def bearer(authorization: Optional[str]) -> Optional[str]:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    return authorization[7:].strip() or None


def find(db: Session, raw: str) -> Optional[AiGatewayKey]:
    """The key row for a presented key (any state), or None."""
    d = digest(raw)
    row = db.query(AiGatewayKey).filter(AiGatewayKey.key_hash == d).first()
    return row if row is not None and hmac.compare_digest(row.key_hash, d) else None


def state(k: AiGatewayKey, now: Optional[datetime] = None) -> str:
    if k.revoked_at is not None:
        return "revoked"
    if k.expires_at is not None and k.expires_at <= (now or datetime.utcnow()):
        return "expired"
    return "active"


def open_session(slug: str) -> Optional[Session]:
    """A session on the tenant database a key names, or None when no active tenant has that slug."""
    from grc.db import MasterSession, open_tenant_session
    from grc.models import Tenant
    master = MasterSession()
    try:
        ok = master.query(Tenant.id).filter(Tenant.slug == slug, Tenant.is_active.is_(True)).first() is not None
    finally:
        master.close()
    return open_tenant_session(slug) if ok else None


# ─── tenant settings ─────────────────────────────────────────────────────────

def tenant_row(db: Session):
    from grc.models import Tenant
    return db.query(Tenant).first()


def _days(v: Any, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def settings_of(tenant: Any, key: str = SETTINGS_KEY) -> Dict[str, Any]:
    """capture (prompt and reply, default on), pii_mask (default on for bank tenants), and both retentions.
    key: the tenant-settings entry (the customer gateway's, or capture.SETTINGS_KEY for CAIVA's own calls)."""
    from ..settings import is_bank_tenant
    raw = ((getattr(tenant, "settings", None) or {}) if tenant is not None else {}).get(key)
    raw = raw if isinstance(raw, dict) else {}
    days, pdays = raw.get("retention_days"), raw.get("payload_retention_days")
    return {"capture": raw.get("capture") is not False,
            "pii_mask": raw["pii_mask"] if isinstance(raw.get("pii_mask"), bool) else is_bank_tenant(tenant),
            "retention_days": days if _days(days, RETENTION_MIN, RETENTION_MAX) else RETENTION_DEFAULT,
            "payload_retention_days": pdays if _days(pdays, PAYLOAD_RETENTION_MIN, PAYLOAD_RETENTION_MAX)
            else PAYLOAD_RETENTION_DEFAULT}


def save_settings(tenant: Any, capture: bool, pii_mask: bool, retention_days: int,
                  payload_retention_days: int, key: str = SETTINGS_KEY) -> Dict[str, Any]:
    if not _days(retention_days, RETENTION_MIN, RETENTION_MAX):
        raise ValueError(f"Keep the request log for {RETENTION_MIN} to {RETENTION_MAX} days.")
    if not _days(payload_retention_days, PAYLOAD_RETENTION_MIN, PAYLOAD_RETENTION_MAX):
        raise ValueError(f"Keep prompts and replies for {PAYLOAD_RETENTION_MIN} to {PAYLOAD_RETENTION_MAX} days.")
    value = {"capture": bool(capture), "pii_mask": bool(pii_mask), "retention_days": retention_days,
             "payload_retention_days": payload_retention_days}
    tenant.settings = {**(tenant.settings or {}), key: value}    # a new dict: JSON columns track reassignment
    return value
