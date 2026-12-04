"""Shared plumbing for every health-check engine (Postgres, SQL Server, MySQL, Oracle, MongoDB,
Redis, SNMP, endpoints).

An engine module exposes:
  connect(creds) -> target          read-only session / client; target.close() is called after
  run_checks(target, overrides)     -> list of result rows (use run_catalogue)
  CHECKS                            {key: (label, unit, fn, default_thresholds)}
  settings(target) -> {name: value} optional: configuration snapshot for change tracking
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

Result = Tuple[str, Any, Dict[str, Any]]
Catalogue = Dict[str, Tuple[str, str, Callable, Dict[str, float]]]

# Names that may carry secrets in a settings snapshot (Redis requirepass, MySQL ..._password, Postgres
# primary_conninfo / archive_command with embedded passwords ...), and values that embed one.
_SECRET = re.compile(r"pass|secret|auth|key|token|credential|conninfo|_command|dsn|connection_string", re.I)
_SECRET_VALUE = re.compile(r"password\s*=|pwd\s*=|://[^/\s:@]+:[^@\s]+@", re.I)


def level(value: float, th: Dict[str, float]) -> str:
    """Higher is worse."""
    if value >= th["crit"]:
        return "crit"
    return "warn" if value >= th["warn"] else "ok"


def level_low(value: float, th: Dict[str, float]) -> str:
    """Lower is worse (days left, free space)."""
    if value <= th["crit"]:
        return "crit"
    return "warn" if value <= th["warn"] else "ok"


def mask(sql: Optional[str], limit: int = 300) -> Optional[str]:
    """Replace string and number literals with ? so stored query text never carries customer data."""
    if not sql:
        return sql
    s = re.sub(r"\$(\w*)\$.*?\$\1\$", "?", sql, flags=re.S)           # Postgres $$...$$ / $tag$...$tag$
    s = re.sub(r"'(?:''|\\.|[^'\\])*'", "?", s, flags=re.S)           # '...' with '' and \' escapes
    s = re.sub(r'"(?:""|\\.|[^"\\])*"', _dq, s, flags=re.S)           # MySQL "..." strings (not identifiers)
    s = re.sub(r"'.*$", "?", s, flags=re.S)                           # unterminated literal (truncated text)
    s = re.sub(r"\b0x[0-9a-f]+\b", "?", s, flags=re.I)                # hex / binary literals
    s = re.sub(r"(?<![\w$@#.])\d+(?:\.\d+)?(?:e[+-]?\d+)?\b", "?", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


def _dq(m: "re.Match") -> str:
    """A double-quoted identifier ("Orders", "my_table") stays; anything else is a MySQL string literal."""
    body = m.group(0)[1:-1]
    return m.group(0) if re.fullmatch(r"[A-Za-z_][\w$]*", body) else "?"


def denied(exc: Exception) -> bool:
    from grc.modules.asset_discovery.services.platform_collectors.status import PERMISSION_DENIED, classify_error
    return classify_error(exc) == PERMISSION_DENIED


def run_catalogue(catalogue: Catalogue, arg: Any, overrides: Optional[Dict[str, Dict[str, float]]],
                  grant_hint: str = "") -> List[Dict[str, Any]]:
    """Run every check; one failing check never stops the others. A missing grant is n_a, not error."""
    out = []
    for key, (label, unit, fn, defaults) in catalogue.items():
        th = {**defaults, **((overrides or {}).get(key) or {})}
        row: Dict[str, Any] = {"key": key, "label": label, "unit": unit, "thresholds": th}
        try:
            status, value, detail = fn(arg, th)
            row.update(status=status, value=value, detail=detail)
        except Exception as exc:  # noqa: BLE001
            is_denied = denied(exc)
            note = ((grant_hint + ": ") if is_denied and grant_hint else "") + str(exc).strip()[:300]
            # denied=True means "could not look", never "healthy": findings must not resolve on a lost grant
            row.update(status="n_a" if is_denied else "error", value=None,
                       detail={"note": note, **({"denied": True} if is_denied else {})})
        out.append(row)
    return out


def clean_settings(snapshot: Dict[str, Any]) -> Dict[str, str]:
    """Stringify and drop anything that looks like a secret."""
    return {str(k): ("" if v is None else str(v))[:500] for k, v in snapshot.items()
            if not _SECRET.search(str(k)) and not _SECRET_VALUE.search(str(v or ""))}


def config_changes(current: Optional[Dict[str, str]], previous: Optional[Dict[str, str]],
                   key: str = "config_changes", label: str = "Configuration changes since last check") -> Dict[str, Any]:
    """Result row comparing two snapshots (DBA Dash style change tracking): settings, or schema objects."""
    row: Dict[str, Any] = {"key": key, "label": label, "unit": "changes", "thresholds": {}}
    if current is None:
        return {**row, "status": "n_a", "value": None, "detail": {"note": "could not be read"}}
    if previous is None:
        return {**row, "status": "ok", "value": 0, "detail": {"note": "baseline recorded", "_snapshot": current}}
    changes = [{"setting": k, "before": previous.get(k), "after": current.get(k)}
               for k in sorted(set(current) | set(previous)) if current.get(k) != previous.get(k)]
    return {**row, "status": "warn" if changes else "ok", "value": len(changes),
            "detail": {"changes": changes[:100], "_snapshot": current}}


def sql_target(conn, cursor_setup: Optional[str] = None):
    """Wrap a DB-API connection as q(sql, params=None) -> rows, with .close()."""
    cur = conn.cursor()
    if cursor_setup:
        cur.execute(cursor_setup)

    class Q:
        def __call__(self, sql: str, params=None):
            if params:
                cur.execute(sql, params)
            else:
                cur.execute(sql)
            return cur.fetchall()

        def close(self):
            conn.close()

        raw = conn
    return Q()
