"""/contracts: contract management (customer SLAs, internal OLAs, supplier contracts).

GET    /contracts                       the register, with effective status and covered assets
GET    /contracts/summary               counts by effective status
GET    /contracts/options               pickers: customers, departments, SLAs, owners, assets
GET    /contracts/for-ticket/{id}       live contracts covering a Help Desk ticket
GET    /contracts/for-asset/{id}        contracts listing an IT asset
GET    /contracts/{id}                  one contract
POST   /contracts                       create                       -> {id}
PUT    /contracts/{id}                  edit (only the keys sent)    -> {id}
DELETE /contracts/{id}                  remove

Reads need helpdesk:tickets:view (agents see the contract on a ticket); writes need
helpdesk:settings:manage (Help Desk admins). Literal routes come before /{id}.
"""
from __future__ import annotations

from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import GRCUser, ITAsset, get_db
from grc.models._60_helpdesk_native_models import (
    HDCustomer, HDDepartment, HDServiceLevelAgreement, HDTicket,
)
from grc.routers.auth_router import get_user_primary_tenant, require_auth, require_tenant_permission

from . import service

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
    supplier_terms: Optional[Any] = None
    sla_id: Optional[Any] = None
    start_date: Optional[Any] = None
    end_date: Optional[Any] = None
    auto_renew: Optional[Any] = None
    notice_days: Optional[Any] = None
    value: Optional[Any] = None
    currency: Optional[Any] = None
    owner_user_id: Optional[Any] = None
    status: Optional[Any] = None
    notes: Optional[Any] = None
    asset_ids: Optional[List[Any]] = None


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


@router.get("/{contract_id}", dependencies=[Depends(_can_view)])
def get_contract(contract_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    return _write(lambda: service.get_contract(db, tid, contract_id))


@router.post("", dependencies=[Depends(_can_manage)])
def create_contract(body: ContractBody, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    try:
        row = service.create_contract(db, tid, body.model_dump(exclude_unset=True), user=_actor(current_user))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    return {"id": row.id}


@router.put("/{contract_id}", dependencies=[Depends(_can_manage)])
def update_contract(contract_id: int, body: ContractBody, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    try:
        row = _write(lambda: service.update_contract(db, tid, contract_id, body.model_dump(exclude_unset=True)))
    except HTTPException:
        db.rollback()
        raise
    return {"id": row.id}


@router.delete("/{contract_id}", dependencies=[Depends(_can_manage)])
def delete_contract(contract_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    _write(lambda: service.delete_contract(db, tid, contract_id))
    return {"ok": True}
