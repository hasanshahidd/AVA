"""Network monitoring API (IT Asset Inventory -> Network map): alarms, events, interfaces, maintenance, settings."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import alarms

router = APIRouter(prefix="/netmon", tags=["Network monitoring"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
_require_edit = require_tenant_permission("assets:asset_inventory:edit")      # work alarms, plan maintenance
_require_execute = require_tenant_permission("compliance:discover:execute")   # settings, poll now


def _tids(db: Session, user: GRCUser) -> List[int]:
    t = get_user_tenants(user, db)
    if not t:
        raise HTTPException(400, "Tenant context required")
    return t


def _who(user: GRCUser) -> str:
    return user.display_name or user.username or user.email


def _alarm(db: Session, user: GRCUser, alarm_id: int):
    from grc.models import NetAlarm
    a = db.get(NetAlarm, alarm_id)
    if a is None or a.tenant_id not in _tids(db, user):
        raise HTTPException(404, "Alarm not found")
    return a


def _names(db: Session, ids) -> Dict[int, Dict[str, Any]]:
    from grc.models import ITAsset
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {a.id: {"name": a.name, "ip": a.ip_address}
            for a in db.query(ITAsset.id, ITAsset.name, ITAsset.ip_address).filter(ITAsset.id.in_(ids)).all()}


# ─── alarms ──────────────────────────────────────────────────────────────────

@router.get("/alarms")
def list_alarms(state: str = Query("active", pattern="^(active|open|acknowledged|resolved|all)$"),
                severity: Optional[str] = None, asset_id: Optional[int] = None, q: Optional[str] = None,
                limit: int = Query(500, ge=1, le=2000), db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetAlarm
    qry = db.query(NetAlarm).filter(NetAlarm.tenant_id.in_(_tids(db, current_user)))
    if state == "active":
        qry = qry.filter(NetAlarm.state.in_(alarms.ACTIVE))
    elif state != "all":
        qry = qry.filter(NetAlarm.state == state)
    if severity:
        qry = qry.filter(NetAlarm.severity.in_(severity.split(",")))
    if asset_id:
        qry = qry.filter(NetAlarm.asset_id == asset_id)
    if q:
        qry = qry.filter(NetAlarm.title.ilike(f"%{q.strip()[:100]}%"))
    rows = qry.order_by(NetAlarm.last_seen.desc()).limit(limit).all()
    names = _names(db, [a.asset_id for a in rows])
    items = [{**alarms.serialise(a), "asset": names.get(a.asset_id)} for a in rows]
    items.sort(key=lambda x: (x["state"] == "resolved", alarms.SEV_RANK.get(x["severity"], 9), x["root_cause_id"] is not None))
    active = db.query(NetAlarm.severity, NetAlarm.root_cause_id, NetAlarm.state).filter(
        NetAlarm.tenant_id.in_(_tids(db, current_user)), NetAlarm.state.in_(alarms.ACTIVE)).all()
    causes = [r for r in active if not r.root_cause_id]          # symptoms of an upstream outage are counted apart
    summary = {s: sum(1 for r in causes if r.severity == s) for s in alarms.SEVERITIES}
    summary.update(active=len(causes), symptoms=len(active) - len(causes),
                   unacknowledged=sum(1 for r in causes if r.state == "open"))
    return {"items": items, "summary": summary, "in_maintenance": bool(alarms.active_windows(db, _tids(db, current_user)[0]))}


class Note(BaseModel):
    note: Optional[str] = Field(None, max_length=2000)


class AssignIn(BaseModel):
    user_id: Optional[int] = None


@router.post("/alarms/{alarm_id}/ack", dependencies=[Depends(_require_edit)])
def ack(alarm_id: int, body: Note, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    a = _alarm(db, current_user, alarm_id)
    try:
        alarms.acknowledge(db, a, _who(current_user), body.note)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return alarms.serialise(a)


@router.post("/alarms/{alarm_id}/resolve", dependencies=[Depends(_require_edit)])
def resolve(alarm_id: int, body: Note, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    a = _alarm(db, current_user, alarm_id)
    try:
        alarms.resolve(db, a, _who(current_user), body.note)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return alarms.serialise(a)


@router.post("/alarms/{alarm_id}/comment", dependencies=[Depends(_require_edit)])
def add_comment(alarm_id: int, body: Note, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    a = _alarm(db, current_user, alarm_id)
    try:
        alarms.comment(db, a, _who(current_user), body.note or "")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return alarms.serialise(a)


@router.post("/alarms/{alarm_id}/assign", dependencies=[Depends(_require_edit)])
def assign(alarm_id: int, body: AssignIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    a = _alarm(db, current_user, alarm_id)
    try:
        alarms.assign(db, a, body.user_id, _who(current_user))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return alarms.serialise(a)


@router.post("/alarms/{alarm_id}/ticket", dependencies=[Depends(_require_edit)])
def ticket(alarm_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    a = _alarm(db, current_user, alarm_id)
    try:
        name = alarms.open_ticket(db, a, _who(current_user))
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - Help Desk not set up / schema behind; details go to the log, not the UI
        db.rollback()
        import logging
        logging.getLogger(__name__).exception("netmon: Help Desk ticket for alarm %s failed", alarm_id)
        raise HTTPException(422, "Could not open a Help Desk ticket. Check that Help Desk can create tickets in this "
                                 "workspace (Help Desk → All tickets → New); the server log has the details.")
    return {"ticket": name, "alarm": alarms.serialise(a)}


@router.get("/assignees")
def assignees(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """People of this workspace an alarm can be assigned to."""
    from grc.models import GRCUser as U
    tids = set(_tids(db, current_user))
    out = []
    for u in db.query(U).filter(U.is_active.is_(True)).order_by(U.display_name, U.username).limit(500).all():
        if tids & set(get_user_tenants(u, db)):
            out.append({"id": u.id, "name": u.display_name or u.username, "email": u.email})
    return out


# ─── events (traps + syslog) ─────────────────────────────────────────────────

@router.get("/events")
def list_events(kind: Optional[str] = Query(None, pattern="^(trap|syslog)$"), severity: Optional[str] = None,
                asset_id: Optional[int] = None, q: Optional[str] = None, hours: int = Query(24, ge=1, le=24 * 30),
                limit: int = Query(500, ge=1, le=2000), db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetEvent
    qry = db.query(NetEvent).filter(NetEvent.tenant_id.in_(_tids(db, current_user)),
                                    NetEvent.ts >= datetime.utcnow() - timedelta(hours=hours))
    if kind:
        qry = qry.filter(NetEvent.kind == kind)
    if severity:
        qry = qry.filter(NetEvent.severity.in_(severity.split(",")))
    if asset_id:
        qry = qry.filter(NetEvent.asset_id == asset_id)
    if q:
        like = f"%{q.strip()[:100]}%"
        qry = qry.filter(NetEvent.message.ilike(like) | NetEvent.name.ilike(like) | NetEvent.source_ip.ilike(like))
    rows = qry.order_by(NetEvent.ts.desc()).limit(limit).all()
    names = _names(db, [e.asset_id for e in rows])
    return {"items": [{"id": e.id, "ts": e.ts.isoformat() + "Z", "kind": e.kind, "source_ip": e.source_ip, "asset_id": e.asset_id,
                       "asset": names.get(e.asset_id), "severity": e.severity, "name": e.name, "message": e.message,
                       "alarm_id": e.alarm_id} for e in rows]}


# ─── interfaces ──────────────────────────────────────────────────────────────

def _latest_rows(db: Session, tids: List[int], asset_id: Optional[int] = None):
    from sqlalchemy import func
    from grc.models import NetIfSample
    since = datetime.utcnow() - timedelta(minutes=30)       # a device not polled for 30 min shows no live numbers
    sub = db.query(NetIfSample.connection_id, NetIfSample.if_index, func.max(NetIfSample.id).label("mid")).filter(
        NetIfSample.tenant_id.in_(tids), NetIfSample.ts >= since)
    if asset_id:
        sub = sub.filter(NetIfSample.asset_id == asset_id)
    sub = sub.group_by(NetIfSample.connection_id, NetIfSample.if_index).subquery()
    return db.query(NetIfSample).join(sub, NetIfSample.id == sub.c.mid).all()


def _iface(r) -> Dict[str, Any]:
    return {"connection_id": r.connection_id, "asset_id": r.asset_id, "if_index": r.if_index, "if_name": r.if_name,
            "if_alias": r.if_alias, "admin_up": r.admin_up, "oper_up": r.oper_up, "speed_bps": r.speed_bps,
            "in_bps": r.in_bps, "out_bps": r.out_bps, "in_util": r.in_util, "out_util": r.out_util, "err_pct": r.err_pct,
            "ts": r.ts.isoformat() + "Z"}


@router.get("/interfaces")
def interfaces(asset_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    rows = _latest_rows(db, _tids(db, current_user), asset_id)
    rows.sort(key=lambda r: (not r.admin_up, -(max(r.in_util or 0, r.out_util or 0)), r.if_index))
    return {"items": [_iface(r) for r in rows]}


@router.get("/interfaces/series")
def series(connection_id: int, if_index: int, hours: int = Query(24, ge=1, le=24 * 731),
           db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Up to 24 h: 5-minute samples; up to 30 days: hourly averages; beyond: daily averages (`resolution` says which)."""
    from .rollup import if_series
    return if_series(db, _tids(db, current_user), connection_id, if_index, hours)


@router.get("/links")
def links(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Live load per map link: for each port named on a measured link, the latest utilization of that port."""
    rows = _latest_rows(db, _tids(db, current_user))
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        if r.asset_id and r.if_name:
            out[f"a{r.asset_id}|{alarms.if_key(r.if_name)}"] = {
                "util": max(r.in_util or 0, r.out_util or 0) if (r.in_util is not None or r.out_util is not None) else None,
                "in_bps": r.in_bps, "out_bps": r.out_bps, "err_pct": r.err_pct, "up": r.oper_up, "if_name": r.if_name}
    return {"ports": out}


# ─── maintenance ─────────────────────────────────────────────────────────────

class WindowIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    reason: Optional[str] = Field(None, max_length=2000)
    asset_ids: List[int] = Field(default_factory=list, max_length=2000)
    starts_at: datetime
    ends_at: datetime


def _win(w, names=None) -> Dict[str, Any]:
    now = datetime.utcnow()
    state = "ended" if w.ended_early_at or w.ends_at <= now else ("active" if w.starts_at <= now else "planned")
    return {"id": w.id, "name": w.name, "reason": w.reason, "asset_ids": w.asset_ids or [], "state": state,
            "assets": [names[i] | {"id": i} for i in (w.asset_ids or []) if names and i in names],
            "starts_at": w.starts_at.isoformat() + "Z", "ends_at": (w.ended_early_at or w.ends_at).isoformat() + "Z",
            "created_by": w.created_by}


@router.get("/maintenance")
def list_windows(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetMaintenance
    rows = (db.query(NetMaintenance).filter(NetMaintenance.tenant_id.in_(_tids(db, current_user)),
                                           NetMaintenance.ends_at >= datetime.utcnow() - timedelta(days=30))
            .order_by(NetMaintenance.starts_at.desc()).limit(200).all())
    names = _names(db, [i for w in rows for i in (w.asset_ids or [])])
    return {"items": [_win(w, names) for w in rows]}


@router.post("/maintenance", dependencies=[Depends(_require_edit)])
def create_window(body: WindowIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import ITAsset, NetMaintenance
    tid = _tids(db, current_user)[0]
    starts = body.starts_at.replace(tzinfo=None) if body.starts_at.tzinfo is None else \
        (body.starts_at - body.starts_at.utcoffset()).replace(tzinfo=None)
    ends = body.ends_at.replace(tzinfo=None) if body.ends_at.tzinfo is None else \
        (body.ends_at - body.ends_at.utcoffset()).replace(tzinfo=None)
    if ends <= starts:
        raise HTTPException(422, "The window must end after it starts")
    if ends - starts > timedelta(days=14):
        raise HTTPException(422, "A maintenance window can last at most 14 days")
    if ends <= datetime.utcnow():
        raise HTTPException(422, "The window has already ended")
    ids = sorted(set(body.asset_ids))
    if ids:
        found = {i for (i,) in db.query(ITAsset.id).filter(ITAsset.tenant_id == tid, ITAsset.id.in_(ids)).all()}
        if found != set(ids):
            raise HTTPException(422, "Some devices are not in this workspace's inventory")
    w = NetMaintenance(tenant_id=tid, name=body.name.strip(), reason=(body.reason or "").strip() or None, asset_ids=ids,
                       starts_at=starts, ends_at=ends, created_by=_who(current_user))
    db.add(w)
    db.commit()
    return _win(w, _names(db, ids))


@router.post("/maintenance/{window_id}/end", dependencies=[Depends(_require_edit)])
def end_window(window_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import NetMaintenance
    w = db.get(NetMaintenance, window_id)
    if w is None or w.tenant_id not in _tids(db, current_user):
        raise HTTPException(404, "Window not found")
    now = datetime.utcnow()
    if w.starts_at > now:
        db.delete(w)                     # never started: just drop it
        db.commit()
        return {"deleted": True}
    if not w.ended_early_at and w.ends_at > now:
        w.ended_early_at = now
        db.commit()
    return _win(w, _names(db, w.asset_ids or []))


# ─── settings / poll now ─────────────────────────────────────────────────────

@router.get("/settings")
def get_settings(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import IntegrationConnection, NetEvent, NetIfSample
    tid = _tids(db, current_user)[0]
    devices = db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tid,
                                                     IntegrationConnection.integration_type == "snmp_v2c",
                                                     IntegrationConnection.is_active.is_(True)).count()
    last_poll = db.query(NetIfSample.ts).filter(NetIfSample.tenant_id == tid).order_by(NetIfSample.id.desc()).first()
    last_event = db.query(NetEvent.ts).filter(NetEvent.tenant_id == tid).order_by(NetEvent.id.desc()).first()
    from grc.models import HDWhatsAppChannel
    from .channels import history
    wa = db.query(HDWhatsAppChannel.enabled).filter(HDWhatsAppChannel.tenant_id == tid).first()
    return {"settings": alarms.public_settings(alarms.settings(db, tid)), "devices": devices,
            "whatsapp_ready": bool(wa and wa[0]), "sent": history(db, tid),
            "last_poll": last_poll[0].isoformat() + "Z" if last_poll else None,
            "last_event": last_event[0].isoformat() + "Z" if last_event else None}


@router.put("/settings", dependencies=[Depends(_require_execute)])
def put_settings(body: Dict[str, Any], db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tids(db, current_user)[0]
    try:
        return alarms.save_settings(db, tid, body, _who(current_user))
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc))


class NotifyTest(BaseModel):
    channel: str = Field(..., pattern="^(emails|slack|teams|webhook|sms|telegram|whatsapp)$")
    notify: Optional[Dict[str, Any]] = None      # the form as it is now (not saved yet); masked secrets = the stored ones


@router.post("/notify/test", dependencies=[Depends(_require_execute)])
def notify_test(body: NotifyTest, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Send one test message on one channel, with the form's values (unsaved) or the saved ones."""
    from grc.modules.db_health.alerts import unmask
    from . import channels
    tid = _tids(db, current_user)[0]
    cfg = alarms.settings(db, tid)["notify"]
    if body.notify:
        try:
            cfg = channels.validate({**cfg, **channels.unmask(unmask(body.notify, cfg), cfg)})
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc))
        for k in ("slack", "teams", "webhook"):
            if cfg.get(k) and not str(cfg[k]).startswith("https://"):
                raise HTTPException(422, f"The {k} URL must start with https://")
    return alarms.send_test(db, tid, cfg, body.channel)


@router.post("/poll", dependencies=[Depends(_require_execute)])
def poll_now(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Poll every SNMP device of this workspace now (the schedule does it every 5 minutes)."""
    from .poller import poll_tenant
    return poll_tenant(db, _tids(db, current_user)[0])
