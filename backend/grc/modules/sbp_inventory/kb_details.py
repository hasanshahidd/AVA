"""What one Windows KB is, why Microsoft released it, and what it fixed.

Two public Microsoft sources, read on demand (a user opens a patch) and cached
in-process like vendor_feeds:
  * Security Update Guide API (keyless JSON): the CVEs a security KB fixes,
    each with severity + impact, the release date and the affected products.
  * support.microsoft.com/help/<KB>: the KB's title and its highlights /
    improvements (also the only source for a NON-security update).
Only the KB number goes out, never tenant data. Nothing is guessed: a KB
neither source knows comes back found=False.
"""
from __future__ import annotations

import html
import re
import time
import urllib.parse
import urllib.request
from collections import Counter
from typing import Dict, List

from .vendor_feeds import _get_json

_SUG = "https://api.msrc.microsoft.com/sug/v2.0/en-US"
_SEV_RANK = {"Critical": 0, "Important": 1, "Moderate": 2, "Low": 3}
_PAGE_TTL, _PAGE_NEG_TTL, _TIMEOUT = 24 * 3600, 600, 20
_MAX_PAGES, _TITLE_CHUNK, _MAX_NOTES = 5, 15, 10
_pages: dict = {}
# Microsoft's template sentences around the real notes ("The following summary outlines key issues…")
_BOILERPLATE = re.compile(r"(?i)^(applies to|for more information)|the following summary outlines|bold text within the brackets")


def kb_number(kb: str) -> str:
    """'KB5034763' / 'kb 5034763' / '5034763' -> '5034763' ('' when it is not a KB number)."""
    m = re.fullmatch(r"\s*(?:kb)?\s*(\d{6,8})\s*", kb or "", re.I)
    return m.group(1) if m else ""


def _sug_all(path: str, flt: str) -> List[dict]:
    """Every row of a filtered Security Update Guide query (follows @odata.nextLink, bounded)."""
    url = f"{_SUG}/{path}?$filter={urllib.parse.quote(flt)}"
    rows: List[dict] = []
    for _ in range(_MAX_PAGES):
        d = _get_json(url)
        if not isinstance(d, dict):
            break
        rows += d.get("value") or []
        url = d.get("@odata.nextLink") or ""
        if not url:
            break
    return rows


def _cve_titles(cves: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for i in range(0, len(cves), _TITLE_CHUNK):
        flt = " or ".join(f"cveNumber eq '{c}'" for c in cves[i:i + _TITLE_CHUNK])
        for r in _sug_all("vulnerability", flt):
            if r.get("cveNumber") and r.get("cveTitle"):
                out[r["cveNumber"]] = str(r["cveTitle"])
    return out


def _fetch_html(url: str) -> str:
    hit = _pages.get(url)
    if hit and time.time() - hit[0] < (_PAGE_TTL if hit[1] else _PAGE_NEG_TTL):
        return hit[1]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Ava-SBP/1.0", "Accept": "text/html"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
            body = r.read(2_000_000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — no page (404) / offline -> no notes, never a guess
        body = ""
    _pages[url] = (time.time(), body)
    return body


def _support_page(num: str) -> dict:
    """{'title', 'notes'} from Microsoft's support article for the KB ({} when there is none)."""
    body = _fetch_html(f"https://support.microsoft.com/en-us/help/{num}")
    if not body or f"KB{num}" not in body:
        return {}
    from bs4 import BeautifulSoup  # installed (bs4 4.12); imported here so the module loads without it
    soup = BeautifulSoup(body, "html.parser")
    title = html.unescape((soup.title.string or "") if soup.title else "").split("|")[0].strip()
    notes: List[str] = []
    for h in soup.find_all(["h2", "h3"]):
        if not re.search(r"highlight|improvement|summary|fix|resolve", h.get_text(" ", strip=True), re.I):
            continue
        for el in h.find_all_next(["li", "p", "h2"], limit=60):
            if el.name == "h2" and el is not h:
                break
            if el.name == "p" and el.find_parent("li"):
                continue  # already taken with its <li>

            t = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            # sentences only: "Windows 11, version 24H2" (the applies-to list) is too short to be a note
            if 40 <= len(t) <= 400 and t not in notes and not _BOILERPLATE.search(t):
                notes.append(t)
            if len(notes) >= _MAX_NOTES:
                break
        if notes:
            break
    return {"title": title, "notes": notes}


def kb_details(kb: str) -> dict:
    """Everything Microsoft publishes about one KB, in one dict (see module doc)."""
    num = kb_number(kb)
    if not num:
        return {"kb": kb, "found": False}
    rows = _sug_all("affectedProduct", f"kbArticles/any(k:k/articleName eq '{num}')")
    worst: Dict[str, dict] = {}
    for r in rows:
        c = r.get("cveNumber")
        if not c:
            continue
        sev = r.get("severity") or ""
        cur = worst.get(c)
        if cur is None or _SEV_RANK.get(sev, 9) < _SEV_RANK.get(cur["severity"], 9):
            worst[c] = {"cve": c, "severity": sev, "impact": r.get("impact") or ""}
    titles = _cve_titles(sorted(worst)) if worst else {}
    cves = sorted(({**v, "title": titles.get(k, "")} for k, v in worst.items()),
                  key=lambda v: (_SEV_RANK.get(v["severity"], 9), v["cve"]))
    products = sorted({str(r.get("product")) for r in rows if r.get("product")})
    dates = sorted(str(r.get("releaseDate") or "")[:10] for r in rows if r.get("releaseDate"))
    page = _support_page(num)
    return {
        "kb": f"KB{num}",
        "found": bool(cves or page),
        "title": page.get("title") or "",
        "notes": page.get("notes") or [],
        "security": bool(cves),
        "released": dates[0] if dates else "",
        "products": products[:8], "products_total": len(products),
        "cves": cves,
        "by_severity": Counter(v["severity"] for v in cves if v["severity"]).most_common(),
        "by_impact": Counter(v["impact"] for v in cves if v["impact"]).most_common(),
        "support_url": f"https://support.microsoft.com/help/{num}",
        "catalog_url": f"https://www.catalog.update.microsoft.com/Search.aspx?q=KB{num}",
    }

