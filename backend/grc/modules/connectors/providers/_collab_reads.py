"""Optional reads shared by the collaboration and transcription connectors.

A read the token's plan / permission does not allow never fails the sync: it is recorded in
`adapter.read_notes` ("not read: <why>"), which the sync history shows under details["extra_reads"].
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, Optional

from ..base import SYNC_LIMITS


def optional(notes: Dict[str, str], what: str, fn: Callable[[], Any], default: Any = None) -> Any:
    """`fn()`; on any failure note why it was not read and return `default`."""
    try:
        out = fn()
    except Exception as exc:  # noqa: BLE001 - a missing scope / plan is a note, never a failed sync
        notes[what] = f"not read: {str(exc)[:200]}"
        return default
    if isinstance(out, list):
        notes[what] = "truncated" if len(out) >= SYNC_LIMITS["events"] else f"{len(out)} rows"
    else:
        notes[what] = "read"
    return out


def without(record: Any, drop: Iterable[str]) -> Any:
    """The record minus the named top-level keys (transcript text, personal data, secrets)."""
    if not isinstance(record, dict):
        return record
    gone = set(drop)
    return {k: v for k, v in record.items() if k not in gone}


def pages(fetch: Callable[[Optional[Any]], tuple], limit: Optional[int] = None) -> list:
    """Every row of a paged report: `fetch(cursor)` -> (rows, next_cursor). Stops at the central
    SYNC_LIMITS["events"] cap (the caller's note says "truncated"), or when the vendor has no next page."""
    limit = limit or SYNC_LIMITS["events"]
    rows: list = []
    cursor, seen = None, set()
    while len(rows) < limit:
        got, cursor = fetch(cursor)
        rows.extend(r for r in got or [] if isinstance(r, dict))
        if not got or not cursor or cursor in seen:
            break
        seen.add(cursor)
    return rows[:limit]
