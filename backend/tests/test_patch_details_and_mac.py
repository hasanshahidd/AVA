"""kb_details: KB number parsing (the endpoint input guard)."""
from grc.modules.sbp_inventory.kb_details import kb_number


def test_kb_number_accepts_the_usual_spellings():
    assert kb_number("KB5034763") == kb_number("kb 5034763") == kb_number(" 5034763 ") == "5034763"


def test_kb_number_rejects_anything_else():
    for bad in ("KB12", "x; drop table", "KB5034763'", "", None):
        assert kb_number(bad) == ""


def test_primary_mac_is_one_format_on_both_paths():
    from grc.modules.compliance_plugins.services.agentless_inventory import _clean_hw
    from grc.routers.agents_router import _routed_mac
    assert _clean_hw({"primary_mac": "00-93-37-1A-29-F3"})["primary_mac"] == "00:93:37:1a:29:f3"
    assert "primary_mac" not in _clean_hw({"primary_mac": "garbage"})
    net = {"data": [{"mac": "00:93:37:1A:29:F7", "gateway": [None]}, {"mac": "00:93:37:1A:29:F3", "gateway": ["192.168.1.1"]}]}
    assert _routed_mac(net) == "00:93:37:1a:29:f3"
    assert _routed_mac({"data": [{"mac": "00:93:37:1A:29:F7", "gateway": [None]}]}) is None


def test_microsoft_template_sentences_are_not_patch_notes():
    from grc.modules.sbp_inventory.kb_details import _BOILERPLATE
    assert _BOILERPLATE.search("The following summary outlines key issues addressed by this update. Also, included are new features.")
    assert not _BOILERPLATE.search("Addresses an issue with Canadian time zone settings where the wrong daylight saving rule applied.")


def test_old_posture_gets_category_items_on_read_without_losing_fields():
    from grc.routers.assets_router import _posture_with_items
    old = {"has_antivirus": True, "categories": {"database": 1}}
    got = _posture_with_items(old, [{"name": "PostgreSQL 18"}])
    assert got["has_antivirus"] is True and "category_items" in got and "category_items" not in old
    assert _posture_with_items(None, [{"name": "x"}]) is None
    assert _posture_with_items(old, []) is old


def test_support_article_change_lines_and_the_update_it_builds_on():
    from grc.modules.sbp_inventory.kb_details import parse_support_html
    body = """<html><head><title>December 10, 2026—KB5143579 (OS Builds 26200.10251) | Microsoft</title></head><body>
    <h2>Improvements</h2>
    <p>This security update contains fixes and quality improvements from KB5135566 (released December 8, 2026).</p>
    <li>Windows 11, version 24H2</li>
    <p>The following summary outlines key issues addressed by this update.</p>
    <li>[Printing] This update addresses an issue where printing might fail for zero-size images.</li>
    <p>[Printing] This update addresses an issue where printing might fail for zero-size images.</p>
    <h2>Known issues in this update</h2><li>[Bluetooth] Not a change of this update, a known issue listed later.</li>
    </body></html>"""
    d = parse_support_html(body, "5143579")
    assert d["title"].startswith("December 10, 2026") and d["from_kb"] == "KB5135566"
    assert d["changes"] == [{"area": "Printing", "text": "This update addresses an issue where printing might fail for zero-size images."}]
    assert parse_support_html("<html>no kb here</html>", "5143579") == {}


def test_update_history_is_one_section_of_the_shared_probe_and_fits_winrm():
    """Agent and agentless run the same _WIN_DEEP_PS, so the history lands the same on both paths."""
    from grc.modules.compliance_plugins.services.agentless_inventory import (
        _WIN_DEEP_PS, _win_deep_batches, _parse_deep_windows)
    assert "$out.update_history = S {" in _WIN_DEEP_PS and "QueryHistory" in _WIN_DEEP_PS
    batches = _win_deep_batches()
    assert sum("$out.update_history" in b for b in batches) == 1
    assert max(len(b) for b in batches) <= 2400
    got = _parse_deep_windows('{"update_history": {"data": {"packages": {"KB5143579": "RollupFix"}, '
                              '"history": [{"kb": "KB5135000", "title": "2026-11 Critical Update (KB5135000)", "result": 2}]}, "error": null}}')
    assert got["update_history"]["data"]["history"][0]["title"].startswith("2026-11 Critical Update")


def test_catalog_hits_counts_result_rows_not_cells():
    """The catalog link is shown only when the Update Catalog actually lists the KB (it says 'no results' otherwise)."""
    from grc.modules.sbp_inventory.kb_details import catalog_hits
    g1, g2 = "21f05e97-4133-4f14-bfd3-38ba3aeb9759", "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
    page = (f'<tr id="{g1}_R0"><td id="{g1}_C0_R0"></td><td id="{g1}_C1_R0"></td></tr>'
            f'<tr id="{g2}_R1"><td id="{g2}_C0_R1"></td></tr>')
    assert catalog_hits(page) == 2
    assert catalog_hits("<span>We did not find any results for KB5135565</span>") == 0
    assert catalog_hits("") == 0
