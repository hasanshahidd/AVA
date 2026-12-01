"""OLA and underpinning-contract clocks (r18, Halo row 42).

An OLA is a support team's internal target: respond within N minutes and finish its part within M minutes,
per priority, on a business calendar (an SLA policy's working hours + holiday list, or round the clock).
An underpinning contract (UC) is a supplier contract carrying the same two targets; a ticket the contract
covers (contracts.service._covering: the ticket's asset, customer or department) runs a UC clock.

Each stretch of a ticket with one team / one supplier is a leg (grc_hd_ola_leg):
  * starts when the ticket lands on a team that has an OLA target (or a UC starts covering it);
  * pauses on the SLA's own hold rule (status category Paused, or a pending approval / a change before
    implementation: sla._approval_paused); held business seconds push the dues out, as total_hold_time does;
  * responds at the first agent reply after it started;
  * stops when the ticket leaves the team (reassigned / escalated), is resolved or merged, and is then judged
    met or breached once. A ticket can have many legs.
Business time is the SLA engine's own math (sla._calc_time / sla._calc_elapsed_time), never a copy.

One before_flush listener keeps the legs in step with the ticket, so every path that moves a ticket (edit,
assign, escalation, bulk, workflows, routing) is covered without touching each one. sla_watch.run calls
send_warnings for the pre-breach bells.

Admin (Settings -> Service levels -> OLA targets):
  GET    /helpdesk/ola-targets          targets + the teams / priorities / calendars to pick from (settings:view)
  POST   /helpdesk/ola-targets          create (settings:manage)
  PUT    /helpdesk/ola-targets/{id}     edit (settings:manage)
  DELETE /helpdesk/ola-targets/{id}     delete (settings:manage); running legs keep the target they started with
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDEscalationFiring, HDOLALeg, HDOLATarget, HDServiceLevelAgreement, HDTicket, HDTicketActivity,
    HDTicketPriority, Team, get_db,
)
from ...routers.auth_router import require_auth
from . import sla, sla_unify
from .audit import hd_audit
from .common import iso, require_settings_manage, require_settings_view, tenant_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/helpdesk", tags=["Help Desk (OLA)"])

OLA, UC = "ola", "uc"
MAX_MINUTES = 525600  # a year
KIND_LABEL = {OLA: "OLA", UC: "Underpinning contract"}
STATE_LABEL = {"met": "Met", "breached": "Breached", "running": "Running", "paused": "Paused"}
REASON_LABEL = {"reassigned": "Reassigned", "escalated": "Escalated", "resolved": "Resolved", "merged": "Merged",
                "coverage_ended": "Contract no longer covers it", "target_changed": "Target no longer applies"}
# ticket changes that can start, pause, answer or stop a leg
_WATCH = ("agent_group_id", "status_category", "is_merged", "approval_state", "priority_id",
          "first_responded_on", "last_agent_response", "ci_id", "customer_id", "department_id")


# ─── calendar + dues (the SLA engine's math) ─────────────────────────────────
def _calendar(db: Session, sla_id: Optional[int]) -> tuple:
    """(holidays, workdays) of an SLA policy; no policy (or one without working days) = round the clock."""
    pol = db.query(HDServiceLevelAgreement).filter(HDServiceLevelAgreement.id == sla_id).first() if sla_id else None
    if pol is None or not pol.service_days:
        return set(), sla_unify._ALL_DAY
    return sla._holidays(pol), sla._workdays(pol)


def _set_dues(leg: HDOLALeg, cal: tuple) -> None:
    hol, wd = cal
    tz, held = sla._sla_tz(), leg.paused_secs or 0

    def due(minutes):
        return sla._calc_time(leg.started_at, minutes * 60, hol, wd, hold_time=held, tz=tz) if minutes else None
    leg.response_due, leg.resolve_due = due(leg.response_minutes), due(leg.resolve_minutes)


def _late(leg: HDOLALeg, at: datetime) -> bool:
    active = leg.paused_since or at  # a paused clock is frozen
    if leg.response_due and (leg.responded_at or active) > leg.response_due:
        return True
    return bool(leg.resolve_due and active > leg.resolve_due)


def state(leg: HDOLALeg, now: datetime) -> str:
    """met | breached | running | paused: the one verdict the panel, the warnings and the reports use."""
    if leg.result:
        return leg.result
    if _late(leg, now):
        return "breached"
    return "paused" if leg.paused_since else "running"


def _hold(t) -> bool:
    return (t.status_category or "") == sla.PAUSED or sla._approval_paused(t)


def _resume(db: Session, leg: HDOLALeg, now: datetime) -> None:
    cal = _calendar(db, leg.calendar_sla_id)
    leg.paused_secs = (leg.paused_secs or 0) + max(
        sla._calc_elapsed_time(leg.paused_since, now, *cal, tz=sla._sla_tz()), 0)
    leg.paused_since = None
    _set_dues(leg, cal)


def _respond(leg: HDOLALeg, t) -> None:
    seen = [x for x in (t.first_responded_on, t.last_agent_response) if x and x >= leg.started_at]
    if leg.responded_at is None and seen:
        leg.responded_at = min(seen)


def _stop(db: Session, leg: HDOLALeg, now: datetime, reason: str) -> None:
    if leg.paused_since:
        _resume(db, leg, now)
    leg.stopped_at, leg.stop_reason = now, reason
    leg.result = "breached" if _late(leg, now) else "met"


def _reason(t, leg: HDOLALeg, escalated: bool) -> str:
    if t.is_merged:
        return "merged"
    if (t.status_category or "") == sla.RESOLVED:
        return "resolved"
    if leg.kind == UC:
        return "coverage_ended"
    if t.agent_group_id != leg.team_id:
        return "escalated" if escalated else "reassigned"
    return "target_changed"


# ─── what should be running ─────────────────────────────────────────────────
def target_for(db: Session, tid: int, team_id: Optional[int], priority_id: Optional[int]) -> Optional[HDOLATarget]:
    """The team's target for this priority, else its any-priority row."""
    if not team_id:
        return None
    rows = db.query(HDOLATarget).filter(HDOLATarget.tenant_id == tid, HDOLATarget.team_id == team_id).all()
    exact = next((r for r in rows if priority_id and r.priority_id == priority_id), None)
    return exact or next((r for r in rows if r.priority_id is None), None)


def _uc_contracts(db: Session, t) -> list:
    from grc.modules.contracts.service import _covering  # lazy: contracts imports the Help Desk models
    return [c for _by, c in _covering(db, t)
            if c.kind == "supplier" and (c.uc_response_minutes or c.uc_resolve_minutes)]


def _wanted(db: Session, t, uc: bool = True) -> Dict[tuple, tuple]:
    if (t.status_category or "") == sla.RESOLVED or t.is_merged:
        return {}
    want = {}
    tgt = target_for(db, t.tenant_id, t.agent_group_id, t.priority_id)
    if tgt and (tgt.response_minutes or tgt.resolve_minutes):
        want[(OLA, t.agent_group_id)] = (tgt.response_minutes, tgt.resolve_minutes, tgt.calendar_sla_id)
    for c in (_uc_contracts(db, t) if uc else ()):
        want[(UC, c.id)] = (c.uc_response_minutes, c.uc_resolve_minutes, c.uc_calendar_sla_id)
    return want


def open_legs(db: Session, ticket_id: Optional[int]) -> List[HDOLALeg]:
    if not ticket_id:
        return []
    return db.query(HDOLALeg).filter(HDOLALeg.ticket_id == ticket_id, HDOLALeg.stopped_at.is_(None)).all()


def sync(db: Session, t, now: Optional[datetime] = None, *, escalated: bool = False, uc: bool = True) -> None:
    """Bring the ticket's legs in step with it: stop the ones that no longer apply, pause / resume /
    answer the rest, start the missing ones. Idempotent; the caller flushes."""
    now = now or datetime.utcnow()
    want, hold = _wanted(db, t, uc), _hold(t)
    for leg in open_legs(db, t.id):
        _respond(leg, t)
        key = (leg.kind, leg.team_id if leg.kind == OLA else leg.contract_id)
        if want.pop(key, None) is None:
            _stop(db, leg, now, _reason(t, leg, escalated))
        elif hold and not leg.paused_since:
            leg.paused_since = now
        elif not hold and leg.paused_since:
            _resume(db, leg, now)
    for (kind, ref), (resp, reso, cal) in want.items():
        # shortcut: two racing writers on one ticket could both start a leg; add a unique open-leg index if seen.
        leg = HDOLALeg(tenant_id=t.tenant_id, ticket=t, kind=kind, team_id=ref if kind == OLA else None,
                       contract_id=ref if kind == UC else None, response_minutes=resp, resolve_minutes=reso,
                       calendar_sla_id=cal, started_at=now, paused_secs=0.0,
                       paused_since=now if hold else None)
        _set_dues(leg, _calendar(db, cal))
        db.add(leg)


# ─── the listener ────────────────────────────────────────────────────────────
def _changed(t) -> bool:
    st = sa_inspect(t)
    return any(st.attrs[k].history.has_changes() for k in _WATCH)


def _has(conn, table: str) -> bool:
    """Cached on the DBAPI connection once true. A catalog query never aborts the transaction, unlike a query
    on a missing table would on Postgres (this runs inside the ticket's own write)."""
    key = f"hd_has_{table}"
    if not conn.info.get(key):
        conn.info[key] = sa_inspect(conn).has_table(table)
    return conn.info[key]


def _escalated(session: Session) -> set:
    from .escalation import ACTIVITY_PREFIX, MANUAL_PREFIX  # lazy: escalation imports assignment
    return {a.ticket_id for a in session.new if isinstance(a, HDTicketActivity)
            and (a.action or "").startswith((ACTIVITY_PREFIX, MANUAL_PREFIX))}


def _on_before_flush(session: Session, _ctx, _instances) -> None:
    tickets = [o for o in session.new if isinstance(o, HDTicket)]
    tickets += [o for o in session.dirty if isinstance(o, HDTicket) and _changed(o)]
    if not tickets:
        return
    try:
        conn = session.connection()
        if not _has(conn, HDOLALeg.__tablename__):  # a tenant DB boot heal has not reached yet
            return
        uc = _has(conn, "grc_contracts")
        now, esc = datetime.utcnow(), _escalated(session)
        for t in tickets:
            if t.tenant_id is not None:
                sync(session, t, now, escalated=t.id in esc, uc=uc)
    except Exception:  # noqa: BLE001 — an OLA clock must never block a ticket write
        logger.warning("helpdesk ola: leg sync failed", exc_info=True)


event.listen(Session, "before_flush", _on_before_flush)


# ─── names, panel ────────────────────────────────────────────────────────────
def party_names(db: Session, tid: int, legs) -> Dict[tuple, str]:
    from grc.modules.contracts.models import Contract  # lazy, as above
    teams = {l.team_id for l in legs if l.team_id}
    cons = {l.contract_id for l in legs if l.contract_id}
    out: Dict[tuple, str] = {}
    if teams:
        out.update({(OLA, i): n for i, n in db.query(Team.id, Team.name).filter(Team.tenant_id == tid, Team.id.in_(teams))})
    if cons:
        out.update({(UC, c.id): f"{c.supplier_name or c.title} ({c.reference})" for c in
                    db.query(Contract).filter(Contract.tenant_id == tid, Contract.id.in_(cons))})
    return out


def party(leg: HDOLALeg, names: Dict[tuple, str]) -> str:
    ref = leg.team_id if leg.kind == OLA else leg.contract_id
    return names.get((leg.kind, ref)) or ("Removed team" if leg.kind == OLA else "Removed contract")


def leg_view(leg: HDOLALeg, names: Dict[tuple, str], now: datetime) -> dict:
    respond_next = bool(leg.response_due and not leg.responded_at and not leg.stopped_at)
    return {"id": leg.id, "kind": leg.kind, "kind_label": KIND_LABEL[leg.kind], "party": party(leg, names),
            "state": state(leg, now), "paused": bool(leg.paused_since),
            "due": iso(leg.response_due if respond_next else (leg.resolve_due or leg.response_due)),
            "due_label": "Respond by" if respond_next else "Part done by",
            "started_at": iso(leg.started_at), "responded_at": iso(leg.responded_at),
            "stopped_at": iso(leg.stopped_at), "stop_reason": REASON_LABEL.get(leg.stop_reason or "")}


def panel(db: Session, t, now: Optional[datetime] = None) -> list:
    """The ticket SLA card's OLA / UC rows: the running legs, else the last one that ran. Never raises."""
    try:
        with db.begin_nested():
            legs = (db.query(HDOLALeg).filter(HDOLALeg.tenant_id == t.tenant_id, HDOLALeg.ticket_id == t.id)
                    .order_by(HDOLALeg.started_at.desc(), HDOLALeg.id.desc()).all())
            shown = [x for x in legs if x.stopped_at is None] or legs[:1]
            names = party_names(db, t.tenant_id, shown)
        now = now or datetime.utcnow()
        return [leg_view(x, names, now) for x in shown]
    except Exception:  # noqa: BLE001 — a tenant DB without the table still shows its SLA
        logger.warning("helpdesk ola: panel failed ticket=%s", getattr(t, "id", None), exc_info=True)
        return []


# ─── pre-breach warnings (sla_watch.run) ────────────────────────────────────
def _used_pct(leg: HDOLALeg, minutes: int, now: datetime, cal: tuple) -> float:
    worked = sla._calc_elapsed_time(leg.started_at, now, *cal, tz=sla._sla_tz()) - (leg.paused_secs or 0)
    return 100.0 * max(worked, 0) / (minutes * 60)


def _recipients(db: Session, leg: HDOLALeg, t: HDTicket) -> tuple:
    from . import notify, sla_watch
    if leg.kind == UC:
        return sla_watch.owner(db, t)
    lead = notify._team_lead(db, leg.team_id)
    return ([t.assigned_agent] if t.assigned_agent and t.agent_group_id == leg.team_id else []), ([lead] if lead else [])


def send_warnings(db: Session, tid: int, now: datetime) -> int:
    """1st / 2nd warning per running leg clock at the SLA warning thresholds (HD Settings), once per level
    (the sla_watch firing ledger, keys "ola<leg>:<clock><level>"). Bells the leg's team (lead + the team's
    assignee); a UC leg bells the ticket owner, as the supplier is outside the desk."""
    from . import notify, sla_watch
    w1, w2 = sla_watch.thresholds(db, tid)
    legs = db.query(HDOLALeg).filter(HDOLALeg.tenant_id == tid, HDOLALeg.stopped_at.is_(None),
                                     HDOLALeg.paused_since.is_(None)).all()
    if not legs:
        return 0
    fired = {k for (k,) in db.query(HDEscalationFiring.key).filter(
        HDEscalationFiring.tenant_id == tid, HDEscalationFiring.ticket_id.in_({x.ticket_id for x in legs}),
        HDEscalationFiring.key.like("ola%"))}
    names, cals, sent = party_names(db, tid, legs), {}, 0
    for leg in legs:
        for clock, minutes, due, done in (("response", leg.response_minutes, leg.response_due, leg.responded_at),
                                          ("resolve", leg.resolve_minutes, leg.resolve_due, None)):
            if not (minutes and due) or done or due <= now:
                continue
            if leg.calendar_sla_id not in cals:
                cals[leg.calendar_sla_id] = _calendar(db, leg.calendar_sla_id)
            level = sla_watch.warn_level(_used_pct(leg, minutes, now, cals[leg.calendar_sla_id]), w1, w2)
            keys = [k for k in (f"ola{leg.id}:{clock}{n}" for n in range(1, level + 1)) if k not in fired]
            if not level or f"ola{leg.id}:{clock}{level}" in fired:
                continue
            try:
                if not sla_watch.claim(db, tid, leg.ticket_id, *keys):
                    db.rollback()
                    continue
                t = db.query(HDTicket).filter(HDTicket.id == leg.ticket_id, HDTicket.tenant_id == tid).first()
                emails, ids = _recipients(db, leg, t)
                who, word = party(leg, names), "respond" if clock == "response" else "finish its part"
                notify.notify_users(
                    db, tid, subject=f"{KIND_LABEL[leg.kind]} warning {level}: ticket #{t.id}",
                    message=f"'{t.subject}': {who} has used {w2 if level == 2 else w1}% of its time to {word} "
                            f"(due {due:%Y-%m-%d %H:%M} UTC).",
                    emails=emails, user_ids=ids, kind="warning", ticket_id=t.id, event="sla_warning")
                db.commit()
                fired.update(keys)
                sent += 1
            except Exception:  # noqa: BLE001
                db.rollback()
                logger.exception("helpdesk ola: warning failed leg=%s", leg.id)
    return sent


# ─── admin: OLA targets ─────────────────────────────────────────────────────
class OLATargetIn(BaseModel):
    team_id: int
    priority_id: Optional[int] = None
    response_minutes: Optional[int] = Field(None, ge=1, le=MAX_MINUTES)
    resolve_minutes: Optional[int] = Field(None, ge=1, le=MAX_MINUTES)
    calendar_sla_id: Optional[int] = None


def _target_row(r: HDOLATarget, teams: dict, prios: dict, cals: dict) -> dict:
    return {"id": r.id, "team_id": r.team_id, "team": teams.get(r.team_id, "Removed team"),
            "priority_id": r.priority_id, "priority": prios.get(r.priority_id, "Any priority"),
            "response_minutes": r.response_minutes, "resolve_minutes": r.resolve_minutes,
            "calendar_sla_id": r.calendar_sla_id, "calendar": cals.get(r.calendar_sla_id, "Round the clock"),
            "updated_by": r.updated_by, "updated_at": iso(r.updated_at)}


def _owned(db: Session, model, tid: int, rid: Optional[int]) -> bool:
    return rid is None or db.query(model.id).filter(model.id == rid, model.tenant_id == tid).first() is not None


def _check(db: Session, tid: int, body: OLATargetIn, own_id: Optional[int] = None) -> dict:
    if not (body.response_minutes or body.resolve_minutes):
        raise HTTPException(status_code=400, detail="Set a time to respond, a time to finish, or both.")
    if body.response_minutes and body.resolve_minutes and body.response_minutes > body.resolve_minutes:
        raise HTTPException(status_code=400, detail="The time to respond can't be longer than the time to finish.")
    if not _owned(db, Team, tid, body.team_id):
        raise HTTPException(status_code=400, detail="That team does not exist.")
    if not _owned(db, HDTicketPriority, tid, body.priority_id):
        raise HTTPException(status_code=400, detail="That priority does not exist.")
    if not _owned(db, HDServiceLevelAgreement, tid, body.calendar_sla_id):
        raise HTTPException(status_code=400, detail="That SLA policy does not exist.")
    dup = (db.query(HDOLATarget.id).filter(HDOLATarget.tenant_id == tid, HDOLATarget.team_id == body.team_id,
                                           HDOLATarget.id != (own_id or 0))
           .filter(HDOLATarget.priority_id == body.priority_id if body.priority_id else HDOLATarget.priority_id.is_(None))
           .first())
    if dup:
        raise HTTPException(status_code=409, detail="This team already has a target for that priority. Edit it instead.")
    return body.model_dump()


def _get(db: Session, tid: int, oid: int) -> HDOLATarget:
    r = db.query(HDOLATarget).filter(HDOLATarget.id == oid, HDOLATarget.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="That OLA target no longer exists. Refresh the page.")
    return r


@router.get("/ola-targets", description="OLA targets per team and priority, with the options to pick from")
def list_targets(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    teams = dict(db.query(Team.id, Team.name).filter(Team.tenant_id == tid).order_by(Team.name).all())
    prios = (db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid)
             .order_by(HDTicketPriority.rank.asc().nullslast(), HDTicketPriority.id).all())
    pnames = {p.id: p.name or p.level for p in prios}
    cals = dict(db.query(HDServiceLevelAgreement.id, HDServiceLevelAgreement.service_level)
                .filter(HDServiceLevelAgreement.tenant_id == tid).order_by(HDServiceLevelAgreement.service_level).all())
    order = {p.id: i for i, p in enumerate(prios)}  # P1 first, "Any priority" last
    rows = db.query(HDOLATarget).filter(HDOLATarget.tenant_id == tid).all()
    out = sorted((_target_row(r, teams, pnames, cals) for r in rows),
                 key=lambda x: (x["team"], order.get(x["priority_id"], len(order))))
    return {"targets": out,
            "teams": [{"id": i, "name": n} for i, n in teams.items()],
            "priorities": [{"id": p.id, "name": pnames[p.id]} for p in prios if not p.disabled],
            "calendars": [{"id": i, "name": n} for i, n in cals.items()]}


@router.post("/ola-targets", status_code=201, description="Create an OLA target")
def create_target(body: OLATargetIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    v = _check(db, tid, body)
    r = HDOLATarget(tenant_id=tid, updated_by=user.email, **v)
    db.add(r)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ola_target.create", entity="ola_target",
             entity_id=r.id, after=v)
    db.commit()
    return {"ok": True, "id": r.id}


@router.put("/ola-targets/{oid}", description="Edit an OLA target (new legs use it; running legs keep theirs)")
def update_target(oid: int, body: OLATargetIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = _get(db, tid, oid)
    v = _check(db, tid, body, own_id=r.id)
    before = {k: getattr(r, k) for k in v}
    for k, x in v.items():
        setattr(r, k, x)
    r.updated_by = user.email
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ola_target.update", entity="ola_target",
             entity_id=r.id, before=before, after=v)
    db.commit()
    return {"ok": True}


@router.delete("/ola-targets/{oid}", description="Delete an OLA target")
def delete_target(oid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = _get(db, tid, oid)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ola_target.delete", entity="ola_target",
             entity_id=r.id, before={"team_id": r.team_id, "priority_id": r.priority_id}, after={})
    db.delete(r)
    db.commit()
    return {"ok": True}
