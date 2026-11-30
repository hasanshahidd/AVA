"""The per-asset "fa" (formally assessed) tag behind the overview's "Not formally assessed" drill:
only an APPROVED criticality assessment counts, it counts for the whole roll-up unit (a domain and its
subdomains are one asset), and tagging never replaces the tags an asset already has."""
import json
from types import SimpleNamespace

from grc.modules.it_assets.asset_rollup import mark_formally_assessed


def _ext(i, name):
    return SimpleNamespace(id=i, name=name, host_name=name, fqdn=name, internet_facing=True, origin_source="easm", last_seen_source="external")


def _int(i, name):
    return SimpleNamespace(id=i, name=name, host_name=name, fqdn=None, internet_facing=False, origin_source="connect", last_seen_source="agent")


ASSETS = [_ext(1, "example.com"), _ext(2, "www.example.com"), _ext(3, "other.org"), _int(4, "pc-1"), _int(5, "pc-2")]


def test_only_an_approved_assessment_counts():
    tags = {}
    mark_formally_assessed(ASSETS, [(3, "draft"), (4, "approved"), (5, "business_owner_review"), (None, "approved")], tags)
    assert tags[4]["fa"] is True
    assert tags[3]["fa"] is False and tags[5]["fa"] is False     # draft / in review are not formal
    assert tags[1]["fa"] is False                                # no assessment at all


def test_an_approved_name_covers_its_whole_domain_but_not_other_units():
    tags = {}
    mark_formally_assessed(ASSETS, [(2, "approved")], tags)
    assert tags[1]["fa"] is True and tags[2]["fa"] is True       # apex and subdomain are one asset
    assert tags[3]["fa"] is False and tags[4]["fa"] is False


def test_tagging_keeps_existing_tags_and_adds_no_second_key_per_asset():
    # the regression: writing under str(id) made a second JSON key per asset that replaced its other tags
    tags = {a.id: {"side": "external", "cap": True} for a in ASSETS}
    mark_formally_assessed(ASSETS, [(4, "approved")], tags)
    assert set(tags) == {a.id for a in ASSETS}
    assert tags[4] == {"side": "external", "cap": True, "fa": True}
    wire = json.loads(json.dumps(tags))                          # what the browser receives
    assert len(wire) == len(ASSETS) and wire["1"]["side"] == "external" and wire["1"]["fa"] is False
