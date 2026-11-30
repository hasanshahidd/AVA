"""Parent / child tickets on any process (round 3, ui-polish).

Any ticket can be the child of one other ticket (grc_hd_ticket_parent, one row per
child). An agent links existing tickets as children, creates a new child from the
parent (it inherits the parent's requester, process, priority, team, department,
customer and location), or sets / clears a ticket's parent from the child side.
Loops are refused: a ticket can't be its own parent, nor the parent of one of its
ancestors. The parent can choose to resolve its open children when it is resolved
(grc_hd_ticket_family_option); tickets.resolve calls ``after_resolve``, and each
child goes through tickets.resolve, so a child its workflow refuses is reported in
the audit, never forced.

This is separate from the major-incident link (HDTicket.major_parent_id), which
keeps its own broadcast and cascade.

    POST   /helpdesk/tickets/{name}/children           {ticket_ids}  link existing tickets
    POST   /helpdesk/tickets/{name}/children/new       {subject, description?, process?}
    DELETE /helpdesk/tickets/{name}/children/{child}
    PUT    /helpdesk/tickets/{name}/parent             {parent_id | null}
    PUT    /helpdesk/tickets/{name}/children/options   {resolve_children}
"""
from __future__ import annotations

import logging
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import HDTicket, HDTicketFamilyOption, HDTicketParentLink, get_db
from . import tickets
from .audit import hd_audit
from .common import current_user_email, require_edit, tenant_id
from .html_sanitize import RICH_MAX, is_html
from .relations import _ref, add_linked_by

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/helpdesk/tickets", tags=["Help Desk parent/child tickets"])

MAX_DEPTH = 1000  # a loop-free chain is never longer than the tenant's ticket count; this caps a corrupt one


def _ticket(db: Session, tid: int, name: str) -> HDTicket:
    t = tickets._get_ticket(db, tid, name)
    if t is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return t


def _link_of(db: Session, tid: int, child_id: int) -> Optional[HDTicketParentLink]:
    return (db.query(HDTicketParentLink)
            .filter(HDTicketParentLink.tenant_id == tid, HDTicketParentLink.child_id == child_id).first())


def _children(db: Session, tid: int, parent_id: int) -> List[HDTicket]:
    return (db.query(HDTicket)
            .join(HDTicketParentLink, HDTicketParentLink.child_id == HDTicket.id)
            .filter(HDTicketParentLink.tenant_id == tid, HDTicketParentLink.parent_id == parent_id,
                    HDTicket.tenant_id == tid)
            .order_by(HDTicket.id).all())


def is_ancestor(db: Session, tid: int, ticket_id: int, of_id: int) -> bool:
    """True when ``ticket_id`` is ``of_id`` or sits above it in its parent chain."""
    cur, seen = of_id, set()
    while cur is not None and cur not in seen and len(seen) < MAX_DEPTH:
        if cur == ticket_id:
            return True
        seen.add(cur)
        link = _link_of(db, tid, cur)
        cur = link.parent_id if link else None
    return False


def _why_not(db: Session, tid: int, parent: HDTicket, c: Optional[HDTicket]) -> Optional[str]:
    if c is None:
        return "not found"
    if c.id == parent.id:
        return "a ticket can't be its own child"
    link = _link_of(db, tid, c.id)
    if link and link.parent_id == parent.id:
        return None  # already linked here: a no-op
    if link:
        return f"already a child of #{link.parent_id}; remove it there first"
    if is_ancestor(db, tid, c.id, parent.id):
        return f"#{c.id} is above #{parent.id} in its parent chain, so linking it would make a loop"
    return None


def link_children(db: Session, tid: int, name: str, child_ids: List[int], actor: Optional[str]) -> dict:
    """Link tickets as children of ``name``. Each bad id is reported, not fatal."""
    parent = _ticket(db, tid, name)
    linked, skipped = [], []
    for cid in dict.fromkeys(child_ids):
        c = tickets._get_ticket(db, tid, str(cid))
        err = _why_not(db, tid, parent, c)
        if err:
            skipped.append({"name": str(cid), "error": err})
            continue
        if _link_of(db, tid, c.id) is None:
            db.add(HDTicketParentLink(tenant_id=tid, child_id=c.id, parent_id=parent.id, created_by=actor))
            db.flush()  # the next id's loop check sees this link
            tickets._activity(db, tid, c, f"linked as a child of #{parent.id}")
            linked.append(str(c.id))
    if linked:
        tickets._activity(db, tid, parent, f"linked child ticket(s) {', '.join('#' + n for n in linked)}")
        hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.children.link", entity="ticket",
                 entity_id=parent.id, after={"children": [int(n) for n in linked]})
    db.commit()
    return {"ok": True, "linked": linked, "skipped": skipped}


def unlink_child(db: Session, tid: int, name: str, child: str, actor: Optional[str]) -> dict:
    parent = _ticket(db, tid, name)
    c = tickets._get_ticket(db, tid, child)
    link = _link_of(db, tid, c.id) if c else None
    if link is None or link.parent_id != parent.id:
        raise HTTPException(status_code=404, detail="That ticket isn't a child of this one")
    db.delete(link)
    tickets._activity(db, tid, c, f"unlinked from parent #{parent.id}")
    tickets._activity(db, tid, parent, f"unlinked child #{c.id}")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.children.unlink", entity="ticket",
             entity_id=parent.id, before={"child": c.id}, after={})
    db.commit()
    return {"ok": True}


def set_parent(db: Session, tid: int, name: str, parent_id: Optional[int], actor: Optional[str]) -> dict:
    """From the child's side: set (no parent yet) or clear its parent."""
    child = _ticket(db, tid, name)
    link = _link_of(db, tid, child.id)
    if parent_id is None:
        if link is None:
            return {"ok": True}
        return unlink_child(db, tid, str(link.parent_id), name, actor)
    res = link_children(db, tid, str(parent_id), [child.id], actor)
    if res["skipped"]:
        raise HTTPException(status_code=400, detail=f"Can't set #{parent_id} as the parent: {res['skipped'][0]['error']}")
    return {"ok": True}


def create_child(db: Session, tid: int, name: str, subject: str, description: Optional[str],
                 process: Optional[str], actor: Optional[str]) -> dict:
    parent = _ticket(db, tid, name)
    res = tickets.create_ticket(db, tid, {
        "subject": subject.strip(), "description": description or None, "raised_by": parent.raised_by,
        "process": process or parent.process, "priority_id": parent.priority_id,
        "ticket_type_id": parent.ticket_type_id, "agent_group_id": parent.agent_group_id,
        "department_id": parent.department_id, "customer_id": parent.customer_id,
        "contact": parent.contact, "location_id": parent.location_id,
    }, raised_by=actor)
    child = tickets._get_ticket(db, tid, res["name"])
    db.add(HDTicketParentLink(tenant_id=tid, child_id=child.id, parent_id=parent.id, created_by=actor))
    tickets._activity(db, tid, child, f"created as a child of #{parent.id}")
    tickets._activity(db, tid, parent, f"created child ticket #{child.id}")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.children.create", entity="ticket",
             entity_id=parent.id, after={"child": child.id, "process": child.process})
    db.commit()
    return {"ok": True, "name": str(child.id)}


def set_option(db: Session, tid: int, name: str, resolve_children: bool, actor: Optional[str]) -> dict:
    t = _ticket(db, tid, name)
    row = (db.query(HDTicketFamilyOption)
           .filter(HDTicketFamilyOption.tenant_id == tid, HDTicketFamilyOption.ticket_id == t.id).first())
    before = bool(row and row.resolve_children)
    if row is None:
        row = HDTicketFamilyOption(tenant_id=tid, ticket_id=t.id)
        db.add(row)
    row.resolve_children, row.updated_by = resolve_children, actor
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.children.option", entity="ticket",
             entity_id=t.id, before={"resolve_children": before}, after={"resolve_children": resolve_children})
    db.commit()
    return {"ok": True, "resolve_children": resolve_children}


def _resolves_children(db: Session, tid: int, ticket_id: int) -> bool:
    return bool(db.query(HDTicketFamilyOption.resolve_children)
                .filter(HDTicketFamilyOption.tenant_id == tid, HDTicketFamilyOption.ticket_id == ticket_id).scalar())


def after_resolve(db: Session, tid: int, parent: HDTicket, notify_requester: bool, actor: Optional[str]) -> None:
    """Called by tickets.resolve once the parent's resolve is committed. When the parent
    asked for it, resolve each open child with the parent's code. Never raises: the
    parent stays resolved whatever happens to a child."""
    try:
        if not _resolves_children(db, tid, parent.id):
            return
        kids = [c for c in _children(db, tid, parent.id) if c.status_category != tickets.RESOLVED]
        if not kids:
            return
        details = parent.resolution_details or ""
        notes = (f"<p>Resolved with parent ticket #{parent.id}.</p>"
                 + (details if is_html(details) else f"<p>{tickets._html_escape(details)}</p>" if details else ""))
        done, refused = [], []
        for c in kids:
            r = tickets.resolve(db, tid, str(c.id), parent.resolution_code, notes,
                                notify_requester=notify_requester, actor_email=actor)
            (done if r.get("ok") else refused).append(c.id)
        hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.children.resolve", entity="ticket",
                 entity_id=parent.id, after={"resolved": done, "refused": refused})
        db.commit()
    except Exception:  # noqa: BLE001 — the parent's resolve already succeeded
        db.rollback()
        logger.warning("helpdesk: resolving the children of #%s failed", parent.id, exc_info=True)


def block(db: Session, tid: int, t: HDTicket) -> dict:
    """Ticket-detail block: this ticket's parent, its children and the cascade choice."""
    link = _link_of(db, tid, t.id)
    parent = tickets._get_ticket(db, tid, str(link.parent_id)) if link else None
    parent_ref = _ref(parent) if parent else None
    kids = _children(db, tid, t.id)
    children = [{**_ref(c), "resolved": c.status_category == tickets.RESOLVED} for c in kids]
    # r14 G2: who linked each one (the parent link row stamps it)
    links = {k.child_id: k for k in db.query(HDTicketParentLink).filter(
        HDTicketParentLink.tenant_id == tid, HDTicketParentLink.child_id.in_([c.id for c in kids]))} if kids else {}
    add_linked_by(db, ([(parent_ref, link.created_by, link.created_at)] if parent_ref else [])
                  + [(r, links[c.id].created_by, links[c.id].created_at) for r, c in zip(children, kids) if c.id in links])
    return {"parent": parent_ref, "children": children, "resolve_children": _resolves_children(db, tid, t.id)}


# ─── HTTP ─────────────────────────────────────────────────────────────────────
class ChildrenBody(BaseModel):
    ticket_ids: List[int] = Field(..., min_length=1, max_length=200)


class NewChildBody(BaseModel):
    subject: str = Field(..., min_length=1, max_length=300)
    description: Optional[str] = Field(None, max_length=RICH_MAX)  # editor HTML; create_ticket sanitizes it
    process: Optional[Literal["incident", "service_request", "problem", "change"]] = None


class ParentBody(BaseModel):
    parent_id: Optional[int] = None


class OptionBody(BaseModel):
    resolve_children: bool


@router.post("/{name}/children", dependencies=[Depends(require_edit)])
def http_link(name: str, body: ChildrenBody, db: Session = Depends(get_db),
              actor: str = Depends(current_user_email)):
    return link_children(db, tenant_id(db), name, body.ticket_ids, actor)


@router.post("/{name}/children/new", dependencies=[Depends(require_edit)])
def http_new_child(name: str, body: NewChildBody, db: Session = Depends(get_db),
                   actor: str = Depends(current_user_email)):
    if not body.subject.strip():
        raise HTTPException(status_code=400, detail="A subject is required")
    return create_child(db, tenant_id(db), name, body.subject, body.description, body.process, actor)


@router.put("/{name}/children/options", dependencies=[Depends(require_edit)])
def http_option(name: str, body: OptionBody, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email)):
    return set_option(db, tenant_id(db), name, body.resolve_children, actor)


@router.delete("/{name}/children/{child}", dependencies=[Depends(require_edit)])
def http_unlink(name: str, child: str, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email)):
    return unlink_child(db, tenant_id(db), name, child, actor)


@router.put("/{name}/parent", dependencies=[Depends(require_edit)])
def http_parent(name: str, body: ParentBody, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email)):
    return set_parent(db, tenant_id(db), name, body.parent_id, actor)
