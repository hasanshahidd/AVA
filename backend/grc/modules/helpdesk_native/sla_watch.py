"""SLA watch, run by the 5-minute beat sweep (grc/tasks/helpdesk_escalation.py) next
to the built-in L1->L2->L3 escalation:

  * breach write: an open ticket whose deadline passed gets agreement_status
    re-derived by sla.py's own rule (sla.refresh_agreement_status). When that says
    "Failed", the sweep persists it, bells the owner (assignee, else team lead) and
    emits `sla_breached` exactly once per ticket;
  * pre-breach warnings: at HD Settings sla_warn1_pct / sla_warn2_pct (75 / 90 by
    default) of the elapsed response or resolution window, the owner is belled once
    per level per clock. An open ticket with a fired warning is listed "at risk".

Idempotency is the grc_hd_escalation_firing ledger (unique per ticket + key), so a
re-run, a crash mid-sweep or two racing sweeps never double-notify.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Iterable, List, Optional, Set, Tuple

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import HDEscalationFiring, HDSettings, HDTicket
from . import notify, ola, sla  # ola: r18 OLA / UC legs (importing it registers the leg listener in the worker too)
from .common import tenant_id

logger = logging.getLogger(__name__)

DEFAULT_WARN1, DEFAULT_WARN2 = 75, 90
CLOCKS = ("response", "resolution")


# ─── pure helpers (unit-tested) ──────────────────────────────────────────────
def clock_running(t) -> bool:
    """Same stop conditions as escalation.breached_deadline, plus sla.py's
    approval / pre-implementation pause."""
    return not (t.status_category in ("Resolved", "Paused") or t.on_hold_since
                or t.is_merged or sla._approval_paused(t))


def _deadline(t, clock: str):
    """(deadline, done_at) for a clock."""
    return (t.response_by, t.first_responded_on) if clock == "response" else (t.resolution_by, t.resolution_date)


def elapsed_pct(t, deadline: Optional[datetime], now: datetime) -> Optional[float]:
    """% of the SLA window (clock start -> deadline) elapsed at `now`.
    shortcut: wall-clock elapsed against a business-hours deadline, so the % runs a
    little fast outside working hours; switch to sla._calc_elapsed_time if it matters."""
    start = t.service_level_agreement_creation or t.created_at
    if not (start and deadline) or deadline <= start:
        return None
    return 100.0 * (now - start).total_seconds() / (deadline - start).total_seconds()


def warn_level(pct: Optional[float], w1: int, w2: int) -> int:
    if pct is None:
        return 0
    return 2 if pct >= w2 else 1 if pct >= w1 else 0


# ─── shared bits (also used by escalation_rules) ─────────────────────────────
def thresholds(db: Session, tid: int) -> Tuple[int, int]:
    st = db.query(HDSettings).filter(HDSettings.tenant_id == tid).first()
    return ((st and st.sla_warn1_pct) or DEFAULT_WARN1, (st and st.sla_warn2_pct) or DEFAULT_WARN2)


def owner(db: Session, t: HDTicket) -> Tuple[List[str], List[int]]:
    """(emails, user_ids) of whoever owns the ticket now: the assignee, else the team lead."""
    if t.assigned_agent:
        return [t.assigned_agent], []
    lead = notify._team_lead(db, t.agent_group_id)
    return [], ([lead] if lead else [])


def fired_keys(db: Session, tid: int, ticket_ids: Iterable[int]) -> Set[Tuple[int, str]]:
    ids = list(ticket_ids)
    if not ids:
        return set()
    return set(db.query(HDEscalationFiring.ticket_id, HDEscalationFiring.key)
               .filter(HDEscalationFiring.tenant_id == tid, HDEscalationFiring.ticket_id.in_(ids)).all())


def claim(db: Session, tid: int, ticket_id: int, *keys: str, rule_id: Optional[int] = None) -> bool:
    """Insert the firing rows (savepoint). False if another sweep already holds one."""
    try:
        with db.begin_nested():
            db.add_all(HDEscalationFiring(tenant_id=tid, ticket_id=ticket_id, key=k, rule_id=rule_id)
                       for k in keys)
        return True
    except IntegrityError:
        return False


def at_risk_ids(db: Session, tid: int) -> Set[int]:
    """Tickets with a fired pre-breach warning (the list's "At risk" flag). Never
    raises: the list must render even on a tenant DB that lacks the ledger table."""
    try:
        with db.begin_nested():
            return {i for (i,) in db.query(HDEscalationFiring.ticket_id)
                    .filter(HDEscalationFiring.tenant_id == tid,
                            HDEscalationFiring.key.like("warn%")).distinct().all()}
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk sla_watch: at-risk lookup failed", exc_info=True)
        return set()


def _open_running(db: Session, tid: int, *conds):
    q = (db.query(HDTicket)
         .filter(HDTicket.tenant_id == tid)
         .filter(or_(HDTicket.status_category.is_(None),
                     HDTicket.status_category.notin_(("Resolved", "Paused")))))
    return [t for t in q.filter(*conds).all() if clock_running(t)]


def _emit(event: str, db: Session, tid: int, t: HDTicket) -> None:
    from . import tickets  # lazy: tickets imports a lot
    tickets._emit(event, db, tid, t)


# ─── phases ──────────────────────────────────────────────────────────────────
def write_breaches(db: Session, tid: int, now: datetime) -> int:
    """Persist Failed + bell + emit `sla_breached`, once per ticket."""
    cands = _open_running(db, tid, or_(HDTicket.response_by < now, HDTicket.resolution_by < now))
    fired = fired_keys(db, tid, (t.id for t in cands))
    done = 0
    for t in cands:
        if (t.id, "breach") in fired:
            continue
        try:
            prev = t.agreement_status
            sla.refresh_agreement_status(t, now)
            if t.agreement_status != "Failed":
                t.agreement_status = prev  # not a breach by sla.py's rule: leave it
                continue
            if not claim(db, tid, t.id, "breach"):
                db.rollback()
                continue
            db.commit()
            emails, ids = owner(db, t)
            notify.notify_users(db, tid, subject=f"SLA breached: ticket #{t.id}",
                                message=f"'{t.subject}' has missed its SLA.", emails=emails,
                                user_ids=ids, kind="warning", ticket_id=t.id, event="sla_breach")
            db.commit()
            _emit("sla_breached", db, tid, t)
            done += 1
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("helpdesk sla_watch breach failed ticket=%s", t.id)
    return done


def send_warnings(db: Session, tid: int, now: datetime) -> int:
    """1st / 2nd pre-breach warning per clock, once per level. When a sweep first
    sees a ticket already past the 2nd threshold only the 2nd is sent (the 1st is
    recorded as fired so it can't arrive late)."""
    w1, w2 = thresholds(db, tid)
    cands = _open_running(db, tid, or_(
        (HDTicket.response_by > now) & HDTicket.first_responded_on.is_(None),
        (HDTicket.resolution_by > now) & HDTicket.resolution_date.is_(None)))
    fired = fired_keys(db, tid, (t.id for t in cands))
    sent = 0
    for t in cands:
        if t.agreement_status == "Failed":
            continue
        for clock in CLOCKS:
            deadline, done_at = _deadline(t, clock)
            if not deadline or done_at or deadline <= now:
                continue
            level = warn_level(elapsed_pct(t, deadline, now), w1, w2)
            key = f"warn{level}:{clock}"
            if not level or (t.id, key) in fired:
                continue
            keys = [k for k in (f"warn{n}:{clock}" for n in range(1, level + 1)) if (t.id, k) not in fired]
            try:
                if not claim(db, tid, t.id, *keys):
                    db.rollback()
                    continue
                emails, ids = owner(db, t)
                pct = w2 if level == 2 else w1
                notify.notify_users(
                    db, tid, subject=f"SLA warning {level}: ticket #{t.id} {clock} due soon",
                    message=f"'{t.subject}' has used {pct}% of its {clock} time "
                            f"(due {deadline:%Y-%m-%d %H:%M} UTC).",
                    emails=emails, user_ids=ids, kind="warning", ticket_id=t.id, event="sla_warning")
                db.commit()
                fired.update((t.id, k) for k in keys)
                sent += 1
            except Exception:  # noqa: BLE001
                db.rollback()
                logger.exception("helpdesk sla_watch warning failed ticket=%s", t.id)
    return sent


def run(db: Session, now: Optional[datetime] = None) -> dict:
    now = now or datetime.utcnow()
    tid = tenant_id(db)
    if tid is None:
        return {"breached": 0, "warned": 0}
    breached = write_breaches(db, tid, now)
    # then bring EVERY ticket's stored status up to date (incl. ones whose breach was
    # already announced), so the column the reports read never lags the deadlines
    from . import sla_state
    try:
        synced = sla_state.sync_stored(db, tid, now)
    except Exception:  # noqa: BLE001 — a sync failure must not stop the warnings
        db.rollback()
        logger.exception("helpdesk sla_watch: status sync failed")
        synced = 0
    warned = send_warnings(db, tid, now)
    try:  # r18: OLA / underpinning-contract legs warn their team the same way
        ola_warned = ola.send_warnings(db, tid, now)
    except Exception:  # noqa: BLE001 — e.g. a tenant DB not yet healed: the SLA watch still ran
        db.rollback()
        logger.exception("helpdesk sla_watch: OLA warnings failed")
        ola_warned = 0
    return {"breached": breached, "synced": synced, "warned": warned, "ola_warned": ola_warned}
