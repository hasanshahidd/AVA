"""AI provider keys found on PCs: storing what the agent and the agentless scan report, and matching them to the
bank's provider accounts (AI Gateway > Providers).

The contract with both readers: a key never leaves the PC. Each item carries fp = the first 32 hex characters of the
SHA-256 of the key (UTF-8, surrounding whitespace and quotes stripped) and hint = its last 4 characters. A push is
the full current set for one host from one origin: places that origin no longer reports get gone_at."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from .models import AiKeySighting

PROVIDERS = ("openai", "anthropic", "google", "azure_openai", "groq", "xai", "mistral", "huggingface", "openrouter",
             "other")
KINDS = ("env", "file")
SCOPES = ("user", "machine")
ORIGINS = ("agent", "agentless")
MAX_ITEMS = 500
MAX_WHERE = 500
MAX_USER = 128
MAX_APP = 80
_FP = re.compile(r"^[0-9a-f]{32}$")
# a key itself in a text field: a known key prefix, or a long run mixing upper case, lower case and digits (hex
# hashes and GUIDs in paths, one case only, pass). A prefix inside a word ("task-manager-app") is not a key.
_PREFIXED = re.compile(r"(?<![A-Za-z0-9])(sk-|sk_|gsk_|xai-|hf_|AIza|pk-|rk-)[A-Za-z0-9_\-]{12,}")
_RUN = re.compile(r"[A-Za-z0-9_\-]{32,}")


class InvalidSightings(ValueError):
    """A push that breaks the contract; the message is safe to show."""


def fingerprint(key: str) -> str:
    """fp of a key exactly as the readers compute it."""
    return hashlib.sha256(key.strip().strip("'\"").strip().encode("utf-8")).hexdigest()[:32]


def _secretish(value: str) -> bool:
    if _PREFIXED.search(value):
        return True
    return any(re.search(r"[a-z]", r) and re.search(r"[A-Z]", r) and re.search(r"[0-9]", r) for r in _RUN.findall(value))


def _text(item: Dict[str, Any], name: str, cap: int, required: bool = False) -> Optional[str]:
    value = item.get(name)
    if value is None or value == "":
        if required:
            raise InvalidSightings(f"Each item needs {name}.")
        return None
    if not isinstance(value, str) or len(value) > cap:
        raise InvalidSightings(f"{name} is text of at most {cap} characters.")
    return value


def checked(items: Any) -> List[Dict[str, Any]]:
    """The items, checked against the contract. Raises InvalidSightings on the first item that breaks it."""
    if not isinstance(items, list):
        raise InvalidSightings("items is a list.")
    if len(items) > MAX_ITEMS:
        raise InvalidSightings(f"At most {MAX_ITEMS} items per push.")
    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise InvalidSightings("Each item is an object.")
        if any(isinstance(v, str) and len(v) > 4 and _secretish(v) for v in item.values()):
            raise InvalidSightings("An item looks like it holds a key: only the fingerprint and last 4 characters may be sent.")
        fp, hint = item.get("fp"), item.get("hint")
        if not isinstance(fp, str) or not _FP.match(fp):
            raise InvalidSightings("fp is 32 lower-case hex characters.")
        if hint is not None and (not isinstance(hint, str) or len(hint) > 4):
            raise InvalidSightings("hint is at most the last 4 characters of the key.")
        if item.get("provider") not in PROVIDERS:
            raise InvalidSightings(f"provider is one of {', '.join(PROVIDERS)}.")
        if item.get("kind") not in KINDS:
            raise InvalidSightings("kind is env or file.")
        scope = item.get("scope")
        if scope is not None and scope not in SCOPES:
            raise InvalidSightings("scope is user or machine.")
        out.append({"provider": item["provider"], "fp": fp, "hint": hint or None, "kind": item["kind"],
                    "where": _text(item, "where", MAX_WHERE, required=True), "scope": scope,
                    "os_user": _text(item, "user", MAX_USER), "app": _text(item, "app", MAX_APP)})
    return out


def bank_fps(db: Session, tenant_id: int) -> Dict[str, Any]:
    """fp -> the provider account (AI model connection) whose saved key has it."""
    from grc.config import get_openai_api_key
    from grc.modules.ai_models.models import CAIVA_SOURCE, AiModelConnection as C
    out = {c.key_fp: c for c in db.query(C).filter(C.tenant_id == tenant_id, C.key_fp.isnot(None))}
    server_key = get_openai_api_key()
    own = db.query(C).filter(C.tenant_id == tenant_id, C.source == CAIVA_SOURCE).first() if server_key else None
    if own is not None:   # CAIVA's own key (1A) is named as such, even when an account here holds a copy of it
        out[fingerprint(server_key)] = own
    return out


def _naive_utc(at: Optional[datetime]) -> datetime:
    if at is None:
        return datetime.utcnow()
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


def store_sightings(db: Session, tenant_id: int, host_asset_id: int, items: List[dict], origin: str,
                    scanned_at: datetime | None = None) -> dict:
    """Store the full current set of keys one origin ("agent" or "agentless") found on one host. Places reported
    before by the same origin and missing now get gone_at; a place seen again is current again. Commits.
    Returns {"stored", "gone", "matched"}. Raises InvalidSightings (nothing is stored then)."""
    if origin not in ORIGINS:
        raise InvalidSightings("origin is agent or agentless.")
    rows = checked(items)
    now = min(_naive_utc(scanned_at), datetime.utcnow())     # a PC clock ahead of ours never dates a place ahead
    have = {(s.fp, s.kind, s.where): s for s in db.query(AiKeySighting).filter(
        AiKeySighting.tenant_id == tenant_id, AiKeySighting.host_asset_id == host_asset_id)}
    seen = set()
    for r in rows:
        k = (r["fp"], r["kind"], r["where"])
        if k in seen:
            continue
        seen.add(k)
        s = have.get(k)
        if s is None:
            s = AiKeySighting(tenant_id=tenant_id, host_asset_id=host_asset_id, first_seen=now, **r, origin=origin,
                              last_seen=now)
            db.add(s)
            have[k] = s
            continue
        for name, value in r.items():
            setattr(s, name, value)
        s.origin, s.last_seen, s.gone_at = origin, max(now, s.last_seen or now), None
    gone = 0
    for k, s in have.items():
        if k not in seen and s.origin == origin and s.gone_at is None:
            s.gone_at = now
            gone += 1
    fps = bank_fps(db, tenant_id)
    db.commit()
    return {"stored": len(seen), "gone": gone, "matched": len({fp for fp, _, _ in seen if fp in fps})}
