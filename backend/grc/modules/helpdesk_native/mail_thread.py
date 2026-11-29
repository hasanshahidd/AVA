"""Email thread stitching by Message-ID (RFC 5322 In-Reply-To / References).

Every outbound mail that names a ticket gets a Message-ID we record against the ticket;
every inbound mail that becomes a ticket or a reply records its own. An inbound reply is
then matched by its In-Reply-To header first, then its References (newest first), and
only then by the "[#id]" subject token, so a reply whose subject was edited still
threads. Matching only proposes a ticket: mail.ingest still lets the mail onto it only
when the sender is on that ticket (_sender_role), so a forged header threads nothing.
"""
from __future__ import annotations

import logging
import re
from email.message import Message
from email.utils import make_msgid
from typing import List, Optional

from sqlalchemy.orm import Session, sessionmaker

from ...models import HDMailMessage

logger = logging.getLogger(__name__)

_ID = re.compile(r"<([^<>\s]{1,500})>")
_MAX_REFS = 20  # a References header can be long; the newest ids are the useful ones


def norm(message_id: Optional[str]) -> Optional[str]:
    """'<Abc@Host>' -> 'abc@host' (compare case-insensitively, brackets optional)."""
    v = (message_id or "").strip()
    m = _ID.search(v)
    v = (m.group(1) if m else v.strip("<>")).strip().lower()
    return v[:512] or None


def new_message_id(from_addr: Optional[str]) -> str:
    domain = (from_addr or "").rpartition("@")[2].strip() or "helpdesk.local"
    return make_msgid(domain=domain)


def remember(db: Session, tid: int, ticket_id, message_id: Optional[str], direction: str,
             in_reply_to: Optional[str] = None) -> None:
    """Record one Message-ID. Its own session + commit: outbound hooks run after the
    caller's commit and nothing commits after them. Never raises."""
    mid = norm(message_id)
    if not mid or ticket_id is None:
        return
    try:
        s = sessionmaker(bind=db.get_bind())()
        try:
            s.add(HDMailMessage(tenant_id=tid, ticket_id=int(ticket_id), message_id=mid,
                                direction=direction, in_reply_to=norm(in_reply_to)))
            s.commit()
        finally:
            s.close()
    except Exception:  # noqa: BLE001 — a lost id only falls back to the subject token
        logger.warning("helpdesk.mail_thread remember failed tenant=%s", tid, exc_info=True)


def referenced_ids(headers: Message) -> List[str]:
    """In-Reply-To first, then References newest-first, de-duplicated."""
    out: List[str] = []
    irt = headers.get("In-Reply-To") or ""
    refs = _ID.findall(headers.get("References") or "")[::-1][:_MAX_REFS]
    for raw in _ID.findall(irt) or ([irt] if irt.strip() else []):
        mid = norm(raw)
        if mid and mid not in out:
            out.append(mid)
    for raw in refs:
        mid = norm(raw)
        if mid and mid not in out:
            out.append(mid)
    return out


def ticket_ids_for(db: Session, tid: int, headers: Message) -> List[int]:
    """Tickets the mail's headers point at, best match first (tenant-scoped)."""
    ids = referenced_ids(headers)
    if not ids:
        return []
    rows = db.query(HDMailMessage.message_id, HDMailMessage.ticket_id).filter(
        HDMailMessage.tenant_id == tid, HDMailMessage.message_id.in_(ids)).all()
    by_id = {}
    for mid, ticket_id in rows:
        by_id.setdefault(mid, ticket_id)
    out: List[int] = []
    for mid in ids:
        t = by_id.get(mid)
        if t is not None and t not in out:
            out.append(t)
    return out
