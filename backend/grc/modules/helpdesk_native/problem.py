"""Problems — process actions over the shared ticket engine (spec §5).

A problem is an HDTicket with process='problem'. Beyond the process-scoped list
it owns: linking/unlinking incidents (a JSON id array on the problem ticket),
the known-error toggle, and editing root_cause/workaround/problem_resolution.
Every write routes through Agent A's `update_ticket` (which serializes a
linked_incident_ids list → JSON string and coerces known_error → bool); the
array is read here to mutate it idempotently. Missing/cross-tenant ids follow
the ticket write path's soft-error convention ({"ok": False, "error": ...}).
"""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...models import GRCUser, HDTicket, get_db
from ...routers.auth_router import require_auth
from . import tickets  # Agent A's write path; attrs resolve at call time
from .relations import stamp
from .audit import hd_audit
from .common import require_processes_manage, require_processes_view, tenant_id

router = APIRouter(prefix="/helpdesk/problems", tags=["Help Desk (native)"])


def _get_problem(db: Session, tid: int, pid: int) -> Optional[HDTicket]:
    """Tenant-scoped fetch (the tenant filter is the isolation guard; a
    cross-tenant id yields no row). Mirrors tickets._get_ticket."""
    return (
        db.query(HDTicket)
        .filter(HDTicket.id == pid, HDTicket.tenant_id == tid)
        .first()
    )


def _linked_ids(ticket: HDTicket) -> list:
    """Parse linked_incident_ids (JSON array string) → list[int]; tolerate
    null/garbage so a corrupt value never 500s the link action."""
    try:
        v = json.loads(ticket.linked_incident_ids or "[]")
    except (ValueError, TypeError):
        return []
    return [int(x) for x in v] if isinstance(v, list) else []


def _log_link(db: Session, tid: int, problem: HDTicket, incident_id: int, verb: str) -> None:
    """Activity on the problem and on the incident (when it is in this tenant)."""
    tickets._activity(db, tid, problem, f"{verb} incident #{incident_id}")
    inc = _get_problem(db, tid, incident_id)  # tenant-scoped fetch by id
    if inc is not None:
        tickets._activity(db, tid, inc, f"{verb} {'to' if verb == 'linked' else 'from'} problem #{problem.id}")


class IncidentLink(BaseModel):
    incident_id: int


class KnownError(BaseModel):
    known_error: bool


class ProblemUpdate(BaseModel):
    root_cause: Optional[str] = None
    workaround: Optional[str] = None
    problem_resolution: Optional[str] = None
    symptom: Optional[str] = None
    # B16: impact/urgency re-derive priority from the matrix in update_ticket.
    impact: Optional[str] = None
    urgency: Optional[str] = None


@router.get("")
def list_problems(db: Session = Depends(get_db), _: bool = Depends(require_processes_view)):
    return tickets.list_tickets(db, tenant_id(db), process="problem")


@router.post("/{pid}/link-incident")
def link_incident(pid: int, body: IncidentLink, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_processes_manage)):
    tid = tenant_id(db)
    ticket = _get_problem(db, tid, pid)
    if not ticket:
        return {"ok": False, "error": "not found"}
    ids = _linked_ids(ticket)
    fresh = body.incident_id not in ids
    if fresh:          # idempotent
        ids.append(body.incident_id)
    r = tickets.update_ticket(db, tid, pid, {"linked_incident_ids": ids})
    if r.get("ok"):
        _log_link(db, tid, ticket, body.incident_id, "linked")
        if fresh:  # r14 G2: who linked it
            stamp(db, tid, pid, [body.incident_id], current_user.email)
        hd_audit(db, tenant_id=tid, actor_email=current_user.email,
                 action="problem.link_incident", entity="problem", entity_id=pid,
                 after={"incident_id": body.incident_id, "linked_count": len(ids)})
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
        tickets._emit("problem_incident_linked", db, tid, ticket)
    return r


@router.post("/{pid}/unlink-incident")
def unlink_incident(pid: int, body: IncidentLink, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_processes_manage)):
    tid = tenant_id(db)
    ticket = _get_problem(db, tid, pid)
    if not ticket:
        return {"ok": False, "error": "not found"}
    was = _linked_ids(ticket)
    ids = [i for i in was if i != body.incident_id]   # idempotent
    r = tickets.update_ticket(db, tid, pid, {"linked_incident_ids": ids})
    if r.get("ok"):
        if body.incident_id in was:  # r13 (prod #22): an unlink shows in both activity logs
            _log_link(db, tid, ticket, body.incident_id, "unlinked")
        hd_audit(db, tenant_id=tid, actor_email=current_user.email,
                 action="problem.unlink_incident", entity="problem", entity_id=pid,
                 after={"incident_id": body.incident_id, "linked_count": len(ids)})
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return r


@router.post("/{pid}/known-error")
def set_known_error(pid: int, body: KnownError, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_processes_manage)):
    # update_ticket soft-errors on a missing/cross-tenant id, so no separate fetch.
    tid = tenant_id(db)
    r = tickets.update_ticket(db, tid, pid, {"known_error": body.known_error})
    if r.get("ok"):
        hd_audit(db, tenant_id=tid, actor_email=current_user.email,
                 action="problem.known_error", entity="problem", entity_id=pid,
                 after={"known_error": body.known_error})
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return r


@router.put("/{pid}")
def update_problem(pid: int, body: ProblemUpdate, db: Session = Depends(get_db),
                   current_user: GRCUser = Depends(require_auth),
                   _: bool = Depends(require_processes_manage)):
    tid = tenant_id(db)
    payload = body.model_dump(exclude_unset=True)
    r = tickets.update_ticket(db, tid, pid, payload)
    if r.get("ok"):
        # root_cause/workaround/problem_resolution are free-text → log field NAMES only.
        hd_audit(db, tenant_id=tid, actor_email=current_user.email,
                 action="problem.update", entity="problem", entity_id=pid,
                 after={"fields_set": sorted(payload.keys())})
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return r
