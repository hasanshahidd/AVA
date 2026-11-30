"""One-click convert (B13/B19) — raise a Problem or a Change from a ticket.

Creates the new record pre-filled from the source (subject, description,
impact/urgency, affected CI/service, department, category by taxonomy key) and
links the source in the SAME insert, using the links the related block already
reads: a problem's linked_incident_ids, a change's origin_ticket_id/process.
Creation goes through tickets.create_ticket (priority matrix, SLA, assignment,
audit), so one commit covers create + link.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDChangeCategory, HDIncidentCategory, HDPriorityMatrix, HDProblemCategory,
    HDTicketPriority, get_db,
)
from ...routers.auth_router import require_auth
from . import tickets
from .audit import hd_audit
from .common import require_edit, require_processes_manage, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

# target -> source processes it may be raised from. Change mirrors
# change.set_origin (origin must be an incident or a problem).
CONVERT_FROM = {
    "problem": ("incident", "service_request", "question"),
    "change": ("incident", "problem"),
}
_CATEGORY = {  # process -> (category model, ticket column)
    "incident": (HDIncidentCategory, "incident_category_id"),
    "problem": (HDProblemCategory, "problem_category_id"),
    "change": (HDChangeCategory, "change_category_id"),
}
_COPIED = ("subject", "description", "priority_id", "impact", "urgency", "ci_id", "business_service_id",
           "department_id", "customer_id", "contact", "support_group_code", "agent_group_id")


def convert_payload(src, target: str) -> dict:
    """Pure: the create_ticket payload for raising `target` from ticket `src`.
    Raises 400 when that conversion isn't allowed."""
    sp = src.process or "incident"
    if sp not in CONVERT_FROM.get(target, ()):
        raise HTTPException(status_code=400,
                            detail=f"a {sp.replace('_', ' ')} cannot be converted to a {target}")
    payload = {f: getattr(src, f) for f in _COPIED if getattr(src, f, None) not in (None, "")}
    payload["process"] = target
    payload.update(origin_ticket_id=src.id, origin_process=sp)  # r13: where it came from (Related tag)
    if target == "problem":
        payload["linked_incident_ids"] = [src.id]
    else:
        payload.update(change_type="normal", change_risk="medium")  # New-change form defaults
    return payload


def _impact_urgency_for(db: Session, tid: int, priority_id: Optional[int]) -> Optional[tuple]:
    """(impact, urgency) that give this priority: the tenant's own matrix cell first, then
    the built-in grid. Used when the source ticket has a priority but no impact/urgency,
    so the new record's impact/urgency agree with the priority it inherits."""
    if not priority_id:
        return None
    cell = (db.query(HDPriorityMatrix.impact, HDPriorityMatrix.urgency)
            .filter(HDPriorityMatrix.tenant_id == tid, HDPriorityMatrix.priority_id == priority_id)
            .order_by(HDPriorityMatrix.id.asc()).first())
    if cell and cell[0] and cell[1]:
        return str(cell[0]).lower(), str(cell[1]).lower()
    name = db.query(HDTicketPriority.name).filter(
        HDTicketPriority.id == priority_id, HDTicketPriority.tenant_id == tid).scalar()
    for imp, row in tickets.PRIORITY_MATRIX.items():  # high impact first = the usual reading
        for urg, pname in row.items():
            if pname == name:
                return imp, urg
    return None


def _mapped_category(db: Session, tid: int, src, target: str) -> Optional[int]:
    """Same category in the target taxonomy, matched on the shared natural key."""
    s = _CATEGORY.get(src.process or "incident")
    cat_id = getattr(src, s[1], None) if s else None
    if not cat_id:
        return None
    key = db.query(s[0].key).filter(s[0].id == cat_id, s[0].tenant_id == tid).scalar()
    model = _CATEGORY[target][0]
    row = db.query(model.id).filter(model.tenant_id == tid, model.key == key).first() if key else None
    return row[0] if row else None


def convert_ticket(db: Session, tid: int, name: str, target: str,
                   actor: Optional[str] = None) -> dict:
    src = tickets._get_ticket(db, tid, name)
    if not src:
        return {"ok": False, "error": "not found"}
    payload = convert_payload(src, target)
    if not (payload.get("impact") and payload.get("urgency")):
        iu = _impact_urgency_for(db, tid, payload.get("priority_id"))
        if iu:
            payload["impact"], payload["urgency"] = iu
    cat = _mapped_category(db, tid, src, target)
    if cat:
        payload[_CATEGORY[target][1]] = cat
    r = tickets.create_ticket(db, tid, payload, raised_by=actor)
    if r.get("ok"):
        new = tickets._get_ticket(db, tid, r["name"])
        if target == "problem":  # r13 (prod #17): both activity logs say what happened
            tickets._activity(db, tid, src, f"converted to problem #{r['name']}")
            if new is not None:
                tickets._activity(db, tid, new, f"converted from #{src.id}")
        else:
            tickets._activity(db, tid, src, f"raised change #{r['name']}")
            if new is not None:
                tickets._activity(db, tid, new, f"change raised from #{src.id}")
        hd_audit(db, tenant_id=tid, actor_email=actor, action=f"ticket.convert_{target}",
                 entity="ticket", entity_id=src.id, after={"new_ticket": r["name"]})
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return r


class ConvertBody(BaseModel):
    target: Literal["problem", "change"]


@router.post("/tickets/{name}/convert")
def post_convert(name: str, body: ConvertBody, db: Session = Depends(get_db),
                 current_user: GRCUser = Depends(require_auth),
                 _edit: bool = Depends(require_edit),
                 _proc: bool = Depends(require_processes_manage)):
    return convert_ticket(db, tenant_id(db), name, body.target, current_user.email)
