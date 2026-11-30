"""MIS / TAT (turnaround time) for the Help Desk dashboard, RFP row 35 (round-3 reports).

First-response and resolution time per team, per priority and per agent over the
dashboard window (tickets CREATED in [from, to], the same window as the KPIs):

  first response  created -> first_responded_on, wall-clock hours (the KPI definition)
  resolution      created -> resolution_date, wall-clock hours
  within SLA %    first_responded_on <= response_by (resolution_date <= resolution_by) over
                  the tickets that have both the timestamp and a target; no target = not counted

The same rows back the `helpdesk_tat` Report Builder dataset (reporting_router), so a TAT
report can be built, saved and emailed on a schedule like any other dataset.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ...models import GRCUser, HDAgent, HDTicket, get_db
from ...routers.auth_router import require_auth
from .common import require_view, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk analytics (native)"])

DIMENSIONS = (("team", "Team"), ("priority", "Priority"), ("agent", "Agent"))
NO_TEAM, NO_PRIORITY = "No team", "No priority"

# Column order of the flat table (export file + Report Builder dataset).
FIELDS = [
    "dimension", "group", "tickets",
    "responded", "avg_first_response_hours", "median_first_response_hours", "first_response_sla_pct",
    "resolved", "avg_resolution_hours", "median_resolution_hours", "resolution_sla_pct",
]
LABELS = {
    "dimension": "Breakdown", "group": "Group", "tickets": "Tickets",
    "responded": "Responded", "avg_first_response_hours": "Avg first response",
    "median_first_response_hours": "Median first response",
    "first_response_sla_pct": "First response within SLA %",
    "resolved": "Resolved", "avg_resolution_hours": "Avg resolution",
    "median_resolution_hours": "Median resolution", "resolution_sla_pct": "Resolution within SLA %",
    "utilisation_pct": "Utilisation %", "fcr_pct": "First-contact resolution %",
}


def _hours(start, end) -> Optional[float]:
    if not start or not end or end < start:
        return None
    return (end - start).total_seconds() / 3600


def _r(v) -> Optional[float]:
    return None if v is None else round(v, 2)


def _pct(n: int, d: int) -> Optional[float]:
    return round(n / d * 100, 1) if d else None


def figures(tickets: List[HDTicket]) -> dict:
    """The TAT figures for one group of tickets."""
    fr = [h for h in (_hours(t.created_at, t.first_responded_on) for t in tickets) if h is not None]
    res = [h for h in (_hours(t.created_at, t.resolution_date) for t in tickets) if h is not None]
    fr_judged = [t for t in tickets if t.first_responded_on and t.response_by]
    res_judged = [t for t in tickets if t.resolution_date and t.resolution_by]
    return {
        "tickets": len(tickets),
        "responded": len(fr),
        "avg_first_response_hours": _r(statistics.fmean(fr)) if fr else None,
        "median_first_response_hours": _r(statistics.median(fr)) if fr else None,
        "first_response_sla_pct": _pct(sum(1 for t in fr_judged if t.first_responded_on <= t.response_by),
                                       len(fr_judged)),
        "first_response_judged": len(fr_judged),  # the % denominator (drill: fr_sla=within,late)
        "resolved": len(res),
        "avg_resolution_hours": _r(statistics.fmean(res)) if res else None,
        "median_resolution_hours": _r(statistics.median(res)) if res else None,
        "resolution_sla_pct": _pct(sum(1 for t in res_judged if t.resolution_date <= t.resolution_by),
                                   len(res_judged)),
        "resolution_judged": len(res_judged),
    }


def _priority_key(t) -> tuple:
    p = t.priority
    if not p:
        return (10 ** 6, NO_PRIORITY)
    return (p.rank if p.rank is not None else 10 ** 5, p.name or p.level)


def breakdown(tickets: Iterable[HDTicket], names: Dict[str, str]) -> Dict[str, List[dict]]:
    """{team: [...], priority: [...], agent: [...]} rows, busiest first (priority by rank)."""
    groups: Dict[str, dict] = {d: defaultdict(list) for d, _ in DIMENSIONS}
    for t in tickets:
        groups["team"][t.team.name if t.team else NO_TEAM].append(t)
        groups["priority"][_priority_key(t)].append(t)
        if t.assigned_agent:
            groups["agent"][t.assigned_agent].append(t)
    out = {
        "team": [{"group": k, **figures(v)} for k, v in groups["team"].items()],
        "priority": [{"group": k[1], **figures(v)} for k, v in sorted(groups["priority"].items())],
        "agent": [{"group": names.get(k) or k, "agent": k, **figures(v)} for k, v in groups["agent"].items()],
    }
    for d in ("team", "agent"):
        out[d].sort(key=lambda r: (-r["tickets"], r["group"]))
    return out


def _agent_names(db: Session, tid: int) -> Dict[str, str]:
    return {a.user: a.agent_name for a in db.query(HDAgent).filter(HDAgent.tenant_id == tid).all()}


def tat(db: Session, tid: int, from_date=None, to_date=None, agent: Optional[str] = None) -> dict:
    """Dashboard TAT over tickets created in the window. `agent` (a non-manager's own email)
    limits only the per-agent rows; team and priority stay tenant-wide like the KPIs."""
    from .dashboard import _to_date  # lazy: dashboard imports this module's labels
    now = datetime.utcnow()
    to_d = _to_date(to_date, now.date())
    from_d = _to_date(from_date, to_d - timedelta(days=29))
    lo = datetime.combine(from_d, datetime.min.time())
    hi = datetime.combine(to_d + timedelta(days=1), datetime.min.time())
    from . import team_scope  # r6-dash: the same "own team" scope as the KPIs and the ticket list
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.created_at >= lo, HDTicket.created_at < hi,
                    *team_scope.where(db))
            .all())
    out = breakdown(rows, _agent_names(db, tid))
    if agent:
        out["agent"] = [r for r in out["agent"] if r["agent"] == agent]
    return {"from_date": from_d.isoformat(), "to_date": to_d.isoformat(),
            "overall": figures(rows), "by_team": out["team"], "by_priority": out["priority"],
            "by_agent": out["agent"]}


def flat_rows(by: Dict[str, List[dict]]) -> List[dict]:
    """One flat table: every team row, then priority, then agent (labelled by dimension)."""
    return [{"dimension": label, **r} for key, label in DIMENSIONS for r in by.get(key, [])]


def report_rows(db: Session, rows: List[HDTicket]) -> List[dict]:
    """Report Builder `helpdesk_tat` rows over the tickets its filters matched."""
    if not rows:
        return []
    names = _agent_names(db, rows[0].tenant_id)
    return [{k: r.get(k) for k in FIELDS} for r in flat_rows(breakdown(rows, names))]


def _safe(v):
    """A text cell can't start a spreadsheet formula (team / agent names are user data)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


# ─── endpoints ───────────────────────────────────────────────────────────────
def _scope_agent(db: Session, user: GRCUser) -> Optional[str]:
    from .dashboard import _is_manager  # same gate as /dashboard-agent-performance
    return None if _is_manager(db, user) else user.email


@router.get("/dashboard-tat")
def dashboard_tat(from_date: Optional[str] = None, to_date: Optional[str] = None,
                  db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_view)):
    """TAT per team / priority / agent. A non-manager sees only their own agent row."""
    return tat(db, tenant_id(db), from_date, to_date, _scope_agent(db, current_user))


@router.get("/dashboard-tat/export")
def dashboard_tat_export(format: str = Query("xlsx", pattern="^(csv|xlsx)$"),
                         from_date: Optional[str] = None, to_date: Optional[str] = None,
                         db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth),
                         _: bool = Depends(require_view)):
    """The dashboard as a file: the KPI summary (info sheet) and the TAT table, with the
    agent rows carrying utilisation and first-contact resolution. Same gate as the page."""
    from . import dashboard
    from ...routers.search_router import _report_export  # lazy: no load-time coupling
    tid = tenant_id(db)
    agent = _scope_agent(db, current_user)
    data = tat(db, tid, from_date, to_date, agent)
    perf = {r["agent"]: r for r in dashboard.agent_performance(
        db, tid, data["from_date"], data["to_date"], agent)["agents"]}
    for r in data["by_agent"]:
        p = perf.get(r["agent"], {})
        r["utilisation_pct"], r["fcr_pct"] = p.get("utilisation_pct"), p.get("fcr_pct")
    from ..report_scheduler import house_dates, tenant_tz  # the standard reports' format + zone
    cols = FIELDS + ["utilisation_pct", "fcr_pct"]
    # times in the dashboard's own unit ("12m", "3.7h", "2.3d"), in the CSV and the workbook alike
    cell = lambda c, v: house_dates.fmt_hours(v) if c.endswith("_hours") else _safe(v)  # noqa: E731
    rows = [[cell(c, r.get(c)) for c in cols]
            for r in flat_rows({"team": data["by_team"], "priority": data["by_priority"],
                                "agent": data["by_agent"]})]
    k = dashboard.analytics(db, tid, data["from_date"], data["to_date"])
    tz_name = tenant_tz.tenant_tz_name(db, tid)
    day = lambda s: house_dates.cell(s, None)  # noqa: E731 - a calendar date is never shifted
    info = [("Report", "Help Desk dashboard: MIS / TAT"),
            ("Window", f"{day(data['from_date'])} to {day(data['to_date'])} (tickets created)"),
            ("Generated", f"{house_dates.fmt_datetime(datetime.utcnow(), tenant_tz.zone(tz_name))} ({tz_name})"),
            ("Tickets", k["total"]), ("SLA fulfilled %", k["sla_fulfilled_pct"]),
            ("Avg first response", house_dates.fmt_hours(k["avg_first_response_hours"]) or "—"),
            ("Avg resolution", house_dates.fmt_hours(None if k["avg_resolution_days"] is None
                                                     else k["avg_resolution_days"] * 24) or "—"),
            ("Avg feedback (/5)", k["avg_feedback_rating"])]
    return _report_export(f"helpdesk-tat-{data['from_date']}-to-{data['to_date']}",
                          [LABELS[c] for c in cols], rows, format, title="Help Desk TAT", info=info,
                          csv_info=True)


if __name__ == "__main__":
    assert _hours(datetime(2026, 1, 1, 9), datetime(2026, 1, 1, 11)) == 2.0
    assert _hours(datetime(2026, 1, 1, 9), datetime(2026, 1, 1, 8)) is None
    assert _pct(1, 4) == 25.0 and _pct(0, 0) is None
    assert _safe("=HYPERLINK(1)") == "'=HYPERLINK(1)" and _safe("Ops") == "Ops" and _safe(3) == 3
    print("tat self-check ok")
