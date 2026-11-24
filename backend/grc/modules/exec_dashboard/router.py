"""/exec-dashboard/summary — read-only aggregates for the Performance (exec) dashboard.

One GET, no writes. The math lives in service.summarize (self-checked there).
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from fastapi import APIRouter, Depends
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from grc.models import GRCUser, ITAsset, Vulnerability, VulnerabilityAssetLink, get_db
from grc.models._pentest_exploit_results import PentestExploitResult
from grc.modules.vuln_management._adhoc_filter import exclude_adhoc, inventory_assets_only, not_uncredentialed
from grc.modules.vuln_management.routers.dashboard import RESOLVED_STATUSES
from grc.modules.vuln_management.dedup_count import NOT_A_FINDING_STATUSES, RETIRED_STATUSES, fold_distinct_vulns
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from .service import distinct_rows, summarize

# Exec dashboard exposes org-wide security posture (vuln/exploit aggregates) — gate it so a
# low-privilege user can't read it. Fail-closed; Administrator + primary-contact bypass
# (grant dashboard:overview:view in Admin > Roles otherwise).
router = APIRouter(prefix="/exec-dashboard", tags=["Executive Dashboard"],
                   dependencies=[Depends(require_tenant_permission("dashboard:overview:view"))])

_V_KEYS = ("id", "severity", "status", "source", "discovered_at", "kev_flag", "public_exploit_count",
           "exploitdb_count", "epss_score", "cve_id", "affected_host", "nvd_last_synced_at", "public_exploit_synced_at",
           "title", "affected_url", "affected_component")  # last three: the register's dedup key
_E_KEYS = ("finding_id", "status", "confirmed", "access_proven", "created_at")


@router.get("/summary")
def summary(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    now = datetime.utcnow()  # discovered_at is naive UTC
    tids = get_user_tenants(current_user, db)
    if not tids:
        return summarize([], [], {}, [], now, RESOLVED_STATUSES)

    V, L, A, E = Vulnerability, VulnerabilityAssetLink, ITAsset, PentestExploitResult
    vulns = [dict(zip(_V_KEYS, r)) for r in db.query(*(getattr(V, k) for k in _V_KEYS))
             .filter(V.tenant_id.in_(tids), exclude_adhoc(db)).all()]
    # INVENTORY ONLY: transient AI-pentest ad-hoc targets (status='adhoc' / source 'pentest-adhoc')
    # are not inventory. exclude_adhoc (above) keeps only vulns linked to >=1 managed asset - the rule
    # the Vulnerability dashboard uses; links are restricted to managed assets so a vuln also linked
    # to an ad-hoc target never attributes risk to that target.
    links = db.query(L.vulnerability_id, L.asset_id).join(V, V.id == L.vulnerability_id) \
        .join(A, A.id == L.asset_id).filter(V.tenant_id.in_(tids), *inventory_assets_only(A), *not_uncredentialed(A)).all()
    ids = {a for _, a in links}
    assets = {i: (n, bool(f1) or bool(f2)) for i, n, f1, f2 in
              db.query(A.id, A.name, A.internet_facing, A.is_internet_facing).filter(A.id.in_(ids), *inventory_assets_only(A), *not_uncredentialed(A)).all()} if ids else {}
    try:
        exploits = [dict(zip(_E_KEYS, r)) for r in db.query(*(getattr(E, k) for k in _E_KEYS))
                    .filter(E.tenant_id.in_(tids),
                            # exploit runs against ad-hoc pentest targets are not inventory evidence
                            or_(E.asset_id.is_(None),
                                ~E.asset_id.in_(db.query(A.id).filter(A.tenant_id.in_(tids),
                                                                      ~and_(*inventory_assets_only(A), *not_uncredentialed(A))))))
                    .order_by(E.created_at, E.id).all()]
    except Exception:  # noqa: BLE001 — table not provisioned on this tenant yet: report "unknown", not 0
        db.rollback()
        exploits = None
    # Headline findings = the register's DISTINCT fold (so exec "open" == register "open"), over real
    # findings only: false positives are not findings and retired-asset closures are not remediations,
    # so neither may inflate total / resolved. The pentest section keeps its raw per-row view.
    real = [v for v in vulns if v["status"] not in NOT_A_FINDING_STATUSES + RETIRED_STATUSES]
    groups, _ = fold_distinct_vulns(db, [SimpleNamespace(**v) for v in real])
    reps, rep_links = distinct_rows(real, [g["ids"] for g in groups.values()], links, RESOLVED_STATUSES)
    out = summarize(reps, rep_links, assets, exploits, now, RESOLVED_STATUSES)
    out["pentest"] = summarize(vulns, links, assets, exploits, now, RESOLVED_STATUSES)["pentest"]
    return out
