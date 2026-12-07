"""Software in global search: plain words find software and the assets that have it (version by its start),
the findings IN a package (same host AND the finding names the product by title or CPE, nothing else), the
Software register built on those rows, and its numbers equal to the Explore query and drawer behind them.
No database: the engine runs over in-memory rows.
"""
import pytest

from grc.modules.global_search import data
from grc.modules.global_search.data import Ctx, names_product, product_of
from grc.modules.global_search.engine import explore, match_rows
from grc.modules.global_search.permissions import Grants
from grc.modules.global_search.qparse import build_tree, default_entity, parse
from grc.modules.global_search.software import software_register


def tree(text, entity=None):
    ast = parse(text)
    return build_tree(ast, entity or default_entity(ast), lambda _p: True)


def _asset(i, name, ip, pkgs):
    """pkgs: (name, version, software_key, promoted_asset_id)"""
    return {"id": i, "title": name, "subtitle": ip, "href": f"/assets/{i}", "name": [name], "ip": [ip], "os": ["Windows 11"],
            "pkg": [(n, v, "Google LLC" if "Chrome" in n else "") for n, v, _k, _p in pkgs],
            "sw": [(n.lower(), v, k, p, False) for n, v, k, p in pkgs], "svc": [], "cells": {}}


def _finding(i, title, cpe=(), closed=False):
    return {"id": i, "title": title, "subtitle": "", "href": "#", "sev": "high", "kev": False, "cve": [], "cpe": list(cpe),
            "is": "closed" if closed else "open", "cells": {}}


ASSETS = [
    _asset(1, "pc-01", "10.3.0.5", [("Google Chrome", "153.0.8010.48", "google-chrome", None), ("VLC media player", "2.2.8", "vlc-media-player", None),
                                    ("Python 3.11.9 (64-bit)", "3.11.9150.0", "python-3-11-9", None)]),
    _asset(2, "pc-02", "10.0.0.6", [("Google Chrome", "153.0.8010.54", "google-chrome", 9), ("VLC media player", "3.0.16", None, None),
                                    ("Git", "2.52.0", "git", None)]),
    _asset(3, "srv-01", "10.0.0.7", [("GitHub CLI", "2.92.0", "github-cli", None)]),
    _asset(9, "Google Chrome @ pc-02", "10.0.0.6", []),                                  # the tracked child of pc-02's Chrome
]
FINDINGS = [
    _finding(20, "Python DoS Vulnerability (Dec 2025) - Windows"),
    _finding(21, "Google Chrome Detection (Windows SMB Login)"),
    _finding(22, "SMB Signing not required"),                            # on pc-01 but names no product: never "in" Chrome
    _finding(23, "Browser heap overflow", cpe=["cpe:/a:google:chrome:153.0"]),   # named by CPE only
    _finding(24, "Git Detection (Windows SMB Login)"),
    _finding(25, "Google Chrome old issue", closed=True),
    _finding(26, "Git Detection (Windows SMB Login)"),                   # on srv-01: has GitHub CLI, not Git
]
LINKS = {1: {20, 21, 22, 25}, 2: {23, 24}, 3: {26}, 9: set()}


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setitem(data.LOADERS, "assets", lambda c: [dict(r) for r in ASSETS])
    monkeypatch.setitem(data.LOADERS, "findings", lambda c: [dict(r) for r in FINDINGS])
    for pair in list(data.EDGES):
        if pair == ("assets", "findings"):
            monkeypatch.setitem(data.EDGES, pair, lambda c: LINKS)
        elif pair not in (("assets", "packages"), ("packages", "findings")):      # the two software edges run for real
            monkeypatch.setitem(data.EDGES, pair, lambda c: {})
    for other in ("cves", "advisories", "services", "agents", "hosts", "pentest_findings", "pentest_runs", "tickets", "ai_items"):
        monkeypatch.setitem(data.LOADERS, other, lambda c: [])
    c = Ctx(None, [1], Grants(True, set()))
    from grc.modules.vuln_management.finding_basis import Basis
    c._memo["basis"] = Basis([], [], {})
    return c


def ids(ctx, text):
    t = tree(text)
    return sorted(r["id"] for r in match_rows(ctx, t["entity"], t))


# ---------------------------------------------------------------- plain words find software and its assets

def test_plain_word_finds_the_assets_that_have_the_software(ctx):
    assert ids(ctx, "type:asset chrome") == [1, 2, 9]          # 9 by its own name, 1 and 2 by the installed package
    assert ids(ctx, "type:package chrome") == ["google chrome@153.0.8010.48", "google chrome@153.0.8010.54"]


def test_name_with_version_matches_the_start_of_the_version_of_the_same_package(ctx):
    assert ids(ctx, "type:asset chrome 153.0.8010.54") == [2]
    assert ids(ctx, "type:asset vlc 3.0") == [2]                # pc-01's IP 10.3.0.5 holds "3.0": not a version match
    assert ids(ctx, "type:asset vlc 3") == [2]
    assert ids(ctx, "type:asset vlc 2.2.8") == [1]
    assert ids(ctx, "type:package vlc 3.0") == ["vlc media player@3.0.16"]
    assert ids(ctx, "type:package vlc 3.01") == []              # 3.01 is not the start of 3.0.16
    assert ids(ctx, "type:asset chrome git") == []              # two words in two packages: no single package has both


def test_record_words_and_package_words_combine(ctx):
    assert ids(ctx, "type:asset pc-01 chrome") == [1]
    assert ids(ctx, "type:asset pc-01 git") == []                # pc-01 has no Git
    assert ids(ctx, "type:asset pc-01") == [1]                  # the record's own text still matches as before
    assert ids(ctx, "type:asset google llc") == [1, 2]          # publisher


# ---------------------------------------------------------------- findings IN a package

def test_product_name_drops_version_and_packaging_noise():
    assert product_of("Python 3.11.9 (64-bit)") == "python"
    assert product_of("7-Zip 19.00 (x64)") == "7-zip"
    assert product_of("PostgreSQL 18") == "postgresql"
    assert product_of("Microsoft Build of OpenJDK  17.0.20.1+1 (x64)") == "microsoft build of openjdk"
    assert product_of("Microsoft Office LTSC Professional Plus 2021 - en-us") == "microsoft office ltsc professional plus"
    assert product_of("Go 1.22") == ""                         # too short to name a product safely


def test_a_finding_names_a_product_by_whole_words_or_by_cpe():
    assert names_product({"title": "Git Detection"}, "git", "Git") == "title"
    assert names_product({"title": "GitHub CLI Detection"}, "git", "Git") is None
    assert names_product({"title": "Node.js Detection (Windows SMB Login)"}, "node.js", "Node.js") == "title"
    assert names_product({"title": "heap overflow", "cpe": ["cpe:2.3:a:google:chrome:153:*:*:*:*:*:*:*"]}, "google chrome", "Google Chrome") == "cpe"
    assert names_product({"title": "x", "cpe": ["cpe:/o:microsoft:windows"]}, "microsoft edge", "Microsoft Edge") is None


def test_findings_in_a_package_need_the_same_host_and_the_product_named(ctx):
    assert ids(ctx, 'type:finding has:packages(id="google chrome@153.0.8010.48")') == [21]     # 22 names nothing, 25 is closed
    assert ids(ctx, 'type:finding has:packages(id="google chrome@153.0.8010.54")') == [23]     # by CPE
    assert ids(ctx, "type:finding has:packages(pkg:python)") == [20]
    assert ids(ctx, "type:finding has:packages(pkg=git)") == [24]                              # 26 is on a host without Git
    assert ids(ctx, "type:finding pkg:chrome") == [20, 21, 22, 23, 24]   # `pkg:` alone still means "on assets with"


def test_package_relation_counts_equal_their_query_and_open_the_findings_drawer_by_id(ctx):
    out = explore(ctx, tree("type:package"), limit=50)
    for row in out["rows"]:
        for rel in row["relations"]:
            assert rel["count"] == explore(ctx, tree(rel["q"]), extras=False)["total"], (row["title"], rel["rel"])
            if rel["rel"] == "findings" and rel["count"]:
                assert rel["drill"]["entity"] == "findings"
                assert sorted(int(x) for x in rel["drill"]["filters"]["ids"].split(",")) == ids(ctx, rel["q"])


# ---------------------------------------------------------------- the Software register

def test_register_rows_group_versions_and_numbers_equal_explore(ctx):
    reg = software_register(ctx)
    rows = {r["key"]: r for r in reg["rows"]}
    chrome = rows["google chrome"]
    assert [v["version"] for v in chrome["versions"]] == ["153.0.8010.48", "153.0.8010.54"]
    assert chrome["asset_ids"] == ids(ctx, 'type:asset pkg="google chrome"') == [1, 2]
    assert chrome["finding_ids"] == ids(ctx, 'type:finding has:packages(pkg="google chrome")') == [21, 23]
    for v in chrome["versions"]:
        assert v["asset_ids"] == ids(ctx, f'type:asset has:packages(id="{v["id"]}")')
        assert v["finding_ids"] == ids(ctx, f'type:finding has:packages(id="{v["id"]}")')
    assert chrome["publishers"] == ["Google LLC"] and chrome["tracked"] == 1
    assert reg["vuln_basis"].startswith("A vulnerability counts as in this software")


def test_register_hosts_say_how_each_can_be_tracked(ctx):
    rows = {r["key"]: r for r in software_register(ctx)["rows"]}
    hosts = {h["asset_id"]: h for h in rows["google chrome"]["hosts"]}
    assert hosts[2]["tracked_asset_id"] == 9 and hosts[2]["tracked_asset_name"] == "Google Chrome @ pc-02"
    assert hosts[1]["tracked_asset_id"] is None and hosts[1]["software_key"] == "google-chrome"
    vlc = {h["asset_id"]: h for h in rows["vlc media player"]["hosts"]}
    assert vlc[2]["software_key"] is None                         # never identified: the UI shows why it cannot be tracked


def test_register_hides_vulnerabilities_without_the_register_permission(ctx):
    ctx.grants = Grants(False, {"assets:asset_inventory:view"})
    reg = software_register(ctx)
    assert reg["with_vulns"] is False and all(r["finding_ids"] is None for r in reg["rows"])


def test_register_needs_the_inventory_permission(ctx):
    ctx.grants = Grants(False, {"vulnerabilities:vulnerability_register:view"})
    with pytest.raises(PermissionError):
        software_register(ctx)


def test_package_matcher_equals_checking_every_pair():
    """match_packages (inverted indexes) = names_product over every (package, asset, finding) of the same host."""
    names = ["Git", "GitHub CLI", "Node.js", "7-Zip 19.00 (x64)", ".NET Framework 4.8", "Notepad++", "Google Chrome",
             "Microsoft Edge", "Python 3.11.9 (64-bit)", "C++ Redistributable", "Go 1.22", "+++"]
    titles = ["Git Detection", "GitHub CLI Detection", "Node.js < 18 DoS", "7-Zip RCE", "Microsoft .NET Framework update",
              "Notepad++ overflow", "heap overflow", "Python DoS Vulnerability", "C++ runtime", "+++ odd", "nothing", ""]
    cpes = [(), ("cpe:2.3:a:google:chrome:153:*:*:*:*:*:*:*",), ("cpe:/a:microsoft:edge",), ("cpe:/o:microsoft:windows",),
            ("cpe:/a:x:7-zip",), ("cpe:/a:x:+++",)]
    findings = {100 + i: {"id": 100 + i, "title": t, "cpe": list(cpes[i % len(cpes)])} for i, t in enumerate(titles * 2)}
    packages = [{"id": f"p{i}", "title": n, "asset_ids": {1 + i % 3, 2}} for i, n in enumerate(names)]
    on_asset = {a: {f for f in findings if f % 3 == a % 3 or a == 2} for a in (1, 2, 3)}
    brute = {}
    for p in packages:
        hit = {f for a in p["asset_ids"] for f in on_asset[a] if names_product(findings[f], product_of(p["title"]), p["title"])}
        if hit:
            brute[p["id"]] = hit
    assert brute and data.match_packages(packages, on_asset, findings) == brute
