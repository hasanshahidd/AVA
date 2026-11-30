"""AI-ranked KB suggestions (ai-kb), with the keyword search as the fallback.

  * POST /helpdesk/portal/kb/suggest  {text}  the requester portal's "while you type"
    deflection (requests:view_own). Published, public articles only (rd-rca-kb: agents-only ones never).
  * the agent ticket page's Knowledge card: ``for_ticket`` (served by ticket_kb's
    GET /tickets/{name}/kb-suggestions).
  * GET /helpdesk/ai/kb-status  whether the tenant's AI is connected, for the muted
    "AI suggestions are off" line.

``kb_ai.rank`` returns None when AI is off, failed or the caller is over its per-minute
budget; the answer then comes from the keyword search and says ``ai: false``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, get_db
from ...routers.auth_router import require_auth
from . import ai_relevance, kb_ai, ticket_kb
from .common import _require_any, require_requester, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk KB suggestions (native)"])
PORTAL_LIMIT = 3


def for_ticket(db: Session, tid, ticket, limit: int = 5) -> dict:
    """The ticket's suggestions, AI-ranked on its subject + symptom/description, linked ones left out."""
    text = " ".join(kb_ai.plain(x) for x in (ticket.subject, ticket.symptom, ticket.description) if x)[:2000]
    ranked = kb_ai.rank(db, tid, text, exclude=ticket_kb._linked_ids(db, tid, ticket.id), limit=limit,
                        include_internal=True)  # rd-rca-kb: agents see agents-only articles too
    if ranked is None:
        return {"suggestions": ticket_kb.suggest(db, tid, ticket, limit), "ai": False}
    # rd-flows: the relevance floor. The ranker always fills its top N, so a generic how-to ("Raise a ticket from a
    # vulnerability") rode along on unrelated tickets; an article must share a word (3+ letters, not a stopword) with the ticket.
    ranked = [a for a in ranked if ai_relevance.overlap(f"{a.get('title') or ''} {a.get('category') or ''}", text) > 0]
    return {"suggestions": ranked, "ai": True}


def for_text(db: Session, tid, text: str, user_key: str, limit: int = PORTAL_LIMIT) -> dict:
    ranked = kb_ai.rank(db, tid, text, limit=limit) if kb_ai.allow(user_key) else None
    if ranked is None:
        return {"articles": kb_ai.keyword(db, tid, text, limit=limit), "ai": False}
    return {"articles": ranked, "ai": True}


class SuggestBody(BaseModel):
    text: str = Field(..., max_length=4000)


@router.post("/portal/kb/suggest")
def r_portal_suggest(body: SuggestBody, db: Session = Depends(get_db),
                     user: GRCUser = Depends(require_auth), _: bool = Depends(require_requester)):
    tid = tenant_id(db)
    return for_text(db, tid, body.text, f"{tid}:{user.id}")


@router.get("/ai/kb-status")
def r_status(db: Session = Depends(get_db),
             _: bool = Depends(_require_any("helpdesk:tickets:view", "helpdesk:kb:view"))):
    return {"ai": kb_ai.ai_on(db, tenant_id(db)), "note": kb_ai.OFF_NOTE}
