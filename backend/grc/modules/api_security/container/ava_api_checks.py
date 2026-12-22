"""CAIVA API lane: own checks, run INSIDE the scan container (python3, standard library only).

    python3 ava_api_checks.py checks.json      (cwd /work; logins come from env vars, never argv)

Checks (OWASP API Security Top 10, 2023), all GET-only on every API, the catalogue host only, no redirects,
throttled to the API's calls-per-second limit, at most MAX_REQUESTS calls plus one capped burst:
  * unsigned / signature-stripped JWT accepted                       API2, CWE-347
  * ID swap between two test users (B's object read with A's login)  API1, CWE-639
  * admin-looking GET paths answered for the lowest role or no login API5, CWE-285
  * no rate limiting after a short burst (default 20, max 50 calls)  API4, CWE-770
  * an older API version (v1 next to v2) still answering             API9, CWE-1059
Prints one JSON object per finding, then {"check": "summary", ...}. Evidence never carries a token.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

MAX_REQUESTS = 120
TIMEOUT = 10
BURST_MIN, BURST_MAX, BURST_DEFAULT = 5, 50, 20
_ADMINISH = re.compile(r"(?i)/(admin|internal|manage|management|debug|_debug|actuator|ops|staff|system)(/|$|[._-])")
_RATE_HEADERS = ("ratelimit", "x-ratelimit", "retry-after", "x-rate-limit")
_ID_KEYS = re.compile(r"(?i)^(id|uuid|guid|username|user_?name|account_?id|user_?id|.*_id|.*Id)$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):   # a redirect could lead to another host: never follow it
        return None


class Client:
    """GET-only HTTP client held to one host, a request budget and a calls-per-second limit."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.host = (urlsplit(cfg["base_url"]).hostname or "").lower()
        self.gap = 1.0 / max(1, min(50, int(cfg.get("rps") or 5)))
        self.sent = 0
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE   # bank-internal CAs, like the other tools
        self.opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ctx))

    def get(self, url: str, token: str | None = None, *, throttle: bool = True, budget: bool = True):
        """(status, headers{lower: value}, body bytes) or None (refused / failed / over budget)."""
        if (urlsplit(url).hostname or "").lower() != self.host:
            return None
        if budget and self.sent >= MAX_REQUESTS:
            return None
        self.sent += 1
        if throttle:
            time.sleep(self.gap)
        headers = {"Accept": "application/json", "User-Agent": "caiva-api-checks"}
        if token:
            headers[self.cfg.get("auth_header") or "Authorization"] = (self.cfg.get("auth_prefix") or "") + token
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with self.opener.open(req, timeout=TIMEOUT) as r:
                return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(200_000)
        except urllib.error.HTTPError as e:
            body = e.read(200_000) if e.fp else b""
            return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, body
        except Exception:  # noqa: BLE001 — unreachable / TLS / timeout: no answer
            return None


def _ok(r) -> bool:
    return bool(r) and 200 <= r[0] < 300


def _status(r):
    return r[0] if r else None


def _url(base: str, path: str) -> str:
    return base.rstrip("/") + "/" + path.lstrip("/")


def _finding(check, title, severity, cwe, owasp, url, evidence) -> dict:
    return {"check": check, "title": title, "severity": severity, "cwe": cwe, "owasp": owasp, "url": url,
            "evidence": evidence[:1500]}


def _tok(env_name):
    v = os.environ.get(env_name or "", "")
    return v or None


def _b64(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":")).encode()).rstrip(b"=").decode()


def _jwt_parts(token: str):
    try:
        h, p, _ = token.split(".")
        pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
        return json.loads(base64.urlsafe_b64decode(pad(h))), json.loads(base64.urlsafe_b64decode(pad(p)))
    except Exception:  # noqa: BLE001 — not a JWT
        return None


def check_unsigned_jwt(c: Client, token, plain_ops):
    """Find a GET that needs the login (2xx with it, 401/403 without), then send forged unsigned variants."""
    parts = token and _jwt_parts(token)
    if not parts:
        return []
    header, payload = parts
    for op in plain_ops[:6]:
        url = _url(c.cfg["base_url"], op)
        with_ = c.get(url, token)
        without = c.get(url)
        if not (_ok(with_) and _status(without) in (401, 403)):
            continue
        forged = {"alg none": _b64({**header, "alg": "none"}) + "." + _b64(payload) + ".",
                  "signature removed": token.rsplit(".", 1)[0] + "."}
        hits = [name for name, f in forged.items() if _ok(c.get(url, f))]
        if hits:
            return [_finding("jwt-unsigned", "API accepts a JWT without a valid signature (" + ", ".join(hits) + ")",
                             "critical", 347, "API2", url,
                             f"GET {url}: {_status(with_)} with the login, {_status(without)} without it, 2xx with "
                             f"the forged token ({', '.join(hits)}; original alg {header.get('alg')}).")]
        return []
    return []


def _collect_ids(data, out: set, depth=0, keys=frozenset()):
    """ID-like values; keys: extra key names that count as IDs (the path parameters' own names, e.g. book_title)."""
    if depth > 4 or len(out) >= 8:
        return
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v) and (
                    _ID_KEYS.match(str(k)) or str(k) in keys):
                out.add(str(v)[:120])
            elif isinstance(v, (dict, list)):
                _collect_ids(v, out, depth + 1, keys)
    elif isinstance(data, list):
        for v in data[:20]:
            _collect_ids(v, out, depth + 1, keys)


def check_id_swap(c: Client, users, plain_ops, param_ops):
    """Two test users A and B: read B's objects (IDs taken from B's own list answers) with A's login."""
    if len(users) < 2 or not param_ops:
        return []
    same = [(a, b) for i, a in enumerate(users) for b in users[i + 1:] if a["role"] == b["role"]]
    a, b = same[0] if same else (users[0], users[1])
    ta, tb = _tok(a["env"]), _tok(b["env"])
    if not (ta and tb):
        return []
    param_ops = param_ops[:5]
    parents = {op["path"].rsplit("/", 1)[0] for op in param_ops}
    names = frozenset(op["params"][0] for op in param_ops)
    lists, every = {}, set()
    for op in sorted(plain_ops, key=lambda p: p not in parents)[:6]:      # each path's own list first
        r = c.get(_url(c.cfg["base_url"], op), tb)
        if _ok(r):
            got: set = set()
            try:
                _collect_ids(json.loads(r[2] or b"null"), got, keys=names)
            except ValueError:
                pass
            lists[op] = got
            every |= got
    out = []
    for op in param_ops:
        tmpl, pname = op["path"], op["params"][0]
        for v in sorted(lists.get(tmpl.rsplit("/", 1)[0]) or every)[:3]:
            url = _url(c.cfg["base_url"], tmpl.replace("{" + pname + "}", quote(v, safe="")))
            rb, ra, rn = c.get(url, tb), c.get(url, ta), c.get(url)
            if _ok(rb) and _ok(ra) and not _ok(rn) and hashlib.sha256(ra[2]).digest() == hashlib.sha256(rb[2]).digest():
                out.append(_finding(
                    "id-swap", "Another user's object is readable with a different login (possible BOLA)", "high",
                    639, "API1", url,
                    f"GET {tmpl} with {pname} taken from test user '{b.get('label') or b['role']}': same answer for "
                    f"test user '{a.get('label') or a['role']}' ({_status(ra)}); without a login {_status(rn)}. "
                    "A person should confirm the object is not meant to be shared."))
                break
    return out


def check_function_level(c: Client, token, users, plain_ops):
    """Admin-looking GET paths answered with no login, or for the lowest-privilege test user."""
    low = min(users, key=lambda u: u.get("level", 1)) if len(users) >= 2 else None
    low_tok = _tok(low["env"]) if low else None
    out = []
    for op in [o for o in plain_ops if _ADMINISH.search(o)][:5]:
        url = _url(c.cfg["base_url"], op)
        anon = c.get(url)
        if _ok(anon):
            out.append(_finding("function-level", "Admin-looking API function answers without a login", "high", 285,
                                "API5", url, f"GET {op} answered {_status(anon)} with no login."))
            continue
        if low_tok:
            r = c.get(url, low_tok)
            if _ok(r):
                out.append(_finding("function-level", "Admin-looking API function answers for the lowest role",
                                    "medium", 285, "API5", url,
                                    f"GET {op} answered {_status(r)} for test role '{low['role']}' "
                                    f"(level {low.get('level', 1)}). A person should confirm the role may use it."))
    return out


def check_rate_limit(c: Client, token, plain_ops, burst: int):
    """A short, capped burst on one cheap GET: no 429 and no rate-limit headers = no visible limit."""
    burst = max(BURST_MIN, min(BURST_MAX, int(burst or BURST_DEFAULT)))
    if c.cfg.get("burst_cap"):      # production API: within its calls/second + a small margin
        burst = min(burst, int(c.cfg["burst_cap"]))
    for op in plain_ops[:3]:
        url = _url(c.cfg["base_url"], op)
        first = c.get(url, token)
        if not first or first[0] >= 500:
            continue
        codes, limited = [], False
        for _ in range(burst):
            r = c.get(url, token, throttle=False, budget=False)
            if not r:
                break
            codes.append(r[0])
            if r[0] == 429 or any(h.startswith(_RATE_HEADERS) for h in r[1]):
                limited = True
                break
        if limited or len(codes) < burst:
            return []
        return [_finding("rate-limit", f"No rate limiting seen after {burst} quick requests", "medium", 770, "API4",
                         url, f"GET {op} x{burst} back to back: statuses {sorted(set(codes))}, no HTTP 429 and no "
                         "RateLimit / X-RateLimit / Retry-After header.")]
    return []


_VER = re.compile(r"/v(\d+)(?=/|$)")


def check_old_version(c: Client, token, plain_ops):
    """/v1 next to /v2: does the older version still answer? A nonsense version is the control."""
    base = c.cfg["base_url"].rstrip("/")
    for op in plain_ops[:4]:
        full = base + "/" + op.lstrip("/")
        m = next((m for m in _VER.finditer(urlsplit(full).path)), None)
        if not m or int(m.group(1)) < 2:
            continue
        cur = c.get(full, token)
        path = urlsplit(full).path
        prefix = full[: len(full) - len(path)]
        old_url = prefix + path[: m.start()] + f"/v{int(m.group(1)) - 1}" + path[m.end():]
        bogus_url = prefix + path[: m.start()] + "/v987" + path[m.end():]
        old, bogus = c.get(old_url, token), c.get(bogus_url, token)
        if _status(old) and _status(old) != 404 and _status(old) < 500 and _status(old) != _status(bogus):
            return [_finding("old-version", f"Older API version v{int(m.group(1)) - 1} still answers", "low", 1059,
                             "API9", old_url, f"GET {old_url}: {_status(old)} (current v{m.group(1)}: "
                             f"{_status(cur)}; a made-up version v987: {_status(bogus)}).")]
        return []
    return []


def run(cfg: dict) -> list:
    c = Client(cfg)
    token = _tok(cfg.get("main_env"))
    users = [u for u in cfg.get("users") or [] if _tok(u.get("env"))]
    token = token or (_tok(users[0]["env"]) if users else None)
    plain = [o["path"] for o in cfg.get("get_ops") or [] if not o.get("params")]
    param = [o for o in cfg.get("get_ops") or [] if len(o.get("params") or []) == 1]
    every = {"jwt": lambda: check_unsigned_jwt(c, token, plain),
             "id_swap": lambda: check_id_swap(c, users, plain, param),
             "function_level": lambda: check_function_level(c, token, users, plain),
             "old_version": lambda: check_old_version(c, token, plain),
             "rate_limit": lambda: check_rate_limit(c, token, plain, cfg.get("burst"))}
    chosen = cfg.get("checks")          # the scan depth's checks; absent = all
    out = []
    for name, check in every.items():
        if chosen is not None and name not in chosen:
            continue
        try:
            out += check()
        except Exception as e:  # noqa: BLE001 — one check failing never stops the others
            print(json.dumps({"check": "error", "error": type(e).__name__}), file=sys.stderr)
    out.append({"check": "summary", "requests": c.sent})
    return out


if __name__ == "__main__":
    for row in run(json.load(open(sys.argv[1] if len(sys.argv) > 1 else "checks.json", encoding="utf-8"))):
        print(json.dumps(row))
