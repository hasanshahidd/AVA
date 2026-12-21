"""Per-asset endpoints for the asset record's Compliance tab: posture (P1-P3), rule table (P5), scan runs, the diff
of one run and the comparison of two runs. One SQL statement each, all reading this asset's rows only."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import require_auth

from .estate import ERROR_CAUSES, SEV_WEIGHT
from .filters import _csv, tenant

router = APIRouter(prefix="/asset/{asset_id}")

REAL = "('passed', 'failed', 'error', 'skipped')"


def _asset_or_404(db: Session, tid: int, asset_id: int):
    a = db.execute(text("SELECT id, name, host_name, ip_address, os_normalized, os_family, criticality, department, "
                        "environment, owner_name, status FROM grc_it_assets WHERE id = :a AND tenant_id = :t"),
                   {"a": asset_id, "t": tid}).mappings().first()
    if a is None:
        raise HTTPException(404, "Asset not found")
    return dict(a)


_POSTURE = """
WITH last AS (SELECT * FROM grc_cis_scan_session WHERE tenant_id = :t AND asset_id = :a ORDER BY started_at DESC LIMIT 2),
lr AS (SELECT l.*, CASE WHEN l.status_changed_at >= (SELECT max(started_at) FROM last) THEN l.prev_status ELSE l.status END AS was
       FROM grc_cis_latest_result l WHERE l.tenant_id = :t AND l.asset_id = :a)
SELECT
 (SELECT row_to_json(p) FROM grc_cis_asset_posture p WHERE p.tenant_id = :t AND p.asset_id = :a) AS posture,
 (SELECT coalesce(json_agg(row_to_json(last) ORDER BY started_at DESC), '[]') FROM last) AS last_runs,
 (SELECT min(started_at) FROM grc_cis_scan_session WHERE tenant_id = :t AND asset_id = :a) AS first_scan_at,
 (SELECT coalesce(json_agg(x), '[]') FROM (SELECT coalesce(section, '-') AS section,
    count(*) FILTER (WHERE status = 'passed') AS passed, count(*) FILTER (WHERE status = 'failed') AS failed,
    count(*) FILTER (WHERE status NOT IN ('passed', 'failed')) AS other,
    count(*) FILTER (WHERE was = 'passed') AS was_passed, count(*) FILTER (WHERE was = 'failed') AS was_failed
   FROM lr GROUP BY 1) x) AS sections,
 (SELECT coalesce(json_agg(x), '[]') FROM (SELECT coalesce(error_code, 'other') AS code, count(*) AS checks FROM lr
   WHERE status = 'error' GROUP BY 1 ORDER BY 2 DESC) x) AS errors,
 (SELECT row_to_json(x) FROM (SELECT count(*) FILTER (WHERE status = 'failed' AND severity = 'critical') AS critical,
    count(*) FILTER (WHERE status = 'failed' AND severity = 'high') AS high FROM lr) x) AS failed_by_sev
"""


def _rate(p, f):
    return round(p / (p + f) * 100, 1) if (p or 0) + (f or 0) else None


@router.get("/posture")
def posture(asset_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = tenant(db, user)
    asset = _asset_or_404(db, tid, asset_id)
    r = db.execute(text(_POSTURE), {"t": tid, "a": asset_id}).mappings().first()
    sections = sorted(r["sections"], key=lambda s: (not s["section"].isdigit(), int(s["section"]) if s["section"].isdigit() else 0))
    for s in sections:
        s["score"], s["was_score"] = _rate(s["passed"], s["failed"]), _rate(s["was_passed"], s["was_failed"])
    errors = [{**e, "label": ERROR_CAUSES.get(e["code"], ERROR_CAUSES["other"])[0]} for e in r["errors"]]
    return {"asset": asset, "posture": r["posture"], "last_runs": r["last_runs"], "first_scan_at": r["first_scan_at"],
            "sections": sections, "errors": errors, "failed_by_sev": r["failed_by_sev"]}


_RULES = """
SELECT l.plugin_id, pl.rule_id, pl.title, l.severity, l.section, l.status, l.prev_status, l.status_changed_at, l.method,
       l.started_at, l.error_code, l.last_run_id, pl.runner_type, left(r.result_summary, 400) AS found,
       count(*) OVER () AS total
FROM grc_cis_latest_result l JOIN grc_compliance_plugins pl ON pl.id = l.plugin_id
LEFT JOIN grc_compliance_plugin_runs r ON r.id = l.last_run_id
WHERE l.tenant_id = :t AND l.asset_id = :a {w}
ORDER BY CASE l.status WHEN 'failed' THEN 0 WHEN 'error' THEN 1 WHEN 'passed' THEN 3 ELSE 2 END, {sev} DESC, pl.rule_id
LIMIT :limit OFFSET :skip
"""


@router.get("/rules")
def rules(asset_id: int, status: str = "", severity: str = "", section: str = "", changed: bool = False,
          q: str = Query("", max_length=200), skip: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=1000),
          db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """The asset's newest result per applicable rule. changed = flipped in the latest scan."""
    tid = tenant(db, user)
    _asset_or_404(db, tid, asset_id)
    w, p = [], {"t": tid, "a": asset_id, "skip": skip, "limit": limit}
    for key, vals, expr in (("st", _csv(status), "l.status"), ("sv", [s.lower() for s in _csv(severity)], "coalesce(l.severity, 'unset')"),
                            ("sc", _csv(section), "coalesce(l.section, '-')")):
        if vals:
            w.append(f"{expr} = ANY(:{key})")
            p[key] = vals
    if changed:
        w.append("l.prev_status IS NOT NULL AND l.status_changed_at >= (SELECT max(started_at) FROM grc_cis_scan_session "
                 "WHERE tenant_id = :t AND asset_id = :a)")
    if q.strip():
        w.append("(pl.rule_id ILIKE :q OR pl.title ILIKE :q)")
        p["q"] = f"%{q.strip()}%"
    sql = _RULES.format(w="".join(f" AND {x}" for x in w), sev=SEV_WEIGHT)
    rows = [dict(r) for r in db.execute(text(sql), p).mappings()]
    total = rows[0]["total"] if rows else 0
    for r in rows:
        r.pop("total", None)
    return {"total": total, "rules": rows}


_RUNS = """
SELECT s.*, s.score_after - lag(s.score_after) OVER (ORDER BY s.started_at) AS change,
       extract(epoch FROM (s.completed_at - s.started_at))::int AS duration_s,
       coalesce(u.display_name, u.username) AS triggered_by_name, c.connection_name
FROM grc_cis_scan_session s
LEFT JOIN grc_users u ON u.id = s.triggered_by_user_id
LEFT JOIN grc_integration_connections c ON c.id = s.connection_id
WHERE s.tenant_id = :t AND s.asset_id = :a
ORDER BY s.started_at DESC
LIMIT :limit
"""


@router.get("/scan-runs")
def scan_runs(asset_id: int, limit: int = Query(50, ge=1, le=500), db: Session = Depends(get_db),
              user: GRCUser = Depends(require_auth)):
    tid = tenant(db, user)
    _asset_or_404(db, tid, asset_id)
    rows = [dict(r) for r in db.execute(text(_RUNS), {"t": tid, "a": asset_id, "limit": limit}).mappings()]
    total = db.execute(text("SELECT count(*) FROM grc_cis_scan_session WHERE tenant_id = :t AND asset_id = :a"),
                       {"t": tid, "a": asset_id}).scalar() if len(rows) == limit else len(rows)
    return {"total": total, "runs": rows}


def _session(db: Session, tid: int, asset_id: int, key: str):
    s = db.execute(text("SELECT * FROM grc_cis_scan_session WHERE tenant_id = :t AND asset_id = :a AND session_key = :k"),
                   {"t": tid, "a": asset_id, "k": key}).mappings().first()
    if s is None:
        raise HTTPException(404, "Scan run not found")
    return dict(s)


# the session's own rows: its scan id, or (history) id-less rows inside its time span
_MEMBER = ("r.tenant_id = :t AND r.asset_id = :a AND r.is_leaked IS NOT TRUE AND r.status IN " + REAL +
           " AND r.started_at BETWEEN :s0 AND :s1 AND CASE WHEN :inf THEN r.scan_session_id IS NULL "
           "ELSE r.scan_session_id = :k END")
_DIFF = """
WITH m AS (SELECT DISTINCT ON (r.plugin_id) r.plugin_id, r.status, left(r.result_summary, 300) AS found
           FROM grc_compliance_plugin_runs r WHERE {member} ORDER BY r.plugin_id, r.started_at DESC, r.id DESC),
b AS (SELECT DISTINCT ON (r.plugin_id) r.plugin_id, r.status FROM grc_compliance_plugin_runs r JOIN m USING (plugin_id)
      WHERE r.tenant_id = :t AND r.asset_id = :a AND r.is_leaked IS NOT TRUE AND r.status IN {real} AND r.started_at < :s0
      ORDER BY r.plugin_id, r.started_at DESC, r.id DESC)
SELECT m.plugin_id, pl.rule_id, pl.title, lower(pl.severity) AS severity, b.status AS before, m.status AS after, m.found
FROM m JOIN b USING (plugin_id) JOIN grc_compliance_plugins pl ON pl.id = m.plugin_id
JOIN grc_cis_latest_result l ON l.tenant_id = :t AND l.asset_id = :a AND l.plugin_id = m.plugin_id
WHERE b.status <> m.status
ORDER BY CASE lower(pl.severity) WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, pl.rule_id
"""


@router.get("/scan-runs/{key}/diff")
def run_diff(asset_id: int, key: str, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """What changed in this run: every rule whose verdict differs from its last verdict before the run started."""
    tid = tenant(db, user)
    _asset_or_404(db, tid, asset_id)
    s = _session(db, tid, asset_id, key)
    prev = db.execute(text("SELECT * FROM grc_cis_scan_session WHERE tenant_id = :t AND asset_id = :a AND seq = :q"),
                      {"t": tid, "a": asset_id, "q": s["seq"] - 1}).mappings().first()
    p = {"t": tid, "a": asset_id, "k": key, "s0": s["started_at"], "s1": s["last_row_at"], "inf": s["inferred"]}
    rows = [dict(r) for r in db.execute(text(_DIFF.format(member=_MEMBER, real=REAL)), p).mappings()]
    failing = [r for r in rows if r["before"] == "passed" and r["after"] == "failed"]
    fixed = [r for r in rows if r["before"] == "failed" and r["after"] == "passed"]
    other = [r for r in rows if r not in failing and r not in fixed]
    return {"run": s, "previous": dict(prev) if prev else None, "newly_failing": failing, "newly_passing": fixed,
            "other_flips": other}


_COMPARE = """
WITH ap AS (SELECT plugin_id, section FROM grc_cis_latest_result WHERE tenant_id = :t AND asset_id = :a),
xa AS (SELECT DISTINCT ON (r.plugin_id) r.plugin_id, r.status FROM grc_compliance_plugin_runs r JOIN ap USING (plugin_id)
       WHERE r.tenant_id = :t AND r.asset_id = :a AND r.is_leaked IS NOT TRUE AND r.status IN {real} AND r.started_at <= :a1
       ORDER BY r.plugin_id, r.started_at DESC, r.id DESC),
xb AS (SELECT DISTINCT ON (r.plugin_id) r.plugin_id, r.status FROM grc_compliance_plugin_runs r JOIN ap USING (plugin_id)
       WHERE r.tenant_id = :t AND r.asset_id = :a AND r.is_leaked IS NOT TRUE AND r.status IN {real} AND r.started_at <= :b1
       ORDER BY r.plugin_id, r.started_at DESC, r.id DESC),
j AS (SELECT ap.plugin_id, ap.section, xa.status AS sa, xb.status AS sb FROM ap
      LEFT JOIN xa USING (plugin_id) LEFT JOIN xb USING (plugin_id))
SELECT
 (SELECT coalesce(json_agg(x), '[]') FROM (SELECT coalesce(section, '-') AS section,
    count(*) FILTER (WHERE sa = 'passed') AS a_passed, count(*) FILTER (WHERE sa = 'failed') AS a_failed,
    count(*) FILTER (WHERE sb = 'passed') AS b_passed, count(*) FILTER (WHERE sb = 'failed') AS b_failed
   FROM j GROUP BY 1) x) AS sections,
 (SELECT count(*) FROM j WHERE sa IS DISTINCT FROM sb) AS differ_total,
 (SELECT coalesce(json_agg(x), '[]') FROM (SELECT j.plugin_id, pl.rule_id, pl.title, lower(pl.severity) AS severity,
    j.sa AS a_status, j.sb AS b_status FROM j JOIN grc_compliance_plugins pl ON pl.id = j.plugin_id
   WHERE j.sa IS DISTINCT FROM j.sb
   ORDER BY CASE lower(pl.severity) WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, pl.rule_id
   LIMIT :limit OFFSET :skip) x) AS differ
"""


@router.get("/scan-runs/compare")
def compare(asset_id: int, a: str, b: str, skip: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=5000),
            db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Each rule's verdict after run A vs after run B (carried forward), totals, sections and every rule that differs."""
    tid = tenant(db, user)
    _asset_or_404(db, tid, asset_id)
    sa, sb = _session(db, tid, asset_id, a), _session(db, tid, asset_id, b)
    r = db.execute(text(_COMPARE.format(real=REAL)), {"t": tid, "a": asset_id, "a1": sa["last_row_at"],
                                                       "b1": sb["last_row_at"], "skip": skip, "limit": limit}).mappings().first()
    sections = sorted(r["sections"], key=lambda s: (not s["section"].isdigit(), int(s["section"]) if s["section"].isdigit() else 0))
    for s in sections:
        s["a_score"], s["b_score"] = _rate(s["a_passed"], s["a_failed"]), _rate(s["b_passed"], s["b_failed"])
    return {"a": sa, "b": sb, "sections": sections, "differ_total": r["differ_total"], "differ": r["differ"]}
