"""KB article from a resolved ticket (night-a).

POST /helpdesk/tickets/{name}/kb-draft turns a resolved ticket's subject, symptom /
description and resolution notes into a DRAFT knowledge-base article, links it to
the ticket (ticket_kb), and returns the article id so the UI can open it in the
existing KB editor. It is a ticket action (helpdesk:tickets:edit), so any agent can
capture what they learned; the status is forced to Draft, and publishing stays with
KB authors through the normal article editor (PUT /articles needs helpdesk:kb:author).

ai-kb: with the tenant's AI connected, the AI writes the draft (title, symptoms, cause,
step-by-step resolution, a real KB category, tags) from the masked ticket thread
(kb_ai.write_article); without it, or if the AI fails, the template below is used.
The resolve-time capture (kb_capture) calls this with ``require_ai`` so it never
stores a template draft nobody asked for.
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from ...models import GRCUser, HDArticle, HDTicketKBLink, get_db
from ...routers.auth_router import require_auth
from . import kb_ai, ticket_kb, tickets
from .audit import hd_audit
from .common import require_edit, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

_TAG = re.compile(r"<[^>]+>")


def _plain(text: Optional[str]) -> str:
    """Email/HTML bodies -> readable text for the Markdown article (tags dropped)."""
    return re.sub(r"[ \t]+", " ", _TAG.sub(" ", text or "")).strip()


def draft_content(ticket) -> str:
    """The pre-filled Markdown body: Symptom, Resolution, and where it came from."""
    symptom = _plain(ticket.symptom) or _plain(ticket.description) or "_Describe what the user sees._"
    code = f" ({ticket.resolution_code})" if ticket.resolution_code else ""
    resolution = _plain(ticket.resolution_details) or "_Describe the fix step by step._"
    parts = [f"## Symptom\n\n{symptom}"]
    if _plain(ticket.root_cause):
        parts.append(f"## Cause\n\n{_plain(ticket.root_cause)}")
    parts.append(f"## Resolution{code}\n\n{resolution}")
    parts.append(f"---\n\n{_marker(ticket)}")
    return "\n\n".join(parts)


def _marker(ticket) -> str:
    return f"_Drafted from ticket #{ticket.id}._"


def create_draft(db: Session, tid: int, name: str, actor_email: Optional[str] = None, *,
                 author: Optional[str] = None, require_ai: bool = False) -> dict:
    """Raises kb_ai.AIError only with ``require_ai`` (AI off or failed)."""
    ticket = tickets._get_ticket(db, tid, name)
    if not ticket:
        raise HTTPException(status_code=404, detail="ticket not found")
    if ticket.status_category != tickets.RESOLVED:
        raise HTTPException(status_code=400, detail="Resolve the ticket first, then turn it into an article.")
    existing = (db.query(HDArticle.id)  # a second click opens the draft already made, never a duplicate
                .join(HDTicketKBLink, HDTicketKBLink.article_id == HDArticle.id)
                .filter(HDTicketKBLink.tenant_id == tid, HDTicketKBLink.ticket_id == ticket.id,
                        HDArticle.tenant_id == tid,
                        or_(HDArticle.status == "Draft",  # rd-rca-kb: or the agents-only capture awaiting portal
                            and_(HDArticle.status == "Published", HDArticle.visibility == "internal")),
                        HDArticle.content.contains(_marker(ticket)))
                .order_by(HDArticle.id).first())
    if existing:
        return {"ok": True, "article": str(existing[0]), "existing": True}
    try:
        made = kb_ai.write_article(db, tid, ticket)  # None when AI is off
    except kb_ai.AIError:
        if require_ai:
            raise
        made = None  # the agent asked for a draft: the template still gives them one
    if made is None and require_ai:
        raise kb_ai.AIError(kb_ai.OFF_NOTE)
    if made:
        article = HDArticle(tenant_id=tid, title=made["title"], category_id=made["category_id"], status="Draft",
                            content=f"{made['body']}\n\n---\n\n{_marker(ticket)}", author=author or actor_email)
    else:
        with kb_ai._bound(db):  # the template copies the ticket text: strip the requester's details too
            content = kb_ai.Masker(db, tid, ticket).text(draft_content(ticket))
        article = HDArticle(tenant_id=tid, title=(ticket.subject or f"Ticket #{ticket.id}")[:255],
                            status="Draft", content=content, author=author or actor_email)
    db.add(article)
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor_email, action="kb.article.draft_from_ticket",
             entity="ticket", entity_id=ticket.id, after={"article_id": article.id, "ai": bool(made)})
    db.commit()  # persist the audit row
    ticket_kb.add_link(db, tid, str(ticket.id), article.id, actor_email)  # commits + audits itself
    return {"ok": True, "article": str(article.id), "ai": bool(made), "tags": made["tags"] if made else []}


@router.post("/tickets/{name}/kb-draft")
def post_kb_draft(name: str, db: Session = Depends(get_db),
                  user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    return create_draft(db, tenant_id(db), name, user.email)
