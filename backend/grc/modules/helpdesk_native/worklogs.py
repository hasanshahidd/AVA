"""Ticket worklogs (time tracking): an agent logs minutes against a ticket with a note,
the work date and a billable flag. Anyone with ticket view sees the log + totals;
logging needs ticket edit, and an agent may delete only their OWN entries."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, HDTicketWorklog, get_db
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .common import iso, require_edit, require_view, tenant_id
from .watchers import _ticket

router = APIRouter(prefix="/helpdesk/tickets", tags=["Help Desk (native)"])

MAX_MINUTES = 24 * 60  # one entry covers at most a day


class WorklogBody(BaseModel):
    minutes: int = Field(..., ge=1, le=MAX_MINUTES)
    note: Optional[str] = Field(None, max_length=2000)
    work_date: Optional[date] = None   # defaults to today
    billable: bool = False


def list_worklogs(db: Session, tid: int, ticket_id: int) -> dict:
    rows = (db.query(HDTicketWorklog)
            .filter(HDTicketWorklog.tenant_id == tid, HDTicketWorklog.ticket_id == ticket_id)
            .order_by(HDTicketWorklog.work_date.desc(), HDTicketWorklog.id.desc()).all())
    return {
        "worklogs": [{"id": w.id, "agent": w.agent, "minutes": w.minutes, "note": w.note,
                      "work_date": w.work_date.isoformat() if w.work_date else None,
                      "billable": bool(w.billable), "created": iso(w.created_at)} for w in rows],
        "total_minutes": sum(w.minutes for w in rows),
        "billable_minutes": sum(w.minutes for w in rows if w.billable),
    }


def add_worklog(db: Session, tid: int, ticket_id: int, body: WorklogBody, agent: str) -> int:
    row = HDTicketWorklog(tenant_id=tid, ticket_id=ticket_id, agent=agent, minutes=body.minutes,
                          note=(body.note or "").strip() or None,
                          work_date=body.work_date or date.today(), billable=body.billable)
    db.add(row)
    db.flush()  # the id, for the audit row that commits with it
    hd_audit(db, tenant_id=tid, actor_email=agent, action="ticket.worklog_add", entity="ticket",
             entity_id=ticket_id, after={"worklog_id": row.id, "minutes": row.minutes,
                                         "billable": row.billable})
    db.commit()
    return row.id


def delete_worklog(db: Session, tid: int, ticket_id: int, worklog_id: int, actor: str) -> None:
    row = (db.query(HDTicketWorklog)
           .filter(HDTicketWorklog.tenant_id == tid, HDTicketWorklog.ticket_id == ticket_id,
                   HDTicketWorklog.id == worklog_id).first())
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    if (row.agent or "").lower() != (actor or "").lower():
        raise HTTPException(status_code=403, detail="You can only delete your own time entries.")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.worklog_delete", entity="ticket",
             entity_id=ticket_id, before={"worklog_id": worklog_id, "minutes": row.minutes})
    db.delete(row)
    db.commit()


@router.get("/{name}/worklogs")
def get_worklogs(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    return list_worklogs(db, tid, _ticket(db, tid, name).id)


@router.post("/{name}/worklogs")
def post_worklog(name: str, body: WorklogBody, db: Session = Depends(get_db),
                 user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    tid = tenant_id(db)
    return {"ok": True, "id": add_worklog(db, tid, _ticket(db, tid, name).id, body, user.email)}


@router.delete("/{name}/worklogs/{worklog_id}")
def remove_worklog(name: str, worklog_id: int, db: Session = Depends(get_db),
                   user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    tid = tenant_id(db)
    delete_worklog(db, tid, _ticket(db, tid, name).id, worklog_id, user.email)
    return {"ok": True}
