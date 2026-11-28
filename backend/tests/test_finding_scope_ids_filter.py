"""The `scope` (CTEM scope id) and `ids` (csv of vulnerability ids) filters of the findings facets.

valid scope -> exactly the findings on that scope's assets; a missing scope and another tenant's scope -> 404
(never a fall-through to unscoped findings); malformed ids are rejected by the query pattern (422); ids keep
only the named subset; scope and ids intersect. Plus: CTEM scope membership counts findings only (an
advisory-template row linked to a scope asset is not a finding) and the `analysable` facet is CTEM's
"real vulnerability" rule.
"""
import re
from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    CtemScope, GRCDepartment, GRCVulnerabilityDepartmentAssignment, ITAsset, Vulnerability, VulnerabilityAssetLink,
    VulnerabilityMitigation,
)
from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES
from grc.modules.vuln_management.finding_basis import match_findings
from grc.modules.vuln_management.routers.vulnerabilities import IDS_PATTERN, FindingFacets

NOW = datetime(2026, 11, 29, 12, 0)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability, VulnerabilityAssetLink, GRCDepartment, GRCVulnerabilityDepartmentAssignment, CtemScope,
              VulnerabilityMitigation):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        ITAsset(id=1, tenant_id=1, name="in-scope", host_name="in-scope", asset_type="server", status="active"),
        ITAsset(id=2, tenant_id=1, name="out-of-scope", host_name="out-of-scope", asset_type="server", status="active"),
        Vulnerability(id=10, tenant_id=1, vuln_id="V-10", title="a", severity="high", status="open", cve_id="CVE-2026-0010"),
        Vulnerability(id=11, tenant_id=1, vuln_id="V-11", title="b", severity="info", status="open"),
        Vulnerability(id=20, tenant_id=1, vuln_id="V-20", title="c", severity="high", status="open", cwe_id="CWE-79"),
        Vulnerability(id=30, tenant_id=1, vuln_id="V-30", title="advisory on a scope asset", severity="high", status="open",
                      template_type="Advisory"),
        CtemScope(id=5, tenant_id=1, name="mine", membership_rule={"asset_ids": [1]}),
        CtemScope(id=6, tenant_id=2, name="another tenant", membership_rule={"asset_ids": [1]}),
    ])
    s.add_all([VulnerabilityAssetLink(vulnerability_id=v, asset_id=a) for v, a in ((10, 1), (11, 1), (20, 2), (30, 1))])
    s.commit()
    yield s
    s.close()


def _facets(scope=None, ids=None):
    f = FindingFacets.__new__(FindingFacets)   # the constructor's defaults are FastAPI Query objects
    f.distinct, f.department_id, f.state, f.match, f.scope, f.ids = False, None, "open", {}, scope, ids
    f.first_scan = f.last_scan = f.reach = f.report = None
    return f


def _ids(db, **kw):
    basis, match = _facets(**kw).load(db, [1])
    return sorted(r["id"] for r in match_findings(basis, NOW, RESOLVED_STATUSES, **match))


def test_valid_scope_keeps_the_findings_on_its_assets(db):
    assert _ids(db) == [10, 11, 20]
    assert _ids(db, scope=5) == [10, 11]


@pytest.mark.parametrize("scope", [999, 6])   # missing; another tenant's
def test_missing_or_foreign_scope_is_404(db, scope):
    with pytest.raises(HTTPException) as e:
        _facets(scope=scope).load(db, [1])
    assert e.value.status_code == 404


def test_ids_keep_the_named_subset_and_intersect_with_scope(db):
    assert _ids(db, ids="10,20,999") == [10, 20]
    assert _ids(db, scope=5, ids="10,20") == [10]


def test_malformed_ids_do_not_match_the_query_pattern():
    assert re.fullmatch(IDS_PATTERN, "1,22,333")
    for bad in ("abc", "1,,2", "1;2", "1 2", "", "-1", "1,"):
        assert not re.fullmatch(IDS_PATTERN, bad)


def test_ctem_scope_membership_counts_findings_only(db):
    from grc.services.ctem_scopes import scope_vulnerability_ids
    assert sorted(scope_vulnerability_ids(db, 1, {"asset_ids": [1]})) == [10, 11]   # not the advisory row 30


def test_analysable_is_the_ctem_real_vulnerability_rule(db):
    basis, _ = _facets().load(db, [1])
    got = lambda v: sorted(r["id"] for r in match_findings(basis, NOW, RESOLVED_STATUSES, analysable=v))  # noqa: E731
    assert got(True) == [10, 20] and got(False) == [11]   # a CVE, a CWE or a CVSS vector = analysable
