"""build_gaps: the drawer of an inventory-score section lists exactly the assets failing its checks."""
from types import SimpleNamespace as A

from grc.modules.it_assets.inventory_gaps import build_gaps


def _assets():
    return [
        A(id=1, name="web-1", owner_id=7, asset_type="server", criticality="high"),
        A(id=2, name="db-1", owner_id=None, asset_type=None, criticality=None),
        A(id=3, name=None, host_name="h3", owner_id=None, asset_type="workstation", criticality="low"),
    ]


def test_failing_count_equals_denominator_minus_numerator():
    assets = _assets()
    has_owner = lambda a: bool(a.owner_id)
    gaps = build_gaps(assets, {"hygiene": [("No owner", lambda a: not has_owner(a))]})
    # the metric "Owner assigned" counts sum(has_owner) of len(assets); the drawer holds the rest
    assert len(gaps["hygiene"]) == len(assets) - sum(1 for a in assets if has_owner(a)) == 2
    assert {r["id"] for r in gaps["hygiene"]} == {2, 3}


def test_reasons_per_asset_and_union():
    gaps = build_gaps(_assets(), {
        "hygiene": [("No owner", lambda a: not a.owner_id), ("No asset type", lambda a: not a.asset_type)],
        "criticality": [("Not in a criticality tier", lambda a: not a.criticality)],
    })
    by_id = {r["id"]: r for r in gaps["hygiene"]}
    assert by_id[2]["reasons"] == ["No owner", "No asset type"]
    assert by_id[3]["name"] == "h3"                       # name falls back to the host name
    assert [r["id"] for r in gaps["criticality"]] == [2]
    all_ = {r["id"]: r["reasons"] for r in gaps["all"]}
    assert all_ == {2: ["No owner", "No asset type", "Not in a criticality tier"], 3: ["No owner"]}


def test_a_failing_predicate_never_breaks_the_scorecard():
    gaps = build_gaps(_assets(), {"scan": [("Boom", lambda a: 1 / 0)]})
    assert gaps["scan"] == [] and gaps["all"] == []
