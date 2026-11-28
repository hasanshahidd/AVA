"""One open-finding basis for an asset: the badge, the tab list and the trajectory map agree."""
from types import SimpleNamespace as V

from grc.routers.assets_router import _open_findings_basis


def _v(i, title, status="open", template_type=None, severity="high", cve=None):
    return V(id=i, title=title, status=status, template_type=template_type, severity=severity,
             cve_id=cve, affected_url=None, affected_component=None)


def test_advisory_rows_closed_rows_and_duplicates_are_not_counted():
    rows = [
        _v(1, "OpenSSL out of date", cve="CVE-2024-0001"),
        _v(2, "OpenSSL out of date", cve="CVE-2024-0001", severity="critical"),   # same finding, second scanner
        _v(3, "Weak TLS cipher", cve="CVE-2024-0002"),
        _v(4, "Vendor advisory", template_type="Advisory", cve="CVE-2024-0003"),  # not a finding
        _v(5, "Fixed thing", status="remediated", cve="CVE-2024-0004"),           # closed
        None,
    ]
    out = _open_findings_basis(rows, "infrastructure")
    assert sorted(v.id for v in out) == [2, 3]   # the most severe member stands for the duplicate pair


def test_status_missing_counts_as_open():
    assert [v.id for v in _open_findings_basis([_v(7, "No status", status=None, cve="CVE-2024-0009")], "host")] == [7]
