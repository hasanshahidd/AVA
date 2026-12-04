"""Extra notification channels for network alarms: SMS (Twilio or a generic gateway URL), Telegram, WhatsApp.

Settings live in the tenant's netmon settings under notify.sms / notify.telegram / notify.whatsapp_to.
- Secrets (Twilio auth token, gateway URL with its key, Telegram bot token) are never served back in clear:
  `mask` replaces them, `unmask` keeps the stored value when the masked text comes back unchanged.
- SMS are short (<= 160 characters) and limited per tenant per hour (sms.max_per_hour): during an alarm storm
  the rest is logged as suppressed and one summary text goes out once the hour has room again.
- WhatsApp reuses the Help Desk WhatsApp channel (Help Desk -> Settings -> Channels): same sender, same
  credentials. Meta only delivers free-form text inside its 24-hour window; outside it the send fails and is logged.
Every outbound call goes through the guarded HTTP layer (SSRF-safe, pinned), except WhatsApp, which is the
Help Desk integration's own fixed-host client.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SMS_MAX = 160
TWILIO = "https://api.twilio.com/2010-04-01"
TELEGRAM = "https://api.telegram.org"
TIMEOUT = 15

SMS_DEFAULT = {"provider": "", "to": [], "twilio_sid": "", "twilio_token": "", "twilio_from": "", "gateway_url": "",
               "max_per_hour": 10}
TELEGRAM_DEFAULT = {"bot_token": "", "chat_id": ""}
SECRETS = {"sms": ("twilio_token", "gateway_url"), "telegram": ("bot_token",)}

E164 = re.compile(r"^\+[1-9]\d{6,14}$")
TWILIO_SID = re.compile(r"^AC[0-9a-fA-F]{32}$")
TWILIO_TOKEN = re.compile(r"^[0-9a-fA-F]{32}$")
TG_TOKEN = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,64}$")
TG_CHAT = re.compile(r"^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31})$")


class ChannelError(Exception):
    """A send failed; the message is safe to show (never contains a token or the gateway URL)."""


# ─── settings: defaults, masking, validation ─────────────────────────────────

def with_defaults(notify: Dict[str, Any]) -> Dict[str, Any]:
    n = dict(notify)
    n["sms"] = {**SMS_DEFAULT, **(n.get("sms") or {})}
    n["telegram"] = {**TELEGRAM_DEFAULT, **(n.get("telegram") or {})}
    n["whatsapp_to"] = list(n.get("whatsapp_to") or [])
    return n


def _mask_one(key: str, value: Optional[str]) -> Optional[str]:
    if not value:
        return value
    if key == "gateway_url":
        from grc.modules.db_health.alerts import mask_url
        return mask_url(value)
    return "••••" + value[-4:] if len(value) > 12 else "••••"


def mask(notify: Dict[str, Any]) -> Dict[str, Any]:
    n = with_defaults(notify)
    for ch, keys in SECRETS.items():
        n[ch] = {k: (_mask_one(k, v) if k in keys else v) for k, v in n[ch].items()}
    return n


def unmask(new: Dict[str, Any], old: Dict[str, Any]) -> Dict[str, Any]:
    """A masked secret sent back unchanged means "keep the stored one"; a blank one clears it."""
    out = dict(new)
    old = with_defaults(old)
    for ch, keys in SECRETS.items():
        if not isinstance(new.get(ch), dict):
            continue
        cur = {**old[ch], **new[ch]}
        for k in keys:
            if cur.get(k) and cur[k] == _mask_one(k, old[ch].get(k)):
                cur[k] = old[ch][k]
        out[ch] = cur
    return out


def _phones(values: Any, label: str) -> List[str]:
    out = []
    for v in values or []:
        v = re.sub(r"[\s().-]", "", str(v))
        if not E164.match(v):
            raise ValueError(f"{label}: \"{v}\" is not a phone number in international format, like +966501234567")
        out.append(v)
    if len(out) > 20:
        raise ValueError(f"{label}: at most 20 numbers")
    return sorted(set(out), key=out.index)


def validate(notify: Dict[str, Any]) -> Dict[str, Any]:
    """Normalised notify settings for the new channels. ValueError with a plain-language reason."""
    n = with_defaults(notify)
    sms = dict(n["sms"])
    sms["to"] = _phones(sms.get("to"), "SMS numbers")
    try:
        sms["max_per_hour"] = int(10 if sms.get("max_per_hour") in (None, "") else sms["max_per_hour"])
    except (TypeError, ValueError):
        raise ValueError("SMS per hour must be a whole number") from None
    if not 1 <= sms["max_per_hour"] <= 200:
        raise ValueError("SMS per hour must be between 1 and 200")
    p = sms.get("provider") or ""
    if p not in ("", "twilio", "gateway"):
        raise ValueError("SMS provider must be Twilio or an SMS gateway URL")
    if p and not sms["to"]:
        raise ValueError("Add at least one phone number to send SMS to")
    if p == "twilio":
        sms["twilio_sid"] = (sms.get("twilio_sid") or "").strip()
        sms["twilio_token"] = (sms.get("twilio_token") or "").strip()
        if not TWILIO_SID.match(sms["twilio_sid"]):
            raise ValueError("The Twilio Account SID starts with AC followed by 32 letters and digits")
        if not TWILIO_TOKEN.match(sms["twilio_token"]):
            raise ValueError("The Twilio auth token is 32 letters and digits (Twilio Console → Account info)")
        sms["twilio_from"] = _phones([sms.get("twilio_from")], "Twilio sender number")[0] if sms.get("twilio_from") else ""
        if not sms["twilio_from"]:
            raise ValueError("Enter the Twilio number the SMS are sent from, like +15551234567")
    if p == "gateway":
        url = (sms.get("gateway_url") or "").strip()
        if not url.startswith("https://"):
            raise ValueError("The SMS gateway URL must start with https://")
        if "{to}" not in url or "{text}" not in url:
            raise ValueError("The SMS gateway URL must contain {to} and {text} where the number and the message go")
        sms["gateway_url"] = url
    n["sms"] = sms
    tg = {k: (str(v or "").strip()) for k, v in n["telegram"].items()}
    if tg["bot_token"] or tg["chat_id"]:
        if not TG_TOKEN.match(tg["bot_token"]):
            raise ValueError("The Telegram bot token looks like 123456789:ABC… (from @BotFather)")
        if not TG_CHAT.match(tg["chat_id"]):
            raise ValueError("The Telegram chat ID is a number (groups start with -) or a @channelname")
    n["telegram"] = tg
    n["whatsapp_to"] = _phones(n["whatsapp_to"], "WhatsApp numbers")
    return n


def configured(notify: Dict[str, Any]) -> List[str]:
    n = with_defaults(notify)
    return [ch for ch, on in (("sms", n["sms"].get("provider") and n["sms"].get("to")),
                              ("telegram", n["telegram"].get("bot_token") and n["telegram"].get("chat_id")),
                              ("whatsapp", n["whatsapp_to"])) if on]


# ─── message text ────────────────────────────────────────────────────────────

def link(alarm_id: Optional[int] = None) -> str:
    """Deep link into the Alarms view; empty when the server does not know its public address."""
    import os
    base = (os.getenv("FRONTEND_BASE_URL") or "").strip().rstrip("/")
    if not base:
        return ""
    return f"{base}/assets?tab=network&nv=alarms" + (f"&alarm={alarm_id}" if alarm_id else "")


def sms_text(verb: str, severity: str, title: str, alarm_id: Optional[int] = None) -> str:
    """'CAIVA ALARM CRITICAL: access-sw-03 not answering <link>', never longer than one SMS."""
    head = f"CAIVA {verb} {severity.upper()}: "
    url = link(alarm_id)
    room = SMS_MAX - len(head) - (len(url) + 1 if url else 0)
    if room < 20:                      # a very long public URL: keep the problem, drop the link
        url, room = "", SMS_MAX - len(head)
    t = " ".join((title or "").split())
    t = t if len(t) <= room else t[: room - 1] + "…"
    return (head + t + (" " + url if url else ""))[:SMS_MAX]


# ─── senders ─────────────────────────────────────────────────────────────────

def _http(method: str, url: str, what: str, **kw):
    from grc.modules.connectors import guarded_http as requests
    try:
        r = requests.request(method, url, timeout=TIMEOUT, allow_redirects=False, **kw)
    except Exception as exc:  # noqa: BLE001 - the exception text can carry the URL (and its token): name the type only
        raise ChannelError(f"Could not reach {what} ({type(exc).__name__}). Check that CAIVA may connect out over HTTPS.") from None
    return r


def _json(r) -> Dict[str, Any]:
    try:
        body = r.json()
        return body if isinstance(body, dict) else {}
    except ValueError:
        return {}


def twilio_sms(sms: Dict[str, Any], to: str, text: str) -> None:
    r = _http("POST", f"{TWILIO}/Accounts/{sms['twilio_sid']}/Messages.json", "Twilio",
              auth=(sms["twilio_sid"], sms["twilio_token"]), data={"From": sms["twilio_from"], "To": to, "Body": text})
    if r.status_code >= 300:
        b = _json(r)
        if r.status_code in (401, 403) or b.get("code") == 20003:
            raise ChannelError("Twilio did not accept the Account SID / auth token.")
        raise ChannelError(f"Twilio refused the message (error {b.get('code') or r.status_code}): {str(b.get('message') or '')[:160]}")


def gateway_sms(sms: Dict[str, Any], to: str, text: str) -> None:
    url = sms["gateway_url"].replace("{to}", quote(to, safe="")).replace("{text}", quote(text, safe=""))
    r = _http("GET", url, "the SMS gateway")
    if r.status_code >= 300:
        raise ChannelError(f"The SMS gateway answered HTTP {r.status_code}.")


def telegram(tg: Dict[str, Any], text: str) -> None:
    r = _http("POST", f"{TELEGRAM}/bot{tg['bot_token']}/sendMessage", "Telegram",
              json={"chat_id": tg["chat_id"], "text": text[:4000], "disable_web_page_preview": True})
    if r.status_code >= 300:
        d = str(_json(r).get("description") or "")
        if r.status_code == 401:
            raise ChannelError("Telegram did not accept the bot token: copy it again from @BotFather.")
        if "chat not found" in d.lower():
            raise ChannelError("Telegram cannot find that chat: add the bot to the group or channel first.")
        raise ChannelError(f"Telegram refused the message (HTTP {r.status_code}): {d[:160]}")


def whatsapp(db: Session, tid: int, numbers: List[str], text: str) -> None:
    from grc.models import HDWhatsAppChannel
    from grc.modules.helpdesk_native import whatsapp as wa
    ch = db.query(HDWhatsAppChannel).filter(HDWhatsAppChannel.tenant_id == tid).first()
    if ch is None or not ch.enabled:
        raise ChannelError("WhatsApp is not connected: set it up in Help Desk → Settings → Channels first.")
    errors = []
    for n in numbers:
        try:
            wa.send(ch, n, text)
        except wa.WhatsAppError as exc:
            errors.append(str(exc)[:200])
    if errors:
        raise ChannelError(errors[0])


# ─── SMS rate limit + log ────────────────────────────────────────────────────

def _log(db: Session, tid: int, channel: str, kind: str, alarm_id: Optional[int], err: Optional[str], now: datetime) -> None:
    from grc.models import NetNotifyLog
    db.add(NetNotifyLog(tenant_id=tid, ts=now, channel=channel, kind=kind, alarm_id=alarm_id, ok=err is None,
                        error=(err or None) and err[:300]))
    db.flush()


def sent_last_hour(db: Session, tid: int, now: datetime) -> int:
    from grc.models import NetNotifyLog
    return db.query(NetNotifyLog).filter(NetNotifyLog.tenant_id == tid, NetNotifyLog.channel == "sms",
                                         NetNotifyLog.kind.in_(("alarm", "summary")),
                                         NetNotifyLog.ts > now - timedelta(hours=1)).count()


def _send_sms(sms: Dict[str, Any], text: str) -> None:
    fn = twilio_sms if sms["provider"] == "twilio" else gateway_sms
    errors = []
    for to in sms["to"]:
        try:
            fn(sms, to, text)
        except ChannelError as exc:
            errors.append(str(exc))
    if errors:
        raise ChannelError(errors[0])


def send(db: Session, tid: int, notify: Dict[str, Any], *, text: str, sms: str, alarm_id: Optional[int] = None,
         only: Optional[str] = None, test: bool = False, now: Optional[datetime] = None) -> Dict[str, str]:
    """Send on SMS / Telegram / WhatsApp (or only one of them). Returns {channel: safe error} for failures.
    SMS beyond the hourly limit are logged as suppressed, not sent (a test message is never suppressed)."""
    now = now or datetime.utcnow()
    n = with_defaults(notify)
    errors: Dict[str, str] = {}
    for ch in configured(n):
        if only and ch != only:
            continue
        kind = "test" if test else "alarm"
        if ch == "sms" and not test and sent_last_hour(db, tid, now) >= int(n["sms"]["max_per_hour"]):
            _log(db, tid, "sms", "suppressed", alarm_id, None, now)
            continue
        try:
            if ch == "sms":
                _send_sms(n["sms"], sms)
            elif ch == "telegram":
                telegram(n["telegram"], text)
            else:
                whatsapp(db, tid, n["whatsapp_to"], text)
            _log(db, tid, ch, kind, alarm_id, None, now)
        except ChannelError as exc:
            errors[ch] = str(exc)
            _log(db, tid, ch, kind, alarm_id, str(exc), now)
        except Exception as exc:  # noqa: BLE001 - never let a channel break the poller; keep the text out of the UI
            logger.exception("network alarm %s notification failed", ch)
            errors[ch] = f"Sending failed ({type(exc).__name__}); the server log has the details."
            _log(db, tid, ch, kind, alarm_id, errors[ch], now)
    return errors


def flush_sms_summary(db: Session, tid: int, notify: Dict[str, Any], now: Optional[datetime] = None) -> int:
    """Once the hourly limit has room again: one SMS saying how many alarms were not texted. Returns that count."""
    from grc.models import NetNotifyLog
    now = now or datetime.utcnow()
    n = with_defaults(notify)
    if "sms" not in configured(n):
        return 0
    rows = db.query(NetNotifyLog).filter(NetNotifyLog.tenant_id == tid, NetNotifyLog.channel == "sms",
                                         NetNotifyLog.kind == "suppressed", NetNotifyLog.summarised.is_(False)).all()
    if not rows or sent_last_hour(db, tid, now) >= int(n["sms"]["max_per_hour"]):
        return 0
    since = min(r.ts for r in rows)
    url = link()
    text = (f"CAIVA: {len(rows)} more network alarm message{'s' if len(rows) != 1 else ''} since {since:%H:%M} UTC were not "
            f"texted (limit {n['sms']['max_per_hour']} SMS/hour). See Alarms in CAIVA" + (f" {url}" if url else "."))[:SMS_MAX]
    for r in rows:
        r.summarised = True
    try:
        _send_sms(n["sms"], text)
        _log(db, tid, "sms", "summary", None, None, now)
    except ChannelError as exc:
        _log(db, tid, "sms", "summary", None, str(exc), now)
    return len(rows)


def history(db: Session, tid: int, limit: int = 20) -> List[Dict[str, Any]]:
    from grc.models import NetNotifyLog
    rows = (db.query(NetNotifyLog).filter(NetNotifyLog.tenant_id == tid).order_by(NetNotifyLog.id.desc()).limit(limit).all())
    return [{"ts": r.ts.isoformat() + "Z", "channel": r.channel, "kind": r.kind, "alarm_id": r.alarm_id, "ok": r.ok,
             "error": r.error} for r in rows]
