"""Rule-library search: the whitelists and the parsing behind GET /compliance-plugins/rule-search.

Pure (no DB): every field name that reaches the query is taken from these tables, never from input.
"""
from __future__ import annotations

SEARCH_FIELDS = ("rule_id", "title", "benchmark", "section_path", "description")
DEFAULT_SEARCH_FIELDS = ("rule_id", "title", "benchmark", "section_path")
SORT_FIELDS = ("benchmark", "rule_id", "title", "severity", "level", "runner_type")
GROUP_FIELDS = ("benchmark", "severity", "level", "runner_type", "assessment_status")
SEVERITIES = ("critical", "high", "medium", "low", "info")
MAX_LIMIT = 200


def split_csv(raw: str | None, allowed: tuple[str, ...] | None = None, max_items: int = 50) -> list[str]:
    """'a, b,,c' -> ['a', 'b', 'c']; values outside `allowed` raise ValueError."""
    out: list[str] = []
    for part in (raw or "").split(","):
        v = part.strip()
        if not v or v in out:
            continue
        if allowed is not None and v not in allowed:
            raise ValueError(f"'{v}' is not one of: {', '.join(allowed)}")
        out.append(v)
    if len(out) > max_items:
        raise ValueError(f"at most {max_items} values")
    return out


def parse_sort(raw: str | None) -> tuple[str, bool]:
    """'-severity' -> ('severity', True). Unknown keys raise ValueError. Default: benchmark ascending."""
    s = (raw or "benchmark").strip()
    desc = s.startswith("-")
    key = s[1:] if desc else s
    if key not in SORT_FIELDS:
        raise ValueError(f"sort must be one of: {', '.join(SORT_FIELDS)} (prefix '-' for descending)")
    return key, desc


def like_pattern(q: str | None) -> str | None:
    """Text -> an ILIKE pattern with %, _ and \\ escaped (use with escape='\\\\'). None when there is no text."""
    t = (q or "").strip()[:200]
    if not t:
        return None
    return "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# Library-tree families (the CIS library's category tiles). A rule's family is the family of the OS-registry entry
# named by the LAST key of its os_keys (the key the library tree files its benchmark under); a rule whose key is not
# in the registry is "other" (the tree's "Other / unclassified"). Only rules with a benchmark sit in the tree.
CATEGORIES = ("windows", "linux", "macos", "cisco", "cloud", "container", "db", "network", "app", "unix",
              "hypervisor", "endpoint", "other")
_FAMILY_OF_RULE = (
    "(SELECT v.family FROM grc_os_versions v WHERE v.normalized_key = "
    "(CASE WHEN jsonb_typeof(CAST(grc_compliance_plugins.os_keys AS jsonb)) = 'array' "
    "THEN CAST(grc_compliance_plugins.os_keys AS jsonb) ->> -1 END) ORDER BY v.family DESC LIMIT 1)"
)


def category_clause(cats: list[str]):
    """Whitelisted category list -> a SQL condition on grc_compliance_plugins (values bound, never inlined)."""
    from sqlalchemy import bindparam, text
    bad = [c for c in cats if c not in CATEGORIES]
    if bad or not cats:
        raise ValueError(f"category must be one of: {', '.join(CATEGORIES)}")
    named = [c for c in cats if c != "other"]
    parts = []
    if named:
        parts.append(f"{_FAMILY_OF_RULE} IN :cis_cats")
    if "other" in cats:
        parts.append(f"{_FAMILY_OF_RULE} IS NULL")
    clause = text(f"grc_compliance_plugins.benchmark IS NOT NULL AND ({' OR '.join(parts)})")
    return clause.bindparams(bindparam("cis_cats", value=named, expanding=True)) if named else clause
