"""Merge a duplicate ticket INTO a target, and split a reply/comment out into a new ticket.

Merge copies the duplicate's replies, internal notes and attachment rows onto the target
(attachments share the stored file by storage_key — ticket attachments are never deleted
from disk), marks the duplicate is_merged/merged_with_id, closes it with resolution
"Duplicate — Merged into #N", and logs activity on both. Later customer replies to the
duplicate already redirect to the target (tickets.receive_customer_reply).

Split creates a new ticket from one reply or comment of a source ticket, inheriting its
requester and routing, and links it back via ticket_split_from_id.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDAttachment, HDCommunication, HDTicket, HDTicketComment, get_db,
)
from ...routers.auth_router import require_auth
from . import tickets
from .audit import hd_audit
from .common import require_edit, tenant_id

router = APIRouter(prefix="/helpdesk/tickets", tags=["Help Desk (native)"])


def _get(db: Session, tid: int, name: str, missing: str = "This ticket no longer exists.") -> HDTicket:
    t = tickets._get_ticket(db, tid, name)
    if not t:
        raise HTTPException(status_code=404, detail=missing)
    return t


def merge_ticket(db: Session, tid: int, name: str, target_name: str, actor: Optional[str]) -> dict:
    dup = _get(db, tid, name)  # both tenant-scoped
    target = _get(db, tid, target_name, f"There is no ticket #{target_name[:20]}. Check the number and try again.")
    if dup.id == target.id:
        raise HTTPException(status_code=400, detail="A ticket can't be merged into itself.")
    if dup.is_merged:
        raise HTTPException(status_code=400, detail=f"#{dup.id} is already merged into #{dup.merged_with_id}.")
    if target.is_merged:
        raise HTTPException(status_code=400, detail=f"#{target.id} is itself merged into #{target.merged_with_id}; merge into that ticket.")

    replies = db.query(HDCommunication).filter(
        HDCommunication.tenant_id == tid, HDCommunication.reference_ticket_id == dup.id).all()
    notes = db.query(HDTicketComment).filter(
        HDTicketComment.tenant_id == tid, HDTicketComment.reference_ticket_id == dup.id).all()
    files = db.query(HDAttachment).filter(
        HDAttachment.tenant_id == tid, HDAttachment.ticket_id == dup.id).all()
    db.add_all(HDCommunication(tenant_id=tid, reference_ticket_id=target.id, sent_or_received=c.sent_or_received,
                               sender=c.sender, content=c.content, communication_date=c.communication_date)
               for c in replies)
    db.add_all(HDTicketComment(tenant_id=tid, reference_ticket_id=target.id, content=n.content,
                               commented_by=n.commented_by) for n in notes)
    db.add_all(HDAttachment(tenant_id=tid, ticket_id=target.id, filename=a.filename, content_type=a.content_type,
                            size_bytes=a.size_bytes, storage_key=a.storage_key, uploaded_by=a.uploaded_by)
               for a in files)

    old_category = dup.status_category
    dup.is_merged, dup.merged_with_id = True, target.id
    dup.resolution_code, dup.resolution_details = "Duplicate", f"Merged into #{target.id}"
    closed = tickets._status_by_label(db, tid, tickets.CLOSED_LABEL) or tickets._resolved_status(db, tid, dup.process)
    if closed and dup.status_id != closed.id:
        tickets._apply_status_change(db, tid, dup, closed)
    tickets._activity(db, tid, dup, f"merged into #{target.id}")
    tickets._activity(db, tid, target, f"merged #{dup.id} into this ticket")
    copied = {"replies": len(replies), "notes": len(notes), "attachments": len(files)}
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.merge", entity="ticket",
             entity_id=dup.id, after={"merged_into": target.id, **copied})
    db.commit()  # the audit row rides this commit (hd_audit only flushes)
    tickets._emit_status(db, tid, dup, old_category)
    tickets._watchers(db, tid, dup, f"merged into #{target.id}", actor)
    return {"ok": True, "name": str(target.id), **copied}


def split_ticket(db: Session, tid: int, name: str, kind: str, item_id: int, subject: str,
                 actor: Optional[str]) -> dict:
    src = _get(db, tid, name)
    if kind == "reply":
        item = db.query(HDCommunication).filter(
            HDCommunication.tenant_id == tid, HDCommunication.reference_ticket_id == src.id,
            HDCommunication.id == item_id).first()
    else:
        item = db.query(HDTicketComment).filter(
            HDTicketComment.tenant_id == tid, HDTicketComment.reference_ticket_id == src.id,
            HDTicketComment.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="That message isn't on this ticket.")
    res = tickets.create_ticket(db, tid, {
        "subject": subject.strip(), "description": item.content, "raised_by": src.raised_by,
        "process": src.process, "priority_id": src.priority_id, "ticket_type_id": src.ticket_type_id,
        "agent_group_id": src.agent_group_id, "department_id": src.department_id,
        "customer_id": src.customer_id, "contact": src.contact,
    }, raised_by=actor)
    new = tickets._get_ticket(db, tid, res["name"])
    new.ticket_split_from_id = src.id
    tickets._activity(db, tid, new, f"split from #{src.id}")
    tickets._activity(db, tid, src, f"split a {kind} into #{new.id}")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.split", entity="ticket",
             entity_id=src.id, after={"new_ticket_id": new.id, "kind": kind, "item_id": item_id})
    db.commit()
    return {"ok": True, "name": str(new.id)}


def links_block(db: Session, tid: int, t: HDTicket) -> dict:
    """Merge/split links for the detail page (ids only)."""
    def ids(col, val):
        return [i for (i,) in db.query(HDTicket.id).filter(HDTicket.tenant_id == tid, col == val).all()]
    return {"merged_into": t.merged_with_id if t.is_merged else None,
            "merged_from": ids(HDTicket.merged_with_id, t.id),
            "split_from": t.ticket_split_from_id,
            "split_into": ids(HDTicket.ticket_split_from_id, t.id)}


class MergeBody(BaseModel):
    target: str = Field(..., max_length=20)


class SplitBody(BaseModel):
    kind: Literal["reply", "comment"]
    id: int
    subject: str = Field(..., min_length=1, max_length=255)


@router.post("/{name}/merge")
def merge_route(name: str, body: MergeBody, db: Session = Depends(get_db),
                user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    return merge_ticket(db, tenant_id(db), name, body.target.lstrip("#"), user.email)


@router.post("/{name}/split")
def split_route(name: str, body: SplitBody, db: Session = Depends(get_db),
                user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    return split_ticket(db, tenant_id(db), name, body.kind, body.id, body.subject, user.email)
