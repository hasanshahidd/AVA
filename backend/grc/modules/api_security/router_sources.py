"""API catalogue: categories (domain, channel, exposure, sensitivity), the bank API map, and the extra
discovery sources (mobile app file, web front-end, traffic files, candidates from existing data, developer
portal, manual entry + CSV). Same permissions as the catalogue router: reads need inventory view, adds need
inventory create, a classification change needs inventory edit. Every add and every manual classification is
audited. Nothing found here is scanned: a person starts the scan."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from grc.models import get_db
from grc.routers.auth_router import require_auth, require_tenant_permission

from . import classify, service
from .router import _audit as _audit_row, _create, _edit, _read_upload, _tid
from .sources import candidates, manual, mobile_app, portal, traffic, web_frontend
from .sources.upsert import add_many

router = APIRouter(prefix="/api-security", tags=["API Security"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])


def _audit(db: Session, request: Request, user, tid: int, action: str, summary: str, after: dict,
           asset=None) -> None:
    """router._audit, then commit (a source run has already committed its APIs)."""
    _audit_row(db, request, user, asset, action, summary, after, tid=tid)
    db.commit()


def _ids(out: dict) -> list:
    return [x["id"] for x in out.get("added", []) + out.get("updated", [])]


# ── categories + map ─────────────────────────────────────────────────────────────────────────

@router.get("/categories", description="The domain, channel, exposure and sensitivity lists (api_categories.yaml)")
def get_categories():
    return classify.public_lists()


@router.get("/map", description="Bank API map: channels -> gateway -> domains, with API and open-finding counts; "
                                "classifies any API not classified yet (manual choices kept)")
def get_map(db: Session = Depends(get_db), user=Depends(require_auth)):
    return classify.bank_map(db, _tid(db, user))


@router.get("/apis/{asset_id}/classification", description="One API's categories, why, and each operation's")
def get_classification(asset_id: int, db: Session = Depends(get_db), user=Depends(require_auth)):
    a, _ = service.get_api(db, _tid(db, user), asset_id)
    if a is None:
        raise HTTPException(404, "API not found")
    eff = classify.apply(db, a)
    db.commit()
    return {**eff, "operations_classified": classify.operations_view(db, a)}


class ClassificationIn(BaseModel):
    """A person's choice per field; null puts that field back to automatic."""
    model_config = ConfigDict(extra="forbid")
    domain: Optional[str] = Field(None, max_length=40)
    channels: Optional[List[str]] = Field(None, max_length=10)
    exposure: Optional[str] = Field(None, max_length=20)
    sensitivity: Optional[List[str]] = Field(None, max_length=5)


@router.put("/apis/{asset_id}/classification", description="Set (or clear) the manual classification of one API")
def put_classification(asset_id: int, body: ClassificationIn, request: Request, db: Session = Depends(get_db),
                       user=Depends(_edit)):
    tid = _tid(db, user)
    a, _ = service.get_api(db, tid, asset_id)
    if a is None:
        raise HTTPException(404, "API not found")
    before = classify.effective(a.platform_properties or {})
    try:
        eff = classify.set_manual(db, a, body.model_dump(exclude_unset=True), user=user)
    except ValueError as e:
        db.rollback()
        raise HTTPException(422, str(e))
    changed = body.model_dump(exclude_unset=True)
    _audit(db, request, user, tid, "api_security.classification_changed",
           f"API {a.name}: classification set by hand ({', '.join(sorted(changed)) or 'nothing'})",
           {"set": changed, "before": {k: before.get(k) for k in classify.FIELDS}}, asset=a)
    return {**eff, "operations_classified": classify.operations_view(db, a)}


# ── sources ──────────────────────────────────────────────────────────────────────────────────

@router.post("/sources/mobile-app", description="APK or IPA: static read of the API hosts and paths the app calls")
async def source_mobile_app(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db),
                            user=Depends(_create)):
    tid = _tid(db, user)
    raw = await _read_upload(file, mobile_app.MAX_APP_BYTES, "app file")
    try:
        r = mobile_app.extract(raw)
    except mobile_app.AppFileError as e:
        raise HTTPException(422, str(e))
    name = (file.filename or "app")[:200]
    # secrets: kind + file only; the value is never stored
    out = add_many(db, tid, r["found"].routes(), source="mobile_app", label="Mobile app file", channel="mobile",
                   user=user, detail={"app_file": name, "app_id": r["app_id"], "secrets": r["secrets"][:50]})
    out.update({k: r[k] for k in ("kind", "secrets", "entries_read", "bytes_read", "app_id", "unattached_paths")})
    _audit(db, request, user, tid, "api_security.source_mobile_app", f"Mobile app file {name}: "
           f"{len(out['added'])} APIs added, {len(out['updated'])} updated, {len(r['secrets'])} secret findings",
           {"file": name, "api_ids": _ids(out), "secrets": [f"{s['kind']} in {s['location']}" for s in r["secrets"]]})
    return out


class UrlIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(..., min_length=8, max_length=2000)
    base_url: Optional[str] = Field(None, max_length=2000)


@router.post("/sources/web-frontend", description="Web banking URL: GET the page and its same-origin scripts, "
                                                  "read the API calls in them")
def source_web_frontend(body: UrlIn, request: Request, db: Session = Depends(get_db), user=Depends(_create)):
    tid = _tid(db, user)
    try:
        r = web_frontend.crawl(db, tid, body.url)
    except (service.CatalogueError, web_frontend.FrontendError) as e:
        raise HTTPException(422, str(e))
    out = add_many(db, tid, r["found"].routes(), source="web_frontend", label="Web front-end", channel="web",
                   user=user, detail={"page": body.url[:500]})
    out.update({"fetched": r["fetched"], "not_fetched": r["skipped"], "bytes": r["bytes"]})
    _audit(db, request, user, tid, "api_security.source_web_frontend", f"Web front-end {body.url[:200]}: "
           f"{len(out['added'])} APIs added, {len(out['updated'])} updated ({len(r['fetched'])} GETs)",
           {"url": body.url, "fetched": r["fetched"], "api_ids": _ids(out)})
    return out


@router.post("/sources/traffic", description="HAR or access log (nginx/Apache, IIS W3C, HAProxy, F5, CSV): "
                                             "endpoints with call counts")
async def source_traffic(request: Request, file: UploadFile = File(...), base_url: Optional[str] = Form(None),
                         db: Session = Depends(get_db), user=Depends(_create)):
    tid = _tid(db, user)
    raw = await _read_upload(file, traffic.MAX_TRAFFIC_BYTES, "traffic file")
    try:
        r = traffic.parse(raw, base_url)
    except traffic.TrafficError as e:
        raise HTTPException(422, str(e))
    name = (file.filename or "traffic")[:200]
    label = "HAR file" if r["format"] == "har" else "Access log"
    out = add_many(db, tid, r["routes"], source="har" if r["format"] == "har" else "access_log", label=label,
                   channel="web" if r["format"] == "har" else None, user=user,
                   detail={"file": name, "format": r["format"], "file_sha256": r["file_sha256"]})
    out.update({k: r[k] for k in ("format", "lines", "used")})
    _audit(db, request, user, tid, "api_security.source_traffic", f"{label} {name}: {len(out['added'])} APIs "
           f"added, {len(out['updated'])} updated from {r['used']} calls", {"file": name, "format": r["format"],
                                                                         "api_ids": _ids(out)})
    return out


@router.get("/sources/candidates", description="Hosts already in the inventory / EASM that look like an API "
                                               "(no scan; probe one with POST /api-security/probe)")
def source_candidates(db: Session = Depends(get_db), user=Depends(require_auth)):
    return {"candidates": candidates.list_candidates(db, _tid(db, user))}


@router.post("/sources/portal", description="Developer portal or spec URL: GET it (same guards) and add the "
                                            "OpenAPI / Swagger / Postman specs it is or links to")
def source_portal(body: UrlIn, request: Request, db: Session = Depends(get_db), user=Depends(_create)):
    tid = _tid(db, user)
    try:
        out = portal.read_portal(db, tid, body.url, body.base_url, user=user)
    except service.CatalogueError as e:
        db.rollback()
        raise HTTPException(422, str(e))
    _audit(db, request, user, tid, "api_security.source_portal", f"Developer portal {body.url[:200]}: "
           f"{sum(1 for s in out['specs'] if s.get('api_asset_id'))} specs added",
           {"url": body.url, "specs": out["specs"]})
    return out


class ManualIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=255)
    base_url: str = Field(..., min_length=8, max_length=2000)
    domain: Optional[str] = Field(None, max_length=40)
    channel: Optional[str] = Field(None, max_length=200)
    owner: Optional[str] = Field(None, max_length=255)
    exposure: Optional[str] = Field(None, max_length=20)
    auth_type: Optional[str] = Field(None, max_length=80)
    notes: Optional[str] = Field(None, max_length=4000)


@router.post("/sources/manual", description="Add one API by hand")
def source_manual(body: ManualIn, request: Request, db: Session = Depends(get_db), user=Depends(_create)):
    tid = _tid(db, user)
    try:
        a, created = manual.add_manual(db, tid, body.model_dump(), user=user)
    except (service.CatalogueError, ValueError) as e:
        db.rollback()
        raise HTTPException(422, str(e))
    db.commit()
    _audit(db, request, user, tid, "api_security.api_added_manually", f"API {a.name} {'added' if created else 'updated'} "
           "by hand", body.model_dump(), asset=a)
    return {"id": a.id, "created": created}


@router.post("/sources/manual-csv", description="Add APIs from a CSV: name, base_url, domain, channel, owner, "
                                                "exposure, auth_type, notes")
async def source_manual_csv(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db),
                            user=Depends(_create)):
    tid = _tid(db, user)
    raw = await _read_upload(file, manual.MAX_CSV_BYTES, "CSV")
    try:
        out = manual.add_csv(db, tid, raw, user=user)
    except service.CatalogueError as e:
        raise HTTPException(422, str(e))
    _audit(db, request, user, tid, "api_security.source_manual_csv", f"API CSV {(file.filename or '')[:200]}: "
           f"{len(out['added'])} added, {len(out['updated'])} updated, {len(out['errors'])} rows refused",
           {"api_ids": _ids(out), "errors": out["errors"][:50]})
    return out
