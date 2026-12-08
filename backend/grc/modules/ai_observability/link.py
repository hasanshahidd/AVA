"""Link telemetry sources to the AI inventory and their host (plan §8.27 O3).

A source whose host (host.name, else host.ip) is an asset of the tenant and whose service.name is an AI
catalogue product (claude-code, cursor, github-copilot, ...) is that host's AI item. When the host has no such
item yet it is created through ai_inventory.ingest_ai_items with source "otel", every other catalogue key marked
not collected, so no other item is ever counted missing; an item another collector already reports is only
linked, never rewritten. Ingest runs when a source is first seen or its models change, not on every batch.

Anything else (no host match, or a custom app) is an "unregistered AI" row served at read time (id
"otel:<source id>", approval on the source row), announced once by the workflow event ai.otel_unregistered.
These rows are AI items only: never counted in asset totals.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .models import AiObsSource

logger = logging.getLogger(__name__)

NOT_TOOLS = {"python_library", "js_library", "go_library", "model_file", "gpu", "mcp_config"}
UNREGISTERED_EVENT = "ai.otel_unregistered"
CATEGORY = "ai_app_telemetry"
CATEGORY_LABEL = "AI app (telemetry)"


def catalogue_key_for(service: Optional[str]) -> Optional[str]:
    from grc.modules.ai_inventory.catalogue import entry, match_software
    s = (service or "").strip()
    if not s or s == "unknown_service":
        return None
    e = entry(s) or entry(s.replace("_", "-").replace(" ", "-"))
    key = e["key"] if e else match_software(s.replace("-", " ").replace("_", " "))
    e = entry(key)
    return key if e and e["category"] not in NOT_TOOLS else None


def find_host(db: Session, tenant_id: int, host_name: Optional[str], ip: Optional[str]):
    """The tenant's host asset by name (case-insensitive, full then short name), else by IP. None if not known."""
    from grc.models import ITAsset
    base = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.parent_asset_id.is_(None))
    names = []
    if host_name:
        names = [host_name.strip().lower()]
        short = names[0].split(".")[0]
        if short and short != names[0]:
            names.append(short)
    for n in names:
        h = (base.filter(or_(func.lower(ITAsset.host_name) == n, func.lower(ITAsset.name) == n))
             .order_by(ITAsset.id).first())
        if h is not None:
            return h
    if ip:
        return base.filter(ITAsset.ip_address == ip.strip()).order_by(ITAsset.id).first()
    return None


def _emit_unregistered(db: Session, src: AiObsSource) -> None:
    from grc.modules.ai_inventory.service import _emit
    _emit(db, src.tenant_id, [(UNREGISTERED_EVENT, {
        "source_id": src.id, "service_name": src.service_name, "host_name": src.host_name,
        "host_asset_id": src.host_asset_id, "agent_name": src.agent_name, "models": list(src.models_seen or [])[:20],
        "link": f"/ai/observability/sources?source={src.id}"}, f"otel:{src.id}")])


def link_source(db: Session, src: AiObsSource, *, is_new: bool) -> Optional[Any]:
    """Resolve the source's host and AI item. Returns the host when an AI item was ingested (its findings must be
    synced after the commit), else None. Never commits."""
    from grc.modules.ai_inventory.catalogue import ENTRIES
    from grc.modules.ai_inventory.service import ai_item_for, ingest_ai_items, row_id
    models = sorted(src.models_seen or [])
    if not is_new and src.ai_item_ref and models == sorted(src.linked_models or []):
        return None
    host = find_host(db, src.tenant_id, src.host_name, src.host_ip)
    key = catalogue_key_for(src.service_name)
    src.host_asset_id, src.catalogue_key, src.linked_models = (host.id if host else None), key, models
    if host is None or key is None:
        was = src.ai_item_ref
        src.ai_item_ref = f"otel:{src.id}"
        if was != src.ai_item_ref:
            _emit_unregistered(db, src)
        return None
    src.ai_item_ref = row_id(host.id, {"key": key})
    current = ai_item_for(host, key)
    if current is not None and set(current.get("sources") or {}) - {"otel"}:
        return None                       # another collector owns the item: link only, never overwrite its facts
    item = {"key": key, "running": True, "models": [{"name": m} for m in models]}
    with db.begin_nested():
        ingest_ai_items(db, host, [item], "otel", not_collected=[e["key"] for e in ENTRIES if e["key"] != key])
    return host


def link_batch(db: Session, sources: List[AiObsSource], new_ids: set) -> List[Any]:
    hosts = []
    for src in sources:
        try:
            h = link_source(db, src, is_new=src.id in new_ids)
        except Exception:  # noqa: BLE001 - linking must never lose the telemetry; it retries on the next batch
            logger.warning("AI observability: linking source %s failed", src.id, exc_info=True)
            src.linked_models = None
            continue
        if h is not None:
            hosts.append(h)
    return hosts


# ─── read-time AI inventory rows (hooked next to the gateway's in ai_inventory/router.py) ─

def _iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def inventory_rows(db: Session, tenant_id: int) -> List[Dict[str, Any]]:
    """One AI inventory row per unregistered telemetry source, in the shape of ai_inventory.router._row. No risk
    score or tracking; approval is the source row's own (approved | rejected | unreviewed)."""
    from grc.models import ITAsset
    rows = (db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.ai_item_ref.like("otel:%"))
            .order_by(AiObsSource.service_name).all())
    hosts = {h.id: h for h in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                                        ITAsset.id.in_([r.host_asset_id for r in rows if r.host_asset_id] or [-1]))}
    out = []
    for s in rows:
        h = hosts.get(s.host_asset_id)
        seen = {"first_seen": _iso(s.first_seen), "last_seen": _iso(s.last_seen)}
        out.append({
            "id": f"otel:{s.id}", "host_asset_id": h.id if h else None, "host_name": (h.host_name or h.name) if h else s.host_name,
            "host_ip": h.ip_address if h else s.host_ip, "tracked_asset_id": None, "software_key": None,
            "key": f"otel:{s.service_name}", "category": CATEGORY, "category_label": CATEGORY_LABEL,
            "name": s.agent_name or s.service_name, "version": s.service_version, "users": [], "running": True,
            "exposed": False, "listen": [], "models": [{"name": m} for m in s.models_seen or []],
            "model_count": len(s.models_seen or []), "mcp_servers": [],
            "approval": {"status": s.approval or "unreviewed", "conditions": None}, "needs_approval": True,
            "sources": ["otel"], "source_detail": {"otel": seen}, "status": "present", "removed_at": None, **seen,
            "factor_scores": {}, "risk": 0.0, "scored_at": None, "provider": None, "deployment": "telemetry",
            "data_flow": None, "model_connection": False, "read_only": True,
            "observability": {"source_id": s.id, "service_name": s.service_name, "host_name": s.host_name,
                              "link": f"/ai/observability/sessions?source={s.id}"}})
    return out
