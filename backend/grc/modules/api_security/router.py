"""API catalogue (/api-security): list, upload a spec, detail, settings, probe web assets for a spec, scan.
Reads need asset inventory view; changes need create/edit; a scan, and marking an API test environment
(scans may then write), need the pen-test scan permission (Administrator passes). Every settings and login
change is audited. The API's login value is write-only: never returned, never logged."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from grc.models import get_db
from grc.rich_audit import write_rich_audit_log
from grc.modules.pentest.router import _require_scan
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import runner, scheduling, service, summary, test_users
from .spec_parser import MAX_SPEC_BYTES, SpecError

router = APIRouter(prefix="/api-security", tags=["API Security"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
_create = require_tenant_permission("assets:asset_inventory:create")
_edit = require_tenant_permission("assets:asset_inventory:edit")


def _tid(db: Session, user) -> int:
    t = get_user_tenants(user, db)
    if not t:
        raise HTTPException(404, "No tenant")
    return t[0]


def _require_write_mode(request: Request, db: Session) -> None:
    """test_environment=True lets scans create, change and delete data: pen-test scan permission or admin."""
    _require_scan(request=request, token=request.cookies.get("grc_auth_token"),
                  authorization=request.headers.get("Authorization"), db=db)


def _audit(db: Session, request: Request, user, asset, action: str, summary: str, after: dict,
           tid: int | None = None) -> None:
    """The one audit writer of the API catalogue: a row on the API asset, or on the catalogue (asset None, tid
    given). `after` never carries a login value."""
    write_rich_audit_log(db=db, tenant_id=asset.tenant_id if asset is not None else tid,
                         user_id=getattr(user, "id", None), action=action,
                         resource_type="it_asset" if asset is not None else "api_catalogue",
                         resource_id=asset.id if asset is not None else tid,
                         resource_name=asset.name if asset is not None else "API catalogue",
                         summary=summary, after=after, ip_address=request.client.host if request.client else None)


async def _read_upload(file: UploadFile, cap: int, what: str) -> bytes:
    """An upload, refused with 413 past `cap` bytes (reads at most cap + 1)."""
    raw = await file.read(cap + 1)
    if len(raw) > cap:
        raise HTTPException(413, f"The {what} is larger than {cap // (1024 * 1024)} MB.")
    return raw
    db.commit()


@router.get("/apis", description="Every API in the catalogue with its open findings")
def list_apis(db: Session = Depends(get_db), user=Depends(require_auth)):
    return {"apis": service.list_apis(db, _tid(db, user))}


@router.get("/apis/{asset_id}", description="One API: settings, operations, open findings")
def get_api(asset_id: int, db: Session = Depends(get_db), user=Depends(require_auth)):
    out = service.api_detail(db, _tid(db, user), asset_id)
    if out is None:
        raise HTTPException(404, "API not found")
    return out


@router.post("/apis", description="Upload an OpenAPI/Swagger, Postman or GraphQL file: one new API asset")
async def upload_api(
    request: Request,
    file: UploadFile = File(...),
    base_url: Optional[str] = Form(None),
    name: Optional[str] = Form(None),
    internet_facing: bool = Form(False),
    test_environment: bool = Form(False),
    rate_limit_rps: Optional[int] = Form(None),
    host_asset_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
    user=Depends(_create),
):
    if test_environment:
        _require_write_mode(request, db)
    raw = await _read_upload(file, MAX_SPEC_BYTES, "file")
    try:
        a = service.create_api(db, _tid(db, user), text=raw.decode("utf-8", "replace"),
                               filename=(file.filename or "")[:255], base_url=base_url, name=name,
                               internet_facing=internet_facing, test_environment=test_environment,
                               rate_limit_rps=rate_limit_rps, host_asset_id=host_asset_id, user=user)
    except (SpecError, service.CatalogueError) as e:
        db.rollback()
        raise HTTPException(422, str(e))
    _audit(db, request, user, a, "api_security.api_added", f"API {a.name} added to the catalogue",
           {"base_url": a.platform_properties.get("base_url"), "test_environment": test_environment,
            "rate_limit_rps": a.platform_properties.get("rate_limit_rps"), "internet_facing": internet_facing})
    return service.api_detail(db, a.tenant_id, a.id)


class ApiSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    test_environment: Optional[bool] = None       # True allows write calls (POST/PUT/DELETE) in scans
    rate_limit_rps: Optional[int] = Field(None, ge=1, le=50)
    rate_burst: Optional[int] = Field(None, ge=service.BURST_MIN, le=service.BURST_MAX)
    rate_limit_check: Optional[bool] = None       # production API: the burst check runs only when this is on
    internet_facing: Optional[bool] = None
    auth_header: Optional[str] = Field(None, max_length=80, pattern=r"^[A-Za-z0-9\-]*$")
    auth_scheme: Optional[str] = Field(None, pattern=r"^(bearer|raw)$")
    auth_value: Optional[str] = Field(None, max_length=8000)   # None keep, "" remove


@router.patch("/apis/{asset_id}", description="Change test environment, speed limit, internet-facing or the login")
def update_api(asset_id: int, body: ApiSettingsIn, request: Request, db: Session = Depends(get_db),
               user=Depends(_edit)):
    tid = _tid(db, user)
    if body.test_environment:
        _require_write_mode(request, db)
    try:
        a = service.update_api(db, tid, asset_id, **body.model_dump())
    except service.CatalogueError as e:
        raise HTTPException(404, str(e))
    changed = body.model_dump(exclude_none=True)
    if "auth_value" in changed:
        changed["auth_value"] = "set" if changed["auth_value"] else "removed"   # never the value
    _audit(db, request, user, a, "api_security.settings_changed",
           f"API {a.name}: changed {', '.join(sorted(changed)) or 'nothing'}", changed)
    return service.api_detail(db, tid, asset_id)


class TestUserIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(..., min_length=1, max_length=40)
    role_level: int = Field(1, ge=1, le=100)      # higher = more privileged
    label: Optional[str] = Field(None, max_length=80)
    token: str = Field(..., min_length=1, max_length=8000)   # write-only


@router.post("/apis/{asset_id}/test-users", description="Add a test login (role + token) for the role checks")
def add_test_user(asset_id: int, body: TestUserIn, request: Request, db: Session = Depends(get_db),
                  user=Depends(_edit)):
    tid = _tid(db, user)
    try:
        u = test_users.add_test_user(db, tid, asset_id, role=body.role, role_level=body.role_level,
                                     label=body.label, token=body.token)
    except service.CatalogueError as e:
        db.rollback()
        raise HTTPException(422, str(e))
    a, _ = service.get_api(db, tid, asset_id)
    _audit(db, request, user, a, "api_security.test_user_added", f"API {a.name}: test user added ({u.role})",
           {"role": u.role, "role_level": u.role_level, "label": u.label, "token": "set"})
    return service.api_detail(db, tid, asset_id)


@router.delete("/apis/{asset_id}/test-users/{user_id}", description="Remove a test login")
def remove_test_user(asset_id: int, user_id: int, request: Request, db: Session = Depends(get_db),
                     user=Depends(_edit)):
    tid = _tid(db, user)
    u = test_users.remove_test_user(db, tid, asset_id, user_id)
    if u is None:
        raise HTTPException(404, "Test user not found")
    a, _ = service.get_api(db, tid, asset_id)
    _audit(db, request, user, a, "api_security.test_user_removed", f"API {a.name}: test user removed ({u.role})",
           {"role": u.role, "label": u.label, "token": "removed"})
    return service.api_detail(db, tid, asset_id)


class ProbeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_ids: Optional[List[int]] = None   # default: every web asset in the inventory


@router.post("/probe", description="Look for a published spec (swagger.json, openapi.json, v3/api-docs) on web assets")
def probe(body: ProbeIn, db: Session = Depends(get_db), user=Depends(_create)):
    return service.probe_web_assets(db, _tid(db, user), body.asset_ids, user=user)


_DEPTH = r"^(basic|medium|deep|super)$"


class ScanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    depth: str = Field(scheduling.DEFAULT_DEPTH, pattern=_DEPTH)


@router.post("/apis/{asset_id}/scan", dependencies=[Depends(_require_scan)],
             description="Scan one API at a depth (basic, medium, deep, super). Read-only at every depth but "
                         "super, which needs a test-environment API. Queued when the parallel limit is reached.")
def scan_api(asset_id: int, body: Optional[ScanIn] = None, db: Session = Depends(get_db),
             user=Depends(require_auth)):
    try:
        return runner.start_api_scan(db, _tid(db, user), asset_id, (body or ScanIn()).depth)
    except service.CatalogueError as e:
        raise HTTPException(409, str(e))


class BulkScanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_ids: Optional[List[int]] = Field(None, max_length=1000)    # None = every API in the catalogue
    depth: str = Field(scheduling.DEFAULT_DEPTH, pattern=_DEPTH)


@router.post("/scan", dependencies=[Depends(_require_scan)],
             description="Scan all or the selected APIs: each is checked on its own (spec, depth, address) and "
                         "queued; at most max_parallel run at once")
def scan_many(body: BulkScanIn, db: Session = Depends(get_db), user=Depends(require_auth)):
    tid = _tid(db, user)
    out = scheduling.enqueue(db, tid, body.asset_ids, body.depth)
    engine = db.get_bind()
    out["started_jobs"] = scheduling.dispatch(engine, tid, scheduling.thread_start(engine))
    return out


class CatalogueSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_parallel: Optional[int] = Field(None, ge=1, le=scheduling.MAX_PARALLEL)
    schedule_seconds: Optional[int] = Field(None, ge=scheduling.MIN_SCHEDULE_S)   # null = manual only
    schedule_depth: Optional[str] = Field(None, pattern=_DEPTH)


@router.get("/settings", description="Catalogue settings: parallel API scans and the whole-catalogue schedule")
def get_settings(db: Session = Depends(get_db), user=Depends(require_auth)):
    return scheduling.settings_view(db, _tid(db, user))


@router.patch("/settings", dependencies=[Depends(_require_scan)],
              description="Change the parallel limit or the whole-catalogue schedule (a schedule starts scans)")
def patch_settings(body: CatalogueSettingsIn, request: Request, db: Session = Depends(get_db),
                   user=Depends(_edit)):
    tid = _tid(db, user)
    data = body.model_dump(exclude_unset=True)
    try:
        out = scheduling.update_settings(db, tid, data)
    except service.CatalogueError as e:
        raise HTTPException(422, str(e))
    _audit(db, request, user, None, "api_security.catalogue_settings_changed",
           f"API catalogue: changed {', '.join(sorted(data)) or 'nothing'}", data, tid=tid)
    db.commit()
    return out


class ScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schedule_seconds: Optional[int] = Field(None, ge=scheduling.MIN_SCHEDULE_S)    # null = no own schedule
    depth: str = Field(scheduling.DEFAULT_DEPTH, pattern=_DEPTH)


@router.put("/apis/{asset_id}/schedule", dependencies=[Depends(_require_scan)],
            description="This API's own scan schedule (overrides the catalogue schedule); null removes it")
def put_schedule(asset_id: int, body: ScheduleIn, request: Request, db: Session = Depends(get_db),
                 user=Depends(_edit)):
    tid = _tid(db, user)
    try:
        a = scheduling.set_api_schedule(db, tid, asset_id, body.schedule_seconds, body.depth)
    except service.CatalogueError as e:
        raise HTTPException(422, str(e))
    _audit(db, request, user, a, "api_security.schedule_changed", f"API {a.name}: scan schedule changed",
           body.model_dump())
    return service.api_detail(db, tid, asset_id)


@router.get("/summary", description="OWASP API Top 10 counts per API and for the catalogue, worst APIs first")
def owasp_summary(asset_id: Optional[int] = None, db: Session = Depends(get_db), user=Depends(require_auth)):
    return summary.owasp_summary(db, _tid(db, user), asset_id)
