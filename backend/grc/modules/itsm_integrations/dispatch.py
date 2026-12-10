"""Outbound Help Desk webhooks (P5): generic signed JSON, or a Microsoft Teams channel card.

emit(db, tid, event, ticket) is called by the Help Desk after a ticket operation has
committed. It never raises and never blocks the request: each delivery runs on a
short-lived thread with its own DB session and a 5-second timeout, and its result is
recorded on the webhook row (last_status / last_error / last_sent_at).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from sqlalchemy.orm import Session, sessionmaker

from grc.crypto import decrypt_secret, encrypt_secret
from grc.modules.connectors import guarded_http as requests  # SSRF guard + pinned connect, as connectors use
from grc.modules.connectors.url_guard import UnsafeURL

from .models import ItsmWebhook

logger = logging.getLogger(__name__)

EVENTS = ("ticket_created", "ticket_assigned", "status_changed", "ticket_resolved", "reply_added", "sla_breached",
          "major_incident_declared", "major_incident_updated",
          "ticket_updated", "change_approved", "problem_known_error")  # r18-api (appended: old subscriptions unchanged)
KINDS = ("generic", "teams")
TIMEOUT = 5


def _now() -> datetime:
    return datetime.utcnow()


# ── CRUD ────────────────────────────────────────────────────────────────────

def _check_url(url: str) -> str:
    url = (url or "").strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("url must be a full http(s) address.")
    return url


def _check_events(events: Any) -> List[str]:
    ev = sorted({str(e) for e in (events or [])})
    bad = [e for e in ev if e not in EVENTS]
    if bad or not ev:
        raise ValueError(f"events must be one or more of {', '.join(EVENTS)}.")
    return ev


def _view(w: ItsmWebhook) -> dict:
    url = decrypt_secret(w.url_enc) or ""
    p = urlparse(url)
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {"id": w.id, "name": w.name, "kind": w.kind, "target": f"{p.scheme}://{p.netloc}", "events": w.events or [],
            "enabled": bool(w.enabled), "last_status": w.last_status, "last_error": w.last_error,
            "last_sent_at": iso(w.last_sent_at), "created_at": iso(w.created_at)}


def list_webhooks(db: Session, tid: int) -> List[dict]:
    return [_view(w) for w in db.query(ItsmWebhook).filter(ItsmWebhook.tenant_id == tid).order_by(ItsmWebhook.id)]


def _url_in(data: Dict[str, Any]) -> Optional[str]:
    # The API field is `secret_url` so the audit trail redacts it (a Teams URL is a bearer secret).
    return data.get("secret_url") or data.get("url")


def create_webhook(db: Session, tid: int, data: Dict[str, Any], user: Optional[str]) -> Tuple[dict, Optional[str]]:
    """Returns (view, secret). The HMAC secret of a generic webhook is shown once."""
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("name is required.")
    kind = str(data.get("kind") or "generic").lower()
    if kind not in KINDS:
        raise ValueError("kind must be generic or teams.")
    secret = None if kind == "teams" else secrets.token_urlsafe(32)
    w = ItsmWebhook(tenant_id=tid, name=name[:120], kind=kind, url_enc=encrypt_secret(_check_url(_url_in(data))),
                    secret_enc=encrypt_secret(secret) if secret else None, events=_check_events(data.get("events")),
                    enabled=bool(data.get("enabled", True)), created_by=user)
    db.add(w)
    db.commit()
    return _view(w), secret


def update_webhook(db: Session, tid: int, wid: int, data: Dict[str, Any]) -> dict:
    w = _get(db, tid, wid)
    if "name" in data and (data["name"] or "").strip():
        w.name = data["name"].strip()[:120]
    if _url_in(data):
        w.url_enc = encrypt_secret(_check_url(_url_in(data)))
    if "events" in data:
        w.events = _check_events(data["events"])
    if "enabled" in data:
        w.enabled = bool(data["enabled"])
    db.commit()
    return _view(w)


def delete_webhook(db: Session, tid: int, wid: int) -> None:
    db.delete(_get(db, tid, wid))
    db.commit()


def _get(db: Session, tid: int, wid: int) -> ItsmWebhook:
    w = db.query(ItsmWebhook).filter(ItsmWebhook.id == wid, ItsmWebhook.tenant_id == tid).first()
    if not w:
        raise LookupError("Webhook not found.")
    return w


# ── payloads ────────────────────────────────────────────────────────────────

def ticket_summary(ticket) -> dict:
    base = (os.environ.get("HELPDESK_PORTAL_URL") or "").rstrip("/")
    prio = getattr(getattr(ticket, "priority", None), "name", None)
    return {"id": ticket.id, "subject": ticket.subject, "process": ticket.process,
            "status": ticket.status_category, "priority": prio, "assigned_agent": ticket.assigned_agent,
            "team_id": ticket.agent_group_id, "sla": ticket.agreement_status,
            "url": f"{base}/helpdesk/tickets/{ticket.id}" if base else None}


_TITLE = {"ticket_created": "New ticket", "ticket_assigned": "Ticket assigned", "status_changed": "Status changed",
          "ticket_resolved": "Ticket resolved", "reply_added": "New reply", "sla_breached": "SLA breached",
          "major_incident_declared": "Major incident declared", "major_incident_updated": "Major incident update",
          "ticket_updated": "Ticket updated", "change_approved": "Change approved",
          "problem_known_error": "Known error recorded",
          "test": "Test message from CAIVA Help Desk"}


def teams_card(event: str, t: dict) -> dict:
    facts = [{"title": k, "value": str(v)} for k, v in (
        ("Ticket", f"#{t.get('id')}"), ("Priority", t.get("priority")), ("Status", t.get("status")),
        ("Assignee", t.get("assigned_agent")), ("SLA", t.get("sla"))) if v]
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
            "body": [{"type": "TextBlock", "text": _TITLE.get(event, event), "weight": "Bolder", "size": "Medium"},
                     {"type": "TextBlock", "text": t.get("subject") or "", "wrap": True},
                     {"type": "FactSet", "facts": facts}]}
    if t.get("url"):
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open ticket", "url": t["url"]}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}


def build_request(w: ItsmWebhook, event: str, t: dict) -> Tuple[str, bytes, dict]:
    url = decrypt_secret(w.url_enc)
    if w.kind == "teams":
        body = json.dumps(teams_card(event, t)).encode()
        return url, body, {"Content-Type": "application/json"}
    body = json.dumps({"event": event, "sent_at": _now().isoformat() + "Z", "ticket": t}).encode()
    headers = {"Content-Type": "application/json", "X-CAIVA-Event": event}
    secret = decrypt_secret(w.secret_enc)
    if secret:
        headers["X-CAIVA-Signature"] = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return url, body, headers


# ── delivery ────────────────────────────────────────────────────────────────

def deliver(w: ItsmWebhook, event: str, t: dict) -> Tuple[str, Optional[str]]:
    """POST once. Returns (status, error). The error is a short status line, never the remote body
    or the exception text (either can echo the URL, and a Teams URL is a bearer secret)."""
    try:
        url, body, headers = build_request(w, event, t)
        r = requests.post(url, data=body, headers=headers, timeout=TIMEOUT, allow_redirects=False)
        ok = 200 <= r.status_code < 300
        return f"HTTP {r.status_code}", None if ok else f"the endpoint answered HTTP {r.status_code} {r.reason or ''}".strip()[:120]
    except UnsafeURL as exc:
        return "blocked", str(exc)[:300]
    except Exception as exc:  # noqa: BLE001
        return "failed", f"could not be delivered ({type(exc).__name__})"


def _record(make_session, wid: int, status: str, error: Optional[str]) -> None:
    s = make_session()
    try:
        w = s.get(ItsmWebhook, wid)
        if w:
            w.last_status, w.last_error, w.last_sent_at = status, error, _now()
            s.commit()
    finally:
        s.close()


def _run(make_session, wid: int, event: str, t: dict) -> None:
    s = make_session()
    try:
        w = s.get(ItsmWebhook, wid)
        if not w or not w.enabled:
            return
        s.expunge(w)
    finally:
        s.close()
    status, error = deliver(w, event, t)
    try:
        _record(make_session, wid, status, error)
    except Exception:  # noqa: BLE001
        logger.warning("itsm webhook %s: recording result failed", wid, exc_info=True)


def emit(db: Session, tid: int, event: str, ticket, **_kw) -> int:
    """Queue deliveries for every enabled webhook subscribed to `event`. Never raises."""
    try:
        hooks = [w.id for w in db.query(ItsmWebhook.id, ItsmWebhook.events)
                 .filter(ItsmWebhook.tenant_id == tid, ItsmWebhook.enabled.is_(True))
                 if event in (w.events or [])]
        if not hooks:
            return 0
        t = ticket_summary(ticket)
        make_session = sessionmaker(bind=db.get_bind())
        for wid in hooks:
            threading.Thread(target=_run, args=(make_session, wid, event, t), daemon=True).start()
        return len(hooks)
    except Exception:  # noqa: BLE001
        logger.warning("itsm webhook emit %s failed", event, exc_info=True)
        return 0


def send_test(db: Session, tid: int, wid: int) -> dict:
    """Synchronous test delivery (admin button), recorded like a real one."""
    w = _get(db, tid, wid)
    t = {"id": 0, "subject": "Webhook test: if you can read this, CAIVA can reach this endpoint.",
         "process": "incident", "status": "Open", "priority": "P3 – Medium", "assigned_agent": None,
         "team_id": None, "sla": None, "url": None}
    status, error = deliver(w, "test", t)
    w.last_status, w.last_error, w.last_sent_at = status, error, _now()
    db.commit()
    return {"status": status, "error": error}
