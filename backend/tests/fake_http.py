"""Tiny `requests` stand-in for connector tests: no network.

    http = FakeHTTP(monkeypatch)
    http.route("post", "/oauth2/token", 200, {"access_token": "t"})
    http.pages("get", "/alerts", page1, page2)            # served in order

Routes match on method + URL substring, first match wins. `pages()` serves its
bodies in order and then keeps repeating the last. `http.calls` records
(method, url, kwargs) so tests can assert on what was sent.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

import requests


class FakeResp:
    def __init__(self, status: int, body: Any = None, text: str = "", headers: Any = None):
        self.status_code = status
        self.headers = headers or {}
        self._body = body
        self.text = text or (str(body) if body is not None else "")

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


class FakeHTTP:
    def __init__(self, monkeypatch):
        self.routes: List[Tuple[str, str, int, List[Any], str]] = []
        self.calls: List[Tuple[str, str, Dict[str, Any]]] = []
        for verb in ("get", "post", "put", "patch", "delete"):
            monkeypatch.setattr(requests, verb, self._verb(verb))
        http = self

        class _Session:
            def __init__(self):
                self.headers: Dict[str, str] = {}
                self.auth = None
                self.verify = True

            def __getattr__(self, verb):
                return http._verb(verb)

        monkeypatch.setattr(requests, "Session", _Session)
        monkeypatch.setattr(requests, "request", lambda method, url, **kw: self._verb(method.lower())(url, **kw))
        from tests.connector_http_fake import offline_dns
        offline_dns(monkeypatch)  # guarded_http checks the URL, then lands in requests.request above

    def route(self, method: str, needle: str, status: int = 200, body: Any = None, text: str = ""):
        self.routes.append((method.lower(), needle, status, [body], text))
        return self

    def pages(self, method: str, needle: str, *bodies: Any, status: int = 200):
        """Serve `bodies` in order (pagination), repeating the last one."""
        self.routes.append((method.lower(), needle, status, list(bodies), ""))
        return self

    def _verb(self, verb: str):
        def call(url, **kwargs):
            self.calls.append((verb, url, kwargs))
            for m, needle, status, bodies, text in self.routes:
                if m == verb and needle in url:
                    body = bodies.pop(0) if len(bodies) > 1 else bodies[0]
                    return FakeResp(status, body, text)
            raise AssertionError(f"unexpected {verb.upper()} {url}")
        return call

    def sent(self, verb: str, needle: str) -> List[Dict[str, Any]]:
        return [kw for m, url, kw in self.calls if m == verb and needle in url]

