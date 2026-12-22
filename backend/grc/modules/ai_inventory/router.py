"""AI inventory API (/ai-inventory). Read = assets:asset_inventory:view, approve / reject = :edit.
Rows are one per (host, catalogue key), id "{host_id}:{key}"; each carries its `users`."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.orm import Session

from ...models import GRCUser, ITAsset, get_db
from ...routers.admin_router import check_permission
from ...routers.auth_router import get_user_primary_tenant, require_auth, require_tenant_permission
from .approval import approval_for
from .catalogue import entry, get_catalogue
from .findings import TOOL_CATEGORIES, approval_status
from ..ai_models.service import offerable
from .service import (_weighted, ai_discovery_enabled, category_label, contracts_for_provider, hosts_with_ai, row_id,
                      software_keys, tracked_children)

_view = require_tenant_permission("assets:asset_inventory:view")
_edit = require_tenant_permission("assets:asset_inventory:edit")
router = APIRouter(prefix="/ai-inventory", tags=["AI Inventory"], dependencies=[Depends(_view)])

_SORTS = {"name": lambda r: (r["name"] or "").lower(), "host": lambda r: (r["host_name"] or "").lower(),
          "risk": lambda r: r["risk"], "last_seen": lambda r: r["last_seen"] or "",
          "category": lambda r: r["category"] or "", "approval": lambda r: r["approval"]["status"]}


def _models(it: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The item's models, each with its latest LLM evaluation gate (ai_evaluations: set_evaluation), or None."""
    evals = it.get("evaluations") or {}
    return [{**m, "latest_evaluation": evals.get(m.get("name"))} if isinstance(m, dict) else m
            for m in it.get("models") or []]


def _row(host, it: Dict[str, Any], tracked_id: Optional[int], software_key: Optional[str] = None) -> Dict[str, Any]:
    e = entry(it["key"]) or {}
    srcs = it.get("sources") or {}
    fs = it.get("factor_scores") or {}
    return {
        "id": row_id(host.id, it), "host_asset_id": host.id, "host_name": host.host_name or host.name,
        "host_ip": host.ip_address, "tracked_asset_id": tracked_id, "software_key": software_key,
        "key": it["key"], "category": it.get("category"),
        "category_label": category_label(it.get("category")), "name": it.get("name"), "version": it.get("version"),
        "users": it.get("users") or [], "running": it.get("running"), "exposed": bool(it.get("exposed")),
        "listen": it.get("listen") or [], "models": _models(it), "model_count": len(it.get("models") or []),
        "mcp_servers": it.get("mcp_servers") or [], "approval": {"status": approval_status(it), "conditions": (it.get("approval") or {}).get("conditions")
                                                    if isinstance(it.get("approval"), dict) else None},
        "needs_approval": it.get("category") in TOOL_CATEGORIES, "sources": sorted(srcs), "source_detail": srcs,
        "status": it.get("status") or "present", "removed_at": it.get("removed_at"),
        "first_seen": min((s.get("first_seen") for s in srcs.values() if s.get("first_seen")), default=None),
        "last_seen": max((s.get("last_seen") for s in srcs.values() if s.get("last_seen")), default=None),
        "factor_scores": fs, "risk": round(_weighted(fs), 1), "scored_at": it.get("scored_at"),
        "provider": e.get("provider"), "deployment": e.get("deployment"), "data_flow": e.get("data_flow"),
        "model_connection": offerable(it),   # a model server: "Create model connection" (ai_models)
        **{k: it[k] for k in ("bytes", "confidence", "repo_path", "gpus", "resources", "assessment", "use_cases")
           if k in it},
    }


def _rows(db: Session, hosts: list, tracked_ids: bool = True) -> List[Dict[str, Any]]:
    """The AI rows of `hosts`. tracked_ids=False skips the child-asset lookup (tracked_asset_id stays None)."""
    ids = [h.id for h in hosts]
    kids_by: Dict[int, list] = {}
    if ids and tracked_ids:
        for k in db.query(ITAsset).filter(ITAsset.parent_asset_id.in_(ids)).all():
            kids_by.setdefault(k.parent_asset_id, []).append(k)
    out = []
    for h in hosts:
        items = h.platform_properties.get("ai_items") or []
        tracked = tracked_children(db, h, {i.get("key") for i in items}, kids=kids_by.get(h.id, [])) if tracked_ids else {}
        sw = software_keys(h)
        out += [_row(h, i, tracked[i["key"]].id if i.get("key") in tracked else None, sw.get(i["key"]))
                for i in items if i.get("key")]
    return out


def _gateway_rows(db: Session, tid: int) -> List[Dict[str, Any]]:
    """Customer AI gateway routes as sanctioned AI items (plan §8.23): no host, findings, score or tracking."""
    from ...ai_gateway.customer.stats import inventory_rows
    try:
        with db.begin_nested():       # an unreadable gateway table must not take the AI view down
            return inventory_rows(db, tid)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("AI inventory: gateway routes not listed", exc_info=True)
        return []


def _otel_rows(db: Session, tid: int, source_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Unregistered AI found by AI Observability telemetry (plan §8.27 O3): AI items only, never asset totals.
    At most link.INVENTORY_PAGE rows (most recently seen); one source's row when source_id is given."""
    from ..ai_observability.link import inventory_rows
    try:
        with db.begin_nested():
            return inventory_rows(db, tid, source_id=source_id)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("AI inventory: telemetry sources not listed", exc_info=True)
        return []


def _tenant(db: Session, user: GRCUser) -> int:
    tid = get_user_primary_tenant(user, db)
    if tid is None:
        raise HTTPException(404, "No tenant")
    return tid


def _counts(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_cat: Dict[str, int] = {}
    by_appr: Dict[str, int] = {}
    for r in rows:
        by_cat[r["category"]] = by_cat.get(r["category"], 0) + 1
        if r["needs_approval"]:
            by_appr[r["approval"]["status"]] = by_appr.get(r["approval"]["status"], 0) + 1
    return {"total": len(rows), "hosts": len({r["host_asset_id"] for r in rows if r["host_asset_id"]}),
            "running": sum(1 for r in rows if r["running"]), "exposed": sum(1 for r in rows if r["exposed"]),
            "unapproved": sum(1 for r in rows if r["needs_approval"] and r["approval"]["status"] in ("unreviewed", "rejected")),
            "tracked": sum(1 for r in rows if r["tracked_asset_id"]), "by_category": by_cat, "by_approval": by_appr}


@router.get("/items")
def list_items(q: Optional[str] = None, category: Optional[str] = None, approval: Optional[str] = None,
               running: Optional[bool] = None, exposed: Optional[bool] = None, host_asset_id: Optional[int] = None,
               status: str = Query("present", pattern="^(present|removed|all)$"),
               page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=500), sort: str = "-risk",
               db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """AI items across the estate. `counts` (cards / chips) cover the q / host / status scope before the
    category, approval, running and exposed filters, so a chip shows what clicking it would list."""
    tid = _tenant(db, user)
    rows = _rows(db, hosts_with_ai(db, tid, [host_asset_id] if host_asset_id else None))
    if not host_asset_id:
        rows += _gateway_rows(db, tid)
        rows += _otel_rows(db, tid)
    if status != "all":
        rows = [r for r in rows if r["status"] == status]
    if q:
        needle = q.strip().lower()
        rows = [r for r in rows if any(needle in str(r.get(f) or "").lower() for f in ("name", "key", "host_name", "users", "host_ip"))]
    counts = _counts(rows)
    if category:
        rows = [r for r in rows if r["category"] == category]
    if approval:
        rows = [r for r in rows if r["needs_approval"] and r["approval"]["status"] == approval]
    if running is not None:
        rows = [r for r in rows if bool(r["running"]) == running]
    if exposed is not None:
        rows = [r for r in rows if r["exposed"] == exposed]
    desc = sort.startswith("-")
    rows.sort(key=_SORTS.get(sort.lstrip("-"), _SORTS["risk"]), reverse=desc)
    start = (page - 1) * limit
    return {"rows": rows[start:start + limit], "total": len(rows), "counts": counts, "page": page, "limit": limit}


def _find_row(db: Session, tid: int, item_id: str) -> Dict[str, Any]:
    """One row by id: "{host_id}:{key}", or "gateway:{route_id}" for a customer AI gateway route. 400 / 404."""
    if item_id.startswith("gateway:"):
        rows = _gateway_rows(db, tid)
    elif item_id.startswith("otel:"):      # an unregistered AI app seen by AI Observability (read-only)
        sid = item_id[5:]
        rows = _otel_rows(db, tid, int(sid)) if sid.isdigit() else []
    else:
        parts = item_id.split(":", 1)
        if len(parts) != 2 or not parts[0].isdigit():
            raise HTTPException(400, "item id is {host_id}:{key}")
        rows = _rows(db, hosts_with_ai(db, tid, [int(parts[0])]))
    row = next((r for r in rows if r["id"] == item_id), None)
    if row is None:
        raise HTTPException(404, "AI item not found")
    return row


@router.get("/items/{item_id}")
def get_item(item_id: str, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(db, user)
    row = _find_row(db, tid, item_id)
    if row["id"].startswith(("gateway:", "otel:")):     # gateway route / unregistered telemetry app (read-only)
        return {**row, "approval_detail": None, "catalogue": None, "data_handling": None, "contracts": []}
    e = entry(row["key"]) or {}
    return {**row, "approval_detail": approval_for(db, tid, row["key"], row["host_asset_id"]),
            "catalogue": entry(row["key"]), "data_handling": e.get("data_handling"),
            "contracts": contracts_for_provider(db, tid, row["key"])}   # provider is already on the row


GOVERNANCE = "assets:ai_governance:view"


def _governance(db: Session, user: GRCUser) -> bool:
    """Evaluations and gateway parts are shown only to who may read AI governance (the rest is the AI register)."""
    return check_permission(user, db, GOVERNANCE)


@router.get("/overview")
def ai_overview(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """The AI & LLM Overview (plan §8.26): KPIs, breakdowns, hosts by AI risk, trend, recent AI events and, with
    AI governance, LLM evaluation gates and gateway usage + health. AI items count as AI items only, never assets."""
    from .overview import summary
    tid = _tenant(db, user)
    hosts = hosts_with_ai(db, tid)
    otel = _otel_rows(db, tid)          # the register lists these too, so the KPIs equal the lists they open
    more = {r["host_asset_id"] for r in otel if r["host_asset_id"]} - {h.id for h in hosts}
    # telemetry on a host with no other AI item: that host's OS and IP
    extra = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.id.in_(more)).all() if more else []
    return summary(db, tid, _rows(db, hosts, tracked_ids=False) + _gateway_rows(db, tid) + otel, hosts + extra,
                   governance=_governance(db, user))


@router.get("/items/{item_id}/activity")
def item_activity(item_id: str, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """One AI item's model connections, latest evaluation per model and gateway traffic + health of its routes
    (with AI governance; otherwise {"governance": false} and nothing else)."""
    from .overview import activity
    tid = _tenant(db, user)
    row = _find_row(db, tid, item_id)
    if not _governance(db, user):
        return {"item_id": row["id"], "governance": False}
    return activity(db, tid, row)


@router.get("/by-host/{asset_id}")
def by_host(asset_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(db, user)
    host = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tid).first()
    if host is None:
        raise HTTPException(404, "Asset not found")
    hosts = hosts_with_ai(db, tid, [asset_id])
    pp = host.platform_properties if isinstance(host.platform_properties, dict) else {}
    return {"host_asset_id": asset_id, "rows": _rows(db, hosts), "rollup": pp.get("ai_rollup")}


@router.get("/tools")
def list_tools(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """One row per AI tool people use (or an SDK in code) across the estate: the bank-wide decision, the PCs with their
    own decision, usage, and a rules-based suggestion with its reasons (recommend.py)."""
    from .recommend import tools
    tid = _tenant(db, user)
    return {"tools": tools(db, tid, _rows(db, hosts_with_ai(db, tid), tracked_ids=False))}


@router.get("/catalogue")
def catalogue(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    return {**get_catalogue(), "enabled": ai_discovery_enabled(db, _tenant(db, user))}


class ApprovalIn(BaseModel):
    catalogue_key: str
    status: str
    conditions: Optional[str] = None
    asset_id: Optional[int] = None   # host asset id for a per-host override; omit for estate-wide
    block_on_pcs: Optional[StrictBool] = None   # a rejection: also block it on PCs (pc_block.py); omit = keep
    # "deny_run": stop + keep stopped (also deny running, agent 1.5.4+); "" back to the plain block; omit = keep.
    # Needs assets:software_enforcement:enforce.
    block_mode: Optional[str] = None


ENFORCE = "assets:software_enforcement:enforce"   # software_enforce/router.py


@router.post("/approvals", dependencies=[Depends(_edit)])
def post_approval(body: ApprovalIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    from .approval import set_approval
    tid = _tenant(db, user)
    if body.block_mode is not None and not check_permission(user, db, ENFORCE):
        raise HTTPException(403, "Only an administrator or the Software Enforcement role can keep a tool stopped on PCs")
    try:
        return set_approval(db, tid, user.id, body.catalogue_key, body.status, body.conditions, body.asset_id,
                            block_on_pcs=body.block_on_pcs, block_mode=body.block_mode)
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e))


@router.get("/pc-blocks", dependencies=[Depends(require_tenant_permission(GOVERNANCE))])
def pc_blocks(key: Optional[str] = Query(None, max_length=64), asset_id: Optional[int] = None,
              db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Blocking of rejected AI tools on PCs: per PC and tool, blocked / failed / not supported / not found / pending,
    for one tool (key) or one PC (asset_id); plus whether the tenant switch is on."""
    from .pc_block import pc_status
    if not key and asset_id is None:
        raise HTTPException(400, "give key or asset_id")
    return pc_status(db, _tenant(db, user), key=key, asset_id=asset_id)


@router.get("/block-list.csv", dependencies=[Depends(require_tenant_permission(GOVERNANCE))])
def block_list_csv(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """The web domains of the AI tools rejected for the whole organization, as a CSV block list for a proxy."""
    from fastapi.responses import Response
    from .pc_block import blocklist_csv
    return Response(blocklist_csv(db, _tenant(db, user)), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="rejected-ai-domains.csv"'})


@router.get("/ml-bom/{asset_id}")
def ml_bom(asset_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """The asset's AI items as a CycloneDX 1.6 ML-BOM download (F15)."""
    from .mlbom import build_mlbom
    tid = _tenant(db, user)
    asset = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tid).first()
    if asset is None:
        raise HTTPException(404, "Asset not found")
    return JSONResponse(build_mlbom(asset), media_type="application/vnd.cyclonedx+json",
                        headers={"Content-Disposition": f'attachment; filename="ml-bom-asset-{asset_id}.cdx.json"'})


@router.get("/repo-webhooks/{asset_id}", dependencies=[Depends(require_tenant_permission("pentest:scan:execute"))])
def repo_webhook_status(asset_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Whether the repository has a push webhook and its last delivery; never the URL token or secret."""
    from .repo_webhook import status
    try:
        return status(db, _tenant(db, user), asset_id)
    except LookupError as e:
        raise HTTPException(404, str(e))


@router.post("/repo-webhooks/{asset_id}", dependencies=[Depends(require_tenant_permission("pentest:scan:execute"))])
def repo_webhook_setup(asset_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Create or rotate the repository's GitHub push webhook; the URL path and secret are returned once (F15)."""
    from .repo_webhook import setup
    tid = _tenant(db, user)
    try:
        return setup(db, tid, asset_id, user.id)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e))


# ─── cloud AI use by people (plan §8.12) ─────────────────────────────────────
# Own router: these sit behind AI governance permissions, not asset inventory. The service list needs
# assets:ai_governance:view; the per-user list is personal data and needs :view_users.
saas_router = APIRouter(prefix="/ai-inventory", tags=["AI Inventory"])


@saas_router.get("/saas", dependencies=[Depends(require_tenant_permission("assets:ai_governance:view"))])
def saas_services(days: int = Query(30, ge=1, le=30), db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Cloud AI services people use (identity-provider grants, proxy logs): one row per service. Groups smaller
    than the minimum show no user count or volume."""
    from .saas_usage import MIN_GROUP, RETENTION_DAYS, identity_connectors, tenant_list
    tid = _tenant(db, user)
    return {"rows": tenant_list(db, tid, days), "min_group": MIN_GROUP, "retention_days": RETENTION_DAYS,
            "connectors": identity_connectors(db, tid)}


@saas_router.get("/saas/users", dependencies=[Depends(require_tenant_permission("assets:ai_governance:view_users"))])
def saas_users(key: Optional[str] = Query(None, max_length=64), days: int = Query(30, ge=1, le=30),
               db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Per user and service. Users are pseudonyms unless the tenant opted in to names."""
    from .saas_usage import user_list
    return {"rows": user_list(db, _tenant(db, user), key, days)}


@saas_router.get("/shadow", dependencies=[Depends(require_tenant_permission(GOVERNANCE))])
def shadow(days: int = Query(30, ge=1, le=90), db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Shadow AI: AI use IT has not approved (unreviewed tools, and rejected tools still seen), per tool, where seen
    (desktop app / browser website / browser extension / AI key on PC / network connector), PC and person."""
    from .shadow import shadow_view
    # the person on proxy / sign-in rows is the /saas/users data: hidden without :view_users, as there
    return shadow_view(db, _tenant(db, user), days,
                       connector_people=check_permission(user, db, "assets:ai_governance:view_users"))


# ─── AI discovery settings (Tenant.settings; changed like every tenant setting, with admin:settings:edit) ───
_settings_edit = require_tenant_permission("admin:settings:edit")


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ai_discovery_enabled: Optional[StrictBool] = None   # omitted = keep
    ai_saas_named_users: Optional[StrictBool] = None
    ai_block_rejected_on_pcs: Optional[StrictBool] = None   # pc_block.py; off by default
    ai_block_on_linux_mac: Optional[StrictBool] = None      # pc_block.py; off by default, needs the switch above
    ai_shadow_sensitive_departments: Optional[List[str]] = None   # shadow.py risk; department names, empty by default
    ai_browser_full_urls: Optional[StrictBool] = None   # browser_history.py: full AI-site URLs from PCs; off by default


def _settings_view(t) -> Dict[str, Any]:
    s = t.settings or {}
    return {"ai_discovery_enabled": s.get("ai_discovery_enabled", True) is not False,   # same reads as the jobs
            "ai_saas_named_users": s.get("ai_saas_named_users") is True,
            "ai_block_rejected_on_pcs": s.get("ai_block_rejected_on_pcs") is True,
            "ai_block_on_linux_mac": s.get("ai_block_on_linux_mac") is True,
            "ai_shadow_sensitive_departments": [str(d) for d in s.get("ai_shadow_sensitive_departments") or []],
            "ai_browser_full_urls": s.get("ai_browser_full_urls") is True}


def _tenant_row(db: Session, user: GRCUser):
    from ...models import Tenant
    t = db.query(Tenant).filter(Tenant.id == _tenant(db, user)).first()
    if t is None:
        raise HTTPException(404, "Tenant not found")
    return t


@saas_router.get("/settings", dependencies=[Depends(_settings_edit)])
def get_settings(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """AI discovery on / off, and whether cloud-AI use is stored under people's names (default: pseudonyms)."""
    return _settings_view(_tenant_row(db, user))


@saas_router.put("/settings", dependencies=[Depends(_settings_edit)])
def put_settings(body: SettingsIn, request: Request, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Change either switch (omitted ones keep their value); every change is audited."""
    t = _tenant_row(db, user)
    before = _settings_view(t)
    after = {**before, **{k: v for k, v in body.model_dump().items() if v is not None}}
    after["ai_shadow_sensitive_departments"] = sorted({" ".join(str(d).split())[:150] for d in
                                                       after["ai_shadow_sensitive_departments"] if str(d).strip()})[:100]
    if after == before:
        return after
    t.settings = {**(t.settings or {}), **after}   # a new dict: the JSON column saves only on reassignment
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True   # this row replaces the generic middleware row
    write_rich_audit_log(db=db, tenant_id=t.id, user_id=user.id, action="update", resource_type="ai_discovery_settings",
                         resource_name="AI discovery settings", resource_url="/assets?tab=ai",
                         summary="Changed the AI discovery settings", before=before, after=after,
                         ip_address=request.client.host if request.client else None)
    db.commit()
    return after

