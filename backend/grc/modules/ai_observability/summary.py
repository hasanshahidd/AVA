"""AI usage summary for the AI Overview (GET /ai-observability/summary): who uses AI, which apps, on which PCs, how
much (turns, tokens, estimated cost) per day, and the rule hits with the findings they raised. Read-only, counted in
SQL; every figure comes from turns (usage) and rule hits in the range, so the page's numbers agree with each other.
Gateway traffic is not here: the overview shows it from /ai-inventory/overview."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import case, distinct, func
from sqlalchemy.orm import Session

from .models import AiObsRuleHit, AiObsSession, AiObsSource, AiObsTurn
from .stats import window

TOP = 10
REMOVED = "_removed"
NO_PERSON = None


def _person(user_name: Optional[str], user_hash: Optional[str]) -> Optional[str]:
    """The PC account that holds the chat (agent / agentless), else the app's own hashed user id."""
    if user_name:
        return user_name
    return f"User {user_hash[:8]}" if user_hash else NO_PERSON


def _app_name(src: AiObsSource) -> str:
    return src.service_name or src.catalogue_key or "Unknown app"


def _usage_rows(db: Session, tid: int, since: datetime, until: datetime):
    """One row per session and day: turns, tokens, priced cost, unpriced turns."""
    T = AiObsTurn
    day = func.date(T.started_at)
    # shortcut: rows = sessions x active days, read whole; fine for a bank's thousands of sessions, roll up past that
    return (db.query(T.source_id, T.session_id, day.label("day"), func.count(T.id), func.sum(T.tokens_in + T.tokens_out),
                     func.sum(T.cost_usd), func.sum(case((T.cost_usd.is_(None), 1), else_=0)))
            .filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until)
            .group_by(T.source_id, T.session_id, day).all())


def models(db: Session, tid: int, since: datetime, until: datetime) -> list:
    """Turns per model (the model that did most of a turn's work), with tokens and priced cost."""
    T = AiObsTurn
    rows = (db.query(T.model, func.count(T.id), func.sum(T.tokens_in + T.tokens_out), func.sum(T.cost_usd),
                     func.sum(case((T.cost_usd.is_(None), 1), else_=0)))
            .filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until)
            .group_by(T.model).all())
    out = [{"model": m or None, "turns": n, "tokens": int(tk or 0), "cost_usd": round(float(c or 0), 4),
            "unpriced_turns": int(u or 0)} for m, n, tk, c, u in rows]
    return sorted(out, key=lambda r: (-r["cost_usd"], -r["turns"]))


def _hit_rows(db: Session, tid: int, since: datetime, until: datetime):
    H = AiObsRuleHit
    day = func.date(H.created_at)
    return (db.query(H.rule, H.severity, H.source_id, H.session_id, day.label("day"), func.count(H.id))
            .filter(H.tenant_id == tid, H.created_at >= since, H.created_at < until)
            .group_by(H.rule, H.severity, H.source_id, H.session_id, day).all())


def _meta(db: Session, tid: int, rows, hits) -> Tuple[Dict[int, AiObsSource], Dict[int, Optional[str]]]:
    src_ids = {r[0] for r in rows} | {h[2] for h in hits}
    sess_ids = {r[1] for r in rows} | {h[3] for h in hits if h[3]}
    sources = {s.id: s for s in db.query(AiObsSource).filter(AiObsSource.tenant_id == tid,
                                                              AiObsSource.id.in_(src_ids or [-1]))}
    people = {i: _person(n, h) for i, n, h in db.query(AiObsSession.id, AiObsSession.user_name, AiObsSession.user_hash)
              .filter(AiObsSession.tenant_id == tid, AiObsSession.id.in_(sess_ids or [-1]))}
    return sources, people


def _blank() -> Dict[str, Any]:
    return {"sessions": set(), "people": set(), "pcs": set(), "apps": set(), "turns": 0, "tokens": 0, "cost_usd": 0.0,
            "unpriced_turns": 0, "rule_hits": 0, "last_day": None}


def _add(b: Dict[str, Any], *, sid, person, pc, app, turns=0, tokens=0, cost=0.0, unpriced=0, hits=0, day=None) -> None:
    if turns:
        b["sessions"].add(sid)
        if person:
            b["people"].add(person)
        if pc:
            b["pcs"].add(pc)
        b["apps"].add(app)
    b["turns"] += turns
    b["tokens"] += int(tokens or 0)
    b["cost_usd"] += float(cost or 0)
    b["unpriced_turns"] += int(unpriced or 0)
    b["rule_hits"] += hits
    if day and turns and (b["last_day"] is None or day > b["last_day"]):
        b["last_day"] = day


def _out(b: Dict[str, Any]) -> Dict[str, Any]:
    return {**{k: len(v) for k, v in b.items() if isinstance(v, set)},
            **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in b.items() if not isinstance(v, set)}}


def _fold(db: Session, tid: int, since: datetime, until: datetime) -> Dict[str, Any]:
    rows, hits = _usage_rows(db, tid, since, until), _hit_rows(db, tid, since, until)
    sources, people = _meta(db, tid, rows, hits)
    total = _blank()
    apps: Dict[str, Dict[str, Any]] = defaultdict(_blank)
    persons: Dict[str, Dict[str, Any]] = defaultdict(_blank)
    pcs: Dict[int, Dict[str, Any]] = defaultdict(_blank)
    days: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"turns": 0, "tokens": 0, "cost_usd": 0.0, "rule_hits": 0,
                                                           "by_app": defaultdict(lambda: [0, 0, 0.0])})
    names: Dict[str, str] = {}
    pc_names: Dict[int, str] = {}

    def keys(source_id: int, session_id: Optional[int]):
        s = sources.get(source_id)
        app = (s.catalogue_key or s.service_name) if s else REMOVED
        if app not in names or names[app] == app:
            names[app] = _app_name(s) if s else "Source deleted"   # its hits stay; the app's record is gone
        pc = s.host_asset_id if s else None
        if pc and s.host_name:
            pc_names[pc] = s.host_name
        return app, pc, people.get(session_id) if session_id else NO_PERSON

    for source_id, session_id, day, turns, tokens, cost, unpriced in rows:
        app, pc, person = keys(source_id, session_id)
        day = str(day)
        kw = dict(sid=session_id, person=person, pc=pc, app=app, turns=turns, tokens=tokens, cost=cost,
                  unpriced=unpriced, day=day)
        for b in (total, apps[app]) + ((persons[person],) if person else ()) + ((pcs[pc],) if pc else ()):
            _add(b, **kw)
        d = days[day]
        d["turns"] += turns
        d["tokens"] += int(tokens or 0)
        d["cost_usd"] += float(cost or 0)
        a = d["by_app"][app]
        a[0] += turns
        a[1] += int(tokens or 0)
        a[2] += float(cost or 0)

    by_rule: Dict[Tuple[str, str], int] = defaultdict(int)
    for rule, severity, source_id, session_id, day, n in hits:
        app, pc, person = keys(source_id, session_id)
        by_rule[(rule, severity)] += n
        for b in (total, apps[app]) + ((persons[person],) if person else ()) + ((pcs[pc],) if pc else ()):
            _add(b, sid=session_id, person=person, pc=pc, app=app, hits=n)
        days[str(day)]["rule_hits"] += n

    def ranked(d: Dict[Any, Dict[str, Any]], label: str, extra=lambda k: {}):
        out = [{label: k, **extra(k), **_out(v)} for k, v in d.items()]
        return sorted(out, key=lambda r: (-r["turns"], -r["rule_hits"], str(r[label])))

    sessions_no_person = len(total["sessions"] - {sid for sid, p in people.items() if p})
    return {
        "totals": _out(total),
        "apps": ranked(apps, "key", lambda k: {"name": names.get(k, k)}),
        "people": ranked(persons, "person")[:TOP], "people_total": len(persons),
        "sessions_without_person": sessions_no_person,
        "pcs": ranked(pcs, "host_asset_id", lambda k: {"host_name": pc_names.get(k)})[:TOP], "pcs_total": len(pcs),
        "rules": sorted(({"rule": r, "severity": s, "count": n} for (r, s), n in by_rule.items()), key=lambda x: -x["count"]),
        "days": [{"day": k, "turns": v["turns"], "tokens": v["tokens"], "cost_usd": round(v["cost_usd"], 4),
                  "rule_hits": v["rule_hits"],
                  "by_app": {a: {"turns": t, "tokens": tk, "cost_usd": round(c, 4)} for a, (t, tk, c) in v["by_app"].items()}}
                 for k, v in sorted(days.items())],
    }


def open_findings(db: Session, tid: int) -> Dict[str, Any]:
    """Findings raised by AI usage rules that are still open, per rule (whenever the hit was)."""
    from grc.models import Vulnerability
    from grc.modules.vuln_management.dedup_count import NOT_A_FINDING_STATUSES, RESOLVED_STATUSES
    H, V = AiObsRuleHit, Vulnerability
    closed = list(set(RESOLVED_STATUSES + NOT_A_FINDING_STATUSES))
    rows = (db.query(H.rule, func.count(distinct(V.id)))
            .join(V, (V.vuln_id == H.vuln_id) & (V.tenant_id == tid))
            .filter(H.tenant_id == tid, H.vuln_id.isnot(None), (V.status.is_(None)) | (V.status.notin_(closed)))
            .group_by(H.rule).all())
    by_rule = {r: n for r, n in rows}
    return {"total": sum(by_rule.values()), "by_rule": by_rule}


def summary(db: Session, tid: int, rng: str) -> Dict[str, Any]:
    since, until, _ = window(rng)
    cur = _fold(db, tid, since, until)
    prev = _fold(db, tid, since - (until - since), since)["totals"]
    return {"range": rng, "from": since.isoformat() + "Z", "to": until.isoformat() + "Z", **cur, "previous": prev,
            "models": models(db, tid, since, until),
            "open_findings": open_findings(db, tid)}
