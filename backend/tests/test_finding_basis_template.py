"""Findings are findings only: a row with `template_type` set (a bridged advisory CVE, an NCA-template row)
is an ADVISORY and must never be counted or listed as a finding.

Owner defect, 28 Nov 2026: a click on a severity number of the Vulnerabilities dashboard listed advisories.
Locks the three places that define the finding basis:
  finding_basis.load_basis          (Performance tiles, every `findings` drill-down, global search / Explore)
  dedup_count.distinct_vuln_counts  (the shared headline count)
  routers.dashboard.exclude_adhoc   (the vulnerability dashboard queries)
"""
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (GRCDepartment, GRCUser, GRCVulnerabilityDepartmentAssignment, ITAsset, Vulnerability,
                        VulnerabilityAssetLink, VulnerabilityMitigation)
from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES, distinct_vuln_counts
from grc.modules.vuln_management.finding_basis import load_basis, match_findings

NOW = datetime(2026, 11, 28, 12, 0)


def _db():
    engine = create_engine("sqlite://")
    # the basis also reads mitigation tasks and their assignees (agent A2's assignee / mitigation filters)
    for model in (ITAsset, Vulnerability, VulnerabilityAssetLink, GRCDepartment, GRCVulnerabilityDepartmentAssignment,
                  VulnerabilityMitigation, GRCUser):
        model.__table__.create(engine)
    return sessionmaker(bind=engine)()


def _vuln(i, sev, template=None, **kw):
    return Vulnerability(id=i, tenant_id=1, vuln_id=f"V-{i}", title=f"row {i}", severity=sev, status="open",
                         template_type=template, discovered_at=NOW, **kw)


def _seed(db):
    db.add(ITAsset(id=10, tenant_id=1, name="web-01", asset_type="server"))
    db.add_all([
        _vuln(1, "critical"), _vuln(2, "high"), _vuln(3, "medium"),                       # three real findings
        _vuln(4, "critical", "Advisory", cve_id="CVE-2026-0004"),                          # bridged advisory CVEs: no asset
        _vuln(5, "critical", "Advisory", cve_id="CVE-2026-0005"),
        _vuln(6, "high", "NCA"),                                                           # an NCA-template row
    ])
    db.add_all([VulnerabilityAssetLink(vulnerability_id=1, asset_id=10), VulnerabilityAssetLink(vulnerability_id=2, asset_id=10)])
    db.commit()


def test_advisory_and_template_rows_are_not_in_the_finding_basis():
    db = _db()
    _seed(db)
    basis = load_basis(db, [1])
    ids = {v["id"] for v in match_findings(basis, NOW, RESOLVED_STATUSES)}
    assert ids == {1, 2, 3}                                                                # 4, 5, 6 are advisories
    assert {v["id"] for v in match_findings(basis, NOW, RESOLVED_STATUSES, severity="critical")} == {1}   # the owner's click
    assert {v["id"] for v in match_findings(load_basis(db, [1], distinct=False), NOW, RESOLVED_STATUSES)} == {1, 2, 3}


def test_the_shared_distinct_count_excludes_them_too():
    db = _db()
    _seed(db)
    total, open_ = distinct_vuln_counts(db, [1])
    assert (total, open_) == (3, 3)


def test_the_vulnerability_dashboard_filter_is_findings_only():
    from grc.modules.vuln_management.routers.dashboard import exclude_adhoc as findings_only
    db = _db()
    _seed(db)
    assert {v.id for v in db.query(Vulnerability).filter(Vulnerability.tenant_id == 1, findings_only(db)).all()} == {1, 2, 3}
