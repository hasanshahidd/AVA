"""Dashboard drill-down: the ONE set of ticket definitions the Help Desk dashboard cards and
the ticket list share, so a card's number equals the total of the list it opens.

Every dashboard number links to /helpdesk/tickets?<filters>. The list sends the filters
below to GET /helpdesk/tickets (applied here, on the server, with the dashboard's own
rules) and applies the plain label filters (status, priority, team, agent, sla state,
status category) in the browser over row fields this module also computes.

  created_from / created_to    created_at in [from 00:00, to + 1 day 00:00), UTC days:
                               the dashboard window (dashboard._cur, analytics(), tat())
  resolved_from / resolved_to  resolution_date in the same kind of window
  category / department        ticket type name / department name; "__none" = not set
  channel                      tickets.ticket_channel (the "By channel" breakdown)
  has                          response | resolution | rating: the tickets an average is
                               taken over (first response / resolution at or after
                               creation; a non-zero CSAT rating), as in _window_metrics
  csat                         1..5 stars, the CSAT histogram's rounding
  fr_sla / res_sla             within | late (comma list): first response / resolution vs
                               its due time, over tickets that have both (tat.figures)
  fcr                          1 = resolved with one agent reply, never reopened
                               (agent_metrics.first_contact)
  sort                         first_response | resolution: an average's tickets, longest
                               first (created -> first reply / resolution), unmeasured last

sla_state() is the per-ticket SLA bucket every SLA card counts and the list filters by:
  met / breached  dashboard.sla_verdict (sla_state.live_status, the single breach rule)
  waiting         a change before implementation: its clock has not started
  at_risk         open, clock running, no verdict yet, and the next pending deadline is
                  within 24 hours (the list's "At risk (<=24h)" filter and pill; a fired
                  pre-breach warning alone does not count: qa5 A4, "in 6d" read as at risk)
  on_track        open with an SLA clock and none of the above (paused clocks included)
  None            no SLA clock, or resolved without a verdict
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import List, Mapping, Optional

from sqlalchemy.orm import Session

NONE = "__none"
RESOLVED = "Resolved"
AT_RISK_WINDOW = timedelta(hours=24)

SLA_STATES = ("met", "breached", "at_risk", "on_track", "waiting")
HAS = ("response", "resolution", "rating")
WITHIN_LATE = ("within", "late")
KEYS = ("created_from", "created_to", "resolved_from", "resolved_to", "category", "department",
        "channel", "has", "csat", "fr_sla", "res_sla", "fcr", "sort")
SORTS = ("first_response", "resolution")
_MAX_LEN = 120


class DrillError(ValueError):
    """A filter value the list cannot apply; the message is safe to show to the user."""


# ─── per-ticket definitions ──────────────────────────────────────────────────
def status_category(t) -> str:
    """Open / Paused / Resolved, from the ticket's status (the "By status" breakdown)."""
    return (getattr(t.status, "category", None) if t.status else None) or t.status_category or "Open"


def _next_due(t) -> Optional[datetime]:
    return t.response_by if (t.response_by and not t.first_responded_on) else t.resolution_by


def sla_state(t, now: datetime) -> Optional[str]:
    from . import sla_state as live  # lazy: sla imports a lot
    from .dashboard import sla_verdict
    from .sla import CHANGE_PRE_IMPLEMENTATION
    if not (t.response_by or t.resolution_by):
        return None
    if (t.process or "") == "change" and (t.approval_state or "draft") in CHANGE_PRE_IMPLEMENTATION:
        return "waiting"
    verdict = sla_verdict(t, None, now)
    if verdict:
        return verdict
    if status_category(t) == RESOLVED:
        return None
    if live.live_status(t, now) != "Paused" and status_category(t) != "Paused":
        due = _next_due(t)
        if due is not None and due <= now + AT_RISK_WINDOW:
            return "at_risk"
    return "on_track"


def stars(rating) -> Optional[int]:
    """A stored 0..1 rating as 1..5 stars (feedback-overview's rounding); None = not rated."""
    if not rating or float(rating) <= 0:
        return None
    return max(1, min(5, int(round(float(rating) * 5))))


def _has(t, what: str) -> bool:
    c = t.created_at
    if what == "response":
        return bool(c and t.first_responded_on and t.first_responded_on >= c)
    if what == "resolution":
        return bool(c and t.resolution_date and t.resolution_date >= c)
    return stars(t.feedback_rating) is not None


def _judged(done, due) -> Optional[str]:
    if not (done and due):
        return None
    return "within" if done <= due else "late"


def row_fields(t, now: datetime) -> dict:
    """Extra list-row fields the browser filters on, computed with the definitions above.
    `sla_due` is the deadline sla_state judges (the ticket page's "Due in" shows the same one)."""
    from .common import iso  # lazy, like the other helpers here
    return {"status_category": status_category(t), "sla_state": sla_state(t, now), "sla_due": iso(_next_due(t))}


# ─── query-string parsing (validated at the API boundary) ─────────────────────
def _day(key: str, v: str) -> date:
    try:
        return date.fromisoformat(v[:10])
    except ValueError:
        raise DrillError(f"The {key.replace('_', ' ')} filter must be a date like 2026-11-30.") from None


def _choices(key: str, v: str, allowed) -> set:
    picked = {x.strip() for x in v.split(",") if x.strip()}
    bad = picked - set(allowed)
    if bad or not picked:
        raise DrillError(f"The {key.replace('_', ' ')} filter accepts: {', '.join(allowed)}.")
    return picked


def parse(params: Mapping) -> dict:
    """Known drill keys only, each validated; anything else in the query is ignored."""
    out: dict = {}
    for key in KEYS:
        v = params.get(key)
        if v is None or str(v).strip() == "":
            continue
        v = str(v).strip()
        if len(v) > _MAX_LEN:
            raise DrillError("A filter value is too long.")
        if key.endswith(("_from", "_to")):
            out[key] = _day(key, v)
        elif key == "has":
            out[key] = _choices(key, v, HAS)
        elif key in ("fr_sla", "res_sla"):
            out[key] = _choices(key, v, WITHIN_LATE)
        elif key == "csat":
            out[key] = {int(x) for x in _choices(key, v, ("1", "2", "3", "4", "5"))}
        elif key == "sort":
            if v not in SORTS:
                raise DrillError(f"The sort filter accepts: {', '.join(SORTS)}.")
            out[key] = v
        elif key == "fcr":
            if v != "1":
                raise DrillError("The first-contact filter accepts only 1.")
            out[key] = True
        else:
            out[key] = v
    for a, b in (("created_from", "created_to"), ("resolved_from", "resolved_to")):
        if a in out and b in out and out[a] > out[b]:
            raise DrillError("The start date must be on or before the end date.")
    return out


# ─── applying the filters to ticket rows ────────────────────────────────────
def _window(f: dict, prefix: str):
    lo = f.get(f"{prefix}_from")
    hi = f.get(f"{prefix}_to")
    return (datetime.combine(lo, datetime.min.time()) if lo else None,
            datetime.combine(hi + timedelta(days=1), datetime.min.time()) if hi else None)


def _in(dt, lo, hi) -> bool:
    if lo is None and hi is None:
        return True
    return bool(dt) and (lo is None or dt >= lo) and (hi is None or dt < hi)


def _name_match(value: Optional[str], wanted: str) -> bool:
    return (value is None) if wanted == NONE else value == wanted


def duration_s(t, what: str) -> Optional[float]:
    """Seconds from creation to the first reply / the resolution (None = not measured)."""
    end = t.first_responded_on if what == "first_response" else t.resolution_date
    c = t.created_at
    return (end - c).total_seconds() if c and end and end >= c else None


def apply(db: Session, tid: int, rows: List, f: dict) -> List:
    """The tickets in `rows` matching every drill filter in `f` (as parsed by parse())."""
    if not f:
        return rows
    c_lo, c_hi = _window(f, "created")
    r_lo, r_hi = _window(f, "resolved")
    out = [t for t in rows
           if _in(t.created_at, c_lo, c_hi) and _in(t.resolution_date, r_lo, r_hi)
           and ("category" not in f or _name_match(t.ticket_type.name if t.ticket_type else None, f["category"]))
           and ("department" not in f or _name_match(t.department.name if t.department else None, f["department"]))
           and all(_has(t, w) for w in f.get("has", ()))
           and ("csat" not in f or stars(t.feedback_rating) in f["csat"])
           and ("fr_sla" not in f or _judged(t.first_responded_on, t.response_by) in f["fr_sla"])
           and ("res_sla" not in f or _judged(t.resolution_date, t.resolution_by) in f["res_sla"])]
    if "channel" in f and out:
        from . import tickets as hd_tickets  # lazy: tickets imports this module
        try:
            from grc.services import itsm_service
            findings = itsm_service.native_ticket_origins(db, tid, [str(t.id) for t in out])
        except Exception:  # noqa: BLE001 — same fallback as the dashboard's channel breakdown
            findings = {}
        agents = hd_tickets.agent_emails(db, tid)
        out = [t for t in out if hd_tickets.ticket_channel(t, str(t.id) in findings, agents) == f["channel"]]
    if f.get("fcr") and out:
        from . import agent_metrics
        fcr_ids = agent_metrics.first_contact(db, tid, out)
        out = [t for t in out if t.id in fcr_ids]
    if f.get("sort"):  # stable: equal times keep the list's own order
        out = sorted(out, key=lambda t: -(duration_s(t, f["sort"]) if duration_s(t, f["sort"]) is not None else -1))
    return out


if __name__ == "__main__":
    assert stars(0) is None and stars(None) is None and stars(1.0) == 5 and stars(0.1) == 1 and stars(0.5) == 2
    assert _judged(datetime(2026, 1, 1, 9), datetime(2026, 1, 1, 10)) == "within"
    assert _judged(datetime(2026, 1, 1, 11), datetime(2026, 1, 1, 10)) == "late"
    assert _judged(None, datetime(2026, 1, 1)) is None
    assert parse({"created_from": "2026-11-01", "sla": "x", "has": "rating"}) == {
        "created_from": date(2026, 11, 1), "has": {"rating"}}
    for bad in ({"created_from": "nope"}, {"has": "bogus"}, {"csat": "7"}, {"fcr": "2"},
                {"created_from": "2026-11-02", "created_to": "2026-11-01"}):
        try:
            parse(bad)
        except DrillError:
            continue
        raise AssertionError(bad)
    print("drill self-check ok")
