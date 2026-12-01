"""/contracts: contract management (customer SLAs, internal OLAs, supplier contracts).

GET    /contracts                       the register, with effective status and covered assets
GET    /contracts/summary               counts by effective status
GET    /contracts/options               pickers: customers, departments, SLAs, owners, assets
GET    /contracts/for-ticket/{id}       live contracts covering a Help Desk ticket
GET    /contracts/for-asset/{id}        contracts listing an IT asset
GET    /contracts/{id}                  one contract
GET    /contracts/{id}/hours            hours bank: current period, per-period history, tickets
POST   /contracts                       create                       -> {id}
PUT    /contracts/{id}                  edit (only the keys sent)    -> {id}
DELETE /contracts/{id}                  remove (children are detached, documents deleted)
GET    /contracts/import/template       CSV template for the bulk import
POST   /contracts/import/analyze        sheet -> suggested column mapping (no writes)
POST   /contracts/import/preview        dry run: per-row result, rolled back
POST   /contracts/import/commit         import (all-or-nothing)
POST   /contracts/import/documents      ZIP of signed documents -> their contracts (bulk_documents.py)
+ the document repository (documents.py): /contracts/{id}/documents ...

Reads need helpdesk:tickets:view (agents see the contract on a ticket); writes need
helpdesk:settings:manage (Help Desk admins). Literal routes come before /{id}.
"""
from __future__ import annotations

import json
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import GRCUser, ITAsset, Team, get_db
from grc.models._60_helpdesk_native_models import (
    HDCustomer, HDDepartment, HDServiceLevelAgreement, HDTicket,
)
from grc.routers.auth_router import get_user_primary_tenant, require_auth, require_tenant_permission

from grc.modules.helpdesk_native.audit import hd_audit

from . import bulk_documents, documents, hours, importer, service

router = APIRouter(prefix="/contracts", tags=["Contract Management"])

_can_view = require_tenant_permission("helpdesk:tickets:view")
_can_manage = require_tenant_permission("helpdesk:settings:manage")


def _tenant(current_user: GRCUser, db: Session) -> int:
    tid = get_user_primary_tenant(current_user, db)
    if not tid:
        raise HTTPException(status_code=400, detail="User is not assigned to any tenant.")
    return tid


def _actor(current_user: GRCUser) -> Optional[str]:
    return getattr(current_user, "email", None) or getattr(current_user, "username", None)


class ContractBody(BaseModel):
    """Writable fields. Loose types on purpose: the service validates and coerces, so a
    bad value is a readable 400; anything else the client echoes back is ignored."""
    model_config = ConfigDict(extra="ignore")

    reference: Optional[Any] = None
    title: Optional[Any] = None
    kind: Optional[Any] = None
    contract_type: Optional[Any] = None
    customer_id: Optional[Any] = None
    department_id: Optional[Any] = None
    supplier_name: Optional[Any] = None
    supplier_contact: Optional[Any] = None
    supplier_email: Optional[Any] = None
    supplier_phone: Optional[Any] = None
    support_reference: Optional[Any] = None
    po_number: Optional[Any] = None
    po_date: Optional[Any] = None
    supplier_terms: Optional[Any] = None
    sla_id: Optional[Any] = None
    start_date: Optional[Any] = None
    end_date: Optional[Any] = None
    auto_renew: Optional[Any] = None
    notice_days: Optional[Any] = None
    value: Optional[Any] = None
    currency: Optional[Any] = None
    owner_user_id: Optional[Any] = None
    parent_id: Optional[Any] = None
    relation: Optional[Any] = None
    primary_contact: Optional[Any] = None
    secondary_contact: Optional[Any] = None
    accountable_type: Optional[Any] = None
    accountable_id: Optional[Any] = None
    responsible_type: Optional[Any] = None
    responsible_id: Optional[Any] = None
    alert_days: Optional[Any] = None
    hours_total: Optional[Any] = None
    hours_period: Optional[Any] = None
    hours_rollover: Optional[Any] = None
    uc_response_minutes: Optional[Any] = None  # r18 underpinning-contract targets
    uc_resolve_minutes: Optional[Any] = None
    uc_calendar_sla_id: Optional[Any] = None
    status: Optional[Any] = None
    notes: Optional[Any] = None
    asset_ids: Optional[List[Any]] = None


def _audit(db: Session, tid: int, user: GRCUser, action: str, cid: int, data: dict) -> None:
    """Field NAMES only, never the values (contract text / contacts stay out of the log)."""
    hd_audit(db, tenant_id=tid, actor_email=_actor(user), action=action, entity="contract", entity_id=cid,
             after={"fields_set": sorted(k for k, v in data.items() if v not in (None, ""))})
    db.commit()


def _write(fn):
    try:
        return fn()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("", dependencies=[Depends(_can_view)])
def list_contracts(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return service.list_contracts(db, _tenant(current_user, db))


@router.get("/summary", dependencies=[Depends(_can_view)])
def contracts_summary(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return service.summary(db, _tenant(current_user, db))


@router.get("/options", dependencies=[Depends(_can_view)])
def contract_options(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    return {
        "kinds": list(service.KINDS),
        "contract_types": list(service.CONTRACT_TYPES),
        "customers": [{"id": i, "name": n} for i, n in db.query(HDCustomer.id, HDCustomer.customer_name)
                      .filter(HDCustomer.tenant_id == tid).order_by(HDCustomer.customer_name)],
        "departments": [{"id": i, "name": n} for i, n in db.query(HDDepartment.id, HDDepartment.name)
                        .filter(HDDepartment.tenant_id == tid).order_by(HDDepartment.name)],
        "slas": [{"id": i, "name": n, "enabled": bool(e)} for i, n, e in
                 db.query(HDServiceLevelAgreement.id, HDServiceLevelAgreement.service_level,
                          HDServiceLevelAgreement.enabled)
                 .filter(HDServiceLevelAgreement.tenant_id == tid).order_by(HDServiceLevelAgreement.service_level)],
        "owners": [{"id": u.id, "name": u.display_name or u.username, "email": u.email}
                   for u in db.query(GRCUser).filter(GRCUser.is_active.is_(True)).order_by(GRCUser.username)],
        "teams": [{"id": i, "name": n} for i, n in db.query(Team.id, Team.name)
                  .filter(Team.tenant_id == tid, Team.is_active.is_(True)).order_by(Team.name)],
        "relations": list(service.RELATIONS),
        "assets": [{"id": i, "name": n, "ip": ip} for i, n, ip in
                   db.query(ITAsset.id, ITAsset.name, ITAsset.ip_address)
                   .filter(ITAsset.tenant_id == tid, func.coalesce(ITAsset.status, "") != "adhoc")
                   .order_by(ITAsset.name)],
    }


@router.get("/for-ticket/{ticket_id}", dependencies=[Depends(_can_view)])
def contracts_for_ticket(ticket_id: int, db: Session = Depends(get_db),
                         current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    t = db.query(HDTicket).filter(HDTicket.id == ticket_id, HDTicket.tenant_id == tid).first()
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found.")
    return service.contracts_for_ticket(db, t)


@router.get("/for-asset/{asset_id}", dependencies=[Depends(_can_view)])
def contracts_for_asset(asset_id: int, db: Session = Depends(get_db),
                        current_user: GRCUser = Depends(require_auth)):
    return service.contracts_for_asset(db, _tenant(current_user, db), asset_id)


_IMPORT_MAX = 15 * 1024 * 1024


async def _sheet(file: UploadFile) -> bytes:
    content = await file.read(_IMPORT_MAX + 1)
    if len(content) > _IMPORT_MAX:
        raise HTTPException(status_code=413, detail="File too large (max 15 MB).")
    if not content:
        raise HTTPException(status_code=400, detail="Empty file.")
    return content


@router.get("/import/template", dependencies=[Depends(_can_manage)])
def import_template():
    return Response(importer.template_csv(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="contracts-import-template.csv"'})


@router.post("/import/analyze", dependencies=[Depends(_can_manage)])
async def import_analyze(file: UploadFile = File(...), current_user: GRCUser = Depends(require_auth)):
    content = await _sheet(file)
    try:
        return importer.analyze(content, file.filename or "upload")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 — an unreadable workbook is the user's file, not a 500
        raise HTTPException(status_code=400, detail=f"Could not read the file: {exc}")


async def _import(file: UploadFile, mapping: str, commit: bool, db: Session, current_user: GRCUser):
    tid = _tenant(current_user, db)
    try:
        colmap = json.loads(mapping)
        if not isinstance(colmap, dict):
            raise ValueError
        colmap = {str(k): v for k, v in colmap.items() if isinstance(v, str)}
    except ValueError:
        raise HTTPException(status_code=400, detail="mapping must be a JSON object {column: field}.")
    content = await _sheet(file)
    try:
        res = importer.run(db, tid, content, file.filename or "upload", colmap, commit=commit,
                           user=_actor(current_user))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    if res["committed"]:
        hd_audit(db, tenant_id=tid, actor_email=_actor(current_user), action="contract.import",
                 entity="contract", entity_id=None, after={"created": res["created"]})
        db.commit()
    return res


@router.post("/import/preview", dependencies=[Depends(_can_manage)])
async def import_preview(file: UploadFile = File(...), mapping: str = Form(...), db: Session = Depends(get_db),
                         current_user: GRCUser = Depends(require_auth)):
    return await _import(file, mapping, False, db, current_user)


@router.post("/import/commit", dependencies=[Depends(_can_manage)])
async def import_commit(file: UploadFile = File(...), mapping: str = Form(...), db: Session = Depends(get_db),
                        current_user: GRCUser = Depends(require_auth)):
    return await _import(file, mapping, True, db, current_user)


router.include_router(bulk_documents.router)  # before documents: /import/documents is not /{contract_id}/documents
router.include_router(documents.router)


@router.get("/{contract_id}", dependencies=[Depends(_can_view)])
def get_contract(contract_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    return _write(lambda: service.get_contract(db, tid, contract_id))


@router.get("/{contract_id}/hours", dependencies=[Depends(_can_view)])
def contract_hours(contract_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    c = _write(lambda: service._get(db, tid, contract_id))
    return hours.bank(db, c) or {"contract_id": c.id, "reference": c.reference, "hours_total": None}


@router.post("", dependencies=[Depends(_can_manage)])
def create_contract(body: ContractBody, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    try:
        data = body.model_dump(exclude_unset=True)
        row = service.create_contract(db, tid, data, user=_actor(current_user))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    _audit(db, tid, current_user, "contract.create", row.id, data)
    return {"id": row.id}


@router.put("/{contract_id}", dependencies=[Depends(_can_manage)])
def update_contract(contract_id: int, body: ContractBody, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    try:
        data = body.model_dump(exclude_unset=True)
        row = _write(lambda: service.update_contract(db, tid, contract_id, data))
    except HTTPException:
        db.rollback()
        raise
    _audit(db, tid, current_user, "contract.update", row.id, data)
    return {"id": row.id}


@router.delete("/{contract_id}", dependencies=[Depends(_can_manage)])
def delete_contract(contract_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    _write(lambda: service.delete_contract(db, tid, contract_id))
    _audit(db, tid, current_user, "contract.delete", contract_id, {})
    return {"ok": True}
