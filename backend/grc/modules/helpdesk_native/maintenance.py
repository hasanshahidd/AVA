"""Preventive maintenance (rfp-b): admin-defined recurring tickets.

A schedule = a ticket template (process, subject, description, checklist, team, CI,
priority, category) + a recurrence, evaluated in UTC:

  daily      every day at time_of_day
  weekly     on `weekdays` ("0,2,4", Mon=0) at time_of_day
  monthly    on day_of_month N at time_of_day (a short month uses its last day)
  interval   every interval_days days counted from start_date, at time_of_day
  cron       a 5-field cron expression "m h dom mon dow" (dow 0/7 = Sunday; *, a-b, a,b, */n)

The beat task (grc/tasks/helpdesk_maintenance.py, every 5 min) calls run_due: each
enabled schedule whose next_run_at is due creates ONE ticket for that occurrence. The
grc_hd_maintenance_run ledger has a unique (schedule_id, occurrence_at) key, so a re-run
or a second worker cannot create it twice. Occurrences missed while the scheduler was
down collapse into one ticket; next_run_at then jumps past now. Tickets are raised by
"maintenance:<schedule id>", which the list/detail Source shows as "Preventive maintenance",
and the schedule's team (lead + members) gets a bell.

All endpoints are Help Desk admin (helpdesk:settings:manage).
"""
from __future__ import annotations

import calendar
import html
import logging
from datetime import date, datetime, time, timedelta
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDConfigurationItem, HDMaintenanceRun, HDMaintenanceSchedule, HDTicketPriority, Team, get_db,
)
from ...routers.auth_router import require_auth
from . import tickets
from .audit import hd_audit
from .html_sanitize import RICH_MAX, clean_rich, is_html, sanitize_html  # ui-polish
from .common import iso, require_settings_manage, tenant_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/helpdesk", tags=["Help Desk (maintenance)"])

RAISER_PREFIX = "maintenance:"
CATEGORY_FIELD = {"incident": "incident_category_id", "problem": "problem_category_id",
                  "change": "change_category_id"}
_SCAN_DAYS = 800  # > 2 years: covers every recurrence incl. "Feb 29" style crons


# ─── recurrence ──────────────────────────────────────────────────────────────
def _cron_field(spec: str, lo: int, hi: int) -> set:
    out = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, st = part.split("/", 1)
            step = int(st)
            if step < 1:
                raise ValueError
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
        if a < lo or b > hi or a > b:
            raise ValueError
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr: str) -> dict:
    f = (expr or "").split()
    if len(f) != 5:
        raise ValueError("cron needs 5 fields: minute hour day-of-month month weekday")
    try:
        dow = {d % 7 for d in _cron_field(f[4], 0, 7)}
        return {"min": sorted(_cron_field(f[0], 0, 59)), "hour": sorted(_cron_field(f[1], 0, 23)),
                "dom": _cron_field(f[2], 1, 31), "mon": _cron_field(f[3], 1, 12), "dow": dow,
                "dom_any": f[2] == "*", "dow_any": f[4] == "*"}
    except ValueError:
        raise ValueError(f"Invalid cron expression {expr!r}.")


def _hm(s: Optional[str]) -> time:
    try:
        h, m = (int(x) for x in (s or "").split(":"))
        return time(h, m)
    except (ValueError, TypeError):
        raise ValueError("time_of_day must be HH:MM.")


def _day_matches(s, d: date, cron: Optional[dict]) -> bool:
    r = s.recurrence
    if r == "daily":
        return True
    if r == "weekly":
        return d.weekday() in {int(x) for x in (s.weekdays or "").split(",") if x != ""}
    if r == "monthly":
        return d.day == min(int(s.day_of_month), calendar.monthrange(d.year, d.month)[1])
    if r == "interval":
        return (d - s.start_date.date()).days % int(s.interval_days) == 0
    if d.month not in cron["mon"]:
        return False
    dom_ok, dow_ok = d.day in cron["dom"], (d.weekday() + 1) % 7 in cron["dow"]
    if cron["dom_any"] or cron["dow_any"]:
        return dom_ok and dow_ok
    return dom_ok or dow_ok   # both restricted: cron matches either


def next_occurrence(s, after: datetime) -> Optional[datetime]:
    """First occurrence strictly after `after`, not before start_date and on or before the
    end_date's day. None when the schedule has finished."""
    cron = parse_cron(s.cron) if s.recurrence == "cron" else None
    d = max(s.start_date.date(), after.date())
    for _ in range(_SCAN_DAYS):
        if s.end_date and d > s.end_date.date():
            return None
        if _day_matches(s, d, cron):
            times = ([time(h, m) for h in cron["hour"] for m in cron["min"]] if cron else [_hm(s.time_of_day)])
            for t in times:
                at = datetime.combine(d, t)
                if at > after and at >= s.start_date:
                    return at
        d += timedelta(days=1)
    return None


def upcoming(s, after: datetime, n: int = 3) -> List[datetime]:
    out = []
    while len(out) < n:
        nxt = next_occurrence(s, out[-1] if out else after)
        if not nxt:
            break
        out.append(nxt)
    return out


# ─── firing ──────────────────────────────────────────────────────────────────
def _description(s: HDMaintenanceSchedule, occ: datetime) -> str:
    parts = [f"<p><em>Preventive maintenance: {html.escape(s.name)} ({occ:%d %b %Y %H:%M} UTC)</em></p>"]
    if s.description:  # editor HTML (sanitized on save) or an older plain-text description
        parts.append(sanitize_html(s.description) if is_html(s.description)
                     else "<p>" + html.escape(s.description).replace("\n", "<br>") + "</p>")
    items = [ln.strip() for ln in (s.checklist or "").splitlines() if ln.strip()]
    if items:
        parts.append("<p><strong>Checklist</strong></p><ul>"
                     + "".join(f"<li>{html.escape(i)}</li>" for i in items) + "</ul>")
    return "".join(parts)


def _fire(db: Session, tid: int, s: HDMaintenanceSchedule, occ: datetime, manual: bool = False) -> Optional[int]:
    """Create the occurrence's ticket once. None when the ledger already has it."""
    run = HDMaintenanceRun(tenant_id=tid, schedule_id=s.id, occurrence_at=occ, manual=manual)
    db.add(run)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return None
    sid, team_id, name, subject = s.id, s.team_id, s.name, s.subject
    payload = {"process": s.process, "subject": s.subject, "description": _description(s, occ),
               "agent_group_id": s.team_id, "ci_id": s.ci_id, "priority_id": s.priority_id}
    if s.category_id and s.process in CATEGORY_FIELD:
        payload[CATEGORY_FIELD[s.process]] = s.category_id
    # create_ticket commits: the ledger row and the ticket land in the same transaction
    res = tickets.create_ticket(db, tid, payload, raised_by=f"{RAISER_PREFIX}{sid}")
    tk_id = int(res["name"])
    run.ticket_id = tk_id
    s.last_run_at = occ
    if team_id:
        from grc.modules.contracts.service import owner_user_ids  # lazy: contracts imports helpdesk
        from .notify import notify_users
        notify_users(db, tid, subject=f"Preventive maintenance ticket #{tk_id}: {subject}",
                     message=f"Schedule '{name}' created ticket #{tk_id}.",
                     user_ids=owner_user_ids(db, tid, "team", team_id), ticket_id=tk_id, send_email=False)
    db.commit()
    return tk_id


def _schedule(db: Session, tid: int, sid: int) -> Optional[HDMaintenanceSchedule]:
    return db.query(HDMaintenanceSchedule).filter(
        HDMaintenanceSchedule.id == sid, HDMaintenanceSchedule.tenant_id == tid).first()


def run_due(db: Session, now: Optional[datetime] = None) -> int:
    """Beat entry point for one tenant DB. Returns tickets created."""
    tid = tenant_id(db)
    now = now or datetime.utcnow()
    ids = [i for (i,) in db.query(HDMaintenanceSchedule.id).filter(
        HDMaintenanceSchedule.tenant_id == tid, HDMaintenanceSchedule.enabled.is_(True),
        HDMaintenanceSchedule.next_run_at.isnot(None), HDMaintenanceSchedule.next_run_at <= now)]
    created = 0
    for sid in ids:
        s = _schedule(db, tid, sid)
        if s is None:       # deleted meanwhile
            continue
        occ = s.next_run_at
        try:
            created += 1 if _fire(db, tid, s, occ) else 0
        except Exception:  # noqa: BLE001 — one bad template must not stop the others
            db.rollback()
            logger.exception("maintenance: schedule %s occurrence %s failed; skipped", sid, occ)
        s = _schedule(db, tid, sid)
        if s is None:
            continue
        s.next_run_at = next_occurrence(s, now)   # past now: missed occurrences collapse into this one
        db.commit()
    return created


# ─── API ─────────────────────────────────────────────────────────────────────
class ScheduleBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    enabled: bool = True
    process: str = Field("service_request", max_length=20)
    subject: str = Field(..., min_length=1, max_length=300)
    description: Optional[str] = Field(None, max_length=RICH_MAX)
    checklist: Optional[str] = Field(None, max_length=10000)
    team_id: Optional[int] = None
    ci_id: Optional[int] = None
    priority_id: Optional[int] = None
    category_id: Optional[int] = None
    recurrence: Literal["daily", "weekly", "monthly", "interval", "cron"]
    weekdays: Optional[List[int]] = None
    day_of_month: Optional[int] = Field(None, ge=1, le=31)
    interval_days: Optional[int] = Field(None, ge=1, le=365)
    cron: Optional[str] = Field(None, max_length=120)
    time_of_day: str = Field("09:00", max_length=5)
    start_date: datetime
    end_date: Optional[datetime] = None


def _exists(db: Session, model, tid: int, rid: Optional[int], what: str) -> None:
    if rid is not None and not db.query(model.id).filter(model.id == rid, model.tenant_id == tid).first():
        raise HTTPException(status_code=400, detail=f"Unknown {what} {rid}.")


def _clean(db: Session, tid: int, b: ScheduleBody) -> dict:
    from .masters import _PROCESS_CATEGORY_MODELS
    process = b.process.strip().lower()
    if process not in tickets.PROCESSES:
        raise HTTPException(status_code=400, detail=f"Unknown process {process!r}.")
    _exists(db, Team, tid, b.team_id, "team")
    _exists(db, HDConfigurationItem, tid, b.ci_id, "CI")
    _exists(db, HDTicketPriority, tid, b.priority_id, "priority")
    if b.category_id is not None:
        if process not in _PROCESS_CATEGORY_MODELS:
            raise HTTPException(status_code=400, detail=f"A {process} ticket has no category list.")
        _exists(db, _PROCESS_CATEGORY_MODELS[process], tid, b.category_id, "category")
    if b.end_date and b.end_date < b.start_date:
        raise HTTPException(status_code=400, detail="end_date is before start_date.")
    data = b.model_dump()
    data["process"] = process
    data["description"] = clean_rich(b.description)
    data["weekdays"] = None
    try:
        _hm(b.time_of_day)
        if b.recurrence == "weekly":
            days = sorted({int(d) for d in (b.weekdays or [])})
            if not days or days[0] < 0 or days[-1] > 6:
                raise ValueError("Pick at least one weekday (0=Mon … 6=Sun).")
            data["weekdays"] = ",".join(str(d) for d in days)
        if b.recurrence == "monthly" and not b.day_of_month:
            raise ValueError("day_of_month is required for a monthly schedule.")
        if b.recurrence == "interval" and not b.interval_days:
            raise ValueError("interval_days is required for an every-N-days schedule.")
        if b.recurrence == "cron":
            parse_cron(b.cron or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return data


def _out(s: HDMaintenanceSchedule, last_ticket: Optional[int], now: datetime) -> dict:
    out = {c: getattr(s, c) for c in ("id", "name", "enabled", "process", "subject", "description", "checklist",
                                      "team_id", "ci_id", "priority_id", "category_id", "recurrence",
                                      "day_of_month", "interval_days", "cron", "time_of_day")}
    out["weekdays"] = [int(x) for x in (s.weekdays or "").split(",") if x != ""]
    for c in ("start_date", "end_date", "next_run_at", "last_run_at"):
        out[c] = iso(getattr(s, c))
    out["upcoming"] = [iso(t) for t in upcoming(s, now)] if s.enabled else []
    out["last_ticket_id"] = last_ticket
    return out


def _save(db: Session, s: HDMaintenanceSchedule, data: dict) -> None:
    for k, v in data.items():
        setattr(s, k, v)
    s.next_run_at = next_occurrence(s, datetime.utcnow())


@router.get("/maintenance")
def list_schedules(db: Session = Depends(get_db), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    rows = db.query(HDMaintenanceSchedule).filter(HDMaintenanceSchedule.tenant_id == tid).order_by(
        HDMaintenanceSchedule.name).all()
    last = dict(db.query(HDMaintenanceRun.schedule_id, func.max(HDMaintenanceRun.ticket_id))
                .filter(HDMaintenanceRun.tenant_id == tid).group_by(HDMaintenanceRun.schedule_id).all())
    now = datetime.utcnow()
    return {"schedules": [_out(s, last.get(s.id), now) for s in rows]}


@router.get("/maintenance/options")
def schedule_options(db: Session = Depends(get_db), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    return {
        "processes": sorted(tickets.PROCESSES),
        "teams": [{"id": i, "name": n} for i, n in db.query(Team.id, Team.name)
                  .filter(Team.tenant_id == tid, Team.is_active.is_(True)).order_by(Team.name)],
        "priorities": [{"id": i, "name": n or lv} for i, n, lv in
                       db.query(HDTicketPriority.id, HDTicketPriority.name, HDTicketPriority.level)
                       .filter(HDTicketPriority.tenant_id == tid, HDTicketPriority.disabled.isnot(True))],
        "cis": [{"id": i, "name": f"{c} · {n}"} for i, c, n in
                db.query(HDConfigurationItem.id, HDConfigurationItem.code, HDConfigurationItem.name)
                .filter(HDConfigurationItem.tenant_id == tid).order_by(HDConfigurationItem.name).limit(2000)],
    }


@router.post("/maintenance")
def create_schedule(body: ScheduleBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    s = HDMaintenanceSchedule(tenant_id=tid, created_by=user.email)
    _save(db, s, _clean(db, tid, body))
    db.add(s)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="maintenance.create", entity="maintenance_schedule",
             entity_id=s.id, after={"recurrence": s.recurrence, "process": s.process, "team_id": s.team_id})
    db.commit()
    return {"ok": True, "id": s.id}


@router.put("/maintenance/{sid}")
def update_schedule(sid: int, body: ScheduleBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    s = _schedule(db, tid, sid)
    if not s:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    before = {"recurrence": s.recurrence, "enabled": s.enabled, "team_id": s.team_id}
    _save(db, s, _clean(db, tid, body))
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="maintenance.update", entity="maintenance_schedule",
             entity_id=s.id, before=before, after={"recurrence": s.recurrence, "enabled": s.enabled, "team_id": s.team_id})
    db.commit()
    return {"ok": True, "id": s.id}


@router.delete("/maintenance/{sid}")
def delete_schedule(sid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    s = _schedule(db, tid, sid)
    if not s:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    db.query(HDMaintenanceRun).filter(HDMaintenanceRun.tenant_id == tid, HDMaintenanceRun.schedule_id == sid).delete(
        synchronize_session=False)
    db.delete(s)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="maintenance.delete", entity="maintenance_schedule",
             entity_id=sid, before={"recurrence": s.recurrence})
    db.commit()
    return {"ok": True}


@router.post("/maintenance/{sid}/run")
def run_now(sid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
            _: bool = Depends(require_settings_manage)):
    """Create this schedule's ticket now (an extra, manual occurrence; next_run_at is unchanged)."""
    tid = tenant_id(db)
    s = _schedule(db, tid, sid)
    if not s:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    tk = _fire(db, tid, s, datetime.utcnow().replace(microsecond=0), manual=True)
    if not tk:
        raise HTTPException(status_code=409, detail="Already run this second; try again.")
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="maintenance.run_now", entity="maintenance_schedule",
             entity_id=sid, after={"ticket_id": tk})
    db.commit()
    return {"ok": True, "ticket": str(tk)}
