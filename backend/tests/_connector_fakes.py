"""Offline HTTP fake for connector adapter tests (no network).

    fake = FakeHTTP(monkeypatch)
    fake.add("GET", "/api/v2/tickets/7", json={...})
    fake.add("POST", "/api/v2/tickets", status=201, json={...})

Routes match on method + a substring of the URL (first match wins, routes may
be callables `(method, url, kwargs) -> FakeResp`). Every call is recorded in
`fake.calls` as (method, url, kwargs). Unmatched calls raise AssertionError.
All adapters reach the network only through `requests.request` (directly or
via providers/_saas_http.py), so patching that one function is enough.
"""
from __future__ import annotations

import json as _json
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import requests


class FakeResp:
    def __init__(self, status: int = 200, json: Any = None, text: Optional[str] = None,
                 headers: Optional[Dict[str, str]] = None, content: Optional[bytes] = None):
        self.status_code = status
        self._json = json
        if text is None:
            text = _json.dumps(json) if json is not None else ""
        self.text = text
        self.content = content if content is not None else text.encode()
        self.headers = headers or {}
        self.ok = 200 <= status < 300

    def json(self):
        if self._json is None:
            raise ValueError("no json body")
        return self._json


Route = Tuple[str, str, Union[FakeResp, Callable[..., FakeResp]]]


class FakeHTTP:
    def __init__(self, monkeypatch):
        self.routes: List[Route] = []
        self.calls: List[Tuple[str, str, Dict[str, Any]]] = []
        monkeypatch.setattr(requests, "request", self)
        # Any adapter still using the verb helpers lands here too.
        for verb in ("get", "post", "put", "patch", "delete"):
            monkeypatch.setattr(requests, verb, self._verb(verb.upper()))
        from tests.connector_http_fake import offline_dns
        offline_dns(monkeypatch)  # the SSRF guard resolves hosts; keep it offline

    def _verb(self, method):
        return lambda url, **kw: self(method, url, **kw)

    def add(self, method: str, url_part: str, resp: Optional[Union[FakeResp, Callable]] = None, **kw):
        self.routes.append((method.upper(), url_part, resp if resp is not None else FakeResp(**kw)))
        return self

    def __call__(self, method, url, **kwargs):
        method = method.upper()
        self.calls.append((method, url, kwargs))
        assert "timeout" in kwargs, f"{method} {url} sent without a timeout"
        for m, part, resp in self.routes:
            if m == method and part in url:
                return resp(method, url, kwargs) if callable(resp) else resp
        raise AssertionError(f"unexpected request {method} {url}")

    def last(self, method: str, url_part: str = ""):
        for m, u, kw in reversed(self.calls):
            if m == method.upper() and url_part in u:
                return u, kw
        raise AssertionError(f"no {method} call matching {url_part!r}")
