"""Contract hours bank: a customer / internal contract can carry pre-paid hours
(hours_total per period: one-off, monthly or yearly, optionally rolling unused hours
into the next period).

Draw-down: a BILLABLE worklog on a ticket is stamped, when it is logged, with the
contract that covers the ticket the same way the SLA resolver picks one
(service._covering, most specific first), skipping supplier contracts and contracts
without a bank. The stamp is fixed, so later coverage changes never rewrite history.

Periods are anchored on the contract start date (else its creation day): monthly =
start + n months, yearly = start + n years. A worklog dated before the start counts in
the first period. Alerts: bell + email to the contract's accountable / responsible
owners when the current period first reaches 80% and 100%, once per period.
No invoicing: this only counts time.
"""
from __future__ import annotations

import calendar
from bisect import bisect_right
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import HDTicket, HDTicketWorklog

from . import service
from .models import Contract

THRESHOLDS = (80, 100)
_STEP = {"monthly": 1, "yearly": 12}
# shortcut: history is capped at 1200 periods (100 years monthly); raise if a contract ever needs more.
_MAX_PERIODS = 1200
_MAX_TICKETS = 200


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def _periods(c: Contract, last: date) -> List[Tuple[date, Optional[date]]]:
    """[(start, end_exclusive)] from the anchor until the period that contains `last`.
    One-off = a single open-ended period."""
    anchor = (c.start_date or c.created_at or service._now()).date()
    step = _STEP.get(c.hours_period or "")
    if not step:
        return [(anchor, None)]
    out: List[Tuple[date, Optional[date]]] = []
    while len(out) < _MAX_PERIODS:
        i = len(out)
        s, e = _add_months(anchor, i * step), _add_months(anchor, (i + 1) * step)
        out.append((s, e))
        if e > last:
            break
    return out


def _index(starts: List[date], d: date) -> int:
    return max(0, bisect_right(starts, d) - 1)


def _view(s: date, e: Optional[date], allowance: int, carry: int, used: int) -> dict:
    avail = allowance + carry
    return {"start": s.isoformat(), "end": (e - timedelta(days=1)).isoformat() if e else None,
            "allowance_minutes": allowance, "carried_in_minutes": carry, "available_minutes": avail,
            "used_minutes": used, "remaining_minutes": avail - used,
            "used_pct": round(used * 100 / avail, 1) if avail else 0.0}


def bank(db: Session, c: Contract) -> Optional[dict]:
    """Used / remaining for the current period, the per-period history (newest first)
    and the tickets that consumed the bank. None when the contract has no bank."""
    if not c.hours_total:
        return None
    rows = (db.query(HDTicketWorklog.work_date, HDTicketWorklog.minutes)
            .filter(HDTicketWorklog.tenant_id == c.tenant_id, HDTicketWorklog.contract_id == c.id,
                    HDTicketWorklog.billable.is_(True)).all())
    today = service._now().date()
    periods = _periods(c, max([today] + [d for d, _ in rows if d]))
    starts = [s for s, _ in periods]
    used = [0] * len(periods)
    for d, m in rows:
        used[_index(starts, d or today)] += m or 0
    allowance = max(1, round(c.hours_total * 60))
    history, carry = [], 0
    for (s, e), u in zip(periods, used):
        history.append(_view(s, e, allowance, carry, u))
        carry = max(0, allowance + carry - u) if c.hours_rollover else 0
    return {"contract_id": c.id, "reference": c.reference, "title": c.title,
            "hours_total": c.hours_total, "period": c.hours_period or "one_off", "rollover": bool(c.hours_rollover),
            "current": history[_index(starts, today)], "history": history[::-1],
            "tickets": _tickets(db, c)}


def _tickets(db: Session, c: Contract) -> List[dict]:
    q = (db.query(HDTicket.id, HDTicket.subject, func.sum(HDTicketWorklog.minutes), func.max(HDTicketWorklog.work_date))
         .join(HDTicket, HDTicket.id == HDTicketWorklog.ticket_id)
         .filter(HDTicketWorklog.tenant_id == c.tenant_id, HDTicket.tenant_id == c.tenant_id,
                 HDTicketWorklog.contract_id == c.id, HDTicketWorklog.billable.is_(True))
         .group_by(HDTicket.id, HDTicket.subject)
         .order_by(func.sum(HDTicketWorklog.minutes).desc(), HDTicket.id)
         .limit(_MAX_TICKETS))
    return [{"ticket_id": i, "subject": subj, "minutes": int(m or 0),
             "last_work_date": d.isoformat() if d else None} for i, subj, m, d in q]


def bank_contract_for_ticket(db: Session, ticket) -> Optional[Contract]:
    """The covering customer / internal contract with an hours bank, SLA-resolver order."""
    for _by, c in service._covering(db, ticket):
        if c.kind != "supplier" and c.hours_total:
            return c
    return None


def draws_from(db: Session, ticket) -> Optional[dict]:
    """What a new billable entry on this ticket would draw from, for the worklog panel."""
    c = bank_contract_for_ticket(db, ticket)
    b = bank(db, c) if c else None
    if not b:
        return None
    return {"id": c.id, "reference": c.reference, "title": c.title, "period": b["period"], **b["current"]}


def references(db: Session, tid: int, ids: Iterable[int]) -> Dict[int, str]:
    ids = sorted({i for i in ids if i})
    if not ids:
        return {}
    return {i: ref for i, ref in db.query(Contract.id, Contract.reference)
            .filter(Contract.tenant_id == tid, Contract.id.in_(ids))}


def check_alerts(db: Session, c: Contract) -> int:
    """Bell + email the owners the first time the current period reaches 80% / 100%.
    A jump past both sends one alert (the higher) and marks both. No commit."""
    from grc.modules.helpdesk_native.notify import notify_users

    b = bank(db, c)
    if not b:
        return 0
    cur = b["current"]
    crossed = [t for t in THRESHOLDS if cur["used_minutes"] * 100 >= t * cur["available_minutes"]]
    done = set(c.hours_alerts_sent or [])
    keys = {f"{cur['start']}:{t}" for t in crossed}
    if not keys - done:
        return 0
    users = service.alert_recipients(db, c)
    if not users:
        return 0    # nobody to tell yet; alerts on the next entry once an owner is set
    h = lambda m: f"{m / 60:.1f}"  # noqa: E731
    top = max(crossed)
    left = (f"{h(cur['remaining_minutes'])} h left" if cur["remaining_minutes"] >= 0
            else f"over by {h(-cur['remaining_minutes'])} h")
    notify_users(db, c.tenant_id, user_ids=users, kind="warning", link_path="/helpdesk/contracts",
                 subject=f"Contract {c.reference} has used {top}% of its pre-paid hours",
                 message=(f"'{c.title}': {h(cur['used_minutes'])} of {h(cur['available_minutes'])} h used "
                          f"in the period starting {cur['start']} ({left})."))
    c.hours_alerts_sent = sorted(done | keys)
    return 1
