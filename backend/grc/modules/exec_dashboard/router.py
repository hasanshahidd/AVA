"""/exec-dashboard/summary — read-only aggregates for the Performance (exec) dashboard.

One GET, no writes. The math lives in service.summarize (self-checked there).
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from grc.models import GRCUser, ITAsset, get_db
from grc.models._pentest_exploit_results import PentestExploitResult
from grc.modules.vuln_management._adhoc_filter import inventory_assets_only, not_uncredentialed
from grc.modules.vuln_management.routers.dashboard import RESOLVED_STATUSES
from grc.modules.vuln_management.finding_basis import load_basis
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from .service import summarize

# Exec dashboard exposes org-wide security posture (vuln/exploit aggregates) — gate it so a
# low-privilege user can't read it. Fail-closed; Administrator + primary-contact bypass
# (grant dashboard:overview:view in Admin > Roles otherwise).
router = APIRouter(prefix="/exec-dashboard", tags=["Executive Dashboard"],
                   dependencies=[Depends(require_tenant_permission("dashboard:overview:view"))])

_E_KEYS = ("finding_id", "status", "confirmed", "access_proven", "created_at")


@router.get("/summary")
def summary(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    now = datetime.utcnow()  # discovered_at is naive UTC
    tids = get_user_tenants(current_user, db)
    if not tids:
        return summarize([], [], {}, [], now, RESOLVED_STATUSES)

    # ONE finding basis shared with the findings list (drill-down): the tile numbers below and the
    # list's `distinct=true` total are computed from the same rows — see vuln_management/finding_basis.py.
    basis = load_basis(db, tids)
    vulns, links, assets = basis.raw_rows, basis.raw_links, basis.assets
    A, E = ITAsset, PentestExploitResult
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
    out = summarize(basis.rows, basis.links, assets, exploits, now, RESOLVED_STATUSES)
    out["pentest"] = summarize(vulns, links, assets, exploits, now, RESOLVED_STATUSES)["pentest"]
    return out
