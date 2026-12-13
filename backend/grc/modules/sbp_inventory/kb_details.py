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


# "[Secure Boot] This update …" — Microsoft's per-area change lines (the real "what changed" list)
_TAGGED = re.compile(r"^\[([^\]]{2,80})\]\s*(.{20,})$", re.S)
# an out-of-band update whose change list lives on the update it builds on
_FROM_KB = re.compile(r"(?i)contains fixes and quality improvements from KB(\d{6,8})")
_MAX_CHANGE = 700


def parse_support_html(body: str, num: str) -> dict:
    """{'title', 'changes': [{'area', 'text'}], 'notes', 'from_kb'} from a KB support article."""
    if not body or f"KB{num}" not in body:
        return {}
    from bs4 import BeautifulSoup  # installed (bs4 4.12); imported here so the module loads without it
    soup = BeautifulSoup(body, "html.parser")
    title = html.unescape((soup.title.string or "") if soup.title else "").split("|")[0].strip()
    head = next((h for h in soup.find_all(["h2", "h3"])
                 if re.search(r"improvement|highlight|summary|fix|resolve", h.get_text(" ", strip=True), re.I)), None)
    changes: List[dict] = []
    notes: List[str] = []
    seen: set = set()
    from_kb = ""
    for el in (head.find_all_next(["li", "p", "h2"]) if head else []):
        if el.name == "h2" and el is not head:
            break
        t = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).replace(" :", ":")
        m = _FROM_KB.search(t)
        if m and m.group(1) != num:
            from_kb = f"KB{m.group(1)}"
        if not t or t in seen or _BOILERPLATE.search(t):
            continue
        seen.add(t)
        tag = _TAGGED.match(t)
        if tag and not any(c["text"].startswith(tag.group(2)[:80]) for c in changes):
            text = tag.group(2).strip()
            changes.append({"area": tag.group(1).strip(),
                            "text": text if len(text) <= _MAX_CHANGE else text[:_MAX_CHANGE].rsplit(" ", 1)[0] + "…"})
        elif not tag and len(t) >= 40 and len(notes) < _MAX_NOTES:
            notes.append(t[:_MAX_CHANGE])   # sentences only: the applies-to list ("Windows 11, version 24H2") is shorter
    return {"title": title, "changes": changes, "notes": notes, "from_kb": from_kb}


# one Update Catalog search result row: <tr id="<update guid>_R<n>">
_CATALOG_ROW = re.compile(r'<tr\b[^>]*\bid="([0-9a-fA-F-]{36})_R\d+"')


def catalog_hits(body: str) -> int:
    """How many downloadable updates a Microsoft Update Catalog search page lists (0 = 'no results')."""
    return len(set(_CATALOG_ROW.findall(body or "")))


def _support_page(num: str) -> dict:
    return parse_support_html(_fetch_html(f"https://support.microsoft.com/en-us/help/{num}"), num)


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
    inherited = None
    if page.get("from_kb"):   # one hop only: the update this one builds on
        base = _support_page(kb_number(page["from_kb"]))
        if base.get("changes"):
            inherited = {"kb": page["from_kb"], "title": base.get("title") or "", "changes": base["changes"]}
    catalog_url = f"https://www.catalog.update.microsoft.com/Search.aspx?q=KB{num}"
    return {
        "kb": f"KB{num}",
        "found": bool(cves or page),
        "title": page.get("title") or "",
        "changes": page.get("changes") or [],
        "notes": [] if page.get("changes") else (page.get("notes") or []),
        "inherited": inherited,
        "security": bool(cves),
        "released": dates[0] if dates else "",
        "products": products[:8], "products_total": len(products),
        "cves": cves,
        "by_severity": Counter(v["severity"] for v in cves if v["severity"]).most_common(),
        "by_impact": Counter(v["impact"] for v in cves if v["impact"]).most_common(),
        # links only where Microsoft has a page: '' when the article 404s or the catalog lists nothing
        "support_url": f"https://support.microsoft.com/help/{num}" if page.get("title") else "",
        "catalog_url": catalog_url if catalog_hits(_fetch_html(catalog_url)) else "",
    }

