"""Agent utilisation and first-contact resolution for the dashboard's agent table (round-3 reports).

utilisation  worklog minutes the agent logged with a work date in the window, divided by the
             working minutes in that window on the Help Desk SLA calendar: the default SLA's
             working days and hours (else the best-ranked enabled SLA), minus the days on its
             holiday list. Agents share that calendar (there is no per-agent shift table).
             No SLA with working hours -> None, never a made-up 8h day.
FCR          of the agent's tickets resolved in the window, the share resolved with exactly one
             public agent reply and never reopened, i.e. the activity log never shows a move
             from a Resolved-category status back to an open or paused one.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import HDCommunication, HDTicket, HDTicketActivity, HDTicketStatus, HDTicketWorklog
from . import sla as sla_mod

STATUS_PREFIX = "changed status to "


def working_minutes(sla, from_d: date, to_d: date) -> Optional[int]:
    """Working minutes in [from_d, to_d] on `sla`'s calendar (None without working hours)."""
    if sla is None or not sla.service_days:
        return None
    secs = sla_mod._calc_elapsed_time(  # naive local dates: no tz conversion wanted here
        datetime.combine(from_d, time.min), datetime.combine(to_d + timedelta(days=1), time.min),
        sla_mod._holidays(sla), sla_mod._workdays(sla))
    return int(secs // 60)


def logged_minutes(db: Session, tid: int, from_d: date, to_d: date) -> Dict[str, int]:
    q = (db.query(HDTicketWorklog.agent, func.sum(HDTicketWorklog.minutes))
         .filter(HDTicketWorklog.tenant_id == tid, HDTicketWorklog.work_date >= from_d,
                 HDTicketWorklog.work_date <= to_d)
         .group_by(HDTicketWorklog.agent))
    return {a: int(m or 0) for a, m in q.all()}


def reopened(labels_in_order: Iterable[str], resolved_labels: set) -> bool:
    """True when a Resolved-category status is later followed by a non-resolved one."""
    was_resolved = False
    for label in labels_in_order:
        if label in resolved_labels:
            was_resolved = True
        elif was_resolved:
            return True
    return False


def first_contact(db: Session, tid: int, tickets: List[HDTicket]) -> set:
    """Ids of `tickets` resolved with exactly one agent reply and never reopened."""
    ids = [t.id for t in tickets]
    if not ids:
        return set()
    replies = Counter(r for (r,) in db.query(HDCommunication.reference_ticket_id).filter(
        HDCommunication.tenant_id == tid, HDCommunication.reference_ticket_id.in_(ids),
        HDCommunication.sent_or_received == "Sent"))
    resolved_labels = {s.label_agent for s in db.query(HDTicketStatus).filter(
        HDTicketStatus.tenant_id == tid, HDTicketStatus.category == "Resolved")}
    history: Dict[int, List[str]] = {}
    for tid_, action in (db.query(HDTicketActivity.ticket_id, HDTicketActivity.action)
                         .filter(HDTicketActivity.tenant_id == tid, HDTicketActivity.ticket_id.in_(ids),
                                 HDTicketActivity.action.like(STATUS_PREFIX + "%"))
                         .order_by(HDTicketActivity.created_at.asc(), HDTicketActivity.id.asc())):
        history.setdefault(tid_, []).append(action[len(STATUS_PREFIX):])
    return {i for i in ids if replies.get(i) == 1 and not reopened(history.get(i, []), resolved_labels)}


def for_agents(db: Session, tid: int, from_d: date, to_d: date,
               resolved_by_agent: Dict[str, List[HDTicket]]) -> Dict[str, dict]:
    """{agent email: {utilisation_pct, logged_hours, working_hours, fcr_pct, fcr_count}}."""
    work = working_minutes(sla_mod._pick_config_sla(db, tid), from_d, to_d)
    logged = logged_minutes(db, tid, from_d, to_d)
    fcr_ids = first_contact(db, tid, [t for ts in resolved_by_agent.values() for t in ts])
    out = {}
    for email in set(resolved_by_agent) | set(logged):
        mins = logged.get(email, 0)
        resolved = resolved_by_agent.get(email, [])
        fcr = sum(1 for t in resolved if t.id in fcr_ids)
        out[email] = {
            "logged_hours": round(mins / 60, 2),
            "working_hours": None if work is None else round(work / 60, 2),
            "utilisation_pct": round(mins / work * 100, 1) if work else None,
            "fcr_count": fcr,
            "fcr_pct": round(fcr / len(resolved) * 100, 1) if resolved else None,
        }
    return out


if __name__ == "__main__":
    R = {"Resolved", "Closed"}
    assert not reopened(["Open", "Resolved"], R)
    assert not reopened(["Resolved", "Closed"], R)
    assert reopened(["Resolved", "Open", "Resolved"], R)
    assert not reopened([], R)
    print("agent_metrics self-check ok")
