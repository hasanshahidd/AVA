"""OTLP ingest keys, the user hash and the tenant settings of AI Observability.

A key is ``cok_<tenant slug>.<43 random url-safe characters>`` (256 bits), the gateway's key model with its own
prefix: the slug finds the tenant database, only the sha256 of the whole key is stored, the key is shown once.
Exporters send it as ``Authorization: Bearer <key>`` or ``Authorization: Basic base64(<anything>:<key>)``
(collectors that only speak basic auth).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
from fnmatch import fnmatchcase
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from .models import AiObsKey

KEY_PREFIX = "cok_"
_KEY_RE = re.compile(r"^cok_([a-z0-9][a-z0-9_-]{0,39})\.([A-Za-z0-9_-]{40,64})$")
SETTINGS_KEY = "ai_observability"
RETENTION_DEFAULT, RETENTION_MIN, RETENTION_MAX = 90, 7, 365
PAYLOAD_RETENTION_DEFAULT, PAYLOAD_RETENTION_MIN, PAYLOAD_RETENTION_MAX = 30, 1, 365
DEFAULT_RPM = 600                 # export batches per key per minute
RISKY_TOOLS_DEFAULT = ["Bash", "PowerShell", "shell", "run_terminal_cmd", "execute_command", "terminal", "Write",
                       "Edit", "MultiEdit", "NotebookEdit", "write_file", "edit_file", "create_file", "delete_file",
                       "str_replace_editor"]


def new_key(slug: str) -> str:
    return f"{KEY_PREFIX}{slug}.{secrets.token_urlsafe(32)}"


def digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def display(raw: str) -> Tuple[str, str]:
    head, secret = raw.split(".", 1)
    return f"{head}.{secret[:4]}", raw[-4:]


def presented(authorization: Optional[str]) -> Optional[str]:
    """The key in an Authorization header (Bearer, or Basic with the key as the password), else None."""
    if not authorization:
        return None
    scheme, _, value = authorization.strip().partition(" ")
    value = value.strip()
    if scheme.lower() == "bearer":
        raw = value
    elif scheme.lower() == "basic":
        try:
            decoded = base64.b64decode(value, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return None
        raw = decoded.rpartition(":")[2]
    else:
        return None
    return raw if _KEY_RE.match(raw) else None


def slug_of(raw: str) -> str:
    return _KEY_RE.match(raw).group(1)


def find(db: Session, raw: str) -> Optional[AiObsKey]:
    """The active key row for a presented key, or None (unknown and revoked look the same)."""
    d = digest(raw)
    row = db.query(AiObsKey).filter(AiObsKey.key_hash == d).first()
    if row is None or not hmac.compare_digest(row.key_hash, d) or row.revoked_at is not None:
        return None
    return row


def user_hash(tenant_id: int, value: Optional[str]) -> Optional[str]:
    """Salted hash of an e-mail / account id (the raw value is never stored). None without a server secret."""
    secret = os.environ.get("SESSION_SECRET")
    if not value or not secret:
        return None
    key = hashlib.sha256(f"ai-obs-user|{secret}".encode()).digest()
    return hmac.new(key, f"{tenant_id}|{value.strip().lower()}".encode(), hashlib.sha256).hexdigest()[:16]


# ─── tenant settings ─────────────────────────────────────────────────────────

def tenant_row(db: Session):
    from grc.models import Tenant
    return db.query(Tenant).first()


def _days(v: Any, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _strs(v: Any, n: int = 200) -> List[str]:
    return [s.strip()[:200] for s in v if isinstance(s, str) and s.strip()][:n] if isinstance(v, list) else []


def default_rules() -> Dict[str, Any]:
    return {"model_allowlist": {"enabled": False, "models": []},
            "risky_tools": {"enabled": True, "tools": list(RISKY_TOOLS_DEFAULT)},
            "data_leak": {"enabled": True},
            "budget": {"enabled": False, "usd_per_month": None},
            "ai_service": {"enabled": True, "approved": []}}      # network watch; an empty list = off


def rules_of(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    out = default_rules()
    m = raw.get("model_allowlist") or {}
    out["model_allowlist"] = {"enabled": m.get("enabled") is True, "models": _strs(m.get("models"))}
    t = raw.get("risky_tools") or {}
    out["risky_tools"] = {"enabled": t.get("enabled") is not False,
                          "tools": _strs(t.get("tools")) if isinstance(t.get("tools"), list) else list(RISKY_TOOLS_DEFAULT)}
    out["data_leak"] = {"enabled": (raw.get("data_leak") or {}).get("enabled") is not False}
    b = raw.get("budget") or {}
    usd = b.get("usd_per_month")
    out["budget"] = {"enabled": b.get("enabled") is True,
                     "usd_per_month": float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) and usd > 0 else None}
    a = raw.get("ai_service") or {}
    from .net_usage import AI_SERVICES
    out["ai_service"] = {"enabled": a.get("enabled") is not False,
                         "approved": [s for s in dict.fromkeys(_strs(a.get("approved"))) if s in AI_SERVICES]}
    return out


def settings_of(tenant: Any) -> Dict[str, Any]:
    """capture_text (prompt / reply / tool text, default OFF), pii_mask (default on for bank tenants), both
    retentions and the governance rules."""
    from grc.ai_gateway.settings import is_bank_tenant
    raw = ((getattr(tenant, "settings", None) or {}) if tenant is not None else {}).get(SETTINGS_KEY)
    raw = raw if isinstance(raw, dict) else {}
    days, pdays = raw.get("retention_days"), raw.get("payload_retention_days")
    return {"capture_text": raw.get("capture_text") is True,
            "pii_mask": raw["pii_mask"] if isinstance(raw.get("pii_mask"), bool) else is_bank_tenant(tenant),
            "retention_days": days if _days(days, RETENTION_MIN, RETENTION_MAX) else RETENTION_DEFAULT,
            "payload_retention_days": pdays if _days(pdays, PAYLOAD_RETENTION_MIN, PAYLOAD_RETENTION_MAX)
            else PAYLOAD_RETENTION_DEFAULT,
            "rules": rules_of(raw.get("rules"))}


def save_settings(tenant: Any, value: Dict[str, Any]) -> Dict[str, Any]:
    if not _days(value.get("retention_days"), RETENTION_MIN, RETENTION_MAX):
        raise ValueError(f"Keep telemetry for {RETENTION_MIN} to {RETENTION_MAX} days.")
    if not _days(value.get("payload_retention_days"), PAYLOAD_RETENTION_MIN, PAYLOAD_RETENTION_MAX):
        raise ValueError(f"Keep captured text for {PAYLOAD_RETENTION_MIN} to {PAYLOAD_RETENTION_MAX} days.")
    clean = {"capture_text": value.get("capture_text") is True, "pii_mask": value.get("pii_mask") is True,
             "retention_days": value["retention_days"], "payload_retention_days": value["payload_retention_days"],
             "rules": rules_of(value.get("rules"))}
    tenant.settings = {**(tenant.settings or {}), SETTINGS_KEY: clean}    # a new dict: JSON columns track reassignment
    return clean


def model_allowed(model: str, patterns: List[str]) -> bool:
    """Case-insensitive match against the allow-list; '*' wildcards allowed (claude-*)."""
    m = model.lower()
    return any(fnmatchcase(m, p.lower()) for p in patterns)
