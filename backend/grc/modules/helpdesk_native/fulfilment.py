"""Service request fulfilment (round 14): the task checklist a request is fulfilled through.

Stages a requester sees: Submitted -> Approval (only when the request needed one) ->
Fulfilment -> Confirm -> Closed. Fulfilment is a checklist of tasks per service request,
made from the catalogue item's task template (HDRequestItem.task_template) or, when the
item has none, the default "Prepare / Deliver / Confirm with requester". Tasks are made
when the portal raises a request from a catalogue item, and lazily on first read for
older requests (``ensure_tasks``; idempotent: a removed task stays as a removed row, so a
checklist is never made twice). Confirm reuses the portal's confirm endpoint (portal.py)
and Settings -> General auto-close (tickets.close_tickets_after_n_days) for auto-confirm.

    GET    /helpdesk/tickets/{name}/tasks
    POST   /helpdesk/tickets/{name}/tasks        {title, owner?}
    PATCH  /helpdesk/tickets/{name}/tasks/{id}   {title?, owner?, status?}
    DELETE /helpdesk/tickets/{name}/tasks/{id}
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import HDAgent, HDApproval, HDRequestItem, HDTicket, HDTicketTask, get_db
from . import tickets
from .audit import hd_audit
from .common import current_user_email, iso, require_edit, require_view, tenant_id

router = APIRouter(prefix="/helpdesk/tickets", tags=["Help Desk fulfilment tasks"])

SERVICE_REQUEST = "service_request"
DEFAULT_TASKS = ("Prepare", "Deliver", "Confirm with requester")
MAX_TASKS = 20
MAX_TITLE = 120
MAX_TICKET_TASKS = 40  # a request may grow past its template, but not without bound
STATUS_LABEL = {"todo": "To do", "in_progress": "In progress", "done": "Done"}


# ─── template validation (catalogue item admin) ───────────────────────────
def clean_task_template(value: Any) -> Optional[List[str]]:
    """An ordered list of task names: trimmed, blanks dropped, each <= 120 chars, at most 20.
    None/empty -> None (the item uses the default checklist). Plain-words 400 otherwise."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise HTTPException(status_code=400, detail="Tasks must be a list of task names.")
    names = [v.strip() for v in value if v.strip()]
    long = next((n for n in names if len(n) > MAX_TITLE), None)
    if long:
        raise HTTPException(status_code=400, detail=f"Task names can be at most {MAX_TITLE} characters: \"{long[:40]}…\"")
    if len(names) > MAX_TASKS:
        raise HTTPException(status_code=400, detail=f"A request item can have at most {MAX_TASKS} tasks.")
    return names or None


def _clean_title(title: Optional[str]) -> str:
    t = (title or "").strip()
    if not t:
        raise HTTPException(status_code=400, detail="Give the task a name.")
    if len(t) > MAX_TITLE:
        raise HTTPException(status_code=400, detail=f"Task names can be at most {MAX_TITLE} characters.")
    return t


# ─── generation ─────────────────────────────────────────────────────────────
def _rows(db: Session, tid: int, ticket_id: int, include_removed: bool = False) -> List[HDTicketTask]:
    q = db.query(HDTicketTask).filter(HDTicketTask.tenant_id == tid, HDTicketTask.ticket_id == ticket_id)
    if not include_removed:
        q = q.filter(HDTicketTask.removed.is_(False))
    return q.order_by(HDTicketTask.idx.asc(), HDTicketTask.id.asc()).all()


def template_for(db: Session, tid: int, ticket: HDTicket) -> List[str]:
    item = (db.query(HDRequestItem).filter_by(tenant_id=tid, id=ticket.request_item_id).first()
            if ticket.request_item_id else None)
    names = [n.strip()[:MAX_TITLE] for n in ((item.task_template if item else None) or [])
             if isinstance(n, str) and n.strip()][:MAX_TASKS]
    return names or list(DEFAULT_TASKS)


def ensure_tasks(db: Session, tid: int, ticket: HDTicket) -> None:
    """Make the checklist once for a service request (no-op when any task row exists,
    removed ones included). Commits; a racing first read loses on the unique slot and is ignored."""
    if ticket.process != SERVICE_REQUEST:
        return
    if db.query(HDTicketTask.id).filter(HDTicketTask.tenant_id == tid, HDTicketTask.ticket_id == ticket.id).first():
        return
    for i, title in enumerate(template_for(db, tid, ticket)):
        db.add(HDTicketTask(tenant_id=tid, ticket_id=ticket.id, idx=i, title=title, status="todo", removed=False))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # another request made it first


# ─── read model ──────────────────────────────────────────────────────────────
def _names(db: Session, tid: int, emails: List[str]) -> dict:
    wanted = {e for e in emails if e}
    if not wanted:
        return {}
    return {u: (n or u) for u, n in db.query(HDAgent.user, HDAgent.agent_name)
            .filter(HDAgent.tenant_id == tid, HDAgent.user.in_(wanted))}


def _counts(rows: List[HDTicketTask]) -> dict:
    left = [r for r in rows if r.status != "done"]
    return {"done": len(rows) - len(left), "total": len(rows), "next": left[0].title if left else None}


def list_tasks(db: Session, tid: int, ticket: HDTicket) -> dict:
    ensure_tasks(db, tid, ticket)
    rows = _rows(db, tid, ticket.id)
    names = _names(db, tid, [r.owner for r in rows] + [r.done_by for r in rows])
    return {
        "tasks": [{"id": r.id, "title": r.title, "owner": r.owner, "owner_name": names.get(r.owner, r.owner),
                   "status": r.status, "done_at": iso(r.done_at), "done_by": r.done_by,
                   "done_by_name": names.get(r.done_by, r.done_by)} for r in rows],
        **_counts(rows),
    }


def all_done(db: Session, tid: int, ticket) -> bool:
    """qa5 #314: a service request whose fulfilment checklist is fully ticked (and has tasks)."""
    if ticket.process != SERVICE_REQUEST:
        return False
    rows = _rows(db, tid, ticket.id)
    return bool(rows) and all(r.status == "done" for r in rows)


def summary(db: Session, tid: int, ticket: HDTicket) -> Optional[dict]:
    """{done, total, next} for the ticket detail payload; None for other processes."""
    if ticket.process != SERVICE_REQUEST:
        return None
    ensure_tasks(db, tid, ticket)
    return _counts(_rows(db, tid, ticket.id))


def _stage(db: Session, tid: int, ticket: HDTicket, rows: List[HDTicketTask], needs_approval: bool) -> str:
    status = ticket.status.label_agent if ticket.status is not None else ""
    if status == tickets.CLOSED_LABEL or ticket.cancelled_on:
        return "Closed"
    if ticket.status_category == tickets.RESOLVED:
        return "Confirm"
    if needs_approval and (ticket.approval_state or "") in ("draft", "pending", "pending_approval", "rejected"):
        return "Approval"
    if ticket.assigned_agent or ticket.first_responded_on or any(r.status != "todo" for r in rows):
        return "Fulfilment"
    return "Submitted"


def portal_block(db: Session, tid: int, ticket: HDTicket) -> Optional[dict]:
    """What the requester sees: the stages, the current one and task progress, names only (no owners)."""
    if ticket.process != SERVICE_REQUEST:
        return None
    ensure_tasks(db, tid, ticket)
    rows = _rows(db, tid, ticket.id)
    needs = db.query(HDApproval.id).filter(HDApproval.tenant_id == tid, HDApproval.ticket_id == ticket.id,
                                           HDApproval.kind != "closure").first() is not None
    stages = ["Submitted", *(["Approval"] if needs else []), "Fulfilment", "Confirm", "Closed"]
    return {"stages": stages, "stage": _stage(db, tid, ticket, rows, needs),
            "tasks": [{"title": r.title, "done": r.status == "done"} for r in rows], **_counts(rows)}


# ─── writes ──────────────────────────────────────────────────────────────────
def _sr(db: Session, tid: int, name: str) -> HDTicket:
    t = tickets._get_ticket(db, tid, name)
    if t is None:
        raise HTTPException(status_code=404, detail="That ticket no longer exists.")
    if t.process != SERVICE_REQUEST:
        raise HTTPException(status_code=400, detail="Only service requests have fulfilment tasks.")
    return t


def _task(db: Session, tid: int, ticket: HDTicket, task_id: int) -> HDTicketTask:
    row = (db.query(HDTicketTask).filter(HDTicketTask.tenant_id == tid, HDTicketTask.ticket_id == ticket.id,
                                         HDTicketTask.id == task_id, HDTicketTask.removed.is_(False)).first())
    if row is None:
        raise HTTPException(status_code=404, detail="That task no longer exists. Refresh the list.")
    return row


def _owner(db: Session, tid: int, owner: Optional[str]) -> Optional[str]:
    owner = (owner or "").strip() or None
    if owner:
        err = tickets._unassignable_reason(db, tid, owner)
        if err:
            raise HTTPException(status_code=400, detail=err)
    return owner


def _log(db: Session, tid: int, ticket: HDTicket, actor: Optional[str], line: str, action: str,
         task_id: int, before: Optional[dict], after: Optional[dict]) -> None:
    tickets._activity(db, tid, ticket, line)
    hd_audit(db, tenant_id=tid, actor_email=actor, action=action, entity="ticket", entity_id=ticket.id,
             before=before, after={"task_id": task_id, **(after or {})})
    db.commit()


def add_task(db: Session, tid: int, name: str, title: Optional[str], owner: Optional[str], actor: Optional[str]) -> dict:
    t = _sr(db, tid, name)
    ensure_tasks(db, tid, t)
    title, owner = _clean_title(title), _owner(db, tid, owner)
    if len(_rows(db, tid, t.id)) >= MAX_TICKET_TASKS:
        raise HTTPException(status_code=400, detail=f"A request can have at most {MAX_TICKET_TASKS} tasks.")
    top = db.query(func.max(HDTicketTask.idx)).filter(HDTicketTask.tenant_id == tid,
                                                      HDTicketTask.ticket_id == t.id).scalar()
    row = HDTicketTask(tenant_id=tid, ticket_id=t.id, idx=(top if top is not None else -1) + 1, title=title,
                       owner=owner, status="todo", removed=False, created_by=actor)
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Someone added a task at the same moment. Try again.")
    _log(db, tid, t, actor, f"Task added: {title}", "ticket.task.add", row.id, None, {"title": title, "owner": owner})
    return {"ok": True, **list_tasks(db, tid, t)}


def update_task(db: Session, tid: int, name: str, task_id: int, data: dict, actor: Optional[str]) -> dict:
    t = _sr(db, tid, name)
    row = _task(db, tid, t, task_id)
    before = {"title": row.title, "owner": row.owner, "status": row.status}
    lines = []
    if "title" in data and data["title"] is not None:
        title = _clean_title(data["title"])
        if title != row.title:
            lines.append(f"Task renamed: {row.title} → {title}")
            row.title = title
    if "owner" in data:
        owner = _owner(db, tid, data["owner"])
        if owner != row.owner:
            who = _names(db, tid, [owner]).get(owner, owner) if owner else None
            lines.append(f"Task owner: {row.title} → {who}" if who else f"Task owner removed: {row.title}")
            row.owner = owner
    if "status" in data and data["status"] is not None:
        status = data["status"]
        if status not in STATUS_LABEL:
            raise HTTPException(status_code=400, detail="Status must be To do, In progress or Done.")
        if status != row.status:
            row.status = status
            row.done_at, row.done_by = (datetime.utcnow(), actor) if status == "done" else (None, None)
            lines.append(f"Task done: {row.title}" if status == "done" else f"Task {STATUS_LABEL[status].lower()}: {row.title}")
    if lines:
        _log(db, tid, t, actor, "; ".join(lines), "ticket.task.update", row.id, before,
             {"title": row.title, "owner": row.owner, "status": row.status})
    return {"ok": True, **list_tasks(db, tid, t)}


def remove_task(db: Session, tid: int, name: str, task_id: int, actor: Optional[str]) -> dict:
    t = _sr(db, tid, name)
    row = _task(db, tid, t, task_id)
    row.removed = True
    _log(db, tid, t, actor, f"Task removed: {row.title}", "ticket.task.remove", row.id, {"title": row.title}, None)
    return {"ok": True, **list_tasks(db, tid, t)}


# ─── routes ──────────────────────────────────────────────────────────────────
class TaskCreate(BaseModel):
    title: str
    owner: Optional[str] = None


class TaskUpdate(BaseModel):
    title: Optional[str] = None
    owner: Optional[str] = None
    status: Optional[str] = None


@router.get("/{name}/tasks", dependencies=[Depends(require_view)])
def r_list(name: str, db: Session = Depends(get_db)):
    tid = tenant_id(db)
    return list_tasks(db, tid, _sr(db, tid, name))


@router.post("/{name}/tasks", dependencies=[Depends(require_edit)])
def r_add(name: str, body: TaskCreate, db: Session = Depends(get_db), email: str = Depends(current_user_email)):
    return add_task(db, tenant_id(db), name, body.title, body.owner, email)


@router.patch("/{name}/tasks/{task_id}", dependencies=[Depends(require_edit)])
def r_update(name: str, task_id: int, body: TaskUpdate, db: Session = Depends(get_db),
             email: str = Depends(current_user_email)):
    return update_task(db, tenant_id(db), name, task_id, body.model_dump(exclude_unset=True), email)


@router.delete("/{name}/tasks/{task_id}", dependencies=[Depends(require_edit)])
def r_remove(name: str, task_id: int, db: Session = Depends(get_db), email: str = Depends(current_user_email)):
    return remove_task(db, tenant_id(db), name, task_id, email)
