"""Link telemetry sources to the AI inventory and their host (plan §8.27 O3).

host.name / host.ip are claims of whoever holds the ingest key, so a host link needs trust:
  * auto: the source's host name (exact, case-insensitive) or IP is in its key's allowed_hosts and names exactly
    one asset;
  * confirmed: an administrator confirmed the suggested host on the Sources page (audited).
Otherwise the best match (exact name, then short name, then IP; never an ambiguous one) is only a SUGGESTION: no
AI item is created on that host and no host finding is raised until it is confirmed.

A linked source whose service.name is an AI catalogue product (claude-code, cursor, github-copilot, ...) is that
host's AI item. When the host has no such item yet it is created through ai_inventory.ingest_ai_items with source
"otel", every other catalogue key marked not collected, so no other item is ever counted missing; an item another
collector already reports is only linked, never rewritten, and a removed item is never revived. Ingest runs when a
source is first seen or its models change. Every source except a confirmed one is checked again at most every 10
minutes, so a host taken off the key's allowed_hosts (or an asset name that became ambiguous) unlinks it: the source
leaves that host's AI item (the item goes when telemetry was its only collector); findings already raised stay.

Anything else (no host match, or a custom app) is an "unregistered AI" row served at read time (id
"otel:<source id>", approval: the AI inventory decision for its app), announced once by the workflow event ai.otel_unregistered.
These rows are AI items only: never counted in asset totals.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .models import AiObsSource

logger = logging.getLogger(__name__)

NOT_TOOLS = {"python_library", "js_library", "go_library", "model_file", "gpu", "mcp_config"}
UNREGISTERED_EVENT = "ai.otel_unregistered"
CATEGORY = "ai_app_telemetry"
CATEGORY_LABEL = "AI app (telemetry)"
RELINK_EVERY = timedelta(minutes=10)
INVENTORY_PAGE = 500


def catalogue_key_for(service: Optional[str]) -> Optional[str]:
    from grc.modules.ai_inventory.catalogue import entry, match_software
    s = (service or "").strip()
    if not s or s == "unknown_service":
        return None
    e = entry(s) or entry(s.replace("_", "-").replace(" ", "-"))
    key = e["key"] if e else match_software(s.replace("-", " ").replace("_", " "))
    e = entry(key)
    return key if e and e["category"] not in NOT_TOOLS else None


def _one(q):
    """The single asset a query matches; None when it matches none or several (ambiguous)."""
    rows = q.order_by(None).limit(2).all()
    return rows[0] if len(rows) == 1 else None


def find_host(db: Session, tenant_id: int, host_name: Optional[str], ip: Optional[str], *, exact_only: bool = False):
    """The tenant's one host asset by exact name (case-insensitive); unless exact_only, then by short name, then by
    IP. A level that matches several assets is skipped (never a guess)."""
    from grc.models import ITAsset
    base = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.parent_asset_id.is_(None))
    name = (host_name or "").strip().lower()
    if name:
        h = _one(base.filter(or_(func.lower(ITAsset.host_name) == name, func.lower(ITAsset.name) == name)))
        if h is not None or exact_only:
            return h
        short = name.split(".")[0]
        if short and short != name:
            h = _one(base.filter(or_(func.lower(ITAsset.host_name) == short, func.lower(ITAsset.name) == short)))
            if h is not None:
                return h
    if ip and not exact_only:
        return _one(base.filter(ITAsset.ip_address == ip.strip()))
    return None


def allowed_host(db: Session, src: AiObsSource, allowed: Optional[List[str]]):
    """The asset an auto-link may use: the source's exact host name or IP is on its key's allowed_hosts."""
    from grc.models import ITAsset
    allow = {str(a).strip().lower() for a in allowed or [] if str(a).strip()}
    name, ip = (src.host_name or "").strip().lower(), (src.host_ip or "").strip()
    if name and name in allow:
        h = find_host(db, src.tenant_id, name, None, exact_only=True)
        if h is not None:
            return h
    if ip and ip.lower() in allow:
        return _one(db.query(ITAsset).filter(ITAsset.tenant_id == src.tenant_id, ITAsset.parent_asset_id.is_(None),
                                             ITAsset.ip_address == ip))
    return None


def _emit_unregistered(db: Session, src: AiObsSource) -> None:
    from grc.modules.ai_inventory.service import _emit
    _emit(db, src.tenant_id, [(UNREGISTERED_EVENT, {
        "source_id": src.id, "service_name": src.service_name, "host_name": src.host_name,
        "host_asset_id": src.host_asset_id, "agent_name": src.agent_name, "models": list(src.models_seen or [])[:20],
        "link": f"/ai/observability/sources?source={src.id}"}, f"otel:{src.id}")])


def _host_ref(ref: Optional[str]) -> bool:
    return bool(ref) and not ref.startswith("otel:")


def _due(src: AiObsSource, is_new: bool, now: datetime) -> bool:
    if is_new or src.linked_models is None or (src.host_asset_id and src.host_link is None):
        return True                                   # new, retried, or linked before links needed trust: re-check
    linked = bool(src.host_asset_id) and _host_ref(src.ai_item_ref)
    if linked and sorted(src.models_seen or []) != sorted(src.linked_models or []):
        return True
    if linked and src.host_link == "confirmed":
        return False                                  # an administrator's decision: no periodic re-check
    return src.linked_at is None or now - src.linked_at >= RELINK_EVERY


def resolve_host(db: Session, src: AiObsSource, allowed: Optional[List[str]]):
    """Set the source's host link (auto / confirmed) or suggestion. Returns the linked host or None."""
    from grc.models import ITAsset
    if src.host_link == "confirmed" and src.host_asset_id:
        return db.query(ITAsset).filter(ITAsset.id == src.host_asset_id, ITAsset.tenant_id == src.tenant_id).first()
    host = allowed_host(db, src, allowed)
    if host is not None:
        src.host_asset_id, src.host_link, src.suggested_host_id = host.id, "auto", None
        return host
    src.host_asset_id, src.host_link = None, None
    sug = find_host(db, src.tenant_id, src.host_name, src.host_ip)
    src.suggested_host_id = sug.id if sug is not None else None
    return None


def unlink_item(db: Session, tenant_id: int, ref: str) -> Optional[Any]:
    """Take telemetry off the AI item `ref` ("{host_id}:{key}"): the item goes when telemetry was its only collector.
    Returns the host (its findings must be synced after the commit) or None. Never commits."""
    from grc.models import ITAsset
    from grc.modules.ai_inventory.approval import approval_map
    from grc.modules.ai_inventory.service import _CHANGE_SOURCE, _items_of, _store, _users
    from grc.services.asset_change_log import change_source
    host_id, _, key = ref.partition(":")
    host = (db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id == int(host_id)).first()
            if host_id.isdigit() else None)
    items = _items_of(host) if host is not None else []
    cur = next((i for i in items if i.get("key") == key), None)
    if cur is None or "otel" not in (cur.get("sources") or {}):
        return None
    srcs = {k: v for k, v in cur["sources"].items() if k != "otel"}
    if srcs:
        cur["sources"], cur["users"] = srcs, _users(u for s in srcs.values() for u in s.get("users") or [])
    else:
        items = [i for i in items if i is not cur]
    with change_source(_CHANGE_SOURCE["otel"]):
        _store(db, host, items, approval_map(db, tenant_id), datetime.utcnow())
    return host


def link_source(db: Session, src: AiObsSource, *, is_new: bool, allowed: Optional[List[str]] = None) -> List[Any]:
    """Resolve the source's host and AI item. Returns the hosts whose AI items changed (their findings must be
    synced after the commit). Never commits."""
    from grc.modules.ai_inventory.catalogue import ENTRIES
    from grc.modules.ai_inventory.service import _items_of, ingest_ai_items, row_id
    now = datetime.utcnow()
    if not _due(src, is_new, now):
        return []
    models = sorted(src.models_seen or [])
    was = src.ai_item_ref
    host = resolve_host(db, src, allowed)
    key = catalogue_key_for(src.service_name)
    src.catalogue_key, src.linked_models, src.linked_at = key, models, now
    src.ai_item_ref = row_id(host.id, {"key": key}) if host is not None and key else f"otel:{src.id}"
    changed = []
    if _host_ref(was) and was != src.ai_item_ref:          # demoted or moved: the old host loses this AI item
        with db.begin_nested():
            old = unlink_item(db, src.tenant_id, was)
        changed += [old] if old is not None else []
    if host is None or key is None:
        if was != src.ai_item_ref:
            _emit_unregistered(db, src)
        return changed
    current = next((i for i in _items_of(host) if i.get("key") == key), None)
    if current is not None and (current.get("status") == "removed" or set(current.get("sources") or {}) - {"otel"}):
        return changed           # removed by its owner (never revived) or another collector owns it: link only
    item = {"key": key, "running": True, "models": [{"name": m} for m in models]}
    with db.begin_nested():
        ingest_ai_items(db, host, [item], "otel", not_collected=[e["key"] for e in ENTRIES if e["key"] != key])
    return [*changed, host]


def link_batch(db: Session, sources: List[AiObsSource], new_ids: set) -> List[Any]:
    from .models import AiObsKey
    key_ids = {s.key_id for s in sources if s.key_id}
    allowed = {k.id: k.allowed_hosts for k in db.query(AiObsKey).filter(AiObsKey.id.in_(key_ids or [-1]))}
    hosts = []
    for src in sources:
        try:
            with db.begin_nested():
                hosts += link_source(db, src, is_new=src.id in new_ids, allowed=allowed.get(src.key_id))
        except Exception:  # noqa: BLE001 - linking must never lose the telemetry; it retries on the next batch
            logger.warning("AI observability: linking source %s failed", src.id, exc_info=True)
            src.linked_models = None
    return hosts


def confirm_host(db: Session, src: AiObsSource, host, who: str) -> List[Any]:
    """An administrator confirms the source's host: link it (AI item, findings from then on). Never commits."""
    src.host_asset_id, src.host_link, src.suggested_host_id = host.id, "confirmed", None
    src.host_link_by, src.host_link_at, src.linked_models = who[:200], datetime.utcnow(), None
    return link_source(db, src, is_new=True)


# ─── read-time AI inventory rows (hooked next to the gateway's in ai_inventory/router.py) ─

def _iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def inventory_rows(db: Session, tenant_id: int, *, limit: int = INVENTORY_PAGE, offset: int = 0,
                   source_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """One AI inventory row per unregistered telemetry source (at most `limit`, most recently seen first), in the
    shape of ai_inventory.router._row. No risk score or tracking; approval: the AI inventory decision for its app."""
    from grc.modules.ai_inventory.approval import approval_map
    from .stats import source_approval
    from grc.models import ITAsset
    q = db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.ai_item_ref.like("otel:%"))
    if source_id is not None:
        q = q.filter(AiObsSource.id == source_id)
    rows = q.order_by(AiObsSource.last_seen.desc(), AiObsSource.id.desc()).offset(offset).limit(limit).all()
    hosts = {h.id: h for h in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                                        ITAsset.id.in_([r.host_asset_id for r in rows if r.host_asset_id] or [-1]))}
    out = []
    amap = approval_map(db, tenant_id)
    for s in rows:
        h, d = hosts.get(s.host_asset_id), source_approval(s, amap)
        seen = {"first_seen": _iso(s.first_seen), "last_seen": _iso(s.last_seen)}
        out.append({
            "id": f"otel:{s.id}", "host_asset_id": h.id if h else None, "host_name": (h.host_name or h.name) if h else s.host_name,
            "host_ip": h.ip_address if h else s.host_ip, "tracked_asset_id": None, "software_key": None,
            "key": f"otel:{s.service_name}", "category": CATEGORY, "category_label": CATEGORY_LABEL,
            "name": s.agent_name or s.service_name, "version": s.service_version, "users": [], "running": True,
            "exposed": False, "listen": [], "models": [{"name": m} for m in s.models_seen or []],
            "model_count": len(s.models_seen or []), "mcp_servers": [],
            "approval": {k: d[k] for k in ("status", "conditions")}, "needs_approval": True,
            "sources": ["otel"], "source_detail": {"otel": seen}, "status": "present", "removed_at": None, **seen,
            "factor_scores": {}, "risk": 0.0, "scored_at": None, "provider": None, "deployment": "telemetry",
            "data_flow": None, "model_connection": False, "read_only": True,
            "observability": {"source_id": s.id, "service_name": s.service_name, "host_name": s.host_name,
                              "link": f"/ai/observability/sessions?source={s.id}"}})
    return out
