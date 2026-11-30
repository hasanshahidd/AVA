"""Ticket watchers: agents (and a requester's colleagues, by email) follow a ticket and
get a bell + email on its public replies, customer replies, status changes and resolve.

`notify_watchers` is called by tickets.py AFTER the triggering operation has committed;
it never raises and excludes the actor (nobody is alerted about their own action).
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, HDTicket, HDTicketWatcher, get_db
from ...routers.auth_router import require_auth
from . import notify
from .audit import hd_audit
from .common import iso, require_edit, require_view, tenant_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/helpdesk/tickets", tags=["Help Desk (native)"])

_EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def notify_watchers(db: Session, tid: int, ticket: HDTicket, what: str,
                    actor: Optional[str]) -> None:
    """Bell + email every watcher of `ticket` that `what` happened, minus the actor."""
    try:
        emails = [e for (e,) in db.query(HDTicketWatcher.email).filter(
            HDTicketWatcher.tenant_id == tid, HDTicketWatcher.ticket_id == ticket.id).all()]
        if not emails:
            return
        notify.notify_users(db, tid, subject=f"Ticket #{ticket.id}: {what}"[:200],
                            message=f"'{ticket.subject}': {what}" + (f" by {actor}" if actor else "") + ".",
                            emails=emails, exclude=[actor], ticket_id=ticket.id,
                            event="status_change" if what == "resolved" or what.startswith("status") else "reply")
        db.commit()
    except Exception:  # noqa: BLE001 — a watcher alert must never break the ticket operation
        db.rollback()
        logger.warning("helpdesk.watchers notify failed ticket=%s", ticket.id, exc_info=True)


# ─── reads / writes ───────────────────────────────────────────────────────────
def _ticket(db: Session, tid: int, name: str) -> HDTicket:
    from .tickets import _get_ticket  # lazy: tickets imports this module lazily too
    t = _get_ticket(db, tid, name)
    if not t:
        raise HTTPException(status_code=404, detail="not found")
    return t


def _rows(db: Session, tid: int, ticket_id: int):
    return (db.query(HDTicketWatcher)
            .filter(HDTicketWatcher.tenant_id == tid, HDTicketWatcher.ticket_id == ticket_id)
            .order_by(HDTicketWatcher.created_at.asc(), HDTicketWatcher.id.asc()).all())


def _add(db: Session, tid: int, ticket: HDTicket, email: str, actor: str) -> None:
    email = email.strip().lower()
    if any(w.email == email for w in _rows(db, tid, ticket.id)):
        return
    db.add(HDTicketWatcher(tenant_id=tid, ticket_id=ticket.id, email=email, added_by=actor))
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.watcher_add",
             entity="ticket", entity_id=ticket.id, after={"self": email == actor.lower()})
    db.commit()


def _remove(db: Session, tid: int, ticket: HDTicket, row: HDTicketWatcher, actor: str) -> None:
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.watcher_remove",
             entity="ticket", entity_id=ticket.id, before={"watcher_id": row.id})
    db.delete(row)
    db.commit()


class WatcherBody(BaseModel):
    email: str = Field(..., max_length=255, pattern=_EMAIL)


@router.get("/{name}/watchers")
def list_watchers(name: str, db: Session = Depends(get_db),
                  user: GRCUser = Depends(require_auth), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    t = _ticket(db, tid, name)
    rows = _rows(db, tid, t.id)
    me = (user.email or "").lower()
    return {"watchers": [{"id": w.id, "email": w.email, "added_by": w.added_by,
                          "created": iso(w.created_at)} for w in rows],
            "watching": any(w.email == me for w in rows)}


@router.post("/{name}/watch")
def toggle_watch(name: str, db: Session = Depends(get_db),
                 user: GRCUser = Depends(require_auth), _: bool = Depends(require_view)):
    """Follow / unfollow the ticket yourself (only touches your own subscription)."""
    tid = tenant_id(db)
    t = _ticket(db, tid, name)
    me = (user.email or "").lower()
    mine = next((w for w in _rows(db, tid, t.id) if w.email == me), None)
    if mine:
        _remove(db, tid, t, mine, user.email)
    else:
        _add(db, tid, t, me, user.email)
    return {"ok": True, "watching": mine is None}


@router.post("/{name}/watchers")
def add_watcher(name: str, body: WatcherBody, db: Session = Depends(get_db),
                user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    tid = tenant_id(db)
    _add(db, tid, _ticket(db, tid, name), body.email, user.email)
    return {"ok": True}


@router.delete("/{name}/watchers/{watcher_id}")
def remove_watcher(name: str, watcher_id: int, db: Session = Depends(get_db),
                   user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    tid = tenant_id(db)
    t = _ticket(db, tid, name)
    row = next((w for w in _rows(db, tid, t.id) if w.id == watcher_id), None)
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    _remove(db, tid, t, row, user.email)
    return {"ok": True}
