"""Offline `requests` stand-in for the connector adapter tests.

`FakeHTTP(routes)` replaces requests.get/post/request. Each route is
(METHOD, url_substring, response) — the first route whose method matches and
whose substring is in the URL wins; `response` is a FakeResp or a callable
(url, kwargs) -> FakeResp. Every call is recorded in `.calls` so a test can
assert what was sent (headers, params, auth) without any network.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Tuple, Union

import requests

SECRET = "S3CRET-do-not-leak"


class FakeResp:
    def __init__(self, status: int = 200, body: Any = None, links: Dict[str, Any] = None):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body) if body is not None else ""
        self.links = links or {}
        self.headers: Dict[str, str] = {}
        self.ok = status < 400

    def json(self):
        if self._body is None:
            raise ValueError("no JSON body")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")


Route = Tuple[str, str, Union[FakeResp, Callable[[str, Dict[str, Any]], FakeResp]]]
DENY_ALL: List[Route] = [("*", "", FakeResp(401, {"error": "invalid credentials"}))]


class FakeHTTP:
    def __init__(self, routes: List[Route]):
        self.routes = routes
        self.calls: List[Tuple[str, str, Dict[str, Any]]] = []

    def _handle(self, method: str, url: str, kwargs: Dict[str, Any]) -> FakeResp:
        self.calls.append((method, url, kwargs))
        for m, sub, resp in self.routes:
            if m in ("*", method) and sub in url:
                return resp(url, kwargs) if callable(resp) else resp
        raise AssertionError(f"unexpected {method} {url}")

    def install(self, monkeypatch) -> "FakeHTTP":
        monkeypatch.setattr(requests, "get", lambda url, **kw: self._handle("GET", url, kw))
        monkeypatch.setattr(requests, "post", lambda url, **kw: self._handle("POST", url, kw))
        monkeypatch.setattr(requests, "request", lambda m, url, **kw: self._handle(m.upper(), url, kw))
        for verb in ("put", "patch", "delete"):
            monkeypatch.setattr(requests, verb, lambda url, _v=verb.upper(), **kw: self._handle(_v, url, kw))
        offline_dns(monkeypatch)
        return self


def offline_dns(monkeypatch) -> None:
    """The SSRF guard resolves hosts: names resolve to a public test address, IP literals
    to themselves (so a 127.0.0.1 URL is still refused). No network. Guarded requests
    (connectors/guarded_http.py) are still URL-checked, then handed to `requests.request`,
    which the calling fake has patched."""
    import ipaddress
    from grc.modules.connectors import guarded_http, url_guard

    monkeypatch.setattr(guarded_http, "_dispatch",
                        lambda _session, method, url, *a, **kw: requests.request(method, url, *a, **kw))

    def resolve(host, port):
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            return ["93.184.216.34"]
    monkeypatch.setattr(url_guard, "_resolve", resolve)


def assert_no_secret(*texts: Any) -> None:
    for t in texts:
        assert SECRET not in str(t), "a credential leaked into an error/result"
