from typing import List, Optional
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, status, Query, UploadFile, File, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import func

from ....models import (
    Vulnerability, VulnerabilityReport, VulnerabilitySLAConfig,
    VulnerabilityAssetLink, VulnerabilityControlLink, VulnerabilityDependency, GRCUser,
    GRCVulnerabilityDepartmentAssignment, get_db
)
from ....models import ITAsset as _ITAsset
from ....schemas import (
    VulnerabilityCreate, VulnerabilityUpdate, VulnerabilityResponse,
    VulnerabilityAssign, VulnerabilityStatusChange, MessageResponse
)
from ....routers.auth_router import require_auth, get_user_tenants, get_user_primary_tenant, require_tenant_permission
from .._adhoc_filter import exclude_adhoc
from ...pentest.verdict import exploit_assessment


def _pub_exploits(v) -> int:
    return int(getattr(v, "public_exploit_count", 0) or 0) + int(getattr(v, "exploitdb_count", 0) or 0)


def _exploit_ctx(db, ids) -> dict:
    """{vuln_id: (reachability verdict, its reason, proven-by-pentest)} in two batched queries — the
    per-asset facts the exploitability tag needs beyond the finding row (see pentest.verdict)."""
    from sqlalchemy import text as _t
    ids = [int(i) for i in ids if i is not None]
    if not ids:
        return {}
    out = {i: (None, None, False) for i in ids}
    try:
        for vid, verdict, reason in db.execute(_t(
                "select distinct on (vulnerability_id) vulnerability_id, verdict, verdict_reason "
                "from grc_reachability_snapshots where vulnerability_id = any(:ids) "
                "order by vulnerability_id, assessed_at desc"), {"ids": ids}):
            out[vid] = (verdict, str(reason) if reason else None, False)
        for (fid,) in db.execute(_t(
                "select distinct finding_id from grc_pentest_exploit_results "
                "where finding_id = any(:sids) and (confirmed or access_proven)"), {"sids": [str(i) for i in ids]}):
            try:
                k = int(fid)
            except (TypeError, ValueError):
                continue
            if k in out:
                out[k] = (out[k][0], out[k][1], True)
    except Exception:  # noqa: BLE001 — the tag degrades to row-only evidence, never breaks the page
        import logging
        logging.getLogger(__name__).exception("exploit context lookup failed")
        db.rollback()
    return out


def _vector_letter(v):
    import re
    m = re.search(r"(?:^|/)AV:([NALP])", str(getattr(v, "cvss_vector", None) or getattr(v, "nvd_cvss_vector", None) or ""))
    return m.group(1) if m else None

router = APIRouter(tags=["Vulnerabilities"])


def validate_tenant_access(user: GRCUser, tenant_id: int, db: Session) -> None:
    user_tenants = get_user_tenants(user, db)
    if tenant_id not in user_tenants:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to this tenant's data"
        )


def get_vuln_or_404(vuln_id: int, user_tenants: List[int], db: Session) -> Vulnerability:
    vuln = db.query(Vulnerability).filter(
        Vulnerability.id == vuln_id,
        Vulnerability.tenant_id.in_(user_tenants)
    ).first()
    if not vuln:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vulnerability not found"
        )
    return vuln


def get_sla_days(tenant_id: int, severity: str, db: Session) -> int:
    sla = db.query(VulnerabilitySLAConfig).filter(
        VulnerabilitySLAConfig.tenant_id == tenant_id,
        VulnerabilitySLAConfig.severity == severity,
        VulnerabilitySLAConfig.is_active == True
    ).first()
    if sla:
        return sla.remediation_days
    defaults = {"critical": 7, "high": 30, "medium": 90, "low": 180, "info": 365}
    return defaults.get(severity, 90)


def generate_vuln_id(tenant_id: int, db: Session) -> str:
    count = db.query(Vulnerability).filter(Vulnerability.tenant_id == tenant_id).count()
    return f"VULN-{count + 1:05d}"


def _due_of(v: Vulnerability):
    """The effective due date (sla_due): the stored one, else first detection + the tenant's SLA days."""
    if v.due_date:
        return v.due_date
    from sqlalchemy.orm import object_session
    from ..sla_due import effective_due, sla_days
    _s = object_session(v)
    return effective_due(None, v.discovered_at, v.severity, sla_days(_s, [v.tenant_id])) if _s is not None else None


def _build_vulnerability_response(v: Vulnerability, solution_count=None, ctx=None) -> VulnerabilityResponse:
    if ctx is None:  # single-row callers: look the per-asset facts up for this one finding
        from sqlalchemy.orm import object_session
        _s = object_session(v)
        ctx = _exploit_ctx(_s, [v.id]).get(v.id) if _s is not None else None
    _reach, _reach_reason, _proven = ctx or (None, None, False)
    _xa = exploit_assessment(getattr(v, "exploit_status", None), getattr(v, "exploit_class", None),
                             kev=bool(getattr(v, "kev_flag", False)), public_exploits=_pub_exploits(v),
                             attack_vector=_vector_letter(v), reach=_reach, reach_reason=_reach_reason,
                             proven=_proven)
    linked_assets = []
    # True iff any linked asset is internet-facing — mirrors the dashboard's
    # internet_exposed_count (same two exposure columns), so the register's
    # Overview console agrees with the KPI instead of reading a false 0. Uses
    # the already eager-loaded asset, no extra query.
    internet_exposed = False
    if getattr(v, "asset_links", None):
        for link in v.asset_links:
            _a = getattr(link, "asset", None)
            if not _a:
                continue
            if getattr(_a, "name", None):
                linked_assets.append(_a.name)
            if getattr(_a, "internet_facing", None) or getattr(_a, "is_internet_facing", None):
                internet_exposed = True

    # The control(s) that CLOSE this finding — so the Mobilise/register rows can
    # show "closed by X" without an extra round-trip. Codes only; the full link
    # detail lives on the control-links endpoint.
    linked_control_codes = []
    for _cl in (getattr(v, "control_links", None) or []):
        _code = (getattr(getattr(_cl, "framework_control", None), "code", None)
                 or getattr(getattr(_cl, "normalized_control", None), "code", None)
                 or getattr(getattr(_cl, "parsed_framework_control", None), "control_id", None)
                 or getattr(getattr(_cl, "internal_control", None), "name", None))
        if _code and _code not in linked_control_codes:
            linked_control_codes.append(_code)

    # Department(s) this finding is routed to. Scanner findings almost never have
    # an individual `assigned_to`; real routing is a department assignment, so the
    # register/Owner column stays "Unassigned" without this. Eager-loaded on the
    # list path (see the joinedload below); a cheap lazy read elsewhere.
    assigned_departments = []
    for _da in (getattr(v, "department_assignments", None) or []):
        _dname = getattr(getattr(_da, "department", None), "name", None)
        if _dname and _dname not in assigned_departments:
            assigned_departments.append(_dname)

    return VulnerabilityResponse(
        id=v.id,
        tenant_id=v.tenant_id,
        report_id=v.report_id,
        vuln_id=v.vuln_id,
        title=v.title,
        description=v.description,
        severity=v.severity,
        cvss_score=v.cvss_score,
        cvss_vector=v.cvss_vector,
        cve_id=v.cve_id,
        cwe_id=v.cwe_id,
        cwe_ids=getattr(v, "cwe_ids", None),
        nvd_cvss_score=getattr(v, "nvd_cvss_score", None),
        nvd_cvss_vector=getattr(v, "nvd_cvss_vector", None),
        vpr_score=getattr(v, "vpr_score", None),
        cpe=getattr(v, "cpe", None),
        affected_component=v.affected_component,
        affected_host=v.affected_host,
        affected_port=v.affected_port,
        affected_url=v.affected_url,
        plugin_family=getattr(v, "plugin_family", None),
        evidence=v.evidence,
        reproduction_steps=v.reproduction_steps,
        recommendation=v.recommendation,
        ai_recommendation=v.ai_recommendation,
        ai_impact_assessment=v.ai_impact_assessment,
        status=v.status,
        resolution_notes=v.resolution_notes,
        discovered_at=v.discovered_at,
        due_date=_due_of(v),
        resolved_at=v.resolved_at,
        assigned_to=v.assigned_to,
        verified_by=v.verified_by,
        verified_at=v.verified_at,
        is_exception=v.is_exception,
        exception_reason=v.exception_reason,
        exception_approved_by=v.exception_approved_by,
        exception_expiry=v.exception_expiry,
        created_at=v.created_at,
        updated_at=v.updated_at,
        assignee_name=v.assignee.display_name if v.assignee else None,
        verifier_name=v.verifier.display_name if v.verifier else None,
        linked_assets=linked_assets,
        linked_control_codes=linked_control_codes,
        assigned_departments=assigned_departments,
        internet_exposed=internet_exposed,
        template_type=getattr(v, "template_type", None),
        template_fields=getattr(v, "template_fields", None) or None,
        # Threat-intelligence enrichment — all None on un-enriched rows. The
        # frontend hides each chip/badge when the value is None so rows without
        # a CVE-ID render exactly as before.
        epss_score=getattr(v, "epss_score", None),
        epss_percentile=getattr(v, "epss_percentile", None),
        kev_flag=getattr(v, "kev_flag", None),
        kev_date_added=getattr(v, "kev_date_added", None),
        nvd_published_at=getattr(v, "nvd_published_at", None),
        nvd_last_modified_at=getattr(v, "nvd_last_modified_at", None),
        nvd_last_synced_at=getattr(v, "nvd_last_synced_at", None),
        exploit_references=list(getattr(v, "exploit_references", None) or []) or None,
        composite_priority=getattr(v, "composite_priority", None),
        # These three are declared on the schema but were never populated
        # here, so they came back null on every response no matter what was
        # stored. That made the UI blind to exploit maturity and attack
        # vector — two of the seven scoring signals — and its score
        # permanently disagreed with the backend's.
        public_exploit_count=getattr(v, "public_exploit_count", None),
        public_exploit_refs=list(getattr(v, "public_exploit_refs", None) or []) or None,
        # Exploit-DB corroboration (the second public-exploit source) — both columns,
        # so cheap to expose on every row; the frontend ORs them for "exploit exists".
        exploitdb_count=getattr(v, "exploitdb_count", None),
        exploitdb_verified_count=getattr(v, "exploitdb_verified_count", None),
        # Pentest-AI exploitability verdict — the SOURCE the detail page's Exploit
        # Test / Analysis tabs read (never the CVSS heuristic). exploit_verdict is
        # the one canonical collapse of exploit_status, shared with the pentest
        # "Attack path" modal so the two surfaces can never disagree.
        exploit_status=getattr(v, "exploit_status", None),
        exploit_class=getattr(v, "exploit_class", None),
        # Evidence first: KEV / public exploit => exploitable (see pentest.verdict).
        exploit_verdict=_xa["verdict"],
        exploit_verdict_label=_xa["label"],
        exploit_verdict_reason=_xa["reason"],
        # Populated only by the detail endpoint (a query); None on list rows.
        solution_count=solution_count,
        # Phase 6 — vendor patch intelligence.
        patch_references=list(getattr(v, "patch_references", None) or []) or None,
        vendor_advisory_ids=list(getattr(v, "vendor_advisory_ids", None) or []) or None,
        remediation_guidance=getattr(v, "remediation_guidance", None),
        psirt_synced_at=getattr(v, "psirt_synced_at", None),
        psirt_source=getattr(v, "psirt_source", None),
        # Phase 8 — exception workflow.
        exception_status=getattr(v, "exception_status", None) or None,
        exception_requested_by_id=getattr(v, "exception_requested_by_id", None),
        exception_requested_at=getattr(v, "exception_requested_at", None),
        exception_justification=getattr(v, "exception_justification", None),
        exception_compensating_controls=list(
            getattr(v, "exception_compensating_controls", None) or []
        ) or None,
        exception_approved_at=getattr(v, "exception_approved_at", None),
        exception_expires_at=getattr(v, "exception_expires_at", None),
        exception_denial_reason=getattr(v, "exception_denial_reason", None),
        exception_revoked_by_id=getattr(v, "exception_revoked_by_id", None),
        exception_revoked_at=getattr(v, "exception_revoked_at", None),
        exception_revocation_reason=getattr(v, "exception_revocation_reason", None),
        exception_metadata=dict(getattr(v, "exception_metadata", None) or {}) or None,
        # Scanner closure loop — provenance + verified-close evidence.
        connection_id=getattr(v, "connection_id", None),
        source=getattr(v, "source", None),
        external_vuln_id=getattr(v, "external_vuln_id", None),
        scanner_status=getattr(v, "scanner_status", None),
        first_detected=getattr(v, "first_detected", None),
        last_seen=getattr(v, "last_seen", None),
        last_seen_scan_id=getattr(v, "last_seen_scan_id", None),
        closed_at=getattr(v, "closed_at", None),
        closed_by=getattr(v, "closed_by", None),
        closure_evidence=dict(getattr(v, "closure_evidence", None) or {}) or None,
        seen_by=dict(getattr(v, "seen_by", None) or {}) or None,
        reopened_at=getattr(v, "reopened_at", None),
        reopen_count=getattr(v, "reopen_count", None),
    )


# Statuses that should be hidden from the default vulnerability register list.
# Mirrors `RESOLVED_STATUSES` in the dashboard router so the two views stay
# consistent on what counts as "closed/mitigated".
# Terminal/closed statuses — hidden from the default list view. The new
# `auto_closed_decommissioned` value is set by the asset-lifecycle auto-close
# hook (asset_lifecycle._auto_close_linked_vulns) when a linked asset enters
# decommissioned/retired; treated identically to other terminal states for
# filtering, but reports can distinguish it via the literal value.
_LIST_CLOSED_STATUSES = [
    "resolved", "remediated", "verified", "closed",
    "accepted", "false_positive", "auto_closed_decommissioned",
    # Set by the scanner closure engine when a completed re-scan covering the
    # host no longer reports the finding (evidence in closure_evidence).
    "auto_closed_fixed",
]


def _when(value: Optional[str], end: bool = False) -> Optional[datetime]:
    """ISO date or datetime query value -> naive UTC datetime (a bare date = start / end of that day). Bad input -> 400."""
    if not value:
        return None
    try:
        if len(value) == 10:
            d = datetime.strptime(value, "%Y-%m-%d")
            return d.replace(hour=23, minute=59, second=59, microsecond=999999) if end else d
        return datetime.fromisoformat(value.replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        raise HTTPException(status_code=400, detail="dates must be YYYY-MM-DD or ISO datetimes")


IDS_PATTERN = r"^\d+(,\d+)*$"   # csv of vulnerability ids; anything else is a 422


class FindingFacets:
    """Facet filters shared by the findings list and /vulnerabilities/summary (interactive drill-down).

    `distinct=true` puts the request on the DASHBOARD basis — one row per distinct finding, real
    findings only, inventory only — so a Performance tile number equals the list total behind it
    (finding_basis.py). The facets also work on the raw basis. csv params take several values and a
    leading '!' excludes ("critical,high" / "!info"). Every value is matched against whitelists or
    compared in Python; nothing here reaches SQL as text.
    """

    def __init__(
        self,
        distinct: bool = False,
        severity: Optional[str] = Query(None, max_length=200),
        status_filter: Optional[str] = Query(None, max_length=60),
        include_closed: bool = False,
        closed_only: bool = False,
        search: Optional[str] = Query(None, max_length=200),
        search_in: Optional[str] = Query(None, max_length=120, description="csv of title,cve_id,vuln_id,affected_host,asset"),
        has_exploit: Optional[bool] = None,
        asset_id: Optional[int] = None,
        # --- added for the interactive dashboards ---
        age_min: Optional[int] = Query(None, ge=-36500, le=36500, description="days since first detected, inclusive"),
        age_max: Optional[int] = Query(None, ge=-36500, le=36500),
        kev: Optional[bool] = None,
        epss_min: Optional[float] = Query(None, ge=0, le=1),
        has_cve: Optional[bool] = None,
        internet_facing: Optional[bool] = None,
        source: Optional[str] = Query(None, max_length=400, description="csv of scan sources; 'manual' = none"),
        assessment: Optional[str] = Query(None, max_length=120, description="csv of vulnerability_scan,web_application_scan,penetration_test"),
        asset: Optional[str] = Query(None, max_length=12000, description="csv of asset ids; 'none' = no linked asset"),   # shortcut: ~2k ids in a GET (a filtered overview drill); POST it if estates pass that
        department_id: Optional[int] = None,
        # --- added for the Performance / Vulnerabilities drill-downs ---
        first_from: Optional[str] = Query(None, max_length=40, description="first detected on/after (ISO date or datetime)"),
        first_to: Optional[str] = Query(None, max_length=40),
        resolved_from: Optional[str] = Query(None, max_length=40, description="resolved on/after; real findings only"),
        resolved_to: Optional[str] = Query(None, max_length=40),
        department: Optional[str] = Query(None, max_length=200, description="csv of department ids; 'none' = unrouted"),
        cve: Optional[str] = Query(None, max_length=400, description="csv of exact CVE ids; 'none' = no CVE"),
        overdue: Optional[bool] = None,
        exception: Optional[bool] = None,
        ai_pentest: Optional[bool] = None,
        family: Optional[str] = Query(None, max_length=600, description="';'-separated plugin families; 'uncategorized' = none"),
        priority: Optional[str] = Query(None, max_length=60, description="csv of contextual-priority tiers critical,high,medium,low,unscored"),
        analysable: Optional[bool] = Query(None, description="carries a CVE, CWE or CVSS vector (CTEM real vs informational)"),
        scope: Optional[str] = Query(None, max_length=400, pattern=IDS_PATTERN, description="CTEM scope id, or a csv of ids (findings on ANY of those scopes' assets, each counted once)"),
        ids: Optional[str] = Query(None, max_length=20000, pattern=IDS_PATTERN, description="csv of vulnerability ids (a counter that names its findings)"),
        # --- scan run / reachability / report / owner drill-downs ---
        first_scan: Optional[int] = Query(None, ge=1, description="scan job id: findings FIRST seen by that scan run"),
        last_scan: Optional[int] = Query(None, ge=1, description="scan job id: findings LAST seen by that scan run"),
        reach: Optional[str] = Query(None, max_length=80, description="csv of reachable,undeterminable,severed,not_calculated (within `scope` when given)"),
        report: Optional[int] = Query(None, ge=1, description="uploaded vulnerability report id: findings imported from it"),
        assignee: Optional[str] = Query(None, max_length=200, pattern=r"^!?(none|\d+)(,!?(none|\d+))*$", description="csv of assigned user ids; 'none' = unassigned"),
        mitigated: Optional[bool] = Query(None, description="has at least one mitigation recorded"),
        has_patch: Optional[bool] = Query(None, description="a vendor patch / fix on file (patch references or remediation guidance)"),
        epss_band: Optional[str] = Query(None, max_length=80, description="csv of very_high,high,moderate,low,negligible,unscored"),
        enriched: Optional[bool] = Query(None, description="any threat-intel signal landed (NVD sync, EPSS, KEV or exploit feeds)"),
        changed_from: Optional[str] = Query(None, max_length=40, description="had a workflow status change on/after (ISO date or datetime)"),
        changed_to: Optional[str] = Query(None, max_length=40),
    ):
        self.changed = (_when(changed_from), _when(changed_to, end=True))
        self.scope, self.ids = scope, ids
        self.first_scan, self.last_scan, self.reach, self.report = first_scan, last_scan, reach, report
        extra = dict(first_from=_when(first_from), first_to=_when(first_to, end=True),
                     resolved_from=_when(resolved_from), resolved_to=_when(resolved_to, end=True),
                     department=department, cve=cve, overdue=overdue, exception=exception, ai_pentest=ai_pentest,
                     family=family, priority=priority, analysable=analysable,
                     assignee=assignee, mitigated=mitigated, has_patch_f=has_patch, epss_band=epss_band, enriched=enriched)
        self.distinct = distinct
        self.department_id = department_id
        self.state = (f"={status_filter}" if status_filter else "closed" if closed_only
                      else "all" if include_closed else "open")
        assets = ",".join(x for x in (asset, str(asset_id) if asset_id else None) if x) or None
        self.match = dict(
            severity=severity, age_min=age_min, age_max=age_max, kev=kev, epss_min=epss_min,
            has_exploit=has_exploit, has_cve=has_cve, internet_facing=internet_facing, source=source,
            assessment=assessment, asset=assets, search=search, search_in=search_in, **extra)
        # The basis path is taken only when asked for (distinct) or when a facet the plain SQL list
        # does not know is present — every existing caller keeps its old query untouched.
        self.use_basis = bool(
            distinct or department_id or asset or search_in or scope or ids or first_scan or last_scan or reach or report
            or changed_from or changed_to
            or any(v is not None for v in extra.values())
            or any(v is not None for v in (age_min, age_max, kev, epss_min, has_cve, internet_facing, source, assessment))
            or (severity and ("," in severity or "!" in severity)))

    def load(self, db: Session, tenant_ids: List[int]):
        """(basis, matcher keyword arguments) — the single place the facets are turned into filters."""
        from ..finding_basis import load_basis
        basis = load_basis(db, tenant_ids, distinct=self.distinct)
        member_ids = None
        if self.department_id:
            member_ids = {r[0] for r in db.query(GRCVulnerabilityDepartmentAssignment.vulnerability_id)
                          .filter(GRCVulnerabilityDepartmentAssignment.department_id == self.department_id).all()}
        def narrow(more):   # every id filter must hold
            return set(more) if member_ids is None else member_ids & set(more)
        if self.ids:
            member_ids = narrow(int(x) for x in self.ids.split(","))
        scope_ids = [int(x) for x in str(self.scope).split(",")] if self.scope else []
        if scope_ids:
            from ....models import CtemScope
            from ....services.ctem_scopes import scope_vulnerability_ids
            in_scopes: set = set()   # several scopes = the union: a finding in two scopes is one finding
            for sid in scope_ids:
                sc = db.query(CtemScope).filter(CtemScope.id == sid, CtemScope.tenant_id.in_(tenant_ids)).first()
                if not sc:   # another tenant's scope reads as missing; never fall through to unscoped findings
                    raise HTTPException(status_code=404, detail="CTEM scope not found")
                in_scopes |= set(scope_vulnerability_ids(db, sc.tenant_id, sc.membership_rule, include_closed=True))
            member_ids = narrow(in_scopes)
        from ..run_filters import reach_ids, report_ids, scan_run_ids
        for job_id, mode in ((self.first_scan, "first"), (self.last_scan, "last")):
            if job_id:
                got = scan_run_ids(db, tenant_ids, job_id, mode)
                if got is None:   # another tenant's scan job reads as missing
                    raise HTTPException(status_code=404, detail="Scan run not found")
                member_ids = narrow(got)
        if self.report:
            got = report_ids(db, tenant_ids, self.report)
            if got is None:
                raise HTTPException(status_code=404, detail="Report not found")
            member_ids = narrow(got)
        if self.reach:
            try:   # inside a scope: the scope's own buckets (the CTEM Prioritise counters); else the tenant's
                member_ids = narrow(reach_ids(db, tenant_ids, self.reach, scope_ids[0] if len(scope_ids) == 1 else None,
                                              members=(basis.members or {r["id"]: [r["id"]] for r in basis.rows}) if self.distinct else None))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        changed = getattr(self, "changed", (None, None))
        if changed[0] or changed[1]:
            from ..run_filters import changed_ids
            member_ids = narrow(changed_ids(db, tenant_ids, *changed))
        return basis, dict(state=self.state, member_ids=member_ids, **self.match)

    def any_set(self) -> bool:
        """A record filter is present (a page cross-filter reaching a server-aggregated panel)."""
        return bool(any(v not in (None, "") for v in self.match.values()) or self.ids or self.scope or self.department_id
                    or self.first_scan or self.last_scan or self.reach or self.report or any(getattr(self, "changed", (None, None))))

    def member_ids(self, db: Session, tenant_ids: List[int], now: Optional[datetime] = None) -> Optional[set]:
        """Every stored vulnerability id behind the findings these facets select, IN ANY STATE (each panel keeps its
        own open/closed rule); None when no facet is set, so a panel without a page filter counts everything as
        before. The classic dashboard's SLA gauge, trends, threat intel and heat map recount through this."""
        if not self.any_set():
            return None
        from ..dedup_count import RESOLVED_STATUSES
        from ..finding_basis import match_findings
        basis, kw = self.load(db, tenant_ids)
        kw["state"] = "all"
        rows = match_findings(basis, now or datetime.utcnow(), RESOLVED_STATUSES, **kw)
        return {m for r in rows for m in basis.members.get(r["id"], [r["id"]])}

    def rows(self, db: Session, tenant_ids: List[int], now: datetime):
        """(basis, matching rows)."""
        from ..dedup_count import RESOLVED_STATUSES
        from ..finding_basis import match_findings
        basis, kw = self.load(db, tenant_ids)
        return basis, match_findings(basis, now, RESOLVED_STATUSES, **kw)


_SWEEP_EVERY = 60.0
_last_sweep: dict = {}


def _sweep_due(db: Session, user_tenants: List[int]) -> bool:
    """True at most once per _SWEEP_EVERY seconds per (database, tenant set)."""
    import time
    url = db.get_bind().url
    key, now = (url.host, url.port, url.database, tuple(sorted(user_tenants))), time.monotonic()
    if now - _last_sweep.get(key, -_SWEEP_EVERY) < _SWEEP_EVERY:
        return False
    _last_sweep[key] = now
    return True


# Whitelisted sort keys for the list (`sort=cvss` ascending, `sort=-cvss` descending). Never a raw column name.
def _sort_columns():
    from sqlalchemy import case
    sev = func.lower(Vulnerability.severity)
    sev_rank = case((sev == "critical", 4), (sev == "high", 3), (sev == "medium", 2), (sev == "low", 1), else_=0)
    return {
        "created_at": Vulnerability.created_at, "discovered_at": Vulnerability.discovered_at, "severity": sev_rank,
        "cvss": Vulnerability.cvss_score, "epss": Vulnerability.epss_score, "priority": Vulnerability.composite_priority,
        "title": Vulnerability.title, "status": Vulnerability.status, "due_date": Vulnerability.due_date,
        "cve": Vulnerability.cve_id, "id": Vulnerability.id,
    }


def _order_by(sort: Optional[str]):
    if not sort:
        return [Vulnerability.created_at.desc()]
    desc, key = sort.startswith("-"), sort.lstrip("-")
    cols = _sort_columns()
    if key not in cols:
        raise HTTPException(status_code=400, detail=f"sort must be one of {', '.join(sorted(cols))} (prefix '-' for descending)")
    col = cols[key]
    return [(col.desc() if desc else col.asc()).nulls_last(), Vulnerability.id.desc()]


@router.get("/vulnerabilities/summary")
def findings_summary(
    group_by: Optional[str] = Query(None, max_length=20),
    total_only: bool = Query(False),
    facets: FindingFacets = Depends(),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
):
    """Counts for a facet-filtered finding set. Read-only. Use `distinct=true` for dashboard-basis numbers.

    * `total`    — findings matching every filter (= the list's X-Total-Count for the same query).
    * `findings` — the Performance-tile numbers (shape of /exec-dashboard/summary `findings`, plus `by_age`)
                   for cross-filtered tiles. FACETED: each breakdown ignores the filter on its own
                   dimension, so a tile still shows all its values while one is selected.
    * `groups`   — with `group_by`: one strict count per group (drawer "Group by", hover peek)."""
    from ..dedup_count import RESOLVED_STATUSES
    from ..finding_basis import GROUP_BYS, faceted_summary, group_counts
    if group_by and group_by not in GROUP_BYS:
        raise HTTPException(status_code=400, detail=f"group_by must be one of {', '.join(GROUP_BYS)}")
    now = datetime.utcnow()  # discovered_at is naive UTC
    basis, kw = facets.load(db, get_user_tenants(current_user, db))
    if total_only and not group_by:   # a number proving itself needs only the total: faceted_summary's own rows
        from ..finding_basis import match_findings
        return {"total": len(match_findings(basis, now, RESOLVED_STATUSES, **kw))}
    rows, findings = faceted_summary(basis, now, RESOLVED_STATUSES, **kw)
    out = {"total": len(rows), "findings": findings}
    if group_by:
        out["groups"] = group_counts(rows, basis, group_by, now)
    return out


_FACETS_DEPENDANT = None
MAX_TOTALS = 200


def _facets_from_query(qs: str) -> "FindingFacets":
    """FindingFacets from one query string, validated exactly as FastAPI validates the summary's own params."""
    from fastapi.dependencies.utils import get_dependant, request_params_to_args
    from starlette.datastructures import QueryParams
    global _FACETS_DEPENDANT
    if _FACETS_DEPENDANT is None:
        _FACETS_DEPENDANT = get_dependant(path="", call=FindingFacets)
    values, errors = request_params_to_args(_FACETS_DEPENDANT.query_params, QueryParams(qs))
    if errors:
        raise ValueError(str(errors)[:200])
    return FindingFacets(**values)


@router.get("/vulnerabilities/summary/totals")
def findings_summary_totals(
    q: List[str] = Query(..., description="one /vulnerabilities/summary query string per number"),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
):
    """Many `/vulnerabilities/summary?total_only=true` in one call: a page of drill numbers proving themselves.
    Each query string is validated like the summary's own params and counted with the same matcher over the same
    basis, so each total equals that summary's `total`. Returns {"totals": [...]} in request order; null = that
    query string was invalid (the summary would have answered 422). Read-only."""
    from ..dedup_count import RESOLVED_STATUSES
    from ..finding_basis import match_findings
    if len(q) > MAX_TOTALS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_TOTALS} queries per call")
    tenant_ids, now, totals = get_user_tenants(current_user, db), datetime.utcnow(), []
    for qs in q:
        try:
            facets = _facets_from_query(qs)
        except ValueError:
            totals.append(None)
            continue
        basis, kw = facets.load(db, tenant_ids)
        totals.append(len(match_findings(basis, now, RESOLVED_STATUSES, **kw)))
    return {"totals": totals}


@router.get("/vulnerabilities/scan-run-counts")
def scan_run_counts(
    limit: int = Query(100, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
):
    """{job id: {first, last}} for the newest scan runs: distinct findings FIRST seen / LAST seen by each run,
    counted with the same rule and basis as the `first_scan` / `last_scan` list filters (so a number on the
    Scan page equals the list it opens). Read-only."""
    from ....models import PentestScanJob
    from ..dedup_count import RESOLVED_STATUSES
    from ..finding_basis import load_basis, match_findings
    from ..run_filters import scan_run_ids
    tenant_ids = get_user_tenants(current_user, db)
    if not tenant_ids:
        return {"runs": {}}
    basis, now = load_basis(db, tenant_ids, distinct=True), datetime.utcnow()
    out = {}
    for (job_id,) in db.query(PentestScanJob.id).filter(PentestScanJob.tenant_id.in_(tenant_ids)) \
            .order_by(PentestScanJob.id.desc()).limit(limit).all():
        out[job_id] = {mode: len(match_findings(basis, now, RESOLVED_STATUSES, state="all",
                                                member_ids=scan_run_ids(db, tenant_ids, job_id, mode) or set()))
                       for mode in ("first", "last")}
    return {"runs": out}


@router.get("/vulnerabilities/flow")
def findings_flow(
    days: int = Query(90, ge=7, le=365),
    facets: FindingFacets = Depends(),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
):
    """Opened vs resolved per day for the last `days`, under the same facets as the list. Read-only.
    Same rules as /dashboard/trends (new = distinct findings by first detection, resolved = rows by
    resolved_at), computed on the finding basis so each bar equals the list total it drills into."""
    from ..dedup_count import RESOLVED_STATUSES
    from ..finding_basis import flow, load_basis
    basis, kw = facets.load(db, get_user_tenants(current_user, db))
    if not facets.distinct:   # the "new" series is distinct by definition
        basis = load_basis(db, get_user_tenants(current_user, db), distinct=True)
    return flow(basis, datetime.utcnow(), RESOLVED_STATUSES, days, **kw)


@router.get("/vulnerabilities", response_model=List[VulnerabilityResponse])
def list_vulnerabilities(
    response: Response,
    tenant_id: Optional[int] = None,
    report_id: Optional[int] = None,
    severity: Optional[str] = None,
    status_filter: Optional[str] = None,
    assigned_to: Optional[int] = None,
    cve_id: Optional[str] = None,
    # Domain filter — the scanner family a finding belongs to. Used by the
    # grouped register view to load one domain's findings on expand.
    plugin_family: Optional[str] = None,
    is_exception: Optional[bool] = None,
    is_overdue: Optional[bool] = None,
    # Filter by template source. Used by the NCA register to surface only the
    # vulnerabilities ingested from the NCA template (template_type="NCA Template").
    # Special sentinel "_general" returns vulns with template_type IS NULL.
    template_type: Optional[str] = None,
    # New: closed/mitigated vulnerabilities are hidden by default to keep the
    # operational register focused on what still needs work. Two toggles:
    #   include_closed=true → include closed/mitigated alongside open ones
    #   closed_only=true    → show ONLY closed/mitigated (the "show closed" view)
    # An explicit `status_filter=<value>` always wins over these toggles so
    # existing callers that pin a specific status (and any saved bookmarks)
    # behave exactly as before.
    include_closed: bool = False,
    closed_only: bool = False,
    search: Optional[str] = None,
    # Public-exploit filter (GitHub PoC OR Exploit-DB). Distinct from KEV.
    # True → only findings with a public exploit; False → only those without.
    has_exploit: Optional[bool] = None,
    # ATT&CK tactic richness filter — True keeps findings whose mapped chain
    # spans ≥ HIGH_TACTICS_MIN distinct tactics (see attack.selection).
    high_tactics: Optional[bool] = None,
    # CTEM Phase 3 — scope filter. Findings on the scope's member assets,
    # resolved by the ONE shared resolver so this register and a scope's
    # cycle counters can never disagree.
    ctem_scope_id: Optional[int] = None,
    # Filter to findings linked to ONE asset (the register's "by asset" filter).
    # Matches through grc_vulnerability_asset_links, so it honours the same
    # auto/manual links shown on the asset's own page.
    asset_id: Optional[int] = None,
    # Interactive drill-down facets (age / KEV / EPSS / internet-facing / source / assessment /
    # department / multi-value severity) and `distinct=true` = the dashboard counting basis.
    facets: FindingFacets = Depends(),
    # Whitelisted sort: created_at | discovered_at | severity | cvss | epss | priority | title | status |
    # due_date | cve | id, '-' prefix = descending. Default newest first.
    sort: Optional[str] = Query(None, max_length=30),
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view"))
):
    """The matching total (before skip/limit) is returned in the `X-Total-Count` response header."""
    response.headers["X-Total-Count"] = "0"
    order_by = _order_by(sort)
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        return []

    # Both sweeps below write; on every list call they cost seconds (the backfill re-reads every un-scorable NULL
    # row, which never converges) and a page fires several list calls. Run them at most once a minute per tenant set.
    if _sweep_due(db, user_tenants):
        # Lapse any risk acceptances that are past their review date before we read.
        #
        # The proper home for this is the nightly Celery task in grc/tasks/exceptions.py,
        # but no worker runs in this deployment, which meant acceptances never actually
        # expired — a finding parked as "accepted" stayed hidden forever. Doing it here
        # is a bounded, indexed query (exception_status + exception_expires_at are both
        # indexed) scoped to the caller's tenants, and it runs once per register load
        # rather than once per record. When a worker does exist this stays correct;
        # it just finds nothing to do.
        try:
            from ....services.vuln_exception import expire_due_exceptions
            expire_due_exceptions(db, tenant_ids=user_tenants)
        except Exception:  # noqa: BLE001 — never let the sweep break the register
            import logging
            logging.getLogger(__name__).exception("exception expiry sweep failed")
            db.rollback()

        # Same rationale as the sweep above (no Celery worker in this deployment):
        # composite_priority (the register's Contextual score) is otherwise written only
        # when a finding is individually opened / edited / enriched, so a register nobody
        # has clicked through shows "not scored" for every row despite every input
        # (CVSS/EPSS/KEV/…) already being present. Score the NULL rows once, in place, from
        # stored fields only — no external calls. Bounded + best-effort; converges to a
        # no-op after the first load.
        try:
            from ..enrichment.enrichment_service import backfill_composite_priorities
            backfill_composite_priorities(db, user_tenants)
        except Exception:  # noqa: BLE001 — never let the backfill break the register
            import logging
            logging.getLogger(__name__).exception("composite priority backfill failed")
            db.rollback()

        # Old installed-software matches the current matcher no longer makes, on hosts that are never scanned again.
        try:
            from ...pentest.sw_reconcile import close_stale_software_matches
            close_stale_software_matches(db, user_tenants)
        except Exception:  # noqa: BLE001 — never let the recheck break the register
            import logging
            logging.getLogger(__name__).exception("software match recheck failed")
            db.rollback()

    # Collections via selectinload (one IN query each) — joinedload of three sibling
    # collections multiplies rows per finding, which hurts now the register loads in full.
    query = db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        # Asset once per distinct asset, only the columns the row uses: joinedload decoded every
        # asset JSON column (installed-software blobs) once PER LINK — ~10 s on the full register.
        selectinload(Vulnerability.asset_links).selectinload(VulnerabilityAssetLink.asset)
            .load_only(_ITAsset.id, _ITAsset.name, _ITAsset.internet_facing, _ITAsset.is_internet_facing),
        selectinload(Vulnerability.department_assignments).joinedload(GRCVulnerabilityDepartmentAssignment.department),
        selectinload(Vulnerability.control_links).joinedload(VulnerabilityControlLink.framework_control),
        selectinload(Vulnerability.control_links).joinedload(VulnerabilityControlLink.normalized_control),
        selectinload(Vulnerability.control_links).joinedload(VulnerabilityControlLink.internal_control),
        selectinload(Vulnerability.control_links).joinedload(VulnerabilityControlLink.parsed_framework_control),
    ).filter(Vulnerability.tenant_id.in_(user_tenants), exclude_adhoc(db))

    if tenant_id:
        validate_tenant_access(current_user, tenant_id, db)
        query = query.filter(Vulnerability.tenant_id == tenant_id)
    if report_id:
        query = query.filter(Vulnerability.report_id == report_id)
    if facets.use_basis:
        # Facet path: severity / status / age / exploit signals / asset / search are decided by the shared
        # matcher over the finding basis (the dashboard's own rows), then pinned here by id.
        _, _matched = facets.rows(db, user_tenants, datetime.utcnow())
        query = query.filter(Vulnerability.id.in_([r["id"] for r in _matched]))
        severity = status_filter = search = has_exploit = asset_id = None
        include_closed = True
    if severity:
        query = query.filter(Vulnerability.severity == severity)
    if status_filter:
        query = query.filter(Vulnerability.status == status_filter)
    else:
        # Apply the closed/open toggle only when no explicit status was given.
        if closed_only:
            query = query.filter(Vulnerability.status.in_(_LIST_CLOSED_STATUSES))
        elif not include_closed:
            query = query.filter(Vulnerability.status.notin_(_LIST_CLOSED_STATUSES))
    if ctem_scope_id:
        # THE shared scope→findings helper — the SAME function the cycle counters
        # call, so this register and the counts beside it cannot drift apart (one
        # definition, structural not incidental). include_closed=True → this is
        # pure MEMBERSHIP; the open/closed policy is the status toggle above, so
        # `ctem_scope_id` composes with include_closed / closed_only instead of
        # being silently forced open-only.
        from ....models import CtemScope
        from ....services.ctem_scopes import scope_vulnerability_ids
        _scope = db.query(CtemScope).filter(
            CtemScope.id == ctem_scope_id,
            CtemScope.tenant_id.in_(user_tenants),
        ).first()
        if not _scope:
            raise HTTPException(status_code=404, detail="CTEM scope not found")
        try:
            _scoped_vuln_ids = scope_vulnerability_ids(
                db, _scope.tenant_id, _scope.membership_rule, include_closed=True)
        except Exception as exc:
            # FAIL LOUD, never WIDE. A scope that cannot resolve must NOT fall
            # through to an unfiltered tenant-wide register — that would silently
            # show every finding in the tenant. Surface 500 instead of swallowing.
            import logging
            logging.getLogger(__name__).exception("ctem scope filter failed")
            raise HTTPException(
                status_code=500,
                detail="Could not resolve the CTEM scope filter; refusing to return unscoped findings.",
            ) from exc
        if _scoped_vuln_ids:
            query = query.filter(Vulnerability.id.in_(_scoped_vuln_ids))
        else:
            query = query.filter(False)  # empty scope → no rows, honestly
    if asset_id:
        query = query.filter(
            Vulnerability.id.in_(
                db.query(VulnerabilityAssetLink.vulnerability_id).filter(
                    VulnerabilityAssetLink.asset_id == asset_id
                )
            )
        )
    if assigned_to:
        query = query.filter(Vulnerability.assigned_to == assigned_to)
    if cve_id:
        query = query.filter(Vulnerability.cve_id.ilike(f"%{cve_id}%"))
    if plugin_family:
        # "Uncategorized" is the UI label for findings with no scanner family.
        if plugin_family == "Uncategorized":
            query = query.filter(Vulnerability.plugin_family.is_(None))
        else:
            query = query.filter(Vulnerability.plugin_family == plugin_family)
    if template_type:
        if template_type == "_general":
            query = query.filter(Vulnerability.template_type.is_(None))
        else:
            query = query.filter(Vulnerability.template_type == template_type)
    if is_exception is not None:
        query = query.filter(Vulnerability.is_exception == is_exception)
    if is_overdue:
        query = query.filter(
            Vulnerability.due_date < datetime.utcnow(),
            Vulnerability.status.notin_(_LIST_CLOSED_STATUSES)
        )
    if search:
        query = query.filter(
            (Vulnerability.title.ilike(f"%{search}%")) |
            (Vulnerability.vuln_id.ilike(f"%{search}%")) |
            (Vulnerability.cve_id.ilike(f"%{search}%"))
        )
    if has_exploit is not None:
        from sqlalchemy import or_
        exploit_expr = or_(
            func.coalesce(Vulnerability.public_exploit_count, 0) > 0,
            func.coalesce(Vulnerability.exploitdb_count, 0) > 0,
        )
        query = query.filter(exploit_expr if has_exploit else ~exploit_expr)

    # High-tactics is mapping-derived (CWE→CAPEC→ATT&CK), not a SQL column.
    # Evaluate after the cheap filters, before pagination — register sizes are
    # hundreds, not tens of thousands, and select_techniques is pure/in-memory.
    if high_tactics is not None:
        from ..attack.selection import is_high_tactics
        candidates = query.order_by(*order_by).all()
        matched = [
            v for v in candidates
            if is_high_tactics(v.cwe_id, v.cvss_vector) is high_tactics
        ]
        response.headers["X-Total-Count"] = str(len(matched))
        page = matched[skip: skip + limit]
        _cx = _exploit_ctx(db, [v.id for v in page])
        return [_build_vulnerability_response(v, ctx=_cx.get(v.id)) for v in page]

    response.headers["X-Total-Count"] = str(query.with_entities(func.count(Vulnerability.id)).scalar() or 0)
    vulns = query.order_by(*order_by).offset(skip).limit(limit).all()

    _cx = _exploit_ctx(db, [v.id for v in vulns])
    return [_build_vulnerability_response(v, ctx=_cx.get(v.id)) for v in vulns]


@router.get("/vulnerabilities/domains")
def list_vulnerability_domains(
    tenant_id: Optional[int] = None,
    template_type: Optional[str] = None,
    include_closed: bool = False,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
):
    """Group the register into runtime-derived domains (the scanner's own plugin
    family). Computed server-side over the WHOLE register so the counts match
    the KPI cards — a client tally would only see the loaded page (the list caps
    at `limit`). Domains are ordered worst-severity-first so buckets holding
    criticals surface at the top even when the family is a catch-all like "Misc.".
    """
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        return {"domains": [], "total": 0}

    q = db.query(
        Vulnerability.plugin_family,
        Vulnerability.severity,
        func.count(Vulnerability.id),
    ).filter(Vulnerability.tenant_id.in_(user_tenants), exclude_adhoc(db))

    if tenant_id:
        validate_tenant_access(current_user, tenant_id, db)
        q = q.filter(Vulnerability.tenant_id == tenant_id)
    if template_type:
        if template_type == "_general":
            q = q.filter(Vulnerability.template_type.is_(None))
        else:
            q = q.filter(Vulnerability.template_type == template_type)
    if not include_closed:
        q = q.filter(Vulnerability.status.notin_(_LIST_CLOSED_STATUSES))

    q = q.group_by(Vulnerability.plugin_family, Vulnerability.severity)

    SEV_KEYS = ["critical", "high", "medium", "low", "info"]
    SEV_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}
    fam_map: dict = {}
    for family, severity, cnt in q.all():
        key = family or "Uncategorized"
        d = fam_map.setdefault(key, {s: 0 for s in SEV_KEYS})
        sev = (severity or "info").lower()
        d[sev] = d.get(sev, 0) + int(cnt)

    domains = []
    for family, d in fam_map.items():
        total = sum(d[s] for s in SEV_KEYS)
        worst = next((s for s in SEV_KEYS if d[s] > 0), "info")
        domains.append({
            "family": family,
            "total": total,
            "by_severity": d,
            "worst_severity": worst,
        })
    # worst severity first, then biggest bucket — so "Misc." (criticals) and
    # "Databases" float up and the 120-row info "Windows" pile sinks.
    domains.sort(key=lambda x: (SEV_RANK[x["worst_severity"]], x["total"]), reverse=True)
    return {"domains": domains, "total": sum(x["total"] for x in domains)}


@router.post("/vulnerabilities", response_model=VulnerabilityResponse, status_code=status.HTTP_201_CREATED)
def create_vulnerability(
    request: VulnerabilityCreate,
    tenant_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:create"))
):
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        raise HTTPException(status_code=403, detail="User not associated with any tenant")
    
    if tenant_id:
        validate_tenant_access(current_user, tenant_id, db)
    else:
        tenant_id = get_user_primary_tenant(current_user, db)
        if not tenant_id:
            tenant_id = user_tenants[0]
    
    vuln_id = request.vuln_id or generate_vuln_id(tenant_id, db)
    
    sla_days = get_sla_days(tenant_id, request.severity, db)
    due_date = request.due_date or (datetime.utcnow() + timedelta(days=sla_days))
    
    vuln = Vulnerability(
        tenant_id=tenant_id,
        report_id=request.report_id,
        vuln_id=vuln_id,
        title=request.title,
        description=request.description,
        severity=request.severity,
        cvss_score=request.cvss_score,
        cvss_vector=request.cvss_vector,
        cve_id=request.cve_id,
        cwe_id=request.cwe_id,
        affected_component=request.affected_component,
        affected_host=request.affected_host,
        affected_port=request.affected_port,
        affected_url=request.affected_url,
        evidence=request.evidence,
        reproduction_steps=request.reproduction_steps,
        recommendation=request.recommendation,
        status="open",
        discovered_at=request.discovered_at or datetime.utcnow(),
        due_date=due_date
    )
    db.add(vuln)
    db.commit()
    db.refresh(vuln)
    
    db.refresh(vuln)
    return _build_vulnerability_response(vuln)


@router.post("/vulnerabilities/bulk-upload")
async def bulk_upload_vulnerabilities(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:create"))
):
    """Bulk import vulnerabilities from CSV or Excel file."""
    tenant_id = get_user_primary_tenant(current_user, db)
    if not tenant_id:
        user_tenants = get_user_tenants(current_user, db)
        if not user_tenants:
            raise HTTPException(status_code=403, detail="User not associated with any tenant")
        tenant_id = user_tenants[0]

    filename = file.filename or ""
    contents = await file.read()

    # The shared import reader: any delimiter / encoding, the sheet that looks like a
    # findings register (an NCA workbook's Cover Page loses), header row under a title.
    from ...asset_import import mapping as import_mapping, reader as import_reader
    from ...asset_import.service import find_duplicate_vuln, link_vuln_to_asset, split_multi_cve
    try:
        table = import_reader.read_table(contents, filename, fields=import_mapping.VULN_FIELDS)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Could not parse file: {str(e)}. Ensure it matches the template format.")
    rows: list[dict] = []
    for raw_row in table["rows"]:
        row_dict = {h: (str(v).strip() if v is not None else "")
                    for h, v in zip(table["headers"], raw_row) if h}
        if any(row_dict.values()):
            rows.append(row_dict)

    if not rows:
        raise HTTPException(status_code=422, detail="The file is empty or contains no data rows.")

    VALID_SEVERITIES = {"critical", "high", "medium", "low", "info"}
    VALID_STATUSES = {
        "open", "in_progress", "remediated", "verified", "closed",
        "accepted", "false_positive", "auto_closed_decommissioned",
    }

    created = 0
    skipped = 0  # rows with no usable title (usually trailing blank spreadsheet rows)
    errors: list[str] = []

    # Case-insensitive, whitespace-tolerant column lookup so templates with
    # `Title` / `TITLE` / ` title ` headers all work. Tolerates extra template
    # columns by matching the first key whose normalized form starts with the
    # requested name.
    used: set = set()   # columns a field was read from; the rest are kept as extras

    def _lookup(row: dict, *aliases: str):
        if not row:
            return None
        norm_keys = {k: str(k).lower().strip() for k in row.keys()}
        for alias in aliases:
            target = alias.lower().strip()
            for orig_key, norm in norm_keys.items():
                if norm == target or norm.startswith(target):
                    val = row.get(orig_key)
                    if val is not None and str(val).strip():
                        used.add(orig_key)
                        return str(val).strip()
        return None

    from ....models import ITAsset
    assets = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id).all()
    linked = 0

    # Calculate base count once so each row in this batch gets a unique ID
    existing_count = db.query(Vulnerability).filter(Vulnerability.tenant_id == tenant_id).count()
    id_counter = existing_count

    for idx, row in enumerate(rows, start=2):
        used.clear()
        title = _lookup(row, "title", "vulnerability title", "name", "summary") or ""
        if not title:
            skipped += 1
            continue

        severity = (_lookup(row, "severity", "risk severity", "risk level") or "medium").lower()
        if severity not in VALID_SEVERITIES:
            errors.append(f"Row {idx}: invalid severity '{severity}' — using 'medium'")
            severity = "medium"

        vul_status = (_lookup(row, "status", "remediation status") or "open").lower().replace(" ", "_")
        if vul_status not in VALID_STATUSES:
            vul_status = "open"

        cvss_raw = _lookup(row, "cvss_score", "cve score", "cvss") or ""
        # Templates may store the score as 'CVSS:3.0 7.5' — extract the trailing
        # decimal so the value still comes through.
        import re as _re
        score_matches = _re.findall(r"\d+(?:\.\d+)?", cvss_raw)
        try:
            cvss_score = float(score_matches[-1]) if score_matches else None
        except ValueError:
            cvss_score = None

        due_date_raw = _lookup(row, "due_date", "due date") or ""
        due_date = None
        if due_date_raw:
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
                try:
                    due_date = datetime.strptime(due_date_raw, fmt)
                    break
                except ValueError:
                    continue
        if not due_date:
            sla_days = get_sla_days(tenant_id, severity, db)
            due_date = datetime.utcnow() + timedelta(days=sla_days)

        host = _lookup(row, "affected_host", "host", "hostname", "ip address", "ip", "affected_asset",
                       "affected assets", "affected_assets")
        rec = {"cve_id": _lookup(row, "cve_id", "cve number", "cve")}
        port = import_mapping.normalize_value("affected_port", _lookup(row, "affected_port", "port"))
        component = _lookup(row, "affected_asset", "affected_component", "affected technology",
                            "affected_assets", "affected assets")
        description = _lookup(row, "description", "vulnerability description")
        recommendation = _lookup(row, "remediation", "recommendation", "threat analysis")
        extra = {k: v for k, v in row.items() if k not in used and str(v).strip()}
        split_multi_cve(rec, extra)
        if find_duplicate_vuln(db, tenant_id, title, host, rec["cve_id"], port):
            skipped += 1   # already in the register (same title, host, CVE and port)
            continue

        id_counter += 1
        vuln_id_str = f"VULN-{id_counter:05d}"
        # If this ID already exists for the tenant (e.g. from a prior partial import), keep incrementing
        while db.query(Vulnerability).filter(
            Vulnerability.tenant_id == tenant_id,
            Vulnerability.vuln_id == vuln_id_str
        ).count() > 0:
            id_counter += 1
            vuln_id_str = f"VULN-{id_counter:05d}"

        try:
            with db.begin_nested():   # a row the DB rejects rolls back alone
                vuln = Vulnerability(
                    tenant_id=tenant_id,
                    vuln_id=vuln_id_str,
                    title=title[:500],
                    description=description,
                    severity=severity,
                    status=vul_status,
                    cvss_score=cvss_score,
                    cve_id=rec["cve_id"],
                    affected_host=host[:255] if host else None,
                    affected_port=port,
                    affected_component=component[:255] if component else None,
                    recommendation=recommendation,
                    template_fields={"import_extra": extra} if extra else None,
                    discovered_at=datetime.utcnow(),
                    due_date=due_date,
                )
                db.add(vuln)
                db.flush()
                linked += link_vuln_to_asset(db, vuln, assets)
            created += 1
        except Exception as e:
            errors.append(f"Row {idx}: could not be saved ({e.__class__.__name__}: {str(e)[:200]})")

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Database error while saving vulnerabilities: {str(e)}")

    return {"created": created, "skipped": skipped, "linked": linked, "errors": errors,
            "message": f"Imported {created} finding(s), {linked} linked to assets, {skipped} skipped."}


@router.get("/vulnerabilities/{vuln_id:int}", response_model=VulnerabilityResponse)
def get_vulnerability(
    vuln_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view"))
):
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        raise HTTPException(status_code=403, detail="User not associated with any tenant")
    
    vuln = db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        joinedload(Vulnerability.asset_links).joinedload(VulnerabilityAssetLink.asset),
    ).filter(
        Vulnerability.id == vuln_id,
        Vulnerability.tenant_id.in_(user_tenants)
    ).first()
    
    if not vuln:
        raise HTTPException(status_code=404, detail="Vulnerability not found")

    # READ-ONLY: viewing a finding must not change it. The lazy NVD enrich and the
    # composite_priority recompute that used to run here re-saved the score on every
    # open, so priorities drifted depending on who clicked what. Enrichment/rescoring
    # happens on the explicit POST /vulnerabilities/{id}/enrich, on ingest/sync, and
    # via `python -m grc.modules.vuln_management.enrichment.sweep`.

    # Solution count for the Analysis "Patch" tile — so a finding with a synced
    # remediation (e.g. a Nessus solution) reads "Guidance available" instead of the
    # misleading "Not found" when no vendor patch reference is stored.
    from ....models import VulnerabilitySolution
    solution_count = db.query(VulnerabilitySolution).filter(
        VulnerabilitySolution.vulnerability_id == vuln.id
    ).count()

    resp = _build_vulnerability_response(vuln, solution_count=solution_count)
    try:  # the SAME formula as the stored composite_priority, itemised for the Analysis card
        from ..enrichment.enrichment_service import composite_priority_breakdown
        resp.priority_breakdown = composite_priority_breakdown(vuln, db)
    except Exception:  # noqa: BLE001 — the page falls back to the stored score
        import logging
        logging.getLogger(__name__).exception("priority breakdown failed")
    return resp


@router.put("/vulnerabilities/{vuln_id:int}", response_model=VulnerabilityResponse)
def update_vulnerability(
    vuln_id: int,
    request: VulnerabilityUpdate,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit"))
):
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)
    
    update_data = request.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(vuln, field, value)
    
    vuln.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(vuln)

    vuln = db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        joinedload(Vulnerability.asset_links).joinedload(VulnerabilityAssetLink.asset),
    ).filter(Vulnerability.id == vuln.id).first()

    return _build_vulnerability_response(vuln)


@router.delete("/vulnerabilities/{vuln_id:int}", response_model=MessageResponse)
def delete_vulnerability(
    vuln_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:delete"))
):
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)
    
    db.delete(vuln)
    db.commit()
    
    return MessageResponse(message="Vulnerability deleted successfully")


@router.post("/vulnerabilities/{vuln_id}/assign", response_model=VulnerabilityResponse)
def assign_vulnerability(
    vuln_id: int,
    request: VulnerabilityAssign,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit"))
):
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)
    
    user = db.query(GRCUser).filter(GRCUser.id == request.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    vuln.assigned_to = request.user_id
    vuln.updated_at = datetime.utcnow()
    
    if vuln.status == "open":
        vuln.status = "in_progress"
    
    db.commit()
    db.refresh(vuln)

    vuln = db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        joinedload(Vulnerability.asset_links).joinedload(VulnerabilityAssetLink.asset),
    ).filter(Vulnerability.id == vuln.id).first()

    return _build_vulnerability_response(vuln)


class LinkAssetIn(BaseModel):
    asset_id: int


def _reload_vuln_full(db: Session, vuln_id: int) -> Vulnerability:
    return db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        joinedload(Vulnerability.asset_links).joinedload(VulnerabilityAssetLink.asset),
    ).filter(Vulnerability.id == vuln_id).first()


@router.post("/vulnerabilities/{vuln_id}/link-asset", response_model=VulnerabilityResponse)
def link_asset_to_vulnerability(
    vuln_id: int,
    request: LinkAssetIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit"))
):
    """Manually attach a finding to an IT asset. Without a linked asset the
    contextual score falls back to defaults for internet-exposure and asset
    criticality — this is the operator's control to attach the right host so
    those signals become real. Recomputes the score immediately."""
    from ....models import ITAsset
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)
    asset = db.query(ITAsset).filter(
        ITAsset.id == request.asset_id,
        ITAsset.tenant_id.in_(user_tenants),
    ).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")
    existing = db.query(VulnerabilityAssetLink).filter(
        VulnerabilityAssetLink.vulnerability_id == vuln.id,
        VulnerabilityAssetLink.asset_id == asset.id,
    ).first()
    if not existing:
        db.add(VulnerabilityAssetLink(
            vulnerability_id=vuln.id, asset_id=asset.id,
            impact_on_asset="Manually linked", link_source="manual", auto_linked=False))
        db.flush()
    try:
        from grc.modules.vuln_management.enrichment.enrichment_service import recompute_composite_priority
        recompute_composite_priority(vuln, db)
    except Exception:
        pass
    db.commit()
    return _build_vulnerability_response(_reload_vuln_full(db, vuln.id))


@router.delete("/vulnerabilities/{vuln_id}/link-asset/{asset_id}", response_model=VulnerabilityResponse)
def unlink_asset_from_vulnerability(
    vuln_id: int,
    asset_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit"))
):
    """Detach an asset from a finding (recomputes the score without it)."""
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)
    link = db.query(VulnerabilityAssetLink).filter(
        VulnerabilityAssetLink.vulnerability_id == vuln.id,
        VulnerabilityAssetLink.asset_id == asset_id,
    ).first()
    if link:
        db.delete(link)
        db.flush()
        try:
            from grc.modules.vuln_management.enrichment.enrichment_service import recompute_composite_priority
            recompute_composite_priority(vuln, db)
        except Exception:
            pass
        db.commit()
    return _build_vulnerability_response(_reload_vuln_full(db, vuln.id))


class AcceptRiskIn(BaseModel):
    """Accepting a risk is a dated decision, not a status flip."""
    justification: str = Field(min_length=1, max_length=4000)
    review_by: Optional[datetime] = Field(
        default=None,
        description="When the acceptance lapses and the finding returns to the queue.",
    )


@router.post("/vulnerabilities/{vuln_id}/accept-risk", response_model=VulnerabilityResponse)
def accept_risk(
    vuln_id: int,
    body: AcceptRiskIn,
    http_request: Request,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Accept the risk instead of fixing it — WITH an expiry.

    This exists because setting `status = 'accepted'` on its own is a trap: the
    finding leaves the queue and never comes back. Here the review date is
    written to `exception_expires_at`, which is what the expiry sweep keys off,
    so the acceptance genuinely lapses.

    An acceptance with no review date is allowed but flagged as permanent —
    the UI warns, because "accepted forever" is almost never what anyone means.
    """
    user_tenants = get_user_tenants(current_user, db)
    vuln = db.query(Vulnerability).filter(
        Vulnerability.id == vuln_id,
        Vulnerability.tenant_id.in_(user_tenants),
    ).first()
    if not vuln:
        raise HTTPException(status_code=404, detail="Vulnerability not found")

    now = datetime.utcnow()
    previous = vuln.status
    who = getattr(current_user, "display_name", None) or current_user.username

    vuln.status = "accepted"
    vuln.resolved_at = now
    vuln.resolution_notes = body.justification.strip()
    # The bit that actually makes expiry work.
    vuln.exception_status = "approved"
    vuln.exception_justification = body.justification.strip()
    vuln.exception_expires_at = body.review_by
    vuln.exception_expiry = body.review_by  # legacy column kept in sync
    vuln.exception_approved_by = current_user.id
    vuln.exception_approved_at = now
    vuln.updated_at = now

    try:
        from ....models import AuditLog
        until = body.review_by.strftime("%d %b %Y") if body.review_by else "no review date (permanent)"
        db.add(AuditLog(
            tenant_id=vuln.tenant_id,
            user_id=current_user.id,
            action="vulnerability.risk_accepted",
            resource_type="vulnerability",
            resource_id=vuln.id,
            changes={
                "detail": f"Risk accepted by {who} until {until}",
                "from": previous,
                "to": "accepted",
                "review_by": body.review_by.isoformat() if body.review_by else None,
            },
        ))
        # We wrote our own rich row — suppress the generic middleware duplicate.
        http_request.state.audit_explicit = True
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception("accept_risk audit write failed vuln_id=%s", vuln_id)

    db.commit()
    db.refresh(vuln)

    vuln = db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        joinedload(Vulnerability.asset_links).joinedload(VulnerabilityAssetLink.asset),
    ).filter(Vulnerability.id == vuln.id).first()
    return _build_vulnerability_response(vuln)


@router.post("/vulnerabilities/{vuln_id}/status", response_model=VulnerabilityResponse)
def change_vulnerability_status(
    vuln_id: int,
    request: VulnerabilityStatusChange,
    http_request: Request,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit"))
):
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)
    
    valid_statuses = ["open", "in_progress", "remediated", "verified", "closed", "resolved", "accepted", "false_positive"]
    if request.status not in valid_statuses:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {valid_statuses}")
    
    previous_status = vuln.status
    vuln.status = request.status
    vuln.updated_at = datetime.utcnow()

    # Journal the transition so the finding's History tab shows it. Without
    # this, only configurable-workflow transitions were recorded and a plain
    # status change left no trace at all.
    try:
        from ....models import AuditLog
        db.add(AuditLog(
            tenant_id=vuln.tenant_id,
            user_id=current_user.id,
            action="vulnerability.status_changed",
            resource_type="vulnerability",
            resource_id=vuln.id,
            changes={
                "detail": f"Status changed from {previous_status or 'unset'} to {request.status}",
                "from": previous_status,
                "to": request.status,
            },
        ))
        # We wrote our own rich row — suppress the generic middleware duplicate.
        http_request.state.audit_explicit = True
    except Exception:  # noqa: BLE001 — auditing must never block the change
        import logging
        logging.getLogger(__name__).exception(
            "Failed to write status-change audit row for vuln_id=%s", vuln_id
        )

    if request.resolution_notes:
        vuln.resolution_notes = request.resolution_notes
    
    if request.status in [
        "resolved", "remediated", "verified", "closed",
        "accepted", "false_positive", "auto_closed_decommissioned",
    ]:
        vuln.resolved_at = datetime.utcnow()
    if request.status in ["verified", "resolved", "closed"]:
        vuln.verified_by = current_user.id
        vuln.verified_at = datetime.utcnow()

    # Scanner write-back: translate the decision into outbox actions for the
    # finding's scanner connection (no-op for manual/report findings). The
    # push itself is best-effort after commit; unsupported/disabled actions
    # are recorded as skipped with the reason — never silently dropped.
    try:
        from ....modules.integrations.services.writeback_service import WritebackService
        WritebackService.on_status_change(
            db, vuln, previous_status, request.status, user_id=current_user.id,
        )
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Writeback enqueue failed for vuln %s (non-fatal)", vuln.id
        )

    db.commit()
    db.refresh(vuln)

    try:
        from ....modules.integrations.services.writeback_service import WritebackService
        WritebackService.try_process_now(db, vuln)
    except Exception:
        pass

    vuln = db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        joinedload(Vulnerability.asset_links).joinedload(VulnerabilityAssetLink.asset),
    ).filter(Vulnerability.id == vuln.id).first()

    return _build_vulnerability_response(vuln)


# ---------------------------------------------------------------------------
# CVE auto-fill from title
# ---------------------------------------------------------------------------
# When the operator types a title like "Log4Shell RCE" or "CVE-2021-44228
# in payment-gateway", we offer to pre-fill the CVE-ID / CVSS score /
# severity / CWE / description fields by looking up NVD directly.
#
# Two match strategies:
#   1. Explicit CVE-ID in the title (regex). Highest confidence.
#   2. Known nickname → CVE map (Log4Shell, Spring4Shell, EternalBlue, …).
# Both paths converge on the same NVD lookup so the response shape is
# uniform regardless of how the match was made.

# Famous vulnerability nicknames operators frequently type as titles. We
# keep this short and curated rather than fuzzy-matching every title —
# fuzzy matches against the full CVE catalogue produce too many false
# positives to be useful as an auto-fill default.
_VULN_NICKNAMES: dict[str, str] = {
    "log4shell": "CVE-2021-44228",
    "log4j": "CVE-2021-44228",
    "spring4shell": "CVE-2022-22965",
    "springshell": "CVE-2022-22965",
    "eternalblue": "CVE-2017-0144",
    "heartbleed": "CVE-2014-0160",
    "shellshock": "CVE-2014-6271",
    "dirtycow": "CVE-2016-5195",
    "dirty cow": "CVE-2016-5195",
    "bluekeep": "CVE-2019-0708",
    "printnightmare": "CVE-2021-34527",
    "follina": "CVE-2022-30190",
    "proxyshell": "CVE-2021-34473",
    "proxylogon": "CVE-2021-26855",
    "zerologon": "CVE-2020-1472",
    "ghostcat": "CVE-2020-1938",
    "shitrix": "CVE-2019-19781",
    "kr00k": "CVE-2019-15126",
    "ripple20": "CVE-2020-11896",
    "smbghost": "CVE-2020-0796",
    "curveball": "CVE-2020-0601",
    "moveit": "CVE-2023-34362",
    "citrix bleed": "CVE-2023-4966",
    "regresshion": "CVE-2024-6387",
    "xz backdoor": "CVE-2024-3094",
    "xz utils": "CVE-2024-3094",
}

_CVE_PATTERN = __import__("re").compile(r"CVE-\d{4}-\d{4,7}", __import__("re").IGNORECASE)


def _extract_cve_from_title(title: str) -> Optional[str]:
    """Return the first CVE-ID found in the title, uppercased. None if absent."""
    if not title:
        return None
    m = _CVE_PATTERN.search(title)
    return m.group(0).upper() if m else None


def _match_nickname(title: str) -> Optional[str]:
    """Map well-known vulnerability nicknames to their CVE-ID."""
    if not title:
        return None
    t = title.lower()
    # Longest-prefix wins so "dirty cow" beats a stray "dirty".
    for key in sorted(_VULN_NICKNAMES.keys(), key=len, reverse=True):
        if key in t:
            return _VULN_NICKNAMES[key]
    return None


def _severity_from_cvss(score: Optional[float]) -> Optional[str]:
    """Map a CVSS base score to the severity bucket the rest of the platform
    uses. Mirrors the bucketing in the natural-language summary helpers."""
    if score is None:
        return None
    try:
        s = float(score)
    except (TypeError, ValueError):
        return None
    if s >= 9.0:
        return "critical"
    if s >= 7.0:
        return "high"
    if s >= 4.0:
        return "medium"
    if s > 0.0:
        return "low"
    return "info"


def _fetch_nvd_full(cve_id: str) -> Optional[dict]:
    """Raw NVD GET for a single CVE returning the parsed JSON or None.

    Separate from the enrichment client because we need CVSS + CWE fields
    the cached `NvdResult` shape doesn't carry. Best-effort: never raises.
    """
    import os
    import requests as _requests
    headers = {"User-Agent": "complywerse-vuln-lookup/1.0"}
    api_key = (os.environ.get("NVD_API_KEY") or "").strip()
    if api_key:
        headers["apiKey"] = api_key
    try:
        response = _requests.get(
            "https://services.nvd.nist.gov/rest/json/cves/2.0",
            params={"cveId": cve_id.upper()},
            headers=headers,
            timeout=8,
        )
    except Exception:
        return None
    if response.status_code != 200:
        return None
    try:
        data = response.json()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


class CveLookupRequest(BaseModel):
    title: str
    cve_id: Optional[str] = None  # optional explicit override


class CveLookupResponse(BaseModel):
    matched: bool
    match_source: Optional[str] = None  # 'cve_in_title' | 'nickname' | 'explicit'
    cve_id: Optional[str] = None
    cvss_score: Optional[float] = None
    cvss_vector: Optional[str] = None
    severity: Optional[str] = None
    cwe_id: Optional[str] = None
    description: Optional[str] = None
    nvd_url: Optional[str] = None


@router.post("/vulnerabilities/lookup-by-title", response_model=CveLookupResponse)
def lookup_cve_by_title(
    payload: CveLookupRequest,
    current_user: GRCUser = Depends(require_auth),
):
    """Find a likely CVE for a free-text vulnerability title.

    Returns the highest-confidence match it finds (explicit CVE-ID in title
    > known nickname). When nothing matches, returns `matched=False` and
    the frontend keeps the form blank — never auto-fills speculative data.
    """
    title = (payload.title or "").strip()
    explicit = (payload.cve_id or "").strip().upper()

    if explicit and _CVE_PATTERN.match(explicit):
        cve_id = explicit
        match_source = "explicit"
    else:
        extracted = _extract_cve_from_title(title)
        if extracted:
            cve_id = extracted
            match_source = "cve_in_title"
        else:
            nickname = _match_nickname(title)
            if nickname:
                cve_id = nickname
                match_source = "nickname"
            else:
                return CveLookupResponse(matched=False)

    raw = _fetch_nvd_full(cve_id)
    if not raw:
        # We know the CVE-ID — return that much so the user can at least
        # accept the ID into the form even if NVD is unreachable.
        return CveLookupResponse(
            matched=True,
            match_source=match_source,
            cve_id=cve_id,
            nvd_url=f"https://nvd.nist.gov/vuln/detail/{cve_id}",
        )

    vulns = raw.get("vulnerabilities") or []
    if not vulns:
        return CveLookupResponse(
            matched=True,
            match_source=match_source,
            cve_id=cve_id,
            nvd_url=f"https://nvd.nist.gov/vuln/detail/{cve_id}",
        )

    cve = (vulns[0] or {}).get("cve") or {}

    # English description.
    description: Optional[str] = None
    for desc in cve.get("descriptions") or []:
        if (desc or {}).get("lang") == "en":
            description = (desc.get("value") or "").strip() or None
            if description and len(description) > 1000:
                description = description[:1000].rsplit(" ", 1)[0] + "…"
            break

    # CVSS — prefer v3.1, fall back to v3.0, then v2.0.
    cvss_score: Optional[float] = None
    cvss_vector: Optional[str] = None
    metrics = cve.get("metrics") or {}
    for key in ("cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
        entries = metrics.get(key) or []
        if not entries:
            continue
        cvss_data = (entries[0] or {}).get("cvssData") or {}
        if cvss_data.get("baseScore") is not None:
            try:
                cvss_score = float(cvss_data["baseScore"])
            except (TypeError, ValueError):
                cvss_score = None
        cvss_vector = cvss_data.get("vectorString") or cvss_vector
        if cvss_score is not None:
            break

    # CWE — first weakness entry, English.
    cwe_id: Optional[str] = None
    for w in cve.get("weaknesses") or []:
        for d in (w or {}).get("description") or []:
            if (d or {}).get("lang") == "en":
                val = (d.get("value") or "").strip()
                if val and val.upper().startswith("CWE-"):
                    cwe_id = val.upper()
                    break
        if cwe_id:
            break

    return CveLookupResponse(
        matched=True,
        match_source=match_source,
        cve_id=cve_id,
        cvss_score=cvss_score,
        cvss_vector=cvss_vector,
        severity=_severity_from_cvss(cvss_score),
        cwe_id=cwe_id,
        description=description,
        nvd_url=f"https://nvd.nist.gov/vuln/detail/{cve_id}",
    )


# ---------------------------------------------------------------------------
# Vulnerability dependency chains
# ---------------------------------------------------------------------------
# A "dependent" vuln requires its "prerequisite" to be exploitable in
# practice (e.g. a local privilege-escalation flaw needs an RCE foothold
# first). Storing the chain lets a triager push the right one to the top
# of the queue and gives auditors a structured "kill-chain" view.
#
# We deliberately do NOT auto-modify composite_priority based on chain
# state — that would surprise users whose SLAs/dashboards are calibrated
# to the current numbers. The chain is informational + visualised; humans
# choose how to act on it.


class VulnDependencyCreate(BaseModel):
    prerequisite_vuln_id: int
    notes: Optional[str] = None
    chain_stage: Optional[str] = None  # initial_access / execution / priv_esc / lateral / exfil


class VulnDependencyResponse(BaseModel):
    id: int
    dependent_vuln_id: int
    prerequisite_vuln_id: int
    notes: Optional[str] = None
    chain_stage: Optional[str] = None
    # Denormalised prereq summary so the UI doesn't need a second fetch.
    prerequisite_title: Optional[str] = None
    prerequisite_vuln_code: Optional[str] = None
    prerequisite_severity: Optional[str] = None
    prerequisite_status: Optional[str] = None
    prerequisite_cve_id: Optional[str] = None
    prerequisite_kev_flag: Optional[bool] = None
    prerequisite_composite_priority: Optional[float] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


def _serialize_dependency(dep: VulnerabilityDependency, prereq: Optional[Vulnerability]) -> dict:
    """Build the response shape with prereq fields flattened in."""
    return {
        "id": dep.id,
        "dependent_vuln_id": dep.dependent_vuln_id,
        "prerequisite_vuln_id": dep.prerequisite_vuln_id,
        "notes": dep.notes,
        "chain_stage": dep.chain_stage,
        "prerequisite_title": prereq.title if prereq else None,
        "prerequisite_vuln_code": prereq.vuln_id if prereq else None,
        "prerequisite_severity": prereq.severity if prereq else None,
        "prerequisite_status": prereq.status if prereq else None,
        "prerequisite_cve_id": prereq.cve_id if prereq else None,
        "prerequisite_kev_flag": bool(prereq.kev_flag) if prereq and prereq.kev_flag is not None else None,
        "prerequisite_composite_priority": prereq.composite_priority if prereq else None,
        "created_at": dep.created_at,
    }


@router.get("/vulnerabilities/{vuln_id}/dependencies")
def list_vulnerability_dependencies(
    vuln_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """List the chain: vulns this one *depends on* (prerequisites) and
    vulns that *depend on* this one (dependents). Bidirectional view in
    one round-trip so the UI renders the whole graph for this row.
    """
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)

    # Prerequisites this vuln depends on.
    prereq_rows = (
        db.query(VulnerabilityDependency)
        .options(joinedload(VulnerabilityDependency.prerequisite_vuln))
        .filter(VulnerabilityDependency.dependent_vuln_id == vuln.id)
        .all()
    )
    prerequisites = [
        _serialize_dependency(d, d.prerequisite_vuln) for d in prereq_rows
    ]

    # Other vulns that depend on this one.
    dep_rows = (
        db.query(VulnerabilityDependency)
        .options(joinedload(VulnerabilityDependency.dependent_vuln))
        .filter(VulnerabilityDependency.prerequisite_vuln_id == vuln.id)
        .all()
    )
    dependents = []
    for d in dep_rows:
        dv = d.dependent_vuln
        dependents.append({
            "id": d.id,
            "dependent_vuln_id": d.dependent_vuln_id,
            "prerequisite_vuln_id": d.prerequisite_vuln_id,
            "notes": d.notes,
            "chain_stage": d.chain_stage,
            "dependent_title": dv.title if dv else None,
            "dependent_vuln_code": dv.vuln_id if dv else None,
            "dependent_severity": dv.severity if dv else None,
            "dependent_status": dv.status if dv else None,
            "dependent_cve_id": dv.cve_id if dv else None,
            "dependent_kev_flag": bool(dv.kev_flag) if dv and dv.kev_flag is not None else None,
            "dependent_composite_priority": dv.composite_priority if dv else None,
            "created_at": d.created_at,
        })

    # Chain warning summary — surfaces in the UI as a coloured banner.
    # If any unresolved prereq is KEV-listed or has composite > 9, the
    # operator should treat THIS vuln with extra urgency.
    open_high_prereqs = [
        p for p in prerequisites
        if (p.get("prerequisite_status") or "").lower() not in (
            "resolved", "remediated", "verified", "closed", "false_positive",
        )
        and (
            bool(p.get("prerequisite_kev_flag"))
            or (isinstance(p.get("prerequisite_composite_priority"), (int, float))
                and (p["prerequisite_composite_priority"] or 0) >= 9.0)
        )
    ]
    chain_warning = None
    if open_high_prereqs:
        chain_warning = (
            f"{len(open_high_prereqs)} unresolved prerequisite"
            f"{'s' if len(open_high_prereqs) != 1 else ''} with high real-world "
            f"urgency. Closing those raises the effective exploitability of this vuln."
        )

    return {
        "prerequisites": prerequisites,
        "dependents": dependents,
        "chain_warning": chain_warning,
    }


@router.post("/vulnerabilities/{vuln_id}/dependencies", response_model=VulnDependencyResponse)
def add_vulnerability_dependency(
    vuln_id: int,
    payload: VulnDependencyCreate,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Declare that `vuln_id` depends on `prerequisite_vuln_id`."""
    user_tenants = get_user_tenants(current_user, db)
    dependent = get_vuln_or_404(vuln_id, user_tenants, db)

    if payload.prerequisite_vuln_id == vuln_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A vulnerability cannot depend on itself.",
        )

    prerequisite = get_vuln_or_404(payload.prerequisite_vuln_id, user_tenants, db)
    if prerequisite.tenant_id != dependent.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot link vulnerabilities across tenants.",
        )

    # Reject simple cycles (A→B→A). Deeper cycles still possible — surfaced
    # in the UI but not blocked, since real chains can legitimately loop
    # (e.g. mutually reinforcing exploits).
    inverse = (
        db.query(VulnerabilityDependency)
        .filter(
            VulnerabilityDependency.dependent_vuln_id == prerequisite.id,
            VulnerabilityDependency.prerequisite_vuln_id == dependent.id,
        )
        .first()
    )
    if inverse:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Would create a direct cycle — '{prerequisite.title}' already "
                f"depends on '{dependent.title}'."
            ),
        )

    existing = (
        db.query(VulnerabilityDependency)
        .filter(
            VulnerabilityDependency.dependent_vuln_id == dependent.id,
            VulnerabilityDependency.prerequisite_vuln_id == prerequisite.id,
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Dependency already exists.",
        )

    dep = VulnerabilityDependency(
        tenant_id=dependent.tenant_id,
        dependent_vuln_id=dependent.id,
        prerequisite_vuln_id=prerequisite.id,
        notes=payload.notes,
        chain_stage=payload.chain_stage,
        created_by=current_user.id,
    )
    db.add(dep)
    db.commit()
    db.refresh(dep)
    return VulnDependencyResponse(**_serialize_dependency(dep, prerequisite))


@router.delete("/vulnerabilities/{vuln_id}/dependencies/{dependency_id}")
def remove_vulnerability_dependency(
    vuln_id: int,
    dependency_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Remove a single dependency edge."""
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)

    dep = (
        db.query(VulnerabilityDependency)
        .filter(
            VulnerabilityDependency.id == dependency_id,
            VulnerabilityDependency.dependent_vuln_id == vuln.id,
        )
        .first()
    )
    if not dep:
        raise HTTPException(status_code=404, detail="Dependency not found.")
    db.delete(dep)
    db.commit()
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Threat-intelligence enrichment
# ---------------------------------------------------------------------------
# Pulls EPSS exploit-probability, CISA KEV flag, and NVD canonical metadata
# from free public APIs, writes them to the vuln row, and recomputes
# composite_priority. Synchronous and best-effort — every external call has
# its own try/except inside the service, so this endpoint never 5xx's because
# a third-party service is slow or down.


@router.post("/vulnerabilities/{vuln_id}/enrich", response_model=VulnerabilityResponse)
def enrich_vulnerability_endpoint(
    vuln_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Run NVD + EPSS + CISA KEV enrichment for one vuln. Returns the
    updated record. Idempotent — calling repeatedly just refreshes the
    enrichment fields (EPSS especially changes daily)."""
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)

    # Lazy import keeps the optional `requests` + redis deps out of this
    # module's import path for callers that never hit the enrich endpoint.
    from ..enrichment import enrich_vulnerability

    try:
        enrich_vulnerability(vuln, db)
    except Exception:
        # The service is designed never to raise; this catch is paranoia.
        # Don't fail the request — return whatever state the row is in.
        import logging
        logging.getLogger(__name__).exception(
            "Unexpected exception during enrichment for vuln %s", vuln.id
        )

    db.refresh(vuln)
    vuln = db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        joinedload(Vulnerability.asset_links).joinedload(VulnerabilityAssetLink.asset),
    ).filter(Vulnerability.id == vuln.id).first()
    return _build_vulnerability_response(vuln)


@router.post("/vulnerabilities/enrich-all")
def bulk_enrich_endpoint(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Queue a bulk-enrichment Celery job for the caller's tenant. Returns
    immediately — actual work runs in the worker. Use this to backfill
    EPSS/KEV/NVD on rows that pre-date the enrichment feature."""
    tenant_id = get_user_primary_tenant(current_user, db)
    # Resolve slug for TenantTask. Lazy import keeps Celery deps out of the
    # request path until someone actually clicks the button.
    from ....db import MasterSession
    from ....models import Tenant as _Tenant

    master = MasterSession()
    try:
        row = master.query(_Tenant.slug).filter(_Tenant.id == tenant_id).first()
    finally:
        master.close()

    if not row or not row[0]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not resolve tenant slug for bulk enrichment.",
        )

    try:
        from ...tasks.vulnerabilities import bulk_enrich_open_vulns
        result = bulk_enrich_open_vulns.delay(tenant_slug=row[0], only_with_cve=True)
        return {"queued": True, "task_id": result.id}
    except Exception as exc:
        # Broker down — give the user a clear message instead of a 500.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Could not queue bulk enrichment: {exc}",
        )


# ---------------------------------------------------------------------------
# Phase 6 — Vendor patch intelligence (MSRC first)
# ---------------------------------------------------------------------------
# Asks the responsible PSIRT (currently only MSRC; Red Hat / Cisco land in
# future PRs) for the KB articles / vendor advisory IDs / remediation text
# that fix this vuln. Synchronous and best-effort — same failure semantics as
# /enrich.


@router.post("/vulnerabilities/{vuln_id}/sync-patch-info", response_model=VulnerabilityResponse)
def sync_patch_info_endpoint(
    vuln_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Ask the vendor PSIRT (MSRC for now) for patch metadata. Returns the
    updated record so the UI doesn't need a follow-up GET. Idempotent — a
    re-sync replaces this vuln's MSRC entries with the fresh data while
    preserving entries from other PSIRTs."""
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)

    # Lazy import — keeps `requests` + redis off the import path for callers
    # that never click the Sync button.
    from ..patch_intel import sync_patch_intel

    try:
        sync_patch_intel(vuln, db)
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Unexpected exception during patch-intel sync for vuln %s", vuln.id
        )

    db.refresh(vuln)
    vuln = db.query(Vulnerability).options(
        joinedload(Vulnerability.assignee),
        joinedload(Vulnerability.verifier),
        joinedload(Vulnerability.asset_links).joinedload(VulnerabilityAssetLink.asset),
    ).filter(Vulnerability.id == vuln.id).first()
    return _build_vulnerability_response(vuln)


@router.post("/vulnerabilities/sync-patch-info-all")
def bulk_sync_patch_info_endpoint(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Queue a tenant-wide patch-intel sync via Celery. Returns immediately;
    the worker walks every open CVE-bearing vuln and asks MSRC for each.
    Non-Microsoft CVEs are cached as negative hits so subsequent runs skip
    them quickly."""
    tenant_id = get_user_primary_tenant(current_user, db)
    from ....db import MasterSession
    from ....models import Tenant as _Tenant

    master = MasterSession()
    try:
        row = master.query(_Tenant.slug).filter(_Tenant.id == tenant_id).first()
    finally:
        master.close()

    if not row or not row[0]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not resolve tenant slug for bulk patch-intel sync.",
        )

    try:
        from ...tasks.patch_intel import bulk_sync_msrc
        result = bulk_sync_msrc.delay(tenant_slug=row[0])
        return {"queued": True, "task_id": result.id}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Could not queue bulk patch-intel sync: {exc}",
        )


# ---------------------------------------------------------------------------
# Phase 8 — Exception Workflow
# ---------------------------------------------------------------------------
# Formal request → approve|deny → revoke|expire state machine. Separation of
# duties enforced server-side: the user who requested an exception cannot
# also approve or deny it. The legacy `is_exception`/`exception_reason`/
# `exception_approved_by`/`exception_expiry` columns are kept in sync so
# existing dashboards and reports keep working.

from ....schemas import (  # noqa: E402  (intentional inline import for grouping)
    ExceptionRequestBody,
    ExceptionApproveBody,
    ExceptionDenyBody,
    ExceptionRevokeBody,
)


def _exception_fsm_response(vuln, summary: dict) -> dict:
    """Combine the FSM summary with the canonical VulnerabilityResponse so
    the UI can refresh either the panel or the whole row from one call."""
    return {
        "vulnerability": _build_vulnerability_response(vuln).model_dump(),
        "exception": summary,
    }


def _exception_ticket_open(db, vuln, user, body) -> None:
    """A risk-acceptance request must reach an approver: open a Help Desk service request
    (Security dept) that points to the finding's Exception tab. Non-fatal."""
    import logging
    try:
        from ...helpdesk_native import tickets as hd_tickets
        from ....models import HDDepartment
        deps = db.query(HDDepartment).filter(HDDepartment.tenant_id == vuln.tenant_id,
                                             HDDepartment.enabled.is_(True)).all()
        dep = next((d for d in deps if any(k in (d.name or "").lower() for k in ("security", "infosec", "cyber"))), None)
        who = getattr(user, "display_name", None) or getattr(user, "username", None) or "a user"
        nl2 = chr(10)
        ctrls = nl2.join(f"- {c}" for c in (body.compensating_controls or [])) or "- none stated"
        exp = body.expires_at.date() if body.expires_at else "not set"
        desc = nl2.join([
            f"{who} requests a risk exception for VULN-{vuln.id} ({vuln.cve_id or vuln.title}).",
            "",
            "**Justification**",
            body.justification or "",
            "",
            "**Compensating controls**",
            ctrls,
            "",
            f"**Expires**: {exp}",
            "",
            f"Approve or deny on the finding's Exception tab: /vulnerabilities/{vuln.id} "
            "(separation of duties: the requester cannot approve). This ticket closes with the decision.",
        ])
        payload = {"subject": f"Risk exception approval: {(vuln.title or vuln.cve_id or 'finding')}"[:255],
                   "description": desc, "process": "service_request"}
        if dep:
            payload["department_id"] = dep.id
        res = hd_tickets.create_ticket(db, vuln.tenant_id, payload, raised_by=getattr(user, "email", None))
        name = str(res.get("name") or res.get("id") or "")
        if name:
            vuln.exception_metadata = {**(vuln.exception_metadata or {}), "hd_ticket": name}
            db.commit()
    except Exception:  # noqa: BLE001 — the exception request itself already succeeded
        db.rollback()
        logging.getLogger(__name__).exception("exception approval ticket not created for vuln %s", vuln.id)


def _exception_ticket_close(db, vuln, user, decision: str) -> None:
    """Resolve the approval ticket with the decision (approved / denied). Non-fatal."""
    import logging
    name = (vuln.exception_metadata or {}).get("hd_ticket") if isinstance(vuln.exception_metadata, dict) else None
    if not name:
        return
    try:
        from ...helpdesk_native import tickets as hd_tickets
        hd_tickets.set_status(db, vuln.tenant_id, name, "Resolved", actor_email=getattr(user, "email", None))
        logging.getLogger(__name__).info("exception ticket %s resolved: %s", name, decision)
    except Exception:  # noqa: BLE001
        db.rollback()
        logging.getLogger(__name__).exception("exception approval ticket %s not resolved", name)


@router.post("/vulnerabilities/{vuln_id}/exception/request")
def request_vuln_exception(
    vuln_id: int,
    body: ExceptionRequestBody,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Open an exception request for a vulnerability. Justification mandatory."""
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)

    from ....services.vuln_exception import (
        ExceptionWorkflowError,
        request_exception,
    )

    try:
        summary = request_exception(
            vuln=vuln,
            actor_id=current_user.id,
            justification=body.justification,
            compensating_controls=body.compensating_controls,
            expires_at=body.expires_at,
        )
    except ExceptionWorkflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc),
        ) from exc

    db.commit()
    _exception_ticket_open(db, vuln, current_user, body)
    db.refresh(vuln)
    return _exception_fsm_response(vuln, summary)


@router.post("/vulnerabilities/{vuln_id}/exception/approve")
def approve_vuln_exception(
    vuln_id: int,
    body: ExceptionApproveBody,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    # Approval is a stronger action than edit, but until a dedicated
    # `approve_exception` permission is rolled out per-tenant we gate it
    # behind edit. The FSM still enforces separation of duties (the
    # requester cannot also approve), which is the auditor-relevant control.
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Approve a `requested` exception. Separation-of-duties enforced."""
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)

    from ....services.vuln_exception import (
        ExceptionWorkflowError,
        approve_exception,
    )

    try:
        summary = approve_exception(
            vuln=vuln,
            actor_id=current_user.id,
            comment=body.comment,
            expires_at=body.expires_at,
        )
    except ExceptionWorkflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc),
        ) from exc

    db.commit()
    _exception_ticket_close(db, vuln, current_user, "approved")
    db.refresh(vuln)
    return _exception_fsm_response(vuln, summary)


@router.post("/vulnerabilities/{vuln_id}/exception/deny")
def deny_vuln_exception(
    vuln_id: int,
    body: ExceptionDenyBody,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Deny a `requested` exception. Reason mandatory; separation-of-duties enforced."""
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)

    from ....services.vuln_exception import (
        ExceptionWorkflowError,
        deny_exception,
    )

    try:
        summary = deny_exception(
            vuln=vuln,
            actor_id=current_user.id,
            denial_reason=body.denial_reason,
        )
    except ExceptionWorkflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc),
        ) from exc

    db.commit()
    _exception_ticket_close(db, vuln, current_user, "denied")
    db.refresh(vuln)
    return _exception_fsm_response(vuln, summary)


class BulkExceptionRequestBody(BaseModel):
    vulnerability_ids: List[int]
    justification: str
    compensating_controls: Optional[List[str]] = None
    expires_at: Optional[datetime] = None


@router.post("/vulnerabilities/exception/bulk-request")
def bulk_request_vuln_exception(
    body: BulkExceptionRequestBody,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Open exception requests on a batch of vulns at once. Each row gets
    its own state-machine entry (per-vuln history preserved); a single
    justification + expiry applies to all. Rows that aren't in a
    transitionable state are skipped with a per-row error message.

    Returns a summary `{requested: int, skipped: int, errors: [{id, msg}]}`."""
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No tenant access.")
    if not body.vulnerability_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="vulnerability_ids must contain at least one id.",
        )
    if not (body.justification or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Justification is required.",
        )

    from ....services.vuln_exception import (
        ExceptionWorkflowError,
        request_exception,
    )

    rows = (
        db.query(Vulnerability)
        .filter(Vulnerability.id.in_(body.vulnerability_ids))
        .filter(Vulnerability.tenant_id.in_(user_tenants))
        .all()
    )
    found = {v.id for v in rows}
    requested = 0
    skipped = 0
    errors: List[dict] = []

    for vid in body.vulnerability_ids:
        if vid not in found:
            errors.append({"id": vid, "msg": "not_found_or_no_access"})
            skipped += 1
            continue
    for vuln in rows:
        try:
            request_exception(
                vuln=vuln,
                actor_id=current_user.id,
                justification=body.justification,
                compensating_controls=body.compensating_controls,
                expires_at=body.expires_at,
            )
            requested += 1
        except ExceptionWorkflowError as exc:
            errors.append({"id": vuln.id, "msg": str(exc)})
            skipped += 1

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Commit failed.")

    return {"requested": requested, "skipped": skipped, "errors": errors}


@router.get("/vulnerabilities/exception-queue")
def list_exception_queue(
    state: Optional[str] = Query(None, description="Filter by exception_status; defaults to all non-none states."),
    skip: int = 0,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Queue view across the tenant — vulns currently in any exception
    state. Used by the Exceptions queue page so reviewers don't have to
    open each vuln to see what's pending."""
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        return {"total": 0, "rows": []}

    query = (
        db.query(Vulnerability)
        .filter(Vulnerability.tenant_id.in_(user_tenants))
        .filter(Vulnerability.exception_status.isnot(None))
        .filter(Vulnerability.exception_status != "none")
    )
    if state:
        query = query.filter(Vulnerability.exception_status == state)

    total = query.count()
    rows = (
        query.order_by(Vulnerability.exception_requested_at.desc().nulls_last())
        .offset(skip).limit(limit).all()
    )

    return {
        "total": total,
        "rows": [
            {
                "id": v.id,
                "vuln_id": v.vuln_id,
                "title": v.title,
                "severity": v.severity,
                "cve_id": v.cve_id,
                "exception_status": v.exception_status,
                "exception_requested_by_id": v.exception_requested_by_id,
                "exception_requested_at": v.exception_requested_at.isoformat() if v.exception_requested_at else None,
                "exception_approved_at": v.exception_approved_at.isoformat() if v.exception_approved_at else None,
                "exception_expires_at": v.exception_expires_at.isoformat() if v.exception_expires_at else None,
                "exception_justification": (v.exception_justification or "")[:300] if v.exception_justification else None,
                "composite_priority": v.composite_priority,
            }
            for v in rows
        ],
    }


@router.post("/vulnerabilities/{vuln_id}/exception/revoke")
def revoke_vuln_exception(
    vuln_id: int,
    body: ExceptionRevokeBody,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    """Revoke an `approved` exception. Used when a compensating control fails
    or new threat intel makes the exception untenable."""
    user_tenants = get_user_tenants(current_user, db)
    vuln = get_vuln_or_404(vuln_id, user_tenants, db)

    from ....services.vuln_exception import (
        ExceptionWorkflowError,
        revoke_exception,
    )

    try:
        summary = revoke_exception(
            vuln=vuln,
            actor_id=current_user.id,
            reason=body.reason,
        )
    except ExceptionWorkflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc),
        ) from exc

    db.commit()
    db.refresh(vuln)
    return _exception_fsm_response(vuln, summary)
