"""Web banking front-end: GET the page the bank gives and its same-origin JavaScript bundles, and read the API
calls in them (fetch / axios / XMLHttpRequest / Angular HttpClient URLs, axios baseURL settings, GraphQL
endpoints, /api and /v1 paths in string literals).

Guards: the URL must pass the catalogue base-URL guard (service.check_base_url: no loopback, link-local,
metadata or this server) and its host must already be in the inventory (a host the bank owns). Every request
is a GET through the catalogue's own fetch (service._fetch: no redirects, 10 MB cap, 6 s timeout) and must be
on the page's own origin (api_scan_tools.allowed). Caps per run: 1 page + MAX_SCRIPTS scripts, MAX_TOTAL_BYTES,
DEADLINE_S. Hosts other than the page's are read from the code only, never fetched."""
from __future__ import annotations

import re
import time
from functools import partial
from urllib.parse import urljoin, urlsplit

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from grc.models import ITAsset
from grc.modules.pentest import api_scan_tools as tools

from .. import service
from .extract import REL_RE, URL_RE, Found, origin

MAX_SCRIPTS = 30
MAX_TOTAL_BYTES = 15 * 1024 * 1024
DEADLINE_S = 45

_SCRIPT_SRC = re.compile(r"""<script\b[^>]*\bsrc\s*=\s*["']([^"'>]+)["']""", re.I)
_PRELOAD = re.compile(r"""<link\b[^>]*\brel\s*=\s*["'](?:modulepreload|preload)["'][^>]*\bhref\s*=\s*["']([^"'>]+\.m?js[^"'>]*)["']""", re.I)
_Q = r"""(?P<q>['"`])((?:(?!(?P=q))[^\\\n]|\\.){1,500})(?P=q)"""   # a JS string literal (used once per regex)
_CALLS = (
    # fetch('/api/x', { method: 'POST' })
    (re.compile(r"\bfetch\(\s*" + _Q + r"(?:\s*,\s*\{[^{}]{0,300}?\bmethod\s*:\s*['\"`](\w+))?"), 2, 3, None, True),
    # axios.get('/x'), this.http.post('/x'), $http.delete('/x')
    (re.compile(r"\b(?:axios|http|\$http|httpClient|api|client|request)\.(get|post|put|patch|delete|head|options)\(\s*" + _Q, re.I), 3, None, 1, True),
    # xhr.open('GET', '/x')
    (re.compile(r"\.open\(\s*['\"`](GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)['\"`]\s*,\s*" + _Q, re.I), 3, None, 1, True),
    # axios({ url: '/x', method: 'post' }) / $.ajax({ url: '/x' })
    (re.compile(r"\burl\s*:\s*" + _Q + r"(?:[^{}]{0,200}?\b(?:method|type)\s*:\s*['\"`](\w+))?"), 2, 3, None, False),
)
_BASE = re.compile(r"\b(?:baseURL|baseUrl|apiUrl|apiURL|API_URL|apiBase|API_BASE(?:_URL)?|apiEndpoint|API_ENDPOINT|"
                   r"graphqlEndpoint|GRAPHQL_URL|uri)\s*[:=]\s*" + _Q)


class FrontendError(ValueError):
    """Shown to the user as-is."""


def host_in_inventory(db: Session, tid: int, host: str) -> bool:
    h = (host or "").lower()
    if not h:
        return False
    q = db.query(ITAsset.id).filter(ITAsset.tenant_id == tid, or_(
        func.lower(ITAsset.host_name) == h, func.lower(ITAsset.fqdn) == h, func.lower(ITAsset.name) == h,
        ITAsset.ip_address == h))
    if q.first():
        return True
    for (aliases,) in db.query(ITAsset.dns_aliases).filter(ITAsset.tenant_id == tid, ITAsset.dns_aliases.isnot(None)):
        if isinstance(aliases, list) and h in [str(a).lower() for a in aliases]:
            return True
    return False


def check_target(db: Session, tid: int, url: str) -> tuple:
    """The base-URL guard, then the host allow-list (a host already in the inventory). Raises CatalogueError.
    (url as given, pin): the address checked now, which every GET of this read is sent to (no DNS rebinding)."""
    _, pin = service.pin_base_url(url)
    u = (url or "").strip()            # the URL as given (the guard's form drops the trailing slash)
    host = urlsplit(u).hostname or ""
    if not host_in_inventory(db, tid, host):
        raise service.CatalogueError(f"{host} is not in the IT asset inventory. Only a host the bank owns (an "
                                     "inventory asset) is read; add it to the inventory first.")
    return u, pin


def _literal(s: str) -> str:
    """A JS string literal as a URL/path: template parts become {param}."""
    return re.sub(r"\$\{[^}]*\}", "{param}", s.replace("\\/", "/")).strip()


def read_code(text: str, page_origin: str, found: Found, bases: set, where: str) -> None:
    for rx, gi, mi, mpre, force in _CALLS:      # force: a fetch/axios/XHR target is an API call whatever its path
        for m in rx.finditer(text):
            target = _literal(m.group(gi))
            method = (m.group(mpre) if mpre else (m.group(mi) if mi and m.group(mi) else "ANY")) or "ANY"
            if target.startswith(("http://", "https://")):
                found.add_url(target, method, where, api_only=not force)
            elif target.startswith("{param}/"):            # `${base}/accounts`: the base is a variable
                found.add_path(target[len("{param}"):], method, force=force)
            elif target.startswith("/") and not target.startswith("//"):
                found.add_path(target, method, force=force)
    for m in _BASE.finditer(text):
        v = _literal(m.group(2))
        if v.startswith(("http://", "https://")):
            found.add_url(v, "ANY", where, api_only=False)
            bases.add(origin(v))
    for m in URL_RE.finditer(text):
        found.add_url(_literal(m.group()), "ANY", where)
    for m in REL_RE.finditer(text):
        found.add_path(_literal(m.group(1)))


def crawl(db: Session, tid: int, url: str, fetch=None, clock=time.monotonic) -> dict:
    """GET the page + same-origin scripts and read the API calls. {found, fetched:[urls], skipped, bytes}"""
    page, pin = check_target(db, tid, url)
    fetch = fetch or partial(service._fetch, pin=pin)     # same-origin only, so one pin covers every GET
    page_origin = origin(page)
    stop_at, total, fetched, skipped = clock() + DEADLINE_S, 0, [], []
    found, bases = Found(), set()

    def get(u: str) -> str | None:
        nonlocal total
        ok, why = tools.allowed("GET", u, page, test_environment=False)
        if not ok or origin(u) != page_origin:
            skipped.append({"url": u[:300], "reason": why or "another origin: not fetched"})
            return None
        if clock() >= stop_at or total >= MAX_TOTAL_BYTES:
            skipped.append({"url": u[:300], "reason": "time or size cap reached"})
            return None
        body = fetch(u)
        fetched.append(u)
        if body:
            total += len(body.encode("utf-8", "replace"))
        return body

    html = get(page)
    if html is None:
        raise FrontendError(f"{page} did not answer 200 to a GET (a redirect is not followed: give the final URL).")
    read_code(html, page_origin, found, bases, page)
    scripts = []
    for m in list(_SCRIPT_SRC.finditer(html)) + list(_PRELOAD.finditer(html)):
        s = urljoin(page, m.group(1).strip())
        if s not in scripts:
            scripts.append(s)
    for s in scripts[:MAX_SCRIPTS]:
        js = get(s)
        if js:
            read_code(js, page_origin, found, bases, s)
    skipped += [{"url": s[:300], "reason": f"more than {MAX_SCRIPTS} scripts"} for s in scripts[MAX_SCRIPTS:]]
    # relative calls go to the one configured API base (axios baseURL ...), else to the page's own origin
    found.attach_relative(next(iter(bases)) if len(bases) == 1 else page_origin)
    if page_origin in found.apis and not found.apis[page_origin]:
        found.apis.pop(page_origin)
    return {"found": found, "fetched": fetched, "skipped": skipped[:100], "bytes": total}
