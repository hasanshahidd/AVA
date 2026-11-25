"""Typed custom ticket fields (wave-e).

The existing "template fields" (HDTicketTemplateField) only pick built-in ticket
columns and HDProcessField is the workbook's read-only data dictionary, so neither
can hold a typed value. Definitions live in grc_hd_custom_field (Settings → Custom
fields); values live per ticket in grc_hd_ticket.custom_fields as a JSON object
{"<field id>": value}.

`clean_values` is the one validator: unknown/disabled/other-process ids are
refused, each value is checked against its type (and select options), and with
`enforce_required` every applicable required field must be filled. The agent
create route enforces required fields; the portal and email intake don't render
these fields, so they never enforce (they can't satisfy them).
"""
from __future__ import annotations

import json
from datetime import date
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, HDCustomField, HDTicket, get_db
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .common import require_edit, require_masterdata_view, require_settings_manage, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

TYPES = ("text", "number", "select", "date", "checkbox")
TEXT_MAX = 2000
PROCESS = Literal["incident", "problem", "change", "service_request", "question"]


def _defs(db: Session, tid: int, process: Optional[str]) -> List[HDCustomField]:
    """Enabled definitions that apply to `process` (null process = every process)."""
    rows = (db.query(HDCustomField)
            .filter(HDCustomField.tenant_id == tid, HDCustomField.enabled == True)  # noqa: E712
            .order_by(HDCustomField.sort_order.asc(), HDCustomField.id.asc()).all())
    proc = process or "incident"
    return [d for d in rows if d.process in (None, proc)]


def _empty(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _coerce(d: HDCustomField, v):
    """One value checked against its definition's type; None when empty. 400 on a bad value."""
    if _empty(v):
        return None
    bad = HTTPException(status_code=400, detail=f"'{d.label}' must be a {d.field_type}")
    if d.field_type == "text":
        if not isinstance(v, str):
            raise bad
        if len(v) > TEXT_MAX:
            raise HTTPException(status_code=400, detail=f"'{d.label}' is longer than {TEXT_MAX} characters")
        return v.strip()
    if d.field_type == "number":
        if isinstance(v, bool):
            raise bad
        try:
            n = float(v)
        except (TypeError, ValueError):
            raise bad
        if n != n or n in (float("inf"), float("-inf")):
            raise bad
        return int(n) if n.is_integer() else n
    if d.field_type == "select":
        if not isinstance(v, str) or v not in (d.options or []):
            raise HTTPException(status_code=400, detail=f"'{v}' is not an option for '{d.label}'")
        return v
    if d.field_type == "date":
        if not isinstance(v, str):
            raise bad
        try:
            return date.fromisoformat(v.strip()).isoformat()
        except ValueError:
            raise bad
    if d.field_type == "checkbox":
        if not isinstance(v, bool):
            raise bad
        return v
    raise bad


def _missing(d: HDCustomField, v) -> bool:
    return v is None or (d.field_type == "checkbox" and v is not True)  # a required checkbox must be ticked


def clean_values(db: Session, tid: int, process: Optional[str], values, *,
                 enforce_required: bool = False) -> dict:
    """Validate `values` ({field id: value}) for a ticket of `process`. Returns only the
    non-empty values keyed by str(id). 400 on unknown ids, bad types/options, and (with
    enforce_required) any applicable required field left empty."""
    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="custom_fields must be an object of {field id: value}")
    if not values and not enforce_required:
        return {}  # nothing to check: intake paths (portal, email) skip the lookup
    defs = {str(d.id): d for d in _defs(db, tid, process)}
    out: dict = {}
    for k, v in values.items():
        d = defs.get(str(k))
        if d is None:
            raise HTTPException(status_code=400, detail=f"Unknown custom field {k} for this ticket type")
        c = _coerce(d, v)
        if c is not None:
            out[str(k)] = c
    if enforce_required:
        missing = [d.label for k, d in defs.items() if d.required and _missing(d, out.get(k))]
        if missing:
            raise HTTPException(status_code=400, detail="Required: " + ", ".join(missing))
    return out


def dumps(values: dict) -> Optional[str]:
    return json.dumps(values) if values else None


def loads(raw: Optional[str]) -> dict:
    try:
        d = json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        return {}
    return d if isinstance(d, dict) else {}


def field_row(d: HDCustomField) -> dict:
    return {"id": d.id, "label": d.label, "field_type": d.field_type, "options": d.options or [],
            "required": bool(d.required), "process": d.process, "sort_order": d.sort_order,
            "enabled": bool(d.enabled)}


def detail_block(db: Session, tid: int, t: HDTicket) -> dict:
    """The fields that apply to this ticket + its stored values (detail API)."""
    return {"fields": [field_row(d) for d in _defs(db, tid, t.process)], "values": loads(t.custom_fields)}


# ─── definitions CRUD (Settings → Custom fields) ─────────────────────────────
class FieldIn(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    field_type: Literal["text", "number", "select", "date", "checkbox"]
    options: List[str] = Field(default_factory=list, max_length=100)
    required: bool = False
    process: Optional[PROCESS] = None
    sort_order: int = Field(0, ge=0, le=100000)
    enabled: bool = True


def _clean_def(body: FieldIn) -> dict:
    label = body.label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="Label is required")
    opts: List[str] = []
    if body.field_type == "select":
        for o in body.options:
            o = (o or "").strip()
            if len(o) > 120:
                raise HTTPException(status_code=400, detail="Options are at most 120 characters")
            if o and o not in opts:
                opts.append(o)
        if not opts:
            raise HTTPException(status_code=400, detail="A select field needs at least one option")
    data = body.model_dump()
    data.update(label=label, options=opts or None)
    return data


def _get(db: Session, tid: int, fid: int) -> HDCustomField:
    d = db.query(HDCustomField).filter(HDCustomField.id == fid, HDCustomField.tenant_id == tid).first()
    if not d:
        raise HTTPException(status_code=404, detail="Custom field not found")
    return d


@router.get("/custom-fields")
def list_fields(process: Optional[str] = None, db: Session = Depends(get_db),
                _: bool = Depends(require_masterdata_view)):
    """All definitions (admin), or with ?process= only the enabled ones for that form."""
    tid = tenant_id(db)
    if process:
        return {"fields": [field_row(d) for d in _defs(db, tid, process)]}
    rows = (db.query(HDCustomField).filter(HDCustomField.tenant_id == tid)
            .order_by(HDCustomField.sort_order.asc(), HDCustomField.id.asc()).all())
    return {"fields": [field_row(d) for d in rows]}


@router.post("/custom-fields")
def create_field(body: FieldIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                 _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    d = HDCustomField(tenant_id=tid, **_clean_def(body))
    db.add(d)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="custom_field.create", entity="custom_field",
             entity_id=d.id, after=field_row(d))
    db.commit()
    return {"ok": True, "id": d.id}


@router.put("/custom-fields/{fid}")
def update_field(fid: int, body: FieldIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                 _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    d = _get(db, tid, fid)
    before = field_row(d)
    for k, v in _clean_def(body).items():
        setattr(d, k, v)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="custom_field.update", entity="custom_field",
             entity_id=d.id, before=before, after=field_row(d))
    db.commit()
    return {"ok": True}


@router.delete("/custom-fields/{fid}")
def delete_field(fid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                 _: bool = Depends(require_settings_manage)):
    """Stored values stay on tickets (harmless — only defined fields render);
    disable instead to keep showing them."""
    tid = tenant_id(db)
    d = _get(db, tid, fid)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="custom_field.delete", entity="custom_field",
             entity_id=d.id, before=field_row(d), after={})
    db.delete(d)
    db.commit()
    return {"ok": True}


# ─── per-ticket values (detail page) ─────────────────────────────────────────
class TicketValuesIn(BaseModel):
    values: dict = Field(default_factory=dict)


@router.put("/tickets/{name}/custom-fields")
def set_ticket_values(name: str, body: TicketValuesIn, db: Session = Depends(get_db),
                      user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    """Merge the sent values into the ticket's. A required field can't be cleared;
    fields not sent are left as they are."""
    from . import tickets  # lazy: tickets imports this module
    tid = tenant_id(db)
    t = tickets._get_ticket(db, tid, name)
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    cleaned = clean_values(db, tid, t.process, body.values)
    defs = {str(d.id): d for d in _defs(db, tid, t.process)}
    cleared = [defs[str(k)].label for k in body.values
               if defs[str(k)].required and _missing(defs[str(k)], cleaned.get(str(k)))]
    if cleared:
        raise HTTPException(status_code=400, detail="Required: " + ", ".join(cleared))
    merged = {k: v for k, v in loads(t.custom_fields).items() if str(k) not in {str(x) for x in body.values}}
    merged.update(cleaned)
    t.custom_fields = dumps(merged)
    # values may be free text → audit the field ids only
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ticket.update", entity="ticket",
             entity_id=t.id, after={"custom_fields_set": sorted(str(k) for k in body.values)})
    db.commit()
    return {"ok": True}
