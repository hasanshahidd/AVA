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
