"""A CIS score that rests on under 10% of an asset's rules is flagged provisional."""
from grc.modules.it_assets.scoring import low_cis_coverage


def test_two_manual_passes_out_of_564_rules_is_provisional():
    assert low_cis_coverage(2, 564) is True


def test_a_tenth_or_more_assessed_is_not_provisional():
    assert low_cis_coverage(57, 564) is False
    assert low_cis_coverage(564, 564) is False


def test_nothing_assessed_or_unknown_rule_total_is_not_flagged():
    assert low_cis_coverage(0, 564) is False
    assert low_cis_coverage(5, 0) is False
