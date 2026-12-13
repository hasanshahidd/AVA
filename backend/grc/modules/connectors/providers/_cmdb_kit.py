"""Shared bits of the CMDB connectors' extra reports (installed software, relationships, warranty / contracts).

An extra report is optional: a tenant may lack the permission, module or licence for it. It never fails the CI
import; what happened is noted on `adapter.read_notes` (shown in the sync history as details["extra_reads"]), and
rows that name no CI of this import are counted on `adapter.unmatched` (details["unmatched"]), never dropped
silently. A failed, empty or cut-off report returns None, so every asset keeps what it already holds (owner rule:
an empty / failed / cut-off read changes nothing).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from ..base import SYNC_LIMITS

logger = logging.getLogger(__name__)

# Rows of one fleet-wide extra report (software installs, relationships, contracts): the software export limit.
EXTRA_ROWS = SYNC_LIMITS["software"]
_RETRY_429 = 3          # a rate-limited page is retried this many times, after the vendor's Retry-After
_MAX_WAIT = 60.0


def start(adapter) -> None:
    """Reset the notes of the previous run (an adapter instance can be reused)."""
    adapter.read_notes, adapter.unmatched = {}, {}


def extra_read(adapter, what: str, fn: Callable[[], List[Any]], limit: int = EXTRA_ROWS) -> Optional[List[Any]]:
    """The rows of an optional report, or None when it was refused, empty or cut off at `limit`."""
    notes = adapter.__dict__.setdefault("read_notes", {})
    try:
        rows = fn()
    except Exception as exc:  # noqa: BLE001 - an optional report never fails the CI import
        logger.warning("%s %s not read: %s", getattr(adapter, "provider", "cmdb"), what, exc)
        notes[what] = f"not read: {str(exc)[:200]}"
        return None
    if not rows:
        notes[what] = "empty: kept what the assets hold"
        return None
    if len(rows) >= limit:
        notes[what] = f"truncated at {limit} rows: kept what the assets hold"
        return None
    notes[what] = f"{len(rows)} rows"
    return rows


def unmatched(adapter, what: str, n: int) -> None:
    if n:
        adapter.__dict__.setdefault("unmatched", {})[what] = n


def group(rows: Iterable[Dict[str, Any]], key: Callable[[Dict[str, Any]], Any], known: set, adapter,
          what: str) -> Dict[str, List[Dict[str, Any]]]:
    """{CI id: rows} for the rows naming a CI of this import; the others are counted as unmatched."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    missed = 0
    for r in rows:
        k = key(r)
        k = None if k in (None, "") else str(k)
        if k in known:
            out.setdefault(k, []).append(r)
        else:
            missed += 1
    unmatched(adapter, what, missed)
    return out


def program(name: Any, version: Any = None, publisher: Any = None, source: str = "cmdb") -> Optional[Dict[str, Any]]:
    """One installed program in the host agent's inventory shape (detected_software_json: name, version,
    publisher), so the CMDB's list reads like the agent's. None for a row with no name."""
    text = str(name or "").strip()
    if not text:
        return None
    pub = str(publisher or "").strip() or None
    return {"name": text, "version": (str(version).strip() or None) if version not in (None, "") else None,
            "publisher": pub, "vendor": pub, "source": source}


def programs(rows: Optional[List[Dict[str, Any]]], fn) -> Optional[List[Dict[str, Any]]]:
    """Rows -> agent-shape programs (None stays None: not read)."""
    if rows is None:
        return None
    return [p for p in (fn(r) for r in rows) if p]


def get_retry(call: Callable[[], Any]):
    """Run one HTTP call; a 429 is retried after the vendor's Retry-After (capped), a few times."""
    resp = call()
    for _ in range(_RETRY_429):
        if getattr(resp, "status_code", None) != 429:
            break
        try:
            wait = min(float((resp.headers or {}).get("Retry-After") or 5), _MAX_WAIT)
        except (TypeError, ValueError):
            wait = 5.0
        time.sleep(wait)
        resp = call()
    return resp
