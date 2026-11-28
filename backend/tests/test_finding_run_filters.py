"""The findings facets that name a run: `first_scan` / `last_scan` (a scan job), `report` (an uploaded report)
and `reach` (a reachability bucket), plus the owner facets `assignee`, `mitigated`, `epss_band`.

A scan run keeps the findings on ITS asset first detected / last seen inside ITS window; another tenant's
scan job or report reads as missing (404, never an unfiltered list); an unknown reach bucket is a 400; the
reach buckets partition a scope's findings exactly as choke_points.coverage counts them.
"""
from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    CtemScope, GRCDepartment, GRCUser, GRCVulnerabilityDepartmentAssignment, GRCVulnWorkflowHistory, ITAsset, PentestScanJob,
    ReachabilitySnapshot, Vulnerability, VulnerabilityAssetLink, VulnerabilityMitigation, VulnerabilityReport,
)
from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES
from grc.modules.vuln_management.finding_basis import group_counts, match_findings
from grc.modules.vuln_management.routers.vulnerabilities import FindingFacets
from grc.services.choke_points import coverage, reach_bucket_ids

NOW = datetime(2026, 11, 29, 12, 0)
D = lambda day, hour=0: datetime(2026, 11, day, hour)  # noqa: E731


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability, VulnerabilityAssetLink, GRCDepartment, GRCVulnerabilityDepartmentAssignment,
              CtemScope, PentestScanJob, ReachabilitySnapshot, VulnerabilityMitigation, VulnerabilityReport, GRCUser,
              GRCVulnWorkflowHistory):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        ITAsset(id=1, tenant_id=1, name="web", host_name="web", asset_type="server", status="active"),
        ITAsset(id=2, tenant_id=1, name="db", host_name="db", asset_type="server", status="active"),
        VulnerabilityReport(id=3, tenant_id=1, name="mine", report_type="vulnerability_scan"),
        VulnerabilityReport(id=4, tenant_id=2, name="another tenant", report_type="vulnerability_scan"),
        # run 7 on asset 1: 10:00 - 11:00 on the 20th. run 8 on asset 1: the 25th. run 9: another tenant.
        PentestScanJob(id=7, tenant_id=1, asset_id=1, status="done", started_at=D(20, 10), finished_at=D(20, 11)),
        PentestScanJob(id=8, tenant_id=1, asset_id=1, status="done", started_at=D(25, 10), finished_at=D(25, 11)),
        PentestScanJob(id=6, tenant_id=1, asset_id=1, status="cancelled", started_at=D(1, 0)),   # never finished
        PentestScanJob(id=9, tenant_id=2, asset_id=1, status="done", started_at=D(20, 10), finished_at=D(20, 11)),
        # 10: first AND last seen by run 7.   11: first seen by run 7, seen again (last) by run 8.
        # 12: first and last seen by run 8.    20: same time as run 7 but on asset 2 -> not that run's finding.
        Vulnerability(id=10, tenant_id=1, vuln_id="V-10", title="a", severity="high", status="open", cve_id="CVE-2026-0010",
                      first_detected=D(20, 10), last_seen=D(20, 10), report_id=3, epss_score=0.6, assigned_to=5),
        Vulnerability(id=11, tenant_id=1, vuln_id="V-11", title="b", severity="info", status="open",
                      first_detected=D(20, 10), last_seen=D(25, 10), epss_score=0.0),
        Vulnerability(id=12, tenant_id=1, vuln_id="V-12", title="c", severity="low", status="open", cwe_id="CWE-79",
                      first_detected=D(25, 10), last_seen=D(25, 10)),
        Vulnerability(id=20, tenant_id=1, vuln_id="V-20", title="d", severity="high", status="open",
                      first_detected=D(20, 10), last_seen=D(20, 10)),
        VulnerabilityMitigation(vulnerability_id=12, tenant_id=1, action_title="patch"),
        CtemScope(id=5, tenant_id=1, name="web only", membership_rule={"asset_ids": [1]}),
        CtemScope(id=6, tenant_id=1, name="web and db", membership_rule={"asset_ids": [1, 2]}),
        CtemScope(id=7, tenant_id=2, name="another tenant", membership_rule={"asset_ids": [1]}),
        GRCVulnWorkflowHistory(vulnerability_id=11, to_state_id=1, performed_by=1, performed_at=D(22)),
        GRCVulnWorkflowHistory(vulnerability_id=11, to_state_id=2, performed_by=1, performed_at=D(23)),
        GRCVulnWorkflowHistory(vulnerability_id=20, to_state_id=1, performed_by=1, performed_at=D(10)),
        # reachability: 10 has a viable chain, 11 a chain nothing can be derived from, 12 a severed one, 20 none
        ReachabilitySnapshot(tenant_id=1, vulnerability_id=10, asset_id=1, verdict="likely", content_hash="h", assessed_at=D(26)),
        ReachabilitySnapshot(tenant_id=1, vulnerability_id=11, asset_id=1, verdict="unlikely", content_hash="h", assessed_at=D(26)),
        ReachabilitySnapshot(tenant_id=1, vulnerability_id=12, asset_id=1, verdict="unlikely", content_hash="h", assessed_at=D(26)),
    ])
    s.add_all([VulnerabilityAssetLink(vulnerability_id=v, asset_id=a) for v, a in ((10, 1), (11, 1), (12, 1), (20, 2))])
    s.commit()
    yield s
    s.close()


def _facets(**kw):
    f = FindingFacets.__new__(FindingFacets)   # the constructor's defaults are FastAPI Query objects
    f.distinct, f.department_id, f.state, f.match = False, None, "all", {}
    f.scope = f.ids = f.first_scan = f.last_scan = f.reach = f.report = None
    for k, v in kw.items():
        setattr(f, k, v)
    return f


def _ids(db, tenants=(1,), **kw):
    basis, match = _facets(**kw).load(db, list(tenants))
    return sorted(r["id"] for r in match_findings(basis, NOW, RESOLVED_STATUSES, **match))


def test_first_scan_keeps_what_the_run_detected_first_on_its_asset(db):
    assert _ids(db, first_scan=7) == [10, 11]      # not 20: same hour, another asset
    assert _ids(db, first_scan=8) == [12]
    assert _ids(db, first_scan=6) == []            # a cancelled run with no end time claims nothing


def test_last_scan_follows_the_newest_run_that_saw_the_finding(db):
    assert _ids(db, last_scan=7) == [10]           # 11 was seen again by run 8
    assert _ids(db, last_scan=8) == [11, 12]
    assert _ids(db, first_scan=7, last_scan=8) == [11]   # both filters must hold


@pytest.mark.parametrize("kw", [{"first_scan": 999}, {"last_scan": 9}, {"report": 4}, {"report": 999}])
def test_missing_or_foreign_run_is_404(db, kw):
    with pytest.raises(HTTPException) as e:
        _facets(**kw).load(db, [1])
    assert e.value.status_code == 404


def test_report_keeps_the_findings_imported_from_it(db):
    assert _ids(db, report=3) == [10]


def test_reach_buckets_partition_the_scope_and_match_coverage(db):
    scope_ids = [10, 11, 12]
    b = reach_bucket_ids(db, 1, scope_ids)
    assert {k: sorted(v) for k, v in b.items()} == {
        "reachable": [10], "undeterminable": [11], "severed": [12], "not_calculated": []}
    cov = coverage(db, 1, vulnerability_ids=scope_ids)
    assert (cov["findings_ranked"], cov["findings_undeterminable"], cov["findings_severed"], cov["findings_chainless"]) \
        == (1, 1, 1, 0)
    assert _ids(db, scope=5, reach="reachable") == [10]
    assert _ids(db, scope=5, reach="undeterminable,severed") == [11, 12]
    assert _ids(db, reach="not_calculated") == [20]          # tenant-wide: the finding with no stored chain


def test_unknown_reach_bucket_is_400(db):
    with pytest.raises(HTTPException) as e:
        _facets(reach="reachable,anything").load(db, [1])
    assert e.value.status_code == 400


def test_owner_facets(db):
    basis, _ = _facets().load(db, [1])
    got = lambda **kw: sorted(r["id"] for r in match_findings(basis, NOW, RESOLVED_STATUSES, state="all", **kw))  # noqa: E731
    assert got(assignee="5") == [10] and got(assignee="none") == [11, 12, 20]
    assert got(mitigated=True) == [12] and got(mitigated=False) == [10, 11, 20]
    assert got(epss_band="very_high") == [10] and got(epss_band="negligible") == [11] and got(epss_band="unscored") == [12, 20]
    rows = match_findings(basis, NOW, RESOLVED_STATUSES, state="all")
    assert [(g["key"], g["count"]) for g in group_counts(rows, basis, "epss_band", NOW)] == [
        ("very_high", 1), ("negligible", 1), ("unscored", 2)]
    assert {g["key"]: g["count"] for g in group_counts(rows, basis, "assignee", NOW)} == {"5": 1, "none": 3}


def test_several_scopes_are_a_union_and_a_foreign_one_is_404(db):
    assert _ids(db, scope="5") == [10, 11, 12] and _ids(db, scope=5) == [10, 11, 12]
    assert _ids(db, scope="5,6") == [10, 11, 12, 20]      # 10-12 sit in both scopes: counted once
    with pytest.raises(HTTPException) as e:
        _facets(scope="5,7").load(db, [1])
    assert e.value.status_code == 404


def test_changed_keeps_findings_with_a_status_change_in_the_window(db):
    assert _ids(db, changed=(D(20), D(25))) == [11]       # two events, one finding
    assert _ids(db, changed=(None, D(25))) == [11, 20]
    assert _ids(db, changed=(D(26), None)) == []


def test_enriched_is_the_threat_intel_coverage_rule(db):
    basis, _ = _facets().load(db, [1])
    got = lambda v: sorted(r["id"] for r in match_findings(basis, NOW, RESOLVED_STATUSES, state="all", enriched=v))  # noqa: E731
    assert got(True) == [10, 11] and got(False) == [12, 20]   # an EPSS score (even 0.0) is a landed signal
