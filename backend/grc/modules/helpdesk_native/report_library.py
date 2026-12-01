"""Help Desk report library (Halo gap #3, rows 61-62): the builders behind the ready-made reports.

Each builder gets the ticket rows the Report Builder engine has already scoped (tenant, "restrict
tickets to own team", and the report's parameters as filters: created between, team, department,
priority, process) and returns grouped rows, exactly like std_reports. The catalogue (titles, the
(i) purpose, chart, columns) is grc/services/hd_report_catalog.py.

The dashboard rule (drill.py): every count a row shows that the ticket list can filter on carries
``_drill[column]`` = the list filters that open exactly those tickets (the frontend adds the
report's parameters). They use the list's own definitions: drill.sla_state for SLA met / breached /
at risk, drill.status_category for open, the dashboard's age buckets, drill._has for "responded" /
"resolved" / "rated", drill.stars for CSAT, tickets.ticket_channel for the channel, and
agent_metrics.first_contact for FCR. ``_drill`` is never exported (it is not a dataset column).

GET /helpdesk/report-library lists the catalogue (what the caller may run) and the parameter choices.
"""
from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ...models import GRCUser, get_db
from ...routers.auth_router import require_auth
from ...services.hd_report_catalog import CATALOG, LIBRARY
from . import drill as D
from .common import tenant_id
from .std_reports import _human, _mean, _names, _pct, _rows

NONE = D.NONE
OPEN = "__open"
NO_TEAM, NO_PRIORITY, NO_CATEGORY, NO_DEPT, UNASSIGNED = "No team", "No priority", "No category", "No department", "Unassigned"
AT_RISK_HOURS = 24
TOP_CIS = 50
# the dashboard's backlog-aging buckets (_dash.tsx AGE_BUCKETS; the list's ?age= filter)
AGE_BUCKETS = (("d0", "Under 1 day", 0, 1), ("d1", "1-3 days", 1, 3), ("d3", "3-7 days", 3, 7),
               ("d7", "7-14 days", 7, 14), ("d14", "14+ days", 14, float("inf")))
PROCESSES = ("incident", "service_request", "problem", "change", "question")


# ─── shared definitions (the ticket list's) ──────────────────────────────────
def _team(t) -> Optional[str]:
    return t.team.name if t.team else None


def _prio(t) -> Optional[str]:
    p = t.priority
    return (p.name or p.level) if p else None


def _prio_rank(t) -> tuple:
    p = t.priority
    return (10 ** 6, "") if not p else (p.rank if p.rank is not None else 10 ** 5, p.name or p.level or "")


def _cat(t) -> Optional[str]:
    return t.ticket_type.name if t.ticket_type else None


def _dept(t) -> Optional[str]:
    return t.department.name if t.department else None


def _open(t) -> bool:
    return D.status_category(t) != "Resolved"


def _resolved(t) -> bool:
    return D._has(t, "resolution")


def _hours_of(t, what: str) -> Optional[float]:
    s = D.duration_s(t, what)
    return None if s is None else s / 3600


def _avg(vals) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return round(statistics.fmean(vals), 2) if vals else None


def _median(vals) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return round(statistics.median(vals), 2) if vals else None


def _month(dt: Optional[datetime]) -> Optional[str]:
    return dt.strftime("%Y-%m") if dt else None


def _month_drill(m: str) -> dict:
    y, mo = int(m[:4]), int(m[5:7])
    last = (date(y + mo // 12, mo % 12 + 1, 1) - timedelta(days=1))
    return {"created_from": f"{m}-01", "created_to": last.isoformat()}


def _key(v) -> str:
    return NONE if v is None else v


def _group(rows: list, key: Callable) -> Dict:
    g: Dict = defaultdict(list)
    for t in rows:
        g[key(t)].append(t)
    return g


def _verdicts(ts: list, now: datetime) -> Counter:
    return Counter(D.sla_state(t, now) for t in ts)


def _iso(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


def _agent_label(names: dict, email: Optional[str]) -> str:
    return names.get(email, email) if email else UNASSIGNED


def _text(html: Optional[str], n: int = 1000) -> Optional[str]:
    from .html_sanitize import html_to_text
    return (html_to_text(html)[:n] or None) if html else None


# ─── SLA ────────────────────────────────────────────────────────────────────
def _sla_rows(rows: list, now: datetime, key: Callable, col: str, none_label: str, drill_key: Optional[str],
              order: Optional[Callable] = None) -> List[dict]:
    out = []
    groups = _group(rows, key)
    for k in sorted(groups, key=order or (lambda k: (k is None, str(k)))):
        ts = groups[k]
        v = _verdicts(ts, now)
        base = {drill_key: _key(k)} if drill_key else {}
        out.append({col: k if k is not None else none_label, "tickets": len(ts), "met": v["met"],
                    "breached": v["breached"], "met_pct": _pct(v["met"], v["met"] + v["breached"]),
                    "_drill": {"tickets": base, "met": {**base, "sla": "met"}, "breached": {**base, "sla": "breached"}}})
    return out


def sla_by_team(db, rows, now=None):
    return _rows(_sla_rows(rows, now or datetime.utcnow(), _team, "team", NO_TEAM, "team"))


def sla_by_priority(db, rows, now=None):
    rank = {_prio(t): _prio_rank(t) for t in rows}
    return _rows(_sla_rows(rows, now or datetime.utcnow(), _prio, "priority", NO_PRIORITY, "priority",
                           order=lambda k: rank.get(k, (10 ** 7, ""))))


def sla_by_category(db, rows, now=None):
    return _rows(_sla_rows(rows, now or datetime.utcnow(), _cat, "category", NO_CATEGORY, "category"))


def sla_by_month(db, rows, now=None):
    out = _sla_rows([t for t in rows if t.created_at], now or datetime.utcnow(), lambda t: _month(t.created_at),
                    "month", "", None)
    for r in out:
        md = _month_drill(r["month"])
        r["_drill"] = {k: {**md, **v} for k, v in r["_drill"].items()}
    return _rows(out)


def sla_by_agent(db, rows, now=None):
    names = _names(db, rows)
    out = _sla_rows(rows, now or datetime.utcnow(), lambda t: t.assigned_agent, "agent", UNASSIGNED, "agent")
    for r in out:
        r["agent"] = _agent_label(names, None if r["agent"] == UNASSIGNED else r["agent"])
    out.sort(key=lambda r: (-r["breached"], r["agent"]))
    return _rows(out)


def at_risk(db, rows, now=None):
    now = now or datetime.utcnow()
    names, out = _names(db, rows), []
    for t in rows:
        if D.sla_state(t, now) != "at_risk":
            continue
        due = D._next_due(t)
        out.append({"ticket": t.id, "subject": t.subject, "process": _human(t.process or "incident"),
                    "priority": _prio(t) or NO_PRIORITY, "team": _team(t) or NO_TEAM,
                    "assigned_to": _agent_label(names, t.assigned_agent), "due": _iso(due),
                    "hours_left": round((due - now).total_seconds() / 3600, 1) if due else None})
    out.sort(key=lambda r: r["due"] or "")
    return _rows(out)


def _findings(db, rows) -> set:
    if not rows:
        return set()
    try:
        from grc.services import itsm_service
        return set(itsm_service.native_ticket_origins(db, rows[0].tenant_id, [str(t.id) for t in rows]))
    except Exception:  # noqa: BLE001 — the dashboard's channel breakdown falls back the same way
        return set()


def vuln_sla(db, rows, now=None):
    now = now or datetime.utcnow()
    found = _findings(db, rows)
    vuln = [t for t in rows if str(t.id) in found]
    rank = {_prio(t): _prio_rank(t) for t in vuln}
    groups = _group(vuln, _prio)
    out = []
    for k in sorted(groups, key=lambda k: rank.get(k, (10 ** 7, ""))):
        ts, v = groups[k], _verdicts(groups[k], now)
        base = {"channel": "Security finding", "priority": _key(k)}
        out.append({"priority": k or NO_PRIORITY, "tickets": len(ts), "open": sum(1 for t in ts if _open(t)),
                    "met": v["met"], "breached": v["breached"], "at_risk": v["at_risk"],
                    "met_pct": _pct(v["met"], v["met"] + v["breached"]),
                    "_drill": {"tickets": base, "open": {**base, "status": OPEN}, "met": {**base, "sla": "met"},
                               "breached": {**base, "sla": "breached"}, "at_risk": {**base, "sla": "at_risk"}}})
    return _rows(out)


# ─── service desk ────────────────────────────────────────────────────────────
def backlog_ageing(db, rows, now=None):
    now = now or datetime.utcnow()
    counts = {b[0]: [] for b in AGE_BUCKETS}
    for t in rows:
        if not (_open(t) and t.created_at):
            continue
        days = (now - t.created_at).total_seconds() / 86400
        key = next((b[0] for b in AGE_BUCKETS if b[2] <= days < b[3]), AGE_BUCKETS[-1][0])
        counts[key].append(t)
    out = []
    for key, label, _, _ in AGE_BUCKETS:
        ts = counts[key]
        base = {"status": OPEN, "age": key}
        out.append({"age": label, "open": len(ts), "unassigned": sum(1 for t in ts if not t.assigned_agent),
                    "breached": sum(1 for t in ts if D.sla_state(t, now) == "breached"),
                    "_drill": {"open": base, "unassigned": {**base, "agent": NONE},
                               "breached": {**base, "sla": "breached"}}})
    return out


def _reopened_ids(db, tid: int, ts: list) -> set:
    from ...models import HDTicketActivity, HDTicketStatus
    from .agent_metrics import STATUS_PREFIX, reopened
    ids = [t.id for t in ts]
    if not ids:
        return set()
    resolved_labels = {s.label_agent for s in db.query(HDTicketStatus).filter(
        HDTicketStatus.tenant_id == tid, HDTicketStatus.category == "Resolved")}
    history: Dict[int, List[str]] = defaultdict(list)
    for i, action in (db.query(HDTicketActivity.ticket_id, HDTicketActivity.action)
                      .filter(HDTicketActivity.tenant_id == tid, HDTicketActivity.ticket_id.in_(ids),
                              HDTicketActivity.action.like(STATUS_PREFIX + "%"))
                      .order_by(HDTicketActivity.created_at.asc(), HDTicketActivity.id.asc())):
        history[i].append(action[len(STATUS_PREFIX):])
    return {i for i in ids if reopened(history.get(i, []), resolved_labels)}


def reopen_rate(db, rows, now=None):
    done = [t for t in rows if _resolved(t)]
    again = _reopened_ids(db, done[0].tenant_id, done) if done else set()
    out = []
    for k, ts in sorted(_group(done, _team).items(), key=lambda kv: (kv[0] is None, str(kv[0]))):
        n = sum(1 for t in ts if t.id in again)
        out.append({"team": k or NO_TEAM, "resolved": len(ts), "reopened": n, "reopen_pct": _pct(n, len(ts)),
                    "_drill": {"resolved": {"team": _key(k), "has": "resolution"}}})
    return _rows(out)


def fcr(db, rows, now=None):
    from .agent_metrics import first_contact
    done = [t for t in rows if _resolved(t)]
    ids = first_contact(db, done[0].tenant_id, done) if done else set()
    out = []
    for k, ts in sorted(_group(done, _team).items(), key=lambda kv: (kv[0] is None, str(kv[0]))):
        n = sum(1 for t in ts if t.id in ids)
        base = {"team": _key(k), "has": "resolution"}
        out.append({"team": k or NO_TEAM, "resolved": len(ts), "fcr": n, "fcr_pct": _pct(n, len(ts)),
                    "_drill": {"resolved": base, "fcr": {**base, "fcr": "1"}}})
    return _rows(out)


def mtta_mttr(db, rows, now=None):
    rank = {_prio(t): _prio_rank(t) for t in rows}
    groups = _group(rows, _prio)
    out = []
    for k in sorted(groups, key=lambda k: rank.get(k, (10 ** 7, ""))):
        resp = [t for t in groups[k] if D._has(t, "response")]
        done = [t for t in groups[k] if _resolved(t)]
        res_h = [_hours_of(t, "resolution") for t in done]
        base = {"priority": _key(k)}
        out.append({"priority": k or NO_PRIORITY, "responded": len(resp),
                    "mtta_hours": _avg(_hours_of(t, "first_response") for t in resp), "resolved": len(done),
                    "mttr_hours": _avg(res_h), "median_resolution_hours": _median(res_h),
                    "_drill": {"responded": {**base, "has": "response"}, "resolved": {**base, "has": "resolution"}}})
    return _rows(out)


def _channels(db, rows) -> Dict[int, str]:
    if not rows:
        return {}
    from . import tickets as hd_tickets
    found = _findings(db, rows)
    agents = hd_tickets.agent_emails(db, rows[0].tenant_id)
    return {t.id: hd_tickets.ticket_channel(t, str(t.id) in found, agents) for t in rows}


def channel_mix(db, rows, now=None):
    ch = _channels(db, rows)
    c = Counter(ch.values())
    return _rows([{"channel": k, "tickets": n, "share_pct": _pct(n, len(rows)),
                   "_drill": {"tickets": {"channel": k}}} for k, n in c.most_common()])


def _volume_rows(rows, now, key: Callable, col: str, none_label: str, drill_key: Optional[str]) -> List[dict]:
    out = []
    for k, ts in _group(rows, key).items():
        base = {drill_key: _key(k)} if drill_key else {}
        out.append({col: k if k is not None else none_label, "tickets": len(ts),
                    "open": sum(1 for t in ts if _open(t)), "resolved": sum(1 for t in ts if _resolved(t)),
                    "breached": sum(1 for t in ts if D.sla_state(t, now) == "breached"),
                    "_drill": {"tickets": base, "open": {**base, "status": OPEN},
                               "resolved": {**base, "has": "resolution"}, "breached": {**base, "sla": "breached"}}})
    out.sort(key=lambda r: (-r["tickets"], str(r[col])))
    return out


def top_categories(db, rows, now=None):
    return _rows(_volume_rows(rows, now or datetime.utcnow(), _cat, "category", NO_CATEGORY, "category"))


def by_department(db, rows, now=None):
    return _rows(_volume_rows(rows, now or datetime.utcnow(), _dept, "department", NO_DEPT, "department"))


def top_cis(db, rows, now=None):
    from ...models import HDConfigurationItem
    linked = [t for t in rows if t.ci_id]
    if not linked:
        return []
    names = dict(db.query(HDConfigurationItem.id, HDConfigurationItem.name).filter(
        HDConfigurationItem.tenant_id == linked[0].tenant_id,
        HDConfigurationItem.id.in_({t.ci_id for t in linked})).all())
    out = []
    for ci, ts in _group(linked, lambda t: t.ci_id).items():
        p = Counter((t.process or "incident") for t in ts)
        out.append({"ci": names.get(ci, f"CI #{ci}"), "tickets": len(ts), "incidents": p["incident"],
                    "problems": p["problem"], "changes": p["change"], "open": sum(1 for t in ts if _open(t))})
    out.sort(key=lambda r: (-r["tickets"], r["ci"]))
    return _rows(out[:TOP_CIS])


def process_by_month(db, rows, now=None):
    out = []
    for m, ts in sorted(_group([t for t in rows if t.created_at], lambda t: _month(t.created_at)).items()):
        c = Counter((t.process or "incident") for t in ts)
        md = _month_drill(m)
        out.append({"month": m, **{p: c[p] for p in PROCESSES}, "total": len(ts),
                    "_drill": {"total": md, **{p: {**md, "process": p} for p in PROCESSES}}})
    return out


def resolution_codes(db, rows, now=None):
    done = [t for t in rows if _resolved(t)]
    c = Counter(_human(t.resolution_code) or "Not recorded" for t in done)
    return _rows([{"resolution_code": k, "tickets": n, "share_pct": _pct(n, len(done))} for k, n in c.most_common()])


def unassigned_open(db, rows, now=None):
    now = now or datetime.utcnow()
    out = [{"ticket": t.id, "subject": t.subject, "process": _human(t.process or "incident"),
            "priority": _prio(t) or NO_PRIORITY, "team": _team(t) or NO_TEAM, "created": _iso(t.created_at),
            "age_days": round((now - t.created_at).total_seconds() / 86400, 1) if t.created_at else None,
            "sla": _human(D.sla_state(t, now)) or "No SLA"}
           for t in rows if _open(t) and not t.assigned_agent]
    out.sort(key=lambda r: r["created"] or "")
    return _rows(out)


def major_incidents(db, rows, now=None):
    from ...models import HDTicket
    majors = [t for t in rows if t.is_major]
    if not majors:
        return []
    kids = Counter(p for (p,) in db.query(HDTicket.major_parent_id).filter(
        HDTicket.tenant_id == majors[0].tenant_id, HDTicket.major_parent_id.in_([t.id for t in majors])))
    out = [{"ticket": t.id, "subject": t.subject, "priority": _prio(t) or NO_PRIORITY, "team": _team(t) or NO_TEAM,
            "declared_at": _iso(t.major_declared_at), "declared_by": t.major_declared_by,
            "linked_incidents": kids.get(t.id, 0), "status": t.status.label_agent if t.status else None,
            "resolved": _iso(t.resolution_date),
            "hours_to_resolve": round(_hours_of(t, "resolution"), 1) if _resolved(t) else None}
           for t in majors]
    out.sort(key=lambda r: r["declared_at"] or "", reverse=True)
    return _rows(out)


# ─── agents ──────────────────────────────────────────────────────────────────
def agent_utilisation(db, rows, now=None):
    from . import agent_metrics
    now = now or datetime.utcnow()
    mine = _group([t for t in rows if t.assigned_agent], lambda t: t.assigned_agent)
    if not rows:
        return []
    to_d = now.date()
    extra = agent_metrics.for_agents(db, rows[0].tenant_id, to_d - timedelta(days=29), to_d, {a: [] for a in mine})
    names, out = _names(db, rows), []
    for agent in sorted(mine):  # agents with tickets in scope only (team-restricted viewers)
        ts, x = mine.get(agent, []), extra.get(agent, {})
        base = {"agent": agent}
        out.append({"agent": _agent_label(names, agent), "assigned": len(ts),
                    "resolved": sum(1 for t in ts if _resolved(t)), "open_now": sum(1 for t in ts if _open(t)),
                    "logged_hours_30d": x.get("logged_hours"), "working_hours_30d": x.get("working_hours"),
                    "utilisation_pct": x.get("utilisation_pct"),
                    "_drill": {"assigned": base, "resolved": {**base, "has": "resolution"},
                               "open_now": {**base, "status": OPEN}}})
    out.sort(key=lambda r: (-(r["utilisation_pct"] or 0), r["agent"]))
    return _rows(out)


def worklog_hours(db, rows, now=None):
    from ...models import HDTicketWorklog
    if not rows:
        return []
    by_id = {t.id: t for t in rows}
    logs = db.query(HDTicketWorklog).filter(HDTicketWorklog.tenant_id == rows[0].tenant_id,
                                            HDTicketWorklog.ticket_id.in_(list(by_id))).all()
    names = _names(db, rows)
    groups: Dict[tuple, list] = defaultdict(list)
    for w in logs:
        groups[(_team(by_id[w.ticket_id]) or NO_TEAM, w.agent)].append(w)
    out = [{"team": team, "agent": _agent_label(names, agent), "tickets": len({w.ticket_id for w in ws}),
            "entries": len(ws), "hours": round(sum(w.minutes or 0 for w in ws) / 60, 2),
            "billable_hours": round(sum(w.minutes or 0 for w in ws if w.billable) / 60, 2)}
           for (team, agent), ws in groups.items()]
    out.sort(key=lambda r: (-r["hours"], r["team"], r["agent"]))
    return _rows(out)


# ─── customer satisfaction ───────────────────────────────────────────────────
def csat_trend(db, rows, now=None):
    out = []
    rated = [t for t in rows if t.created_at and D.stars(t.feedback_rating) is not None]
    for m, ts in sorted(_group(rated, lambda t: _month(t.created_at)).items()):
        stars = [D.stars(t.feedback_rating) for t in ts]
        md = _month_drill(m)
        out.append({"month": m, "rated": len(ts), "avg_rating": _mean(stars),
                    "satisfied_pct": _pct(sum(1 for s in stars if s >= 4), len(ts)),
                    "dissatisfied": sum(1 for s in stars if s <= 2),
                    "_drill": {"rated": {**md, "has": "rating"}, "dissatisfied": {**md, "csat": "1,2"}}})
    return out


def csat_low(db, rows, now=None):
    names = _names(db, rows)
    out = [{"ticket": t.id, "subject": t.subject, "team": _team(t) or NO_TEAM,
            "assigned_to": _agent_label(names, t.assigned_agent), "stars": D.stars(t.feedback_rating),
            "comment": (t.feedback_extra or "")[:500] or None, "resolved": _iso(t.resolution_date)}
           for t in rows if (D.stars(t.feedback_rating) or 9) <= 2]
    out.sort(key=lambda r: (r["stars"], -(r["ticket"] or 0)))
    return _rows(out)


# ─── change ──────────────────────────────────────────────────────────────────
def _pir(t) -> Optional[dict]:
    from .std_reports import _pir as pir
    return pir(t)


def change_types(db, rows, now=None):
    changes = [t for t in rows if (t.process or "") == "change"]
    out = []
    for k, ts in sorted(_group(changes, lambda t: t.change_type).items(), key=lambda kv: (kv[0] is None, str(kv[0]))):
        reviews = [p for p in (_pir(t) for t in ts) if p]
        ok = sum(1 for p in reviews if p["outcome"] in ("successful", "successful_with_issues"))
        out.append({"change_type": _human(k) or "Not set", "changes": len(ts),
                    "implemented": sum(1 for t in ts if _pir(t) or (t.approval_state or "") in ("review", "closed")),
                    "successful": ok, "failed": len(reviews) - ok, "success_pct": _pct(ok, len(reviews))})
    return _rows(out)


def failed_changes(db, rows, now=None):
    out = []
    for t in rows:
        p = _pir(t) if (t.process or "") == "change" else None
        if not p or p["outcome"] not in ("failed", "rolled_back"):
            continue
        out.append({"change": t.id, "subject": t.subject, "change_type": _human(t.change_type),
                    "risk": _human(t.change_risk), "outcome": _human(p["outcome"]),
                    "objectives_met": p.get("objectives_met"), "incidents_caused": p.get("incidents_caused"),
                    "lessons_learned": _text(p.get("lessons_learned")), "reviewed_by": p.get("reviewed_by"),
                    "reviewed_at": p.get("reviewed_at")})
    out.sort(key=lambda r: str(r["reviewed_at"] or ""), reverse=True)
    return _rows(out)


def change_calendar(db, rows, now=None):
    from ...models import HDChangeFreeze
    now = now or datetime.utcnow()
    changes = [t for t in rows if (t.process or "") == "change" and t.planned_start and t.planned_end
               and (t.approval_state or "") != "cancelled"]
    if not changes:
        return []
    freezes = db.query(HDChangeFreeze).filter(HDChangeFreeze.tenant_id == changes[0].tenant_id).all()
    out = []
    for m, ts in sorted(_group(changes, lambda t: _month(t.planned_start)).items()):
        c = Counter()
        for t in ts:
            done = t.resolution_date
            c["in_window" if done and t.planned_start <= done <= t.planned_end else
              "late" if done and done > t.planned_end else
              "overdue" if not done and t.planned_end < now else
              "upcoming" if not done else "early"] += 1
            if (t.change_type or "") != "emergency" and any(
                    f.start_at < t.planned_end and t.planned_start < f.end_at for f in freezes):
                c["in_freeze"] += 1
        judged = c["in_window"] + c["late"] + c["overdue"] + c["early"]
        out.append({"month": m, "scheduled": len(ts), "in_window": c["in_window"], "late": c["late"],
                    "overdue": c["overdue"], "upcoming": c["upcoming"], "in_freeze": c["in_freeze"],
                    "compliance_pct": _pct(c["in_window"], judged)})
    return out


# ─── problem ─────────────────────────────────────────────────────────────────
def problem_mttr(db, rows, now=None):
    probs = [t for t in rows if (t.process or "") == "problem"]
    rank = {_prio(t): _prio_rank(t) for t in probs}
    groups = _group(probs, _prio)
    out = []
    for k in sorted(groups, key=lambda k: rank.get(k, (10 ** 7, ""))):
        ts = groups[k]
        done = [t for t in ts if _resolved(t)]
        hrs = [_hours_of(t, "resolution") for t in done]
        base = {"process": "problem", "priority": _key(k)}
        out.append({"priority": k or NO_PRIORITY, "problems": len(ts), "open": sum(1 for t in ts if _open(t)),
                    "resolved": len(done), "mttr_hours": _avg(hrs), "median_hours": _median(hrs),
                    "known_errors": sum(1 for t in ts if t.known_error),
                    "_drill": {"problems": base, "open": {**base, "status": OPEN},
                               "resolved": {**base, "has": "resolution"}}})
    return _rows(out)


def known_errors(db, rows, now=None):
    now = now or datetime.utcnow()
    out = []
    for t in rows:
        if (t.process or "") != "problem" or not t.known_error:
            continue
        try:
            linked = len(json.loads(t.linked_incident_ids or "[]"))
        except (TypeError, ValueError):
            linked = 0
        wa = _text(t.workaround)
        out.append({"problem": t.id, "subject": t.subject, "status": t.status.label_agent if t.status else None,
                    "priority": _prio(t) or NO_PRIORITY, "team": _team(t) or NO_TEAM, "has_workaround": bool(wa),
                    "workaround": wa, "linked_incidents": linked,
                    "age_days": round((now - t.created_at).total_seconds() / 86400, 1) if t.created_at else None})
    out.sort(key=lambda r: (r["has_workaround"], -(r["linked_incidents"] or 0)))
    return _rows(out)


# ─── knowledge and requests ──────────────────────────────────────────────────
def kb_usage(db, rows, now=None):
    from ...models import HDArticle, HDArticleFeedback, HDTicketKBLink
    tid = rows[0].tenant_id if rows else tenant_id(db)
    by_id = {t.id: t for t in rows}
    links: Dict[int, list] = defaultdict(list)
    if by_id:
        for a, i in db.query(HDTicketKBLink.article_id, HDTicketKBLink.ticket_id).filter(
                HDTicketKBLink.tenant_id == tid, HDTicketKBLink.ticket_id.in_(list(by_id))):
            links[a].append(by_id[i])
    votes: Dict[int, Counter] = defaultdict(Counter)
    for a, f in db.query(HDArticleFeedback.article_id, HDArticleFeedback.feedback).filter(
            HDArticleFeedback.tenant_id == tid):
        votes[a][f] += 1
    out = []
    for art in db.query(HDArticle).filter(HDArticle.tenant_id == tid).all():
        ts = links.get(art.id, [])
        if not (art.views or ts):
            continue
        out.append({"article": art.title, "status": art.status, "visibility": _human(art.visibility or "public"),
                    "views": art.views or 0, "helpful": votes[art.id][1], "not_helpful": votes[art.id][2],
                    "linked_tickets": len(ts), "resolved_linked": sum(1 for t in ts if _resolved(t)),
                    "views_per_ticket": round((art.views or 0) / len(ts), 1) if ts else None})
    out.sort(key=lambda r: (-r["views"], -r["linked_tickets"], r["article"]))
    return _rows(out)


def fulfilment(db, rows, now=None):
    from ...models import HDRequestItem
    reqs = [t for t in rows if (t.process or "") == "service_request"]
    if not reqs:
        return []
    items = dict(db.query(HDRequestItem.id, HDRequestItem.name).filter(
        HDRequestItem.tenant_id == reqs[0].tenant_id,
        HDRequestItem.id.in_({t.request_item_id for t in reqs if t.request_item_id})).all())
    key = lambda t: items.get(t.request_item_id) or t.request_category or "Not from the catalogue"  # noqa: E731
    out = []
    for k, ts in _group(reqs, key).items():
        done = [t for t in ts if _resolved(t)]
        hrs = [_hours_of(t, "resolution") for t in done]
        judged = [t for t in done if t.resolution_by]
        out.append({"item": k, "requests": len(ts), "open": sum(1 for t in ts if _open(t)), "fulfilled": len(done),
                    "avg_hours": _avg(hrs), "median_hours": _median(hrs),
                    "within_sla_pct": _pct(sum(1 for t in judged if t.resolution_date <= t.resolution_by), len(judged))})
    out.sort(key=lambda r: (-r["requests"], r["item"]))
    return _rows(out)


# ─── approvals and escalations ───────────────────────────────────────────────
_APPROVAL_KIND = {"request": "Service request approval", "cab": "Change advisory board", "ecab": "Emergency CAB"}


def approvals(db, rows, now=None):
    from ...models import HDApproval
    now = now or datetime.utcnow()
    if not rows:
        return []
    apps = db.query(HDApproval).filter(HDApproval.tenant_id == rows[0].tenant_id,
                                       HDApproval.ticket_id.in_([t.id for t in rows])).all()
    out = []
    for k, aps in sorted(_group(apps, lambda a: a.kind).items(), key=lambda kv: str(kv[0])):
        hrs = [(a.decided_at - a.opened_at).total_seconds() / 3600 for a in aps
               if a.decided_at and a.opened_at and a.decided_at >= a.opened_at]
        pend = [a for a in aps if a.state == "pending"]
        out.append({"kind": _APPROVAL_KIND.get(k, _human(k)), "approvals": len(aps),
                    "approved": sum(1 for a in aps if a.state == "approved"),
                    "rejected": sum(1 for a in aps if a.state == "rejected"), "pending": len(pend),
                    "avg_hours": _avg(hrs), "median_hours": _median(hrs),
                    "oldest_pending_hours": round(max((now - a.opened_at).total_seconds() / 3600 for a in pend
                                                      if a.opened_at), 1) if any(a.opened_at for a in pend) else None})
    return _rows(out)


def _level(key: str, rules: dict) -> tuple:
    if key.startswith("warn1"):
        return (1, "Level 1: first SLA warning")
    if key.startswith("warn2"):
        return (2, "Level 2: second SLA warning")
    if key == "breach":
        return (3, "Level 3: SLA breached")
    if key.startswith("rule:"):
        rid = key[5:]
        return (4, f"Rule: {rules.get(int(rid), 'deleted rule') if rid.isdigit() else rid}")
    return (5, _human(key))


def escalations(db, rows, now=None):
    from ...models import HDEscalationFiring, HDEscalationRule
    if not rows:
        return []
    tid = rows[0].tenant_id
    fired = db.query(HDEscalationFiring).filter(HDEscalationFiring.tenant_id == tid,
                                                HDEscalationFiring.ticket_id.in_([t.id for t in rows])).all()
    rules = dict(db.query(HDEscalationRule.id, HDEscalationRule.name).filter(HDEscalationRule.tenant_id == tid).all())
    groups = _group(fired, lambda f: _level(f.key, rules))
    return _rows([{"level": lvl[1], "tickets": len({f.ticket_id for f in fs}), "escalations": len(fs),
                   "last": _iso(max((f.created_at for f in fs if f.created_at), default=None))}
                  for lvl, fs in sorted(groups.items())])


# ─── MIS ─────────────────────────────────────────────────────────────────────
def tat_monthly(db, rows, now=None):
    from .tat import figures
    now = now or datetime.utcnow()
    out = []
    for m, ts in sorted(_group([t for t in rows if t.created_at], lambda t: _month(t.created_at)).items()):
        f, v = figures(ts), _verdicts(ts, now)
        stars = [s for s in (D.stars(t.feedback_rating) for t in ts) if s is not None]
        md = _month_drill(m)
        out.append({"month": m, "created": len(ts), "resolved": sum(1 for t in ts if _resolved(t)),
                    "open": sum(1 for t in ts if _open(t)),
                    "avg_first_response_hours": f["avg_first_response_hours"],
                    "avg_resolution_hours": f["avg_resolution_hours"], "fr_within_pct": f["first_response_sla_pct"],
                    "res_within_pct": f["resolution_sla_pct"], "sla_met_pct": _pct(v["met"], v["met"] + v["breached"]),
                    "avg_csat": _mean(stars),
                    "_drill": {"created": md, "resolved": {**md, "has": "resolution"}, "open": {**md, "status": OPEN}}})
    return out


BUILDERS: Dict[str, Callable] = {
    "hd_std_sla_by_team": sla_by_team, "hd_std_sla_by_priority": sla_by_priority,
    "hd_std_sla_by_category": sla_by_category, "hd_std_sla_by_month": sla_by_month,
    "hd_std_sla_by_agent": sla_by_agent, "hd_std_at_risk": at_risk, "hd_std_vuln_sla": vuln_sla,
    "hd_std_backlog_ageing": backlog_ageing, "hd_std_reopen_rate": reopen_rate, "hd_std_fcr": fcr,
    "hd_std_mtta_mttr": mtta_mttr, "hd_std_channel_mix": channel_mix, "hd_std_top_categories": top_categories,
    "hd_std_top_cis": top_cis, "hd_std_by_department": by_department, "hd_std_process_by_month": process_by_month,
    "hd_std_resolution_codes": resolution_codes, "hd_std_unassigned_open": unassigned_open,
    "hd_std_major_incidents": major_incidents, "hd_std_agent_utilisation": agent_utilisation,
    "hd_std_worklog_hours": worklog_hours, "hd_std_csat_trend": csat_trend, "hd_std_csat_low": csat_low,
    "hd_std_change_types": change_types, "hd_std_failed_changes": failed_changes,
    "hd_std_change_calendar": change_calendar, "hd_std_problem_mttr": problem_mttr,
    "hd_std_known_errors": known_errors, "hd_std_kb_usage": kb_usage, "hd_std_fulfilment": fulfilment,
    "hd_std_approvals": approvals, "hd_std_escalations": escalations, "hd_std_tat_monthly": tat_monthly,
}


def build(key: str, db: Session, rows: list) -> List[dict]:
    return BUILDERS[key](db, rows)


# ─── the catalogue for the Reports page ──────────────────────────────────────
router = APIRouter(prefix="/helpdesk/report-library", tags=["Help Desk report library"])


@router.get("")
def library(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)) -> dict:
    """The ready-made reports the caller may run (Report Builder datasets hd_std_*), each with its columns,
    chart and (i) purpose, and the parameter choices (teams, departments, priorities, processes)."""
    from ...models import HDDepartment, HDTicketPriority, Team
    from ...routers import reporting_router as rr
    if not rr._user_can(user, db, rr._HD_PERMS):
        raise HTTPException(status_code=403, detail="You need access to Help Desk reports to use the report library.")
    tid = tenant_id(db)
    reports = []
    for key, c in CATALOG.items():
        cols = c["columns"] if key in LIBRARY else rr._HD_STD[key][1]
        reports.append({"key": key, "group": c["group"], "title": c["title"], "purpose": c["purpose"],
                        "chart": c["chart"], "x": c["x"], "y": c["y"], "params": c["params"], "drill": c["drill"],
                        "columns": [{"key": k, "label": lbl} for k, lbl in cols]})
    prios = db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid).all()
    return {
        "reports": reports,
        "options": {
            "teams": [{"id": t.id, "name": t.name} for t in
                      db.query(Team).filter(Team.tenant_id == tid).order_by(Team.name).all()],
            "departments": [{"id": d.id, "name": d.name} for d in
                            db.query(HDDepartment).filter(HDDepartment.tenant_id == tid).order_by(HDDepartment.name).all()],
            "priorities": [{"id": p.id, "name": p.name or p.level} for p in
                           sorted(prios, key=lambda p: (p.rank if p.rank is not None else 10 ** 5, p.name or ""))],
            "processes": [{"id": p, "name": _human(p)} for p in PROCESSES],
        },
    }
