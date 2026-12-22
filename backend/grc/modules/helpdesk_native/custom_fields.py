"""Typed custom ticket fields (wave-e) and per-catalogue-item request forms (r18).

The existing "template fields" (HDTicketTemplateField) only pick built-in ticket
columns and HDProcessField is the workbook's read-only data dictionary, so neither
can hold a typed value. Definitions live in grc_hd_custom_field (Settings → Custom
fields); values live per ticket in grc_hd_ticket.custom_fields as a JSON object
{"<field id>": value}.

`clean_values` is the one validator: unknown/disabled/other-process ids are
refused, each value is checked against its type (and select options), and with
`enforce_required` every applicable required field must be filled. The agent
create route enforces required fields; the portal and email intake don't render
these global fields, so they never enforce them.

r18 request forms: a row with `request_item_id` is a question on that catalogue item's
request form (Service catalogue → Request items → the item → Request form), never a
global field. Questions add the types textarea, multiselect, yesno, user (an active
sign-in, stored as lower-case email) and ci (a CMDB CI id), a help text and an optional
show-if on an earlier choice question. Answers share grc_hd_ticket.custom_fields with the
global values: `clean_form_answers` validates them (portal submit), `request_form_block`
is the read model (agent page, portal, approvers, fulfilment) and `missing_answers` lists
the required ones still unanswered (email intake, portal follow-up).
"""
from __future__ import annotations

import json
from datetime import date
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, TypeAdapter, ValidationError
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ...models import GRCUser, HDConfigurationItem, HDCustomField, HDRequestItem, HDTicket, get_db
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .common import (
    _require_any, require_edit, require_masterdata_view, require_settings_manage, require_settings_view, tenant_id,
)

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

TYPES = ("text", "number", "select", "date", "checkbox")
FORM_TYPES = ("text", "textarea", "number", "date", "select", "multiselect", "yesno", "user", "ci", "aitool")
CHOICE_TYPES = ("select", "multiselect")
SHOW_IF_SOURCES = ("select", "multiselect", "yesno")
TEXT_MAX = 2000
TEXTAREA_MAX = 4000
MAX_QUESTIONS = 50
PEOPLE_MAX = 20
PROCESS = Literal["incident", "problem", "change", "service_request", "question"]
# r18: pydantic does the per-type check of a form answer (strict: no "1" for 1, no 1 for True)
_ADAPTERS = {"textarea": TypeAdapter(StrictStr), "user": TypeAdapter(StrictStr), "yesno": TypeAdapter(StrictBool),
             "ci": TypeAdapter(StrictInt), "multiselect": TypeAdapter(List[StrictStr]),
             "aitool": TypeAdapter(List[StrictStr])}  # F16: catalogue keys of AI tools (ai_inventory.catalogue)
_TYPE_WORDS = {"textarea": "text", "multiselect": "list of options", "yesno": "yes or no",
               "user": "person from the directory", "ci": "configuration item", "aitool": "list of AI tools"}
AITOOL_MAX = 20


def category_key(db: Session, tid: int, category_id) -> Optional[str]:
    """F16: the key of a ticket's incident category (this tenant's), e.g. 'ai/data_leak'; None when unset/unknown."""
    if not isinstance(category_id, int) or isinstance(category_id, bool):
        return None
    from ...models import HDIncidentCategory
    row = (db.query(HDIncidentCategory.key)
           .filter(HDIncidentCategory.id == category_id, HDIncidentCategory.tenant_id == tid).first())
    return row.key if row else None


def in_category(scope: Optional[str], key: Optional[str]) -> bool:
    """A field scoped to `scope` applies to a ticket in that category or one under it; unscoped fields always do."""
    return not scope or (bool(key) and (key == scope or key.startswith(scope + "/")))


def _defs(db: Session, tid: int, process: Optional[str], category: Optional[str] = None) -> List[HDCustomField]:
    """Enabled global definitions that apply to `process` (null process = every process) and, for a field scoped
    to an incident category (category_key), to a ticket in that category (`category` = the ticket's key)."""
    rows = (db.query(HDCustomField)
            .filter(HDCustomField.tenant_id == tid, HDCustomField.enabled == True,  # noqa: E712
                    HDCustomField.request_item_id.is_(None))
            .order_by(HDCustomField.sort_order.asc(), HDCustomField.id.asc()).all())
    proc = process or "incident"
    return [d for d in rows if d.process in (None, proc) and in_category(d.category_key, category)]


def _item_defs(db: Session, tid: int, item_id: Optional[int]) -> List[HDCustomField]:
    """r18: the enabled questions of a catalogue item's request form, in order."""
    if not item_id:
        return []
    return (db.query(HDCustomField)
            .filter(HDCustomField.tenant_id == tid, HDCustomField.request_item_id == item_id,
                    HDCustomField.enabled == True)  # noqa: E712
            .order_by(HDCustomField.sort_order.asc(), HDCustomField.id.asc()).all())


def forms_by_item(db: Session, tid: int) -> dict:
    """r18: {item id: [question rows]} for every item with a form (the portal catalogue, one query)."""
    out: dict = {}
    for d in (db.query(HDCustomField)
              .filter(HDCustomField.tenant_id == tid, HDCustomField.request_item_id.isnot(None),
                      HDCustomField.enabled == True)  # noqa: E712
              .order_by(HDCustomField.sort_order.asc(), HDCustomField.id.asc())):
        out.setdefault(d.request_item_id, []).append(field_row(d))
    return out


def _empty(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or v == []


def _form_value(d: HDCustomField, v, db: Optional[Session], tid: Optional[int], bad: HTTPException):
    """r18: a form-only type (textarea, multiselect, yesno, user, ci). None when empty."""
    try:
        v = _ADAPTERS[d.field_type].validate_python(v)
    except ValidationError:
        raise bad
    if d.field_type == "textarea":
        if len(v) > TEXTAREA_MAX:
            raise HTTPException(status_code=400, detail=f"'{d.label}' is longer than {TEXTAREA_MAX} characters")
        return v.strip() or None
    if d.field_type == "multiselect":
        out: list = []
        for o in v:
            if o not in (d.options or []):
                raise HTTPException(status_code=400, detail=f"'{o}' is not an option for '{d.label}'")
            if o not in out:
                out.append(o)
        return out or None
    if d.field_type == "yesno":
        return v
    if d.field_type == "user":
        email = v.strip().lower()
        if db is None or not db.query(GRCUser.id).filter(func.lower(GRCUser.email) == email,
                                                         GRCUser.is_active.is_(True)).first():
            raise HTTPException(status_code=400, detail=f"'{d.label}': pick a person from the directory")
        return email
    if d.field_type == "aitool":  # F16: AI tools from the live catalogue, by key
        from grc.modules.ai_inventory.catalogue import is_tool_key
        out = []
        for k in v:
            if not is_tool_key(k):
                raise HTTPException(status_code=400, detail=f"'{d.label}': pick AI tools from the list")
            if k not in out:
                out.append(k)
        if len(out) > AITOOL_MAX:
            raise HTTPException(status_code=400, detail=f"'{d.label}': at most {AITOOL_MAX} AI tools")
        return out or None
    ci = (db.query(HDConfigurationItem.status)  # ci: a live CI of this tenant
          .filter(HDConfigurationItem.id == v, HDConfigurationItem.tenant_id == tid).first()) if db is not None else None
    if ci is None or (ci.status or "").strip().lower() == "retired":
        raise HTTPException(status_code=400, detail=f"'{d.label}': pick a configuration item from the CMDB")
    return v


def _coerce(d: HDCustomField, v, db: Optional[Session] = None, tid: Optional[int] = None):
    """One value checked against its definition's type; None when empty. 400 on a bad value."""
    if _empty(v):
        return None
    bad = HTTPException(status_code=400, detail=f"'{d.label}' must be a {_TYPE_WORDS.get(d.field_type, d.field_type)}")
    if d.field_type in _ADAPTERS:
        return _form_value(d, v, db, tid, bad)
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


def _matches(v, equals) -> bool:
    if isinstance(v, bool):
        v = "Yes" if v else "No"
    if isinstance(v, list):
        return equals in v
    return v is not None and str(v) == str(equals)


def visible_ids(defs: List[HDCustomField], values: dict) -> set:
    """r18: ids (str) of the questions shown for these answers. A show-if source is always an
    earlier question, so one pass in order also hides the dependants of a hidden question."""
    shown: set = set()
    for d in defs:
        cond = d.show_if if isinstance(d.show_if, dict) else None
        if cond is None or (str(cond.get("field_id")) in shown
                            and _matches(values.get(str(cond.get("field_id"))), cond.get("equals"))):
            shown.add(str(d.id))
    return shown


def _check(db: Session, tid: int, defs: List[HDCustomField], values) -> dict:
    """Each sent value against its definition; the non-empty ones keyed by str(id)."""
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="custom_fields must be an object of {field id: value}")
    by_id = {str(d.id): d for d in defs}
    out: dict = {}
    for k, v in values.items():
        d = by_id.get(str(k))
        if d is None:
            raise HTTPException(status_code=400, detail=f"Unknown custom field {k} for this ticket type")
        c = _coerce(d, v, db, tid)
        if c is not None:
            out[str(k)] = c
    return out


def _required_gaps(defs: List[HDCustomField], values: dict) -> List[str]:
    shown = visible_ids(defs, values)
    return [d.label for d in defs if str(d.id) in shown and d.required and _missing(d, values.get(str(d.id)))]


def _clean(db: Session, tid: int, defs: List[HDCustomField], values, enforce_required: bool) -> dict:
    out = _check(db, tid, defs, values if values is not None else {})
    shown = visible_ids(defs, out)
    out = {k: v for k, v in out.items() if k in shown}  # an answer to a hidden question is dropped
    if enforce_required:
        missing = _required_gaps(defs, out)
        if missing:
            raise HTTPException(status_code=400, detail="Required: " + ", ".join(missing))
    return out


def clean_values(db: Session, tid: int, process: Optional[str], values, *,
                 enforce_required: bool = False, category_id=None) -> dict:
    """Validate `values` ({field id: value}) for a ticket of `process`. Returns only the
    non-empty values keyed by str(id). 400 on unknown ids, bad types/options, and (with
    enforce_required) any applicable required field left empty."""
    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="custom_fields must be an object of {field id: value}")
    if not values and not enforce_required:
        return {}  # nothing to check: intake paths (portal, email) skip the lookup
    category = category_key(db, tid, category_id) if process in (None, "incident") else None
    return _clean(db, tid, _defs(db, tid, process, category), values, enforce_required)


def clean_form_answers(db: Session, tid: int, item_id: Optional[int], answers, *,
                       enforce_required: bool = True) -> dict:
    """r18: a catalogue item's request-form answers ({question id: value}), checked per type,
    show-if applied (hidden answers dropped) and, by default, every shown required one filled."""
    defs = _item_defs(db, tid, item_id)
    if not defs:
        return {}  # no form: nothing is asked, nothing is kept
    return _clean(db, tid, defs, answers, enforce_required)


def missing_answers(db: Session, tid: int, t: HDTicket) -> List[str]:
    """r18: labels of the shown, required questions this request has no answer for."""
    return _required_gaps(_item_defs(db, tid, t.request_item_id), loads(t.custom_fields))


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
            "enabled": bool(d.enabled), "help_text": d.help_text, "show_if": d.show_if,
            "category_key": d.category_key}


def detail_block(db: Session, tid: int, t: HDTicket) -> dict:
    """The global fields that apply to this ticket + its stored values (detail API)."""
    return {"fields": [field_row(d) for d in _defs(db, tid, t.process, _ticket_category(db, tid, t))],
            "values": loads(t.custom_fields)}


def _ticket_category(db: Session, tid: int, t: HDTicket) -> Optional[str]:
    return category_key(db, tid, t.incident_category_id) if (t.process or "incident") == "incident" else None


def _shown_value(d: HDCustomField, v, people: dict, cis: dict) -> dict:
    """One answer as it reads: `text`, plus the link target for a person or a CI."""
    if isinstance(v, bool):
        return {"text": "Yes" if v else "No"}
    if d.field_type == "aitool" and isinstance(v, list):
        from grc.modules.ai_inventory.catalogue import entry
        return {"text": ", ".join((entry(k) or {}).get("name") or str(k) for k in v)}
    if isinstance(v, list):
        return {"text": ", ".join(str(x) for x in v)}
    if d.field_type == "user" and isinstance(v, str):
        return {"text": people.get(v, v), "email": v}
    if d.field_type == "ci" and isinstance(v, int) and not isinstance(v, bool):
        return {"text": cis.get(v, f"CI {v}"), "ci_id": v}
    return {"text": str(v)}


def request_form_block(db: Session, tid: int, t: HDTicket) -> Optional[dict]:
    """r18: the ticket's request-form questions, answers and how they read. Agents, the requester,
    approvers and fulfilment all read this. None when the ticket's item has no form."""
    defs = _item_defs(db, tid, t.request_item_id)
    if not defs:
        return None
    ids = {str(d.id) for d in defs}
    answers = {k: v for k, v in loads(t.custom_fields).items() if k in ids}
    shown = visible_ids(defs, answers)
    from .portal_home import person_names  # lazy: portal_home sits on the portal stack
    kind = {str(d.id): d.field_type for d in defs}
    people = person_names(db, [v for k, v in answers.items() if kind[k] == "user" and isinstance(v, str)])
    ci_ids = [v for k, v in answers.items() if kind[k] == "ci" and isinstance(v, int)]
    cis = {i: (name or code or f"CI {i}") for i, name, code in db.query(
        HDConfigurationItem.id, HDConfigurationItem.name, HDConfigurationItem.code).filter(
        HDConfigurationItem.tenant_id == tid, HDConfigurationItem.id.in_(ci_ids))} if ci_ids else {}
    rows = [{"id": d.id, "label": d.label, "type": d.field_type, "value": answers.get(str(d.id)),
             **(_shown_value(d, answers[str(d.id)], people, cis) if str(d.id) in answers else {"text": None})}
            for d in defs if str(d.id) in shown]
    return {"item_id": t.request_item_id, "questions": [field_row(d) for d in defs], "answers": answers,
            "rows": rows, "missing": _required_gaps(defs, answers)}


def merge_answers(db: Session, tid: int, t: HDTicket, values, defs: List[HDCustomField]) -> List[str]:
    """Merge the sent values into the ticket's: each checked against `defs`, answers to questions
    now hidden by a show-if dropped, and a shown required field can't be cleared. Fields not sent
    stay as they are. Returns the ids that were sent (for the audit); the caller commits."""
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="values must be an object of {field id: value}")
    cleaned = _check(db, tid, defs, values)
    sent = {str(k) for k in values}
    merged = {k: v for k, v in loads(t.custom_fields).items() if k not in sent}
    merged.update(cleaned)
    shown = visible_ids(defs, merged)
    by_id = {str(d.id): d for d in defs}
    merged = {k: v for k, v in merged.items() if k in shown or k not in by_id}
    cleared = [by_id[k].label for k in sorted(sent) if k in shown and by_id[k].required
               and _missing(by_id[k], merged.get(k))]
    if cleared:
        raise HTTPException(status_code=400, detail="Required: " + ", ".join(cleared))
    t.custom_fields = dumps(merged)
    return sorted(sent)


# ─── definitions CRUD (Settings → Custom fields) ─────────────────────────────
class FieldIn(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    field_type: Literal["text", "number", "select", "date", "checkbox", "yesno", "aitool"]
    options: List[str] = Field(default_factory=list, max_length=100)
    required: bool = False
    process: Optional[PROCESS] = None
    category_key: Optional[str] = Field(None, max_length=255)   # F16: incident category scope (key)
    sort_order: int = Field(0, ge=0, le=100000)
    enabled: bool = True


def _clean_options(options: List[str]) -> List[str]:
    opts: List[str] = []
    for o in options:
        o = (o or "").strip()
        if len(o) > 120:
            raise HTTPException(status_code=400, detail="Options are at most 120 characters")
        if o and o not in opts:
            opts.append(o)
    return opts


def _clean_def(body: FieldIn) -> dict:
    label = body.label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="Label is required")
    opts: List[str] = []
    if body.field_type == "select":
        opts = _clean_options(body.options)
        if not opts:
            raise HTTPException(status_code=400, detail="A select field needs at least one option")
    data = body.model_dump()
    data.update(label=label, options=opts or None, category_key=(body.category_key or "").strip() or None)
    return data


def _get(db: Session, tid: int, fid: int) -> HDCustomField:
    d = (db.query(HDCustomField)
         .filter(HDCustomField.id == fid, HDCustomField.tenant_id == tid, HDCustomField.request_item_id.is_(None))
         .first())
    if not d:
        raise HTTPException(status_code=404, detail="Custom field not found")
    return d


@router.get("/custom-fields")
def list_fields(process: Optional[str] = None, incident_category_id: Optional[int] = None,
                db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    """All global definitions (admin), or with ?process= only the enabled ones for that form (with
    ?incident_category_id= also the incident fields scoped to that category)."""
    tid = tenant_id(db)
    if process:
        cat = category_key(db, tid, incident_category_id) if process == "incident" else None
        return {"fields": [field_row(d) for d in _defs(db, tid, process, cat)]}
    rows = (db.query(HDCustomField).filter(HDCustomField.tenant_id == tid, HDCustomField.request_item_id.is_(None))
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


# ─── r18: a catalogue item's request form (Service catalogue → Request items) ─
class ShowIfIn(BaseModel):
    index: int = Field(..., ge=0, le=MAX_QUESTIONS)   # an EARLIER question in the same list
    equals: str = Field(..., min_length=1, max_length=120)


class QuestionIn(BaseModel):
    id: Optional[int] = None                          # an existing question of this item (keeps its answers)
    label: str = Field(..., min_length=1, max_length=120)
    field_type: Literal["text", "textarea", "number", "date", "select", "multiselect", "yesno", "user", "ci", "aitool"]
    options: List[str] = Field(default_factory=list, max_length=100)
    required: bool = False
    help_text: Optional[str] = Field(None, max_length=500)
    show_if: Optional[ShowIfIn] = None


class FormIn(BaseModel):
    questions: List[QuestionIn] = Field(default_factory=list, max_length=MAX_QUESTIONS)


def _item(db: Session, tid: int, rid: int) -> HDRequestItem:
    ri = db.query(HDRequestItem).filter(HDRequestItem.id == rid, HDRequestItem.tenant_id == tid).first()
    if not ri:
        raise HTTPException(status_code=404, detail="Request item not found")
    return ri


def _all_questions(db: Session, tid: int, rid: int) -> List[HDCustomField]:
    return (db.query(HDCustomField)
            .filter(HDCustomField.tenant_id == tid, HDCustomField.request_item_id == rid)
            .order_by(HDCustomField.sort_order.asc(), HDCustomField.id.asc()).all())


def get_form(db: Session, tid: int, rid: int) -> dict:
    _item(db, tid, rid)
    return {"questions": [field_row(d) for d in _all_questions(db, tid, rid)]}


def _show_if(i: int, q: QuestionIn, rows: List[HDCustomField]) -> Optional[dict]:
    if q.show_if is None:
        return None
    j, equals = q.show_if.index, q.show_if.equals.strip()
    if j >= i:
        raise HTTPException(status_code=400, detail=f"'{q.label}' can only depend on a question above it")
    src = rows[j]
    if src.field_type not in SHOW_IF_SOURCES:
        raise HTTPException(status_code=400,
                            detail=f"'{q.label}' can depend only on a choice or yes/no question")
    allowed = ["Yes", "No"] if src.field_type == "yesno" else (src.options or [])
    if equals not in allowed:
        raise HTTPException(status_code=400, detail=f"'{equals}' is not an answer to '{src.label}'")
    return {"field_id": src.id, "equals": equals}


def save_form(db: Session, tid: int, rid: int, body: FormIn, actor: Optional[str]) -> dict:
    """Replace the item's form with `body.questions`, in order. A question sent with its id keeps
    that id (and so the answers already on tickets); one left out is deleted."""
    _item(db, tid, rid)
    existing = {d.id: d for d in _all_questions(db, tid, rid)}
    before = [field_row(d) for d in existing.values()]
    rows: List[HDCustomField] = []
    for i, q in enumerate(body.questions):
        label = q.label.strip()
        if not label:
            raise HTTPException(status_code=400, detail=f"Question {i + 1} needs a label")
        opts = _clean_options(q.options) if q.field_type in CHOICE_TYPES else []
        if q.field_type in CHOICE_TYPES and not opts:
            raise HTTPException(status_code=400, detail=f"'{label}' needs at least one choice")
        if q.id is not None:
            d = existing.get(q.id)
            if d is None or d in rows:
                raise HTTPException(status_code=400, detail=f"Question {q.id} is not on this form")
        else:
            d = HDCustomField(tenant_id=tid, request_item_id=rid)
            db.add(d)
        d.label, d.field_type, d.options, d.required = label, q.field_type, opts or None, q.required
        d.help_text = (q.help_text or "").strip() or None
        d.sort_order, d.enabled, d.process = i, True, None
        rows.append(d)
    db.flush()
    for i, q in enumerate(body.questions):
        rows[i].show_if = _show_if(i, q, rows)
    for d in existing.values():
        if d not in rows:
            db.delete(d)
    hd_audit(db, tenant_id=tid, actor_email=actor, action="request_form.update", entity="request_item",
             entity_id=rid, before={"questions": before}, after={"questions": [field_row(d) for d in rows]})
    db.commit()
    return {"ok": True, "questions": [field_row(d) for d in rows]}


@router.get("/admin/catalogue/requests/{rid}/form")
def r_get_form(rid: int, db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    return get_form(db, tenant_id(db), rid)


@router.put("/admin/catalogue/requests/{rid}/form")
def r_save_form(rid: int, body: FormIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                _: bool = Depends(require_settings_manage)):
    return save_form(db, tenant_id(db), rid, body, user.email)


# ─── r18: the user-picker's people (active sign-ins), for the portal and the agent page ─
PEOPLE_MIN_CHARS = 2


def search_people(db: Session, q: Optional[str], me: Optional[GRCUser] = None) -> List[dict]:
    term = (q or "").strip()[:100]
    if len(term) < PEOPLE_MIN_CHARS:  # owner 22 Dec: an empty box lists the requester and their team first
        return browse_people(db, me) if me is not None else []
    like = "%" + term.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
    rows = (db.query(GRCUser).filter(GRCUser.is_active.is_(True), GRCUser.email.isnot(None),
                                     or_(GRCUser.email.ilike(like, escape="\\"), GRCUser.display_name.ilike(like, escape="\\"),
                                         GRCUser.username.ilike(like, escape="\\")))
            .order_by(GRCUser.display_name.asc(), GRCUser.email.asc()).limit(PEOPLE_MAX).all())
    return [_person(u) for u in rows]


def _person(u: GRCUser, team: bool = False) -> dict:
    return {"email": u.email.lower(), "name": u.display_name or u.username or u.email, "team": team}


def browse_people(db: Session, me: GRCUser) -> List[dict]:
    """The box before anything is typed: the requester, then the people in their teams, then other active
    people by name, PEOPLE_MAX in all (names and emails only, as a 2-letter search already shows)."""
    from ...models import TeamMember
    teams = [t for (t,) in db.query(TeamMember.team_id).filter(TeamMember.user_id == me.id)]
    mates = {u for (u,) in db.query(TeamMember.user_id).filter(TeamMember.team_id.in_(teams))} if teams else set()
    active = db.query(GRCUser).filter(GRCUser.is_active.is_(True), GRCUser.email.isnot(None))
    by_name = (GRCUser.display_name.asc(), GRCUser.email.asc())
    first = active.filter(GRCUser.id.in_(mates | {me.id})).order_by(*by_name).limit(PEOPLE_MAX).all()
    first.sort(key=lambda u: u.id != me.id)  # the requester on top (sort is stable: the rest stay by name)
    seen = {u.id for u in first}
    rest = active.filter(~GRCUser.id.in_(seen)).order_by(*by_name).limit(PEOPLE_MAX - len(first)).all() \
        if len(first) < PEOPLE_MAX else []
    return [_person(u, team=u.id != me.id) for u in first] + [_person(u) for u in rest]


@router.get("/form-people")
def r_form_people(q: Optional[str] = None, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(_require_any("helpdesk:requests:view_own", "helpdesk:tickets:view"))):
    return {"people": search_people(db, q, user)}


@router.get("/form-ai-tools")
def r_form_ai_tools(db: Session = Depends(get_db),
                    _: bool = Depends(_require_any("helpdesk:requests:view_own", "helpdesk:tickets:view"))):
    """F16: the AI tools an 'aitool' question offers: the live AI catalogue, names only. Owner 22 Dec: the tools
    already found on this organization's hosts (Inventory > AI) come first, marked in_use (no host data)."""
    return {"tools": ai_tools_for_form(db, tenant_id(db))}


def ai_tools_in_use(db: Session, tid: int) -> set:
    """Catalogue keys of the AI tools found on this tenant's hosts."""
    from ...models import ITAsset
    from sqlalchemy import String, cast
    rows = db.query(ITAsset.platform_properties).filter(
        ITAsset.tenant_id == tid, cast(ITAsset.platform_properties, String).like('%"ai_items"%'))
    return {i["key"] for (pp,) in rows if isinstance(pp, dict)
            for i in (pp.get("ai_items") or []) if isinstance(i, dict) and i.get("key")}


def ai_tools_for_form(db: Session, tid: int) -> List[dict]:
    from grc.modules.ai_inventory.catalogue import tool_choices
    used = ai_tools_in_use(db, tid)
    tools = [{**t, "in_use": t["key"] in used} for t in tool_choices()]
    return sorted(tools, key=lambda t: not t["in_use"])  # stable: each group stays by name


# ─── per-ticket values (detail page) ─────────────────────────────────────────
class TicketValuesIn(BaseModel):
    values: dict = Field(default_factory=dict)


@router.put("/tickets/{name}/custom-fields")
def set_ticket_values(name: str, body: TicketValuesIn, db: Session = Depends(get_db),
                      user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    """Merge the sent values into the ticket's: its global fields and (r18) its request-form
    answers. A required field can't be cleared; fields not sent are left as they are."""
    from . import tickets  # lazy: tickets imports this module
    tid = tenant_id(db)
    t = tickets._get_ticket(db, tid, name)
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    sent = merge_answers(db, tid, t, body.values,
                         _defs(db, tid, t.process, _ticket_category(db, tid, t)) + _item_defs(db, tid, t.request_item_id))
    # values may be free text → audit the field ids only
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ticket.update", entity="ticket",
             entity_id=t.id, after={"custom_fields_set": sent})
    db.commit()
    return {"ok": True}


# ─── r18: the example form a new tenant's laptop item ships with ─────────────
EXAMPLE_FORM = [  # label, type, options, required, help text, show-if (index, equals)
    ("Who is the laptop for?", "user", None, True, "The person who will use it. Pick yourself if it's for you.", None),
    ("Model", "select", ["Standard 14-inch", "Performance 16-inch", "Lightweight 13-inch"], True,
     "Performance is for engineering, design and data work.", None),
    ("Needed by", "date", None, False, None, None),
    ("Is it replacing a laptop?", "yesno", None, True, None, None),
    ("Laptop being replaced", "ci", None, True, "So the old one can be collected and wiped.", (3, "Yes")),
    ("Accessories", "multiselect", ["Docking station", "Second monitor", "Headset", "Keyboard and mouse"], False,
     None, None),
    ("Business reason", "textarea", None, False, None, None),
]


def seed_example_form(db: Session, tid: int, rid: int) -> None:
    """Add EXAMPLE_FORM to a request item the seed has JUST created (never to an existing one).
    The caller commits."""
    rows: List[HDCustomField] = []
    for i, (label, ftype, opts, req, help_text, _) in enumerate(EXAMPLE_FORM):
        d = HDCustomField(tenant_id=tid, request_item_id=rid, label=label, field_type=ftype, options=opts,
                          required=req, help_text=help_text, sort_order=i, enabled=True)
        db.add(d)
        rows.append(d)
    db.flush()
    for d, spec in zip(rows, EXAMPLE_FORM):
        if spec[5]:
            d.show_if = {"field_id": rows[spec[5][0]].id, "equals": spec[5][1]}
