"""AI systems register API (/ai-systems, gap 3): hand-entered AI systems, the Help Desk AI use cases, and AI risks.
Read with assets:ai_governance:view; add, change and delete with assets:ai_governance:manage. Every change is audited."""
from __future__ import annotations

from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from grc.models import Tenant, get_db
from grc.routers.admin_router import check_permission, require_permission

from . import export, risks, service, summary as summary_mod
from .models import AiSystem

VIEW = "assets:ai_governance:view"
MANAGE = "assets:ai_governance:manage"
URL = "/ai/systems"
router = APIRouter(prefix="/ai-systems", tags=["AI systems"])
require_view = require_permission(VIEW)
require_manage = require_permission(MANAGE)


class SystemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., max_length=200)
    kind: str = Field(..., max_length=20)
    stage: str = Field(..., max_length=20)
    purpose: Optional[str] = Field(None, max_length=4000)
    owner_user_id: Optional[int] = None
    model: Optional[str] = Field(None, max_length=200)
    vendor: Optional[str] = Field(None, max_length=200)
    data_classes: List[str] = Field(default_factory=list, max_length=20)
    data_notes: Optional[str] = Field(None, max_length=4000)
    ai_item_keys: List[str] = Field(default_factory=list, max_length=service.MAX_LINKS)
    gateway_route_ids: List[int] = Field(default_factory=list, max_length=service.MAX_LINKS)
    host_ids: List[int] = Field(default_factory=list, max_length=service.MAX_LINKS)
    criticality_item_id: Optional[int] = None
    notes: Optional[str] = Field(None, max_length=4000)


class UseCaseSystemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system_id: Optional[int] = None


class RiskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=4000)
    category: str = Field(..., max_length=100)
    likelihood: int
    impact: int
    owner_user_id: Optional[int] = None
    mitigation: Optional[str] = Field(None, max_length=4000)
    review_date: Optional[date] = None
    status: str = Field("open", max_length=20)
    system_id: Optional[int] = None
    use_case_ticket_id: Optional[int] = None
    finding_key: Optional[str] = Field(None, max_length=255)   # create only: accepted from a suggestion


def _tenant(db: Session) -> int:
    row = db.query(Tenant).first()
    if row is None:
        raise HTTPException(404, "No tenant")
    return row.id


def _audit(request: Request, db: Session, user, tid: int, action: str, kind: str, rid: Optional[int], name: str,
           summary: str, before=None, after=None) -> None:
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action=action, resource_type=kind, resource_id=rid,
                         resource_name=name, resource_url=URL, summary=summary, before=before, after=after,
                         ip_address=request.client.host if request.client else None)


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:          # two saves racing for one name
        db.rollback()
        raise HTTPException(409, "Another AI system already has this name.")


def _system_out(db: Session, tid: int, sid: int) -> dict:
    return next(s for s in service.list_systems(db, tid) if s["id"] == sid)


def _risk_out(db: Session, tid: int, rid: int) -> dict:
    return next(r for r in risks.list_risks(db, tid) if r["id"] == rid)


# ─── meta, summary, export ───────────────────────────────────────────────────

@router.get("/meta", description="Choices for the forms: stages, data classes, users, discovered AI tools, routes")
def get_meta(db: Session = Depends(get_db), user=Depends(require_view)):
    return {**service.meta(db, _tenant(db)), "can_manage": check_permission(user, db, MANAGE)}


@router.get("/summary", description="Counts for compliance evidence and the AI Overview")
def get_summary(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    return {**summary_mod.summary(db, tid), "past_review": summary_mod.open_risks_past_review(db, tid)}


@router.get("/export", description="Systems, use cases and risks as one Excel workbook")
def get_export(db: Session = Depends(get_db), user=Depends(require_view)):
    data = export.workbook(db, _tenant(db))
    return Response(content=data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="ai-systems-register-{date.today()}.xlsx"'})


# ─── systems ─────────────────────────────────────────────────────────────────

@router.get("/systems")
def get_systems(db: Session = Depends(get_db), user=Depends(require_view)):
    return {"systems": service.list_systems(db, _tenant(db)), "can_manage": check_permission(user, db, MANAGE)}


@router.get("/systems/{sid}/usage", description="The system's gateway calls over the last days: totals, per route, "
                                               "top keys and machines (from its linked routes)")
def get_system_usage(sid: int, days: int = Query(30, ge=1, le=90), db: Session = Depends(get_db),
                     user=Depends(require_view)):
    tid = _tenant(db)
    try:
        return service.system_usage(db, tid, service.get_system(db, tid, sid), days)
    except service.NotFound as e:
        raise HTTPException(404, str(e))


@router.post("/systems", status_code=201)
def create_system(body: SystemIn, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    try:
        s = service.apply_system(db, tid, AiSystem(created_by=user.id), body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))
    db.add(s)
    db.flush()
    _audit(request, db, user, tid, "create", "ai_system", s.id, s.name, f"AI system {s.name} registered", after=body.model_dump())
    _commit(db)
    return _system_out(db, tid, s.id)


@router.put("/systems/{sid}")
def update_system(sid: int, body: SystemIn, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    try:
        s = service.get_system(db, tid, sid)
        before = {"name": s.name, "stage": s.stage, "owner_user_id": s.owner_user_id}
        service.apply_system(db, tid, s, body.model_dump())
    except service.NotFound as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        db.rollback()
        raise HTTPException(422, str(e))
    _audit(request, db, user, tid, "update", "ai_system", s.id, s.name, f"AI system {s.name} changed",
           before=before, after=body.model_dump())
    _commit(db)
    return _system_out(db, tid, s.id)


@router.delete("/systems/{sid}", status_code=204)
def delete_system(sid: int, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    try:
        s = service.get_system(db, tid, sid)
    except service.NotFound as e:
        raise HTTPException(404, str(e))
    name = s.name
    service.delete_system(db, tid, s)
    _audit(request, db, user, tid, "delete", "ai_system", sid, name, f"AI system {name} deleted")
    db.commit()
    return Response(status_code=204)


# ─── use cases ───────────────────────────────────────────────────────────────

@router.get("/use-cases", description="The Help Desk 'Register an AI use case' submissions")
def get_use_cases(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    return {"use_cases": service.list_use_cases(db, tid), "form": service.usecase_form(db, tid),
            "can_manage": check_permission(user, db, MANAGE)}


@router.put("/use-cases/{ticket_id}/system", description="Link the use case to an AI system (null: unlink)")
def set_use_case_system(ticket_id: int, body: UseCaseSystemIn, request: Request, db: Session = Depends(get_db),
                        user=Depends(require_manage)):
    tid = _tenant(db)
    try:
        service.set_use_case_system(db, tid, ticket_id, body.system_id, user.id)
    except service.NotFound as e:
        raise HTTPException(404, str(e))
    _audit(request, db, user, tid, "update", "ai_use_case", ticket_id, f"Ticket {ticket_id}",
           f"AI use case #{ticket_id} linked to system {body.system_id}" if body.system_id
           else f"AI use case #{ticket_id} unlinked from its system", after=body.model_dump())
    db.commit()
    return next(u for u in service.list_use_cases(db, tid, [ticket_id]))


# ─── risks ───────────────────────────────────────────────────────────────────

@router.get("/risks")
def get_risks(db: Session = Depends(get_db), user=Depends(require_view)):
    return {"risks": risks.list_risks(db, _tenant(db)), "can_manage": check_permission(user, db, MANAGE)}


@router.get("/risks/suggested", description="Risks worth registering, from open AI findings")
def get_suggested(db: Session = Depends(get_db), user=Depends(require_view)):
    return {"suggestions": risks.suggestions(db, _tenant(db))}


@router.post("/risks", status_code=201)
def create_risk(body: RiskIn, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    try:
        r = risks.new_risk(db, tid, body.model_dump())
    except ValueError as e:
        db.rollback()
        raise HTTPException(422, str(e))
    db.flush()
    _audit(request, db, user, tid, "create", "ai_risk", r.id, r.title, f"AI risk {r.title} registered",
           after=body.model_dump(mode="json"))
    db.commit()
    return _risk_out(db, tid, r.id)


@router.put("/risks/{rid}")
def update_risk(rid: int, body: RiskIn, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    try:
        r = risks.get_risk(db, tid, rid)
        before = {"title": r.title, "status": r.status, "likelihood": r.inherent_likelihood, "impact": r.inherent_impact}
        risks.apply_risk(db, tid, r, body.model_dump())
    except risks.NotFound as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        db.rollback()
        raise HTTPException(422, str(e))
    _audit(request, db, user, tid, "update", "ai_risk", r.id, r.title, f"AI risk {r.title} changed",
           before=before, after=body.model_dump(mode="json"))
    db.commit()
    return _risk_out(db, tid, r.id)


@router.delete("/risks/{rid}", status_code=204)
def delete_risk(rid: int, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    try:
        r = risks.get_risk(db, tid, rid)
        title = r.title
        risks.delete_risk(db, r)
    except risks.NotFound as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))
    _audit(request, db, user, tid, "delete", "ai_risk", rid, title, f"AI risk {title} deleted")
    db.commit()
    return Response(status_code=204)
