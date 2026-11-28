"""A bridged advisory CVE (template_type set, no asset) is an advisory, not a finding.

It must not be counted by any "findings" number: the finding basis (Performance tiles + drill lists), the
shared distinct count, and the queries of the vulnerability dashboard router. One test per path, each with
one advisory row, one NCA-template row and one real finding.
"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    GRCDepartment, GRCVulnerabilityDepartmentAssignment, ITAsset, Vulnerability, VulnerabilityAssetLink,
    VulnerabilityMitigation,
)

TENANT = 1


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability, VulnerabilityAssetLink, GRCDepartment, GRCVulnerabilityDepartmentAssignment,
              VulnerabilityMitigation):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(ITAsset(id=1, tenant_id=TENANT, name="web-1", host_name="web-1", asset_type="server", status="active"))
    s.add_all([
        Vulnerability(id=10, tenant_id=TENANT, vuln_id="V-10", title="real finding", severity="critical", status="open"),
        Vulnerability(id=20, tenant_id=TENANT, vuln_id="V-20", title="NCA advisory", severity="critical", status="open",
                      cve_id="CVE-2026-0001", template_type="Advisory"),
        Vulnerability(id=30, tenant_id=TENANT, vuln_id="V-30", title="NCA template row", severity="high", status="open",
                      template_type="NCA Template"),
    ])
    s.add(VulnerabilityAssetLink(vulnerability_id=10, asset_id=1))
    s.commit()
    yield s
    s.close()


def test_finding_basis_counts_findings_only(db):
    from grc.modules.vuln_management.finding_basis import load_basis
    for distinct in (True, False):
        basis = load_basis(db, [TENANT], distinct=distinct)
        assert [r["id"] for r in basis.rows] == [10]
        assert basis.links == [(10, 1)]


def test_distinct_count_counts_findings_only(db):
    from grc.modules.vuln_management.dedup_count import distinct_vuln_counts
    assert distinct_vuln_counts(db, [TENANT]) == (1, 1)


def test_dashboard_router_filter_counts_findings_only(db):
    from grc.modules.vuln_management.routers import dashboard
    ids = [v.id for v in db.query(Vulnerability).filter(Vulnerability.tenant_id == TENANT, dashboard.exclude_adhoc(db)).all()]
    assert ids == [10]
