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


def rca_content(ticket, report: dict, approved_cause: Optional[str]) -> Optional[str]:
    """r13 (#27): the article from an APPROVED RCA, in its own words (no AI rewrite): Symptom, Root cause,
    Workaround, Fix steps (numbered, with commands), Verification. None when the RCA holds no cause or fix."""
    report = report if isinstance(report, dict) else {}
    cause = _plain(approved_cause) or _plain((report.get("probable_cause") or {}).get("statement"))
    steps = [x for x in report.get("fix_steps") or [] if isinstance(x, dict) and _plain(x.get("action"))]
    fix = [x for x in steps if x.get("kind") != "verification"]
    check = [x for x in steps if x.get("kind") == "verification"]
    if not cause and not fix:
        return None

    def line(i: int, x: dict) -> str:
        cmd = _plain(x.get("command"))
        return f"{i}. {_plain(x.get('action'))}" + (f" `{cmd}`" if cmd else "")
    symptom = _plain(ticket.symptom) or _plain(ticket.description) or _plain(ticket.subject) or "Not recorded."
    parts = [f"## Symptom\n\n{symptom}", f"## Root cause\n\n{cause or 'Not determined.'}"]
    if _plain(ticket.workaround):
        parts.append(f"## Workaround\n\n{_plain(ticket.workaround)}")
    parts.append("## Fix steps\n\n" + ("\n".join(line(i, x) for i, x in enumerate(fix, 1)) or "_See the resolution notes._"))
    parts.append("## Verification\n\n" + ("\n".join(line(i, x) for i, x in enumerate(check, 1))
                                          or "Confirm the symptom above no longer occurs."))
    return "\n\n".join(parts)


def approved_rca_content(db: Session, tid: int, ticket) -> Optional[str]:
    """The approved RCA's article body for this ticket, or None (no RCA, not approved, unreadable)."""
    try:
        from .rca import service
        from .rca.rca import analysis as rca_analysis
        with service.bound(db):
            a = rca_analysis.latest_analysis(tid, ticket.id)
            if a is None or not a.approved_by:
                return None
            return rca_content(ticket, a.report, a.approved_root_cause)
    except Exception:  # noqa: BLE001 — the RCA store is optional; capture falls back to the AI draft
        return None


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
    rca_body = approved_rca_content(db, tid, ticket)
    try:
        # r13 (#27): an approved RCA is the article (its sections, its words); the AI only drafts without one
        made = ({"title": (ticket.subject or f"Ticket #{ticket.id}")[:255], "body": rca_body, "category_id": None,
                 "tags": []} if rca_body else kb_ai.write_article(db, tid, ticket))  # None when AI is off
    except kb_ai.AIError:
        if require_ai:
            raise
        made = None  # the agent asked for a draft: the template still gives them one
    if made is None and require_ai:
        raise kb_ai.AIError(kb_ai.OFF_NOTE)
    if made:
        body = made["body"]
        if rca_body:  # the RCA text copies the ticket: strip the requester's details like the template does
            with kb_ai._bound(db):
                body = kb_ai.Masker(db, tid, ticket).text(body)
        article = HDArticle(tenant_id=tid, title=made["title"], category_id=made["category_id"], status="Draft",
                            content=f"{body}\n\n---\n\n{_marker(ticket)}", author=author or actor_email)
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
