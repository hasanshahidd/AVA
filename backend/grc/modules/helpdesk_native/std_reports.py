"""Help Desk standard reports (RFP row 32 / sheet row 15, r5-ops).

Ten ready-made reports, each a Report Builder dataset (reporting_router SERVER_DATASETS,
keys hd_std_*) built by a summary builder below. Being datasets, each one runs, previews,
exports as CSV / XLSX / PDF and can be emailed on a schedule with no extra code, and the
reporting engine has already applied the tenant filter, the caller's filters and "restrict
tickets to own team" (team_scope) to the ticket rows these builders receive. Contract expiry
is the one non-ticket report (grc_contracts, tenant-filtered by the same engine).

Windows are fixed and stated in each report's name: "this month" is the calendar month in
UTC; daily / agent figures cover the last 30 days ending today; contracts the next 90 days.
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

WINDOW_DAYS = 30
CONTRACT_DAYS = 90
NO_TEAM, NO_PRIORITY, UNASSIGNED = "No team", "No priority", "Unassigned"
RESOLVED = "Resolved"


def _safe(v):
    """A text cell can't start a spreadsheet formula (names and subjects are user data)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _rows(out: List[dict]) -> List[dict]:
    return [{k: _safe(v) for k, v in r.items()} for r in out]


def _team(t) -> str:
    return t.team.name if t.team else NO_TEAM


def _prio(t) -> tuple:
    p = t.priority
    return (10 ** 6, NO_PRIORITY) if not p else (p.rank if p.rank is not None else 10 ** 5, p.name or p.level)


def _hours(a, b) -> Optional[float]:
    return None if not a or not b or b < a else round((b - a).total_seconds() / 3600, 1)


def _avg_hours(pairs) -> Optional[float]:
    """Mean of exact durations (start, end) in hours, to 2 places like the TAT card: a 2-minute
    first response is 0.03 h (shown "2m"), not 0.0 from rounding each ticket first."""
    vals = [(b - a).total_seconds() / 3600 for a, b in pairs if a and b and b >= a]
    return round(statistics.fmean(vals), 2) if vals else None


def _human(code: Optional[str]) -> Optional[str]:
    """A stored code word as a person reads it ("service_request" -> "Service request"),
    the backend twin of the frontend's lib/hdFormat humanize."""
    s = " ".join((code or "").replace("_", " ").split())
    return s[:1].upper() + s[1:] if s else code


def _pct(n: int, d: int) -> Optional[float]:
    return round(n / d * 100, 1) if d else None


def _mean(vals: list) -> Optional[float]:
    return round(statistics.fmean(vals), 1) if vals else None


def _names(db: Session, rows: list) -> Dict[str, str]:
    from ...models import HDAgent
    if not rows:
        return {}
    return {a.user: a.agent_name or a.user for a in
            db.query(HDAgent).filter(HDAgent.tenant_id == rows[0].tenant_id).all()}


def _verdict(t, now: datetime) -> Optional[str]:
    from .dashboard import sla_verdict  # the one SLA definition the dashboard uses
    return sla_verdict(t, None, now)


def _window(now: datetime) -> tuple:
    to_d = now.date()
    return to_d - timedelta(days=WINDOW_DAYS - 1), to_d


# ── 1. open tickets by team and priority ─────────────────────────────────────
def open_by_team_priority(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    now = now or datetime.utcnow()
    groups: Dict[tuple, list] = defaultdict(list)
    for t in rows:
        if (t.status_category or "") != RESOLVED and not getattr(t, "is_merged", False):
            groups[(_team(t), _prio(t))].append(t)
    out = []
    for (team, prio), ts in sorted(groups.items(), key=lambda kv: (kv[0][0] == NO_TEAM, kv[0][0], kv[0][1])):
        oldest = min((t.created_at for t in ts if t.created_at), default=None)
        out.append({"team": team, "priority": prio[1], "open": len(ts),
                    "unassigned": sum(1 for t in ts if not t.assigned_agent),
                    "breached": sum(1 for t in ts if _verdict(t, now) == "breached"),
                    "oldest_opened": oldest.isoformat() if oldest else None,
                    "avg_age_days": _mean([(now - t.created_at).total_seconds() / 86400 for t in ts if t.created_at])})
    return _rows(out)


# ── 2. SLA breaches this month ───────────────────────────────────────────────
def sla_breaches_month(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    now = now or datetime.utcnow()
    start = datetime(now.year, now.month, 1)
    names, out = _names(db, rows), []
    for t in rows:
        if _verdict(t, now) != "breached":
            continue
        for kind, due, done in (("First response", t.response_by, t.first_responded_on),
                                ("Resolution", t.resolution_by, t.resolution_date)):
            if not due or not (start <= due <= now) or (done and done <= due):
                continue
            out.append({"ticket": t.id, "subject": t.subject, "process": _human(t.process or "incident"),
                        "team": _team(t), "priority": _prio(t)[1],
                        "assigned_to": names.get(t.assigned_agent, t.assigned_agent) if t.assigned_agent else UNASSIGNED,
                        "missed": kind, "due": due.isoformat(), "done": done.isoformat() if done else "Not yet",
                        "hours_late": _hours(due, done or now)})
    out.sort(key=lambda r: r["due"])
    return _rows(out)


# ── 3. created vs resolved per day ───────────────────────────────────────────
def created_resolved_daily(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    # shortcut: counts come from the newest 10,000 tickets the engine hands over (MAX_EXPORT_ROWS);
    # a tenant creating more than that in 30 days needs a SQL GROUP BY instead.
    now = now or datetime.utcnow()
    from_d, to_d = _window(now)
    created, resolved = defaultdict(int), defaultdict(int)
    for t in rows:
        if t.created_at:
            created[t.created_at.date()] += 1
        if t.resolution_date and (t.status_category or "") == RESOLVED:
            resolved[t.resolution_date.date()] += 1
    out, d = [], from_d
    while d <= to_d:
        out.append({"day": d.isoformat(), "created": created[d], "resolved": resolved[d],
                    "net_change": created[d] - resolved[d]})
        d += timedelta(days=1)
    return out


# ── 4. agent performance (TAT, FCR, utilisation) ─────────────────────────────
def agent_performance(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    from . import agent_metrics
    now = now or datetime.utcnow()
    from_d, to_d = _window(now)
    lo, hi = datetime.combine(from_d, datetime.min.time()), datetime.combine(to_d + timedelta(days=1), datetime.min.time())
    inside = lambda dt: bool(dt) and lo <= dt < hi  # noqa: E731
    mine: Dict[str, list] = defaultdict(list)
    for t in rows:
        if t.assigned_agent:
            mine[t.assigned_agent].append(t)
    if not mine:
        return []
    resolved = {a: [t for t in ts if inside(t.resolution_date)] for a, ts in mine.items()}
    extra = agent_metrics.for_agents(db, rows[0].tenant_id, from_d, to_d, resolved)
    names, out = _names(db, rows), []
    for agent, ts in mine.items():
        new = [t for t in ts if inside(t.created_at)]
        done = resolved[agent]
        # r12: the dashboard leaderboard's SLA figure - met / (met + breached) over the same tickets
        # (assigned and created in the window), judged by sla_state's one live rule
        verdicts = [v for v in (_verdict(t, now) for t in new) if v]
        x = extra.get(agent, {})
        out.append({"agent": names.get(agent, agent), "assigned": len(new), "resolved": len(done),
                    "open_now": sum(1 for t in ts if (t.status_category or "") != RESOLVED),
                    "avg_first_response_hours": _avg_hours((t.created_at, t.first_responded_on) for t in new),
                    "avg_resolution_hours": _avg_hours((t.created_at, t.resolution_date) for t in done),
                    "sla_pct": _pct(verdicts.count("met"), len(verdicts)),
                    "fcr_pct": x.get("fcr_pct"), "utilisation_pct": x.get("utilisation_pct"),
                    "logged_hours": x.get("logged_hours")})
    out.sort(key=lambda r: (-r["resolved"], r["agent"]))
    return _rows(out)


# ── 5. change success rate ───────────────────────────────────────────────────
OUTCOMES = ("successful", "successful_with_issues", "failed", "rolled_back")


def _pir(t) -> Optional[dict]:
    try:
        p = json.loads(t.pir) if t.pir else None
    except (TypeError, ValueError):
        return None
    return p if isinstance(p, dict) and p.get("outcome") in OUTCOMES else None


def change_success(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    months: Dict[str, dict] = {}
    for t in rows:
        if (t.process or "") != "change":
            continue
        pir = _pir(t)
        when = (pir or {}).get("reviewed_at") or (t.resolution_date.isoformat() if t.resolution_date else None)
        if not pir and (t.approval_state or "") != "closed":
            continue  # not implemented yet: no outcome to count
        m = months.setdefault((when or "")[:7] or "Undated", {o: 0 for o in OUTCOMES} | {"closed_without_review": 0})
        m[pir["outcome"] if pir else "closed_without_review"] += 1
    out = []
    total = {o: 0 for o in OUTCOMES} | {"closed_without_review": 0}
    for month in sorted(months):
        m = months[month]
        for k, v in m.items():
            total[k] += v
        out.append(_change_row(month, m))
    if out:
        out.append(_change_row("All months", total))
    return out


def _change_row(month: str, m: dict) -> dict:
    reviewed = sum(m[o] for o in OUTCOMES)
    return {"month": month, "reviewed": reviewed, **{o: m[o] for o in OUTCOMES},
            "closed_without_review": m["closed_without_review"],
            "success_rate_pct": _pct(m["successful"] + m["successful_with_issues"], reviewed)}


# ── 6. problem / known-error register ────────────────────────────────────────
def problem_register(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    from .html_sanitize import html_to_text
    out = []
    for t in rows:
        if (t.process or "") != "problem":
            continue
        try:
            linked = len(json.loads(t.linked_incident_ids or "[]"))
        except (TypeError, ValueError):
            linked = 0
        out.append({"problem": t.id, "subject": t.subject, "status": t.status.label_agent if t.status else None,
                    "priority": _prio(t)[1], "team": _team(t), "known_error": bool(t.known_error),
                    "root_cause": html_to_text(t.root_cause)[:2000] or None,
                    "workaround": html_to_text(t.workaround)[:2000] or None,
                    "linked_incidents": linked,
                    "opened": t.created_at.isoformat() if t.created_at else None,
                    "resolved": t.resolution_date.isoformat() if t.resolution_date else None})
    out.sort(key=lambda r: (not r["known_error"], -(r["problem"] or 0)))
    return _rows(out)


# ── 7. contract expiry (next 90 days) ────────────────────────────────────────
def contract_expiry(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    from ...models import GRCUser, HDCustomer, HDDepartment
    from ..contracts.service import days_left
    now = now or datetime.utcnow()
    # days left = the Contracts list's own rule (workspace-local today -> end date)
    due = [c for c in rows if c.end_date and (c.status or "") != "terminated"
           and 0 <= days_left(c, c.end_date, now) <= CONTRACT_DAYS]
    if not due:
        return []
    tid = due[0].tenant_id
    cust = dict(db.query(HDCustomer.id, HDCustomer.customer_name).filter(HDCustomer.tenant_id == tid).all())
    dept = dict(db.query(HDDepartment.id, HDDepartment.name).filter(HDDepartment.tenant_id == tid).all())
    owners = {u.id: u.display_name or u.email for u in
              db.query(GRCUser).filter(GRCUser.id.in_({c.owner_user_id for c in due if c.owner_user_id})).all()}
    out = []
    for c in sorted(due, key=lambda c: c.end_date):
        party = (cust.get(c.customer_id) if c.kind == "customer" else dept.get(c.department_id)
                 if c.kind == "internal" else c.supplier_name)
        out.append({"reference": c.reference, "title": c.title, "kind": _human(c.kind), "party": party,
                    "end_date": c.end_date.date().isoformat(), "days_left": days_left(c, c.end_date, now),
                    "auto_renew": bool(c.auto_renew), "notice_days": c.notice_days, "value": c.value,
                    "currency": c.currency, "owner": owners.get(c.owner_user_id)})
    return _rows(out)


# ── 8. CSAT summary ──────────────────────────────────────────────────────────
def csat_summary(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    rated = [t for t in rows if t.feedback_rating is not None]
    if not rated:
        return []
    names = _names(db, rated)
    groups: Dict[tuple, list] = {("Overall", "All tickets"): rated}
    for t in rated:
        groups.setdefault(("Team", _team(t)), []).append(t)
        groups.setdefault(("Agent", names.get(t.assigned_agent, t.assigned_agent) if t.assigned_agent else UNASSIGNED),
                          []).append(t)
    order = {"Overall": 0, "Team": 1, "Agent": 2}
    out = []
    for (dim, group), ts in sorted(groups.items(), key=lambda kv: (order[kv[0][0]], -len(kv[1]), kv[0][1])):
        stars = [float(t.feedback_rating) * 5 for t in ts]  # feedback_rating is stored 0..1
        out.append({"breakdown": dim, "group": group, "responses": len(ts), "avg_rating": _mean(stars),
                    "satisfied_pct": _pct(sum(1 for s in stars if s >= 4), len(ts)),
                    "dissatisfied": sum(1 for s in stars if s <= 2)})
    return _rows(out)


# ── 9. OLA / underpinning-contract legs (r18) ───────────────────────────────
def ola_legs(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    """Every OLA / UC leg of these tickets: the drill list behind ola_by_team_month. "Caused SLA breach" =
    the leg breached on a ticket whose SLA breached (the dashboard's one breach rule)."""
    from . import ola
    from ...models import HDOLALeg
    now = now or datetime.utcnow()
    by_id = {t.id: t for t in rows}
    if not by_id:
        return []
    tid = rows[0].tenant_id
    legs = []
    ids = list(by_id)
    for i in range(0, len(ids), 1000):  # keep the IN list bounded
        legs += db.query(HDOLALeg).filter(HDOLALeg.tenant_id == tid, HDOLALeg.ticket_id.in_(ids[i:i + 1000])).all()
    names, verdicts, out = ola.party_names(db, tid, legs), {}, []
    for leg in sorted(legs, key=lambda x: (x.started_at, x.id), reverse=True):
        t = by_id[leg.ticket_id]
        if t.id not in verdicts:
            verdicts[t.id] = _verdict(t, now)
        st = ola.state(leg, now)
        out.append({"ticket": t.id, "subject": t.subject, "month": leg.started_at.strftime("%Y-%m"),
                    "kind": ola.KIND_LABEL[leg.kind], "party": ola.party(leg, names),
                    "started": leg.started_at.isoformat(),
                    "stopped": leg.stopped_at.isoformat() if leg.stopped_at else "Running",
                    "stop_reason": ola.REASON_LABEL.get(leg.stop_reason or "", ""),
                    "response_due": leg.response_due.isoformat() if leg.response_due else None,
                    "resolve_due": leg.resolve_due.isoformat() if leg.resolve_due else None,
                    "result": ola.STATE_LABEL[st],
                    "ticket_sla": (verdicts[t.id] or "").capitalize() or "No verdict yet",
                    "caused_sla_breach": st == "breached" and verdicts[t.id] == "breached"})
    return _rows(out)


def ola_by_team_month(db: Session, rows: list, now: Optional[datetime] = None) -> List[dict]:
    """OLA / UC legs met and breached per team (or supplier) per month started, counted from ola_legs' own
    rows so each figure equals its drill list (ola_legs filtered to that month, kind and party)."""
    groups: Dict[tuple, list] = defaultdict(list)
    for r in ola_legs(db, rows, now):
        groups[(r["month"], r["kind"], r["party"])].append(r)
    out = []
    for (month, kind, party), rs in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
        n = {k: sum(1 for r in rs if r["result"] == k) for k in ("Met", "Breached", "Running", "Paused")}
        out.append({"month": month, "kind": kind, "party": party, "legs": len(rs), "met": n["Met"],
                    "breached": n["Breached"], "running": n["Running"] + n["Paused"],
                    "met_pct": _pct(n["Met"], n["Met"] + n["Breached"]),
                    "caused_sla_breach": sum(1 for r in rs if r["caused_sla_breach"])})
    return out


BUILDERS = {
    "hd_std_open_by_team": open_by_team_priority,
    "hd_std_sla_breaches": sla_breaches_month,
    "hd_std_daily_flow": created_resolved_daily,
    "hd_std_agent_performance": agent_performance,
    "hd_std_change_success": change_success,
    "hd_std_problem_register": problem_register,
    "hd_std_contract_expiry": contract_expiry,
    "hd_std_csat": csat_summary,
    "hd_std_ola": ola_by_team_month,
    "hd_std_ola_legs": ola_legs,
}


def build(key: str, db: Session, rows: list) -> List[dict]:
    return BUILDERS[key](db, rows)
