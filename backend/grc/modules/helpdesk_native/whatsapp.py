"""WhatsApp provider adapters for the Help Desk chat channel (channels.py owns the
routes, tenant lookup, threading and dedupe).

Two providers, picked per tenant: Meta WhatsApp Cloud API and Twilio WhatsApp.
  * inbound auth  — Meta: ``X-Hub-Signature-256`` = HMAC-SHA256(app secret, raw body).
                    Twilio: ``X-Twilio-Signature`` = base64 HMAC-SHA1(auth token,
                    URL + sorted form params concatenated as key+value). No SDKs.
  * outbound      — Meta: ``POST /{phone_number_id}/messages`` (Bearer token).
                    Twilio: ``POST /Accounts/{sid}/Messages.json`` (basic auth).

``send`` and the ``_call`` helpers RAISE ``WhatsAppError`` with a readable message;
the caller (channels.send_reply) turns that into an internal note on the ticket.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Iterable, List, Optional, Tuple

import httpx

from ...crypto import decrypt_secret

META = "https://graph.facebook.com/v21.0"
TWILIO = "https://api.twilio.com/2010-04-01"
_TIMEOUT = 15  # seconds; an agent's reply request waits on this
MAX_TEXT = 4096  # WhatsApp text body limit

# Meta: free-form messages need a customer message in the last 24 h ("customer service window").
WINDOW_HELP = ("WhatsApp only allows free-form replies within 24 hours of the customer's last "
               "message. Ask the customer to message again (or reply by another channel).")
_META_CODES = {
    131047: WINDOW_HELP,
    131026: "The number can't receive WhatsApp messages (not on WhatsApp, or old app version).",
    190: "The Meta access token is invalid or expired: generate a new system-user token.",
    100: "Meta rejected the request: check the phone number ID.",
}
_TWILIO_CODES = {
    63016: WINDOW_HELP,
    20003: "Twilio rejected the Account SID / auth token.",
    63007: "The Twilio sender number is not enabled for WhatsApp.",
}


class WhatsAppError(Exception):
    pass


# ─── inbound signature checks ────────────────────────────────────────────────
def meta_signature_ok(app_secret: Optional[str], raw: bytes, header: Optional[str]) -> bool:
    if not (app_secret and header):
        return False
    expected = "sha256=" + hmac.new(app_secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.strip())


def twilio_signature(auth_token: str, url: str, params: Iterable[Tuple[str, str]]) -> str:
    data = url + "".join(k + v for k, v in sorted(params))
    return base64.b64encode(hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()).decode()


def twilio_signature_ok(auth_token: Optional[str], urls: Iterable[str],
                        params: List[Tuple[str, str]], header: Optional[str]) -> bool:
    """``urls``: the candidate public URLs Twilio may have signed (a proxy can change the
    scheme/host/prefix the backend sees). The HMAC still needs the auth token."""
    if not (auth_token and header):
        return False
    return any(hmac.compare_digest(twilio_signature(auth_token, u, params), header.strip()) for u in urls)


# ─── inbound parsing ─────────────────────────────────────────────────────────
def _attachment_note(kind: str) -> str:
    return f"[attachment received: {kind}]"


def parse_meta(body: dict, phone_number_id: Optional[str]) -> Tuple[list, list]:
    """(messages, statuses) from a Meta webhook body. Each message is
    {id, number, text, name}; each status is {id, status, code, error}. Changes for a
    different phone number id than the channel's are ignored."""
    messages, statuses = [], []
    for entry in body.get("entry") or []:
        for change in entry.get("changes") or []:
            v = change.get("value") or {}
            if phone_number_id and (v.get("metadata") or {}).get("phone_number_id") != phone_number_id:
                continue
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in v.get("contacts") or []}
            for m in v.get("messages") or []:
                kind = m.get("type") or "text"
                if kind in ("reaction", "system"):  # an emoji on our reply / number change: not a message
                    continue
                part = m.get(kind) if isinstance(m.get(kind), dict) else {}
                text = (m.get("text") or {}).get("body") if kind == "text" else (part.get("caption") or "")
                if kind == "interactive":  # button / list replies carry a title
                    reply = part.get("button_reply") or part.get("list_reply") or {}
                    text = reply.get("title") or ""
                elif kind == "button":
                    text = part.get("text") or ""
                elif kind != "text":
                    text = "\n".join(x for x in (text, _attachment_note(kind)) if x)
                messages.append({"id": m.get("id"), "number": m.get("from"), "text": text or "",
                                 "name": names.get(m.get("from"))})
            for s in v.get("statuses") or []:
                err = (s.get("errors") or [{}])[0]
                statuses.append({"id": s.get("id"), "status": s.get("status"), "code": err.get("code"),
                                 "error": (err.get("error_data") or {}).get("details") or err.get("title")})
    return messages, statuses


def parse_twilio(params: dict) -> dict:
    text = params.get("Body") or ""
    try:
        n = min(int(params.get("NumMedia") or 0), 10)
    except ValueError:
        n = 0
    notes = [_attachment_note(params.get(f"MediaContentType{i}") or "file") for i in range(n)]
    return {"id": params.get("MessageSid"), "number": (params.get("From") or "").removeprefix("whatsapp:"),
            "text": "\n".join(x for x in [text, *notes] if x), "name": params.get("ProfileName")}


# ─── outbound ────────────────────────────────────────────────────────────────
def _meta_error(r: httpx.Response) -> str:
    try:
        err = r.json().get("error") or {}
    except ValueError:
        err = {}
    code = err.get("code")
    if code in _META_CODES:
        return _META_CODES[code]
    detail = (err.get("error_data") or {}).get("details") or err.get("message") or ""
    return f"Meta error {code or r.status_code}: {detail[:300]}".strip()


def _twilio_error(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        body = {}
    code = body.get("code")
    if code in _TWILIO_CODES:
        return _TWILIO_CODES[code]
    return f"Twilio error {code or r.status_code}: {(body.get('message') or '')[:300]}".strip()


def _twilio_auth(ch) -> tuple:
    return (ch.twilio_account_sid or "", decrypt_secret(ch.twilio_auth_token) or "")


def _request(method: str, url: str, err, **kw) -> httpx.Response:
    try:
        r = httpx.request(method, url, timeout=_TIMEOUT, **kw)
    except httpx.HTTPError as e:
        raise WhatsAppError(f"Cannot reach the WhatsApp provider ({e.__class__.__name__}): "
                            "outbound HTTPS may be blocked.") from e
    if r.status_code >= 400:
        raise WhatsAppError(err(r))
    return r


def send(ch, number: str, text: str) -> Optional[str]:
    """Send one free-form text; returns the provider message id."""
    text = (text or "").strip()[:MAX_TEXT] or "(empty reply)"
    if ch.provider == "twilio":
        r = _request("POST", f"{TWILIO}/Accounts/{ch.twilio_account_sid}/Messages.json", _twilio_error,
                     auth=_twilio_auth(ch),
                     data={"From": f"whatsapp:{ch.sender_number}", "To": f"whatsapp:{number}", "Body": text})
        return r.json().get("sid")
    r = _request("POST", f"{META}/{ch.phone_number_id}/messages", _meta_error,
                 headers={"Authorization": f"Bearer {decrypt_secret(ch.access_token) or ''}"},
                 json={"messaging_product": "whatsapp", "recipient_type": "individual",
                       "to": number.lstrip("+"), "type": "text", "text": {"body": text}})
    return ((r.json().get("messages") or [{}])[0]).get("id")


def test(ch) -> dict:
    """Check the stored credentials with a harmless read. Never raises."""
    try:
        if ch.provider == "twilio":
            if not (ch.twilio_account_sid and ch.twilio_auth_token and ch.sender_number):
                return {"ok": False, "error": "Account SID, auth token and sender number are all required."}
            _request("GET", f"{TWILIO}/Accounts/{ch.twilio_account_sid}.json", _twilio_error, auth=_twilio_auth(ch))
            return {"ok": True}
        if not (ch.phone_number_id and ch.access_token and ch.app_secret and ch.verify_token):
            return {"ok": False, "error": "Phone number ID, access token, app secret and verify token are all required."}
        r = _request("GET", f"{META}/{ch.phone_number_id}", _meta_error,
                     headers={"Authorization": f"Bearer {decrypt_secret(ch.access_token) or ''}"},
                     params={"fields": "display_phone_number,verified_name"})
        return {"ok": True, "number": r.json().get("display_phone_number")}
    except WhatsAppError as e:
        return {"ok": False, "error": str(e)}
