"""AI vendors API (/ai/vendors, plan gap 4; the Vendors tab of AI Systems). Read with assets:ai_governance:view;
add, change, assess and remove with assets:ai_governance:manage. Every change is audited."""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from grc.models import Tenant, get_db
from grc.routers.admin_router import check_permission, require_permission

from . import questionnaire as qn
from . import service

VIEW = "assets:ai_governance:view"
MANAGE = "assets:ai_governance:manage"
router = APIRouter(prefix="/ai/vendors", tags=["AI vendors"])
require_view = require_permission(VIEW)
require_manage = require_permission(MANAGE)

class VendorIn(BaseModel):
    """Only the fields sent are changed; null clears a field."""
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    provider: Optional[str] = Field(None, max_length=120)
    website: Optional[str] = Field(None, max_length=500)
    description: Optional[str] = Field(None, max_length=4000)
    notes: Optional[str] = Field(None, max_length=4000)
    data_location: Optional[List[str]] = Field(None, max_length=20)
    trains_on_data: Optional[Literal[service.TRAINS]] = None
    contract_status: Optional[Literal[service.CONTRACT]] = None
    contract_start: Optional[date] = None
    contract_end: Optional[date] = None
    dpa_status: Optional[Literal[service.DPA]] = None
    dpa_signed_on: Optional[date] = None
    dpa_expires_on: Optional[date] = None
    certifications: Optional[List[str]] = Field(None, max_length=30)
    risk_rating: Optional[Literal[service.RATINGS]] = None
    next_review: Optional[date] = None
    review_every_days: Optional[int] = Field(None, ge=30, le=1095)

    @model_validator(mode="after")
    def _check(self):
        if "name" in self.model_fields_set and not (self.name or "").strip():
            raise ValueError("A vendor needs a name.")
        return self

    def fields(self) -> Dict[str, Any]:
        f = {k: getattr(self, k) for k in self.model_fields_set}
        for k in ("data_location", "certifications"):
            if k in f:
                f[k] = list(dict.fromkeys(s.strip()[:120] for s in f[k] or [] if s and s.strip()))
        for k in ("name", "website", "description", "notes", "provider"):
            if isinstance(f.get(k), str):
                f[k] = f[k].strip() or None
        if "review_every_days" in f and f["review_every_days"] is None:
            f["review_every_days"] = service.DEFAULT_REVIEW_DAYS
        if "trains_on_data" in f and f["trains_on_data"] is None:
            f["trains_on_data"] = "unknown"
        for k in ("contract_status", "dpa_status"):
            if k in f and f[k] is None:
                f[k] = "none"
        return f


class NewVendorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=255)
    provider: Optional[str] = Field(None, max_length=120)
    website: Optional[str] = Field(None, max_length=500)


class AnswersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: Dict[str, Dict[str, Any]] = Field(..., max_length=len(qn.QUESTIONS))


def _tenant(db: Session) -> int:
    row = db.query(Tenant).first()
    if row is None:
        raise HTTPException(404, "No tenant")
    return row.id


def _one(db: Session, tid: int, vid: int):
    row = service.one(db, tid, vid)
    if row is None:
        raise HTTPException(404, "AI vendor not found")
    return row


def _audit(request: Request, db: Session, user, tid: int, action: str, p, v, summary: str, before=None, after=None):
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action=action, resource_type="ai_vendor",
                         resource_id=p.id, resource_name=v.name, resource_url=f"/ai/systems?tab=vendors&vendor={p.id}",
                         summary=summary, before=before, after=after,
                         ip_address=request.client.host if request.client else None)


def _audited(x: Dict[str, Any]) -> Dict[str, Any]:
    return {k: x[k] for k in ("name", "provider", "website", "data_location", "trains_on_data", "contract", "dpa",
                              "certifications", "risk_rating", "review")}


@router.get("", description="AI vendors; adds the ones local AI data shows that are not listed yet")
def list_vendors(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    tools, accounts = service.tools_by_provider(db, tid), service.accounts_by_provider(db, tid)
    if service.seed(db, tid, tools, accounts):
        db.commit()
    return {"vendors": [service.view(p, v, tools, accounts) for p, v in service.listed(db, tid)],
            "summary": service.summary(db, tid), "providers": service.providers(),
            "can_manage": check_permission(user, db, MANAGE)}


@router.get("/questionnaire", description="The AI vendor questionnaire")
def get_questionnaire(user=Depends(require_view)):
    return {"name": qn.TEMPLATE_NAME, "answers": list(qn.ANSWERS),
            "questions": [{k: q[k] for k in ("id", "area", "text", "good", "weight")} for q in qn.QUESTIONS]}


@router.get("/summary", description="Counts for compliance evidence and the AI Overview")
def get_summary(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    return {**service.summary(db, tid), "ready_vendors": service.with_current_review_and_dpa(db, tid)}


@router.get("/{vid}")
def get_vendor(vid: int, db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    p, v = _one(db, tid, vid)
    return service.detail(db, tid, p, v)


@router.post("", status_code=201)
def add_vendor(body: NewVendorIn, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "A vendor needs a name.")
    if any(service._norm(v.name) == service._norm(name) for _, v in service.listed(db, tid)):
        raise HTTPException(409, f"{name} is already an AI vendor.")
    p = service.add(db, tid, name, (body.provider or "").strip() or None, (body.website or "").strip() or None)
    v = service.one(db, tid, p.id)[1]
    _audit(request, db, user, tid, "create", p, v, f"Added AI vendor {v.name}", after=_audited(service.view(p, v)))
    db.commit()
    return service.detail(db, tid, p, v)


@router.patch("/{vid}")
def update_vendor(vid: int, body: VendorIn, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    p, v = _one(db, tid, vid)
    before = _audited(service.view(p, v))
    f = body.fields()
    if "name" in f and any(service._norm(o.name) == service._norm(f["name"]) and o.id != v.id
                           for _, o in service.listed(db, tid)):
        raise HTTPException(409, f"{f['name']} is already an AI vendor.")
    service.update(p, v, f)
    bad = service.date_order_problem(p, v)
    if bad:
        db.rollback()
        raise HTTPException(422, bad)
    _audit(request, db, user, tid, "update", p, v, f"Changed AI vendor {v.name}", before, _audited(service.view(p, v)))
    db.commit()
    return service.detail(db, tid, p, v)


@router.post("/{vid}/assessments", status_code=201, description="Save answers to the AI vendor questionnaire")
def assess_vendor(vid: int, body: AnswersIn, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    p, v = _one(db, tid, vid)
    try:
        answers = qn.clean(body.answers)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    a = service.assess(db, tid, p, v, answers, user)
    _audit(request, db, user, tid, "update", p, v,
           f"Assessed AI vendor {v.name}: {a.risk_rating} risk ({a.inherent_score:g}/100)",
           after={"assessment_id": a.id, "risk_rating": a.risk_rating, "score": a.inherent_score,
                  "next_review": service.view(p, v)["review"]["next"]})
    db.commit()
    return service.detail(db, tid, p, v)


@router.delete("/{vid}", status_code=204)
def remove_vendor(vid: int, request: Request, db: Session = Depends(get_db), user=Depends(require_manage)):
    tid = _tenant(db)
    p, v = _one(db, tid, vid)
    service.remove(v)
    _audit(request, db, user, tid, "delete", p, v, f"Removed AI vendor {v.name}", before=_audited(service.view(p, v)))
    db.commit()
