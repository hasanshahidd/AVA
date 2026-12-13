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
from urllib.parse import urlsplit

from sqlalchemy import func, or_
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


def _identity_connections(db: Session, tenant_id: int) -> list:
    from grc.models import IntegrationConnection
    return (db.query(IntegrationConnection)
            .filter(IntegrationConnection.tenant_id == tenant_id,
                    IntegrationConnection.integration_type.in_(IDENTITY_PROVIDERS),
                    IntegrationConnection.is_active.is_(True))
            .order_by(IntegrationConnection.id).all())


def connector_asset(db: Session, tenant_id: int, conn) -> Optional[Any]:
    """The inventory asset that stands for an identity connector, or None. Never invented: the asset the
    connection was saved for (credentials_extra_json["asset_id"], the connection-matcher binding), else the one
    asset whose host name / IP is exactly the connector's console host (an Okta org URL). Several matches = None."""
    from grc.models import ITAsset
    from grc.modules.compliance_plugins.services.connection_matcher import bound_asset_id
    live = (ITAsset.tenant_id == tenant_id, ITAsset.status != "decommissioned")
    bound = bound_asset_id(conn)
    if bound is not None:
        return db.query(ITAsset).filter(ITAsset.id == bound, *live).first()
    cu = (conn.console_url or "").strip()
    host = (urlsplit(cu if "://" in cu else f"//{cu}").hostname or "") if cu else ""
    if not host:
        return None
    hits = db.query(ITAsset).filter(or_(func.lower(ITAsset.host_name) == host, ITAsset.ip_address == host), *live).limit(2).all()
    return hits[0] if len(hits) == 1 else None


def _directory(conn) -> str:
    from grc.modules.connectors.registry import get_provider_meta
    meta = get_provider_meta(conn.integration_type)
    return f"{meta.label if meta else conn.integration_type} ({conn.connection_name})"


def _asset_label(a) -> str:
    return a.host_name or a.ip_address or a.name or f"asset-{a.id}"


def _write_identity(db: Session, tenant_id: int, asset, conn, keys: Dict[str, tuple], amap) -> set:
    """Write the finding of every rejected key in `keys` ({key: (org-wide consent, app name in the directory)})
    on the connector's asset. Returns the vuln_ids written (the keep set)."""
    from grc.modules.pentest import service as _pt
    from .approval import approval_for
    from .findings import identity_row
    decided = {k: approval_for(db, tenant_id, k, asset.id, _map=amap) for k in keys}
    rows = [identity_row(asset.id, _asset_label(asset), k, app or (entry(k) or {}).get("name") or k, _directory(conn), org,
                         decided[k]["conditions"])
            for k, (org, app) in sorted(keys.items()) if decided[k]["status"] == "rejected"]
    if rows:
        _pt._write_rows(db, tenant_id, asset.id, rows)
    return {r["vid"] for r in rows}


def identity_findings(db: Session, tenant_id: int, seen: Dict[int, Any], failed_assets: Iterable[int] = ()) -> Dict[int, int]:
    """Daily, after the grants are committed. `seen` = {connection id: (conn, asset, {key: (org-wide, app)})} for every
    connection fetched successfully; it is the whole truth for those assets, so their identity findings that are
    no longer rejected or no longer granted close. Identity findings on an asset that is no longer an active
    connector's asset close too; assets of a connection that failed today are left as they are."""
    from grc.models import Vulnerability as _V
    from grc.modules.pentest.service import _CLOSED_STATUSES
    from .approval import approval_map
    from .findings import close_stale_ai_findings
    amap = approval_map(db, tenant_id)
    keep: Dict[int, set] = {}
    for conn, asset, keys in seen.values():
        keep.setdefault(asset.id, set()).update(_write_identity(db, tenant_id, asset, conn, keys, amap))
    closed = {aid: close_stale_ai_findings(db, tenant_id, aid, vids, ("identity:ai",))
              for aid, vids in keep.items() if aid not in set(failed_assets)}
    active = {a.id for a in (connector_asset(db, tenant_id, c) for c in _identity_connections(db, tenant_id)) if a}
    orphans = {int(v.vuln_id.split("-")[2]) for v in db.query(_V.vuln_id).filter(
        _V.tenant_id == tenant_id, _V.source == "identity:ai", _V.vuln_id.like("AGENT-AI-%"),
        _V.status.notin_(tuple(_CLOSED_STATUSES)))} - active
    for aid in orphans:
        closed[aid] = close_stale_ai_findings(db, tenant_id, aid, set(), ("identity:ai",))
    return closed


def identity_findings_for_key(db: Session, tenant_id: int, key: str, now: Optional[datetime] = None) -> None:
    """After an approval change of `key`: no longer rejected -> its identity findings close now; rejected -> a
    finding opens on every connector asset whose directory granted it in today's fetch. A directory not yet read
    today is left to the daily run (unseen today is not proof the grant is gone). May commit."""
    from .approval import approval_for, approval_map
    from .findings import IDENTITY_DEF, close_stale_ai_findings, vuln_id
    today = (now or datetime.utcnow()).date()
    amap = approval_map(db, tenant_id)
    rows = db.query(AiSaasUsage).filter(AiSaasUsage.tenant_id == tenant_id, AiSaasUsage.catalogue_key == key,
                                        AiSaasUsage.day == today, AiSaasUsage.source.like("identity:%")).all()
    for conn in _identity_connections(db, tenant_id):
        asset = connector_asset(db, tenant_id, conn)
        if asset is None:
            continue
        if approval_for(db, tenant_id, key, asset.id, _map=amap)["status"] != "rejected":
            close_stale_ai_findings(db, tenant_id, asset.id, set(), ("identity:ai",), only={vuln_id(asset.id, IDENTITY_DEF, key)})
            continue
        mine = [r for r in rows if r.source == f"identity:{conn.integration_type}"
                and asset.id in ((r.evidence or {}).get("assets") or [])]
        if mine:
            app = next(((r.evidence or {}).get("app") for r in mine if (r.evidence or {}).get("app")), None)
            _write_identity(db, tenant_id, asset, conn, {key: (any(r.user_ref == ALL_USERS for r in mine), app)}, amap)


def identity_connectors(db: Session, tenant_id: int) -> List[Dict[str, Any]]:
    """Active identity connectors and where their findings go (shown with the /saas list)."""
    out = []
    for c in _identity_connections(db, tenant_id):
        a = connector_asset(db, tenant_id, c)
        out.append({"id": c.id, "name": c.connection_name, "provider": c.integration_type,
                    "asset_id": a.id if a else None, "asset_name": _asset_label(a) if a else None,
                    "findings": "on the connector's asset" if a else "no asset for this connector"})
    return out


def sync_identity_grants(db: Session, tenant_id: int, *, now: Optional[datetime] = None,
                         adapter_for: Optional[Callable[[Any], Any]] = None) -> Dict[str, Any]:
    """Daily: every active Entra / Okta / Google Workspace identity connection lists the AI apps people granted
    access to; one row per (app key, user) for today. A connection that fails (missing permission or scope)
    is reported in the result and never stops the others. Then the identity findings of the connectors that
    have an asset (rejected apps only). Commits."""
    from .service import ai_discovery_enabled
    if not ai_discovery_enabled(db, tenant_id):
        return {"skipped": "ai_discovery_disabled"}
    day = (now or datetime.utcnow()).date()
    named = named_users(db, tenant_id)
    out: Dict[str, Any] = {}
    seen: Dict[int, Any] = {}
    failed: set = set()
    for c in _identity_connections(db, tenant_id):
        asset = connector_asset(db, tenant_id, c)
        try:
            grants = (adapter_for or _adapter)(c).fetch_app_grants(keep=lambda n, h: ai_key_for_app(n, h) is not None)
            rows = [{"key": ai_key_for_app(g.app_name, g.hosts), "source": f"identity:{c.integration_type}",
                     "user": g.user, "day": day, "app": g.app_name, "scopes": g.scopes,
                     "assets": [asset.id] if asset else []} for g in grants]
            n = record_usage(db, tenant_id, rows, named=named)
            db.commit()
            out[str(c.id)] = {"status": "ok", "grants": n,
                              "findings": "on the connector's asset" if asset else "no asset for this connector"}
            if asset is not None:
                keys: Dict[str, tuple] = {}
                for r in rows:
                    org, app = keys.get(r["key"], (False, None))
                    keys[r["key"]] = (org or not r["user"], app or r["app"])
                seen[c.id] = (c, asset, keys)
        except Exception as exc:  # noqa: BLE001 - one connection's permission gap never stops the rest
            db.rollback()
            logger.warning("ai_inventory: AI app grants from connection %s failed: %s", c.id, exc)
            out[str(c.id)] = {"status": "error", "error": str(exc)[:300]}
            if asset is not None:
                failed.add(asset.id)
    try:
        identity_findings(db, tenant_id, seen, failed)
    except Exception:  # noqa: BLE001 - the grants are saved; the next run syncs the findings again
        db.rollback()
        logger.warning("ai_inventory: identity findings sync failed for tenant %s", tenant_id, exc_info=True)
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
