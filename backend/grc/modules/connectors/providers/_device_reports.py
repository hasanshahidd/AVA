"""Extra per-device reports an EDR / SIEM adapter reads beside its device list (the Defender pattern:
providers/defender.py `_by_machine`), shared by the EDR and SIEM adapters.

A report is optional: a missing permission / licence / endpoint is noted in `adapter.read_notes[what]`
("not read: <why>") and the assets keep what they hold. An empty software / CVE report is never read as
"nothing installed / nothing open". Rows whose device the device list does not hold are counted in
`adapter.unmatched[what]` (the sync history shows them), never dropped silently.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from ..base import SYNC_LIMITS

logger = logging.getLogger(__name__)

_RETRY_STATUSES = (429, 503)
_MAX_RETRY_WAIT = 60.0


def start(adapter) -> None:
    """Fresh notes for one device read."""
    adapter.read_notes, adapter.unmatched = {}, {}


def optional_report(adapter, what: str, read: Callable[[], List[Any]], *, kind: Optional[str] = None,
                    empty_is_unknown: bool = True) -> Optional[List[Any]]:
    """rows of an optional report, or None when it could not be read (or answered empty, for a list that
    is never really empty). `kind` = the SYNC_LIMITS key whose limit marks the read as cut short."""
    notes = adapter.__dict__.setdefault("read_notes", {})
    try:
        rows = read()
    except Exception as exc:  # noqa: BLE001 - an optional report never fails the device sync
        logger.warning("%s %s not read: %s", getattr(adapter, "provider", "?"), what, exc)
        notes[what] = f"not read: {str(exc)[:200]}"
        return None
    if not rows and empty_is_unknown:
        notes[what] = "empty: kept what the assets hold"
        return None
    notes[what] = "truncated" if kind and len(rows) >= SYNC_LIMITS[kind] else f"{len(rows)} rows"
    return rows


def group(rows: Optional[Iterable[Dict[str, Any]]], key: Callable[[Dict[str, Any]], Any]) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows or ():
        k = key(r)
        if k not in (None, ""):
            out.setdefault(str(k), []).append(r)
    return out


def count_unmatched(adapter, what: str, grouped: Optional[Dict[str, Any]], known: Iterable[str]) -> None:
    """Report rows keyed by a device the device list does not hold: counted (devices), never silently lost."""
    if not grouped:
        return
    known = set(known)
    n = sum(1 for k in grouped if k not in known)
    if n:
        adapter.__dict__.setdefault("unmatched", {})[what] = n


def truncated(adapter, what: str) -> bool:
    return (getattr(adapter, "read_notes", None) or {}).get(what) == "truncated"


class Throttle:
    """At most `per_minute` calls a minute across threads (vendor rate limits)."""

    def __init__(self, per_minute: float):
        self._gap, self._next, self._lock = 60.0 / per_minute, 0.0, threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = self._next - now
            self._next = max(now, self._next) + self._gap
        if delay > 0:
            time.sleep(delay)


# Per-item vendor calls (one per device / app / name) one sync may spend on one report. The worker and the 2 GB
# box are shared, so a big tenant's per-item reads go round over several syncs instead of one long one.
ITEM_SECONDS = 300.0


class Rotation:
    """One sync's share of a per-item read: the items sorted by key, starting after the one the last sync
    stopped at (`cursors[what]`), wrapping round, until `seconds` or `max_items` is spent (at least one item is
    always read). Iterate it; an item counts as read once the loop asks for the next one (or ends), so a loop that
    breaks on a rate limit re-reads that item next time. Then finish(): it stores where the next sync continues
    and returns the sync-history note ("read N of M this sync; the rest follow next sync"), None when all were read."""

    def __init__(self, cursors: Dict[str, Any], what: str, items: Iterable[Any], key: Callable[[Any], Any],
                 *, seconds: float = ITEM_SECONDS, max_items: Optional[int] = None):
        self.cursors, self.what, self.key = cursors, what, lambda i: str(key(i))
        order = sorted(items, key=self.key)
        after = cursors.get(what)
        start = next((n for n, i in enumerate(order) if self.key(i) > str(after)), 0) if after is not None else 0
        self.order, self.seconds, self.max_items, self.done = order[start:] + order[:start], seconds, max_items, 0

    def __iter__(self):
        deadline = time.monotonic() + self.seconds
        for n, item in enumerate(self.order):
            if n and (time.monotonic() >= deadline or (self.max_items is not None and n >= self.max_items)):
                return
            yield item
            self.done = n + 1

    @property
    def read_keys(self) -> set:
        return {self.key(i) for i in self.order[:self.done]}

    def finish(self) -> Optional[str]:
        total = len(self.order)
        if self.done >= total:
            self.cursors.pop(self.what, None)
            return None
        if self.done:
            self.cursors[self.what] = self.key(self.order[self.done - 1])
        return f"read {self.done} of {total} this sync; the rest follow next sync"


def rotation(adapter, what: str, items: Iterable[Any], key: Callable[[Any], Any], **kw: Any) -> Rotation:
    """A Rotation over the adapter's cursors (the sync runner loads and stores them between syncs)."""
    return Rotation(adapter.__dict__.setdefault("cursors", {}), what, items, key, **kw)


def finish(adapter, rot: Rotation) -> bool:
    """Store the cursor, note a partial read on read_notes[what]; True when every item was read."""
    note = rot.finish()
    if note:
        adapter.__dict__.setdefault("read_notes", {})[rot.what] = note
    return note is None


def with_retry(call: Callable[[], Any], tries: int = 4) -> Any:
    """call() -> response; a 429 / 503 is retried after the vendor's Retry-After (else 2, 4, 8 s)."""
    resp = call()
    for attempt in range(tries - 1):
        if getattr(resp, "status_code", 200) not in _RETRY_STATUSES:
            return resp
        try:
            wait = float((getattr(resp, "headers", None) or {}).get("Retry-After") or 2 ** (attempt + 1))
        except (TypeError, ValueError):
            wait = 2.0 ** (attempt + 1)
        time.sleep(min(max(wait, 0.0), _MAX_RETRY_WAIT))
        resp = call()
    return resp


_SEV = {"critical": "critical", "high": "high", "important": "high", "medium": "medium", "moderate": "medium",
        "low": "low", "none": "info", "informational": "info", "info": "info", "unknown": "info"}


def sev(word: Any) -> str:
    return _SEV.get(str(word or "").strip().lower(), "info")


def cve(cve_id: Any, *, software: Any = None, vendor: Any = None, version: Any = None, severity: Any = None,
        cvss: Any = None, exploitability: Any = None, fix: Any = None, first_seen: Any = None) -> Dict[str, Any]:
    """One open CVE in the shape write_connector_vulns reads (the Defender `_cve` shape). Severity follows the
    register's rule: the CVSS score first, then the vendor's own word."""
    from grc.modules.pentest.dedup_tables import severity_from_cvss
    try:
        score = float(cvss) if cvss not in (None, "") else None
    except (TypeError, ValueError):
        score = None
    return {"cve": str(cve_id or "").strip(), "software": str(software or ""), "vendor": str(vendor or ""),
            "version": str(version or ""), "severity": (severity_from_cvss(score) if score is not None else None)
            or sev(severity), "cvss": score, "exploitability": exploitability, "fix": fix, "first_seen": first_seen}


def cve_summary(cves: Optional[List[Dict[str, Any]]]) -> Optional[Dict[str, int]]:
    """Counts kept on the connector's own record (its page shows them; the register holds the rows)."""
    if cves is None:
        return None
    by = lambda s: sum(1 for c in cves if c.get("severity") == s)  # noqa: E731
    return {"open_cves": len(cves), "critical_cves": by("critical"), "high_cves": by("high"),
            "medium_cves": by("medium"), "low_cves": by("low")}


def program(name: Any, version: Any, vendor: Any, source: str, **extra: Any) -> Dict[str, Any]:
    """An installed program in the host agent's inventory shape."""
    return {"name": str(name or "").strip(), "version": str(version).strip() if version not in (None, "") else None,
            "vendor": str(vendor).strip() if vendor not in (None, "") else None, "source": source,
            **{k: v for k, v in extra.items() if v not in (None, "", [])}}


def antivirus(name: str, enabled: Optional[bool], up_to_date: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    """One entry of the agent's platform_properties.security_products.antivirus list (SecurityCenter2 shape);
    None when the vendor does not say whether its antivirus is on (never guessed)."""
    if enabled is None:
        return None
    return {"security_products": {"antivirus": [{"name": name, "enabled": bool(enabled),
                                                 **({"up_to_date": bool(up_to_date)} if up_to_date is not None else {})}]}}


def hotfixes(ids: Iterable[Any]) -> Dict[str, Any]:
    """The agent's platform_properties.windows_update block from a list of installed KB ids (no install dates)."""
    kbs = sorted({str(i).strip() for i in ids if str(i or "").strip()})
    return {"hotfix_count": len(kbs), "installed_hotfixes": [{"id": k} for k in kbs]}
