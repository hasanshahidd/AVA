"""Estate endpoints: /compliance-plugins/cis-dashboard/*. One SQL statement each over the derived tables, honouring
the Filters drawer (filters.py), cached 60 s per tenant + filter set."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import require_auth

from .filters import Filt, cache_key as _ck, cached, filt, rate as _rate, result_where, scope_cte, tenant as _tenant

router = APIRouter(prefix="/cis-dashboard")

SEV_WEIGHT = "CASE l.severity WHEN 'critical' THEN 4 WHEN 'high' THEN 3 WHEN 'medium' THEN 2 WHEN 'low' THEN 1 ELSE 0 END"
ERROR_CAUSES = {
    "scap_content_missing": ("SCAP content missing on the scanner", "Install the SCAP Security Guide content"),
    "oscap_rule_missing": ("Rule not in the oscap results", "Match the datastream / profile version to the host"),
    "oscap_no_results": ("oscap produced no results file", "Check oscap on the host and rescan"),
    "oscap_not_installed": ("OpenSCAP is not installed", "Install openscap on the host"),
    "access_denied": ("Access denied", "Check the login's rights on the host"),
    "timeout": ("Timed out", "Check reachability, then rescan"),
    "unreachable": ("Host not reachable", "Check DNS / network path from the scanner"),
    "no_connection_for_runner": ("No login for this rule's runner", "Add a login of that type in Discovery"),
    "agent_cannot_run_shell": ("Agent cannot run shell checks", "Update the agent to 1.3.3 or later"),
    "not_checked": ("Not checkable on this host", "See the rule's note"),
    "not_runnable_on_agent": ("Not runnable on the agent", "Add an agentless login for this host"),
    "unsafe_sql": ("Unsafe SQL refused", "Review the rule's check"),
    "other": ("Other errors", "Open the results to read each message"),
}


def _one(db: Session, sql: str, params: dict):
    return db.execute(text(sql), params).mappings().first()


# ── summary: D1 hero, D2 KPIs, D4 coverage, D6 business context ────────────────────────────────────────────────────
_SUMMARY = """
WITH {scope},
lr AS (SELECT l.* FROM grc_cis_latest_result l JOIN f ON f.id = l.asset_id WHERE l.tenant_id = :t)
SELECT
 (SELECT row_to_json(x) FROM (SELECT count(*) AS assets,
   count(*) FILTER (WHERE last_scan_at IS NOT NULL) AS scanned,
   count(*) FILTER (WHERE last_scan_at IS NULL AND matched_benchmark IS NOT NULL) AS awaiting,
   count(*) FILTER (WHERE matched_benchmark IS NULL AND last_scan_at IS NULL) AS no_benchmark,
   count(*) FILTER (WHERE last_scan_at IS NOT NULL AND passed + failed = 0) AS errors_only,
   count(*) FILTER (WHERE NOT refreshed) AS not_refreshed,
   coalesce(sum(passed), 0) AS passed, coalesce(sum(failed), 0) AS failed, coalesce(sum(error), 0) AS error,
   coalesce(sum(na), 0) AS na, coalesce(sum(manual_pending), 0) AS manual_pending,
   coalesce(sum(never_run), 0) AS never_run, coalesce(sum(crit_high_failed), 0) AS crit_high_failed,
   count(*) FILTER (WHERE score >= 85) AS strong, count(*) FILTER (WHERE score >= 55 AND score < 85) AS moderate,
   count(*) FILTER (WHERE score < 55) AS weak, count(*) FILTER (WHERE score IS NOT NULL) AS scored,
   count(*) FILTER (WHERE score < 55 AND criticality IN ('critical', 'high')) AS weak_critical,
   count(*) FILTER (WHERE last_scan_at >= now() - interval '7 days') AS age_7,
   count(*) FILTER (WHERE last_scan_at < now() - interval '7 days' AND last_scan_at >= now() - interval '30 days') AS age_30,
   count(*) FILTER (WHERE last_scan_at < now() - interval '30 days' AND last_scan_at >= now() - interval '90 days') AS age_90,
   count(*) FILTER (WHERE last_scan_at < now() - interval '90 days') AS age_old,
   count(*) FILTER (WHERE last_method = 'agent') AS m_agent, count(*) FILTER (WHERE last_method = 'agentless') AS m_agentless,
   count(*) FILTER (WHERE last_method = 'manual') AS m_manual,
   count(*) FILTER (WHERE department IS NOT NULL AND department <> '') AS has_department,
   count(*) FILTER (WHERE environment IS NOT NULL AND environment <> '') AS has_environment
  FROM f) x) AS totals,
 (SELECT coalesce(json_agg(x), '[]') FROM (
   SELECT dim, key, count(*) AS assets, count(*) FILTER (WHERE last_scan_at IS NOT NULL) AS scanned,
          sum(passed) AS passed, sum(failed) AS failed, count(*) FILTER (WHERE score < 55) AS weak
   FROM f, LATERAL (VALUES ('criticality', criticality), ('department', coalesce(nullif(department, ''), '(not set)')),
                           ('environment', coalesce(nullif(environment, ''), '(not set)')), ('os_family', os_family)) v(dim, key)
   GROUP BY dim, key) x) AS groups,
 (SELECT row_to_json(x) FROM (SELECT
   count(*) FILTER (WHERE status = 'failed' AND severity = 'critical') AS failed_critical,
   count(*) FILTER (WHERE status = 'failed' AND severity = 'high') AS failed_high,
   count(*) FILTER (WHERE status = 'failed' AND prev_status = 'passed' AND status_changed_at >= now() - interval '7 days') AS newly_failing,
   count(DISTINCT asset_id) FILTER (WHERE status = 'failed' AND prev_status = 'passed' AND status_changed_at >= now() - interval '7 days') AS newly_failing_hosts,
   count(*) FILTER (WHERE status = 'passed' AND prev_status = 'failed' AND status_changed_at >= now() - interval '7 days') AS newly_fixed
  FROM lr) x) AS drift,
 (SELECT row_to_json(x) FROM (SELECT error_code, count(*) AS n FROM lr WHERE status = 'error'
   GROUP BY error_code ORDER BY count(*) DESC LIMIT 1) x) AS top_error
"""


@router.get("/summary")
def summary(count_only: bool = False, f: Filt = Depends(filt), db: Session = Depends(get_db),
            user: GRCUser = Depends(require_auth)):
    tid = _tenant(db, user)
    scope, p = scope_cte(f, tid)
    if count_only:      # the drawer's live "N assets match"
        return {"assets": db.execute(text(f"WITH {scope} SELECT count(*) FROM f"), p).scalar()}

    def run():
        r = _one(db, _SUMMARY.format(scope=scope), p)
        t = dict(r["totals"] or {})
        d = t.get("passed", 0) + t.get("failed", 0)
        t["score"] = round(t["passed"] / d * 100, 1) if d else None
        top = r["top_error"]
        if top:
            top = {**top, "label": ERROR_CAUSES.get(top["error_code"], ERROR_CAUSES["other"])[0]}
        return {"totals": t, "groups": r["groups"], "drift": r["drift"], "top_error": top,
                "as_of": datetime.utcnow().isoformat() + "Z"}
    return cached(_ck(db, "summary", tid, f), run)


# ── trend: estate pass % per day, carried forward from each asset's last scan ──────────────────────────────────────
_TREND = """
WITH {scope},
d AS (SELECT DISTINCT ON (s.asset_id, s.started_at::date) s.asset_id, s.started_at::date AS day, s.passed, s.failed,
             s.error, s.crit_high_failed, coalesce((s.score_after < 55)::int, 0) AS weak, 1 AS scanned
      FROM grc_cis_scan_session s JOIN f ON f.id = s.asset_id
      WHERE s.tenant_id = :t AND s.settled AND s.started_at::date <= current_date
      ORDER BY s.asset_id, s.started_at::date, s.started_at DESC),
dd AS (SELECT day, passed - coalesce(lag(passed) OVER w, 0) AS p, failed - coalesce(lag(failed) OVER w, 0) AS fl,
              error - coalesce(lag(error) OVER w, 0) AS e, crit_high_failed - coalesce(lag(crit_high_failed) OVER w, 0) AS ch,
              weak - coalesce(lag(weak) OVER w, 0) AS wk, scanned - coalesce(lag(scanned) OVER w, 0) AS sc
       FROM d WINDOW w AS (PARTITION BY asset_id ORDER BY day)),
cum AS (SELECT day, sum(sum(p)) OVER o AS passed, sum(sum(fl)) OVER o AS failed, sum(sum(e)) OVER o AS error,
               sum(sum(ch)) OVER o AS crit_high, sum(sum(wk)) OVER o AS weak, sum(sum(sc)) OVER o AS scanned
        FROM dd GROUP BY day WINDOW o AS (ORDER BY day)),
flips AS (SELECT s.started_at::date AS day, sum(s.newly_failed) AS nf, sum(s.newly_fixed) AS fx, count(*) AS scans
          FROM grc_cis_scan_session s JOIN f ON f.id = s.asset_id
          WHERE s.tenant_id = :t AND s.started_at >= current_date - :days GROUP BY 1),
days AS (SELECT generate_series(current_date - (:days - 1), current_date, interval '1 day')::date AS day)
SELECT days.day, c.passed, c.failed, c.error, c.crit_high, c.weak, c.scanned,
       coalesce(fl.nf, 0) AS newly_failed, coalesce(fl.fx, 0) AS newly_fixed, coalesce(fl.scans, 0) AS scans
FROM days
LEFT JOIN LATERAL (SELECT * FROM cum WHERE cum.day <= days.day ORDER BY cum.day DESC LIMIT 1) c ON true
LEFT JOIN flips fl ON fl.day = days.day
ORDER BY days.day
"""


@router.get("/trend")
def trend(days: int = Query(90, ge=7, le=730), f: Filt = Depends(filt), db: Session = Depends(get_db),
          user: GRCUser = Depends(require_auth)):
    tid = _tenant(db, user)
    scope, p = scope_cte(f, tid)

    def run():
        out = []
        for r in db.execute(text(_TREND.format(scope=scope)), {**p, "days": days}).mappings():
            pa, fa = int(r["passed"] or 0), int(r["failed"] or 0)
            out.append({"day": r["day"].isoformat(), "score": round(pa / (pa + fa) * 100, 1) if pa + fa else None,
                        "passed": pa, "failed": fa, "error": int(r["error"] or 0), "crit_high": int(r["crit_high"] or 0),
                        "weak": int(r["weak"] or 0), "scanned": int(r["scanned"] or 0),
                        "newly_failed": int(r["newly_failed"]), "newly_fixed": int(r["newly_fixed"]),
                        "scans": int(r["scans"])})
        return {"days": days, "points": out}
    return cached(_ck(db, "trend", tid, f, days), run)


# ── by-benchmark: D5 with every asset's score (spread) and the change over 30 days ─────────────────────────────────
_BY_BENCH = """
WITH {scope},
old AS (SELECT f.id, o.passed, o.failed FROM f
        JOIN LATERAL (SELECT s.passed, s.failed FROM grc_cis_scan_session s
                      WHERE s.tenant_id = :t AND s.asset_id = f.id AND s.settled AND s.started_at < now() - interval '30 days'
                      ORDER BY s.started_at DESC LIMIT 1) o ON true)
SELECT f.matched_benchmark AS benchmark, count(*) AS assets, count(*) FILTER (WHERE f.last_scan_at IS NOT NULL) AS scanned,
       sum(f.passed) AS passed, sum(f.failed) AS failed, sum(f.crit_high_failed) AS crit_high_failed,
       max(f.applicable) AS rules,
       coalesce(json_agg(json_build_array(f.id, f.score, f.name) ORDER BY f.score) FILTER (WHERE f.score IS NOT NULL), '[]') AS scores,
       sum(old.passed) AS old_passed, sum(old.failed) AS old_failed
FROM f LEFT JOIN old ON old.id = f.id
WHERE f.matched_benchmark IS NOT NULL
GROUP BY f.matched_benchmark ORDER BY count(*) DESC, f.matched_benchmark
"""


@router.get("/by-benchmark")
def by_benchmark(f: Filt = Depends(filt), db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(db, user)
    scope, p = scope_cte(f, tid)

    def run():
        rows = []
        for r in db.execute(text(_BY_BENCH.format(scope=scope)), p).mappings():
            rate, old = _rate(r["passed"], r["failed"]), _rate(r["old_passed"], r["old_failed"])
            rows.append({"benchmark": r["benchmark"], "assets": r["assets"], "scanned": r["scanned"], "rules": r["rules"],
                         "passed": int(r["passed"] or 0), "failed": int(r["failed"] or 0), "score": rate,
                         "crit_high_failed": int(r["crit_high_failed"] or 0),
                         "delta_30d": round(rate - old, 1) if rate is not None and old is not None else None,
                         "scores": r["scores"]})
        return {"benchmarks": rows}
    return cached(_ck(db, "by-benchmark", tid, f), run)


# ── heatmap: section × group pass % on one benchmark ───────────────────────────────────────────────────────────────
GROUP_EXPR = {"criticality": "f.criticality", "os": "coalesce(f.os_normalized, 'unknown')",
              "department": "coalesce(nullif(f.department, ''), '(not set)')",
              "environment": "coalesce(nullif(f.environment, ''), '(not set)')"}
_HEAT = """
WITH {scope}
SELECT coalesce(l.section, '-') AS section, {g} AS grp,
       count(*) FILTER (WHERE l.status = 'passed') AS passed, count(*) FILTER (WHERE l.status = 'failed') AS failed,
       count(DISTINCT l.plugin_id) AS rules, count(DISTINCT l.asset_id) AS assets
FROM grc_cis_latest_result l JOIN f ON f.id = l.asset_id
WHERE l.tenant_id = :t AND l.benchmark = :b {rw}
GROUP BY GROUPING SETS ((coalesce(l.section, '-'), {g}), (coalesce(l.section, '-')), ({g}))
"""


@router.get("/heatmap")
def heatmap(benchmark: Optional[str] = None, by: str = Query("criticality"), f: Filt = Depends(filt),
            db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    if by not in GROUP_EXPR:
        raise HTTPException(422, f"by must be one of {sorted(GROUP_EXPR)}")
    tid = _tenant(db, user)
    scope, p = scope_cte(f, tid)
    rw, rp = result_where(f)

    def run():
        b = benchmark or db.execute(text(f"WITH {scope} SELECT matched_benchmark FROM f WHERE matched_benchmark IS NOT NULL "
                                         "GROUP BY 1 ORDER BY count(*) DESC LIMIT 1"), p).scalar()
        if not b:
            return {"benchmark": None, "sections": [], "groups": [], "cells": []}
        sections, groups, cells = {}, {}, []
        for r in db.execute(text(_HEAT.format(scope=scope, g=GROUP_EXPR[by], rw=rw)), {**p, **rp, "b": b}).mappings():
            item = {"passed": r["passed"], "failed": r["failed"], "score": _rate(r["passed"], r["failed"]),
                    "rules": r["rules"], "assets": r["assets"]}
            if r["grp"] is None:
                sections[r["section"]] = {"section": r["section"], **item}
            elif r["section"] is None:
                groups[r["grp"]] = {"group": r["grp"], **item}
            else:
                cells.append({"section": r["section"], "group": r["grp"], **item})
        order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        sec = sorted(sections.values(), key=lambda s: (not s["section"].isdigit(), int(s["section"]) if s["section"].isdigit() else 0, s["section"]))
        grp = sorted(groups.values(), key=lambda g: (order.get(g["group"], 9), g["group"]))
        return {"benchmark": b, "by": by, "sections": sec, "groups": grp, "cells": cells}
    return cached(_ck(db, "heatmap", tid, f, benchmark, by), run)


# ── top failing rules (D8) ─────────────────────────────────────────────────────────────────────────────────────────
_TOP = """
WITH {scope}
SELECT l.plugin_id, pl.rule_id, pl.title, l.severity, l.benchmark, l.section,
       count(*) FILTER (WHERE l.status = 'failed') AS failing,
       count(*) FILTER (WHERE l.status IN ('passed', 'failed')) AS measured,
       count(*) FILTER (WHERE l.status = 'failed' AND l.prev_status = 'passed' AND l.status_changed_at >= now() - interval '7 days') AS new_7d,
       count(*) OVER () AS total
FROM grc_cis_latest_result l JOIN f ON f.id = l.asset_id JOIN grc_compliance_plugins pl ON pl.id = l.plugin_id
WHERE l.tenant_id = :t {rw}
GROUP BY l.plugin_id, pl.rule_id, pl.title, l.severity, l.benchmark, l.section
HAVING count(*) FILTER (WHERE l.status = 'failed') > 0
ORDER BY max({w}) * count(*) FILTER (WHERE l.status = 'failed') DESC, count(*) FILTER (WHERE l.status = 'failed') DESC, pl.rule_id
LIMIT :limit OFFSET :offset
"""


@router.get("/top-rules")
def top_rules(limit: int = Query(10, ge=1, le=200), offset: int = Query(0, ge=0), f: Filt = Depends(filt),
              db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(db, user)
    scope, p = scope_cte(f, tid)
    rw, rp = result_where(f)

    def run():
        rows = [dict(r) for r in db.execute(text(_TOP.format(scope=scope, rw=rw, w=SEV_WEIGHT)),
                                            {**p, **rp, "limit": limit, "offset": offset}).mappings()]
        return {"total": rows[0]["total"] if rows else 0, "rules": [{k: v for k, v in r.items() if k != "total"} for r in rows]}
    return cached(_ck(db, "top-rules", tid, f, limit, offset), run)


# ── drift (D10) and error causes (D11) ─────────────────────────────────────────────────────────────────────────────
_DRIFT = """
WITH {scope},
ch AS (SELECT l.* FROM grc_cis_latest_result l JOIN f ON f.id = l.asset_id
       WHERE l.tenant_id = :t AND l.status_changed_at >= now() - make_interval(days => :days) AND l.prev_status IS NOT NULL)
SELECT
 (SELECT row_to_json(x) FROM (SELECT
   count(*) FILTER (WHERE status = 'failed' AND prev_status = 'passed') AS newly_failing,
   count(DISTINCT asset_id) FILTER (WHERE status = 'failed' AND prev_status = 'passed') AS newly_failing_hosts,
   count(*) FILTER (WHERE status = 'passed' AND prev_status = 'failed') AS newly_fixed,
   count(DISTINCT asset_id) FILTER (WHERE status = 'passed' AND prev_status = 'failed') AS newly_fixed_hosts,
   count(*) FILTER (WHERE status = 'error' AND prev_status IN ('passed', 'failed')) AS newly_errored
  FROM ch) x) AS totals,
 (SELECT coalesce(json_agg(x), '[]') FROM (SELECT ch.plugin_id, pl.rule_id, pl.title, ch.severity, count(*) AS hosts,
     max(ch.status_changed_at) AS last_at
   FROM ch JOIN grc_compliance_plugins pl ON pl.id = ch.plugin_id
   WHERE ch.status = 'failed' AND ch.prev_status = 'passed'
   GROUP BY ch.plugin_id, pl.rule_id, pl.title, ch.severity ORDER BY count(*) DESC, pl.rule_id LIMIT 5) x) AS regressions
"""


@router.get("/drift")
def drift(days: int = Query(7, ge=1, le=365), f: Filt = Depends(filt), db: Session = Depends(get_db),
          user: GRCUser = Depends(require_auth)):
    tid = _tenant(db, user)
    scope, p = scope_cte(f, tid)
    return cached(_ck(db, "drift", tid, f, days),
                  lambda: dict(_one(db, _DRIFT.format(scope=scope), {**p, "days": days})))


_ERRORS = """
WITH {scope}
SELECT coalesce(l.error_code, 'other') AS code, count(*) AS checks, count(DISTINCT l.asset_id) AS hosts
FROM grc_cis_latest_result l JOIN f ON f.id = l.asset_id
WHERE l.tenant_id = :t AND l.status = 'error'
GROUP BY 1 ORDER BY 2 DESC
"""


@router.get("/errors")
def errors(f: Filt = Depends(filt), db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(db, user)
    scope, p = scope_cte(f, tid)

    def run():
        rows = []
        for r in db.execute(text(_ERRORS.format(scope=scope)), p).mappings():
            label, fix = ERROR_CAUSES.get(r["code"], (r["code"].replace("_", " ").capitalize(), ERROR_CAUSES["other"][1]))
            rows.append({**dict(r), "label": label, "fix": fix})
        return {"total": sum(r["checks"] for r in rows), "causes": rows}
    return cached(_ck(db, "errors", tid, f), run)

