"""EPSS (Exploit Prediction Scoring System) client.

EPSS rates the probability (0..1) that a CVE will be exploited in the wild
in the next 30 days. Published by FIRST.org and refreshed daily. The score
changes over time, so unlike NVD details, EPSS is NOT cached for longer
than the daily refresh cadence — the daily Celery beat re-queries every
open vuln.

Single-CVE and bulk lookups are both supported. The bulk path is used by
the daily refresh task; single-CVE is used by the on-demand enrich button
and ingest hooks.

Best-effort: any network failure → the score in the CVE data bundle, else
None / empty mapping. Caller decides.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, Optional

import requests

from .nvd_client import _redis_client
from .threat_feeds import bundled_epss

logger = logging.getLogger(__name__)

EPSS_API_URL = "https://api.first.org/data/v1/epss"
EPSS_TIMEOUT_SECONDS = 10
EPSS_RETRY_SECONDS = 600     # without internet, do not wait for a timeout on every single CVE
_live_again_at = 0.0
_last_day = ""
_LAST_DAY_KEY = "epss:last_day"
EPSS_BULK_BATCH_SIZE = 50  # FIRST.org accepts up to ~100 per call; 50 keeps URLs short.


@dataclass
class EpssResult:
    cve_id: str
    score: float          # 0.0 - 1.0
    percentile: float     # 0.0 - 1.0
    copy_date: Optional[str] = None      # set when it comes from the CVE data bundle, not from the live API


def _parse_row(row: dict) -> Optional[EpssResult]:
    cve_id = (row or {}).get("cve")
    if not isinstance(cve_id, str):
        return None
    try:
        score = float(row.get("epss"))
        percentile = float(row.get("percentile"))
    except (TypeError, ValueError):
        return None
    return EpssResult(cve_id=cve_id.upper().strip(), score=score, percentile=percentile)


def fetch_epss(cve_id: str) -> Optional[EpssResult]:
    """Look up EPSS for one CVE. Returns None on failure or unknown CVE."""
    if not isinstance(cve_id, str):
        return None
    return fetch_epss_bulk([cve_id]).get(cve_id.upper().strip())


def _note_day(day: str) -> None:
    """Remember the newest EPSS data used so far, for every process: an older copy must not replace those scores."""
    global _last_day
    if day <= _last_day or day <= last_epss_day():
        return
    _last_day = day
    try:
        _redis_client().set(_LAST_DAY_KEY, day)
    except Exception as exc:  # noqa: BLE001 - no redis: this process still knows
        logger.info("EPSS: day of the data not shared: %s", exc)


def last_epss_day() -> str:
    """Day (YYYY-MM-DD) of the newest EPSS data used so far, "" when there was none."""
    global _last_day
    try:
        _last_day = max(_last_day, (_redis_client().get(_LAST_DAY_KEY) or b"").decode())
    except Exception as exc:  # noqa: BLE001 - no redis: what this process knows
        logger.info("EPSS: day of the data not read: %s", exc)
    return _last_day


def _from_bundle(batch: list) -> Dict[str, EpssResult]:
    scores, day = bundled_epss(batch)
    if scores:
        logger.info("EPSS: %d scores from the copy of %s", len(scores), day)
        _note_day(day)
    return {cve: EpssResult(cve, score, pct, day) for cve, (score, pct) in scores.items()}


def fetch_epss_bulk(cve_ids: Iterable[str]) -> Dict[str, EpssResult]:
    """Look up EPSS for many CVEs in batched API calls. Returns a map of
    CVE-ID → EpssResult for whatever the API found. CVEs not in the EPSS
    catalogue are silently absent from the map.
    """
    global _live_again_at
    # Dedupe + uppercase + filter to valid-looking ids before hitting the API.
    seen = []
    seen_set = set()
    for raw in cve_ids:
        if not isinstance(raw, str):
            continue
        normalized = raw.upper().strip()
        if not normalized.startswith("CVE-") or normalized in seen_set:
            continue
        seen_set.add(normalized)
        seen.append(normalized)

    out: Dict[str, EpssResult] = {}
    for batch_start in range(0, len(seen), EPSS_BULK_BATCH_SIZE):
        batch = seen[batch_start: batch_start + EPSS_BULK_BATCH_SIZE]
        if time.monotonic() < _live_again_at:
            out.update(_from_bundle(batch))
            continue
        params = {"cve": ",".join(batch)}
        try:
            response = requests.get(EPSS_API_URL, params=params, timeout=EPSS_TIMEOUT_SECONDS)
        except Exception as exc:
            logger.info("EPSS bulk network error (batch %d-%d): %s",
                        batch_start, batch_start + len(batch), exc)
            if bundled_epss([])[1]:
                _live_again_at = time.monotonic() + EPSS_RETRY_SECONDS
            out.update(_from_bundle(batch))
            continue
        if response.status_code != 200:
            logger.info("EPSS bulk non-200 (batch %d-%d): %s",
                        batch_start, batch_start + len(batch), response.status_code)
            out.update(_from_bundle(batch))
            continue
        try:
            rows = (response.json() or {}).get("data") or []
        except Exception:
            out.update(_from_bundle(batch))
            continue
        for row in rows:
            result = _parse_row(row)
            if result is not None:
                out[result.cve_id] = result
        if rows:
            _note_day(datetime.utcnow().strftime("%Y-%m-%d"))
    return out
