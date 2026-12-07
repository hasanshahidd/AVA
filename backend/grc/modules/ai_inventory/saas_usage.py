"""Cloud AI (SaaS) use by people, not hosts (F13, plan §8.12): identity-provider app grants (Entra, Okta, Google
Workspace) and web-proxy logs, stored per (catalogue key, source, user, day) in grc_ai_saas_usage.

Privacy rules (all enforced here):
  * aggregates only: no URL, prompt or log line is ever stored; evidence is app name, scopes, request count and
    inventory asset ids;
  * users are a keyed pseudonym (HMAC-SHA256 with the app secret, tenant-scoped) unless the tenant opted in to
    names (Tenant.settings["ai_saas_named_users"] is True);
  * rows older than RETENTION_DAYS are deleted by the daily job;
  * the tenant list hides user counts and volume for groups smaller than MIN_GROUP; the per-user list sits behind
    its own permission (assets:ai_governance:view_users).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from .catalogue import entry, match_domain, match_software
from .models import AiSaasUsage

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30
MIN_GROUP = 3
ALL_USERS = "*"                       # an admin granted the app for everyone: not a person
IDENTITY_PROVIDERS = ("entra", "okta", "google_workspace")
_MAX_SCOPES, _MAX_ASSETS = 20, 20


# ─── users ───────────────────────────────────────────────────────────────────

def named_users(db: Session, tenant_id: int) -> bool:
    """Tenant opt-in to store real user names (default off = pseudonyms)."""
    from grc.models import Tenant
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return bool(t and (t.settings or {}).get("ai_saas_named_users") is True)


def user_ref(tenant_id: int, user: Optional[str], named: bool) -> str:
    """The stored user reference: the name (opt-in) or a stable keyed pseudonym. The key is the app secret
    (SESSION_SECRET, as grc.crypto uses it) and the tenant id is in the message, so pseudonyms cannot be
    reversed without the secret or matched across tenants."""
    u = " ".join(str(user or "").split()).lower()[:160]
    if not u:
        return ALL_USERS
    if named:
        return u
    from grc.crypto import _current_secret
    digest = hmac.new(_current_secret().encode("utf-8"), f"ai-saas|{tenant_id}|{u}".encode("utf-8"), hashlib.sha256)
    return "p:" + digest.hexdigest()[:24]


# ─── write ───────────────────────────────────────────────────────────────────

def record_usage(db: Session, tenant_id: int, rows: Iterable[Dict[str, Any]], *, named: Optional[bool] = None) -> int:
    """Upsert aggregates. Each row: key, source, user (None = every user), day (date), and optional bytes, hits,
    assets (inventory ids), app, scopes. Same (key, source, user, day) adds bytes / hits and merges assets;
    app / scopes take the latest. Rows whose key is not in the catalogue are dropped. Flushes, never commits."""
    named = named_users(db, tenant_id) if named is None else named
    merged: Dict[tuple, Dict[str, Any]] = {}
    for r in rows:
        e = entry(r.get("key"))
        day = r.get("day")
        source = str(r.get("source") or "")[:48]
        if e is None or not isinstance(day, date) or not source:
            continue
        k = (e["key"], source, user_ref(tenant_id, r.get("user"), named), day)
        cur = merged.setdefault(k, {"bytes": None, "hits": 0, "assets": set(), "app": None, "scopes": None})
        if r.get("bytes") is not None:
            cur["bytes"] = (cur["bytes"] or 0) + int(r["bytes"])
        cur["hits"] += int(r.get("hits") or 0)
        cur["assets"].update(int(a) for a in r.get("assets") or [] if str(a).isdigit())
        cur["app"] = (str(r["app"])[:200] if r.get("app") else None) or cur["app"]
        if r.get("scopes") is not None:
            cur["scopes"] = sorted({str(s)[:200] for s in r["scopes"]})[:_MAX_SCOPES]
    if not merged:
        return 0
    days = {k[3] for k in merged}
    existing = {(x.catalogue_key, x.source, x.user_ref, x.day): x for x in db.query(AiSaasUsage).filter(
        AiSaasUsage.tenant_id == tenant_id, AiSaasUsage.day.in_(days),
        AiSaasUsage.catalogue_key.in_({k[0] for k in merged})).all()}
    now = datetime.utcnow()
    for (key, source, ref, day), v in merged.items():
        row = existing.get((key, source, ref, day))
        if row is None:
            row = AiSaasUsage(tenant_id=tenant_id, catalogue_key=key, source=source, user_ref=ref, day=day,
                              evidence={}, created_at=now)
            db.add(row)
        ev = dict(row.evidence or {})
        if v["hits"]:
            ev["requests"] = int(ev.get("requests") or 0) + v["hits"]
        if v["assets"]:
            ev["assets"] = sorted(set(ev.get("assets") or []) | v["assets"])[:_MAX_ASSETS]
        if v["app"]:
            ev["app"] = v["app"]
        if v["scopes"] is not None:
            ev["scopes"] = v["scopes"]
        if ref == ALL_USERS:
            ev["consent"] = "admin"
        row.evidence = ev                           # a new dict: JSON columns only save on reassignment
        if v["bytes"] is not None:
            row.bytes = (row.bytes or 0) + v["bytes"]
        row.updated_at = now
    db.flush()
    return len(merged)


def purge(db: Session, tenant_id: int, now: Optional[datetime] = None) -> int:
    """Delete rows older than RETENTION_DAYS. Commits."""
    cutoff = (now or datetime.utcnow()).date() - timedelta(days=RETENTION_DAYS)
    n = db.query(AiSaasUsage).filter(AiSaasUsage.tenant_id == tenant_id, AiSaasUsage.day < cutoff).delete(
        synchronize_session=False)
    db.commit()
    return n


# ─── identity-provider grants ────────────────────────────────────────────────

def ai_key_for_app(name: Optional[str], hosts: Iterable[str] = ()) -> Optional[str]:
    """Catalogue key of a third-party app: by a domain it is known by (label-bounded), else by its name."""
    for h in hosts or ():
        k = match_domain(h)
        if k:
            return k
    return match_software(name)


def _adapter(conn) -> Any:
    from grc.modules.connectors.registry import build_adapter
    from grc.services.connector_credentials import decrypt_credentials
    return build_adapter(provider=conn.integration_type, console_url=conn.console_url,
                         credentials=decrypt_credentials(conn.encrypted_credentials) or {},
                         config=conn.provider_config or {},
                         oauth_tokens=decrypt_credentials(conn.oauth_tokens) or {})


def sync_identity_grants(db: Session, tenant_id: int, *, now: Optional[datetime] = None,
                         adapter_for: Optional[Callable[[Any], Any]] = None) -> Dict[str, Any]:
    """Daily: every active Entra / Okta / Google Workspace identity connection lists the AI apps people granted
    access to; one row per (app key, user) for today. A connection that fails (missing permission or scope)
    is reported in the result and never stops the others. Commits."""
    from grc.models import IntegrationConnection
    from .service import ai_discovery_enabled
    if not ai_discovery_enabled(db, tenant_id):
        return {"skipped": "ai_discovery_disabled"}
    day = (now or datetime.utcnow()).date()
    named = named_users(db, tenant_id)
    out: Dict[str, Any] = {}
    conns = db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tenant_id,
                                                   IntegrationConnection.integration_type.in_(IDENTITY_PROVIDERS),
                                                   IntegrationConnection.is_active.is_(True)).all()
    for c in conns:
        try:
            grants = (adapter_for or _adapter)(c).fetch_app_grants(keep=lambda n, h: ai_key_for_app(n, h) is not None)
            rows = [{"key": ai_key_for_app(g.app_name, g.hosts), "source": f"identity:{c.integration_type}",
                     "user": g.user, "day": day, "app": g.app_name, "scopes": g.scopes} for g in grants]
            n = record_usage(db, tenant_id, rows, named=named)
            db.commit()
            out[str(c.id)] = {"status": "ok", "grants": n}
        except Exception as exc:  # noqa: BLE001 - one connection's permission gap never stops the rest
            db.rollback()
            logger.warning("ai_inventory: AI app grants from connection %s failed: %s", c.id, exc)
            out[str(c.id)] = {"status": "error", "error": str(exc)[:300]}
    return out


# ─── read ────────────────────────────────────────────────────────────────────

def _rows(db: Session, tenant_id: int, days: int, key: Optional[str] = None) -> List[AiSaasUsage]:
    since = datetime.utcnow().date() - timedelta(days=days)
    q = db.query(AiSaasUsage).filter(AiSaasUsage.tenant_id == tenant_id, AiSaasUsage.day >= since)
    if key:
        q = q.filter(AiSaasUsage.catalogue_key == key)
    return q.all()


def tenant_list(db: Session, tenant_id: int, days: int = RETENTION_DAYS) -> List[Dict[str, Any]]:
    """One row per AI service: people using it, sources, first / last day, volume and estate approval. A group of
    fewer than MIN_GROUP people shows no count and no volume (`small_group`), so nobody is singled out."""
    from .approval import approval_for, approval_map
    amap = approval_map(db, tenant_id)
    by: Dict[str, Dict[str, Any]] = {}
    for r in _rows(db, tenant_id, days):
        g = by.setdefault(r.catalogue_key, {"users": set(), "sources": set(), "first": r.day, "last": r.day,
                                            "bytes": None, "org_wide": False})
        if r.user_ref == ALL_USERS:
            g["org_wide"] = True
        else:
            g["users"].add(r.user_ref)
        g["sources"].add(r.source)
        g["first"], g["last"] = min(g["first"], r.day), max(g["last"], r.day)
        if r.bytes is not None:
            g["bytes"] = (g["bytes"] or 0) + r.bytes
    out = []
    for key, g in by.items():
        e = entry(key) or {}
        n = len(g["users"])
        shown = n >= MIN_GROUP
        out.append({"key": key, "name": e.get("name"), "provider": e.get("provider"), "category": e.get("category"),
                    "data_note": e.get("data_note"), "sources": sorted(g["sources"]),
                    "first_day": g["first"].isoformat(), "last_day": g["last"].isoformat(),
                    "users": n if shown else None, "bytes": g["bytes"] if shown else None,
                    "small_group": 0 < n < MIN_GROUP, "org_wide_grant": g["org_wide"],
                    "approval": approval_for(db, tenant_id, key, None, _map=amap)["status"]})
    return sorted(out, key=lambda x: (-(x["users"] or 0), x["name"] or x["key"]))


def user_list(db: Session, tenant_id: int, key: Optional[str] = None, days: int = RETENTION_DAYS) -> List[Dict[str, Any]]:
    """Per (user, service, source): active days, first / last day, volume, latest app name and scopes."""
    by: Dict[tuple, Dict[str, Any]] = {}
    for r in _rows(db, tenant_id, days, key):
        k = (r.user_ref, r.catalogue_key, r.source)
        g = by.setdefault(k, {"days": set(), "bytes": None, "requests": 0, "app": None, "scopes": None, "last": r.day})
        g["days"].add(r.day)
        ev = r.evidence or {}
        g["requests"] += int(ev.get("requests") or 0)
        if r.bytes is not None:
            g["bytes"] = (g["bytes"] or 0) + r.bytes
        if r.day >= g["last"]:
            g["last"], g["app"], g["scopes"] = r.day, ev.get("app") or g["app"], ev.get("scopes") or g["scopes"]
    out = []
    for (ref, k, source), g in by.items():
        e = entry(k) or {}
        out.append({"user": "All users (admin consent)" if ref == ALL_USERS else ref,
                    "pseudonymised": ref.startswith("p:"), "key": k, "name": e.get("name"), "source": source,
                    "active_days": len(g["days"]), "first_day": min(g["days"]).isoformat(),
                    "last_day": g["last"].isoformat(), "bytes": g["bytes"], "requests": g["requests"] or None,
                    "app": g["app"], "scopes": g["scopes"] or []})
    return sorted(out, key=lambda x: (x["name"] or "", x["user"]))


def proxy_confirmed(db: Session, tenant_id: int, since: date) -> set:
    """(asset id, key) pairs a proxy log has confirmed since `since` (evidence.assets on proxy rows)."""
    out = set()
    for r in db.query(AiSaasUsage).filter(AiSaasUsage.tenant_id == tenant_id, AiSaasUsage.day >= since,
                                          AiSaasUsage.source.like("proxy:%")).all():
        out.update((int(a), r.catalogue_key) for a in (r.evidence or {}).get("assets") or [])
    return out
