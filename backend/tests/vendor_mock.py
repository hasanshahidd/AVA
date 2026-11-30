"""Strict, real-HTTP vendor API mocks for connector CONTRACT tests (the ca_sdm_mock.py style).

A contract test runs the real adapter, through the real guarded transport
(connectors/guarded_http.py: URL check + pinned socket), against a local HTTP server that
enforces the vendor's documented wire contract and refuses anything else:

    mock = VendorMock("api.zoom.us", "zoom.us")          # SaaS hosts the adapter calls
    mock.route("POST", "/oauth/token", auth=basic("cid", "csecret"),
               form={"grant_type": "account_credentials", "account_id": None},
               reply=lambda r: (200, {"access_token": "tok", "expires_in": 3600}))
    mock.route("GET", r"/v2/users/me", auth=bearer("tok"), reply={"id": "u1"})
    base = mock.start(monkeypatch)                        # -> "http://127.0.0.1:<port>"

Strictness (each is the status a real API answers with):
- no route for METHOD + path (regex, fullmatch)        -> 404
- `auth` predicate fails                                -> 401
- a query parameter not in `query` / `required`         -> 400 (when `query` or `required` given)
- a `required` query parameter missing                  -> 400
- `json` keys missing from a JSON body / not JSON       -> 400 / 415
- `form` fields missing from a form body (value None = any value, else exact) -> 400
Traffic to the listed SaaS hosts is rewritten to the mock (path and query unchanged) AFTER
url_guard has checked the original URL, so the adapter's real URL building is exercised.
`mock.calls` records every request (method, path, query, headers, body) for assertions.
"""
from __future__ import annotations

import base64
import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Union
from urllib.parse import parse_qs, urlparse, urlunparse

PUBLIC_TEST_IP = "93.184.216.34"


@dataclass
class Req:
    method: str
    path: str
    query: Dict[str, str]           # first value of each parameter
    query_all: Dict[str, List[str]]
    headers: Dict[str, str]         # lower-cased names
    raw: bytes
    match: Optional[re.Match] = None
    json: Any = None
    form: Dict[str, str] = field(default_factory=dict)
    host: str = ""                  # the vendor host the adapter addressed


Reply = Union[Any, Callable[[Req], Any]]


# ─── auth predicates ─────────────────────────────────────────────────────────

def bearer(token: str) -> Callable[[Req], bool]:
    return lambda r: r.headers.get("authorization") == f"Bearer {token}"


def basic(user: str, password: str) -> Callable[[Req], bool]:
    want = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    return lambda r: r.headers.get("authorization") == want


def header(name: str, value: str) -> Callable[[Req], bool]:
    return lambda r: r.headers.get(name.lower()) == value


def query_key(name: str, value: str) -> Callable[[Req], bool]:
    return lambda r: r.query.get(name) == value


def no_auth(_r: Req) -> bool:
    return True


@dataclass
class Route:
    method: str
    pattern: re.Pattern
    auth: Callable[[Req], bool]
    reply: Reply
    query: Optional[set]
    required: set
    json: Optional[set]
    form: Optional[Dict[str, Optional[str]]]


class VendorMock:
    def __init__(self, *saas_hosts: str):
        self.hosts = {h.lower() for h in saas_hosts}
        self.routes: List[Route] = []
        self.calls: List[Req] = []
        self.base = ""
        self._srv: Optional[ThreadingHTTPServer] = None

    def route(self, method: str, path: str, *, auth: Callable[[Req], bool] = no_auth, reply: Reply = None,
              query=None, required=(), json=None, form=None) -> "VendorMock":
        self.routes.append(Route(method.upper(), re.compile(path), auth, reply,
                                 set(query) if query is not None else None, set(required),
                                 set(json) if json is not None else None, form))
        return self

    # ─── request handling ────────────────────────────────────────────────────
    def _answer(self, req: Req):
        candidates = [r for r in self.routes if r.method == req.method and r.pattern.fullmatch(req.path)]
        if not candidates:
            return 404, {"error": f"no such endpoint {req.method} {req.path}"}
        route = candidates[0]
        req.match = route.pattern.fullmatch(req.path)
        if not route.auth(req):
            return 401, {"error": "unauthorized"}
        if route.query is not None or route.required:
            allowed = (route.query or set()) | route.required
            unknown = sorted(set(req.query) - allowed)
            if unknown:
                return 400, {"error": f"unknown query parameter(s) {unknown}"}
            missing = sorted(route.required - set(req.query))
            if missing:
                return 400, {"error": f"missing query parameter(s) {missing}"}
        if route.json is not None:
            if "json" not in req.headers.get("content-type", ""):
                return 415, {"error": "body must be application/json"}
            if not isinstance(req.json, dict) or route.json - set(req.json):
                return 400, {"error": f"body must carry {sorted(route.json)}"}
        if route.form is not None:
            for k, v in route.form.items():
                if k not in req.form or (v is not None and req.form[k] != v):
                    return 400, {"error": f"form field {k} missing or wrong"}
        out = route.reply(req) if callable(route.reply) else route.reply
        if isinstance(out, tuple):
            return out
        return 200, out

    def _handler(self):
        mock = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _serve(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""  # drain before replying (Windows resets otherwise)
                u = urlparse(self.path)
                qa = parse_qs(u.query, keep_blank_values=True)
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                req = Req(self.command, u.path, {k: v[0] for k, v in qa.items()}, qa, hdrs, raw,
                          host=hdrs.get("x-mock-host") or hdrs.get("host", ""))
                ctype = hdrs.get("content-type", "")
                if raw and "json" in ctype:
                    try:
                        req.json = json.loads(raw)
                    except ValueError:
                        req.json = None
                elif raw and "x-www-form-urlencoded" in ctype:
                    req.form = {k: v[0] for k, v in parse_qs(raw.decode(), keep_blank_values=True).items()}
                mock.calls.append(req)
                status, body, *extra = mock._answer(req)
                headers = extra[0] if extra else {}
                data = body if isinstance(body, bytes) else (b"" if body is None else json.dumps(body).encode())
                self.send_response(status)
                if not isinstance(body, bytes):
                    self.send_header("Content-Type", "application/json")
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _serve  # noqa: N815

        return H

    # ─── lifecycle ───────────────────────────────────────────────────────────
    def start(self, monkeypatch) -> str:
        """Serve on 127.0.0.1, route the SaaS hosts here, and return the mock's base URL."""
        from grc.modules.connectors import guarded_http, url_guard

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self._srv.server_address[1]}"
        monkeypatch.setenv(url_guard.ALLOW_ENV, "127.0.0.1")  # loopback is otherwise refused (on purpose)
        real_resolve, real_dispatch, hosts = url_guard._resolve, guarded_http._dispatch, self.hosts

        def resolve(host, port):  # the SaaS names pass the guard's pre-check without real DNS
            return [PUBLIC_TEST_IP] if host.lower() in hosts else real_resolve(host, port)

        def dispatch(session, method, url, *a, **kw):
            u = urlparse(str(url))
            if (u.hostname or "").lower() in hosts:
                kw["headers"] = {**(kw.get("headers") or {}), "X-Mock-Host": u.hostname}
                url = urlunparse(u._replace(scheme="http", netloc=self.base.split("//", 1)[1]))
            return real_dispatch(session, method, url, *a, **kw)

        monkeypatch.setattr(url_guard, "_resolve", resolve)
        monkeypatch.setattr(guarded_http, "_dispatch", dispatch)
        return self.base

    def stop(self) -> None:
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()

    def requests_to(self, path_regex: str, method: Optional[str] = None) -> List[Req]:
        rx = re.compile(path_regex)
        return [c for c in self.calls if rx.fullmatch(c.path) and (method is None or c.method == method)]
