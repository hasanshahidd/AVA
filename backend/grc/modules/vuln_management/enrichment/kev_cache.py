"""CISA KEV (Known Exploited Vulnerabilities) catalogue.

The KEV catalogue is a small JSON file (~1 MB, ~1,200 entries) published
daily by CISA. We fetch it once per process and keep it in memory. The
daily Celery refresh task calls `refresh_kev_cache()` to re-pull. The
lookup itself is just a dict.get(), so per-CVE lookups are free.

When CISA cannot be reached, the last download or the CVE data bundle is
used (see threat_feeds.py). With neither, the cache stays empty and
`is_kev()` returns False: check `kev_cache_status()["loaded"]` before
reading that as "not exploited".
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Dict, Optional

from . import threat_feeds

logger = logging.getLogger(__name__)

# Module-level cache. Keyed by uppercase CVE-ID. Empty dict on cold start
# until the first successful refresh; we explicitly trigger a refresh on
# first access via `_ensure_loaded()`.
_kev_lock = threading.Lock()
_kev_data: Dict[str, dict] = {}
_kev_last_loaded: Optional[datetime] = None
_kev_checked_at: Optional[float] = None
_RELOAD_AFTER = 24 * 3600
_RETRY_AFTER = 3600                       # while an older copy is in use, or nothing at all
_kev_copy_date: Optional[str] = None      # set when the download failed and an older copy is in use


def _parse_kev_date(value) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    # CISA format: "2024-03-29"
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None


def _fetch_kev_catalogue() -> Optional[Dict[str, dict]]:
    """Get the catalogue and shape it into `{cve_id: metadata}`; None when it is unknown."""
    global _kev_copy_date
    doc, live = threat_feeds.kev_catalogue()
    if doc is None:
        return None
    _kev_copy_date = None if live else threat_feeds.kev_date(doc)
    vulns = doc["vulnerabilities"]

    out: Dict[str, dict] = {}
    for entry in vulns:
        cve_id = (entry or {}).get("cveID")
        if not isinstance(cve_id, str):
            continue
        out[cve_id.upper().strip()] = {
            "cve_id": cve_id.upper().strip(),
            "vendor_project": entry.get("vendorProject"),
            "product": entry.get("product"),
            "vulnerability_name": entry.get("vulnerabilityName"),
            "date_added": _parse_kev_date(entry.get("dateAdded")),
            "short_description": entry.get("shortDescription"),
            "required_action": entry.get("requiredAction"),
            "due_date": _parse_kev_date(entry.get("dueDate")),
            "known_ransomware_campaign_use": entry.get("knownRansomwareCampaignUse"),
        }
    return out


def _due() -> bool:
    live = _kev_last_loaded is not None and _kev_copy_date is None
    return _kev_checked_at is None or time.monotonic() - _kev_checked_at > (_RELOAD_AFTER if live else _RETRY_AFTER)


def _ensure_loaded() -> None:
    """Loads on first access and again when due, so a long-running process
    gets a new list or a refreshed data bundle without a restart.
    """
    global _kev_data, _kev_last_loaded, _kev_checked_at
    if not _due():
        return
    with _kev_lock:
        if not _due():
            return
        _kev_checked_at = time.monotonic()
        data = _fetch_kev_catalogue()
        if data is not None:
            _kev_data = data
            _kev_last_loaded = datetime.utcnow()
            logger.info("KEV cache loaded: %d entries", len(data))


def refresh_kev_cache() -> bool:
    """Force a re-download. Used by the daily Celery refresh task. Returns
    True on success, False on failure (cache stays at last good copy).
    """
    global _kev_data, _kev_last_loaded, _kev_checked_at
    data = _fetch_kev_catalogue()
    if data is None:
        return False
    with _kev_lock:
        _kev_data = data
        _kev_last_loaded = datetime.utcnow()
        _kev_checked_at = time.monotonic()
    logger.info("KEV cache refreshed: %d entries", len(data))
    return True


def is_kev(cve_id: str) -> bool:
    """True if the CVE is in the CISA KEV catalogue."""
    if not cve_id or not isinstance(cve_id, str):
        return False
    _ensure_loaded()
    return cve_id.upper().strip() in _kev_data


def kev_metadata(cve_id: str) -> Optional[dict]:
    """Full KEV entry for a CVE, or None if not in the catalogue."""
    if not cve_id or not isinstance(cve_id, str):
        return None
    _ensure_loaded()
    return _kev_data.get(cve_id.upper().strip())


def kev_cache_status() -> dict:
    """Lightweight introspection for the /enrich endpoint and Celery logs."""
    return {
        "loaded": _kev_last_loaded is not None,
        "last_loaded_at": _kev_last_loaded.isoformat() if _kev_last_loaded else None,
        "entry_count": len(_kev_data),
        "copy_date": _kev_copy_date,      # None = downloaded from CISA
    }


def all_kev_cves() -> set:
    """Returns the full set of KEV CVE-IDs (uppercased). Used by the daily
    refresh task to bulk-update the kev_flag on existing vuln rows.
    """
    _ensure_loaded()
    return set(_kev_data.keys())
