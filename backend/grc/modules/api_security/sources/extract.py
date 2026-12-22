"""Shared, pure helpers for the discovery sources: find API URLs and paths in text, template paths
(/accounts/123 -> /accounts/{id}), group what was found per base URL, and spot hard-coded secrets
(kind + where only: the value is never returned or stored)."""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from ..classify import categories, words

URL_RE = re.compile(r"""https?://[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?(?::\d{1,5})?(?:/[^\s"'`<>\\{}|^]*)?""")
# a relative path that looks like an API call: /api/..., /v1/..., /rest/..., /graphql ...
API_PATH_RE = re.compile(r"""^/(?:api|apis|v\d{1,2}|rest|graphql|gql|services|service|gateway|mobile|mapi|oauth2?|"""
                         r"""auth|bff|ws|json|rpc)(?:[/?#{.][^\s"'`<>\\|^]*)?$""", re.I)
_API_HOST_WORDS = {"api", "apis", "gateway", "apigw", "gw", "graphql", "mapi", "esb", "bff", "rest", "openapi",
                   "services", "ws", "mobileapi", "middleware", "apim", "sandbox"}
# the same, found inside a longer string (a dex string, a JS literal): not preceded by a word, '/', ':' or '.'
REL_RE = re.compile(r"""(?:^.?|[^\w/:.\-])(/(?:api|apis|v\d{1,2}|rest|graphql|gql|gateway|mobile|mapi|oauth2?|auth|bff)"""
                    r"""(?:/[\w{}.:$\-]*)*)""", re.I)
STATIC_RE = re.compile(r"\.(?:css|js|mjs|map|png|jpe?g|gif|svg|ico|woff2?|ttf|eot|webp|mp4|mp3|html?|txt|pdf)$", re.I)
GRAPHQL_RE = re.compile(r"(?:^|/)(?:graphql|gql)(?:/|$)", re.I)

_SEG_RULES = (
    (re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I), "{uuid}"),
    (re.compile(r"^\d{5}-\d{7}-\d$"), "{id}"),                   # CNIC 12345-1234567-1
    (re.compile(r"^[\w.+-]+@[\w-]+\.[\w.-]+$"), "{email}"),
    (re.compile(r"^[+]?\d[\d-]*$"), "{id}"),                      # ids, account / card / phone numbers
    (re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{10,30}$"), "{iban}"),
    (re.compile(r"^[0-9a-f]{16,}$", re.I), "{hash}"),
    (re.compile(r"^(?=.*\d)[A-Za-z0-9_\-=]{20,}$"), "{token}"),   # long opaque tokens / keys in a path
)


def template_path(path: str) -> str:
    """/accounts/123/cards/4111111111111111 -> /accounts/{id}/cards/{id}. Query and fragment dropped."""
    p = (path or "/").split("?", 1)[0].split("#", 1)[0]
    p = re.sub(r"\$\{[^}]*\}", "{param}", p)                    # JS template literal
    p = re.sub(r"/:([A-Za-z_]\w*)", r"/{\1}", p)                # express-style /:id
    segs = []
    for seg in p.split("/"):
        for rx, repl in _SEG_RULES:
            if seg and rx.match(seg):
                seg = repl
                break
        segs.append(seg)
    out = "/".join(segs) or "/"
    out = re.sub(r"/{2,}", "/", out)
    return out if out.startswith("/") else "/" + out


def query_names(url: str) -> list:
    """Names of the query parameters only (values are dropped: they can carry account numbers or tokens)."""
    q = urlsplit(url).query
    return sorted({p.split("=", 1)[0] for p in q.split("&") if p and p.split("=", 1)[0]})[:50]


def ignored_host(host: str) -> bool:
    h = (host or "").lower()
    if not h or "." not in h.strip(".") and not re.fullmatch(r"[\d.]+", h):
        return True
    return any(h == i or h.endswith("." + i) for i in categories().get("ignore_hosts") or [])


def looks_like_api(url: str) -> bool:
    sp = urlsplit(url)
    host_words = set(words((sp.hostname or "").split(".")[0])) | set(words(sp.hostname or "")[:2])
    return bool(host_words & _API_HOST_WORDS) or bool(API_PATH_RE.match(sp.path or "/")) or bool(
        GRAPHQL_RE.search(sp.path or ""))


def origin(url: str) -> str:
    sp = urlsplit(url)
    return f"{sp.scheme.lower()}://{(sp.netloc or '').lower()}"


class Found:
    """{origin: {path: {methods, query_params}}} built up from URLs / relative paths, with the location."""

    def __init__(self) -> None:
        self.apis: dict = {}
        self.relative: dict = {}        # path -> {methods}: paths with no host (attached later if possible)
        self.where: dict = {}           # origin -> first location it was seen

    def add_url(self, url: str, method: str = "ANY", where: str = "", api_only: bool = True) -> None:
        url = url.rstrip(".,;)")
        sp = urlsplit(url)
        if sp.scheme not in ("http", "https") or not sp.hostname or ignored_host(sp.hostname):
            return
        if (api_only and not looks_like_api(url)) or STATIC_RE.search(sp.path or ""):
            return
        o = origin(url)
        self.where.setdefault(o, where)
        self._add(self.apis.setdefault(o, {}), template_path(sp.path or "/"), method, query_names(url))

    def add_path(self, path: str, method: str = "ANY", force: bool = False) -> None:
        p = path.split("?", 1)[0]
        if not STATIC_RE.search(p) and (force or API_PATH_RE.match(p)):
            self._add(self.relative, template_path(path), method, query_names("http://x" + path))

    @staticmethod
    def _add(table: dict, path: str, method: str, qn: list) -> None:
        r = table.setdefault(path, {"methods": set(), "query_params": set()})
        r["methods"].add((method or "ANY").upper())
        r["query_params"].update(qn)

    def attach_relative(self, to_origin: str | None) -> None:
        """Paths with no host go to to_origin (the page's own origin, or the app's only API host)."""
        if to_origin and self.relative:
            table = self.apis.setdefault(to_origin, {})
            for p, r in self.relative.items():
                for m in r["methods"]:
                    self._add(table, p, m, sorted(r["query_params"]))
            self.relative = {}

    def routes(self) -> dict:
        """{origin: [{path, methods, auth_type, query_params}]} for upsert_found_api."""
        out = {}
        for o, table in self.apis.items():
            rows = []
            for p, r in sorted(table.items()):
                ms = sorted(r["methods"] - {"ANY"}) or ["ANY"]
                rows.append({"path": p, "methods": ms, "auth_type": "unknown",
                             **({"query_params": sorted(r["query_params"])} if r["query_params"] else {})})
            out[o] = rows
        return out


def strings_in(data: bytes, min_len: int = 6) -> list:
    """Printable ASCII/UTF-8 runs and UTF-16LE runs (Android binary XML and resources.arsc) in a blob."""
    out = [m.group().decode("ascii", "ignore") for m in re.finditer(rb"[\x20-\x7e]{%d,}" % min_len, data)]
    out += [m.group().decode("utf-16le", "ignore") for m in re.finditer(rb"(?:[\x20-\x7e]\x00){%d,}" % min_len, data)]
    return out


# hard-coded secrets: kind only. Never return or store the matched value.
SECRET_RULES = (
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Private key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----")),
    ("Stripe live key", re.compile(r"\b[sr]k_live_[0-9A-Za-z]{20,}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[0-9A-Za-z]{36,}\b")),
    ("JSON Web Token", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("Firebase / FCM server key", re.compile(r"\bAAAA[A-Za-z0-9_\-]{7}:[A-Za-z0-9_\-]{140}\b")),
    ("Password / secret / API key assignment", re.compile(
        r"""(?i)\b(?:api[_-]?key|apikey|client[_-]?secret|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd)"""
        r"""\s*["']?\s*[:=]\s*["'][^"'\s]{8,}["']""")),
)


def secrets_in(text: str, where: str, out: list, limit: int = 200) -> None:
    """Append {kind, location} for each secret-looking value in text. The value itself is not kept."""
    for kind, rx in SECRET_RULES:
        if len(out) >= limit:
            return
        n = len(rx.findall(text))
        if n:
            out.append({"kind": kind, "location": where[:300], "count": n})


def resolve(base: str, ref: str) -> str:
    return urljoin(base, ref)
