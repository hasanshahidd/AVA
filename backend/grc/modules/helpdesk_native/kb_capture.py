"""Capture resolved tickets as knowledge (ai-kb).

When a ticket reaches a Resolved-category status (the Resolve dialog, the status
picker, a merge or a bulk close: every path fires ``ticket_resolved`` through
``tickets._emit``), a background worker asks the tenant's AI to turn the masked
ticket thread into a KB article draft (``kb_draft.create_draft(require_ai=True)``,
which keeps its one-draft-per-ticket rule) and links it to the ticket. Knowledge
Base → "From resolved tickets" lists the drafts; KB authors edit, publish or
discard them there.

Settings (Knowledge Base → From resolved tickets → Settings, helpdesk:settings:manage):
  * mode: off | draft (the draft waits for review) | auto_publish (published straight away
    when the resolving KB author ticks "Publish" in the Resolve dialog) | publish_internal (the
    default, rd-rca-kb: published for AGENTS at once, visibility internal; it waits under To review
    until a KB author's one "Approve for portal" (``publish``) makes it public for requesters).
    A tenant that never saved the settings has no row and reads the default; a saved row is a
    person's choice and is never migrated;
  * min_agent_replies: replies + internal notes a ticket needs (default 1);
  * skip_codes: resolution codes never captured (default Duplicate, Cancelled by requester:
    merged duplicates carry "Duplicate"; spam mail never becomes a ticket, see mail_rules).
One capture row per ticket (unique), so a reopened and re-resolved ticket is not drafted twice.
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import (GRCUser, HDArticle, HDCommunication, HDKBCapture, HDKBCaptureSettings, HDTicket,
                       HDTicketComment, HDTicketKBLink, get_db)
from ...routers.auth_router import require_auth
from . import kb, kb_ai, kb_draft, tickets
from .kb_visibility import INTERNAL, PUBLIC, is_public
from .audit import hd_audit
from .html_sanitize import RICH_MAX, html_to_text  # ui-polish: the review editor stores HTML
from .common import _require_any, iso, require_kb_author, require_kb_view, require_settings_manage, tenant_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/helpdesk", tags=["Help Desk KB capture (native)"])

MODES = ("off", "draft", "auto_publish", "publish_internal")
DEFAULT_MODE = "publish_internal"  # rd-rca-kb: the bank's default
DEFAULT_SKIP = ["Duplicate", "Cancelled by requester"]
ACTOR = "system:ai-kb"
NOTES_MIN_WORDS = 4  # resolution notes this long count as one piece of agent work
MAX_ROWS = 200
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="hd-kb-capture")


# ─── settings ───────────────────────────────────────────────────────────────
def settings(db: Session, tid) -> HDKBCaptureSettings:
    """The tenant's row, or an unsaved one with the defaults (reads never write)."""
    row = db.query(HDKBCaptureSettings).filter(HDKBCaptureSettings.tenant_id == tid).first()
    return row or HDKBCaptureSettings(tenant_id=tid, mode=DEFAULT_MODE, min_agent_replies=1,
                                      skip_codes=list(DEFAULT_SKIP))


def settings_dict(db: Session, tid) -> dict:
    s = settings(db, tid)
    return {"mode": s.mode or DEFAULT_MODE, "min_agent_replies": s.min_agent_replies if s.min_agent_replies is not None else 1,
            "skip_codes": list(s.skip_codes if s.skip_codes is not None else DEFAULT_SKIP),
            "codes": list(tickets.RESOLUTION_CODES), **ai_state(db, tid),
            "updated_by": s.updated_by, "updated_at": iso(s.updated_at)}


AI_OFF_NOTE = ("No AI is connected, so resolved tickets are not written up. "
               "An admin can connect an AI provider in Administration → AI provider.")


def ai_state(db: Session, tid) -> dict:
    """Deploy 4 (B6): one answer for the capture screen. The note is there only when AI is really off."""
    on = kb_ai.ai_on(db, tid)
    return {"ai": on, "ai_note": None if on else AI_OFF_NOTE}


class SettingsBody(BaseModel):
    mode: Literal["off", "draft", "auto_publish", "publish_internal"]
    min_agent_replies: int = Field(1, ge=0, le=20)
    skip_codes: list[str] = Field(default_factory=list, max_length=20)


def save_settings(db: Session, tid, body: SettingsBody, actor: Optional[str]) -> dict:
    unknown = [c for c in body.skip_codes if c not in tickets.RESOLUTION_CODES]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown resolution code: {unknown[0]}")
    row = db.query(HDKBCaptureSettings).filter(HDKBCaptureSettings.tenant_id == tid).first()
    if row is None:
        row = HDKBCaptureSettings(tenant_id=tid)
        db.add(row)
    before = {"mode": row.mode, "min_agent_replies": row.min_agent_replies, "skip_codes": row.skip_codes}
    row.mode, row.min_agent_replies = body.mode, body.min_agent_replies
    row.skip_codes, row.updated_by = sorted(set(body.skip_codes)), actor
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="kb.capture.settings", entity="kb_capture_settings",
             entity_id=row.id, before=before,
             after={"mode": row.mode, "min_agent_replies": row.min_agent_replies, "skip_codes": row.skip_codes})
    db.commit()
    apply_mode(db, tid)
    return settings_dict(db, tid)


def apply_mode(db: Session, tid) -> int:
    """Deploy 4 (B6): in "Publish for agents now" mode, AI drafts captured earlier (under another mode) and not
    yet touched by a person follow the mode too. Idempotent (boot heal + every settings save). Returns n."""
    if (settings(db, tid).mode or DEFAULT_MODE) != "publish_internal":
        return 0
    rows = (db.query(HDKBCapture).join(HDArticle, HDArticle.id == HDKBCapture.article_id)
            .filter(HDKBCapture.tenant_id == tid, HDKBCapture.state == "drafted",
                    HDKBCapture.reviewed_by.is_(None), HDArticle.status == "Draft").all())
    for row in rows:
        publish_internal(db, tid, row)
    return sum(1 for r in rows if r.state == "published")


# ─── capture ────────────────────────────────────────────────────────────────
def _row(db: Session, tid, ticket_id) -> Optional[HDKBCapture]:
    return db.query(HDKBCapture).filter(HDKBCapture.tenant_id == tid, HDKBCapture.ticket_id == ticket_id).first()


def skip_reason(db: Session, tid, ticket: HDTicket, s: HDKBCaptureSettings) -> Optional[str]:
    """Why this ticket holds nothing worth an article, or None."""
    codes = s.skip_codes if s.skip_codes is not None else DEFAULT_SKIP
    if ticket.resolution_code and ticket.resolution_code in codes:
        return f"Resolution code “{ticket.resolution_code}” is set to be skipped"
    work = (db.query(HDCommunication).filter(HDCommunication.tenant_id == tid,
                                             HDCommunication.reference_ticket_id == ticket.id,
                                             HDCommunication.sent_or_received == "Sent").count()
            + db.query(HDTicketComment).filter(HDTicketComment.tenant_id == tid,
                                               HDTicketComment.reference_ticket_id == ticket.id).count())
    # r13: resolution notes with real content are agent work too (resolved with notes but no separate reply)
    work += 1 if len(kb_ai.plain(ticket.resolution_details).split()) >= NOTES_MIN_WORDS else 0
    wanted = s.min_agent_replies if s.min_agent_replies is not None else 1
    if work < wanted:
        return f"Fewer than {wanted} agent repl{'y' if wanted == 1 else 'ies'} or notes"
    if work == 0 and not kb_ai.plain(ticket.resolution_details):
        return "Nothing was recorded about the fix"
    link = db.query(HDTicketKBLink.article_id).filter(HDTicketKBLink.tenant_id == tid,
                                                      HDTicketKBLink.ticket_id == ticket.id).first()
    if link:
        return f"Already linked to KB article #{link[0]}"
    return None


def outcome(db: Session, tid, name: str) -> dict:
    """r13: what the Resolve banner says about knowledge capture, decided now with the same rules the background
    capture applies: {"state": "off" | "skipped" | "exists" | "queued", "reason"?}."""
    s = settings(db, tid)
    if s.mode == "off":
        return {"state": "off"}
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None:
        return {"state": "skipped", "reason": "The ticket could not be read"}
    row = _row(db, tid, ticket.id)
    if row is not None and row.state not in ("queued",):
        return ({"state": "exists"} if row.state == "drafted" else {"state": "skipped", "reason": row.reason or "Skipped"})
    reason = skip_reason(db, tid, ticket, s)
    if reason:
        return {"state": "skipped", "reason": reason}
    if not kb_ai.ai_on(db, tid):
        return {"state": "skipped", "reason": "AI is not connected"}
    return {"state": "queued"}


def capture(db: Session, tid, ticket_id: int, *, force: bool = False, actor: str = ACTOR) -> Optional[HDKBCapture]:
    """Draft the ticket's article once. ``force`` (Retry / Capture anyway) ignores the mode and skip rules."""
    s = settings(db, tid)
    if s.mode == "off" and not force:
        return None
    ticket = db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id == ticket_id).first()
    if ticket is None or ticket.status_category != tickets.RESOLVED:
        return None
    row = _row(db, tid, ticket.id)
    if row is not None and row.state != "queued" and not force:
        return row  # captured (or skipped) before: one article per ticket
    if row is None:
        row = HDKBCapture(tenant_id=tid, ticket_id=ticket.id, state="queued")
        db.add(row)
        try:
            db.commit()
        except IntegrityError:  # another worker claimed this ticket first
            db.rollback()
            return _row(db, tid, ticket.id)
    reason = None if force else skip_reason(db, tid, ticket, s)
    if reason:
        row.state, row.reason = "skipped", reason[:255]
        db.commit()
        return row
    try:
        made = kb_draft.create_draft(db, tid, str(ticket.id), actor, author=ticket.assigned_agent, require_ai=True)
    except (kb_ai.AIError, HTTPException) as exc:
        db.rollback()
        row = _row(db, tid, ticket.id)
        off = isinstance(exc, kb_ai.AIError) and str(exc) == kb_ai.OFF_NOTE
        row.state = "skipped" if off else "failed"
        row.reason = (str(exc) if isinstance(exc, kb_ai.AIError) else str(exc.detail))[:255]
        db.commit()
        logger.info("kb capture %s ticket=%s: %s", row.state, ticket.id, row.reason)
        return row
    row.article_id, row.tags = int(made["article"]), made.get("tags") or row.tags
    row.state, row.reason = "drafted", None
    if force:
        row.reviewed_by = actor
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="kb.capture.drafted", entity="ticket",
             entity_id=ticket.id, after={"article_id": row.article_id})
    db.commit()
    db.refresh(row)  # the resolving agent may have asked to publish meanwhile
    if row.publish_requested and s.mode == "auto_publish":
        publish(db, tid, row, row.reviewed_by or actor)
    elif s.mode == "publish_internal" and not force:
        publish_internal(db, tid, row)
    return row


def _spawn(fn, *args) -> None:
    _POOL.submit(fn, *args)


def _run(engine, info: dict, tid, ticket_id: int) -> None:
    db = Session(bind=engine, info=info)
    try:
        capture(db, tid, ticket_id)
    except Exception:  # noqa: BLE001 — a background capture never surfaces anywhere but the log
        db.rollback()
        logger.warning("kb capture failed ticket=%s", ticket_id, exc_info=True)
    finally:
        db.close()


def on_event(db: Session, tid, event: str, ticket) -> None:
    """``tickets._emit`` hook: queue the capture of a newly resolved ticket. Never raises."""
    if event != "ticket_resolved":
        return
    try:
        if settings(db, tid).mode == "off":
            return
        _spawn(_run, db.get_bind(), dict(db.info), tid, ticket.id)
    except Exception:  # noqa: BLE001
        db.rollback()  # the ticket change is committed already; keep the session usable
        logger.warning("kb capture hook failed ticket=%s", getattr(ticket, "id", None), exc_info=True)


def request_publish(db: Session, tid, name: str, actor: Optional[str]) -> bool:
    """Before a resolve: the KB author ticked "Publish", so the coming capture publishes its article."""
    if settings(db, tid).mode != "auto_publish":
        return False
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None or ticket.status_category == tickets.RESOLVED:
        return False
    row = _row(db, tid, ticket.id)
    if row is not None and row.state != "queued":
        return False  # captured on an earlier resolve
    if row is None:
        row = HDKBCapture(tenant_id=tid, ticket_id=ticket.id, state="queued")
        db.add(row)
    row.publish_requested, row.reviewed_by = True, actor
    db.commit()
    return True


def drop_request(db: Session, tid, name: str) -> None:
    """The resolve was refused: forget the publish request so a later resolve does not publish unasked."""
    ticket = tickets._get_ticket(db, tid, name)
    row = _row(db, tid, ticket.id) if ticket else None
    if row is not None and row.state == "queued" and row.article_id is None:
        db.delete(row)
        db.commit()


# ─── review ─────────────────────────────────────────────────────────────────
def publish_internal(db: Session, tid, row: HDKBCapture) -> None:
    """publish_internal mode: the fresh draft is published for agents only, awaiting portal approval."""
    article = kb._get_article(db, tid, str(row.article_id)) if row.article_id else None
    if article is None:
        return
    try:
        kb.update_article(db, tid, str(article.id), ACTOR, {"status": "Published", "visibility": INTERNAL})  # commits
    except HTTPException as exc:  # e.g. an empty body can't be published: it stays a draft for review
        db.rollback()
        logger.info("kb capture kept as draft ticket=%s: %s", row.ticket_id, exc.detail)
        return
    row.state = "published"
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=ACTOR, action="kb.capture.publish_internal", entity="article",
             entity_id=article.id, after={"ticket_id": row.ticket_id, "visibility": INTERNAL})
    db.commit()


def publish(db: Session, tid, row: HDKBCapture, actor: Optional[str], fields: Optional[dict] = None) -> None:
    """A KB author's approval: published and public (requesters find it on the portal). For an agents-only
    capture this is "Approve for portal"."""
    article = kb._get_article(db, tid, str(row.article_id)) if row.article_id else None
    if article is None:
        raise HTTPException(status_code=404, detail="The draft article no longer exists.")
    was_internal = article.status == "Published" and not is_public(article)
    kb.update_article(db, tid, str(article.id), actor,
                      {**(fields or {}), "status": "Published", "visibility": PUBLIC})  # commits
    row.state, row.reviewed_by = "published", actor
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor,
             action="kb.capture.approve_portal" if was_internal else "kb.capture.publish", entity="article",
             entity_id=article.id, after={"ticket_id": row.ticket_id, "edited": sorted(fields or {})})
    db.commit()


def discard(db: Session, tid, row: HDKBCapture, actor: Optional[str]) -> None:
    article = kb._get_article(db, tid, str(row.article_id)) if row.article_id else None
    if article is not None and article.status != "Draft" and not (article.status == "Published" and not is_public(article)):
        # rd-rca-kb: an agents-only capture awaiting portal approval may be discarded too
        raise HTTPException(status_code=400, detail="Only a draft can be discarded; archive a published article instead.")
    article_id = row.article_id
    if article is not None:
        db.query(HDTicketKBLink).filter(HDTicketKBLink.tenant_id == tid,
                                        HDTicketKBLink.article_id == article.id).delete()
        db.delete(article)
    row.article_id, row.state, row.reviewed_by = None, "discarded", actor
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="kb.capture.discard", entity="ticket",
             entity_id=row.ticket_id, before={"article_id": article_id})
    db.commit()


def reject(db: Session, tid, row: HDKBCapture, actor: Optional[str], reason: str) -> None:
    """Deploy 4: a KB author turns the AI article down without deleting it: it is archived (kept, out of every
    reader's view) and leaves To review, with the reason under Skipped."""
    article = kb._get_article(db, tid, str(row.article_id)) if row.article_id else None
    if article is None:
        raise HTTPException(status_code=404, detail="The article no longer exists.")
    if article.status == "Published" and is_public(article):
        raise HTTPException(status_code=400, detail="This article is already on the portal; archive it from the article.")
    kb.update_article(db, tid, str(article.id), actor, {"status": "Archived"})  # commits
    row.state, row.reviewed_by, row.reason = "rejected", actor, (f"Rejected: {reason.strip()}" if reason.strip()
                                                                 else "Rejected by a reviewer")[:255]
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="kb.capture.reject", entity="article",
             entity_id=article.id, after={"ticket_id": row.ticket_id, "reason": reason.strip()[:200]})
    db.commit()


def _status(row: HDKBCapture, article: Optional[HDArticle]) -> str:
    if row.state == "queued":
        return "writing"
    if row.state == "rejected" or (article is not None and article.status == "Archived"):
        return "rejected"  # deploy 4: archived or rejected articles are out of To review
    if row.state in ("drafted", "published"):
        if article is None:
            return "discarded"
        if article.status == "Published":
            return "published" if is_public(article) else "portal_review"  # rd-rca-kb: agents only, awaiting portal
        return "review"
    return row.state  # skipped | failed | discarded


_VIEWS = {"review": ("writing", "review", "portal_review"), "published": ("published",),
          "skipped": ("skipped", "failed", "discarded", "rejected")}


EXCERPT_CHARS = 280


def _excerpt(content: Optional[str]) -> str:
    """The start of the AI draft as plain text (HTML tags and Markdown marks dropped), for the review card."""
    text = re.sub(r"[#*_`>|~]+", " ", html_to_text(content))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= EXCERPT_CHARS else text[:EXCERPT_CHARS].rsplit(" ", 1)[0] + "…"


def list_captured(db: Session, tid, view: str = "review") -> dict:
    rows = (db.query(HDKBCapture).filter(HDKBCapture.tenant_id == tid)
            .order_by(HDKBCapture.id.desc()).limit(MAX_ROWS).all())
    art_ids = [r.article_id for r in rows if r.article_id]
    arts = {a.id: a for a in db.query(HDArticle).filter(HDArticle.tenant_id == tid, HDArticle.id.in_(art_ids)).all()} \
        if art_ids else {}
    tix = {t.id: t for t in db.query(HDTicket).filter(HDTicket.tenant_id == tid,
                                                      HDTicket.id.in_([r.ticket_id for r in rows])).all()} if rows else {}
    counts = {k: 0 for k in _VIEWS}
    items = []
    for r in rows:
        a, status = arts.get(r.article_id), _status(r, arts.get(r.article_id))
        group = next(k for k, v in _VIEWS.items() if status in v)
        counts[group] += 1
        if group != view:
            continue
        t = tix.get(r.ticket_id)
        items.append({
            "id": r.id, "status": status, "reason": r.reason, "tags": r.tags or [],
            "publish_requested": bool(r.publish_requested), "reviewed_by": r.reviewed_by,
            "created": iso(r.created_at), "updated": iso(r.updated_at),
            "ticket": {"name": str(r.ticket_id), "subject": t.subject if t else None,
                       "resolution_code": t.resolution_code if t else None},
            "article": None if a is None else {"name": str(a.id), "title": a.title, "status": a.status,
                                               "category": a.category.category_name if a.category else None,
                                               "category_id": a.category_id, "author": a.author,
                                               "excerpt": _excerpt(a.content)},  # rd-forms: the draft on its card
        })
    return {"items": items, "counts": counts, "settings": settings_dict(db, tid)}


def _get_row(db: Session, tid, capture_id: int) -> HDKBCapture:
    row = db.query(HDKBCapture).filter(HDKBCapture.tenant_id == tid, HDKBCapture.id == capture_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    return row


# ─── routes ─────────────────────────────────────────────────────────────────
require_capture_view = _require_any("helpdesk:tickets:view", "helpdesk:kb:view")


class PublishBody(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    content: Optional[str] = Field(None, min_length=1, max_length=RICH_MAX)
    category_id: Optional[int] = None


@router.get("/kb/capture-settings")
def r_get_settings(db: Session = Depends(get_db), _: bool = Depends(require_capture_view)):
    return settings_dict(db, tenant_id(db))


@router.put("/kb/capture-settings")
def r_put_settings(body: SettingsBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                   _: bool = Depends(require_settings_manage)):
    return save_settings(db, tenant_id(db), body, user.email)


@router.get("/kb/captured")
def r_list(view: Literal["review", "published", "skipped"] = "review", db: Session = Depends(get_db),
           _: bool = Depends(require_kb_view)):
    return list_captured(db, tenant_id(db), view)


@router.post("/kb/captured/{capture_id}/publish")
def r_publish(capture_id: int, body: PublishBody, db: Session = Depends(get_db),
              user: GRCUser = Depends(require_auth), _: bool = Depends(require_kb_author)):
    tid = tenant_id(db)
    if body.category_id is not None and kb._get_category(db, tid, str(body.category_id)) is None:
        raise HTTPException(status_code=400, detail="That category does not exist.")
    publish(db, tid, _get_row(db, tid, capture_id), user.email, body.model_dump(exclude_none=True))
    return {"ok": True}


@router.post("/kb/captured/{capture_id}/discard")
def r_discard(capture_id: int, db: Session = Depends(get_db),
              user: GRCUser = Depends(require_auth), _: bool = Depends(require_kb_author)):
    tid = tenant_id(db)
    discard(db, tid, _get_row(db, tid, capture_id), user.email)
    return {"ok": True}


class RejectBody(BaseModel):
    reason: str = Field("", max_length=500)


@router.post("/kb/captured/{capture_id}/reject")
def r_reject(capture_id: int, body: RejectBody, db: Session = Depends(get_db),
             user: GRCUser = Depends(require_auth), _: bool = Depends(require_kb_author)):
    tid = tenant_id(db)
    reject(db, tid, _get_row(db, tid, capture_id), user.email, body.reason)
    return {"ok": True}


@router.post("/kb/captured/{capture_id}/retry")
def r_retry(capture_id: int, db: Session = Depends(get_db),
            user: GRCUser = Depends(require_auth), _: bool = Depends(require_kb_author)):
    """Capture a skipped, failed or discarded ticket anyway (runs now, in this request)."""
    tid = tenant_id(db)
    row = _get_row(db, tid, capture_id)
    if row.state not in ("skipped", "failed", "discarded"):
        raise HTTPException(status_code=400, detail="This ticket already has its article.")
    row = capture(db, tid, row.ticket_id, force=True, actor=user.email)
    if row is None:
        raise HTTPException(status_code=400, detail="The ticket is no longer resolved.")
    if row.state != "drafted":
        raise HTTPException(status_code=502, detail=row.reason or "The AI could not write the article.")
    return {"ok": True, "article": str(row.article_id)}
