"""My notification settings + the daily digest.

Each agent picks, per Help Desk event (notify.EVENTS), whether it reaches them as a bell
notification, an email, both, or neither; notify_users applies the choice. Locked events
(approval requested, SLA breached) always keep at least one channel on.

The optional daily digest is one email at the agent's chosen hour in the tenant's time
zone (the SLA time zone, sla._sla_tz): their open assigned tickets, the at-risk ones
(a pre-breach SLA warning fired) and the breaches of the last 24 hours. It goes through
the Help Desk outgoing mailbox (SMTP or Microsoft Graph, via mail.send) and is skipped
when there is no mailbox, when Help Desk email is switched off, or when there is
nothing to report. `digest_last_sent_on` makes it once a day even if the beat repeats.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ...models import GRCUser, HDEscalationFiring, HDNotifyPref, HDTicket, get_db
from ...routers.auth_router import require_auth
from . import notify
from .audit import hd_audit
from .common import require_view, tenant_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native) — My notifications"])

DIGEST_LIST_CAP = 25  # tickets listed per digest section; the count still shows the total


def _pref(db: Session, tid: int, uid: int) -> Optional[HDNotifyPref]:
    return db.query(HDNotifyPref).filter(HDNotifyPref.tenant_id == tid, HDNotifyPref.user_id == uid).first()


def _tz_name() -> str:
    from .sla import _sla_tz
    tz = _sla_tz()
    return getattr(tz, "key", None) or str(tz)


# ─── digest ───────────────────────────────────────────────────────────────────
def _row(t: HDTicket) -> dict:
    return {"name": str(t.id), "subject": t.subject, "priority": (t.priority.name or t.priority.level) if t.priority else None,
            "status": t.status.label_agent if t.status else None,
            "resolution_by": t.resolution_by.isoformat() if t.resolution_by else None}


def build_digest(db: Session, tid: int, email: str, now: Optional[datetime] = None) -> dict:
    """The agent's digest content (also the Preview button)."""
    from .sla_watch import at_risk_ids
    now = now or datetime.utcnow()
    mine = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, func.lower(HDTicket.assigned_agent) == email.strip().lower(),
                    or_(HDTicket.is_merged.is_(None), HDTicket.is_merged.is_(False)))
            .order_by(HDTicket.resolution_by.is_(None), HDTicket.resolution_by, HDTicket.id))
    open_ = mine.filter(or_(HDTicket.status_category.is_(None), HDTicket.status_category != "Resolved")).all()
    risky = at_risk_ids(db, tid)
    at_risk = [t for t in open_ if t.id in risky and t.agreement_status != "Failed"]
    breached_ids = {i for (i,) in db.query(HDEscalationFiring.ticket_id).filter(
        HDEscalationFiring.tenant_id == tid, HDEscalationFiring.key == "breach",
        HDEscalationFiring.created_at >= now - timedelta(hours=24)).all()}
    breached = mine.filter(HDTicket.id.in_(breached_ids)).all() if breached_ids else []
    return {s: {"count": len(rows), "tickets": [_row(t) for t in rows[:DIGEST_LIST_CAP]]}
            for s, rows in (("open", open_), ("at_risk", at_risk), ("breached", breached))}


_SECTIONS = (("breached", "SLA breaches in the last 24 hours"), ("at_risk", "At risk of breaching"),
             ("open", "Your open tickets"))


def render_digest(d: dict) -> str:
    from .mail import _portal_url
    out = ["<p>Your Help Desk summary for today.</p>"]
    for key, title in _SECTIONS:
        sec = d[key]
        out.append(f"<h3>{html.escape(title)} ({sec['count']})</h3>")
        if not sec["tickets"]:
            out.append("<p>None.</p>")
            continue
        items = "".join(
            f'<li><a href="{html.escape(_portal_url("/helpdesk/tickets/" + t["name"]))}">#{t["name"]}</a> '
            f'{html.escape(t["subject"] or "")}' + (f' ({html.escape(t["priority"])})' if t["priority"] else "")
            + "</li>" for t in sec["tickets"])
        more = sec["count"] - len(sec["tickets"])
        out.append(f"<ul>{items}</ul>" + (f"<p>…and {more} more.</p>" if more > 0 else ""))
    out.append('<p style="color:#64748B">Change or stop this email in Help Desk → My notifications.</p>')
    return "".join(out)


def run_digests(db: Session, now: Optional[datetime] = None) -> int:
    """Beat entry: send every digest due this hour (tenant time). Returns how many were sent."""
    from . import mail
    from .sla import _sla_tz
    tid = tenant_id(db)
    if tid is None or not notify._email_enabled(db, tid) or mail._default_outgoing(db, tid) is None:
        return 0  # no mailbox / email switched off: nothing to send through
    now = now or datetime.utcnow()
    local = now.replace(tzinfo=timezone.utc).astimezone(_sla_tz())
    due = (db.query(HDNotifyPref, GRCUser.email)
           .join(GRCUser, GRCUser.id == HDNotifyPref.user_id)
           .filter(HDNotifyPref.tenant_id == tid, HDNotifyPref.digest_enabled.is_(True),
                   HDNotifyPref.digest_hour == local.hour,
                   or_(HDNotifyPref.digest_last_sent_on.is_(None), HDNotifyPref.digest_last_sent_on != local.date()))
           .all())
    sent = 0
    for pref, email in due:
        try:
            d = build_digest(db, tid, email or "", now)
            pref.digest_last_sent_on = local.date()  # once a day, even on a quiet day
            if email and any(d[k]["count"] for k in d):
                r = mail.send(db, tid, [email], f"Help Desk daily digest: {d['open']['count']} open, "
                              f"{d['at_risk']['count']} at risk, {d['breached']['count']} breached",
                              render_digest(d), headers={"X-Auto-Generated": "hd-digest"})
                sent += 1 if r.get("sent") else 0
            db.commit()
        except Exception:  # noqa: BLE001 — one agent's digest must not stop the others
            db.rollback()
            logger.warning("helpdesk digest failed user=%s", pref.user_id, exc_info=True)
    return sent


# ─── API ──────────────────────────────────────────────────────────────────────
class Channels(BaseModel):
    bell: bool
    email: bool


class PrefsBody(BaseModel):
    prefs: Dict[str, Channels] = Field(default_factory=dict)
    digest_enabled: bool = False
    digest_hour: int = Field(8, ge=0, le=23)


def _view(db: Session, tid: int, p: Optional[HDNotifyPref]) -> dict:
    from . import mail
    merged = notify.merged_prefs(p.prefs if p else None)
    return {
        "events": [{"key": k, "label": e["label"], "locked": bool(e.get("locked")),
                    "default": {"bell": e["bell"], "email": e["email"]}, **merged[k]}
                   for k, e in notify.EVENTS.items()],
        "digest_enabled": bool(p.digest_enabled) if p else False,
        "digest_hour": p.digest_hour if p else 8,
        "timezone": _tz_name(),
        "mailbox_configured": mail._default_outgoing(db, tid) is not None,
        "email_enabled": notify._email_enabled(db, tid),
    }


@router.get("/my-notifications")
def get_my_notifications(user: GRCUser = Depends(require_auth), db: Session = Depends(get_db),
                         _: bool = Depends(require_view)):
    tid = tenant_id(db)
    return _view(db, tid, _pref(db, tid, user.id))


@router.put("/my-notifications")
def put_my_notifications(body: PrefsBody, request: Request, user: GRCUser = Depends(require_auth),
                         db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    unknown = sorted(set(body.prefs) - set(notify.EVENTS))
    if unknown:
        raise HTTPException(status_code=400, detail=f"unknown event(s): {', '.join(unknown)}")
    for k, ch in body.prefs.items():
        if notify.EVENTS[k].get("locked") and not (ch.bell or ch.email):
            raise HTTPException(status_code=400,
                                detail=f"'{notify.EVENTS[k]['label']}' must keep the bell or email on")
    p = _pref(db, tid, user.id)
    if p is None:
        p = HDNotifyPref(tenant_id=tid, user_id=user.id)
        db.add(p)
    before = {"prefs": dict(p.prefs or {}), "digest_enabled": bool(p.digest_enabled), "digest_hour": p.digest_hour}
    # store only what differs from the default, so a later default change still reaches untouched events
    p.prefs = {k: ch.model_dump() for k, ch in body.prefs.items() if ch.model_dump() != notify._defaults(k)}
    p.digest_enabled, p.digest_hour = body.digest_enabled, body.digest_hour
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="helpdesk.notify_pref.update",
             entity="hd_notify_pref", entity_id=p.id, before=before,
             after={"prefs": p.prefs, "digest_enabled": p.digest_enabled, "digest_hour": p.digest_hour},
             request=request)
    db.commit()
    return _view(db, tid, p)


@router.get("/my-notifications/digest-preview")
def digest_preview(user: GRCUser = Depends(require_auth), db: Session = Depends(get_db),
                   _: bool = Depends(require_view)):
    """What today's digest would contain for the signed-in agent (sends nothing)."""
    return build_digest(db, tenant_id(db), user.email or "")
