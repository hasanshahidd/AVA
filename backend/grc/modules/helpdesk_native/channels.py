"""Help Desk chat-channel intake: WhatsApp (Meta Cloud API or Twilio, see whatsapp.py).

Public webhooks (no login), one per provider:
    GET  /helpdesk/channels/whatsapp/meta/{key}     Meta verify handshake (hub.verify_token)
    POST /helpdesk/channels/whatsapp/meta/{key}     Meta messages + delivery statuses
    POST /helpdesk/channels/whatsapp/twilio/{key}   Twilio inbound message
The tenant DB is picked like every other unauthenticated route (TenantMiddleware: the
tenant subdomain, or ``?tenant_slug=`` on the URL); ``key`` is the channel's random
``channel_key`` and must belong to THAT tenant's enabled channel. A missing channel is
404 and a bad signature 403, both before any DB write.

Threading: a message from a number with an open WhatsApp ticket (raised_by
"whatsapp:+<n>") is a customer reply on it (tickets.receive_customer_reply); otherwise
it opens a new incident (tickets.create_ticket). Provider message ids are recorded in
HDChannelMessage, so retries are dropped. Outbound: tickets.reply calls ``send_reply``
after an agent's public reply commits; failures become an internal note.

Admin (Service Desk Admin -> Channels): GET/PUT /helpdesk/channels/whatsapp,
POST /helpdesk/channels/whatsapp/test. Secrets are encrypted and never returned.
"""
from __future__ import annotations

import html
import json
import logging
import re
import secrets
from datetime import datetime
from typing import Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...crypto import decrypt_secret, encrypt_secret
from ...models import HDChannelMessage, HDContact, HDTicket, HDWhatsAppChannel, Tenant, get_db
from . import tickets, whatsapp
from .audit import hd_audit
from .common import current_user_email, iso, require_settings_manage, require_settings_view, tenant_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/helpdesk/channels/whatsapp", tags=["Help Desk (native) — WhatsApp"])

PREFIX = "whatsapp:"
_MAX_BODY = 1_000_000  # bytes; provider webhooks are a few KB
_SECRETS = ("app_secret", "access_token", "verify_token", "twilio_auth_token")
_REQUIRED = {"meta": ("phone_number_id", "access_token", "app_secret", "verify_token"),
             "twilio": ("twilio_account_sid", "twilio_auth_token", "sender_number")}


# ─── small helpers ───────────────────────────────────────────────────────────
def _e164(raw: Optional[str]) -> Optional[str]:
    digits = re.sub(r"\D", "", raw or "")
    return f"+{digits}" if 6 <= len(digits) <= 15 else None


def _as_html(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


def _plain(content: str) -> str:
    """Agent reply HTML -> WhatsApp text."""
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", content or "")
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _note(db: Session, tid: int, ticket, text: str) -> None:
    from . import replies
    replies._add_comment(db, tid, ticket, text, "system")  # commits


def _claim(db: Session, tid: int, provider: str, direction: str, message_id: Optional[str]) -> bool:
    """Record a provider message id; False if it was already handled (provider retry).
    The row is only flushed: it commits with the ticket write, or rolls back with it."""
    mid = (message_id or "")[:128]
    if not mid:
        return False
    q = db.query(HDChannelMessage.id).filter(
        HDChannelMessage.tenant_id == tid, HDChannelMessage.provider == provider,
        HDChannelMessage.direction == direction, HDChannelMessage.message_id == mid)
    if q.first():
        return False
    db.add(HDChannelMessage(tenant_id=tid, provider=provider, direction=direction, message_id=mid))
    try:
        db.flush()
    except IntegrityError:  # a concurrent retry got there first
        db.rollback()
        return False
    return True


def _contact_for(db: Session, tid: int, number: str) -> Optional[str]:
    """Email of a known HDContact whose mobile/phone is this number (ticket.contact holds
    the contact's email). shortcut: last-10-digit match so "0300-1234567" and
    "+923001234567" agree; scans the tenant's contacts with a phone, fine at bank scale."""
    tail = number[-10:]
    rows = (db.query(HDContact.email_id, HDContact.mobile_no, HDContact.phone)
            .filter(HDContact.tenant_id == tid, HDContact.email_id.isnot(None),
                    or_(HDContact.mobile_no.isnot(None), HDContact.phone.isnot(None))).all())
    for email, *phones in rows:
        if any(len(d) >= 10 and d[-10:] == tail for d in (re.sub(r"\D", "", p or "") for p in phones)):
            return email
    return None


# ─── inbound ─────────────────────────────────────────────────────────────────
def intake(db: Session, tid: int, provider: str, msg: dict) -> Optional[str]:
    """One inbound message -> customer reply on the sender's open WhatsApp ticket, or a
    new incident. Returns the ticket name, or None if skipped (duplicate / no sender)."""
    number = _e164(msg.get("number"))
    if not number or not _claim(db, tid, provider, "in", msg.get("id")):
        return None
    raiser = PREFIX + number
    text = (msg.get("text") or "").strip()[:20000] or "(empty message)"
    db.query(HDWhatsAppChannel).filter(HDWhatsAppChannel.tenant_id == tid).update(
        {"last_inbound_at": datetime.utcnow()}, synchronize_session=False)
    open_t = (db.query(HDTicket)
              .filter(HDTicket.tenant_id == tid, HDTicket.raised_by == raiser,
                      or_(HDTicket.status_category.is_(None), HDTicket.status_category != tickets.RESOLVED))
              .order_by(HDTicket.id.desc()).first())
    if open_t:
        return tickets.receive_customer_reply(db, tid, str(open_t.id), _as_html(text), sender=raiser).get("name")
    who = f"{msg['name']} ({number})" if msg.get("name") else number
    res = tickets.create_ticket(db, tid, {
        "subject": f"WhatsApp: {text.splitlines()[0][:120]}",
        "description": f"<p><em>WhatsApp message from {html.escape(who)}</em></p><p>{_as_html(text)}</p>",
        "contact": _contact_for(db, tid, number) or number,
    }, raised_by=raiser)
    from .ai_assist import suggest_in_background  # ai-rest: AI category for the agent to apply (never raises)
    suggest_in_background(db, tid, res.get("name"))
    return res.get("name")


def _delivery_failed(db: Session, tid: int, provider: str, status: dict) -> None:
    """A Meta "failed" delivery status for one of our replies -> note on its ticket."""
    row = (db.query(HDChannelMessage)
           .filter(HDChannelMessage.tenant_id == tid, HDChannelMessage.provider == provider,
                   HDChannelMessage.direction == "out", HDChannelMessage.message_id == status.get("id"))
           .first())
    ticket = tickets._get_ticket(db, tid, str(row.ticket_id)) if row and row.ticket_id else None
    if ticket is None or not _claim(db, tid, provider, "err", status.get("id")):
        return
    reason = whatsapp._META_CODES.get(status.get("code")) or status.get("error") or "unknown error"
    _note(db, tid, ticket, f"WhatsApp reply not delivered: {reason}")


def _run(db: Session, tid: int, provider: str, items, fn) -> None:
    """Handle each item on its own; any failure -> 500 so the provider retries (the
    ones that succeeded are deduped on the retry)."""
    failed = 0
    for it in items:
        try:
            fn(db, tid, provider, it)
        except Exception:  # noqa: BLE001
            db.rollback()
            failed += 1
            logger.warning("helpdesk.whatsapp.inbound_failed tenant=%s provider=%s", tid, provider, exc_info=True)
    if failed:
        raise HTTPException(status_code=500, detail="retry")


# ─── outbound ────────────────────────────────────────────────────────────────
def send_reply(db: Session, tid: int, ticket, content: str) -> None:
    """Mirror an agent's committed public reply to the WhatsApp number that raised the
    ticket. Never raises: a failure is logged and left as an internal note."""
    number = (ticket.raised_by or "")[len(PREFIX):]
    ch = db.query(HDWhatsAppChannel).filter(HDWhatsAppChannel.tenant_id == tid).first()
    if not ch or not ch.enabled:
        return _note(db, tid, ticket, "WhatsApp reply not sent: the WhatsApp channel is disabled.")
    try:
        mid = whatsapp.send(ch, number, _plain(content))
    except whatsapp.WhatsAppError as e:
        logger.warning("helpdesk.whatsapp.send_failed tenant=%s ticket=%s err=%s", tid, ticket.id, e)
        return _note(db, tid, ticket, f"WhatsApp reply not delivered: {e}")
    if mid:  # so a later "failed" status (e.g. the 24 h window) can find the ticket
        db.add(HDChannelMessage(tenant_id=tid, provider=ch.provider, direction="out",
                                message_id=mid[:128], ticket_id=ticket.id))
        db.commit()


# ─── public webhooks ─────────────────────────────────────────────────────────
async def _raw(request: Request) -> bytes:
    raw = await request.body()
    if len(raw) > _MAX_BODY:
        raise HTTPException(status_code=413, detail="too large")
    return raw


async def _form(request: Request) -> list:
    if int(request.headers.get("content-length") or 0) > _MAX_BODY:
        raise HTTPException(status_code=413, detail="too large")
    form = await request.form()
    return [(k, v) for k, v in form.multi_items() if isinstance(v, str)]


def _channel(db: Session, key: str, provider: str) -> HDWhatsAppChannel:
    """This tenant's enabled channel for the key, else 404 (another tenant's key never
    matches: the lookup is scoped to the request's tenant)."""
    tid = tenant_id(db)
    ch = (db.query(HDWhatsAppChannel)
          .filter(HDWhatsAppChannel.tenant_id == tid, HDWhatsAppChannel.channel_key == key,
                  HDWhatsAppChannel.provider == provider, HDWhatsAppChannel.enabled == True)  # noqa: E712
          .first()) if tid else None
    if not ch:
        raise HTTPException(status_code=404, detail="unknown channel")
    return ch


def _public_urls(request: Request) -> set:
    """URLs Twilio may have signed: behind the Next.js /api proxy (and any TLS proxy) the
    backend sees another scheme/host/path than the public URL pasted into Twilio."""
    q = f"?{request.url.query}" if request.url.query else ""
    hosts = {(request.headers.get("x-forwarded-host") or "").split(",")[0].strip(), request.headers.get("host")}
    protos = {(request.headers.get("x-forwarded-proto") or "").split(",")[0].strip(), "https", "http"}
    urls = {str(request.url)}
    for h in hosts - {"", None}:
        for p in protos - {""}:
            for pre in ("", "/api"):
                urls.add(f"{p}://{h}{pre}{request.url.path}{q}")
    return urls


@router.get("/meta/{key}")
def meta_verify(key: str, request: Request, db: Session = Depends(get_db)):
    ch = _channel(db, key, "meta")
    q = request.query_params
    token = decrypt_secret(ch.verify_token) or ""
    if q.get("hub.mode") == "subscribe" and token and secrets.compare_digest(q.get("hub.verify_token") or "", token):
        return PlainTextResponse(q.get("hub.challenge") or "")
    raise HTTPException(status_code=403, detail="verify token mismatch")


@router.post("/meta/{key}")
def meta_inbound(key: str, request: Request, raw: bytes = Depends(_raw), db: Session = Depends(get_db)):
    ch = _channel(db, key, "meta")
    if not whatsapp.meta_signature_ok(decrypt_secret(ch.app_secret), raw, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=403, detail="bad signature")
    try:
        body = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="bad json")
    tid = ch.tenant_id
    messages, statuses = whatsapp.parse_meta(body if isinstance(body, dict) else {}, ch.phone_number_id)
    _run(db, tid, "meta", messages, intake)
    _run(db, tid, "meta", [s for s in statuses if s.get("status") == "failed"], _delivery_failed)
    return {"ok": True}


@router.post("/twilio/{key}")
def twilio_inbound(key: str, request: Request, params: list = Depends(_form), db: Session = Depends(get_db)):
    ch = _channel(db, key, "twilio")
    if not whatsapp.twilio_signature_ok(decrypt_secret(ch.twilio_auth_token), _public_urls(request),
                                        params, request.headers.get("X-Twilio-Signature")):
        raise HTTPException(status_code=403, detail="bad signature")
    p = dict(params)
    if p.get("AccountSid") != ch.twilio_account_sid:
        raise HTTPException(status_code=403, detail="wrong account")
    _run(db, ch.tenant_id, "twilio", [whatsapp.parse_twilio(p)], intake)
    return Response(content="<Response></Response>", media_type="text/xml")  # empty TwiML: no auto-reply


# ─── admin config ────────────────────────────────────────────────────────────
class ChannelBody(BaseModel):
    provider: Literal["meta", "twilio"] = "meta"
    enabled: bool = False
    phone_number_id: Optional[str] = Field(None, max_length=64, pattern=r"^\d*$")
    sender_number: Optional[str] = Field(None, max_length=32)
    twilio_account_sid: Optional[str] = Field(None, max_length=64, pattern=r"^(AC[0-9a-fA-F]{32})?$")
    # blank = keep the stored value (the UI never gets them back)
    app_secret: Optional[str] = Field(None, max_length=512)
    access_token: Optional[str] = Field(None, max_length=2048)
    verify_token: Optional[str] = Field(None, max_length=256)
    twilio_auth_token: Optional[str] = Field(None, max_length=256)


def _get(db: Session, tid: int) -> Optional[HDWhatsAppChannel]:
    return db.query(HDWhatsAppChannel).filter(HDWhatsAppChannel.tenant_id == tid).first()


def channel_dict(db: Session, tid: int, ch: Optional[HDWhatsAppChannel]) -> dict:
    if not ch:
        return {"configured": False, "provider": "meta", "enabled": False, "webhook_path": None}
    slug = db.query(Tenant.slug).filter(Tenant.id == tid).scalar() or ""
    return {
        "configured": True, "provider": ch.provider, "enabled": bool(ch.enabled),
        "phone_number_id": ch.phone_number_id, "sender_number": ch.sender_number,
        "twilio_account_sid": ch.twilio_account_sid,
        **{f"has_{f}": bool(getattr(ch, f)) for f in _SECRETS},
        # the UI prefixes window.location.origin; tenant_slug lets the public route find the tenant DB
        "webhook_path": f"/api/helpdesk/channels/whatsapp/{ch.provider}/{ch.channel_key}?tenant_slug={quote(slug)}",
        "last_inbound_at": iso(ch.last_inbound_at),
    }


@router.get("")
def get_channel(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    return channel_dict(db, tid, _get(db, tid))


@router.put("")
def save_channel(body: ChannelBody, request: Request, db: Session = Depends(get_db),
                 actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    ch = _get(db, tid)
    if ch is None:
        ch = HDWhatsAppChannel(tenant_id=tid, channel_key=secrets.token_urlsafe(24))
        db.add(ch)
    before = {"provider": ch.provider, "enabled": bool(ch.enabled)}
    data = body.model_dump()
    if data["sender_number"]:
        data["sender_number"] = _e164(data["sender_number"])
        if not data["sender_number"]:
            raise HTTPException(status_code=400, detail="Sender number must be an international number, e.g. +14155238886.")
    ch.provider, ch.enabled = data["provider"], data["enabled"]
    for k in ("phone_number_id", "sender_number", "twilio_account_sid"):
        setattr(ch, k, data[k] or None)
    for f in _SECRETS:
        if data.get(f):
            setattr(ch, f, encrypt_secret(data[f]))
    missing = [f for f in _REQUIRED[ch.provider] if not getattr(ch, f)]
    if ch.enabled and missing:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"To enable, fill in: {', '.join(missing)}.")
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.whatsapp_channel.save",
             entity="hd_whatsapp_channel", entity_id=ch.id, before=before,
             after={"provider": ch.provider, "enabled": bool(ch.enabled),
                    **{f"{f}_changed": bool(data.get(f)) for f in _SECRETS}},
             request=request)
    db.commit()
    return channel_dict(db, tid, ch)


@router.post("/test")
def test_channel(db: Session = Depends(get_db), _: bool = Depends(require_settings_manage)):
    ch = _get(db, tenant_id(db))
    return whatsapp.test(ch) if ch else {"ok": False, "error": "Save the channel settings first."}
