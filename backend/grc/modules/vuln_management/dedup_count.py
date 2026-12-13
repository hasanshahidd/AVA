"""The ONE deduped-distinct vulnerability count, shared by every "open vulnerabilities" surface.

Three surfaces must agree: the Vulnerability Register Overview (canonical), the IT Asset Inventory
"open vulns / Needs attention", and the AI Pentest "open findings". They used to diverge because only
the register deduped. This module holds the SINGLE fold — lifted verbatim from
`vuln_management/routers/dashboard.py::get_dashboard` — so all three read the same truth.

A distinct finding = one `dedup_key` group over the tenant's vulnerabilities, keyed by
{cve_id, title, asset_type (from the inventory-asset link), affected_url, affected_component}, with
the most-severe row as the group representative. `inventory_only` excludes ad-hoc pentest targets
(exclude_adhoc); `open_only` counts groups with at least one non-resolved member.
"""
from typing import Any, Dict, List, Tuple

from sqlalchemy.orm import Session, load_only

from ...models import Vulnerability, VulnerabilityAssetLink, ITAsset
from ._adhoc_filter import exclude_adhoc, inventory_assets_only

# Statuses that mean a finding is no longer open. Single source of truth — dashboard.py imports this.
RESOLVED_STATUSES = [
    "resolved", "remediated", "verified", "closed",
    "accepted", "false_positive", "auto_closed_decommissioned",
    "auto_closed_fixed",
]

# Not a finding at all (scanner noise closed as false positive) — excluded ENTIRELY from register /
# exec totals, resolved counts and lifecycle bars. NULL status means open, so it is kept.
NOT_A_FINDING_STATUSES = ["false_positive"]
# Closed because the asset was retired — a closure, but NOT a remediation: never counted as "resolved".
RETIRED_STATUSES = ["auto_closed_decommissioned"]


def real_findings_only(model=Vulnerability):
    """Filter condition dropping NOT_A_FINDING_STATUSES rows (NULL status kept)."""
    from sqlalchemy import or_
    return or_(model.status.is_(None), model.status.notin_(NOT_A_FINDING_STATUSES))


def basis_findings_only(model=Vulnerability):
    """The finding basis every distinct-findings headline and its drawer count (finding_basis.load_basis):
    findings only (template_type IS NULL: an advisory / NCA-template row is never a finding), no false
    positives, no retired-asset closures (NULL status kept). MIRRORS load_basis - change both together."""
    from sqlalchemy import and_, or_
    return and_(model.template_type.is_(None),
                or_(model.status.is_(None), model.status.notin_(NOT_A_FINDING_STATUSES + RETIRED_STATUSES)))


def fold_distinct_vulns(db: Session, vulns: List[Vulnerability], *, inventory_only: bool = True
                        ) -> Tuple[Dict[Any, dict], set]:
    """Fold Vulnerability rows into DISTINCT findings by dedup_key — the exact fold get_dashboard uses.

    asset_type (for the dedup key) and internet exposure come from one batch link query over the
    assets each vuln links to (inventory-only when `inventory_only`). Returns
    (groups, exposed_ids): groups maps dedup_key -> {"rep": most-severe Vulnerability, "ids": [vuln_id…]};
    exposed_ids is the set of vuln ids linked to an internet-facing asset. REUSE this — do not re-fold.
    """
    from grc.modules.pentest.dedup_tables import register_dedup_key
    from grc.modules.pentest.service import _SEV_RANK_DISTINCT

    _atype: Dict[int, str] = {}
    _exposed_ids: set = set()
    _all_ids = [v.id for v in vulns]
    if _all_ids:
        link_q = (
            db.query(VulnerabilityAssetLink.vulnerability_id, ITAsset.asset_type,
                     ITAsset.internet_facing, ITAsset.is_internet_facing)
            .join(ITAsset, ITAsset.id == VulnerabilityAssetLink.asset_id)
            .filter(VulnerabilityAssetLink.vulnerability_id.in_(_all_ids))
        )
        if inventory_only:
            link_q = link_q.filter(*inventory_assets_only(ITAsset))
        for vid, atype, inet, isinet in link_q.all():
            _atype.setdefault(vid, atype)
            if inet or isinet:
                _exposed_ids.add(vid)

    groups: Dict[Any, dict] = {}

    def _rank(v):
        return _SEV_RANK_DISTINCT.get((v.severity or "info").strip().lower(), 5)

    for v in vulns:
        try:
            k = register_dedup_key(v.cve_id, v.title, _atype.get(v.id), getattr(v, "affected_url", None),
                                   getattr(v, "affected_component", None))
        except Exception:  # noqa: BLE001 — a bad key must never merge unrelated rows
            k = ("_id", v.id)
        g = groups.get(k)
        if g is None:
            groups[k] = {"rep": v, "ids": [v.id]}
        else:
            g["ids"].append(v.id)
            if _rank(v) < _rank(g["rep"]):
                g["rep"] = v
    return groups, _exposed_ids


def distinct_vuln_count(db: Session, user_tenants: list, *,
                        open_only: bool = False, inventory_only: bool = True) -> int:
    """The deduped-distinct finding count for a tenant — the number every "open vulnerabilities"
    surface must show. `inventory_only` excludes ad-hoc pentest targets; `open_only` counts only
    groups with at least one non-resolved member. Returns 0 when there are no tenants."""
    total, open_ = distinct_vuln_counts(db, user_tenants, inventory_only=inventory_only)
    return open_ if open_only else total


def distinct_vuln_counts(db: Session, user_tenants: list, *, inventory_only: bool = True) -> Tuple[int, int]:
    """(total, open) distinct counts from ONE load + fold — callers needing both avoid folding twice. Shared under
    the finding-basis cache (it reads only findings, their links and assets): a page load no longer re-folds."""
    if not user_tenants:
        return 0, 0
    from .finding_basis import basis_cached
    return basis_cached(db, user_tenants, ("distinct_counts", inventory_only),
                        lambda: _distinct_vuln_counts(db, user_tenants, inventory_only=inventory_only))


def _distinct_vuln_counts(db: Session, user_tenants: list, *, inventory_only: bool) -> Tuple[int, int]:
    # Only the columns the fold + open test read — full rows decode every JSON column (~4 s on 8k rows).
    q = db.query(Vulnerability).options(load_only(
        Vulnerability.id, Vulnerability.cve_id, Vulnerability.title, Vulnerability.affected_url,
        Vulnerability.affected_component, Vulnerability.severity, Vulnerability.status,
    )).filter(Vulnerability.tenant_id.in_(user_tenants))
    if inventory_only:
        # findings only (template_type NULL): a bridged advisory / NCA-template row is not a finding
        q = q.filter(exclude_adhoc(db), Vulnerability.template_type.is_(None))
    vulns = q.all()
    groups, _ = fold_distinct_vulns(db, vulns, inventory_only=inventory_only)
    open_ids = {v.id for v in vulns if (v.status or "") not in RESOLVED_STATUSES}
    return len(groups), sum(1 for g in groups.values() if any(i in open_ids for i in g["ids"]))
