"""Major incident (wave-b): declare an incident major, link related incidents as
its children, broadcast updates (timeline entry on the major, optional public
reply to every child, bell to the children's agents) and cascade its resolution.

Reuses the ticket core: bulk_reply for the child fan-out (commit, THEN email per
child), resolve() per child for the cascade, _emit for outbound events.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from ...models import HDTicket, HDTicketComment, get_db
from . import notify, tickets
from .audit import hd_audit
from .html_sanitize import RICH_MAX, clean_rich, html_to_text, is_html  # rte
from .common import current_user_email, iso, require_edit, require_processes_manage, tenant_id

router = APIRouter(prefix="/helpdesk/tickets", tags=["Help Desk major incident (native)"])


def _norm(e: Optional[str]) -> str:
    return (e or "").strip().lower()


def _major(db: Session, tid: int, name: str) -> HDTicket:
    t = tickets._get_ticket(db, tid, name)
    if t is None:
        raise HTTPException(status_code=404, detail="not found")
    if not t.is_major:
        raise HTTPException(status_code=400, detail="this ticket is not a major incident")
    return t


def _children(db: Session, tid: int, major: HDTicket) -> List[HDTicket]:
    return (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.major_parent_id == major.id)
            .order_by(HDTicket.id).all())


def declare(db: Session, tid: int, name: str, actor: Optional[str],
            comms_owner: Optional[str] = None, bridge_url: Optional[str] = None) -> dict:
    """Declare an incident major (re-declaring just updates comms owner / bridge)."""
    t = tickets._get_ticket(db, tid, name)
    if t is None:
        raise HTTPException(status_code=404, detail="not found")
    if (t.process or "incident") != "incident":
        raise HTTPException(status_code=400, detail="only an incident can be declared a major incident")
    if t.major_parent_id:
        raise HTTPException(status_code=400, detail=f"this incident is already part of major incident #{t.major_parent_id}")
    first = not t.is_major
    if first and t.status_category == tickets.RESOLVED:
        raise HTTPException(status_code=400, detail="This ticket is already resolved, closed or cancelled, so it "
                                                    "can't be declared a major incident. Reopen it first.")
    if first:
        t.is_major, t.major_declared_by, t.major_declared_at = True, actor, datetime.utcnow()
        tickets._activity(db, tid, t, "declared a major incident")
    t.major_comms_owner = (comms_owner or "").strip().lower() or None
    t.major_bridge_url = (bridge_url or "").strip() or None
    hd_audit(db, tenant_id=tid, actor_email=actor, action="major_incident.declare" if first else "major_incident.edit",
             entity="ticket", entity_id=t.id,
             after={"is_major": True, "comms_owner": t.major_comms_owner, "has_bridge": bool(t.major_bridge_url)})
    db.commit()
    if first:
        tickets._emit("major_incident_declared", db, tid, t)
    return {"ok": True}


def link_children(db: Session, tid: int, name: str, child_ids: List[int], actor: Optional[str]) -> dict:
    """Link incidents as children of the major. Each bad id is reported, not fatal."""
    major = _major(db, tid, name)
    linked, skipped = [], []
    for cid in dict.fromkeys(child_ids):
        c = tickets._get_ticket(db, tid, str(cid))
        err = ("not found" if c is None
               else "is the major itself" if c.id == major.id
               else "not an incident" if (c.process or "incident") != "incident"
               else "is itself a major incident" if c.is_major
               else f"already part of major incident #{c.major_parent_id}"
               if c.major_parent_id and c.major_parent_id != major.id else None)
        if err:
            skipped.append({"name": str(cid), "error": err})
            continue
        if c.major_parent_id != major.id:
            c.major_parent_id = major.id
            tickets._activity(db, tid, c, f"linked to major incident #{major.id}")
        linked.append(str(c.id))
    if linked:
        tickets._activity(db, tid, major, f"linked {len(linked)} incident(s)")
        hd_audit(db, tenant_id=tid, actor_email=actor, action="major_incident.link", entity="ticket",
                 entity_id=major.id, after={"children": linked})
    db.commit()
    if linked:
        tickets._emit("major_incident_child_linked", db, tid, major)
    return {"ok": True, "linked": linked, "skipped": skipped}


def unlink_child(db: Session, tid: int, name: str, child: str, actor: Optional[str]) -> dict:
    major = _major(db, tid, name)
    c = tickets._get_ticket(db, tid, child)
    if c is None or c.major_parent_id != major.id:
        raise HTTPException(status_code=404, detail="not a linked child of this major incident")
    c.major_parent_id = None
    tickets._activity(db, tid, c, f"unlinked from major incident #{major.id}")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="major_incident.unlink", entity="ticket",
             entity_id=major.id, after={"child": c.id})
    db.commit()
    return {"ok": True}


def post_update(db: Session, tid: int, name: str, message: str, actor: Optional[str],
                notify_children: bool = True) -> dict:
    """The major's owner posts an update: a timeline entry on the major, optionally a
    public reply on every child (requesters emailed by bulk_reply AFTER its commit),
    and a bell for every child's agent."""
    major = _major(db, tid, name)
    message = (message or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="the update message is required")
    owners = {_norm(major.assigned_agent), _norm(major.major_declared_by), _norm(major.major_comms_owner)} - {""}
    if _norm(actor) not in owners:
        raise HTTPException(status_code=403,
                            detail="Only the major incident's owner, declarer or comms owner can post updates.")
    message = clean_rich(message)  # rte: the update composer sends editor HTML
    html = (f"<p><strong>Major incident #{major.id} update</strong></p>"
            + (message if is_html(message) else f"<p>{tickets._html_escape(message)}</p>"))
    db.add(HDTicketComment(tenant_id=tid, reference_ticket_id=major.id, content=html, commented_by=actor))
    tickets._activity(db, tid, major, "posted a major incident update")
    kids = _children(db, tid, major)
    fanned = 0
    if notify_children and kids:
        res = tickets.bulk_reply(db, tid, [c.id for c in kids], html, sender=actor)  # commits, then emails
        fanned = res.get("replied", 0)
    hd_audit(db, tenant_id=tid, actor_email=actor, action="major_incident.update", entity="ticket",
             entity_id=major.id, after={"children": len(kids), "replied": fanned})
    notify.notify_users(db, tid, subject=f"Major incident #{major.id} update: {major.subject}"[:200],
                        message=html_to_text(message)[:500], emails=[c.assigned_agent for c in kids], exclude=[actor],
                        kind="warning", ticket_id=major.id, event="major_incident")  # email: opt-in per agent
    db.commit()
    tickets._emit("major_incident_updated", db, tid, major)
    return {"ok": True, "children": len(kids), "replied": fanned}


def resolve_children(db: Session, tid: int, name: str, actor: Optional[str],
                     notify_requester: bool = False) -> dict:
    """Resolve every linked child with the major's resolution. Each child goes
    through tickets.resolve, so a child its workflow refuses is reported, not forced."""
    major = _major(db, tid, name)
    if major.status_category != tickets.RESOLVED or not major.resolution_code:
        raise HTTPException(status_code=400, detail="resolve the major incident with a resolution code first")
    notes = f"Resolved with major incident #{major.id}. {major.resolution_details or ''}".strip()
    results = []
    for c in _children(db, tid, major):
        r = tickets.resolve(db, tid, str(c.id), major.resolution_code, notes,
                            notify_requester=notify_requester, actor_email=actor)
        results.append({"name": str(c.id), "ok": bool(r.get("ok")), "error": r.get("error")})
    hd_audit(db, tenant_id=tid, actor_email=actor, action="major_incident.resolve_children", entity="ticket",
             entity_id=major.id, after={"resolved": [r["name"] for r in results if r["ok"]],
                                        "refused": [r["name"] for r in results if not r["ok"]]})
    db.commit()
    return {"ok": True, "results": results}


def block(db: Session, tid: int, t: HDTicket) -> Optional[dict]:
    """Ticket-detail block: a major with its children, or a child's parent, else None."""
    if t.is_major:
        return {"is_major": True, "declared_by": t.major_declared_by, "declared_at": iso(t.major_declared_at),
                "comms_owner": t.major_comms_owner, "bridge_url": t.major_bridge_url,
                "children": [{"name": str(c.id), "subject": c.subject, "agent": c.assigned_agent,
                              "status": c.status.label_agent if c.status else None,
                              "resolved": c.status_category == tickets.RESOLVED}
                             for c in _children(db, tid, t)]}
    if t.major_parent_id:
        p = tickets._get_ticket(db, tid, str(t.major_parent_id))
        return {"is_major": False, "parent": {"name": str(p.id), "subject": p.subject}} if p else None
    return None


# ─── HTTP ─────────────────────────────────────────────────────────────────────
# Gate: tickets:edit (it writes tickets) + processes:manage (declaring/running a
# major incident is an incident-management process action, the same pair the
# one-click convert uses), so a plain agent can't declare one.
_GATES = [Depends(require_edit), Depends(require_processes_manage)]


class DeclareBody(BaseModel):
    comms_owner: Optional[str] = Field(None, max_length=255)
    bridge_url: Optional[str] = Field(None, max_length=500)

    @field_validator("bridge_url")
    @classmethod
    def _http_only(cls, v):  # rendered as a link: no javascript:/data: URLs
        if v and v.strip() and not v.strip().lower().startswith(("https://", "http://")):
            raise ValueError("the bridge link must start with https:// or http://")
        return v


class ChildrenBody(BaseModel):
    ticket_ids: List[int] = Field(..., min_length=1, max_length=200)


class UpdateBody(BaseModel):
    message: str = Field(..., min_length=1, max_length=RICH_MAX)  # rte: editor HTML
    notify_children: bool = True


class CascadeBody(BaseModel):
    notify_requester: bool = False


@router.post("/{name}/major/declare", dependencies=_GATES)
def http_declare(name: str, body: DeclareBody, db: Session = Depends(get_db),
                 actor: str = Depends(current_user_email)):
    return declare(db, tenant_id(db), name, actor, body.comms_owner, body.bridge_url)


@router.post("/{name}/major/children", dependencies=_GATES)
def http_link(name: str, body: ChildrenBody, db: Session = Depends(get_db),
              actor: str = Depends(current_user_email)):
    return link_children(db, tenant_id(db), name, body.ticket_ids, actor)


@router.delete("/{name}/major/children/{child}", dependencies=_GATES)
def http_unlink(name: str, child: str, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email)):
    return unlink_child(db, tenant_id(db), name, child, actor)


@router.post("/{name}/major/update", dependencies=_GATES)
def http_update(name: str, body: UpdateBody, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email)):
    return post_update(db, tenant_id(db), name, body.message, actor, body.notify_children)


@router.post("/{name}/major/resolve-children", dependencies=_GATES)
def http_resolve_children(name: str, body: CascadeBody, db: Session = Depends(get_db),
                          actor: str = Depends(current_user_email)):
    return resolve_children(db, tenant_id(db), name, actor, body.notify_requester)
