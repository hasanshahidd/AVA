"""Known errors on the requester portal (r18, Halo #24): "publish workarounds and known errors to users".

A Problem marked Known error that has a workaround can be published to the portal as a "Known issue". The rule
is the portal articles' one (kb_visibility): one KB author's approval (``helpdesk:kb:author``) puts it there.
The portal shows an issue while it is still published, still a known error and the problem is neither resolved,
closed nor cancelled; it drops off by itself when the problem ends.

Only the problem's own requester-safe fields leave: its subject (title), affected business service, workaround
(sanitized rich text) and last-updated time. Never the root cause, symptom, description, notes, people or links.

  * GET  /helpdesk/problems/{pid}/known-issue            the publish state for the problem form (processes:view)
  * POST /helpdesk/problems/{pid}/known-issue/publish    KB author approval
  * POST /helpdesk/problems/{pid}/known-issue/unpublish  KB author
  * GET  /helpdesk/portal/known-issues                   the active ones (requesters)
  * POST /helpdesk/portal/known-issues/match {text}       the ones matching what a requester is reporting
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import GRCUser, HDBusinessService, HDTicket, get_db
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .common import iso, require_kb_author, require_processes_view, require_requester, tenant_id
from .html_sanitize import clean_rich, html_to_text
from .kb_suggest import portal_relevant

router = APIRouter(prefix="/helpdesk", tags=["Help Desk known issues (native)"])

RESOLVED = "Resolved"  # tickets.RESOLVED: Resolved and Closed statuses share it
MATCH_LIMIT = 2
FEED_LIMIT = 50


def _problem(db: Session, tid, pid: int) -> HDTicket:
    t = db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id == pid, HDTicket.process == "problem").first()
    if t is None:
        raise HTTPException(status_code=404, detail="not found")
    return t


def _ended(t: HDTicket) -> bool:
    return t.status_category == RESOLVED or t.cancelled_on is not None


def blocker(t: HDTicket) -> Optional[str]:
    """Why this problem can't be on the portal now, or None."""
    if not t.known_error:
        return "Mark the problem as a known error first."
    if not html_to_text(t.workaround).strip():
        return "Add a workaround first: it is what requesters read."
    if _ended(t):
        return "The problem is resolved or closed."
    return None


def _active(db: Session, tid) -> list:
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.process == "problem", HDTicket.known_error.is_(True),
                    HDTicket.known_issue_published_at.isnot(None), HDTicket.cancelled_on.is_(None),
                    or_(HDTicket.status_category.is_(None), HDTicket.status_category != RESOLVED))
            .order_by(HDTicket.updated_at.desc()).limit(FEED_LIMIT).all())
    return [t for t in rows if blocker(t) is None]


def _portal_row(t: HDTicket, services: dict) -> dict:
    """The requester-safe fields only (see the module note)."""
    return {"id": t.id, "title": t.subject, "service": services.get(t.business_service_id),
            "workaround": clean_rich(t.workaround) or "", "updated": iso(t.updated_at)}


def portal_feed(db: Session, tid) -> list:
    rows = _active(db, tid)
    ids = {t.business_service_id for t in rows if t.business_service_id}
    services = {s.id: s.name for s in db.query(HDBusinessService).filter(HDBusinessService.tenant_id == tid,
                                                                         HDBusinessService.id.in_(ids))} if ids else {}
    return [_portal_row(t, services) for t in rows]


def match(db: Session, tid, text: str) -> list:
    """Active known issues that share words with the report (the KB "while you type" floor, kb_suggest)."""
    if len(text.strip()) < 4:
        return []
    feed = portal_feed(db, tid)
    hits = [i for i in feed if portal_relevant(i["title"] or "", text, i["service"] or "")]
    return hits[:MATCH_LIMIT]


def state(t: HDTicket) -> dict:
    why = blocker(t)
    return {"published": t.known_issue_published_at is not None, "published_by": t.known_issue_published_by,
            "published_at": iso(t.known_issue_published_at), "on_portal": t.known_issue_published_at is not None and why is None,
            "blocker": why}


# ─── routes ─────────────────────────────────────────────────────────────────
@router.get("/problems/{pid}/known-issue")
def r_state(pid: int, db: Session = Depends(get_db), _: bool = Depends(require_processes_view)):
    return state(_problem(db, tenant_id(db), pid))


@router.post("/problems/{pid}/known-issue/publish")
def r_publish(pid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
              _: bool = Depends(require_kb_author)):
    tid = tenant_id(db)
    t = _problem(db, tid, pid)
    why = blocker(t)
    if why:
        raise HTTPException(status_code=400, detail=why)
    t.known_issue_published_at, t.known_issue_published_by = datetime.utcnow(), user.email
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="problem.known_issue.publish", entity="problem",
             entity_id=pid, after={"on_portal": True})
    db.commit()
    return state(t)


@router.post("/problems/{pid}/known-issue/unpublish")
def r_unpublish(pid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                _: bool = Depends(require_kb_author)):
    tid = tenant_id(db)
    t = _problem(db, tid, pid)
    t.known_issue_published_at, t.known_issue_published_by = None, None
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="problem.known_issue.unpublish", entity="problem",
             entity_id=pid, after={"on_portal": False})
    db.commit()
    return state(t)


@router.get("/portal/known-issues")
def r_portal_feed(db: Session = Depends(get_db), _: bool = Depends(require_requester)):
    return {"issues": portal_feed(db, tenant_id(db))}


class MatchBody(BaseModel):
    text: str = Field(..., max_length=4000)


@router.post("/portal/known-issues/match")
def r_portal_match(body: MatchBody, db: Session = Depends(get_db), _: bool = Depends(require_requester)):
    return {"issues": match(db, tenant_id(db), body.text)}
