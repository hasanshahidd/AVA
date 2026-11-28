"""fleet_cis.scores is the drill membership of the fleet CIS card: every scored asset's own score,
and the bands / scanned / unscanned counts on the card are counted from exactly those assets."""
from types import SimpleNamespace

from grc.modules.it_assets.scoring import fleet_cis_rollup

ASSETS = [SimpleNamespace(id=i, name=f"host-{i}", criticality="high") for i in (1, 2, 3, 4)]
LATEST = {
    1: {"r1": "passed", "r2": "passed", "r3": "passed", "r4": "failed"},   # 75.0 -> good
    2: {"r1": "failed", "r2": "failed", "r3": "passed", "r4": "error"},    # 33.3 -> poor (error is not definitive)
    3: {"r1": "error", "r2": "not_applicable"},                            # no definitive check -> not scored
}


def test_scores_hold_every_scored_asset_and_only_those():
    out = fleet_cis_rollup(LATEST, ASSETS)
    assert out["scores"] == {"1": 75.0, "2": 33.3}


def test_card_counts_equal_their_drill_membership():
    out = fleet_cis_rollup(LATEST, ASSETS)
    assert out["scanned"] == len(out["scores"]) == 2
    assert out["unscanned"] == len(ASSETS) - 2
    assert sum(out["bands"].values()) == len(out["scores"])
    assert out["bands"] == {"excellent": 0, "good": 1, "fair": 0, "poor": 1}
    assert [w["id"] for w in out["worst"]] == [2, 1]
    assert out["avg"] == 54.1 or out["avg"] == 54.2


def test_no_scans_means_no_scores():
    out = fleet_cis_rollup({}, ASSETS)
    assert out["scores"] == {} and out["scanned"] == 0 and out["avg"] is None and out["unscanned"] == 4
