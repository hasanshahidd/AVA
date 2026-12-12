"""Interactive dashboards: the advisories list carries the fields its search matches on.

`cve_ids` must be exactly the CVE rows `cve_count` counts, and `products` the distinct non-empty
affected products, so "Match on: CVE / Product" in the Advisories search finds what the list shows.
"""
from types import SimpleNamespace

from grc.modules.advisories.router import _advisory_to_dict


def _cve(cve_id, product=None):
    return SimpleNamespace(cve_id=cve_id, affected_product=product, affected_versions=None,
                           bridged_vulnerability_id=None, applicability=[], id=1)


def _advisory(cves):
    return SimpleNamespace(id=7, external_id="X-1", title="t", summary=None, severity="high", url=None,
                           status="open", source_id=None, cves=cves, asset_affected_count=0, asset_possible_count=0,
                           asset_total_count=0, published_at=None, created_at=None, updated_at=None)


def test_list_row_exposes_cve_ids_and_products_matching_cve_count():
    row = _advisory_to_dict(_advisory([_cve("CVE-2026-1", "nginx"), _cve("CVE-2026-2", "nginx"), _cve("CVE-2026-3", None)]))
    assert row["cve_count"] == 3
    assert row["cve_ids"] == ["CVE-2026-1", "CVE-2026-2", "CVE-2026-3"]
    assert len(row["cve_ids"]) == row["cve_count"]
    assert row["products"] == ["nginx"]


def test_list_row_with_no_cves_is_empty_not_missing():
    row = _advisory_to_dict(_advisory([]))
    assert row["cve_ids"] == [] and row["products"] == [] and row["cve_count"] == 0


def test_list_row_sends_only_the_start_of_a_long_summary():
    from grc.modules.advisories.router import LIST_SUMMARY_CHARS
    a = _advisory([]); a.summary = "x" * (LIST_SUMMARY_CHARS + 500)
    assert len(_advisory_to_dict(a, summary_cap=LIST_SUMMARY_CHARS)["summary"]) == LIST_SUMMARY_CHARS
    assert len(_advisory_to_dict(a)["summary"]) == LIST_SUMMARY_CHARS + 500   # the advisory page keeps it whole
    a.summary = None
    assert _advisory_to_dict(a, summary_cap=LIST_SUMMARY_CHARS)["summary"] is None


def test_list_row_uses_cve_rows_the_caller_already_loaded():
    a = _advisory([_cve("CVE-OLD")])
    row = _advisory_to_dict(a, cves=[_cve("CVE-2026-9", "openssl"), _cve("CVE-2026-8", None)])
    assert row["cve_ids"] == ["CVE-2026-9", "CVE-2026-8"] and row["cve_count"] == 2 and row["products"] == ["openssl"]
