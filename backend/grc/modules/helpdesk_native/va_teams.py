"""Microsoft Teams adapter for the virtual agent (r18): a Bot Framework activity in, the reply out.

  POST /helpdesk/teams/messages   the bot's messaging endpoint (public; the tenant comes from the subdomain like
                                  every unauthenticated route). 404 "not connected" until an admin switches the
                                  Teams bot on with the bot's Microsoft App ID (Settings → Portal → Virtual agent).

Every call must carry the Bot Connector's JWT, checked per Microsoft's Bot Framework rules: RS256, signed by a key
from the Bot Framework OpenID key set, issuer https://api.botframework.com, audience = this bot's App ID, within
its lifetime (5 minutes' clock skew), the key endorsed for the activity's channel, and the token's serviceUrl equal
to the activity's. Anything else is 401 before the message is read.

The reply goes back in the HTTP response (Bot Framework "expectReplies" shape: {"activities": [...]}). Nothing is
posted to Microsoft and nothing is registered there: proactively posting into Teams would need the bot's client
secret and an outbound call, which this build does not make. A Teams user has no verified CAIVA identity here, so
the bot answers from portal-visible help articles only; it never lists or raises requests (it links to the portal).
"""
from __future__ import annotations

import logging
import time
from typing import Optional

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ...models import HDVAConversation, get_db
from . import virtual_agent
from .common import tenant_id
from .settings import _get_or_create

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/helpdesk/teams", tags=["Help Desk virtual agent (Teams)"])

KEYS_URL = "https://login.botframework.com/v1/.well-known/keys"
ISSUER = "https://api.botframework.com"
SKEW_S = 300
KEYS_TTL_S = 24 * 3600
_keys: dict = {"at": 0.0, "keys": []}


def _key_set() -> list:
    """The Bot Framework signing keys (raw JWKs, with their ``endorsements``), cached for a day."""
    if not _keys["keys"] or time.monotonic() - _keys["at"] > KEYS_TTL_S:
        _keys["keys"] = jwt.PyJWKClient(KEYS_URL, timeout=10).fetch_data().get("keys") or []
        _keys["at"] = time.monotonic()
    return _keys["keys"]


def verify(token: str, app_id: str, activity: dict) -> dict:
    """The token's claims, or HTTPException 401."""
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        raw = next((k for k in _key_set() if k.get("kid") == kid), None)
        if raw is None:
            raise HTTPException(status_code=401, detail="Unknown signing key")
        claims = jwt.decode(token, jwt.PyJWK(raw).key, algorithms=["RS256"], audience=app_id, issuer=ISSUER,
                            leeway=SKEW_S, options={"require": ["exp", "iss", "aud"]})
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — any token, key-fetch or signature problem is a refusal
        logger.info("va_teams: token refused: %s", type(exc).__name__)
        raise HTTPException(status_code=401, detail="Invalid Bot Framework token") from exc
    endorsed = raw.get("endorsements")
    if endorsed is not None and activity.get("channelId") not in endorsed:
        raise HTTPException(status_code=401, detail="Signing key not endorsed for this channel")
    if claims.get("serviceUrl") and claims["serviceUrl"] != activity.get("serviceUrl"):
        raise HTTPException(status_code=401, detail="serviceUrl mismatch")
    return claims


def _portal_url(request: Request, path: str) -> str:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return f"https://{host}{path}" if host else path


def _text(reply: dict, request: Request) -> str:
    lines = [reply["text"]]
    lines += [f"- [{c['title']}]({_portal_url(request, c['url'])})" for c in reply["citations"]]
    lines.append(f"Need more help? Raise a request on the portal: {_portal_url(request, '/helpdesk/portal')}")
    return "\n\n".join(lines)


@router.post("/messages")
async def r_messages(request: Request, db: Session = Depends(get_db)):
    tid = tenant_id(db)
    s = _get_or_create(db, tid)
    if not (s.teams_bot_enabled and s.teams_app_id) or s.va_enabled is False:
        raise HTTPException(status_code=404, detail="The Teams bot is not connected")
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bot Framework token")
    try:
        activity = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Not a Bot Framework activity") from exc
    if not isinstance(activity, dict):
        raise HTTPException(status_code=400, detail="Not a Bot Framework activity")
    verify(auth[7:].strip(), s.teams_app_id, activity)
    text = str(activity.get("text") or "").strip()[:2000]
    if activity.get("type") != "message" or not text:
        return {"activities": []}
    sender = activity.get("from") or {}
    who: Optional[str] = str(sender.get("aadObjectId") or sender.get("id") or "")[:120] or None
    reply = virtual_agent.answer(db, tid, text, f"{tid}:teams:{who}", email=None)
    convo = (db.query(HDVAConversation).filter_by(tenant_id=tid, channel="teams", teams_user=who)
             .order_by(HDVAConversation.updated_at.desc()).first()) if who else None
    virtual_agent.record(db, tid, s, convo, text, reply, channel="teams", teams_user=who)
    return {"activities": [{
        "type": "message", "text": _text(reply, request), "textFormat": "markdown",
        "replyToId": activity.get("id"), "conversation": activity.get("conversation"),
        "from": activity.get("recipient"), "recipient": sender, "channelId": activity.get("channelId"),
    }]}

