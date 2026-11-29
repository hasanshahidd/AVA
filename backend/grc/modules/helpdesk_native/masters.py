"""Help Desk master doctypes — native CRUD + guards (engine conversion).

1:1 transcription of four Frappe DocType controllers onto AVA's own tables. The
LOGIC and FLOW stay identical to Frappe — only the data layer changes (frappe.db
→ tenant-scoped SQLAlchemy, frappe.throw → HTTPException). Each guard cites the
Frappe source function it ports.

Sources (helpdesk-app/helpdesk/helpdesk/doctype/<name>/<name>.py):
  * hd_ticket_status          -> HDTicketStatus          (grc_hd_ticket_status)
  * hd_ticket_type            -> HDTicketType            (grc_hd_ticket_type)
  * hd_ticket_template(+field)-> HDTicketTemplate(+Field)(grc_hd_ticket_template)
  * hd_ticket_feedback_option -> HDTicketFeedbackOption  (grc_hd_ticket_feedback_option)

Patterns mirror the sibling native modules: tenant-scope every query via
`tenant_id(db)`; reads never 4xx on empty; mutations return {"ok": True}; a
missing/cross-tenant row → 404 (the tenant filter is the isolation guard, same
as replies._get_reply). This module owns its own `router`; the main session
includes it into router.py.
"""
from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import (
    get_db,
    HDChangeType,
    HDIncidentCategory,
    HDProblemCategory,
    HDChangeCategory,
    HDTicketStatus,
    HDTicketType,
    HDTicketPriority,
    HDTicketTemplate,
    HDDepartment,
    GRCUser,
    Team,
    HDTicketFeedbackOption,
    HDServiceLevelAgreement,
    HDSettings,
)
from ...routers.auth_router import require_auth
from . import request_templates
from .audit import hd_audit
from .html_sanitize import RICH_MAX, clean_rich  # ui-polish: template description is editor HTML
from .common import tenant_id, require_view, require_masterdata_view, require_settings_manage
from .itsm_seed import SERVICE_CATALOG

router = APIRouter()

CLOSED = "Closed"

# ─── template constants (helpdesk/consts.py) ───────────────────────────────
DEFAULT_TICKET_TEMPLATE = "Default"
# `allowed_ratings` (hd_ticket_feedback_option.py)
ALLOWED_RATINGS = [0.2, 0.4, 0.6, 0.8, 1.0]


# ═══════════════════════════════════════════════════════════════════════════
# HD Ticket Status  (list / create / update / disable + all guards)
# ═══════════════════════════════════════════════════════════════════════════
class StatusCreate(BaseModel):
    label_agent: str
    category: str                                   # Open | Paused | Resolved
    label_customer: Optional[str] = None
    different_view: Optional[bool] = None
    color: Optional[str] = None
    order: Optional[int] = None
    enabled: Optional[bool] = None


class StatusUpdate(BaseModel):
    label_agent: Optional[str] = None
    category: Optional[str] = None
    label_customer: Optional[str] = None
    different_view: Optional[bool] = None
    color: Optional[str] = None
    order: Optional[int] = None
    enabled: Optional[bool] = None


def _get_status(db: Session, tid: int, sid: int) -> HDTicketStatus:
    row = (
        db.query(HDTicketStatus)
        .filter(HDTicketStatus.id == sid, HDTicketStatus.tenant_id == tid)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return row


def _validate_status_update(db: Session, tid: int, row: HDTicketStatus, data: dict) -> None:
    """All three HD Ticket Status validate() guards + before_rename, run against
    the pre-update row (`row`) and the incoming change set (`data`). `data` holds
    ONLY the fields the client sent, so membership == Frappe's has_value_changed."""
    old_label = row.label_agent
    old_category = row.category

    # before_rename: the 'Closed' status cannot be renamed.
    if old_label == CLOSED and "label_agent" in data and data["label_agent"] != CLOSED:
        raise HTTPException(status_code=400, detail="The 'Closed' status cannot be renamed.")

    # validate_closed_status_change: on the 'Closed' status only `color`/`order`
    # may be modified (a save that changes neither is rejected, as in Frappe).
    if old_label == CLOSED:
        order_changed = "order" in data and data["order"] != row.order
        color_changed = "color" in data and data["color"] != row.color
        if not (order_changed or color_changed):
            raise HTTPException(
                status_code=400,
                detail="Only the 'color' and 'order' fields of the 'Closed' status can be modified.",
            )

    # validate_required_categories: changing a status's category may not remove
    # the last status of the old category.
    if "category" in data and old_category and data["category"] != old_category:
        count = (
            db.query(HDTicketStatus)
            .filter(
                HDTicketStatus.tenant_id == tid,
                HDTicketStatus.category == old_category,
                HDTicketStatus.id != row.id,
            )
            .count()
        )
        if count == 0:
            raise HTTPException(
                status_code=400,
                detail=f"At least one ticket status with category '{old_category}' must exist in the system.",
            )

    # validate_disabling_status: only fires when the status ends up disabled.
    new_enabled = data.get("enabled", row.enabled)
    if new_enabled:
        return
    new_category = data.get("category", row.category)
    count = (
        db.query(HDTicketStatus)
        .filter(
            HDTicketStatus.tenant_id == tid,
            HDTicketStatus.enabled.is_(True),
            HDTicketStatus.category == new_category,
            HDTicketStatus.id != row.id,
            HDTicketStatus.label_agent != CLOSED,
        )
        .count()
    )
    if count == 0:
        raise HTTPException(
            status_code=400,
            detail=f"At least one enabled status for {new_category} category must be enabled.",
        )
    # linked as an SLA default/reopen status?
    sla_linked = (
        db.query(HDServiceLevelAgreement)
        .filter(
            HDServiceLevelAgreement.tenant_id == tid,
            (HDServiceLevelAgreement.default_ticket_status_id == row.id)
            | (HDServiceLevelAgreement.ticket_reopen_status_id == row.id),
        )
        .first()
    )
    if sla_linked:
        raise HTTPException(
            status_code=400,
            detail="Cannot disable this status as it is linked as a default/reopen status in an SLA.",
        )
    # linked as an HD Settings default/reopen status?
    settings = db.query(HDSettings).filter(HDSettings.tenant_id == tid).first()
    if settings and row.id in (settings.default_ticket_status_id, settings.ticket_reopen_status_id):
        raise HTTPException(
            status_code=400,
            detail="Cannot disable this status as it is linked as a default/reopen status in HD Settings.",
        )


@router.get("/ticket-statuses")
def list_ticket_statuses(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    tid = tenant_id(db)
    rows = (
        db.query(HDTicketStatus)
        .filter(HDTicketStatus.tenant_id == tid)
        .order_by(HDTicketStatus.order.asc())
        .all()
    )
    return {"ticket_statuses": [{
        "name": str(s.id),
        "label_agent": s.label_agent,
        "label_customer": s.label_customer,
        "category": s.category,
        "color": s.color,
        "order": s.order,
        "different_view": bool(s.different_view),
        "enabled": bool(s.enabled),
    } for s in rows]}


@router.post("/ticket-statuses")
def create_ticket_status(body: StatusCreate, db: Session = Depends(get_db),
                         _: bool = Depends(require_settings_manage)):
    # is_new() → every validate_* guard early-returns in Frappe, so create only
    # persists the reqd fields.
    tid = tenant_id(db)
    db.add(HDTicketStatus(
        tenant_id=tid,
        label_agent=body.label_agent,
        category=body.category,
        label_customer=body.label_customer,
        different_view=bool(body.different_view),
        color=body.color,
        order=body.order,
        enabled=True if body.enabled is None else body.enabled,
    ))
    db.commit()
    return {"ok": True}


@router.put("/ticket-statuses/{sid}")
def update_ticket_status(sid: int, body: StatusUpdate, db: Session = Depends(get_db),
                         _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = _get_status(db, tid, sid)
    data = body.model_dump(exclude_unset=True)
    _validate_status_update(db, tid, row, data)
    for k, v in data.items():
        setattr(row, k, v)
    db.commit()
    return {"ok": True}


@router.post("/ticket-statuses/{sid}/disable")
def disable_ticket_status(sid: int, db: Session = Depends(get_db),
                          _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = _get_status(db, tid, sid)
    _validate_status_update(db, tid, row, {"enabled": False})
    row.enabled = False
    db.commit()
    return {"ok": True}


# ═══════════════════════════════════════════════════════════════════════════
# HD Ticket Type  (CRUD + prevent delete of a system type)
# ═══════════════════════════════════════════════════════════════════════════
class TypeBody(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    priority_id: Optional[int] = None
    is_system: Optional[bool] = None
    disabled: Optional[bool] = None


def _get_type(db: Session, tid: int, tyid: int) -> HDTicketType:
    row = (
        db.query(HDTicketType)
        .filter(HDTicketType.id == tyid, HDTicketType.tenant_id == tid)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return row


@router.get("/ticket-types")
def list_ticket_types(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    tid = tenant_id(db)
    rows = (
        db.query(HDTicketType)
        .filter(HDTicketType.tenant_id == tid)
        .order_by(HDTicketType.name.asc())
        .all()
    )
    return {"ticket_types": [{
        "id": t.id,
        "name": t.name,
        "description": t.description,
        "priority_id": t.priority_id,
        "is_system": bool(t.is_system),
        "disabled": bool(t.disabled),
    } for t in rows]}


# ─── ticket priorities (HD Ticket Priority) ─────────────────────────────────
# Frappe's priority controller is advisory-only (a msgprint + telemetry, no
# data guards), so this is plain tenant-scoped CRUD — exposing the `id` the SLA
# and type pickers need (the list previously lived only on /meta, id-less).
class PriorityBody(BaseModel):
    name: str
    level: Optional[str] = "Medium"       # Urgent | High | Medium | Low: the legacy word, derived from rank when given
    rank: Optional[int] = Field(None, ge=1, le=5)  # the severity on the P1-P5 scale (sla_unify.CANON)
    description: Optional[str] = None
    disabled: bool = False


def _scale_level(rank: Optional[int]) -> Optional[str]:
    """The legacy level the P1-P5 scale gives a rank (P1 Urgent ... P5 Low), as the boot heal writes it."""
    from .sla_unify import CANON
    return next((level for code, _, level, _ in CANON if code == f"P{rank}"), None) if rank else None


def _get_priority(db: Session, tid: int, pid: int) -> HDTicketPriority:
    row = db.query(HDTicketPriority).filter(
        HDTicketPriority.tenant_id == tid, HDTicketPriority.id == pid).first()
    if not row:
        raise HTTPException(status_code=404, detail="Priority not found")
    return row


@router.get("/priorities")
def list_priorities(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    tid = tenant_id(db)
    rows = (
        db.query(HDTicketPriority)
        .filter(HDTicketPriority.tenant_id == tid)
        .order_by(HDTicketPriority.name.asc())
        .all()
    )
    return {"priorities": [{
        "id": p.id,
        "name": p.name,
        "level": p.level,
        "code": p.code,
        "rank": p.rank,
        "description": p.description,
        "disabled": bool(p.disabled),
    } for p in rows]}


@router.get("/change-types")
def list_change_types_for_form(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    """The tenant's governance change types (Standard/Normal/Major/Emergency + any
    custom), for the New-ticket Change form. Creator-accessible (master-data view),
    unlike the settings-gated /helpdesk/admin/governance/change-types admin screen —
    so the dropdown is sourced from grc_hd_change_type instead of a hardcoded list."""
    tid = tenant_id(db)
    rows = (
        db.query(HDChangeType)
        .filter(HDChangeType.tenant_id == tid)
        .order_by(HDChangeType.code.asc())
        .all()
    )
    return {"change_types": [{
        "code": c.code,
        "name": c.name,
        "requires_cab": bool(c.requires_cab),
        "auto_approve": bool(c.auto_approve),
    } for c in rows]}


_PROCESS_CATEGORY_MODELS = {
    "incident": HDIncidentCategory,
    "problem": HDProblemCategory,
    "change": HDChangeCategory,
}


@router.get("/process-categories")
def list_process_categories(process: str, db: Session = Depends(get_db),
                            _: bool = Depends(require_masterdata_view)):
    """Per-process category tree (category + subcategory) for the New-ticket form's
    category picker. `process` = incident | problem | change. Returns a flat list
    the FE groups into dependent dropdowns (a subcategory links to its category via
    parent_id). Service requests use the catalogue, not this."""
    tid = tenant_id(db)
    model = _PROCESS_CATEGORY_MODELS.get((process or "").strip().lower())
    if model is None:
        return {"categories": []}
    rows = (
        db.query(model)
        .filter(model.tenant_id == tid)
        .order_by(model.sort_order.asc().nullslast(), model.id.asc())
        .all()
    )
    from .category_dedupe import picker_rows  # disabled / merged duplicates never reach a picker
    rows = sorted(picker_rows(rows), key=lambda c: (c.sort_order is None, c.sort_order or 0, c.name.lower()))
    return {"categories": [{
        "id": c.id,
        "name": c.name,
        "level": c.level,
        "parent_id": c.parent_id,
    } for c in rows]}


@router.post("/priorities")
def create_priority(body: PriorityBody, db: Session = Depends(get_db),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Priority name is required")
    if db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid,
                                         HDTicketPriority.name == name).first():
        raise HTTPException(status_code=400, detail="A priority with this name already exists")
    db.add(HDTicketPriority(tenant_id=tid, name=name, level=_scale_level(body.rank) or body.level or "Medium",
                            rank=body.rank, description=body.description, disabled=bool(body.disabled)))
    db.commit()
    return {"ok": True}


@router.put("/priorities/{pid}")
def update_priority(pid: int, body: PriorityBody, db: Session = Depends(get_db),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = _get_priority(db, tid, pid)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    if body.rank is not None:
        row.level = _scale_level(body.rank)
    db.commit()
    return {"ok": True}


@router.delete("/priorities/{pid}")
def delete_priority(pid: int, db: Session = Depends(get_db),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = _get_priority(db, tid, pid)
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.post("/ticket-types")
def create_ticket_type(body: TypeBody, db: Session = Depends(get_db),
                       _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    db.add(HDTicketType(
        tenant_id=tid,
        name=body.name,
        description=body.description,
        priority_id=body.priority_id,
        is_system=bool(body.is_system),
        disabled=bool(body.disabled),
    ))
    db.commit()
    return {"ok": True}


@router.put("/ticket-types/{tyid}")
def update_ticket_type(tyid: int, body: TypeBody, db: Session = Depends(get_db),
                       _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = _get_type(db, tid, tyid)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    db.commit()
    return {"ok": True}


@router.delete("/ticket-types/{tyid}")
def delete_ticket_type(tyid: int, db: Session = Depends(get_db),
                       _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = _get_type(db, tid, tyid)
    # on_trash → prevent_system_delete: System types can not be deleted.
    if row.is_system:
        raise HTTPException(status_code=400, detail="System types can not be deleted")
    db.delete(row)
    db.commit()
    return {"ok": True}


# ═══════════════════════════════════════════════════════════════════════════
# HD Ticket Template (+ Template Field child)  (CRUD + validate() guards)
# ═══════════════════════════════════════════════════════════════════════════
# the processes the New ticket form can open (it has no "question" form)
_TPL_PROCESS = Literal["incident", "problem", "change", "service_request"]
_TPL_LEVEL = Literal["low", "medium", "high"]


class TemplateBody(BaseModel):
    template_name: Optional[str] = Field(None, max_length=140)
    about: Optional[str] = Field(None, max_length=5000)
    description_template: Optional[str] = Field(None, max_length=20000)
    # New-ticket pre-fill values (the request library; request_templates.py serves them)
    process: Optional[_TPL_PROCESS] = None
    department_id: Optional[int] = None
    default_subject: Optional[str] = Field(None, max_length=255)
    default_description: Optional[str] = Field(None, max_length=RICH_MAX)
    default_category: Optional[str] = Field(None, max_length=100)
    default_subcategory: Optional[str] = Field(None, max_length=100)
    default_impact: Optional[_TPL_LEVEL] = None
    default_urgency: Optional[_TPL_LEVEL] = None
    default_team_id: Optional[int] = None
    icon: Optional[str] = Field(None, max_length=40, pattern=r"^[A-Za-z0-9-]+$")
    enabled: Optional[bool] = None


_TPL_KEYS = tuple(TemplateBody.model_fields)
_TPL_FREE_TEXT = ("about", "description_template", "default_description")


def _get_template(db: Session, tid: int, tpid: int) -> HDTicketTemplate:
    row = (
        db.query(HDTicketTemplate)
        .filter(HDTicketTemplate.id == tpid, HDTicketTemplate.tenant_id == tid)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return row


def _template_row(t: HDTicketTemplate, teams: Optional[dict] = None) -> dict:
    return {**request_templates._serialize(t, teams), "name": str(t.id), "about": t.about,
            "description_template": t.description_template, "enabled": t.enabled is not False}


def _template_audit(t: HDTicketTemplate) -> dict:
    """Ids and short values; free text recorded by length only."""
    out = {k: getattr(t, k) for k in _TPL_KEYS if k not in _TPL_FREE_TEXT}
    out.update({f"{k}_chars": len(getattr(t, k) or "") for k in _TPL_FREE_TEXT})
    return out


def _clean_template(db: Session, tid: int, vals: dict, self_id: Optional[int] = None) -> dict:
    """Strip text ("" -> None) and check every reference resolves in THIS tenant."""
    vals = {k: (v.strip() or None) if isinstance(v, str) else v for k, v in vals.items()}
    vals["process"] = vals.get("process") or "incident"
    if "default_description" in vals:
        vals["default_description"] = clean_rich(vals["default_description"])
    vals["enabled"] = vals.get("enabled") is not False
    name = vals.get("template_name")
    if not name:
        raise HTTPException(status_code=400, detail="Template name is required")
    dup = db.query(HDTicketTemplate.id).filter(HDTicketTemplate.tenant_id == tid,
                                               HDTicketTemplate.template_name == name)
    if self_id is not None:
        dup = dup.filter(HDTicketTemplate.id != self_id)
    if dup.first():
        raise HTTPException(status_code=400, detail="A template with this name already exists")
    did = vals.get("department_id")
    if did is not None and not (db.query(HDDepartment.id)
                                .filter(HDDepartment.id == did, HDDepartment.tenant_id == tid).first()):
        raise HTTPException(status_code=400, detail="Department not found")
    team_id = vals.get("default_team_id")
    if team_id is not None:
        team = db.query(Team).filter(Team.id == team_id, Team.tenant_id == tid).first()
        if not team:
            raise HTTPException(status_code=400, detail="Team not found")
        if not team.is_active:
            raise HTTPException(status_code=400, detail="Team is inactive")
    cat, sub = vals.get("default_category"), vals.get("default_subcategory")
    if cat and cat not in SERVICE_CATALOG:
        raise HTTPException(status_code=400, detail=f"Unknown category '{cat}'")
    if sub and (not cat or sub not in SERVICE_CATALOG[cat]):
        raise HTTPException(status_code=400, detail=f"Subcategory '{sub}' is not under category '{cat or ''}'")
    return vals


@router.get("/ticket-templates")
def list_ticket_templates(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    tid = tenant_id(db)
    rows = (
        db.query(HDTicketTemplate)
        .filter(HDTicketTemplate.tenant_id == tid)
        .order_by(HDTicketTemplate.template_name.asc())
        .all()
    )
    teams = request_templates.team_names(db, tid)
    return {"ticket_templates": [_template_row(t, teams) for t in rows]}


@router.post("/ticket-templates")
def create_ticket_template(body: TemplateBody, db: Session = Depends(get_db),
                           user: GRCUser = Depends(require_auth),
                           _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = HDTicketTemplate(tenant_id=tid, **_clean_template(db, tid, body.model_dump()))
    db.add(row)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ticket_template.create",
             entity="ticket_template", entity_id=row.id, after=_template_audit(row))
    db.commit()
    return {"ok": True, "id": row.id}


@router.put("/ticket-templates/{tpid}")
def update_ticket_template(tpid: int, body: TemplateBody, db: Session = Depends(get_db),
                           user: GRCUser = Depends(require_auth),
                           _: bool = Depends(require_settings_manage)):
    """Partial update: omitted fields keep their value, an explicit null clears one."""
    tid = tenant_id(db)
    row = _get_template(db, tid, tpid)
    before = _template_audit(row)
    merged = {k: getattr(row, k) for k in _TPL_KEYS}
    merged.update(body.model_dump(exclude_unset=True))
    for k, v in _clean_template(db, tid, merged, self_id=row.id).items():
        setattr(row, k, v)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ticket_template.update",
             entity="ticket_template", entity_id=row.id, before=before, after=_template_audit(row))
    db.commit()
    return {"ok": True}


@router.delete("/ticket-templates/{tpid}")
def delete_ticket_template(tpid: int, db: Session = Depends(get_db),
                           user: GRCUser = Depends(require_auth),
                           _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = _get_template(db, tid, tpid)
    # on_trash → prevent_default_delete: the Default template can not be deleted.
    if row.template_name == DEFAULT_TICKET_TEMPLATE:
        raise HTTPException(status_code=400, detail="Default template can not be deleted")
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ticket_template.delete",
             entity="ticket_template", entity_id=row.id, before=_template_audit(row), after={})
    db.delete(row)
    db.commit()
    return {"ok": True}


# ═══════════════════════════════════════════════════════════════════════════
# HD Ticket Feedback Option  (CRUD + rating / last-enabled guards)
# ═══════════════════════════════════════════════════════════════════════════
class FeedbackCreate(BaseModel):
    rating: float
    label: Optional[str] = None
    disabled: Optional[bool] = None


class FeedbackUpdate(BaseModel):
    rating: Optional[float] = None
    label: Optional[str] = None
    disabled: Optional[bool] = None


def _get_feedback(db: Session, tid: int, fid: int) -> HDTicketFeedbackOption:
    row = (
        db.query(HDTicketFeedbackOption)
        .filter(HDTicketFeedbackOption.id == fid, HDTicketFeedbackOption.tenant_id == tid)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return row


def _validate_rating(rating) -> None:
    """validate_allowed_ratings + validate_bounds (run on every save)."""
    if rating not in ALLOWED_RATINGS:
        raise HTTPException(status_code=400, detail=f"Rating {rating} is not allowed")
    if not (0.2 <= rating <= 1.0):
        raise HTTPException(status_code=400, detail="Rating must be between 0.2 and 1.0")


@router.get("/feedback-options")
def list_feedback_options(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    tid = tenant_id(db)
    rows = (
        db.query(HDTicketFeedbackOption)
        .filter(HDTicketFeedbackOption.tenant_id == tid)
        .order_by(HDTicketFeedbackOption.rating.asc())
        .all()
    )
    return {"feedback_options": [{
        "name": str(o.id),
        "label": o.label,
        "rating": o.rating,
        "disabled": bool(o.disabled),
    } for o in rows]}


@router.post("/feedback-options")
def create_feedback_option(body: FeedbackCreate, db: Session = Depends(get_db),
                           _: bool = Depends(require_settings_manage)):
    # is_new() → validate_one_enabled_option early-returns, but the rating/bounds
    # guards still run on create.
    tid = tenant_id(db)
    _validate_rating(body.rating)
    db.add(HDTicketFeedbackOption(
        tenant_id=tid,
        rating=body.rating,
        label=body.label,
        disabled=bool(body.disabled),
    ))
    db.commit()
    return {"ok": True}


@router.put("/feedback-options/{fid}")
def update_feedback_option(fid: int, body: FeedbackUpdate, db: Session = Depends(get_db),
                           _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    row = _get_feedback(db, tid, fid)
    data = body.model_dump(exclude_unset=True)
    new_rating = data.get("rating", row.rating)
    _validate_rating(new_rating)

    # validate_one_enabled_option: can't leave a rating with no enabled option.
    # Frappe skips the check when `disabled` didn't change AND it's already
    # disabled (disabling an already-disabled row is a no-op).
    disabled_changed = "disabled" in data and data["disabled"] != row.disabled
    new_disabled = data.get("disabled", row.disabled)
    if not (not disabled_changed and new_disabled):
        count = (
            db.query(HDTicketFeedbackOption)
            .filter(
                HDTicketFeedbackOption.tenant_id == tid,
                HDTicketFeedbackOption.rating == new_rating,
                HDTicketFeedbackOption.disabled.is_(False),
                HDTicketFeedbackOption.id != row.id,
            )
            .count()
        )
        if not count:
            raise HTTPException(
                status_code=400,
                detail=f"At least one feedback option must be enabled for rating {new_rating}",
            )

    for k, v in data.items():
        setattr(row, k, v)
    db.commit()
    return {"ok": True}


@router.delete("/feedback-options/{fid}")
def delete_feedback_option(fid: int, db: Session = Depends(get_db),
                           _: bool = Depends(require_settings_manage)):
    # Frappe HD Ticket Feedback Option has no on_trash guard — plain delete.
    tid = tenant_id(db)
    row = _get_feedback(db, tid, fid)
    db.delete(row)
    db.commit()
    return {"ok": True}
