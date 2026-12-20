"""CISA KEV and FIRST EPSS for a server without internet: download first, then the copy in the CVE data bundle
(/opt/ava-vulndata, see external-tools/vuln-data). When neither can be read the answer is "unknown" (None / nothing),
never "not exploited" or a score of 0."""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
from typing import Dict, Iterable, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
KEV_LAST_DOWNLOAD = "/tmp/ava_kev_catalog.json"
_TIMEOUT_SECONDS = 20
_epss: dict = {}


def _bundled(name: str):
    from grc.modules.pentest import vuln_data
    return vuln_data.optional_file(name)


def _kev_document(raw) -> dict:
    doc = json.loads(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get("vulnerabilities"), list) or not doc["vulnerabilities"] \
            or not all(isinstance(v, dict) for v in doc["vulnerabilities"]):
        raise ValueError("not a KEV catalogue")
    return doc


def _read_kev(path) -> Optional[dict]:
    try:
        with open(path, "rb") as fh:
            return _kev_document(fh.read())
    except (OSError, ValueError) as exc:
        logger.info("KEV copy %s not usable: %s", path, exc)
        return None


def kev_date(doc: dict) -> str:
    return str(doc.get("dateReleased") or "")[:10]


def kev_catalogue() -> Tuple[Optional[dict], bool]:
    """(CISA's document, was it just downloaded). Not downloaded = the newer of the last download and the bundle:
    it may miss the latest entries, so a caller must not clear a flag because of it. (None, False) = unknown."""
    try:
        resp = requests.get(KEV_URL, timeout=_TIMEOUT_SECONDS, headers={"User-Agent": "complywerse-vuln-enrichment/1.0"})
        resp.raise_for_status()
        doc = _kev_document(resp.content)
    except (requests.RequestException, ValueError) as exc:
        logger.info("KEV download failed: %s", exc)
    else:
        try:
            with open(f"{KEV_LAST_DOWNLOAD}.{os.getpid()}", "wb") as fh:
                fh.write(resp.content)
            os.replace(fh.name, KEV_LAST_DOWNLOAD)
        except OSError as exc:
            logger.info("KEV copy not saved: %s", exc)
        return doc, True
    copies = [d for d in (_read_kev(p) for p in (KEV_LAST_DOWNLOAD, _bundled("kev.json")) if p) if d]
    if not copies:
        logger.warning("KEV unknown: the download failed and there is no usable copy")
        return None, False
    doc = max(copies, key=lambda d: str(d.get("dateReleased") or ""))
    logger.warning("KEV download failed, using the list of %s", kev_date(doc))
    return doc, False


def _epss_table() -> Tuple[bytes, str]:
    """(the bundle's CSV as text, its date), or (b"", ""). Kept as text: 10 MB instead of 80 MB as a dict."""
    path = _bundled("epss_scores.csv.gz")
    if not path:
        return b"", ""
    key = (str(path), path.stat().st_mtime_ns)
    if _epss.get("key") != key:
        try:
            text = gzip.decompress(path.read_bytes())
            day = re.match(rb"#.*score_date:(\d{4}-\d\d-\d\d)[^\n]*\r?\ncve,epss,percentile", text)
            if not day:
                raise ValueError("not an EPSS file")
            table = (text, day.group(1).decode())
        except (OSError, EOFError, ValueError) as exc:
            logger.warning("EPSS copy %s not usable: %s", path, exc)
            table = (b"", "")
        _epss.update(key=key, table=table)
    return _epss["table"]


def bundled_epss(cve_ids: Iterable[str]) -> Tuple[Dict[str, Tuple[float, float]], str]:
    """({cve: (score, percentile)}, date of the scores) from the bundle; a CVE it does not have is left out."""
    text, day = _epss_table()
    out = {}
    for cve in cve_ids if text else ():
        m = re.compile(rb"\n" + re.escape(cve.encode()) + rb",([\d.eE+-]+),([\d.eE+-]+)").search(text)
        if m:
            out[cve] = (float(m.group(1)), float(m.group(2)))
    return out, day
