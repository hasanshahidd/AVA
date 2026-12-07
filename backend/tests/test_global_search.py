"""Global search: the qualifier parser, the query-tree whitelist (accepted and rejected input), version
comparison, tenant / permission scoping, and the rule that a relation count equals the total of the
query behind it. No database: the engine runs over in-memory rows.
"""
import pytest

from grc.modules.global_search import data
from grc.modules.global_search.data import Ctx
from grc.modules.global_search.engine import explore, match_rows
from grc.modules.global_search.permissions import Grants
from grc.modules.global_search.qparse import QueryError, build_tree, default_entity, parse, to_text, validate_tree
from grc.modules.global_search.versions import compare

ALL = lambda _p: True  # noqa: E731


def tree(text, entity=None, can=ALL):
    ast = parse(text)
    return build_tree(ast, entity or default_entity(ast), can)


# ---------------------------------------------------------------- parser

def test_bare_shapes_are_detected_as_qualifiers():
    ast = parse("cve-2024-3094 10.0.4. 14:85:7f:aa:bb:cc openssl 3.0.8")
    assert [(t.key, t.value) for t in ast.terms] == [("cve", "CVE-2024-3094"), ("ip", "10.0.4."), ("mac", "14:85:7f:aa:bb:cc")]
    assert ast.words == ["openssl", "3.0.8"]                     # a version is not an IP


def test_unknown_key_before_colon_is_plain_text():
    assert parse("http://example.test").words == ["http://example.test"]


def test_package_with_version_test_and_quoted_value():
    t = tree('os:"Windows Server 2019" pkg:openssl<3.0.8 ram>=16')
    assert t["entity"] == "assets"
    assert {"field": "pkg", "op": "contains", "not": False, "value": "openssl", "vop": "lt", "version": "3.0.8"} in t["where"]
    assert {"field": "os", "op": "contains", "not": False, "value": "Windows Server 2019"} in t["where"]
    assert {"field": "ram", "op": "gte", "not": False, "value": 16.0} in t["where"]


def test_qualifier_of_a_related_entity_becomes_a_relation():
    t = tree("type:asset os:ubuntu sev:high kev:yes")
    (rel,) = t["relations"]
    assert rel["rel"] == "findings" and rel["mode"] == "have"
    assert [c["field"] for c in rel["where"]] == ["sev", "kev"]


def test_no_and_negation():
    t = tree("type:asset no:agents has:findings(kev:yes) -os:windows")
    assert [(r["rel"], r["mode"]) for r in t["relations"]] == [("agents", "not_have"), ("findings", "have")]
    assert t["where"][0]["not"] is True


@pytest.mark.parametrize("text", [
    'type:asset os:"Windows 11" pkg:openssl<3.0.8 has:findings(sev:critical,high kev:yes) no:agents web',
    "type:finding sev:critical is:any has:assets(exposed:yes dept:finance)",
    "type:host inventory:no port:3389",
    'type:asset pkg="Git"=2.52.0 ip:10.0.4.0/24 bios<1.25',
])
def test_text_round_trip(text):
    t = tree(text)
    assert tree(to_text(t)) == t


@pytest.mark.parametrize("text", [
    "type:spaceship", "type:host sev:high", "type:asset ram:lots", "type:asset exposed:maybe", "sev:urgent",
    "type:asset has:tickets", "type:asset bios<abc", "type:asset )", "type:asset (x)",
    "type:asset has:findings(has:assets(has:findings(has:assets)))", "x" * 601,
])
def test_parser_rejects(text):
    with pytest.raises(QueryError):
        tree(text)


# ---------------------------------------------------------------- JSON tree whitelist

def test_validate_tree_normalises_good_input():
    t = validate_tree({"entity": "assets", "where": [{"field": "memory", "op": "gte", "value": "16"}],
                       "relations": [{"rel": "findings", "mode": "have", "where": [{"field": "severity", "value": "Critical"}]}]}, ALL)
    assert t["where"] == [{"field": "ram", "op": "gte", "not": False, "value": 16.0}]
    assert t["relations"][0]["where"] == [{"field": "sev", "op": "eq", "not": False, "value": "critical"}]


@pytest.mark.parametrize("raw", [
    None, [], {"entity": "grc_users"}, {"entity": "assets", "sql": "1=1"},
    {"entity": "assets", "where": [{"field": "password", "value": "x"}]},
    {"entity": "assets", "where": [{"field": "name", "op": "regex", "value": "x"}]},
    {"entity": "assets", "where": [{"field": "name", "value": "x", "raw": "drop"}]},
    {"entity": "assets", "where": [{"field": "name", "value": {"$ne": 1}}]},
    {"entity": "assets", "where": [{"field": "name", "value": "x" * 201}]},
    {"entity": "assets", "where": [{"field": "ip", "op": "cidr", "value": "10.0.0.0/99"}]},
    {"entity": "assets", "where": [{"field": "ip", "value": "1' OR '1'='1"}]},
    {"entity": "assets", "where": [{"field": "os", "value": "x", "vop": "lt", "version": "1"}]},
    {"entity": "assets", "where": [{"field": "pkg", "value": "x", "vop": "like", "version": "1"}]},
    {"entity": "assets", "relations": [{"rel": "tickets", "mode": "have"}]},
    {"entity": "assets", "relations": [{"rel": "findings", "mode": "maybe"}]},
    {"entity": "assets", "where": [{"field": "name", "value": "x"}] * 41},
    {"entity": "assets", "relations": [{"rel": "findings", "mode": "have", "relations": [
        {"rel": "assets", "mode": "have", "relations": [{"rel": "findings", "mode": "have"}]}]}]},
])
def test_validate_tree_rejects(raw):
    with pytest.raises(QueryError):
        validate_tree(raw, ALL)


def test_entity_the_caller_may_not_view_is_refused():
    deny_findings = lambda p: not (p or "").startswith("vulnerabilities")  # noqa: E731
    with pytest.raises(PermissionError):
        validate_tree({"entity": "findings"}, deny_findings)
    with pytest.raises(PermissionError):
        tree("type:asset has:findings", can=deny_findings)
    with pytest.raises(QueryError):                                  # kev: has no home the caller may view
        tree("type:asset kev:yes", can=deny_findings)


# ---------------------------------------------------------------- versions

def test_versions_compare_as_versions():
    assert compare("1.1.1k", "lt", "3.0.8") and compare("3.0", "eq", "3.0.0") and compare("10.0.26200", "gt", "10.0.9999")
    assert compare("3.0.0-beta1", "lt", "3.0.0") and not compare("unknown", "lt", "1.0")


# ---------------------------------------------------------------- engine over in-memory rows

def _asset(i, name, os, pkgs, ram):
    return {"id": i, "title": name, "subtitle": "", "href": f"/assets/{i}", "name": [name], "os": [os], "pkg": pkgs, "ram": ram,
            "svc": [], "cells": {}}


def _finding(i, sev, kev=False, closed=False):
    return {"id": i, "title": f"finding {i}", "subtitle": "", "href": "#", "sev": sev, "kev": kev,
            "is": "closed" if closed else "open", "cve": [], "cells": {}}


ASSETS = [
    _asset(1, "web-01", "Ubuntu 22.04", [("openssl", "1.1.1k", "")], 8.0),
    _asset(2, "web-02", "Ubuntu 22.04", [("openssl", "3.0.8", "")], 16.0),
    _asset(3, "db-01", "Windows Server 2019", [("OpenSSL Light", "3.0.10", "")], 64.0),
    _asset(4, "lap-01", "Windows 11", [], 16.0),
]
FINDINGS = [_finding(10, "critical", kev=True), _finding(11, "high"), _finding(12, "critical", closed=True), _finding(13, "low")]
LINKS = {1: {10, 11}, 2: {12}, 3: {13}, 4: set()}


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setitem(data.LOADERS, "assets", lambda c: [dict(r) for r in ASSETS])
    monkeypatch.setitem(data.LOADERS, "findings", lambda c: [dict(r) for r in FINDINGS])
    for pair in list(data.EDGES):                 # no database: only the asset <-> finding links exist
        monkeypatch.setitem(data.EDGES, pair, (lambda c: LINKS) if pair == ("assets", "findings") else (lambda c: {}))
    for other in ("cves", "advisories", "packages", "services", "agents", "hosts", "pentest_findings", "pentest_runs", "tickets", "ai_items"):
        monkeypatch.setitem(data.LOADERS, other, lambda c: [])
    c = Ctx(None, [1], Grants(True, set()))
    from grc.modules.vuln_management.finding_basis import Basis
    c._memo["basis"] = Basis([], [], {})          # no kit drawer targets: the kit basis is tested in test_finding_basis
    return c


def ids(ctx, text):
    t = tree(text)
    return sorted(r["id"] for r in match_rows(ctx, t["entity"], t))


def test_spec_conditions_and_real_version_comparison(ctx):
    assert ids(ctx, "type:asset pkg:openssl<3.0.8") == [1]            # 1.1.1k < 3.0.8; 3.0.8 and 3.0.10 are not
    assert ids(ctx, "type:asset pkg:openssl>=3.0.8") == [2, 3]        # 3.0.10 > 3.0.8 (a string compare says otherwise)
    assert ids(ctx, 'type:asset os:"ubuntu 22" ram>=16') == [2]
    assert ids(ctx, "type:asset -os:windows") == [1, 2]


def test_both_directions_between_specs_and_findings(ctx):
    assert ids(ctx, "type:asset os:ubuntu sev:critical") == [1]       # closed findings do not count by default
    assert ids(ctx, "type:asset has:findings(sev:critical is:any)") == [1, 2]
    assert ids(ctx, "type:asset no:findings") == [2, 4]
    assert ids(ctx, "type:finding has:assets(pkg:openssl<3.0.8)") == [10, 11]
    assert ids(ctx, "type:finding kev:yes has:assets(os:ubuntu)") == [10]


def test_relation_count_equals_the_total_of_its_query(ctx):
    out = explore(ctx, tree("type:asset"), limit=50)
    assert out["total"] == 4
    for row in out["rows"]:
        for rel in row["relations"]:
            assert rel["count"] == explore(ctx, tree(rel["q"]), extras=False)["total"], (row["title"], rel["rel"])
    for p in out["pivots"]:
        if p["q"]:
            assert p["count"] == explore(ctx, tree(p["q"]), extras=False)["total"], p["rel"]
    for f in out["facets"]:
        for v in f["values"]:
            narrowed = validate_tree({"entity": "assets", "where": [v["cond"]]}, ALL)
            assert v["count"] == len(match_rows(ctx, "assets", narrowed)), (f["key"], v["value"])


def test_sort_is_whitelisted(ctx):
    with pytest.raises(QueryError):
        explore(ctx, tree("type:asset"), sort="platform_properties")
    with pytest.raises(QueryError):
        explore(ctx, tree("type:asset"), group_by="serial")


# ---------------------------------------------------------------- tenant and permission scoping

def test_no_tenant_means_no_rows(monkeypatch):
    monkeypatch.setitem(data.LOADERS, "assets", lambda c: [dict(r) for r in ASSETS])
    assert Ctx(None, [], Grants(True, set())).rows("assets") == []


def test_loader_never_runs_without_the_module_permission(monkeypatch):
    def boom(_c):
        raise AssertionError("loader ran without permission")
    monkeypatch.setitem(data.LOADERS, "findings", boom)
    c = Ctx(None, [1], Grants(False, {"assets:asset_inventory:view"}))
    assert c.rows("findings") == []
    with pytest.raises(PermissionError):
        match_rows(c, "findings", {"where": [], "q": "", "relations": []})


def test_grants_wildcard_matches_resource_only():
    g = Grants(False, {"assets:asset_inventory:view"})
    assert g.can("assets:asset_inventory:*") and g.can(None)
    assert not g.can("assets:asset_discovery:*") and not g.can("admin:users:view")


def test_every_loader_filters_on_the_callers_tenants():
    import inspect
    for key, fn in data.LOADERS.items():
        src = inspect.getsource(fn)
        assert "ctx.tids" in src or "ctx.basis()" in src or "ctx.rows(" in src or "ctx.index(" in src or "ctx.edge(" in src, key


# ---------------------------------------------------------------- in:<module> and the query in words

def test_in_scopes_to_a_module_like_type():
    assert tree("in:vulnerabilities sev:critical") == tree("type:finding sev:critical")
    assert tree("in:assets os:windows")["entity"] == "assets" and tree("in:discovery port:3389")["entity"] == "hosts"
    with pytest.raises(QueryError):
        tree("type:asset has:findings(in:assets)")


@pytest.mark.parametrize("text, words", [
    ("type:finding has:assets(pkg:openssl<3.0.8)", 'Open findings, on assets where installed package contains "openssl" version < 3.0.8'),
    ("type:asset os:ubuntu sev:critical,high kev:yes", 'Assets where operating system contains "ubuntu", with open findings where severity is critical or high and cisa kev: yes'),
    ("type:asset no:agents ram>=16", "Assets where memory (gb) ≥ 16, with no agents"),
    ("type:advisory has:assets(has:packages(pkg=git))", 'Advisories, affecting (assets, with installed packages where package is "git")'),
    ("type:finding is:any -sev:info web", 'Open and closed findings where severity is not info and text matches "web"'),
    ("type:host inventory:no port:3389", "Discovered hosts where in inventory: no and open port is 3389"),
    ("type:finding has:assets(id=296)", "Open findings, on asset #296"),
    ('type:advisory has:assets(has:packages(id="git@2.52.0"))', 'Advisories, affecting (assets, with installed package "git@2.52.0")'),
])
def test_query_in_words(text, words):
    from grc.modules.global_search.qparse import to_words
    assert to_words(tree(text)) == words


def test_plain_text_finds_an_asset_by_the_hardware_values_its_page_links_from(ctx, monkeypatch):
    """An asset page offers "Search everywhere" / "Assets matching this text" on CPU, GPU, BIOS and OS build:
    plain text must find the asset those values came from (a quoted phrase with parentheses included)."""
    lap = {**ASSETS[3], "cpu": ["11th Gen Intel(R) Core(TM) i5-1145G7 @ 2.60GHz"], "gpu": ["Intel(R) Iris(R) Xe Graphics"],
           "bios": ["T76 Ver. 01.25.00"], "build": ["26200"]}
    monkeypatch.setitem(data.LOADERS, "assets", lambda c: [dict(r) for r in ASSETS[:3]] + [dict(lap)])
    assert ids(ctx, '"11th Gen Intel(R) Core(TM) i5-1145G7 @ 2.60GHz"') == [4]
    assert ids(ctx, '"Intel(R) Iris(R) Xe Graphics"') == [4]
    assert ids(ctx, "T76 Ver. 01.25.00") == [4]
    assert ids(ctx, "26200") == [4]
    assert ids(ctx, "web-01") == [1]                                 # names still match as before

# ---------------------------------------------------------------- the Filters panel (plain-language filters)

def test_scope_takes_one_type_or_several(ctx):
    from grc.modules.global_search.engine import global_search
    keys = lambda scope: [g["key"] for g in global_search(ctx, "sev:critical", scope)["groups"]]  # noqa: E731
    assert keys(None) == ["assets", "findings"]
    assert keys("findings") == ["findings"]
    assert keys("assets, findings") == ["assets", "findings"]
    assert keys("hosts") == []


def test_status_filter_means_the_finding_status_on_every_type(ctx):
    t = tree("type:asset is:any finding_status=open")
    (rel,) = t["relations"]                                   # assets have their own `status`: the alias must not hit it
    assert t["where"] == [] and rel["rel"] == "findings" and [c["field"] for c in rel["where"]] == ["is", "status"]
    assert [c["field"] for c in tree("type:finding finding_status=open")["where"]] == ["status"]


def test_filter_reach_follows_the_parser_rule():
    from grc.modules.global_search.schema import FILTERS, filter_reach
    assert filter_reach("sev", "findings", ALL) == "own" and filter_reach("sev", "assets", ALL) == "findings"
    assert filter_reach("dept", "findings", ALL) == "assets" and filter_reach("dept", "hosts", ALL) == "assets"
    assert filter_reach("sev", "hosts", ALL) is None           # hosts relate to assets only: severity cannot reach them
    for f in FILTERS:                                          # every filter is a declared field of its home entity
        assert filter_reach(f.key, f.home, ALL) == "own", f.key


def test_filter_option_count_equals_the_total_of_its_query(ctx, monkeypatch):
    from grc.modules.global_search import engine
    monkeypatch.setattr(engine, "SIMPLE", ())
    out = engine.filter_options(ctx)
    assert [t["key"] for t in out["types"]][:2] == ["assets", "findings"]
    assert {t["key"]: t["total"] for t in out["types"]}["findings"] == 3          # open findings, like the group total
    by = {f["key"]: f for f in out["filters"]}
    for o in by["sev"]["options"]:
        assert o["count"] == len(ids(ctx, f"type:finding sev:{o['value']}")), o
    assert [o["value"] for o in by["sev"]["options"]] == ["critical", "high", "low"]   # severity order, open only
    assert "assets" in by["sev"]["applies"] and "hosts" not in by["sev"]["applies"]
    for o in by["kev"]["options"]:
        assert o["count"] == len(ids(ctx, f"type:finding kev:{o['value']}")), o


def test_last_seen_days_is_a_number_filter(ctx, monkeypatch):
    rows = [dict(r, seen=d) for r, d in zip(ASSETS, (1.0, 10.0, 40.0, None))]
    monkeypatch.setitem(data.LOADERS, "assets", lambda c: rows)
    assert ids(ctx, "type:asset seen<=10") == [1, 2]
    assert ids(ctx, "type:asset seen>30") == [3]               # never seen (None) matches no range
    from grc.modules.global_search import engine
    monkeypatch.setattr(engine, "SIMPLE", ())
    seen = {o["value"]: o["count"] for o in {f["key"]: f for f in engine.filter_options(ctx)["filters"]}["seen"]["options"]}
    assert seen == {"0..7": 1, "0..30": 2, "0..90": 3, "91..": 0}   # the day presets, counted like seen<=N
