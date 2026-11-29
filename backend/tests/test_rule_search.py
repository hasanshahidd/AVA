"""Whitelists and parsing behind GET /compliance-plugins/rule-search (pure, no DB)."""
import pytest

from grc.modules.compliance_plugins.services import rule_search as rs


def test_split_csv_trims_dedupes_and_whitelists():
    assert rs.split_csv(" title, rule_id,,title ", rs.SEARCH_FIELDS) == ["title", "rule_id"]
    assert rs.split_csv(None) == []
    with pytest.raises(ValueError):
        rs.split_csv("title,password_hash", rs.SEARCH_FIELDS)


def test_sort_is_whitelisted():
    assert rs.parse_sort(None) == ("benchmark", False)
    assert rs.parse_sort("-severity") == ("severity", True)
    for bad in ("check_definition", "id; drop table x", "-"):
        with pytest.raises(ValueError):
            rs.parse_sort(bad)


def test_like_pattern_escapes_wildcards():
    assert rs.like_pattern("  ") is None
    assert rs.like_pattern("100%_a\\b") == "%100\\%\\_a\\\\b%"
    assert len(rs.like_pattern("x" * 500)) == 202


def test_every_whitelisted_field_is_a_real_column():
    from grc.models import CompliancePlugin
    for f in set(rs.SEARCH_FIELDS) | set(rs.SORT_FIELDS) | set(rs.GROUP_FIELDS):
        assert hasattr(CompliancePlugin, f), f


def test_category_is_whitelisted_and_bound():
    from sqlalchemy.dialects import postgresql
    assert rs.split_csv("linux,other", rs.CATEGORIES) == ["linux", "other"]
    for bad in ("linux'; drop table x;--", "LINUX", "family::linux"):
        with pytest.raises(ValueError):
            rs.split_csv(bad, rs.CATEGORIES)
    with pytest.raises(ValueError):
        rs.category_clause([])
    sql = str(rs.category_clause(["linux", "windows"]).compile(dialect=postgresql.dialect()))
    assert "IN (__[POSTCOMPILE_cis_cats])" in sql and "linux" not in sql   # values are bound, never inlined
    assert "IS NULL" not in sql.split("benchmark IS NOT NULL")[1]


def test_category_other_is_the_unregistered_bucket():
    from sqlalchemy.dialects import postgresql
    only_other = str(rs.category_clause(["other"]).compile(dialect=postgresql.dialect()))
    assert "IS NULL" in only_other and "cis_cats" not in only_other
    both = str(rs.category_clause(["cloud", "other"]).compile(dialect=postgresql.dialect()))
    assert " OR " in both and "cis_cats" in both
