"""Interactive dashboards: a tile number must equal the row total of its drill-down.

Locks (1) every Performance "Vulnerability exposure" cell (summarize) against the list matcher
(match_findings) over the same basis — severity rows, every severity x age cell, row and column
totals, the exploitability signals, the assessment rows; (2) include / exclude / range semantics;
(3) group_counts keys select exactly their group; (4) saved-view visibility and ownership.
"""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.modules.exec_dashboard.service import AGES, SEVS, summarize
from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES
from grc.modules.vuln_management.finding_basis import (
    AGE_BUCKETS, ASSESSMENTS, Basis, GROUP_BYS, assessment_of, faceted_summary, group_counts, match_findings, split_csv,
)

NOW = datetime(2026, 11, 27, 12, 0)


def _row(i, sev, days, status="open", src=None, **kw):
    return {"id": i, "severity": sev, "status": status, "source": src,
            "discovered_at": None if days is None else NOW - timedelta(days=days, hours=1),
            "kev_flag": kw.get("kev", False), "public_exploit_count": kw.get("poc"), "exploitdb_count": kw.get("edb"),
            "epss_score": kw.get("epss"), "cve_id": kw.get("cve"), "affected_host": kw.get("host"),
            "nvd_last_synced_at": None, "public_exploit_synced_at": None, "title": kw.get("title", f"finding {i}"),
            "affected_url": None, "affected_component": None, "vuln_id": f"V-{i}"}


def _basis():
    srcs = [None, "nessus", "ai-pentest:zap", "ai-pentest:pentestgpt", "ai-pentest:openvas"]
    sevs = ["critical", "High", "medium", "low", "info", "informational", None]
    days = [None, 0, 7, 8, 30, 31, 90, 91, 400, -2]            # every bucket edge + NULL + future-dated
    rows = []
    for i in range(1, 631):
        rows.append(_row(
            i, sevs[i % len(sevs)], days[i % len(days)], src=srcs[(i // 2) % len(srcs)],
            status=[None, "open", "in_progress", "resolved", "accepted"][(i // 3) % 5],
            kev=i % 11 == 0, poc=i % 6 == 0 and 2, edb=i % 9 == 0 and 1,
            epss=[None, 0.02, 0.1, 0.6][i % 4], cve=f"CVE-2026-{i:04d}" if i % 3 else None))
    links = [(i, 10 + i % 4) for i in range(1, 631) if i % 5]   # ids divisible by 5: no managed asset link
    assets = {10: ("web-01", True), 11: ("db-01", False), 12: ("app-01", False), 13: ("edge-01", True)}
    return Basis(rows, links, assets)


def _count(basis, **f):
    return len(match_findings(basis, NOW, RESOLVED_STATUSES, **f))


def _range(lo, hi):
    return {k: v for k, v in (("age_min", lo), ("age_max", hi)) if v is not None}


def test_every_exposure_tile_cell_equals_its_drill_total():
    b = _basis()
    f = summarize(b.rows, b.links, b.assets, None, NOW, RESOLVED_STATUSES)["findings"]
    assert f["open"] == _count(b) > 0 and f["total"] == _count(b, state="all")
    assert f["resolved"] == _count(b, state="closed")
    for s in SEVS:                                              # Findings by severity
        assert f["by_severity"][s] == _count(b, severity=s), s
    assert [a for a, _, _ in AGE_BUCKETS] == list(AGES)         # same buckets as the tile
    for label, lo, hi in AGE_BUCKETS:                           # Finding age: cells, column totals
        for s in SEVS:
            assert f["age_by_severity"][s][label] == _count(b, severity=s, **_range(lo, hi)), (s, label)
        assert sum(f["age_by_severity"][s][label] for s in SEVS) == _count(b, **_range(lo, hi)), label
    # Exploitability signals
    assert f["internet_exposed"] == _count(b, internet_facing=True)
    assert f["with_cve"] == _count(b, has_cve=True)
    assert f["public_exploit"] == _count(b, has_exploit=True)
    assert f["kev"] == _count(b, kev=True)
    assert f["high_epss"] == _count(b, epss_min=0.1)
    # Findings by assessment (the tile folds by_source through the same mapping)
    for key in ASSESSMENTS:
        tile = sum(x["open"] for x in f["by_source"] if assessment_of(x["source"]) == key)
        assert tile == _count(b, assessment=key), key
    for x in f["by_source"]:
        assert x["open"] == _count(b, source=x["source"]), x


def test_filtered_summary_is_consistent_with_the_matcher():
    """Cross-filter: the tiles recomputed over a filtered set still equal their own drill totals."""
    b = _basis()
    rows = match_findings(b, NOW, RESOLVED_STATUSES, severity="critical,high")
    keep = {r["id"] for r in rows}
    f = summarize(rows, [l for l in b.links if l[0] in keep], b.assets, None, NOW, RESOLVED_STATUSES)["findings"]
    assert f["open"] == len(rows) == _count(b, severity="critical,high")
    assert f["by_severity"]["medium"] == 0
    assert f["internet_exposed"] == _count(b, severity="critical,high", internet_facing=True)
    assert f["age_by_severity"]["high"]["8-30 days"] == _count(b, severity="high", age_min=8, age_max=30)


def test_faceted_summary_cells_equal_drill_totals_under_page_filters():
    """Cross-filtered tiles: each number = the drill total for (page filters, overridden by the datum)."""
    b = _basis()
    page = dict(state="open", member_ids=None, severity="critical,high", age_min=8, age_max=30, kev=None, epss_min=None,
                has_exploit=None, has_cve=True, internet_facing=None, source=None, assessment="vulnerability_scan",
                asset=None, search=None, search_in=None)
    rows, f = faceted_summary(b, NOW, RESOLVED_STATUSES, **page)
    drill = lambda **over: _count(b, **{**{k: v for k, v in page.items() if k != "state"}, **over})  # noqa: E731
    assert len(rows) == drill() == f["open"]
    for s in SEVS:                                              # severity rows keep the age filter, lift severity
        assert f["by_severity"][s] == drill(severity=s), s
        for label, lo, hi in AGE_BUCKETS:                       # grid cells lift severity + age
            assert f["age_by_severity"][s][label] == drill(severity=s, age_min=lo, age_max=hi), (s, label)
    for label, lo, hi in AGE_BUCKETS:                           # column headers keep severity, lift age
        assert f["by_age"][label] == drill(age_min=lo, age_max=hi), label
    assert f["with_cve"] == drill(has_cve=True) == drill()      # own filter lifted, then re-applied by the datum
    assert f["internet_exposed"] == drill(internet_facing=True)
    assert f["kev"] == drill(kev=True) and f["high_epss"] == drill(epss_min=0.1)
    for key in ASSESSMENTS:                                     # assessment rows lift the assessment filter
        tile = sum(x["open"] for x in f["by_source"] if assessment_of(x["source"]) == key)
        assert tile == drill(assessment=key), key
    assert f["open"] > 0 and f["by_severity"]["medium"] > 0     # the filtered-out severities are still shown
    # no filters: identical to the plain exec summary
    _, plain = faceted_summary(b, NOW, RESOLVED_STATUSES, state="all")
    ref = summarize(b.rows, b.links, b.assets, None, NOW, RESOLVED_STATUSES)["findings"]
    assert {k: v for k, v in plain.items() if k not in ("by_age", "top_assets")} == ref


def test_include_exclude_and_csv_semantics():
    b = _basis()
    assert split_csv(" Critical, !info ,,!") == ({"critical"}, {"info"})
    total = _count(b)
    assert _count(b, severity="critical") + _count(b, severity="!critical") == total
    assert _count(b, severity="critical,high") == _count(b, severity="critical") + _count(b, severity="high")
    assert _count(b, asset="none") + _count(b, asset="!none") == total
    assert _count(b, asset="10,11") == len({v for v, a in b.links if a in (10, 11)} & {r["id"] for r in match_findings(b, NOW, RESOLVED_STATUSES)})
    assert _count(b, internet_facing=True) + _count(b, internet_facing=False) == total
    assert _count(b, search="WEB-01", search_in="asset") == _count(b, asset="10")
    assert _count(b, search="web-01", search_in="title") == 0
    assert _count(b, search="cve-2026-0001") == 1
    assert _count(b, state="=accepted") == sum(1 for r in b.rows if r["status"] == "accepted")
    assert _count(b, member_ids={1, 2, 99999}, state="all") == 2


def test_group_keys_select_exactly_their_group():
    b = _basis()
    rows = match_findings(b, NOW, RESOLVED_STATUSES)
    for by in GROUP_BYS:
        groups = group_counts(rows, b, by, NOW)
        assert groups, by
        for g in groups:
            if by == "age":
                lo, hi = g["key"].split("..")
                f = _range(int(lo) if lo else None, int(hi) if hi else None)
            elif by == "status":
                f = {"state": f"={g['key']}"}
            elif by == "mitigated":                              # a bool facet: group key '1' / '0'
                f = {by: g["key"] == "1"}
            else:
                f = {by: g["key"]}
            assert g["count"] == _count(b, **f), (by, g)
        if by != "asset":                                       # a finding on 2 assets counts under each
            assert sum(g["count"] for g in groups) == len(rows), by
    with pytest.raises(ValueError):
        group_counts(rows, b, "title; drop table", NOW)


def test_saved_views_visibility_and_ownership():
    from grc.modules.interactive.models import UISavedView
    from grc.modules.interactive.router import SavedViewIn, owned_view, visible_views

    engine = create_engine("sqlite://")
    UISavedView.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add_all([
        UISavedView(id=1, tenant_id=1, user_id=7, scope="findings", name="mine", payload={"q": "x"}),
        UISavedView(id=2, tenant_id=1, user_id=8, scope="findings", name="theirs private"),
        UISavedView(id=3, tenant_id=1, user_id=8, scope="findings", name="theirs shared", is_shared=True),
        UISavedView(id=4, tenant_id=2, user_id=9, scope="findings", name="other tenant shared", is_shared=True),
        UISavedView(id=5, tenant_id=1, user_id=7, scope="assets", name="other scope"),
    ])
    db.commit()
    assert {v.id for v in visible_views(db, 1, 7, "findings")} == {1, 3}     # own + shared, same tenant + scope
    assert {v.id for v in visible_views(db, 1, 8, "findings")} == {2, 3}
    assert owned_view(db, 1, 7, 1).name == "mine"
    for tenant, user, view in ((1, 7, 3), (1, 7, 2), (1, 7, 4), (2, 7, 1)):  # shared-by-other / private / cross-tenant
        with pytest.raises(HTTPException) as e:
            owned_view(db, tenant, user, view)
        assert e.value.status_code == 404
    with pytest.raises(ValueError):
        SavedViewIn(scope="findings; drop", name="x")
    with pytest.raises(ValueError):
        SavedViewIn(scope="findings", name="x", payload={"blob": "y" * 9000})


# ---- agent A: first-detected / resolved windows, department, CVE, flow, top assets under a filter ----
def _dated_basis():
    b = _basis()
    for r in b.rows:
        r["created_at"] = r["discovered_at"] or NOW - timedelta(days=3)
        r["resolved_at"] = NOW - timedelta(days=r["id"] % 40) if r["status"] in RESOLVED_STATUSES else None
        r["due_date"] = NOW - timedelta(days=1) if r["id"] % 4 == 0 else None
        r["is_exception"] = r["id"] % 13 == 0
    b.depts = {r["id"]: {1 + r["id"] % 2} for r in b.rows if r["id"] % 3 == 0}
    b.dept_names = {1: "IT Ops", 2: "Network"}
    return b


def test_flow_bars_equal_their_drill_totals():
    from grc.modules.vuln_management.finding_basis import flow, raw_basis
    b = _dated_basis()
    for extra in ({}, {"severity": "critical,high"}, {"department": "1"}):
        f = flow(b, NOW, RESOLVED_STATUSES, 90, **extra)
        assert f["added"] == sum(d["added"] for d in f["days"]) > 0
        assert f["resolved"] == sum(d["resolved"] for d in f["days"]) > 0
        start, end = datetime.fromisoformat(f["start_at"]), datetime.fromisoformat(f["end_at"])
        assert f["added"] == _count(b, state="all", first_from=start, first_to=end, **extra)
        assert f["resolved"] == len(match_findings(raw_basis(b), NOW, RESOLVED_STATUSES, state="all",
                                                   resolved_from=start, resolved_to=end, **extra))
        day = next(d for d in f["days"] if d["added"])
        d0 = datetime.strptime(day["date"], "%Y-%m-%d")
        lo, hi = max(d0, start), min(d0.replace(hour=23, minute=59, second=59, microsecond=999999), end)
        assert day["added"] == _count(b, state="all", first_from=lo, first_to=hi, **extra)


def test_department_cve_overdue_exception_facets_and_groups():
    b = _dated_basis()
    rows = match_findings(b, NOW, RESOLVED_STATUSES)
    for by in ("department", "cve"):
        groups = group_counts(rows, b, by, NOW)
        assert groups and all(g["count"] == _count(b, **{by: g["key"]}) for g in groups[:12])
    assert _count(b, department="1") + _count(b, department="2") + _count(b, department="none") == len(rows)
    assert _count(b, overdue=True) + _count(b, overdue=False) == len(rows) and _count(b, overdue=True) > 0
    assert _count(b, exception=True) == sum(1 for r in rows if r["is_exception"])
    assert _count(b, ai_pentest=True) == sum(1 for r in rows if "ai-pentest" in (r["source"] or ""))


def test_top_assets_ride_along_and_lift_their_own_filter():
    b = _dated_basis()
    _, f = faceted_summary(b, NOW, RESOLVED_STATUSES, severity="critical", asset="10")
    assert len(f["top_assets"]) > 1   # asset filter lifted on its own tile
    for a in f["top_assets"]:
        assert a["open"] == _count(b, severity="critical", asset=str(a["asset_id"]))


def test_family_and_priority_groups_select_exactly_their_group():
    b = _basis()
    fams = [None, "Web Servers", "General", "Windows : Microsoft Bulletins"]
    for r in b.rows:
        r["plugin_family"] = fams[r["id"] % 4]
        r["composite_priority"] = [None, 9.5, 7.0, 4.2, 0.5][r["id"] % 5]
    rows = match_findings(b, NOW, RESOLVED_STATUSES)
    for by in ("family", "priority"):
        groups = group_counts(rows, b, by, NOW)
        assert sum(g["count"] for g in groups) == len(rows)
        assert all(g["count"] == _count(b, **{by: g["key"]}) for g in groups)
    assert [g["key"] for g in group_counts(rows, b, "priority", NOW)] == ["critical", "high", "medium", "low", "unscored"]
    assert _count(b, family="web servers;general") == _count(b, family="web servers") + _count(b, family="general")
    assert _count(b, priority="critical,high") == _count(b, priority="critical") + _count(b, priority="high")


def test_has_patch_filter_is_the_dashboard_patch_rule():
    """'Vendor patch available' (dashboard patch_count) = patch references or remediation guidance on file."""
    rows = [_row(1, "high", 3), _row(2, "high", 3), _row(3, "low", 3)]
    rows[0]["patch_references"] = ["https://vendor.example/fix"]
    rows[1]["remediation_guidance"] = "  "          # blank guidance is not a fix
    rows[2]["remediation_guidance"] = "Upgrade to 2.1"
    b = Basis(rows, [], {})
    ids = lambda **kw: sorted(v["id"] for v in match_findings(b, NOW, RESOLVED_STATUSES, **kw))
    assert ids(has_patch_f=True) == [1, 3] and ids(has_patch_f=False) == [2]
