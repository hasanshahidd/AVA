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
