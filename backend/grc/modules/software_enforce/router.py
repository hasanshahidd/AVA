"""Software enforcement API (/software-enforcement): reject any software found on PCs (or an AI tool) and act on it.

Acting (plan, actions, decisions) needs assets:software_enforcement:enforce (Administrator always has it; others get
the preset role "Software Enforcement"). Reading the status needs assets:asset_inventory:view. The protected list is
a tenant setting, changed with admin:settings:edit like the AI blocking switch next to it.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from ...models import GRCUser, get_db
from ...routers.auth_router import get_user_primary_tenant, require_auth, require_tenant_permission
from . import actions, decisions, protected, targets

ENFORCE = "assets:software_enforcement:enforce"
_view = require_tenant_permission("assets:asset_inventory:view")
_enforce = require_tenant_permission(ENFORCE)
_settings_edit = require_tenant_permission("admin:settings:edit")
router = APIRouter(prefix="/software-enforcement", tags=["Software enforcement"], dependencies=[Depends(_view)])


def _tenant(db: Session, user: GRCUser) -> int:
    tid = get_user_primary_tenant(user, db)
    if tid is None:
        raise HTTPException(404, "No tenant")
    return tid


def _ids(asset_ids: Optional[str]) -> Optional[List[int]]:
    if not asset_ids:
        return None
    try:
        out = [int(x) for x in asset_ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, "asset_ids: comma-separated numbers")
    if len(out) > actions.MAX_PCS:
        raise HTTPException(400, f"At most {actions.MAX_PCS} PCs at a time.")
    return out


@router.get("/plan", dependencies=[Depends(_enforce)])
def get_plan(target_type: str = Query(..., max_length=24), target_key: str = Query(..., max_length=300),
             kind: str = Query("stop", pattern="^(stop|keep|preview|uninstall)$"), asset_ids: Optional[str] = None,
             decide_for: Optional[int] = None,   # the decision being saved is this PC's own (its exception)
             db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Before acting: per PC that has it, the method, agent version, admin rights, online, the exact folders or
    packages it would act in, and whether it can act or why not. Changes nothing."""
    try:
        return actions.plan(db, _tenant(db, user), target_type, target_key, _ids(asset_ids), kind=kind,
                            assume_rejected=True, deciding_for=decide_for)
    except ValueError as e:
        raise HTTPException(400, str(e))


class ActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: str
    target_key: str
    kind: str                                   # stop | preview | uninstall
    asset_ids: Optional[List[int]] = None       # omit = every PC where it is found
    confirm: Optional[str] = Field(None, max_length=300)   # uninstall: the item's name, as the admin confirmed it


@router.post("/actions", dependencies=[Depends(_enforce)])
def post_action(body: ActionIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Stop it now (or a check-only preview) on its PCs; each agent picks it up signed within ~15 s. Audit-logged."""
    try:
        return actions.request(db, _tenant(db, user), user.id, body.target_type, body.target_key, body.kind,
                               body.asset_ids, confirm=body.confirm)
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e))


@router.get("/actions")
def get_actions(target_type: Optional[str] = Query(None, max_length=24), target_key: Optional[str] = Query(None, max_length=300),
                asset_id: Optional[int] = None, history: bool = False,
                db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """The newest action of each kind per PC, for one target or one PC; history=true: every action, newest first."""
    if not history and not target_key and asset_id is None:
        raise HTTPException(400, "give target_key or asset_id, or history=true")
    return actions.status(db, _tenant(db, user), target_type, target_key, asset_id, history=history)


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: str
    target_key: str
    status: str                                 # rejected | allowed
    keep_stopped: StrictBool = False
    reason: Optional[str] = None
    asset_id: Optional[int] = None              # one PC's exception; omit = all PCs
    # a website / extension of a known AI tool: also its AI approval (rejected / approved), one status
    ai_tool_key: Optional[str] = Field(None, max_length=64)


AI_APPROVAL_EDIT = "assets:asset_inventory:edit"   # ai_inventory/router.py: POST /approvals


@router.post("/decisions", dependencies=[Depends(_enforce)])
def post_decision(body: DecisionIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Reject (optionally keep stopped on the PCs) or allow again; organization-wide or for one PC. Audit-logged."""
    if body.ai_tool_key is not None:   # it also sets the AI tool's approval, which AI pages guard with this permission
        from ...routers.admin_router import check_permission
        if not check_permission(user, db, AI_APPROVAL_EDIT):
            raise HTTPException(403, "Saving the AI tool's approval needs the asset inventory edit permission")
    try:
        return decisions.set_decision(db, _tenant(db, user), user.id, body.target_type, body.target_key, body.status,
                                      body.keep_stopped, body.reason, body.asset_id, ai_tool_key=body.ai_tool_key)
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e))


@router.get("/decisions")
def get_decisions(target_key: Optional[str] = Query(None, max_length=300), db: Session = Depends(get_db),
                  user: GRCUser = Depends(require_auth)):
    """Every software decision (or one target's), each with its PCs' keep-stopped states."""
    tid = _tenant(db, user)
    rows = [r for r in decisions._rows(db, tid, [target_key] if target_key else None)]
    states = decisions.blocks(db, tid, key=target_key)
    out = []
    for r in sorted(rows, key=lambda r: r.decided_at or r.id, reverse=True):
        v = decisions.view(r)
        v["blocks"] = [b for b in states if b["target_key"] == r.target_key]
        out.append(v)
    return {"decisions": out}


@router.get("/asset/{asset_id}")
def asset_view(asset_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """One PC's software with what applies to each: protected (why), decision, keep-stopped state, newest action."""
    from grc.models import ITAsset
    tid = _tenant(db, user)
    host = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tid).first()
    if host is None:
        raise HTTPException(404, "Asset not found")
    settings = decisions._tenant_settings(db, tid)
    rows = decisions._rows(db, tid)
    blocks = {b["target_key"]: b for b in decisions.blocks(db, tid, asset_id=asset_id)}
    latest = {}
    for a in actions.status(db, tid, "software", asset_id=asset_id)["actions"]:
        if a["key"] not in latest or (a["requested_at"] or "") > (latest[a["key"]]["requested_at"] or ""):
            latest[a["key"]] = a
    items, seen = [], set()
    for e in host.detected_software_json or []:
        if not isinstance(e, dict) or not e.get("name"):
            continue
        key = targets.software_key(e.get("name"), e.get("publisher"))
        if key in seen:
            continue
        seen.add(key)
        name, _, pub = key.partition("|")
        snap = targets.software_snapshot(host, targets._entries(host, name, pub))
        d = decisions.effective(rows, key, asset_id)
        items.append({"target_key": key, "name": snap["name"],
                      "protected": protected.why_protected(snap["name"], snap["publisher"], snap["locations"], settings),
                      "exact": bool(snap["locations"] or snap["packages"]),
                      "decision": decisions.view(d) if d else None, "block": blocks.get(key), "action": latest.get(key)})
    return {"asset_id": asset_id, "items": items}


# ─── settings: the protected list (next to the AI blocking switch) ───────────

def _tenant_row(db: Session, user: GRCUser):
    from ...models import Tenant
    t = db.query(Tenant).filter(Tenant.id == _tenant(db, user)).first()
    if t is None:
        raise HTTPException(404, "Tenant not found")
    return t


@router.get("/settings")
def get_settings(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    return protected.view(_tenant_row(db, user).settings)


class ProtectedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    publisher: Optional[str] = None


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    categories: List[str]
    items: List[ProtectedItem]
    uninstall: Optional[bool] = None   # left out: unchanged


@router.put("/settings", dependencies=[Depends(_settings_edit)])
def put_settings(body: SettingsIn, request: Request, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Replace the editable protected list (the built-in part cannot be changed). Audited."""
    t = _tenant_row(db, user)
    try:
        before = protected.settings_of(t.settings)
        data = body.model_dump()
        if data["uninstall"] is None:
            data["uninstall"] = before["uninstall"]
        after = protected.clean_settings(data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if after != before:
        t.settings = {**(t.settings or {}), protected.SETTING: after}   # a new dict: JSON saves only on reassignment
        from grc.rich_audit import write_rich_audit_log
        request.state.audit_explicit = True
        write_rich_audit_log(db=db, tenant_id=t.id, user_id=user.id, action="update",
                             resource_type="software_protected_list", resource_name="Protected software",
                             resource_url="/assets?tab=software&sw.set=1", summary="Changed the protected software list" + (
                                 "" if after["uninstall"] == before["uninstall"] else
                                 "; uninstall on PCs turned " + ("on" if after["uninstall"] else "off")),
                             before=before, after=after, ip_address=request.client.host if request.client else None)
        db.commit()
    return protected.view(t.settings)
