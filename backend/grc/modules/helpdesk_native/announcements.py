"""Portal announcements (r15): a dismissible banner on the requester portal home.

Admin (Settings → Portal → Announcements):
  GET    /helpdesk/announcements          every announcement with its state (settings:view)
  POST   /helpdesk/announcements          create (settings:manage)
  PUT    /helpdesk/announcements/{id}     edit (settings:manage)
  DELETE /helpdesk/announcements/{id}     delete (settings:manage)
Requester:
  GET  /helpdesk/portal/announcements               the active ones for the caller, minus the ones they closed
  POST /helpdesk/portal/announcements/{id}/dismiss  close one banner for the caller (every device)

Active = starts_at <= now < ends_at (naive UTC, like every Help Desk time). Audience: no department =
everyone; a department = requesters whose user profile department matches its name or code (case-insensitive).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ...models import GRCUser, HDAnnouncement, HDAnnouncementDismissal, HDDepartment, get_db
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .common import iso, require_requester, require_settings_manage, require_settings_view, tenant_id
from .html_sanitize import clean_rich, html_to_text

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (portal announcements)"])

SEVERITIES = ("info", "warning", "outage")
BODY_MAX = 2000  # visible text of the "short rich text"
PORTAL_LIMIT = 5


def _utc(dt: datetime) -> datetime:
    """Naive UTC: an aware value is converted, a naive one is taken as UTC already."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def state_of(a: HDAnnouncement, now: datetime) -> str:
    if now < a.starts_at:
        return "scheduled"
    return "active" if now < a.ends_at else "ended"


def _dept_names(db: Session, tid: int) -> dict:
    return {d.id: d.name for d in db.query(HDDepartment).filter(HDDepartment.tenant_id == tid)}


def _row(a: HDAnnouncement, now: datetime, depts: dict) -> dict:
    return {"id": a.id, "title": a.title, "body": a.body or "", "severity": a.severity,
            "starts_at": iso(a.starts_at), "ends_at": iso(a.ends_at), "state": state_of(a, now),
            "department_id": a.department_id,
            "audience": depts.get(a.department_id, "Department removed") if a.department_id else "Everyone",
            "created_by": a.created_by, "updated_at": iso(a.updated_at)}


class AnnouncementIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    body: Optional[str] = Field(None, max_length=20000)  # HTML; the visible-text limit is checked below
    severity: Literal["info", "warning", "outage"] = "info"
    starts_at: datetime
    ends_at: datetime
    department_id: Optional[int] = None


def _clean(db: Session, tid: int, body: AnnouncementIn) -> dict:
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Give the announcement a title.")
    start, end = _utc(body.starts_at), _utc(body.ends_at)
    if end <= start:
        raise HTTPException(status_code=400, detail="The end time must be after the start time.")
    text = clean_rich((body.body or "").strip()) or ""
    if len(html_to_text(text, force=True).strip()) > BODY_MAX:
        raise HTTPException(status_code=400, detail=f"Keep the message under {BODY_MAX} characters.")
    if body.department_id is not None and not db.query(HDDepartment.id).filter(
            HDDepartment.id == body.department_id, HDDepartment.tenant_id == tid).first():
        raise HTTPException(status_code=400, detail="That department does not exist.")
    return {"title": title, "body": text or None, "severity": body.severity, "starts_at": start, "ends_at": end,
            "department_id": body.department_id}


def _get(db: Session, tid: int, aid: int) -> HDAnnouncement:
    a = db.query(HDAnnouncement).filter(HDAnnouncement.id == aid, HDAnnouncement.tenant_id == tid).first()
    if not a:
        raise HTTPException(status_code=404, detail="Announcement not found")
    return a


def _audit_view(v: dict) -> dict:
    return {k: (iso(x) if isinstance(x, datetime) else x) for k, x in v.items() if k != "body"}


# ── admin ─────────────────────────────────────────────────────────────────────
@router.get("/announcements", description="Every portal announcement with its state")
def list_announcements(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid, now = tenant_id(db), datetime.utcnow()
    depts = _dept_names(db, tid)
    rows = (db.query(HDAnnouncement).filter(HDAnnouncement.tenant_id == tid)
            .order_by(HDAnnouncement.starts_at.desc(), HDAnnouncement.id.desc()).all())
    return {"announcements": [_row(a, now, depts) for a in rows]}


@router.post("/announcements", status_code=201, description="Create a portal announcement")
def create_announcement(body: AnnouncementIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                        _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    v = _clean(db, tid, body)
    a = HDAnnouncement(tenant_id=tid, created_by=user.email, updated_by=user.email, **v)
    db.add(a)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="announcement.create", entity="announcement",
             entity_id=a.id, after=_audit_view(v))
    db.commit()
    return {"ok": True, "id": a.id}


@router.put("/announcements/{aid}", description="Edit a portal announcement")
def update_announcement(aid: int, body: AnnouncementIn, db: Session = Depends(get_db),
                        user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    a = _get(db, tid, aid)
    v = _clean(db, tid, body)
    before = _audit_view({k: getattr(a, k) for k in v})
    for k, x in v.items():
        setattr(a, k, x)
    a.updated_by = user.email
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="announcement.update", entity="announcement",
             entity_id=a.id, before=before, after=_audit_view(v))
    db.commit()
    return {"ok": True}


@router.delete("/announcements/{aid}", description="Delete a portal announcement")
def delete_announcement(aid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                        _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    a = _get(db, tid, aid)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="announcement.delete", entity="announcement",
             entity_id=a.id, before={"title": a.title, "severity": a.severity}, after={})
    db.query(HDAnnouncementDismissal).filter(HDAnnouncementDismissal.announcement_id == a.id).delete()
    db.delete(a)
    db.commit()
    return {"ok": True}


# ── requester ─────────────────────────────────────────────────────────────────
def _user_department_ids(db: Session, tid: int, user: GRCUser) -> set:
    dept = (getattr(user, "department", None) or "").strip().lower()
    if not dept:
        return set()
    return {d for (d,) in db.query(HDDepartment.id).filter(
        HDDepartment.tenant_id == tid,
        or_(func.lower(HDDepartment.name) == dept, func.lower(HDDepartment.code) == dept))}


def active_for(db: Session, tid: int, user: GRCUser, now: Optional[datetime] = None) -> list:
    """The announcements `user` should see now: active, for their audience, not closed by them.
    Outage first, then warning, then info; newest first within a severity."""
    now = now or datetime.utcnow()
    q = db.query(HDAnnouncement).filter(HDAnnouncement.tenant_id == tid, HDAnnouncement.starts_at <= now,
                                        HDAnnouncement.ends_at > now)
    depts = _user_department_ids(db, tid, user)
    q = q.filter(or_(HDAnnouncement.department_id.is_(None), HDAnnouncement.department_id.in_(depts or {-1})))
    closed = {aid for (aid,) in db.query(HDAnnouncementDismissal.announcement_id).filter(
        HDAnnouncementDismissal.tenant_id == tid,
        func.lower(HDAnnouncementDismissal.user_email) == (user.email or "").lower())}
    rows = [a for a in q.all() if a.id not in closed]
    rows.sort(key=lambda a: (-SEVERITIES.index(a.severity) if a.severity in SEVERITIES else 0, -a.starts_at.timestamp()))
    return rows[:PORTAL_LIMIT]


@router.get("/portal/announcements", description="The active announcements for the signed-in requester")
def portal_announcements(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                         _: bool = Depends(require_requester)):
    tid = tenant_id(db)
    return {"announcements": [{"id": a.id, "title": a.title, "body": a.body or "", "severity": a.severity,
                               "ends_at": iso(a.ends_at)} for a in active_for(db, tid, user)]}


@router.post("/portal/announcements/{aid}/dismiss", description="Close one announcement banner for the caller")
def dismiss_announcement(aid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                         _: bool = Depends(require_requester)):
    tid = tenant_id(db)
    _get(db, tid, aid)
    email = (user.email or "").strip().lower()
    if not db.query(HDAnnouncementDismissal.id).filter(HDAnnouncementDismissal.announcement_id == aid,
                                                       func.lower(HDAnnouncementDismissal.user_email) == email).first():
        db.add(HDAnnouncementDismissal(tenant_id=tid, announcement_id=aid, user_email=email))
        db.commit()
    return {"ok": True}
