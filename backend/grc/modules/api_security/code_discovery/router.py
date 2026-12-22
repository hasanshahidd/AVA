"""API list from the code (/api-security/code): per repository, the routes its code defines, the APIs it calls and
the spec files it carries; a manual "Read APIs from code" per repo; one API's operations by source (spec, gateway,
code). Reads need asset inventory view; starting a read needs asset create (it may add APIs to the catalogue) and
is audited."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from grc.models import AssetRelationship, ITAsset, get_db
from grc.routers.auth_router import require_auth, require_tenant_permission

from .. import service
from ..router import _audit, _create, _tid
from . import catalogue, reader
from .models import ApiCodeRead

router = APIRouter(prefix="/api-security/code", tags=["API Security"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])


def _repos(db: Session, tid: int) -> list:
    rows = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type != "api").order_by(ITAsset.name).all()
    return [a for a in rows if reader.is_repo(a)]


@router.get("/repos", description="Every repository asset with the summary of its last API read")
def list_repos(db: Session = Depends(get_db), user=Depends(require_auth)):
    tid = _tid(db, user)
    repos = _repos(db, tid)
    reads = {r.asset_id: r for r in db.query(ApiCodeRead).filter(
        ApiCodeRead.tenant_id == tid, ApiCodeRead.asset_id.in_([a.id for a in repos] or [-1])).all()}
    return {"repos": [{"id": a.id, "name": a.name, "url": catalogue.repo_url(a), "read": reader.summary(reads.get(a.id))}
                      for a in repos]}


@router.get("/repos/{asset_id}", description="The last API read of one repository: routes, outbound calls, specs")
def get_repo(asset_id: int, db: Session = Depends(get_db), user=Depends(require_auth)):
    tid = _tid(db, user)
    a = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.id == asset_id).first()
    if not reader.is_repo(a):
        raise HTTPException(404, "Repository not found")
    row = db.query(ApiCodeRead).filter(ApiCodeRead.tenant_id == tid, ApiCodeRead.asset_id == a.id).first()
    try:
        result = json.loads(row.result) if row is not None and row.result else {}
    except ValueError:
        result = {}
    return {"id": a.id, "name": a.name, "url": catalogue.repo_url(a), "read": reader.summary(row),
            **{k: result.get(k) or [] for k in ("routes", "outbound", "unsafe", "specs", "frameworks", "linked_apis")},
            "files_read": result.get("files_read"), "truncated": bool(result.get("truncated"))}


class ReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_asset_id: Optional[int] = None      # "this repo serves that API": kept as a runs_in link


@router.post("/repos/{asset_id}/read", description="Read APIs from code: clone the repository and read it again")
def read_repo(asset_id: int, request: Request, body: Optional[ReadIn] = None, db: Session = Depends(get_db),
              user=Depends(_create)):
    tid = _tid(db, user)
    a = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.id == asset_id).first()
    if not reader.is_repo(a):
        raise HTTPException(404, "Repository not found")
    if not catalogue.repo_url(a):
        raise HTTPException(422, "This repository has no git URL to clone (an uploaded folder is removed after its scan).")
    api_id = body.api_asset_id if body else None
    if api_id is not None and service.get_api(db, tid, api_id)[0] is None:
        raise HTTPException(404, "API not found")
    row = db.query(ApiCodeRead).filter(ApiCodeRead.tenant_id == tid, ApiCodeRead.asset_id == a.id).first()
    if reader.is_running(row) or not reader.start_read(db.get_bind(), tid, a.id, trigger="manual",
                                                        api_asset_id=api_id, user_id=getattr(user, "id", None)):
        return {"status": "running", "already_running": True}
    _audit(db, request, user, a, "api_security.code_read_started", f"Read APIs from code: {a.name}",
           {"api_asset_id": api_id})
    return {"status": "running"}


@router.get("/apis/{asset_id}/operations", description="One API's operations by source: spec, gateway, code")
def api_operations(asset_id: int, db: Session = Depends(get_db), user=Depends(require_auth)):
    tid = _tid(db, user)
    api, _ = service.get_api(db, tid, asset_id)
    if api is None:
        raise HTTPException(404, "API not found")
    repo_ids = [r[0] for r in db.query(AssetRelationship.target_asset_id).filter(
        AssetRelationship.source_asset_id == api.id, AssetRelationship.relationship_type == catalogue.RUNS_IN).all()]
    names = dict(db.query(ITAsset.id, ITAsset.name).filter(ITAsset.id.in_(repo_ids or [-1])).all())
    code = []
    for row in db.query(ApiCodeRead).filter(ApiCodeRead.tenant_id == tid, ApiCodeRead.asset_id.in_(repo_ids or [-1])).all():
        try:
            routes = (json.loads(row.result or "{}") or {}).get("routes") or []
        except ValueError:
            continue
        code += [{**r, "source": "code", "repo_id": row.asset_id, "repo": names.get(row.asset_id)}
                 for r in routes if r.get("api_asset_id") == api.id]
    docs = catalogue.documented_ops(db, api)
    base = catalogue.base_path(api)
    for d in docs:
        d["in_code"] = any(catalogue.method_ok(r["method"], d["method"]) and catalogue.path_matches(r["path"], d["path"], base)
                           for r in code)
    return {"api_id": api.id, "documented": docs[:3000], "code": code[:3000],
            "repos": [{"id": i, "name": names.get(i)} for i in repo_ids]}
