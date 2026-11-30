"""Help Desk events → a channel on a connected collaboration tool (Microsoft Teams, Slack,
Webex, Mattermost, Rocket.Chat), through the platform connector framework: the
connection (credentials, webhook URL, default channel) is the IntegrationConnection the
admin set up under Integrations; this only chooses which events post to it.

Events: major incident declared / updated, a P1 ticket created, an SLA breach. Called from
tickets._emit after the operation committed. It never raises and never blocks the request:
the adapter is built on the request thread (decrypting credentials) and the post runs on a
short-lived thread, its result recorded on the post row. Logs carry ids and the error
class only, never the connection's credentials or webhook URL.
"""
from __future__ import annotations

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session, sessionmaker

from ...models import HDCollabPost, HDTicket, IntegrationConnection, get_db
from .audit import hd_audit
from .common import current_user_email, iso, require_settings_manage, require_settings_view, tenant_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native) — Channel posts"])

EVENTS = {
    "major_incident_declared": "Major incident declared",
    "major_incident_updated": "Major incident update",
    "p1_created": "P1 – Critical ticket created",
    "sla_breached": "SLA breached",
}
PROVIDERS = ("msteams", "slack", "webex", "mattermost", "rocketchat", "zulip")  # collab adapters that post messages


def is_p1(t: HDTicket) -> bool:
    p = getattr(t, "priority", None)
    return bool(p) and ((p.code or "").upper() == "P1" or p.rank == 1 or (p.level or "") == "Urgent")


def message_for(key: str, t) -> "CollabMessage":
    from ..connectors.base import CollabMessage
    base = (os.environ.get("HELPDESK_PORTAL_URL") or "").rstrip("/")
    prio = getattr(getattr(t, "priority", None), "name", None)
    facts = [f"{k}: {v}" for k, v in (("Priority", prio), ("Status", getattr(t, "status_category", None)),
                                      ("Assignee", getattr(t, "assigned_agent", None)),
                                      ("SLA", getattr(t, "agreement_status", None))) if v]
    return CollabMessage(title=f"{EVENTS.get(key, key)}: #{t.id} {t.subject or ''}"[:250],
                         body_markdown=" · ".join(facts) or "Open the ticket in CAIVA for details.",
                         severity="critical" if key != "major_incident_updated" else "warning",
                         link_url=f"{base}/helpdesk/tickets/{t.id}" if base and t.id else None)


def _adapter(db: Session, tid: int, connection_id: int):
    from ...services.connector_credentials import decrypt_credentials
    from ..connectors.registry import build_adapter
    conn = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id, IntegrationConnection.tenant_id == tid,
        IntegrationConnection.category == "collab").first()
    if conn is None or not conn.is_active or conn.integration_type not in PROVIDERS:
        raise LookupError("the connection is missing, inactive or not a messaging connection")
    return build_adapter(provider=conn.integration_type, console_url=conn.console_url,
                         credentials=decrypt_credentials(conn.encrypted_credentials) or {},
                         config=conn.provider_config or {},
                         oauth_tokens=decrypt_credentials(conn.oauth_tokens) or {})


def safe_error(exc: Exception) -> str:
    """What we store / return about a failed post: our own setup errors as written, else the
    HTTP status (or error class) only. An adapter's message can carry the service's response body."""
    from ..connectors.url_guard import UnsafeURL
    if isinstance(exc, (LookupError, UnsafeURL)):
        return str(exc)[:300]
    code = re.search(r"\b([1-5]\d\d)\b", str(exc))
    return (f"the channel answered HTTP {code.group(1)}" if code
            else f"the post could not be delivered ({type(exc).__name__})")


def deliver(adapter, channel_id: Optional[str], msg) -> tuple:
    """Post once. Returns (status, error)."""
    try:
        adapter.send_message(channel_id or "", msg)
        return "ok", None
    except Exception as exc:  # noqa: BLE001
        return "failed", safe_error(exc)


def _record(make_session, post_id: int, status: str, error: Optional[str]) -> None:
    s = make_session()
    try:
        p = s.get(HDCollabPost, post_id)
        if p:
            p.last_status, p.last_error, p.last_sent_at = status, error, datetime.utcnow()
            s.commit()
    finally:
        s.close()


def _run(make_session, post_id: int, adapter, channel_id, msg) -> None:
    status, error = deliver(adapter, channel_id, msg)
    if error:
        logger.warning("helpdesk collab post %s failed (%s)", post_id, error.split(":")[0][:60])
    try:
        _record(make_session, post_id, status, error)
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk collab post %s: recording result failed", post_id, exc_info=True)


_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="hd-collab-post")  # bounded: a burst of events queues


def _spawn(fn, *args) -> None:
    _POOL.submit(fn, *args)


def on_event(db: Session, tid: int, event: str, ticket) -> int:
    """Queue a post for every enabled channel subscribed to this event. Never raises."""
    try:
        key = "p1_created" if event == "ticket_created" and is_p1(ticket) else event
        if key not in EVENTS:
            return 0
        posts = [p for p in db.query(HDCollabPost).filter(HDCollabPost.tenant_id == tid,
                                                          HDCollabPost.enabled.is_(True)).all()
                 if key in (p.events or [])]
        if not posts:
            return 0
        msg, make_session, queued = message_for(key, ticket), sessionmaker(bind=db.get_bind()), 0
        for p in posts:
            try:
                adapter = _adapter(db, tid, p.connection_id)
            except Exception as exc:  # noqa: BLE001
                _record(make_session, p.id, "failed", safe_error(exc))
                continue
            _spawn(_run, make_session, p.id, adapter, p.channel_id, msg)
            queued += 1
        return queued
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk collab posts %s failed", event, exc_info=True)
        return 0


# ─── API ──────────────────────────────────────────────────────────────────────
class PostBody(BaseModel):
    connection_id: int
    # ids only (Slack C0.., Teams 19:..@thread.tacv2, Rocket.Chat #room): it can land in a Graph URL path
    channel_id: Optional[str] = Field(None, max_length=200, pattern=r"^[A-Za-z0-9@:._#-]*$")
    events: List[str] = Field(..., min_length=1, max_length=len(EVENTS))
    enabled: bool = True

    @field_validator("channel_id")
    @classmethod
    def _no_dot_dot(cls, v: Optional[str]) -> Optional[str]:
        if v and ".." in v:
            raise ValueError("channel id must not contain '..'")
        return v


def post_dict(p: HDCollabPost, names: dict) -> dict:
    c = names.get(p.connection_id) or {}
    return {"id": p.id, "connection_id": p.connection_id, "connection_name": c.get("name"),
            "provider": c.get("provider"), "channel_id": p.channel_id, "events": p.events or [],
            "enabled": bool(p.enabled), "last_status": p.last_status, "last_error": p.last_error,
            "last_sent_at": iso(p.last_sent_at)}


def _connections(db: Session, tid: int) -> dict:
    return {c.id: {"id": c.id, "name": c.connection_name, "provider": c.integration_type, "active": bool(c.is_active)}
            for c in db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tid,
                                                            IntegrationConnection.category == "collab",
                                                            IntegrationConnection.integration_type.in_(PROVIDERS))}


def _validate(db: Session, tid: int, b: PostBody) -> None:
    bad = sorted(set(b.events) - set(EVENTS))
    if bad:
        raise HTTPException(status_code=400, detail=f"unknown event(s): {', '.join(bad)}")
    if b.connection_id not in _connections(db, tid):
        raise HTTPException(status_code=400, detail="pick a connected Teams, Slack, Webex, Mattermost or Rocket.Chat connection")


def _get(db: Session, tid: int, pid: int) -> HDCollabPost:
    p = db.query(HDCollabPost).filter(HDCollabPost.id == pid, HDCollabPost.tenant_id == tid).first()
    if not p:
        raise HTTPException(status_code=404, detail="not found")
    return p


@router.get("/collab-posts")
def list_posts(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    names = _connections(db, tid)
    rows = db.query(HDCollabPost).filter(HDCollabPost.tenant_id == tid).order_by(HDCollabPost.id).all()
    return {"posts": [post_dict(p, names) for p in rows], "connections": list(names.values()),
            "events": [{"key": k, "label": v} for k, v in EVENTS.items()]}


@router.post("/collab-posts")
def create_post(body: PostBody, request: Request, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    _validate(db, tid, body)
    p = HDCollabPost(tenant_id=tid, connection_id=body.connection_id, channel_id=(body.channel_id or "").strip() or None,
                     events=sorted(set(body.events)), enabled=body.enabled)
    db.add(p)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.collab_post.create", entity="hd_collab_post",
             entity_id=p.id, after={"connection_id": p.connection_id, "events": p.events, "enabled": p.enabled},
             request=request)
    db.commit()
    return post_dict(p, _connections(db, tid))


@router.put("/collab-posts/{post_id}")
def update_post(post_id: int, body: PostBody, request: Request, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    p = _get(db, tid, post_id)
    _validate(db, tid, body)
    before = {"connection_id": p.connection_id, "events": p.events, "enabled": bool(p.enabled)}
    p.connection_id, p.channel_id = body.connection_id, (body.channel_id or "").strip() or None
    p.events, p.enabled = sorted(set(body.events)), body.enabled
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.collab_post.update", entity="hd_collab_post",
             entity_id=p.id, before=before,
             after={"connection_id": p.connection_id, "events": p.events, "enabled": p.enabled}, request=request)
    db.commit()
    return post_dict(p, _connections(db, tid))


@router.delete("/collab-posts/{post_id}")
def delete_post(post_id: int, request: Request, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    db.delete(_get(db, tid, post_id))
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.collab_post.delete", entity="hd_collab_post",
             entity_id=post_id, request=request)
    db.commit()
    return {"ok": True}


@router.post("/collab-posts/{post_id}/test")
def test_post(post_id: int, db: Session = Depends(get_db), _: bool = Depends(require_settings_manage)):
    """Send a test message now (synchronously) and record the result like a real post."""
    from ..connectors.base import CollabMessage
    tid = tenant_id(db)
    p = _get(db, tid, post_id)
    msg = CollabMessage(title="Test message from CAIVA Help Desk",
                        body_markdown="If you can read this, Help Desk events will post to this channel.")
    try:
        status, error = deliver(_adapter(db, tid, p.connection_id), p.channel_id, msg)
    except Exception as exc:  # noqa: BLE001
        status, error = "failed", safe_error(exc)
    p.last_status, p.last_error, p.last_sent_at = status, error, datetime.utcnow()
    db.commit()
    return {"status": status, "error": error}
