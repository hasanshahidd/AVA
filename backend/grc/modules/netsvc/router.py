"""Business services + SLA, sites / branch collectors, and the network MCP endpoint (IT Asset Inventory -> Network map)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import mcp, sites as sites_mod, sla

router = APIRouter(prefix="/netsvc", tags=["Network services"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
# The branch collector calls this one with its agent api_token, not a user session.
collector_router = APIRouter(prefix="/netsvc", tags=["Network services"])
_require_edit = require_tenant_permission("assets:asset_inventory:edit")      # services
_require_execute = require_tenant_permission("compliance:discover:execute")   # sites / collectors (settings)


def _tids(db: Session, user: GRCUser) -> List[int]:
    t = get_user_tenants(user, db)
    if not t:
        raise HTTPException(400, "Tenant context required")
    return t


def _who(user: GRCUser) -> str:
    return user.display_name or user.username or user.email


def _check_assets(db: Session, tid: int, ids: List[int]) -> List[int]:
    from grc.models import ITAsset
    ids = sorted(set(ids))
    if ids and {i for (i,) in db.query(ITAsset.id).filter(ITAsset.tenant_id == tid, ITAsset.id.in_(ids)).all()} != set(ids):
        raise HTTPException(422, "Some devices are not in this workspace's inventory")
    return ids


def _names(db: Session, ids) -> Dict[int, Dict[str, Any]]:
    from grc.modules.netmon.router import _names as names
    return names(db, ids)


# ─── business services ───────────────────────────────────────────────────────

class ServiceIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    asset_ids: List[int] = Field(..., min_length=1, max_length=500)
    sla_target: float = Field(99.9, ge=50, le=100)
    hd_business_service_id: Optional[int] = None


def _service(db: Session, user: GRCUser, sid: int):
    from grc.models import NetService
    s = db.get(NetService, sid)
    if s is None or s.tenant_id not in _tids(db, user):
        raise HTTPException(404, "Service not found")
    return s


def _hd_services(db: Session, tids: List[int]) -> Dict[int, Dict[str, Any]]:
    try:
        from grc.models import HDBusinessService as H
        return {h.id: {"id": h.id, "code": h.code, "name": h.name}
                for h in db.query(H).filter(H.tenant_id.in_(tids), H.enabled.isnot(False)).order_by(H.name).limit(1000).all()}
    except Exception:  # noqa: BLE001 - Help Desk catalogue not set up in this workspace
        db.rollback()
        return {}


def _service_out(db: Session, s, names, hd) -> Dict[str, Any]:
    r = sla.report(db, s)
    return {"id": s.id, "name": s.name, "description": s.description, "sla_target": s.sla_target, "asset_ids": s.asset_ids or [],
            "members": [{"id": i, **names[i]} for i in (s.asset_ids or []) if i in names],
            "hd_service": hd.get(s.hd_business_service_id), "report": r}


@router.get("/services")
def list_services(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetService
    tids = _tids(db, current_user)
    rows = db.query(NetService).filter(NetService.tenant_id.in_(tids)).order_by(NetService.name).all()
    names = _names(db, [i for s in rows for i in (s.asset_ids or [])])
    hd = _hd_services(db, tids)
    return {"items": [_service_out(db, s, names, hd) for s in rows]}


def _save(db: Session, user: GRCUser, s, body: ServiceIn):
    tid = _tids(db, user)[0]
    if body.hd_business_service_id and body.hd_business_service_id not in _hd_services(db, [tid]):
        raise HTTPException(422, "That Help Desk service does not exist in this workspace")
    s.name, s.description = body.name.strip(), (body.description or "").strip() or None
    s.asset_ids, s.sla_target = _check_assets(db, tid, body.asset_ids), body.sla_target
    s.hd_business_service_id = body.hd_business_service_id
    db.commit()
    return _service_out(db, s, _names(db, s.asset_ids), _hd_services(db, [tid]))


@router.post("/services", dependencies=[Depends(_require_edit)])
def create_service(body: ServiceIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetService
    s = NetService(tenant_id=_tids(db, current_user)[0], name=body.name, created_by=_who(current_user), asset_ids=[])
    db.add(s)
    return _save(db, current_user, s, body)


@router.put("/services/{sid}", dependencies=[Depends(_require_edit)])
def update_service(sid: int, body: ServiceIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return _save(db, current_user, _service(db, current_user, sid), body)


@router.delete("/services/{sid}", dependencies=[Depends(_require_edit)])
def delete_service(sid: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.modules.netmon import alarms
    s = _service(db, current_user, sid)
    alarms.clear_alarm(db, s.tenant_id, f"sla:s{s.id}", reason="service deleted")
    db.delete(s)
    db.commit()
    return {"deleted": True}


@router.get("/services/{sid}/map")
def service_map(sid: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Map highlight: the member devices and the paths that join them (from the first member to each other one)."""
    from grc.modules.netflow.path import shortest
    from grc.modules.network_map.service import build
    s = _service(db, current_user, sid)
    net = build(db, _tids(db, current_user))
    on_map = {n["id"] for n in net["nodes"]}
    ids = [f"a{i}" for i in (s.asset_ids or []) if f"a{i}" in on_map]
    nodes, edges = set(ids), set()
    for other in ids[1:]:
        p = shortest(net, ids[0], other) or []
        nodes |= set(p)
        edges |= {tuple(sorted(x)) for x in zip(p, p[1:])}
    return {"nodes": sorted(nodes), "edges": [list(e) for e in sorted(edges)], "missing": len(s.asset_ids or []) - len(ids)}


@router.get("/hd-services")
def hd_services(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Help Desk business service catalogue, to link a network service to."""
    return {"items": list(_hd_services(db, _tids(db, current_user)).values())}


# ─── sites / branch collectors ───────────────────────────────────────────────

class SiteIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    collector_agent_id: Optional[int] = None
    subnets: List[str] = Field(default_factory=list, max_length=200)
    asset_ids: List[int] = Field(default_factory=list, max_length=2000)


def _site_out(s, count: int, agents: Dict[int, Any]) -> Dict[str, Any]:
    return {"id": s.id, "name": s.name, "collector_agent_id": s.collector_agent_id, "collector": agents.get(s.collector_agent_id),
            "subnets": s.subnets or [], "asset_ids": s.asset_ids or [], "devices": count,
            "last_ingest_at": s.last_ingest_at.isoformat() + "Z" if s.last_ingest_at else None, "last_ingest": s.last_ingest or {}}


def _agents(db: Session, tids: List[int]) -> Dict[int, Dict[str, Any]]:
    from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent as A
    return {a.id: {"id": a.id, "name": a.agent_name, "hostname": a.hostname, "ip": a.ip_address, "status": a.status,
                   "last_heartbeat_at": a.last_heartbeat_at.isoformat() + "Z" if a.last_heartbeat_at else None}
            for a in db.query(A).filter(A.tenant_id.in_(tids), A.status != "revoked").order_by(A.agent_name).all()}


@router.get("/sites")
def list_sites(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetSite
    tids = _tids(db, current_user)
    rows = db.query(NetSite).filter(NetSite.tenant_id.in_(tids)).order_by(NetSite.name).all()
    count = sites_mod.members(db, tids[0], rows) if rows else {}
    agents = _agents(db, tids)
    return {"items": [_site_out(s, len(count.get(s.id, ())), agents) for s in rows], "agents": list(agents.values())}


def _save_site(db: Session, user: GRCUser, s, body: SiteIn):
    from grc.models import NetSite
    tids = _tids(db, user)
    nets = []
    for v in body.subnets:
        if not v.strip():
            continue
        if not sites_mod.networks([v]):
            raise HTTPException(422, f"{v} is not a subnet (write it like 10.20.0.0/16)")
        nets.append(str(sites_mod.networks([v])[0]))
    if body.collector_agent_id is not None:
        if body.collector_agent_id not in _agents(db, tids):
            raise HTTPException(422, "That agent is not enrolled in this workspace")
        clash = db.query(NetSite).filter(NetSite.tenant_id.in_(tids), NetSite.collector_agent_id == body.collector_agent_id,
                                         NetSite.id != (s.id or 0)).first()
        if clash:
            raise HTTPException(422, f"That agent already collects for the site {clash.name}")
    s.name, s.collector_agent_id, s.subnets = body.name.strip(), body.collector_agent_id, nets
    s.asset_ids = _check_assets(db, tids[0], body.asset_ids)
    db.commit()
    return _site_out(s, len(sites_mod.members(db, tids[0], [s])[s.id]), _agents(db, tids))


@router.post("/sites", dependencies=[Depends(_require_execute)])
def create_site(body: SiteIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetSite
    s = NetSite(tenant_id=_tids(db, current_user)[0], name=body.name, created_by=_who(current_user), subnets=[], asset_ids=[])
    db.add(s)
    db.flush()
    return _save_site(db, current_user, s, body)


@router.put("/sites/{site_id}", dependencies=[Depends(_require_execute)])
def update_site(site_id: int, body: SiteIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetSite
    s = db.get(NetSite, site_id)
    if s is None or s.tenant_id not in _tids(db, current_user):
        raise HTTPException(404, "Site not found")
    return _save_site(db, current_user, s, body)


@router.delete("/sites/{site_id}", dependencies=[Depends(_require_execute)])
def delete_site(site_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetSite
    s = db.get(NetSite, site_id)
    if s is None or s.tenant_id not in _tids(db, current_user):
        raise HTTPException(404, "Site not found")
    db.delete(s)
    db.commit()
    return {"deleted": True}


@collector_router.post("/collector/ingest")
def collector_ingest(body: Dict[str, Any] = Body(...), authorization: Optional[str] = Header(default=None),
                     db: Session = Depends(get_db)):
    """A branch collector agent forwards what it received / polled at its site (see sites.py for the format)."""
    from grc.routers.agents_router import _agent_by_api_token
    agent = _agent_by_api_token(db, authorization)
    try:
        return sites_mod.ingest(db, agent, body)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(413, str(exc))


@collector_router.get("/collector/devices")
def collector_devices(response: Response, authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    """The calling collector agent's own site devices with their SNMP logins, so it can poll them at the branch.
    Secrets are decrypted here and returned only to the agent that collects for the site (never logged or cached)."""
    from grc.routers.agents_router import _agent_by_api_token
    agent = _agent_by_api_token(db, authorization)
    response.headers["Cache-Control"] = "no-store"
    try:
        return sites_mod.collector_devices(db, agent)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


# ─── MCP ─────────────────────────────────────────────────────────────────────

@router.post("/mcp")
def mcp_endpoint(body: Any = Body(...), db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Network MCP server (JSON-RPC 2.0 over HTTP): read tools for everyone with view access, write tools need edit."""
    r = mcp.handle_for(db, _tids(db, current_user), current_user, body)
    return r if r is not None else Response(status_code=202)
