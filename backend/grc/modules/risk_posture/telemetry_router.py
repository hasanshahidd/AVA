"""Connector-telemetry endpoints under /risk-posture/telemetry (mounted by risk_posture/router.py, so
they carry its `erm:risks:view` gate). Saving is Administrator-only, the same rule as PUT /weights."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from grc.models import GRCUser, ITAsset, Tenant, get_db
from grc.routers.auth_router import get_user_primary_tenant, require_auth

from . import telemetry as tel

router = APIRouter(prefix="/telemetry")

PREVIEW_ASSETS = 5
PREVIEW_MAX = 10
SEEN_ASSETS = 2000      # assets read per connector for the picker's seen values
SEEN_VALUES = 30        # distinct values kept per field


def _is_admin(db: Session, user: GRCUser) -> bool:
    from grc.models import Role, UserRole
    return db.query(Role.id).join(UserRole, UserRole.role_id == Role.id).filter(
        UserRole.user_id == user.id, Role.name == "Administrator").first() is not None


def _owner_scope(db: Session, user: GRCUser, tenant_id: int) -> Optional[int]:
    from .router import _is_owner_scoped
    return user.id if _is_owner_scoped(user, tenant_id, db) else None


def _stored(db: Session, tenant_id: int) -> Optional[Dict[str, Any]]:
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return ((t.settings or {}) if t else {}).get("risk_telemetry")


@router.get("/summary")
def get_summary(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """The Telemetry card: coverage by source, assets measured / stale / not measured, top drivers,
    the per-asset rows and the records behind them (one basis for every number and its drill)."""
    tenant_id = get_user_primary_tenant(current_user, db)
    return tel.tenant_summary(db, tenant_id, owner_id=_owner_scope(db, current_user, tenant_id))


def _present(db: Session, tenant_id: int, cat: Optional[Dict[str, Any]]):
    """What the admin page shows: {type: {provider: connected}} for the connectors this tenant ADDED (any status).
    `cat` None = every connector type, also those that put nothing on an asset."""
    from grc.models import IntegrationConnection
    from grc.modules.connectors.registry import get_provider_meta
    added: Dict[str, Dict[str, bool]] = {}
    for p, active, status in db.query(IntegrationConnection.integration_type, IntegrationConnection.is_active, IntegrationConnection.status) \
            .filter(IntegrationConnection.tenant_id == tenant_id).all():
        meta = get_provider_meta(p)
        if meta is None or meta.internal or (cat is not None and meta.category not in cat):
            continue
        mine = added.setdefault(meta.category, {})
        mine[p] = mine.get(p, False) or bool(active and status == "connected")
    for ck, b in tel.BUILTIN.items():   # CAIVA's own source: "connected" once any PC has its data
        if cat is not None and ck in cat:
            from .ai_usage import has_data, read
            if has_data(db, tenant_id, read(db, tenant_id)):
                added.setdefault(ck, {})[b["key"]] = True
    return added


NO_SCORE_LABELS = {"transcribe": "Meeting transcription"}


def _visible(added: Dict[str, Any], cat: Dict[str, Any]) -> List[Tuple[str, str]]:
    """The connected connectors (type, provider): only their bars can be set, and they add up to 100."""
    return [(ck, p) for ck in cat for p, on in sorted(added.get(ck, {}).items()) if on]


@router.get("/config")
def get_config(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """The settings and what the admin page shows: every connector type with ALL its connectors (`sources`): each
    says whether the tenant added it and whether it is connected (only connected ones can be set), plus its built-in
    checks. A tenant that never saved, or saved type shares (the old shapes), gets its connected connectors' shares
    rescaled to add up to 100."""
    tenant_id = get_user_primary_tenant(current_user, db)
    cat = tel.catalog()
    added = _present(db, tenant_id, cat)
    visible = _visible(added, cat)
    stored = _stored(db, tenant_id)
    # an old shape, or a stored copy from another version (it scores as the defaults), is shown rescaled to 100
    migrated = isinstance(stored, dict) and (stored.get("version") != tel.CONFIG_VERSION or any(
        isinstance(c, dict) and "share" in c for c in (stored.get("categories") or {}).values()))
    defaults = tel.with_cards_100(tel.with_connector_shares_100(tel.default_config(cat), visible))
    # always shown with the connected bars at 100 (scores do not change): AI governance left the connector bars
    # on 2026-12-14, so a config saved before that needs its connector bars rescaled without it
    cfg = defaults if stored is None else tel.with_cards_100(tel.with_connector_shares_100(tel.resolve_config(db, tenant_id), visible))

    def box(ck: str, src: str) -> Dict[str, Any]:
        return {"key": src, "label": tel.source_label(src), "added": src in added.get(ck, {}), "connected": bool(added.get(ck, {}).get(src)),
                "builtin": src in tel.BUILTIN.get(ck, {}).values(),
                "checks": [{"key": fk, "label": f["label"], "points": f["points"], "source": f["source"],
                            "default_enabled": bool(f.get("enabled", True))}
                           for fk, f in tel.source_items(ck, cat[ck], src).items() if f["kind"] != "field"]}
    types = []
    for ck, c in cat.items():
        srcs = tel.type_sources(ck, c)
        if not srcs:
            continue
        # connected first, then added, then the rest; by name inside each
        boxes = sorted((box(ck, p) for p in srcs), key=lambda b: (not b["connected"], not b["added"], b["label"].lower()))
        types.append({"key": ck, "label": c["label"], "fresh_days": int(c["fresh_days"]), "sources": boxes})
    # every connector is listed (owner rule): those that put nothing on an asset (transcription, a ticketing tool
    # without asset fields) are shown with scores=False and never have a bar
    from grc.modules.connectors.registry import list_providers
    by_key = {t["key"]: t for t in types}
    all_added = _present(db, tenant_id, None)
    listed = {(t["key"], b["key"]) for t in types for b in t["sources"]}
    for p in list_providers():
        if p.internal or not p.category or (p.category, p.provider) in listed:
            continue
        t = by_key.get(p.category)
        if t is None:
            t = by_key[p.category] = {"key": p.category, "label": NO_SCORE_LABELS.get(p.category, p.category.replace("_", " ").title()),
                                      "fresh_days": 0, "sources": [], "scores": False}
            types.append(t)
        mine = all_added.get(p.category, {})
        t["sources"].append({"key": p.provider, "label": tel.source_label(p.provider), "added": p.provider in mine,
                             "connected": bool(mine.get(p.provider)), "checks": [], "scores": False})
    for t in types:
        t["sources"].sort(key=lambda b: (b.get("scores") is False, not b["connected"], not b["added"], b["label"].lower()))
    return {"config": cfg, "defaults": defaults, "is_custom": stored is not None, "migrated": migrated,
            "can_edit": _is_admin(db, current_user), "types": types}


def _seen_values(db: Session, tenant_id: int, meta, owner_id: Optional[int]) -> Dict[str, List[str]]:
    """Up to SEEN_VALUES distinct values per enum / text field, as this tenant's assets carry them."""
    from sqlalchemy import or_
    from grc.services.connector_asset import section_key, section_present
    keys = [f.key for f in meta.asset_fields if f.type in ("enum", "text")]
    if not keys:
        return {}
    q = db.query(ITAsset.platform_properties[(section_key(meta.provider), "data")]).filter(
        ITAsset.tenant_id == tenant_id, section_present(meta.provider))
    if owner_id is not None:
        q = q.filter(or_(ITAsset.owner_id == owner_id, ITAsset.owner_id.is_(None)))
    # shortcut: only the newest SEEN_ASSETS assets per connector are read; values seen only on older assets are missed, page through if a tenant needs them
    vals: Dict[str, List[str]] = {k: [] for k in keys}
    for (data,) in q.order_by(ITAsset.id.desc()).limit(SEEN_ASSETS).all():
        if not isinstance(data, dict):
            continue
        for k in keys:
            v = data.get(k)
            if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v) != "" \
                    and str(v)[:200] not in vals[k] and len(vals[k]) < SEEN_VALUES:
                vals[k].append(str(v)[:200])
    return {k: sorted(v, key=str.lower) for k, v in vals.items() if v}


@router.get("/fields")
def get_fields(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """The field picker: every connector this tenant has added (in a telemetry category), with all its template
    fields, whether each has a built-in rule, and the values its assets actually carry."""
    from grc.models import IntegrationConnection
    from grc.modules.connectors.registry import get_provider_meta
    tenant_id = get_user_primary_tenant(current_user, db)
    owner_id = _owner_scope(db, current_user, tenant_id)
    cat = tel.catalog()
    conns = db.query(IntegrationConnection.integration_type, IntegrationConnection.is_active, IntegrationConnection.status) \
        .filter(IntegrationConnection.tenant_id == tenant_id).all()
    connected = {p for p, active, status in conns if active and status == "connected"}
    metas = [m for m in (get_provider_meta(p) for p in sorted({c[0] for c in conns}))
             if m and not m.internal and m.asset_fields and m.category in cat]
    from grc.models import ITAsset
    rows = tel.inventory_query(db, tenant_id, owner_id).with_entities(ITAsset.id, ITAsset.name, ITAsset.platform_properties).yield_per(500)
    reported, with_value, seen_on = _coverage(rows, [m.provider for m in metas])
    out = []
    for meta in metas:
        seen = _seen_values(db, tenant_id, meta, owner_id)
        out.append({
            "provider": meta.provider, "label": meta.label, "category": meta.category, "connected": meta.provider in connected,
            "category_label": cat[meta.category]["label"], "assets_reported": reported[meta.provider],
            # assets this connector reports, to open its section on (the asset's Overview › this connector)
            "example_assets": seen_on[meta.provider]["*"],
            "fields": [{"key": f.key, "label": f.label, "type": f.type, "builtin_rule": bool(f.score),
                        "factor": tel.field_factor_key(meta.provider, f.key),
                        "rule_words": tel._rule_words(f) if f.score else None, "weight": float(f.weight),
                        "seen_values": seen.get(f.key, []), "assets_with_value": with_value[meta.provider].get(f.key, 0),
                        "example_asset": (seen_on[meta.provider].get(f.key) or [None])[0]}
                       for f in sorted(meta.asset_fields, key=lambda x: x.label.lower())],
        })
    return {"providers": out}


def _coverage(assets, providers: List[str]):
    """One pass over the inventory: per provider, the assets carrying its section, and per field key the
    assets whose section data holds a non-empty value; plus a few of those assets ({id, name}) to open, per
    provider ("*") and per field key."""
    from grc.services.connector_asset import section_key
    reported = {p: 0 for p in providers}
    with_value: Dict[str, Dict[str, int]] = {p: {} for p in providers}
    seen_on: Dict[str, Dict[str, List[Dict[str, Any]]]] = {p: {"*": []} for p in providers}

    def keep(p: str, k: str, a) -> None:
        lst = seen_on[p].setdefault(k, [])
        if len(lst) < (EXAMPLE_ASSETS if k == "*" else 1):
            lst.append({"id": a.id, "name": a.name})
    for a in assets:
        pp = a.platform_properties if isinstance(a.platform_properties, dict) else {}  # a row or an asset
        for p in providers:
            sec = pp.get(section_key(p))
            if not isinstance(sec, dict):
                continue
            reported[p] += 1
            keep(p, "*", a)
            data = sec.get("data") if isinstance(sec.get("data"), dict) else {}
            for k, v in data.items():
                if v not in (None, "", [], {}):
                    with_value[p][k] = with_value[p].get(k, 0) + 1
                    keep(p, k, a)
    return reported, with_value, seen_on


EXAMPLE_ASSETS = 3   # assets listed under "See it on an asset" in a connector's panel


class ConfigBody(BaseModel):
    config: Dict[str, Any]


@router.put("/config")
def put_config(body: ConfigBody, request: Request, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Save this tenant's connector-data settings. Administrator only; unknown keys, out-of-range values and shares
    that do not add up to 100 (inside each connector, and the connected connectors' bars) are rejected; audited."""
    tenant_id = get_user_primary_tenant(current_user, db)
    if not _is_admin(db, current_user):
        raise HTTPException(403, "Only Tenant Administrators can change risk weights.")
    cat = tel.catalog()
    try:
        cfg = tel.validate_config(body.config, cat, visible=_visible(_present(db, tenant_id, cat), cat))
        if abs(tel.cards_total(cfg) - 100.0) > tel.SHARE_TOLERANCE:
            raise ValueError(f"The four card weights add up to {tel.cards_total(cfg):g}%. They must add up to 100%.")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    before = tel.resolve_config(db, tenant_id)
    settings = dict(tenant.settings or {})
    settings["risk_telemetry"] = cfg
    tenant.settings = settings
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True   # this row replaces the generic middleware row
    # the audit writer only attaches its row: it must be in the session BEFORE the commit, so the change
    # and its audit record are saved together
    write_rich_audit_log(
        db=db, tenant_id=tenant_id, user_id=current_user.id, action="update", resource_type="risk_telemetry_weights",
        resource_name="Connector data shares", resource_url="/admin/risk-scoring",
        summary="Changed the connector-data risk shares", before=before, after=cfg,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return {"config": cfg, "is_custom": True}


class PreviewBody(BaseModel):
    config: Dict[str, Any]
    asset_ids: Optional[List[int]] = Field(default=None, max_length=PREVIEW_MAX)
    group: Optional[Literal["internal", "external"]] = None   # only internal assets / only websites (the page's tabs)


@router.post("/preview")
def preview(body: PreviewBody, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Score a few assets with the saved weights and with the proposed ones. Read-only: nothing is saved."""
    from . import service
    tenant_id = get_user_primary_tenant(current_user, db)
    try:
        proposed = tel.validate_config(body.config, check_sums=False)   # a preview while the totals are still being balanced
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    saved = tel.resolve_config(db, tenant_id)
    from grc.modules.it_assets.asset_rollup import is_external
    assets: List[ITAsset] = tel.inventory_assets(db, tenant_id, _owner_scope(db, current_user, tenant_id))
    if body.group:
        assets = [a for a in assets if bool(is_external(a)) == (body.group == "external")]
    if body.asset_ids:
        want = set(body.asset_ids)
        assets = [a for a in assets if a.id in want]
    else:
        # the assets the change can move: those carrying telemetry, most records first
        index = tel.load_index(db, tenant_id)
        assets = sorted(assets, key=lambda a: (-len(index["by_asset"].get(a.id, [])), a.id))[:PREVIEW_ASSETS]
    rows = []
    for a in assets:
        base = service._compute_asset_risk_base(db, tenant_id, a, persist=False)
        cur = tel.with_telemetry(db, tenant_id, a, base, saved)
        new = tel.with_telemetry(db, tenant_id, a, base, proposed)
        pts = lambda r: (r.get("contributions") or {}).get("telemetry", 0.0) if r["telemetry"]["counted"] else None  # noqa: E731
        # the proposed score's counted factors, for the per-connector breakdown
        counted = [{k: f[k] for k in ("key", "label", "category_label", "connector_label", "provider_labels", "value", "score", "share", "connector_share", "points")}
                   for f in new["telemetry"]["factors"] if f["enabled"] and f["state"] == "measured"]
        rows.append({
            "id": a.id, "name": a.name, "base_score": base.get("score"), "telemetry_state": cur["telemetry"]["state"],
            "is_external": bool(is_external(a)),
            "current": {"score": cur.get("score"), "band": (cur.get("band") or {}).get("label"), "telemetry_points": pts(cur)},
            "proposed": {"score": new.get("score"), "band": (new.get("band") or {}).get("label"), "telemetry_points": pts(new), "factors": counted,
                         "connector_score": round(new["telemetry"]["score"] * 100, 1) if new["telemetry"]["known"] else None},
            "delta": None if cur.get("score") is None or new.get("score") is None else round(new["score"] - cur["score"], 1),
        })
    return {"assets": rows}
