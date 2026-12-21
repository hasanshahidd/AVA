"""The dashboard's one filter set (the Filters drawer, ?pf.* in the URL) as SQL. Every estate endpoint takes the same
query parameters and builds its asset scope from `asset_scope_sql`; result-level filters (severity, section, status,
changed within N days) narrow grc_cis_latest_result rows through `result_where`."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from fastapi import Query

BANDS = {"strong": "p.score >= 85", "moderate": "p.score >= 55 AND p.score < 85", "weak": "p.score < 55",
         "unscored": "p.score IS NULL"}
SCAN_AGE = {"7": "p.last_scan_at >= now() - interval '7 days'", "30": "p.last_scan_at >= now() - interval '30 days'",
            "90": "p.last_scan_at >= now() - interval '90 days'",
            "stale30": "p.last_scan_at < now() - interval '30 days'",
            "stale90": "p.last_scan_at < now() - interval '90 days'", "never": "p.last_scan_at IS NULL"}
RETIRED = ("retired", "decommissioned", "disposed", "inactive")
METHODS = ("agent", "agentless", "manual")
RESULT_STATUS = ("passed", "failed", "error", "skipped", "pending", "running")


def _csv(v: Optional[str]) -> List[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


@dataclass
class Filt:
    q: str = ""
    benchmark: List[str] = field(default_factory=list)
    os_family: List[str] = field(default_factory=list)
    criticality: List[str] = field(default_factory=list)
    department: List[str] = field(default_factory=list)
    environment: List[str] = field(default_factory=list)
    exclude_retired: bool = False
    method: List[str] = field(default_factory=list)
    band: List[str] = field(default_factory=list)
    scan_age: str = ""
    asset: List[int] = field(default_factory=list)
    severity: List[str] = field(default_factory=list)
    section: List[str] = field(default_factory=list)
    status: List[str] = field(default_factory=list)
    changed_days: int = 0

    def key(self) -> tuple:
        return tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in sorted(self.__dict__.items()))


def filt(
    q: str = Query("", max_length=200), benchmark: str = Query(""), os_family: str = Query(""),
    criticality: str = Query(""), department: str = Query(""), environment: str = Query(""),
    exclude_retired: bool = Query(False), method: str = Query(""), band: str = Query(""), scan_age: str = Query(""),
    asset: str = Query(""), severity: str = Query(""), section: str = Query(""), status: str = Query(""),
    changed_days: int = Query(0, ge=0, le=3650),
) -> Filt:
    """FastAPI dependency: unknown values are dropped (never interpolated), lists are comma separated."""
    return Filt(
        q=q.strip(), benchmark=_csv(benchmark), os_family=[x.lower() for x in _csv(os_family)],
        criticality=[x.lower() for x in _csv(criticality)], department=_csv(department), environment=_csv(environment),
        exclude_retired=exclude_retired, method=[m for m in _csv(method) if m in METHODS],
        band=[b for b in _csv(band) if b in BANDS], scan_age=scan_age if scan_age in SCAN_AGE else "",
        asset=[int(x) for x in _csv(asset) if x.isdigit()][:5000], severity=[x.lower() for x in _csv(severity)],
        section=_csv(section), status=[s for s in _csv(status) if s in RESULT_STATUS], changed_days=changed_days,
    )


def asset_where(f: Filt, tenant_id: int) -> Tuple[str, Dict]:
    """WHERE over grc_it_assets a LEFT JOIN grc_cis_asset_posture p (inventory assets of the tenant)."""
    w = ["a.tenant_id = :t", "coalesce(a.status, '') <> 'adhoc'", "coalesce(a.last_seen_source, '') <> 'pentest-adhoc'"]
    p: Dict = {"t": tenant_id}
    if f.q:
        w.append("(a.name ILIKE :q OR a.host_name ILIKE :q OR a.ip_address ILIKE :q)")
        p["q"] = f"%{f.q}%"
    for col, vals, key, expr in (("benchmark", f.benchmark, "fb", "p.matched_benchmark"),
                                 ("os_family", f.os_family, "fo", "lower(coalesce(a.os_family, 'unknown'))"),
                                 ("criticality", f.criticality, "fc", "lower(coalesce(a.criticality, 'unset'))"),
                                 ("department", f.department, "fd", "coalesce(a.department, '(not set)')"),
                                 ("environment", f.environment, "fe", "coalesce(a.environment, '(not set)')"),
                                 ("method", f.method, "fm", "p.last_method")):
        if vals:
            w.append(f"{expr} = ANY(:{key})")
            p[key] = vals
    if f.exclude_retired:
        w.append("lower(coalesce(a.status, '')) <> ALL(:retired)")
        p["retired"] = list(RETIRED)
    if f.band:
        w.append("(" + " OR ".join(BANDS[b] for b in f.band) + ")")
    if f.scan_age:
        w.append(SCAN_AGE[f.scan_age])
    if f.asset:
        w.append("a.id = ANY(:fa)")
        p["fa"] = f.asset
    return " AND ".join(w), p


def scope_cte(f: Filt, tenant_id: int) -> Tuple[str, Dict]:
    """`f` CTE: one row per filtered asset with its posture (posture columns NULL until the first refresh)."""
    where, p = asset_where(f, tenant_id)
    return (f"f AS (SELECT a.id, a.name, a.host_name, a.os_normalized, lower(coalesce(a.os_family, 'unknown')) AS os_family, "
            f"lower(coalesce(a.criticality, 'unset')) AS criticality, a.department, a.environment, a.status AS asset_status, "
            f"p.matched_benchmark, coalesce(p.applicable, 0) AS applicable, coalesce(p.passed, 0) AS passed, "
            f"coalesce(p.failed, 0) AS failed, coalesce(p.error, 0) AS error, coalesce(p.na, 0) AS na, "
            f"coalesce(p.manual_pending, 0) AS manual_pending, coalesce(p.never_run, 0) AS never_run, "
            f"coalesce(p.crit_high_failed, 0) AS crit_high_failed, p.score, p.last_scan_at, p.last_method, "
            f"coalesce(p.scans, 0) AS scans, p.asset_id IS NOT NULL AS refreshed "
            f"FROM grc_it_assets a LEFT JOIN grc_cis_asset_posture p ON p.asset_id = a.id AND p.tenant_id = a.tenant_id "
            f"WHERE {where})"), p


def result_where(f: Filt, alias: str = "l") -> Tuple[str, Dict]:
    w, p = [], {}
    if f.severity:
        w.append(f"coalesce({alias}.severity, 'unset') = ANY(:rs)")
        p["rs"] = f.severity
    if f.section:
        w.append(f"coalesce({alias}.section, '-') = ANY(:rsec)")
        p["rsec"] = f.section
    if f.status:
        w.append(f"{alias}.status = ANY(:rst)")
        p["rst"] = f.status
    if f.changed_days:
        w.append(f"{alias}.status_changed_at >= now() - make_interval(days => :rcd)")
        p["rcd"] = f.changed_days
    return (" AND " + " AND ".join(w)) if w else "", p


# ── 60 s per-tenant cache (one backend process, DB pool 20+20: the dashboard must not re-run aggregates per view) ──
TTL = 60.0
_cache: Dict[tuple, Tuple[float, object]] = {}


def cached(key: tuple, fn: Callable[[], object]):
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < TTL:
        return hit[1]
    val = fn()
    if len(_cache) > 512:
        for k in [k for k, (t, _) in _cache.items() if now - t >= TTL] or list(_cache)[:256]:
            _cache.pop(k, None)
    _cache[key] = (now, val)
    return val


def tenant(db, user) -> int:
    from grc.routers.auth_router import get_user_primary_tenant
    return get_user_primary_tenant(user, db)


def cache_key(db, name: str, tid: int, f: Filt, *extra) -> tuple:
    return (str(db.get_bind().url.database), name, tid, f.key(), extra)


def rate(passed, failed):
    """The one CIS score: passed / (passed + failed); None when nothing was measured (never a 0 that reads as failing)."""
    p, f = int(passed or 0), int(failed or 0)
    return round(p / (p + f) * 100, 1) if p + f else None
