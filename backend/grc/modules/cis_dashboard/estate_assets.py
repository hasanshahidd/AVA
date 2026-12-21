"""Estate endpoints about assets and single rules: the scan-history table (D14), movers (D15) and the rule drawer."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import require_auth

from .filters import Filt, cache_key, cached, filt, result_where, scope_cte, tenant

router = APIRouter(prefix="/cis-dashboard")

SPARK = 30   # points in the "every run's score" sparkline
ASSET_SORT = {"asset": "f.name", "scans": "f.scans", "last_scan": "f.last_scan_at", "latest": "h.latest",
              "previous": "h.previous", "change": "h.change", "score": "f.score", "failed": "f.failed"}
PRESETS = {"all": "f.scans > 0", "declining": "h.change < 0", "never_rescanned": "f.scans = 1",
           "never_scanned": "f.scans = 0", "everything": "true"}

# ── D14: assets and their scan history ─────────────────────────────────────────────────────────────────────────────
_ASSETS = """
WITH {scope},
s AS (SELECT s.asset_id, s.seq, s.started_at, s.method, s.score_after, s.is_partial,
             row_number() OVER (PARTITION BY s.asset_id ORDER BY s.started_at DESC) AS rn
      FROM grc_cis_scan_session s JOIN f ON f.id = s.asset_id WHERE s.tenant_id = :t AND s.settled),
h AS (SELECT asset_id,
             max(score_after) FILTER (WHERE rn = 1) AS latest, max(score_after) FILTER (WHERE rn = 2) AS previous,
             max(score_after) FILTER (WHERE rn = 1) - max(score_after) FILTER (WHERE rn = 2) AS change,
             max(started_at) FILTER (WHERE rn = 1) AS last_run_at, max(method) FILTER (WHERE rn = 1) AS last_run_method,
             json_agg(json_build_array(seq, score_after, is_partial) ORDER BY started_at) FILTER (WHERE rn <= {spark}) AS points
      FROM s GROUP BY asset_id)
SELECT f.id, f.name, f.os_normalized, f.os_family, f.criticality, f.matched_benchmark, f.scans, f.last_scan_at,
       f.last_method, f.score, f.passed, f.failed, f.error, f.na, f.manual_pending, f.never_run, f.applicable,
       f.crit_high_failed, h.latest, h.previous, h.change, h.points, count(*) OVER () AS total
FROM f LEFT JOIN h ON h.asset_id = f.id
WHERE {preset}
ORDER BY {sort} {dir} NULLS LAST, f.name
LIMIT :limit OFFSET :skip
"""


@router.get("/assets")
def assets(sort: str = Query("change"), dir: str = Query("asc"), preset: str = Query("all"),
           skip: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=500), f: Filt = Depends(filt),
           db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    if sort not in ASSET_SORT or preset not in PRESETS or dir not in ("asc", "desc"):
        raise HTTPException(422, "bad sort / dir / preset")
    tid = tenant(db, user)
    scope, p = scope_cte(f, tid)
    sql = _ASSETS.format(scope=scope, spark=SPARK, preset=PRESETS[preset], sort=ASSET_SORT[sort], dir=dir)

    def run():
        rows = [dict(r) for r in db.execute(text(sql), {**p, "limit": limit, "skip": skip}).mappings()]
        total = rows[0].pop("total") if rows else 0
        for r in rows[1:]:
            r.pop("total", None)
        return {"total": total, "assets": rows}
    return cached(cache_key(db, "assets", tid, f, sort, dir, preset, skip, limit), run)


# ── D15: movers ────────────────────────────────────────────────────────────────────────────────────────────────────
_MOVERS = """
WITH {scope},
s AS (SELECT s.asset_id, s.started_at, s.score_after,
             row_number() OVER (PARTITION BY s.asset_id ORDER BY s.started_at DESC) AS rn
      FROM grc_cis_scan_session s JOIN f ON f.id = s.asset_id
      WHERE s.tenant_id = :t AND s.settled AND s.score_after IS NOT NULL),
win AS (SELECT asset_id, json_agg(score_after ORDER BY started_at) AS points,
               (array_agg(score_after ORDER BY started_at DESC))[1] AS end_score,
               (array_agg(score_after ORDER BY started_at))[1] AS first_in
        FROM s WHERE {inwin} GROUP BY asset_id),
before AS (SELECT DISTINCT ON (asset_id) asset_id, score_after AS start_score FROM s
           WHERE {before} ORDER BY asset_id, started_at DESC)
SELECT f.id, f.name, f.os_normalized, f.criticality, coalesce(b.start_score, w.first_in) AS start_score, w.end_score,
       w.end_score - coalesce(b.start_score, w.first_in) AS change, w.points
FROM win w JOIN f ON f.id = w.asset_id LEFT JOIN before b ON b.asset_id = w.asset_id
"""
WINDOWS = {
    # since the previous run: the latest two scans of every asset
    "prev": ("rn <= 2", "false"),
    "30d": ("started_at >= now() - interval '30 days'", "started_at < now() - interval '30 days'"),
    "90d": ("started_at >= now() - interval '90 days'", "started_at < now() - interval '90 days'"),
}


@router.get("/movers")
def movers(window: str = Query("30d"), limit: int = Query(5, ge=1, le=50), f: Filt = Depends(filt),
           db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Score of the last scan in the window minus the last scan before it (else the first in it). Only assets with
    a scan inside the window count, so a stale asset never reads as holding steady."""
    if window not in WINDOWS:
        raise HTTPException(422, f"window must be one of {sorted(WINDOWS)}")
    tid = tenant(db, user)
    scope, p = scope_cte(f, tid)
    inwin, before = WINDOWS[window]

    def run():
        rows = [dict(r) for r in db.execute(text(_MOVERS.format(scope=scope, inwin=inwin, before=before)), p).mappings()]
        rows = [r for r in rows if r["change"]]
        up = sorted((r for r in rows if r["change"] > 0), key=lambda r: (-r["change"], r["name"]))[:limit]
        down = sorted((r for r in rows if r["change"] < 0), key=lambda r: (r["change"], r["name"]))[:limit]
        return {"window": window, "improving": up, "declining": down, "moved": len(rows)}
    return cached(cache_key(db, "movers", tid, f, window, limit), run)


# ── rule drawer ────────────────────────────────────────────────────────────────────────────────────────────────────
_RULE = """
WITH {scope},
lr AS (SELECT l.*, f.criticality FROM grc_cis_latest_result l JOIN f ON f.id = l.asset_id
       WHERE l.tenant_id = :t AND l.plugin_id = :pid),
d AS (SELECT DISTINCT ON (r.asset_id, r.started_at::date) r.asset_id, r.started_at::date AS day,
             (r.status = 'failed')::int AS failing, (r.status IN ('passed', 'failed'))::int AS measured
      FROM grc_compliance_plugin_runs r JOIN lr ON lr.asset_id = r.asset_id
      WHERE r.plugin_id = :pid AND r.tenant_id = :t AND r.is_leaked IS NOT TRUE
        AND r.status IN ('passed', 'failed', 'error', 'skipped') AND r.started_at::date <= current_date
      ORDER BY r.asset_id, r.started_at::date, r.started_at DESC),
dd AS (SELECT day, failing - coalesce(lag(failing) OVER w, 0) AS df, measured - coalesce(lag(measured) OVER w, 0) AS dm
       FROM d WINDOW w AS (PARTITION BY asset_id ORDER BY day)),
cum AS (SELECT day, sum(sum(df)) OVER o AS failing, sum(sum(dm)) OVER o AS measured FROM dd GROUP BY day WINDOW o AS (ORDER BY day)),
days AS (SELECT generate_series(current_date - 89, current_date, interval '1 day')::date AS day)
SELECT
 (SELECT row_to_json(x) FROM (SELECT count(*) FILTER (WHERE status = 'failed') AS failed,
    count(*) FILTER (WHERE status = 'passed') AS passed, count(*) FILTER (WHERE status = 'error') AS error,
    count(*) FILTER (WHERE status = 'skipped') AS na,
    count(*) FILTER (WHERE status = 'failed' AND prev_status = 'passed' AND status_changed_at >= now() - interval '7 days') AS new_7d
   FROM lr) x) AS tiles,
 (SELECT coalesce(json_agg(x ORDER BY x.criticality), '[]') FROM (SELECT criticality, count(*) FILTER (WHERE status = 'failed') AS failing,
    count(*) FILTER (WHERE status IN ('passed', 'failed')) AS measured FROM lr GROUP BY criticality) x) AS by_criticality,
 (SELECT coalesce(json_agg(json_build_object('day', days.day, 'failing', c.failing, 'measured', c.measured) ORDER BY days.day), '[]')
   FROM days LEFT JOIN LATERAL (SELECT * FROM cum WHERE cum.day <= days.day ORDER BY cum.day DESC LIMIT 1) c ON true) AS history
"""


@router.get("/rule/{plugin_id}")
def rule(plugin_id: int, f: Filt = Depends(filt), db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = tenant(db, user)
    pl = db.execute(text(
        "SELECT id, rule_id, title, benchmark, severity, level, runner_type, remediation, rationale, description, "
        "benchmark_section_path, audit_steps_text FROM grc_compliance_plugins WHERE id = :id "
        "AND (tenant_id IS NULL OR tenant_id = :t)"), {"id": plugin_id, "t": tid}).mappings().first()
    if pl is None:
        raise HTTPException(404, "Rule not found")
    scope, p = scope_cte(f, tid)

    def run():
        r = db.execute(text(_RULE.format(scope=scope)), {**p, "pid": plugin_id}).mappings().first()
        from .refresh import section_of
        return {"rule": {**dict(pl), "section": section_of(pl["rule_id"], pl["benchmark_section_path"])},
                "tiles": r["tiles"], "by_criticality": r["by_criticality"], "history": r["history"]}
    return cached(cache_key(db, "rule", tid, f, plugin_id), run)


_RULE_ASSETS = """
WITH {scope}
SELECT f.id AS asset_id, f.name, f.os_normalized, f.criticality, l.status, l.prev_status, l.status_changed_at, l.method,
       l.started_at, l.error_code, left(r.result_summary, 400) AS found, count(*) OVER () AS total
FROM grc_cis_latest_result l JOIN f ON f.id = l.asset_id LEFT JOIN grc_compliance_plugin_runs r ON r.id = l.last_run_id
WHERE l.tenant_id = :t AND l.plugin_id = :pid {rw}
ORDER BY CASE l.status WHEN 'failed' THEN 0 WHEN 'error' THEN 1 WHEN 'passed' THEN 2 ELSE 3 END,
         CASE f.criticality WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, f.name
LIMIT :limit OFFSET :skip
"""


@router.get("/rule/{plugin_id}/assets")
def rule_assets(plugin_id: int, skip: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=5000),
                format: str = Query("json"), f: Filt = Depends(filt), db: Session = Depends(get_db),
                user: GRCUser = Depends(require_auth)):
    """Every asset's newest result for this rule (failing first, then most critical). format=csv exports them all."""
    tid = tenant(db, user)
    scope, p = scope_cte(f, tid)
    rw, rp = result_where(f)
    if format == "csv":
        skip, limit = 0, 5000
    rows = [dict(r) for r in db.execute(text(_RULE_ASSETS.format(scope=scope, rw=rw)),
                                        {**p, **rp, "pid": plugin_id, "skip": skip, "limit": limit}).mappings()]
    total = rows[0]["total"] if rows else 0
    for r in rows:
        r.pop("total", None)
    if format == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["asset_id", "name", "os_normalized", "criticality", "status", "prev_status",
                                            "status_changed_at", "method", "started_at", "error_code", "found"])
        w.writeheader()
        # a cell starting = + - @ runs as a formula in Excel: prefix it so asset names / output stay text
        w.writerows({k: f"'{v}" if isinstance(v, str) and v and v[0] in "=+-@\t\r" else v for k, v in r.items()} for r in rows)
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="cis-rule-{plugin_id}-assets.csv"'})
    return {"total": total, "assets": rows}
