"""Help Desk mailbox on Microsoft 365 / Exchange Online via Microsoft Graph.

The alternative to SMTP/IMAP for an HDEmailAccount with ``account_type == "graph"``
(``email_id`` is the mailbox). App-only OAuth2 client-credentials token, cached in
memory until expiry. Send = ``POST /users/{mailbox}/sendMail``; receive = unread inbox
messages fed through ``mail.ingest`` (the same loop guard + threading rules as IMAP),
marked read only after a successful ingest (IMAP PEEK semantics).

Send creates a draft and then sends it: unlike ``sendMail``, the draft returns the
``internetMessageId`` Exchange will send with, which mail_thread records so a reply's
In-Reply-To finds the ticket.

Every HTTP call has a timeout. These functions RAISE on failure; ``mail.send`` and
``mail.poll`` catch and log, so a blocked outbound link (common at bank sites) never
breaks a ticket operation. ``test()`` turns failures into readable errors instead.
"""
from __future__ import annotations

import base64
import json
import logging
import time
from email.message import Message
from typing import List, Optional
from urllib.parse import quote

import httpx

from ...crypto import decrypt_secret

logger = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
LOGIN = "https://login.microsoftonline.com"
_TIMEOUT = 20  # seconds; a stalled endpoint must not hang the shared beat worker
_PERMS = ("Mail.Send", "Mail.ReadWrite")
# (tenant, client_id, secret ciphertext) -> (access_token, expires_at). A new secret
# re-encrypts to a new ciphertext, so changing credentials can't reuse a stale token.
_tokens: dict = {}

# Entra sign-in error codes an admin hits while setting this up.
_AADSTS = {
    "90002": "Tenant not found: check the Directory (tenant) ID.",
    "900023": "The Directory (tenant) ID is not valid.",
    "700016": "Application (client) ID not found in this tenant.",
    "7000215": "Invalid client secret: paste the secret VALUE, not the secret ID.",
    "7000222": "The client secret has expired: create a new one.",
}


class GraphError(Exception):
    pass


def _token_error(r: httpx.Response) -> str:
    try:
        desc = r.json().get("error_description") or r.json().get("error") or ""
    except ValueError:
        desc = ""
    for code, text in _AADSTS.items():
        if f"AADSTS{code}:" in desc:
            return text
    return (desc.splitlines()[0][:300] if desc else "") or f"Token request failed (HTTP {r.status_code})."


def _graph_error(r: httpx.Response) -> str:
    try:
        err = r.json().get("error") or {}
    except ValueError:
        err = {}
    code, message = err.get("code") or "", err.get("message") or ""
    if r.status_code in (401, 403):
        return ("Access denied to the mailbox: grant the Mail.Send and Mail.ReadWrite application "
                "permissions with admin consent, and make sure any ApplicationAccessPolicy includes "
                f"this mailbox. ({code or r.status_code})")
    if r.status_code == 404 or code in ("ErrorInvalidUser", "MailboxNotEnabledForRESTAPI"):
        return f"Mailbox not found in this tenant: check the mailbox address. ({code or 404})"
    return f"Graph error HTTP {r.status_code} {code}: {message[:300]}".strip()


def _token(acc) -> str:
    key = (acc.graph_tenant_id, acc.graph_client_id, acc.graph_client_secret)
    hit = _tokens.get(key)
    if hit and hit[1] > time.time() + 60:  # refresh a minute early
        return hit[0]
    r = httpx.request("POST", f"{LOGIN}/{quote(acc.graph_tenant_id or '', safe='')}/oauth2/v2.0/token",
                      data={"grant_type": "client_credentials", "client_id": acc.graph_client_id or "",
                            "client_secret": decrypt_secret(acc.graph_client_secret) or "",
                            "scope": "https://graph.microsoft.com/.default"},
                      timeout=_TIMEOUT)
    if r.status_code != 200:
        raise GraphError(_token_error(r))
    body = r.json()
    _tokens[key] = (body["access_token"], time.time() + int(body.get("expires_in") or 3599))
    return body["access_token"]


def _call(acc, method: str, path: str, headers: Optional[dict] = None, **kw) -> httpx.Response:
    url = f"{GRAPH}/users/{quote(acc.email_id or '', safe='@')}{path}"
    r = httpx.request(method, url, headers={"Authorization": f"Bearer {_token(acc)}", **(headers or {})},
                      timeout=_TIMEOUT, **kw)
    if r.status_code >= 400:
        raise GraphError(_graph_error(r))
    return r


# ─── send ────────────────────────────────────────────────────────────────────
def send(acc, recipients: List[str], subject: str, html: str, headers: Optional[dict] = None) -> Optional[str]:
    """Send one HTML mail as the mailbox; returns its Internet Message-ID. ``subject`` is
    already [#id]-tagged by mail.send. Graph only accepts custom headers named X-*, so
    only those are carried."""
    message = {
        "subject": subject,
        "body": {"contentType": "HTML", "content": html},
        "toRecipients": [{"emailAddress": {"address": r}} for r in recipients],
    }
    custom = [{"name": k, "value": str(v)} for k, v in (headers or {}).items() if k.lower().startswith("x-")]
    if custom:
        message["internetMessageHeaders"] = custom
    draft = _call(acc, "POST", "/messages", json=message).json()  # lands in Sent Items once sent
    _call(acc, "POST", f"/messages/{quote(draft['id'], safe='')}/send")
    return draft.get("internetMessageId")


# ─── receive ─────────────────────────────────────────────────────────────────
def poll_account(db, tid: int, acc) -> int:
    """Ingest unread inbox messages; returns how many became a ticket or reply.
    shortcut: 25 messages per poll (the beat runs every 2 min); page with @odata.nextLink
    if a mailbox ever gets more than ~750 mails an hour."""
    from . import mail  # lazy: mail imports this module lazily too

    r = _call(acc, "GET", "/mailFolders/inbox/messages",
              params={"$filter": "isRead eq false", "$top": "25",
                      "$select": "id,subject,from,body,internetMessageHeaders,internetMessageId"},
              headers={"Prefer": 'outlook.body-content-type="text"'})
    created = 0
    for m in r.json().get("value") or []:
        try:
            hdrs = Message()  # so mail.auto_generated_reason reads the same headers as IMAP
            for h in m.get("internetMessageHeaders") or []:
                hdrs[h.get("name") or "X-Unnamed"] = h.get("value") or ""
            if not hdrs["Message-ID"] and m.get("internetMessageId"):
                hdrs["Message-ID"] = m["internetMessageId"]
            sender = ((m.get("from") or {}).get("emailAddress") or {}).get("address")
            if mail.ingest(db, tid, hdrs, m.get("subject") or "", sender,
                           (m.get("body") or {}).get("content") or "", acc.email_id):
                created += 1
            # handled (ticket, reply or skipped loop mail): only now mark it read
            _call(acc, "PATCH", f"/messages/{quote(m['id'], safe='')}", json={"isRead": True})
        except Exception as e:  # noqa: BLE001 — skip one bad mail (stays unread, retried next poll)
            db.rollback()
            logger.warning("helpdesk.graph.ingest_failed tenant=%s acc=%s err=%s", tid, acc.id, e)
    return created


# ─── test connection ─────────────────────────────────────────────────────────
def _roles(token: str) -> Optional[list]:
    """Application permissions in the app-only token, or None if it can't be read."""
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("roles") or []
    except Exception:  # noqa: BLE001 — opaque token: skip the permission check
        return None


def test(acc) -> dict:
    """Token, then permissions, then a read of the inbox. Never raises."""
    if not (acc.graph_tenant_id and acc.graph_client_id and acc.graph_client_secret and acc.email_id):
        return {"ok": False, "error": "Tenant ID, client ID, client secret and mailbox address are all required."}
    try:
        roles = _roles(_token(acc))
        missing = [p for p in _PERMS if roles is not None and p not in roles]
        if missing:
            raise GraphError(f"The app is missing the {', '.join(missing)} application permission(s): "
                             "add them under API permissions and grant admin consent.")
        _call(acc, "GET", "/mailFolders/inbox", params={"$select": "id"})
        return {"ok": True}
    except GraphError as e:
        error = str(e)
    except httpx.HTTPError as e:
        error = (f"Cannot reach Microsoft ({e.__class__.__name__}): outbound HTTPS to "
                 "login.microsoftonline.com and graph.microsoft.com may be blocked.")
    logger.warning("helpdesk.graph.test_failed acc=%s err=%s", acc.id, error)
    return {"ok": False, "error": error}
