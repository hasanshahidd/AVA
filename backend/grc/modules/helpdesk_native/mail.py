"""Native Help Desk EMAIL — inbound (IMAP) + outbound (SMTP).

Code conversion of Frappe Helpdesk's email LOGIC (which rode the Frappe framework's
Email Account + IMAP poller + `frappe.sendmail`) onto AVA's own stdlib SMTP/IMAP.
Source logic recovered from the fork (see git `2493ab1^`):

  * outbound  — `hd_ticket.py`: send_acknowledgement_email / reply_via_agent /
                send_reply_email_to_agent / handle_email_feedback, each rendering a
                template from HD Settings (falling back to the baked-in defaults in
                `hd_settings/helpers.py`) and calling `frappe.sendmail`. Gated by
                HD Settings skip_email_workflow / the per-template enable_* flags
                (sent at once: there is no outbox queue).  ->  here: `send()` + the
                `notify_*` hooks.
  * inbound   — `overrides/email_account.py`: poll the IMAP mailbox whose IMAP
                folder `append_to = HD Ticket`, skip machine mail that would start a
                loop (`auto_generated_reason`), and turn each message into a ticket
                or a reply.  ->  here: `poll()`.
  * feedback  — `hd_email_feedback.py`: the guest landing the CSAT link points at,
                authenticated by the ticket's `key` uuid.  ->  the /email/feedback
                endpoints.

SAFE WITHOUT CREDENTIALS (the whole point of local-only): `send()` and `poll()`
first resolve a configured account; with none, or one missing its host, they return
a no-op result and never open a socket. The `notify_*` hooks call `send()`, so a
help desk with no mailbox configured runs exactly as before.

Thread stitching (Frappe matched replies by the Communication's Message-ID): every
outbound mail that names a ticket carries a Message-ID recorded in grc_hd_mail_message
(mail_thread), and so does every inbound mail that became a ticket or a reply. An
inbound reply is matched by In-Reply-To, then References, then the `[#<id>]` subject
token outbound subjects still carry. Whatever matched, the mail joins the ticket only
when its sender is on that ticket (_sender_role).
"""
from __future__ import annotations

import email as _email
import imaplib
import logging
import os
import re
import smtplib
import ssl
import uuid
from email.header import decode_header, make_header
from email.message import Message
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parseaddr
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...crypto import decrypt_secret, encrypt_secret
from .html_sanitize import html_to_text, message_html  # rte
from ...models import HDEmailAccount, HDSettings, HDTicket, HDTicketActivity, get_db
from . import mail_thread, tickets
from .audit import hd_audit
from .common import current_user_email, require_settings_manage, require_settings_view, tenant_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native) — Email"])


# ─── templates (hd_settings/helpers.py get_default_email_content) ────────────
# The four Frappe defaults, verbatim. A tenant may override each via the matching
# HD Settings *_content column; a blank override falls back to these.
DEFAULT_TEMPLATES = {
    "acknowledgement": """\
<p>Hi,</p>
<br />
<p>Thank you for reaching out to us. We've received your request and created a support ticket.</p>
<p>
    <strong>Ticket ID:</strong> {{ doc.name }}<br />
    <strong>Subject:</strong> {{ doc.subject }}<br />
</p>
<p>Our team is reviewing it and will get back to you shortly.</p>
<br />
<p>Best,<br />Support Team</p>
""",
    "reply_to_agents": """\
<div>
  <p>Hello,</p>
  <p>You have a new reply on the ticket <strong>#{{ doc.name }}</strong>.</p>
  <p><strong>Subject:</strong> {{ doc.subject }}</p>
  <p><strong>Raised By:</strong> {{ doc.raised_by }}</p>
  <p><strong>Priority:</strong> {{ doc.priority }}</p>
   <div style="margin-bottom: 10px">
    <p style="margin-bottom: 20px">Message</p>
    <div style="background: #f3f5f8; padding: 10px; border-radius: 4px; border: 1px solid #e5e9ee;">
      {{ message }}
    </div>
  </div>
  <br />
  <p>You can view and respond to this ticket by <a href="{{ ticket_url }}">clicking here</a>.</p>
  <p>Regards,<br />Support Team</p>
</div>
""",
    "reply_via_agent": """\
<div>
  <h2><strong>Ticket #{{ doc.name }}</strong></h2>
  <h3>You have a new reply on this ticket</h3>
  <br />
  <div style="margin-bottom: 10px">
    <h3 style="margin-bottom: 20px">Message</h3>
    <div style="background: #f3f5f8; padding: 10px; border-radius: 4px; border: 1px solid #e5e9ee;">
      {{ message }}
    </div>
  </div>
  <p>Please visit the customer portal to reply to this message</p>
  <a href="{{ ticket_url }}" rel="noopener noreferrer" target="_blank">View in Portal</a>
  <br />
</div>
""",
    "share_feedback": """\
<p>Hello,</p>
<p>Thanks for reaching out to us. We'd love your feedback on your recent support experience with ticket #{{ doc.name }}.</p>
<a href="{{ url }}">Share Feedback</a>
<p>Thank you!<br>Support Team</p>""",
}

_PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


def render(content: Optional[str], kind: str, context: dict) -> str:
    """Frappe `_get_rendered_template`: use the override unless blank, else the
    default, then substitute the placeholders. Only the fixed set the four
    templates use (`{{ doc.X }}`, `{{ url }}`, `{{ message }}`, `{{ ticket_url }}`)
    is supported — no loops/conditionals, so no Jinja and no autoescape surprise on
    the raw-HTML `message`.
    # ponytail: flat {{ var }} substitution. Swap in Jinja (already installed) only
    # if templates ever need logic.
    """
    tpl = content if (content and content.strip()) else DEFAULT_TEMPLATES.get(kind, "")

    def sub(m: "re.Match") -> str:
        key = m.group(1)
        if key.startswith("doc."):
            return str((context.get("doc") or {}).get(key[4:], "") or "")
        return str(context.get(key, "") or "")

    return _PLACEHOLDER.sub(sub, tpl)


def _doc(ticket: HDTicket) -> dict:
    """The `doc` the templates read (Frappe passed the whole ticket as_dict)."""
    return {
        "name": str(ticket.id),
        "subject": ticket.subject or "",
        "raised_by": ticket.raised_by or "",
        "priority": (ticket.priority.name or ticket.priority.level) if ticket.priority else "",
    }


# ─── account store ───────────────────────────────────────────────────────────
_SECRET_FIELDS = ("smtp_password", "imap_password", "graph_client_secret")


def account_dict(acc: HDEmailAccount) -> dict:
    """Serialize an account WITHOUT ever revealing a stored password (the UI only
    needs to know whether one is set)."""
    return {
        "id": acc.id,
        "name": acc.name,
        "email_id": acc.email_id,
        "from_name": acc.from_name,
        "enable_incoming": bool(acc.enable_incoming),
        "enable_outgoing": bool(acc.enable_outgoing),
        "default_outgoing": bool(acc.default_outgoing),
        "smtp_host": acc.smtp_host,
        "smtp_port": acc.smtp_port,
        "smtp_user": acc.smtp_user,
        "smtp_use_tls": bool(acc.smtp_use_tls),
        "has_smtp_password": bool(acc.smtp_password),
        "imap_host": acc.imap_host,
        "imap_port": acc.imap_port,
        "imap_user": acc.imap_user,
        "imap_use_ssl": bool(acc.imap_use_ssl),
        "imap_folder": acc.imap_folder,
        "has_imap_password": bool(acc.imap_password),
        "account_type": acc.account_type or "smtp_imap",
        "graph_tenant_id": acc.graph_tenant_id,
        "graph_client_id": acc.graph_client_id,
        "has_graph_client_secret": bool(acc.graph_client_secret),
        "last_polled_at": acc.last_polled_at.isoformat() if acc.last_polled_at else None,
    }


_WRITABLE = {
    "name", "email_id", "from_name", "enable_incoming", "enable_outgoing",
    "default_outgoing", "smtp_host", "smtp_port", "smtp_user", "smtp_use_tls",
    "imap_host", "imap_port", "imap_user", "imap_use_ssl", "imap_folder",
    "account_type", "graph_tenant_id", "graph_client_id",
}


def _apply(db: Session, tid: int, acc: HDEmailAccount, data: dict) -> None:
    """Set writable columns; encrypt the two password fields on write (empty/absent
    password leaves the stored one untouched — the UI never re-sends it)."""
    for k, v in data.items():
        if k in _WRITABLE:
            setattr(acc, k, v)
    for f in _SECRET_FIELDS:
        if data.get(f):
            setattr(acc, f, encrypt_secret(data[f]))
    # only one default_outgoing per tenant
    if data.get("default_outgoing"):
        db.query(HDEmailAccount).filter(
            HDEmailAccount.tenant_id == tid, HDEmailAccount.id != acc.id
        ).update({"default_outgoing": False}, synchronize_session=False)


def _default_outgoing(db: Session, tid: int) -> Optional[HDEmailAccount]:
    """The sender for ticket notifications: the default_outgoing account, else the
    first outgoing-enabled one (Frappe `default_outgoing_email_account`)."""
    q = db.query(HDEmailAccount).filter(
        HDEmailAccount.tenant_id == tid, HDEmailAccount.enable_outgoing == True  # noqa: E712
    )
    return q.filter(HDEmailAccount.default_outgoing == True).first() or q.first()  # noqa: E712


# ─── outbound (smtplib) ──────────────────────────────────────────────────────
def _tag_subject(subject: str, ticket_id) -> str:
    """Append the reference token inbound reads back (thread stitching)."""
    tok = f"[#{ticket_id}]"
    return subject if tok in subject else f"{subject} {tok}"


def _open_smtp(acc: HDEmailAccount, port: int, password: str) -> smtplib.SMTP:
    """Connected (and logged-in, when the account has a user) SMTP session.
    STARTTLS mode upgrades whenever the server offers it; an internal relay that offers no
    TLS is used in plain text ONLY when the account has no login, so a password never
    travels unencrypted. smtp_use_tls=False keeps implicit SSL (SMTPS, 465)."""
    if not acc.smtp_use_tls:
        s = smtplib.SMTP_SSL(acc.smtp_host, port, context=ssl.create_default_context(), timeout=15)
    else:
        s = smtplib.SMTP(acc.smtp_host, port, timeout=15)
        s.ehlo()
        if s.has_extn("starttls"):
            s.starttls(context=ssl.create_default_context())
            s.ehlo()
        elif acc.smtp_user:
            s.close()
            raise RuntimeError("the mail server does not offer STARTTLS; refusing to send the "
                               "password unencrypted (use SSL, or a relay that needs no login)")
    if acc.smtp_user:
        s.login(acc.smtp_user, password)
    return s


def send(db: Session, tid: int, recipients: List[str], subject: str, html: str,
         ticket_id=None, headers: Optional[dict] = None) -> dict:
    """Send one mail through the tenant's default outgoing account.

    GUARDED NO-OP: with no outgoing account configured (or one missing its SMTP
    host), nothing is sent and no socket opens — returns {"sent": False, ...}. A
    send failure is caught and returned, never raised, so a notification can never
    break the ticket operation that triggered it.
    """
    # machine callers (integration intake) may set raised_by to a non-address label
    recipients = [r for r in (recipients or []) if r and "@" in r]
    if not recipients:
        return {"sent": False, "reason": "no_recipients"}

    acc = _default_outgoing(db, tid)
    is_graph = acc is not None and acc.account_type == "graph"
    if not acc or not (acc.smtp_host or is_graph):
        return {"sent": False, "reason": "no_account"}

    if ticket_id is not None:
        subject = _tag_subject(subject, ticket_id)

    from_addr = acc.email_id or acc.smtp_user or "noreply@helpdesk.local"
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{acc.from_name} <{from_addr}>" if acc.from_name else from_addr
    msg["To"] = ", ".join(recipients)
    for k, v in (headers or {}).items():
        msg[k] = v
    if not msg["Message-ID"]:
        msg["Message-ID"] = mail_thread.new_message_id(from_addr)
    msg.attach(MIMEText(html_to_text(html, force=True), "plain", "utf-8"))  # rte: text alternative first
    msg.attach(MIMEText(html, "html", "utf-8"))  # ...the HTML part last = preferred

    password = decrypt_secret(acc.smtp_password) or ""
    port = acc.smtp_port or (587 if acc.smtp_use_tls else 465)
    try:
        message_id = msg["Message-ID"]
        if is_graph:  # Microsoft 365: same tagged subject + X- headers, sent via Graph
            from . import graph_mail
            message_id = graph_mail.send(acc, recipients, subject, html, headers)  # Exchange assigns the id
        else:
            with _open_smtp(acc, port, password) as s:
                s.sendmail(from_addr, recipients, msg.as_string())
        mail_thread.remember(db, tid, ticket_id, message_id, "out")
        return {"sent": True, "recipients": recipients, "message_id": message_id}
    except Exception as e:  # noqa: BLE001 — never let a mail failure escape
        logger.warning("helpdesk.mail.send_failed tenant=%s err=%s", tid, e)
        return {"sent": False, "error": str(e)}


def _settings(db: Session, tid: int) -> Optional[HDSettings]:
    return db.query(HDSettings).filter(HDSettings.tenant_id == tid).first()


def _portal_url(path: str) -> str:
    base = (os.environ.get("HELPDESK_PORTAL_URL") or "").rstrip("/")
    return f"{base}{path}"


# ─── notifications (the ticket hooks call these) ─────────────────────────────
def notify_acknowledgement(db: Session, tid: int, ticket: HDTicket) -> dict:
    """hd_ticket.send_acknowledgement_email — on create, gated by HD Settings
    send_acknowledgement_email. Recipient = the raiser. X-Auto-Generated so our own
    looped-back copy is dropped by the inbound guard."""
    st = _settings(db, tid)
    if not st or not st.send_acknowledgement_email or st.skip_email_workflow:
        return {"sent": False, "reason": "disabled"}
    html = render(st.acknowledgement_email_content, "acknowledgement", {"doc": _doc(ticket)})
    return send(db, tid, [ticket.raised_by], f"Ticket #{ticket.id}: We've received your request",
                html, ticket_id=ticket.id, headers={"X-Auto-Generated": "hd-acknowledgement"})


def notify_reply_via_agent(db: Session, tid: int, ticket: HDTicket, message: str) -> dict:
    """hd_ticket.reply_via_agent — on an agent's public reply, gated by
    enable_reply_email_via_agent (and skip_email_workflow). Recipient = the
    customer (raised_by)."""
    st = _settings(db, tid)
    if not st or st.skip_email_workflow or not st.enable_reply_email_via_agent:
        return {"sent": False, "reason": "disabled"}
    ctx = {"doc": _doc(ticket), "message": message_html(message),  # rte: sanitized HTML / escaped text
           "ticket_url": _portal_url(f"/helpdesk/tickets/{ticket.id}")}
    html = render(st.reply_via_agent_email_content, "reply_via_agent", ctx)
    return send(db, tid, [ticket.raised_by], f"Re: {ticket.subject}", html, ticket_id=ticket.id)


def notify_reply_to_agents(db: Session, tid: int, ticket: HDTicket, message: str) -> dict:
    """hd_ticket.send_reply_email_to_agent — on a customer reply, gated by
    enable_reply_email_to_agent. Recipients = the assigned agent(s)."""
    st = _settings(db, tid)
    if not st or not st.enable_reply_email_to_agent:
        return {"sent": False, "reason": "disabled"}
    if not ticket.assigned_agent:
        return {"sent": False, "reason": "no_agent"}
    from . import notify  # lazy: notify imports this module lazily too
    if not notify.wants_email(db, tid, ticket.assigned_agent, "reply"):  # the agent's preference
        return {"sent": False, "reason": "agent_preference"}
    ctx = {"doc": _doc(ticket), "message": message_html(message),  # rte: sanitized HTML / escaped text
           "ticket_url": _portal_url(f"/helpdesk/tickets/{ticket.id}")}
    html = render(st.reply_email_to_agent_content, "reply_to_agents", ctx)
    return send(db, tid, [ticket.assigned_agent],
                f"Re: {ticket.subject} - #{ticket.id}", html, ticket_id=ticket.id)


def notify_feedback(db: Session, tid: int, ticket: HDTicket) -> dict:
    """hd_ticket.handle_email_feedback — on the status reaching the configured
    feedback status, gated by enable_email_ticket_feedback. Emails the raiser the
    CSAT link authenticated by the ticket's `key` uuid (minted here if missing)."""
    st = _settings(db, tid)
    if not st or not st.enable_email_ticket_feedback:
        return {"sent": False, "reason": "disabled"}
    if ticket.feedback_rating:  # already rated — Frappe skips
        return {"sent": False, "reason": "already_rated"}
    if (ticket.resolution_code or "") == "Cancelled by requester":  # portal.cancel_request: nothing to rate
        return {"sent": False, "reason": "cancelled"}
    if not ticket.key:
        ticket.key = uuid.uuid4().hex
        db.flush()
    # The guest page has no login/subdomain to resolve the workspace from, so the link
    # carries the tenant slug; the uuid key stays the only credential.
    slug = None
    try:  # separate master session: a failed lookup can't poison the ticket's transaction
        from ...db import MasterSession
        from ...models import Tenant
        master = MasterSession()
        try:
            slug = master.query(Tenant.slug).filter(Tenant.id == tid).scalar()
        finally:
            master.close()
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk.mail feedback link: tenant slug lookup failed", exc_info=True)
    url = _portal_url(f"/ticket-feedback/new?key={ticket.key}" + (f"&t={slug}" if slug else ""))
    html = render(st.feedback_email_content, "share_feedback", {"doc": _doc(ticket), "url": url})
    return send(db, tid, [ticket.raised_by], f"Re: {ticket.subject}", html,
                ticket_id=ticket.id, headers={"X-Auto-Generated": "hd-email-feedback"})


def feedback_status_matches(db: Session, tid: int, new_status) -> bool:
    """Frappe `handle_email_feedback` gate: the new status equals HD Settings
    send_email_feedback_on_status, or that is unset and the status is Closed."""
    st = _settings(db, tid)
    if not st or not st.enable_email_ticket_feedback or new_status is None:
        return False
    if st.send_email_feedback_on_status_id:
        return new_status.id == st.send_email_feedback_on_status_id
    return (new_status.label_agent or "") == "Closed"


# ─── inbound (imaplib) ───────────────────────────────────────────────────────
# Only the exact "[#123]" tag our outbound mail stamps (see _tag_subject) threads a reply.
# A loose "#123" (e.g. "Invoice #5") must not attach a stranger's mail to ticket 5.
_REF_TOKEN = re.compile(r"\[#(\d{1,9})\]")  # capped: a 20-digit id would overflow the integer column


def auto_generated_reason(msg: Message) -> Optional[str]:
    """overrides/email_account.auto_generated_reason: why this mail must NOT become
    a ticket/reply (it would start a mail loop), else None. Bounces + auto-replies
    are machine mail; our own acknowledgement carries X-Auto-Generated."""
    if msg.get("X-Auto-Generated"):
        return "X-Auto-Generated"
    if (msg.get_content_type() == "multipart/report"
            and (msg.get_param("report-type") or "") == "delivery-status"):
        return "delivery status notification"
    if (msg.get("Return-Path") or "").strip() == "<>":
        return "null return-path"
    auto = (msg.get("Auto-Submitted") or "no").split(";")[0].strip().lower()
    if auto not in ("no", "auto-replied"):
        return f"Auto-Submitted: {auto}"
    return None


def _decode(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001
        return value


def _body(msg: Message) -> str:
    """Plain-text body if present, else the HTML part, else the flat payload."""
    html = None
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if "attachment" in disp:
                continue
            try:
                payload = part.get_payload(decode=True)
            except Exception:  # noqa: BLE001
                continue
            if payload is None:
                continue
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            if ctype == "text/plain":
                return text
            if ctype == "text/html" and html is None:
                html = text
        return html or ""
    payload = msg.get_payload(decode=True)
    if payload is None:
        return str(msg.get_payload() or "")
    return payload.decode(msg.get_content_charset() or "utf-8", errors="replace")


def _ticket_id_from_subject(subject: str) -> Optional[int]:
    m = _REF_TOKEN.search(subject)
    return int(m.group(1)) if m else None


def _thread_candidates(db: Session, tid: int, headers: Message, subject: str):
    """(ticket id, how it matched) in trust order: In-Reply-To/References, then the
    subject token. The caller takes the first one the sender is on."""
    seen = []
    for ticket_id in mail_thread.ticket_ids_for(db, tid, headers):
        seen.append(ticket_id)
        yield ticket_id, "matched by Message-ID"
    ref_id = _ticket_id_from_subject(subject)
    if ref_id is not None and ref_id not in seen:
        yield ref_id, "matched by subject [#id]"


def _sender_role(ticket: HDTicket, sender: Optional[str]) -> Optional[str]:
    """Security: a mail threads onto a ticket only when it comes from someone on that
    ticket — 'customer' (requester / contact) or 'agent' (assigned agent). Anyone else
    gets a new ticket, so guessing an id can't inject messages into another ticket."""
    s = (sender or "").strip().lower()
    if not s:
        return None
    norm = lambda x: (x or "").strip().lower()  # noqa: E731
    if s in {norm(ticket.raised_by), norm(ticket.contact)} - {""}:
        return "customer"
    if s == norm(ticket.assigned_agent):
        return "agent"
    return None


def _may_reply_to(ticket: HDTicket, sender: Optional[str]) -> bool:
    return _sender_role(ticket, sender) is not None


def _ingest_message(db: Session, tid: int, raw: bytes, account: Optional[str] = None) -> Optional[str]:
    """Turn one raw RFC822 (IMAP) message into a ticket or a reply."""
    msg = _email.message_from_bytes(raw)
    return ingest(db, tid, msg, _decode(msg.get("Subject")),
                  parseaddr(msg.get("From") or "")[1] or None, _body(msg), account)


def ingest(db: Session, tid: int, headers: Message, subject: str, sender: Optional[str],
           body: str, account: Optional[str] = None) -> Optional[str]:
    """The ONE inbound path for IMAP and Graph (Frappe InboundMail → append_to HD Ticket):
    loop guard on `headers`, then thread by [#id] + sender role, else a new ticket.
    Mailbox rules (mail_rules) run after the loop guard and may drop the mail or route
    the new ticket; every outcome leaves one intake-log row.
    Returns the ticket name, or None if skipped."""
    from . import mail_rules  # lazy: mail_rules imports this module lazily too

    subject = subject or "(no subject)"
    sample = mail_rules.sample(headers, subject, sender, account)
    reason = auto_generated_reason(headers)
    if reason:
        logger.info("helpdesk.mail.skip reason=%s", reason)
        mail_rules.record(db, tid, sample, "loop_guard", detail=reason)
        db.commit()
        return None

    try:
        verdict = mail_rules.evaluate(db, tid, sample)
    except Exception:  # noqa: BLE001 — a broken rule must not lose the mail
        db.rollback()
        logger.warning("helpdesk.mail_rules evaluate failed", exc_info=True)
        verdict = mail_rules.Verdict()
    if verdict.outcome:
        mail_rules.record(db, tid, sample, verdict.outcome, rule=verdict.rule, detail=verdict.detail)
        db.commit()
        return None

    inbound_id, in_reply_to = headers.get("Message-ID"), headers.get("In-Reply-To")
    for ref_id, how in _thread_candidates(db, tid, headers, subject):
        existing = db.query(HDTicket).filter(
            HDTicket.id == ref_id, HDTicket.tenant_id == tid
        ).first()
        role = _sender_role(existing, sender) if existing else None
        if role == "customer":
            # reply to an existing ticket (reopen + Received Communication + notify agents)
            res = tickets.receive_customer_reply(db, tid, str(ref_id), body, sender=sender)
            mail_rules.record(db, tid, sample, "threaded", ticket_id=res.get("name"), detail=how)
            db.commit()
            mail_thread.remember(db, tid, res.get("name"), inbound_id, "in", in_reply_to)
            return res.get("name")
        if role == "agent":
            # the agent answered a notification email: keep it as an internal note — it must
            # not count as a customer reply (that would reopen / flip the ticket's status)
            from . import replies
            replies._add_comment(db, tid, existing, f"(by email) {body}", sender)
            mail_rules.record(db, tid, sample, "threaded", ticket_id=existing.id, detail=f"agent note, {how}")
            db.commit()
            mail_thread.remember(db, tid, existing.id, inbound_id, "in", in_reply_to)
            return str(existing.id)

    # no match → a brand-new ticket (its acknowledgement hook fires on create)
    fields = dict(verdict.fields)
    ri = None
    if fields.get("request_item_id"):  # r18: a rule made it a request for a catalogue item
        from .portal import catalogue_item
        ri = catalogue_item(db, tid, fields.pop("request_item_id"))
        if ri is not None:
            fields["process"] = "service_request"
            if ri.fulfilment_team_id and not fields.get("agent_group_id"):
                fields["agent_group_id"] = ri.fulfilment_team_id
    fields.pop("request_item_id", None)
    res = tickets.create_ticket(db, tid, {"subject": subject, "description": body, **fields},
                                raised_by=sender)
    t = tickets._get_ticket(db, tid, res["name"]) if res.get("name") else None
    if t is not None and ri is not None:
        _apply_request_item(db, tid, res, t, ri, sender)
    if t is not None:  # intake channel = Email (dashboard "By channel", list Source)
        t.email_account = account or "inbound"
        if verdict.tags:
            from .tags import apply_tag
            for label in verdict.tags:
                apply_tag(db, tid, t.id, label)
        mail_rules.record(db, tid, sample, "created", rule=verdict.rule, ticket_id=t.id,
                          detail=f"rule: {verdict.rule.name}" if verdict.rule else None)
        db.commit()
        mail_thread.remember(db, tid, t.id, inbound_id, "in", in_reply_to)
        from .ai_assist import suggest_for_email_ticket  # ai-fill: AI category for the agent to apply (never raises)
        suggest_for_email_ticket(db, tid, t)
    return res.get("name")


def _apply_request_item(db: Session, tid: int, res: dict, t: HDTicket, ri, sender: Optional[str]) -> None:
    """r18: an emailed request for a catalogue item gets the item's sign-off and checklist, as on the
    portal. The mail body is never parsed into form answers: the ticket notes which required answers
    are missing, and the requester's portal view asks for them."""
    from .custom_fields import missing_answers
    from .portal import apply_catalogue_item
    apply_catalogue_item(db, tid, res, ri, sender or "")
    gaps = missing_answers(db, tid, t)
    if gaps:
        note = "request form: waiting on the requester for " + ", ".join(gaps)
        db.add(HDTicketActivity(tenant_id=tid, ticket_id=t.id, action=note[:500]))
        db.commit()


def _poll_imap(db: Session, tid: int, acc: HDEmailAccount) -> int:
    """Ingest UNSEEN mail from one IMAP account; raises on a connection/login failure."""
    created = 0
    password = decrypt_secret(acc.imap_password) or ""
    port = acc.imap_port or 993
    # timeout: a stalled mail server must not hang the shared beat worker
    if acc.imap_use_ssl:
        conn = imaplib.IMAP4_SSL(acc.imap_host, port,
                                 ssl_context=ssl.create_default_context(), timeout=30)
    else:
        conn = imaplib.IMAP4(acc.imap_host, port, timeout=30)
    try:
        conn.login(acc.imap_user or "", password)
        conn.select(acc.imap_folder or "INBOX")
        typ, data = conn.search(None, "UNSEEN")
        if typ != "OK":
            return 0
        for num in (data[0].split() if data and data[0] else []):
            # PEEK: don't mark \Seen on fetch — only after a successful ingest, so a
            # mail that fails is retried next poll instead of being silently lost.
            typ, msg_data = conn.fetch(num, "(BODY.PEEK[])")
            if typ != "OK" or not msg_data or not msg_data[0]:
                continue
            raw = msg_data[0][1]
            try:
                if _ingest_message(db, tid, raw, acc.imap_user):
                    created += 1
                conn.store(num, "+FLAGS", "\\Seen")  # handled (ticket, reply or skipped loop mail)
            except Exception as e:  # noqa: BLE001 — skip one bad mail, keep going
                db.rollback()
                logger.warning("helpdesk.mail.ingest_failed tenant=%s err=%s", tid, e)
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
    return created


def poll(db: Session, tid: int) -> dict:
    """Fetch new mail from every inbound-enabled account (IMAP or Microsoft Graph) and
    ingest it.

    GUARDED NO-OP: no inbound account (or an IMAP one missing its host) ⇒ nothing is
    fetched and no socket opens. Per-message failures are logged and skipped so one
    malformed mail can't abort the batch (Frappe's try/except + log_error)."""
    accounts = db.query(HDEmailAccount).filter(
        HDEmailAccount.tenant_id == tid, HDEmailAccount.enable_incoming == True  # noqa: E712
    ).all()
    accounts = [a for a in accounts if a.imap_host or a.account_type == "graph"]
    if not accounts:
        return {"polled": 0, "created": 0, "reason": "no_account"}

    from datetime import datetime
    from . import graph_mail
    created = 0
    for acc in accounts:
        try:
            created += (graph_mail.poll_account if acc.account_type == "graph" else _poll_imap)(db, tid, acc)
        except Exception as e:  # noqa: BLE001 — connection/login failure for this account
            logger.warning("helpdesk.mail.poll_failed tenant=%s acc=%s err=%s", tid, acc.id, e)
            continue
        acc.last_polled_at = datetime.utcnow()
    from . import mail_rules
    mail_rules.prune(db, tid)  # intake log keeps 30 days
    db.commit()
    return {"polled": len(accounts), "created": created}


# ═══════════════════════════════════════════════════════════════════════════
# ROUTES — the main session mounts `router`.
# ═══════════════════════════════════════════════════════════════════════════
class EmailAccountBody(BaseModel):
    name: str
    email_id: Optional[str] = None
    from_name: Optional[str] = None
    enable_incoming: bool = False
    enable_outgoing: bool = False
    default_outgoing: bool = False
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = 587
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None   # plaintext on the wire; stored encrypted. Blank = keep existing.
    smtp_use_tls: bool = True
    imap_host: Optional[str] = None
    imap_port: Optional[int] = 993
    imap_user: Optional[str] = None
    imap_password: Optional[str] = None   # blank = keep existing
    imap_use_ssl: bool = True
    imap_folder: Optional[str] = "INBOX"
    account_type: Literal["smtp_imap", "graph"] = "smtp_imap"
    graph_tenant_id: Optional[str] = Field(None, max_length=64, pattern=r"^[A-Za-z0-9.-]*$")
    graph_client_id: Optional[str] = Field(None, max_length=64, pattern=r"^[A-Za-z0-9-]*$")
    graph_client_secret: Optional[str] = Field(None, max_length=512)  # blank = keep existing


class FeedbackBody(BaseModel):
    key: str = Field(..., max_length=64)
    rating: float
    extra: Optional[str] = Field(None, max_length=2000)  # guest input: bounded server-side


@router.get("/email-accounts")
def list_accounts(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    rows = db.query(HDEmailAccount).filter(HDEmailAccount.tenant_id == tid).all()
    return {"accounts": [account_dict(a) for a in rows]}


@router.post("/email-accounts")
def create_account(body: EmailAccountBody, request: Request, db: Session = Depends(get_db),
                   actor: str = Depends(current_user_email),
                   _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    data = body.model_dump()
    acc = HDEmailAccount(tenant_id=tid, name=body.name)  # name is NOT NULL: set before the flush
    db.add(acc)
    db.flush()
    _apply(db, tid, acc, data)
    db.commit()
    db.refresh(acc)
    # audit (H3): mailbox config + credential change — field names/ids only, never the secret (M2 PII)
    hd_audit(
        db, tenant_id=tid, actor_email=actor,
        action="helpdesk.email_account.create", entity="hd_email_account",
        entity_id=acc.id,
        after={
            "email_id": acc.email_id, "smtp_host": acc.smtp_host, "imap_host": acc.imap_host,
            "account_type": acc.account_type, "graph_tenant_id": acc.graph_tenant_id,
            "smtp_password_set": bool(data.get("smtp_password")),
            "imap_password_set": bool(data.get("imap_password")),
            "graph_client_secret_set": bool(data.get("graph_client_secret")),
            "enable_incoming": bool(acc.enable_incoming),
            "enable_outgoing": bool(acc.enable_outgoing),
            "default_outgoing": bool(acc.default_outgoing),
        },
        request=request,
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return account_dict(acc)


@router.put("/email-accounts/{account_id}")
def update_account(account_id: int, body: EmailAccountBody, request: Request,
                   db: Session = Depends(get_db),
                   actor: str = Depends(current_user_email),
                   _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    acc = db.query(HDEmailAccount).filter(
        HDEmailAccount.id == account_id, HDEmailAccount.tenant_id == tid).first()
    if not acc:
        return {"ok": False, "error": "not found"}
    before = {
        "email_id": acc.email_id, "smtp_host": acc.smtp_host, "imap_host": acc.imap_host,
        "account_type": acc.account_type, "graph_tenant_id": acc.graph_tenant_id,
        "enable_incoming": bool(acc.enable_incoming),
        "enable_outgoing": bool(acc.enable_outgoing),
        "default_outgoing": bool(acc.default_outgoing),
    }
    data = body.model_dump()
    _apply(db, tid, acc, data)
    db.commit()
    db.refresh(acc)
    # audit (H3): mailbox config + credential change — never log the secret itself (M2 PII)
    hd_audit(
        db, tenant_id=tid, actor_email=actor,
        action="helpdesk.email_account.update", entity="hd_email_account",
        entity_id=acc.id, before=before,
        after={
            "email_id": acc.email_id, "smtp_host": acc.smtp_host, "imap_host": acc.imap_host,
            "enable_incoming": bool(acc.enable_incoming),
            "enable_outgoing": bool(acc.enable_outgoing),
            "default_outgoing": bool(acc.default_outgoing),
            "smtp_password_changed": bool(data.get("smtp_password")),
            "imap_password_changed": bool(data.get("imap_password")),
            "account_type": acc.account_type, "graph_tenant_id": acc.graph_tenant_id,
            "graph_client_secret_changed": bool(data.get("graph_client_secret")),
        },
        request=request,
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return account_dict(acc)


@router.delete("/email-accounts/{account_id}")
def delete_account(account_id: int, request: Request, db: Session = Depends(get_db),
                   actor: str = Depends(current_user_email),
                   _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    db.query(HDEmailAccount).filter(
        HDEmailAccount.id == account_id, HDEmailAccount.tenant_id == tid
    ).delete(synchronize_session=False)
    db.commit()
    # audit (H3): mailbox config removal
    hd_audit(
        db, tenant_id=tid, actor_email=actor,
        action="helpdesk.email_account.delete", entity="hd_email_account",
        entity_id=account_id, request=request,
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return {"ok": True}


@router.post("/email-accounts/{account_id}/test")
def test_connection(account_id: int, db: Session = Depends(get_db),
                    _: bool = Depends(require_settings_manage)):
    """Attempt an SMTP and/or IMAP login with the stored credentials. Safe no-op
    (reports unconfigured) when a half has no host. Never raises."""
    tid = tenant_id(db)
    acc = db.query(HDEmailAccount).filter(
        HDEmailAccount.id == account_id, HDEmailAccount.tenant_id == tid).first()
    if not acc:
        return {"ok": False, "error": "not found"}

    out: dict = {"smtp": None, "imap": None, "graph": None}
    if acc.account_type == "graph":  # Microsoft 365: token → permissions → inbox read
        from . import graph_mail
        out["graph"] = graph_mail.test(acc)
        return {"ok": True, **out}
    if acc.smtp_host:
        try:
            port = acc.smtp_port or (587 if acc.smtp_use_tls else 465)
            with _open_smtp(acc, port, decrypt_secret(acc.smtp_password) or ""):
                pass
            out["smtp"] = {"ok": True}
        except Exception as e:  # noqa: BLE001
            out["smtp"] = {"ok": False, "error": str(e)}
    if acc.imap_host:
        try:
            port = acc.imap_port or 993
            conn = (imaplib.IMAP4_SSL(acc.imap_host, port,
                                      ssl_context=ssl.create_default_context())
                    if acc.imap_use_ssl else imaplib.IMAP4(acc.imap_host, port))
            try:
                conn.login(acc.imap_user or "", decrypt_secret(acc.imap_password) or "")
                conn.select(acc.imap_folder or "INBOX")
                out["imap"] = {"ok": True}
            finally:
                try:
                    conn.logout()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            out["imap"] = {"ok": False, "error": str(e)}
    return {"ok": True, **out}


@router.post("/email/poll")
def manual_poll(db: Session = Depends(get_db), _: bool = Depends(require_settings_manage)):
    """Fetch new mail now. Safe no-op (polled=0) with no inbound account."""
    return poll(db, tenant_id(db))


# ─── CSAT feedback landing (hd_email_feedback) — guest-safe, key-authenticated ──
@router.get("/email/feedback")
def feedback_page(key: str, db: Session = Depends(get_db)):
    """What the CSAT link lands on: the ticket behind the key + whether it's already
    rated. No RBAC — the uuid key IS the authentication (Frappe guest form). Never
    4xx (contract §E) — a bad key returns {"ticket": null}."""
    tid = tenant_id(db)
    ticket = db.query(HDTicket).filter(
        HDTicket.tenant_id == tid, HDTicket.key == key).first() if (tid and key) else None
    if not ticket:
        return {"ticket": None}
    return {
        "ticket": {"name": str(ticket.id), "subject": ticket.subject},
        "already_rated": bool(ticket.feedback_rating),
    }


@router.post("/email/feedback")
def submit_feedback(body: FeedbackBody, db: Session = Depends(get_db)):
    """hd_email_feedback: validate the key → ticket, reject a second submission,
    write the rating/free-text and close the ticket. Guest-safe (key-authenticated)."""
    tid = tenant_id(db)
    # row lock: two concurrent submissions can't both pass the "already submitted" check
    ticket = db.query(HDTicket).filter(
        HDTicket.tenant_id == tid, HDTicket.key == body.key
    ).with_for_update().first() if (tid and body.key) else None
    if not ticket:
        return {"ok": False, "error": "invalid key"}
    if ticket.feedback_rating:
        return {"ok": False, "error": "already submitted"}
    if not (0 < body.rating <= 1):  # guest input: 1–5 stars arrive as 0.2–1.0
        return {"ok": False, "error": "rating must be between 0 and 1"}
    ticket.feedback_rating = body.rating
    ticket.feedback_extra = body.extra
    # Commit the rating on its own first: set_status only commits when the transition is
    # legal (e.g. an already-Closed ticket can't move to Closed again), and before this the
    # rating was silently lost whenever closing was refused.
    db.commit()
    closed = tickets.set_status(db, tid, str(ticket.id), "Closed")
    if not closed.get("ok"):
        db.rollback()
        logger.info("helpdesk feedback: rating saved, close skipped ticket=%s (%s)",
                    ticket.id, closed.get("error"))
    from .csat_followup import maybe_open_followup  # night-a: low rating -> follow-up ticket
    maybe_open_followup(db, tid, ticket)
    return {"ok": True, "name": str(ticket.id), "closed": bool(closed.get("ok"))}


# ─── self-check (ponytail: one runnable check for the non-trivial logic) ─────
def _selfcheck() -> None:
    # template render: override wins, blank falls back to default, placeholders fill
    out = render(None, "acknowledgement", {"doc": {"name": "7", "subject": "VPN"}})
    assert "Ticket ID:</strong> 7" in out and "VPN" in out, out
    assert render("  ", "acknowledgement", {"doc": {"name": "9", "subject": "x"}}).find("9") > 0
    assert render("hi {{ message }}", "reply_via_agent", {"message": "<b>yo</b>"}) == "hi <b>yo</b>"
    # subject token round-trips
    assert _tag_subject("Re: Hello", 42) == "Re: Hello [#42]"
    assert _ticket_id_from_subject("Re: Hello [#42]") == 42
    assert _ticket_id_from_subject("Invoice #13: due") is None  # loose "#n" never threads
    assert _ticket_id_from_subject("no number here") is None
    # only people on the ticket may thread onto it
    from types import SimpleNamespace
    tk = SimpleNamespace(raised_by="Req@Corp.com", contact=None, assigned_agent="agent@corp.com")
    assert _sender_role(tk, "req@corp.com") == "customer" and _sender_role(tk, "agent@corp.com") == "agent"
    assert not _may_reply_to(tk, "stranger@evil.com") and not _may_reply_to(tk, None)
    assert _ticket_id_from_subject("x [#99999999999999999999]") is None  # no integer overflow
    # loop guard
    ack = _email.message_from_string("X-Auto-Generated: hd-acknowledgement\n\nhi")
    assert auto_generated_reason(ack) == "X-Auto-Generated"
    human = _email.message_from_string("From: a@b.com\nSubject: help\n\nhi")
    assert auto_generated_reason(human) is None
    # body extraction prefers text/plain
    mp = _email.message_from_string(
        "Content-Type: multipart/alternative; boundary=b\n\n"
        "--b\nContent-Type: text/plain\n\nplain body\n--b\n"
        "Content-Type: text/html\n\n<p>html</p>\n--b--\n")
    assert _body(mp).strip() == "plain body", _body(mp)
    print("mail self-check OK")


if __name__ == "__main__":
    _selfcheck()
