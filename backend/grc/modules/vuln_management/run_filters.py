"""Id sets behind the findings facets that name a run of something: a scan run (`first_scan` / `last_scan`),
an uploaded report (`report`) and a reachability bucket (`reach`).

Each returns the vulnerability ids to keep (the facet loader intersects them with the finding basis), or
None when the named record is not in the caller's tenants - the caller turns that into a 404, never into an
unfiltered list. Nothing here builds SQL from input: ids are integers, bucket names are whitelisted.
"""
from datetime import datetime
from typing import Dict, List, Optional, Set

from sqlalchemy import func
from sqlalchemy.orm import Session


def scan_run_window(job) -> tuple:
    """[start, end] of a scan run. A run still in flight ends "now"."""
    return job.started_at or job.created_at, job.finished_at or datetime.utcnow()


def scan_run_ids(db: Session, tenant_ids: List[int], job_id: int, mode: str) -> Optional[Set[int]]:
    """Findings on the scan run's asset that the run saw FIRST (`mode='first'`: first detection inside the
    run's window) or saw LAST (`mode='last'`: last_seen inside the window - every scan ingest stamps
    last_seen, so a later run on the same asset takes its findings over).

    shortcut: the run is matched by asset + time window because findings carry no scan-job id; two runs
    overlapping on one asset would share findings. Store the job id on the finding if that ever matters.
    """
    from ...models import PentestScanJob, Vulnerability as V, VulnerabilityAssetLink as L
    if mode not in ("first", "last"):
        raise ValueError("mode must be 'first' or 'last'")
    job = db.query(PentestScanJob).filter(PentestScanJob.id == job_id, PentestScanJob.tenant_id.in_(tenant_ids)).first()
    if job is None:
        return None
    start, end = scan_run_window(job)
    # a run that stopped without an end time (cancelled, failed before finishing) has no window to claim
    if job.asset_id is None or start is None or (job.finished_at is None and job.status not in ("queued", "running")):
        return set()
    col = func.coalesce(V.first_detected, V.discovered_at, V.created_at) if mode == "first" else V.last_seen
    return {r[0] for r in db.query(V.id).join(L, L.vulnerability_id == V.id).filter(
        V.tenant_id == job.tenant_id, L.asset_id == job.asset_id, col >= start, col <= end).all()}


def report_ids(db: Session, tenant_ids: List[int], report_id: int) -> Optional[Set[int]]:
    """Findings imported from one uploaded vulnerability report."""
    from ...models import Vulnerability as V, VulnerabilityReport as R
    rep = db.query(R.id, R.tenant_id).filter(R.id == report_id, R.tenant_id.in_(tenant_ids)).first()
    if rep is None:
        return None
    return {r[0] for r in db.query(V.id).filter(V.tenant_id == rep.tenant_id, V.report_id == report_id).all()}


def reach_ids(db: Session, tenant_ids: List[int], reach: str, scope_id: Optional[int] = None,
              members: Optional[Dict[int, List[int]]] = None) -> Set[int]:
    """Findings in the named reachability buckets (csv of choke_points.REACH_BUCKETS). With a CTEM scope:
    that scope's open findings, bucketed exactly as its Prioritise counters; without: every finding of the
    tenants. Unknown bucket -> ValueError (the router answers 400).

    `members` (distinct row id -> the vuln ids it stands for): the buckets become a PARTITION of the distinct
    findings - each finding sits in the first bucket (REACH_BUCKETS order) any of its records falls in. Raw
    buckets overlap once folded (one finding, reachable on one host, severed on another), so the four KPIs
    summed to 168 of 167."""
    from ...models import CtemScope
    from ...services.choke_points import REACH_BUCKETS, reach_bucket_ids
    from ...services.ctem_scopes import scope_vulnerability_ids
    wanted = [b.strip() for b in reach.split(",") if b.strip()]
    if not wanted or any(b not in REACH_BUCKETS for b in wanted):
        raise ValueError(f"reach must be a csv of {', '.join(REACH_BUCKETS)}")
    buckets: Dict[str, Set[int]] = {b: set() for b in REACH_BUCKETS}
    if scope_id:
        sc = db.query(CtemScope).filter(CtemScope.id == scope_id, CtemScope.tenant_id.in_(tenant_ids)).first()
        if sc is None:
            return set()
        got = reach_bucket_ids(db, sc.tenant_id, scope_vulnerability_ids(db, sc.tenant_id, sc.membership_rule))
        buckets = {b: set(got[b]) for b in REACH_BUCKETS}
    else:
        for t in tenant_ids:
            got = reach_bucket_ids(db, t)
            for b in REACH_BUCKETS:
                buckets[b] |= set(got[b])
    if members is None:
        return set().union(*(buckets[b] for b in wanted))
    return partition_reach(buckets, members, wanted)


def partition_reach(buckets: Dict[str, Set[int]], members: Dict[int, List[int]], wanted: List[str]) -> Set[int]:
    """The vuln ids of the distinct findings whose FIRST bucket (in `buckets` order) is one of `wanted`. Pure."""
    out: Set[int] = set()
    for rid, mem in members.items():
        ms = set(mem) or {rid}
        first = next((b for b, ids in buckets.items() if ids & ms), None)
        if first in wanted:
            out |= ms
    return out


def changed_ids(db: Session, tenant_ids: List[int], start: Optional[datetime], end: Optional[datetime]) -> Set[int]:
    """Findings with at least one workflow status change inside [start, end] - the findings behind the
    dashboard trend's "status changes" event count (same table, same window; one finding can change often)."""
    from ...models import GRCVulnWorkflowHistory as H, Vulnerability as V
    q = db.query(H.vulnerability_id).join(V, V.id == H.vulnerability_id).filter(
        V.tenant_id.in_(tenant_ids), H.performed_at.isnot(None))
    if start is not None:
        q = q.filter(H.performed_at >= start)
    if end is not None:
        q = q.filter(H.performed_at <= end)
    return {r[0] for r in q.distinct().all()}
