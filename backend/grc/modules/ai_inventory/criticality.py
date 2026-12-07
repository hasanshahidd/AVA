"""AI systems in Criticality Assessments (F16, plan §8.14): the "ai" kind.

One assessment scores one AI item of the inventory (host + catalogue key) 1-4 on five criteria, higher = more
critical. It runs through the SAME submit -> business owner -> CISO flow, comments, evidence, activity, export and
follow-up task as ISCA / IACA: those endpoints live in routers/criticality_assessments_router.py and reach this kind
through its `AssessmentKind` literal and kind switches. Only the kind's own CRUD and item picker are here.

CISO approval writes assessment{level, total, assessed_at, assessment_id} onto the host's AI item and rescores it
(the "assessment" risk factor, service.factor_scores). Not promoted to the risk register.
"""
from __future__ import annotations

import io
from datetime import date as date_type, datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, joinedload

from ...models import GRCUser, ITAsset, get_db
from ...routers.auth_router import require_auth
from ...routers.criticality_assessments_router import (
    _assert_editable, _count_comments, _count_evidence, _log_activity, _require_create, _require_delete,
    _require_edit, _require_view, _safe_int, _tenant_id_or_403, _user_label,
)
from .catalogue import entry
from .models import AiCriticalityItem
from .service import category_label, hosts_with_ai, set_assessment

KIND = "ai"

# (field, label, what 1..4 mean). Higher = more critical, so every criterion adds the same way.
CRITERIA: List[tuple] = [
    ("data_sensitivity", "Data it handles", ("Public", "Internal", "Confidential or personal", "Restricted or special category")),
    ("autonomy", "Autonomy", ("Suggests only", "Drafts for a person to send", "Acts after approval", "Acts on its own")),
    ("human_oversight", "Human oversight", ("Every output reviewed", "Sampled review", "Reviewed on exception", "No review")),
    ("external_exposure", "Who it reaches", ("Internal staff", "Partners or suppliers", "Customers", "The public")),
    ("model_source", "Model source", ("Self-hosted, vetted", "Major vendor under contract", "Vendor without a contract",
                                      "Community or unvetted model")),
]
SCORE_FIELDS = [c[0] for c in CRITERIA]


def level(total: Optional[int]) -> Optional[str]:
    """Bands over the 5-20 total: >=17 mission-critical, >=13 high, >=9 moderate, else low."""
    if total is None:
        return None
    if total >= 17:
        return "mission_critical"
    if total >= 13:
        return "high"
    if total >= 9:
        return "moderate"
    return "low"


def apply_scores(item: AiCriticalityItem, data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Clamp each sent score to 1-4 (else None), then total + band. A total needs all five criteria scored: a partial
    sum would understate the system. Returns {field: {old, new}} for the activity feed."""
    diff: Dict[str, Dict[str, Any]] = {}
    for f in SCORE_FIELDS:
        if f in data:
            new = _safe_int(data[f], 1, 4)
            if getattr(item, f) != new:
                diff[f] = {"old": getattr(item, f), "new": new}
                setattr(item, f, new)
    scores = [getattr(item, f) for f in SCORE_FIELDS]
    total = sum(scores) if all(s is not None for s in scores) else None
    for f, v in (("total_score", total), ("criticality_level", level(total))):
        if getattr(item, f) != v:
            diff[f] = {"old": getattr(item, f), "new": v}
            setattr(item, f, v)
    return diff


# ─── schemas ─────────────────────────────────────────────────────────────────

class AIBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    business_owner_user_id: Optional[int] = None
    business_owner_name: Optional[str] = None
    business_owner_designation: Optional[str] = None
    business_owner_phone: Optional[str] = None
    business_owner_email: Optional[str] = None
    assessor_user_id: Optional[int] = None
    assessor_name: Optional[str] = None
    assessor_designation: Optional[str] = None
    assessor_phone: Optional[str] = None
    assessor_email: Optional[str] = None
    date_of_assessment: Optional[date_type] = None
    data_sensitivity: Optional[int] = None
    autonomy: Optional[int] = None
    human_oversight: Optional[int] = None
    external_exposure: Optional[int] = None
    model_source: Optional[int] = None
    comments: Optional[str] = None


class AICreate(AIBase):
    ai_item_id: str = Field(..., max_length=120)   # the AI view's row id "{host_id}:{key}"


class AIResponse(AIBase):
    id: int
    tenant_id: int
    ai_item_id: str
    host_asset_id: int
    host_name: Optional[str] = None
    catalogue_key: str
    ai_name: Optional[str] = None
    category_label: Optional[str] = None
    provider: Optional[str] = None
    total_score: Optional[int] = None
    criticality_level: Optional[str] = None
    business_owner_user_name: Optional[str] = None
    assessor_user_name: Optional[str] = None
    approval_status: Optional[str] = "draft"
    current_approval_tier: Optional[int] = None
    submitted_at: Optional[datetime] = None
    submitted_by: Optional[int] = None
    submitted_by_name: Optional[str] = None
    approved_at: Optional[datetime] = None
    approved_by: Optional[int] = None
    approved_by_name: Optional[str] = None
    rejected_at: Optional[datetime] = None
    rejected_by: Optional[int] = None
    rejected_by_name: Optional[str] = None
    rejection_reason: Optional[str] = None
    evidence_count: int = 0
    comment_count: int = 0
    created_at: datetime
    updated_at: datetime


_COPY = [f for f in AIBase.model_fields if f not in SCORE_FIELDS]


def to_response(item: AiCriticalityItem, db: Optional[Session] = None) -> AIResponse:
    e = entry(item.catalogue_key) or {}
    host = item.host
    return AIResponse(
        **{f: getattr(item, f) for f in AIBase.model_fields},
        id=item.id, tenant_id=item.tenant_id, ai_item_id=f"{item.host_asset_id}:{item.catalogue_key}",
        host_asset_id=item.host_asset_id, host_name=(host.host_name or host.name) if host else None,
        catalogue_key=item.catalogue_key, ai_name=e.get("name"), category_label=category_label(e.get("category")),
        provider=e.get("provider"), total_score=item.total_score, criticality_level=item.criticality_level,
        business_owner_user_name=_user_label(item.business_owner_user), assessor_user_name=_user_label(item.assessor_user),
        approval_status=item.approval_status or "draft", current_approval_tier=item.current_approval_tier,
        submitted_at=item.submitted_at, submitted_by=item.submitted_by, submitted_by_name=_user_label(item.submitter),
        approved_at=item.approved_at, approved_by=item.approved_by, approved_by_name=_user_label(item.approver),
        rejected_at=item.rejected_at, rejected_by=item.rejected_by, rejected_by_name=_user_label(item.rejecter),
        rejection_reason=item.rejection_reason,
        evidence_count=_count_evidence(db, KIND, item.id, item.tenant_id) if db is not None else 0,
        comment_count=_count_comments(db, KIND, item.id, item.tenant_id) if db is not None else 0,
        created_at=item.created_at, updated_at=item.updated_at,
    )


def _query(db: Session, tenant_id: int):
    return (db.query(AiCriticalityItem)
            .options(joinedload(AiCriticalityItem.host), joinedload(AiCriticalityItem.business_owner_user),
                     joinedload(AiCriticalityItem.assessor_user), joinedload(AiCriticalityItem.submitter),
                     joinedload(AiCriticalityItem.approver), joinedload(AiCriticalityItem.rejecter))
            .filter(AiCriticalityItem.tenant_id == tenant_id))


def get_or_404(item_id: int, tenant_id: int, db: Session) -> AiCriticalityItem:
    item = _query(db, tenant_id).filter(AiCriticalityItem.id == item_id).first()
    if item is None:
        raise HTTPException(status_code=404, detail="AI assessment not found")
    return item


def list_for_host(db: Session, tenant_id: int, host_id: int) -> List[AIResponse]:
    rows = (_query(db, tenant_id).filter(AiCriticalityItem.host_asset_id == host_id)
            .order_by(AiCriticalityItem.updated_at.desc()).all())
    return [to_response(r) for r in rows]


def _ai_item(db: Session, tenant_id: int, ai_item_id: str):
    """(host, item dict) for a "{host_id}:{key}" id of this tenant; 400 when no such AI item."""
    host_s, _, key = (ai_item_id or "").partition(":")
    if not host_s.isdigit() or not key:
        raise HTTPException(status_code=400, detail="ai_item_id is {host_id}:{key}")
    hosts = hosts_with_ai(db, tenant_id, [int(host_s)])
    it = next((i for h in hosts for i in h.platform_properties.get("ai_items") or [] if i.get("key") == key), None)
    if it is None:
        raise HTTPException(status_code=400, detail="That AI item is not in this tenant's inventory")
    return hosts[0], it


# ─── hooks for the shared flow (called from criticality_assessments_router) ─

def assert_complete(item: AiCriticalityItem) -> None:
    """Submit and CISO sign-off need all five criteria scored (no band otherwise)."""
    if item.total_score is None:
        missing = [label for f, label, _ in CRITERIA if getattr(item, f) is None]
        raise HTTPException(status_code=400, detail="Score every criterion first: " + ", ".join(missing))


def record_on_item(db: Session, item: AiCriticalityItem, user_id: Optional[int]) -> bool:
    """CISO approved: write the result onto the host's AI item and rescore it. Never commits (the approval endpoint
    commits both together). False when the item is no longer on the host (the approval still stands)."""
    from grc.services.asset_change_log import mark_source
    assert_complete(item)
    host = db.query(ITAsset).filter(ITAsset.id == item.host_asset_id, ITAsset.tenant_id == item.tenant_id).first()
    if host is None:
        return False
    mark_source(host, "manual", user_id=user_id)
    return set_assessment(db, host, item.catalogue_key, {
        "level": item.criticality_level, "total": item.total_score, "assessment_id": item.id,
        "assessed_at": (item.approved_at or datetime.utcnow()).isoformat()})


def render_excel(item: AiCriticalityItem) -> bytes:
    """There is no bank template for AI systems: a plain one-sheet workbook of the assessment."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AI system assessment"
    e = entry(item.catalogue_key) or {}
    rows = [("AI system", item.name), ("Inventory item", f"{e.get('name') or item.catalogue_key} on asset #{item.host_asset_id}"),
            ("Provider", e.get("provider")), ("Use", item.description), ("Business owner", item.business_owner_name),
            ("Assessor", item.assessor_name), ("Date of assessment", item.date_of_assessment)]
    rows += [(label, f"{getattr(item, f)} - {scale[getattr(item, f) - 1]}" if getattr(item, f) else None)
             for f, label, scale in CRITERIA]
    rows += [("Total (5-20)", item.total_score), ("Criticality", (item.criticality_level or "").replace("_", " ")),
             ("Approval status", item.approval_status or "draft"), ("Comments", item.comments)]
    for k, v in rows:
        ws.append([k, v if v is not None else ""])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ─── the kind's own endpoints ────────────────────────────────────────────────

router = APIRouter(prefix="/criticality-assessments", tags=["Criticality Assessments"])


@router.get("/ai-items", dependencies=[Depends(_require_view)])
def pick_ai_items(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """The AI items an assessment can be about (present ones), for the form's picker."""
    tid = _tenant_id_or_403(current_user, db)
    out = []
    for h in hosts_with_ai(db, tid):
        for i in h.platform_properties.get("ai_items") or []:
            if i.get("key") and i.get("status") != "removed":
                e = entry(i["key"]) or {}
                out.append({"id": f"{h.id}:{i['key']}", "host_asset_id": h.id, "host_name": h.host_name or h.name,
                            "key": i["key"], "name": i.get("name") or e.get("name"), "category_label": category_label(i.get("category")),
                            "provider": e.get("provider"), "assessment": i.get("assessment")})
    return sorted(out, key=lambda r: ((r["name"] or "").lower(), (r["host_name"] or "").lower()))


@router.get("/ai", response_model=List[AIResponse], dependencies=[Depends(_require_view)])
def list_ai(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant_id_or_403(current_user, db)
    return [to_response(i) for i in _query(db, tid).order_by(AiCriticalityItem.updated_at.desc()).all()]


@router.post("/ai", response_model=AIResponse, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(_require_create)])
def create_ai(body: AICreate, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant_id_or_403(current_user, db)
    host, it = _ai_item(db, tid, body.ai_item_id)
    item = AiCriticalityItem(tenant_id=tid, host_asset_id=host.id, catalogue_key=it["key"], name=body.name,
                             created_by=current_user.id, approval_status="draft", current_approval_tier=1)
    data = body.model_dump(exclude_unset=True)
    for f in _COPY:
        if f in data:
            setattr(item, f, data[f])
    apply_scores(item, data)
    db.add(item)
    db.flush()
    _log_activity(db, tenant_id=tid, kind=KIND, assessment_id=item.id, user_id=current_user.id, type_="created",
                  payload={"name": item.name, "ai_item_id": body.ai_item_id})
    db.commit()
    return to_response(get_or_404(item.id, tid, db), db=db)


@router.get("/ai/{item_id}", response_model=AIResponse, dependencies=[Depends(_require_view)])
def get_ai(item_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant_id_or_403(current_user, db)
    return to_response(get_or_404(item_id, tid, db), db=db)


@router.put("/ai/{item_id}", response_model=AIResponse, dependencies=[Depends(_require_edit)])
def update_ai(item_id: int, body: AIBase, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """The AI item an assessment is about is fixed at creation; everything else is editable while not in review."""
    tid = _tenant_id_or_403(current_user, db)
    item = get_or_404(item_id, tid, db)
    _assert_editable(item)
    data = body.model_dump(exclude_unset=True)
    changes: Dict[str, Dict[str, Any]] = {}
    for f in _COPY:
        if f in data and getattr(item, f) != data[f]:
            changes[f] = {"old": None if getattr(item, f) is None else str(getattr(item, f)),
                          "new": None if data[f] is None else str(data[f])}
            setattr(item, f, data[f])
    score_diff = apply_scores(item, data)
    item.updated_by = current_user.id
    if changes or score_diff:
        _log_activity(db, tenant_id=tid, kind=KIND, assessment_id=item.id, user_id=current_user.id,
                      type_="score_changed" if score_diff else "updated", payload={"changes": {**changes, **score_diff}})
    db.commit()
    return to_response(get_or_404(item.id, tid, db), db=db)


@router.delete("/ai/{item_id}", dependencies=[Depends(_require_delete)])
def delete_ai(item_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Deleting the approved assessment that is on the AI item also takes it off the item (and its risk factor)."""
    tid = _tenant_id_or_403(current_user, db)
    item = get_or_404(item_id, tid, db)
    host = item.host
    on_item = next((i for i in (host.platform_properties or {}).get("ai_items") or []
                    if i.get("key") == item.catalogue_key), None) if host is not None else None
    if on_item and (on_item.get("assessment") or {}).get("assessment_id") == item.id:
        from grc.services.asset_change_log import mark_source
        mark_source(host, "manual", user_id=current_user.id)
        set_assessment(db, host, item.catalogue_key, None)
    db.delete(item)
    db.commit()
    return {"deleted": item_id}
