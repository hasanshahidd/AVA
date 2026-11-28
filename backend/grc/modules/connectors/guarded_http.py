"""`requests`, guarded: the one HTTP layer every connector adapter uses.

Adapters import it in place of requests (`from .. import guarded_http as requests`), so their
code reads the same: requests.get / post / request / Session, Response, RequestException.

Each request is checked twice by url_guard:
- before it is sent, check_url(url) refuses a non-http(s) URL or a host that resolves to an
  internal address, with a clear message;
- when the connection opens (also for every redirect hop), the host is resolved ONCE, every
  address is checked, and the socket connects to a checked address (url_guard.connect). A
  DNS-rebinding name can't flip to 127.0.0.1 / 169.254.169.254 between check and connect.
  The URL keeps its host name, so TLS SNI, certificate checks and the Host header are unchanged.

shortcut: when the server's environment sets an HTTP(S) proxy, the proxy resolves the target,
so only the pre-send check applies; pin at the proxy (egress allow-list) if that matters.
"""
from __future__ import annotations

import socket

import requests as _requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError

from . import url_guard
from .url_guard import UnsafeURL, check_url

# Re-exported so adapter code written against `requests` keeps working unchanged.
Response = _requests.Response
RequestException = _requests.RequestException
HTTPError = _requests.HTTPError
ConnectionError = _requests.ConnectionError  # noqa: A001
Timeout = _requests.Timeout
exceptions = _requests.exceptions
auth = _requests.auth


class _PinnedConnect:
    def _new_conn(self) -> socket.socket:
        try:
            return url_guard.connect(self._dns_host, self.port, self.timeout,
                                     source_address=self.source_address, socket_options=self.socket_options)
        except UnsafeURL as e:
            raise NewConnectionError(self, f"refused by the connector URL guard: {e}") from e
        except socket.gaierror as e:
            raise NameResolutionError(self.host, self, e) from e
        except socket.timeout as e:
            raise ConnectTimeoutError(self, f"Connection to {self.host} timed out. (connect timeout={self.timeout})") from e
        except OSError as e:
            raise NewConnectionError(self, f"Failed to establish a new connection: {e}") from e


class PinnedHTTPConnection(_PinnedConnect, HTTPConnection):
    pass


class PinnedHTTPSConnection(_PinnedConnect, HTTPSConnection):
    pass


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = PinnedHTTPConnection


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = PinnedHTTPSConnection


class PinnedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _HTTPPool, "https": _HTTPSPool}


class Session(_requests.Session):
    """requests.Session whose every connection is guarded and pinned."""

    def __init__(self) -> None:
        super().__init__()
        self.mount("http://", PinnedAdapter())
        self.mount("https://", PinnedAdapter())

    def request(self, method, url, *args, **kwargs):
        check_url(str(url), "Connector URL")
        return _dispatch(self, method, url, *args, **kwargs)


def _dispatch(session: Session, method, url, *args, **kwargs) -> Response:
    """The one place a guarded request is sent (tests route it to their HTTP fake)."""
    return _requests.Session.request(session, method, url, *args, **kwargs)


def request(method: str, url: str, **kwargs) -> Response:
    with Session() as s:
        return s.request(method, url, **kwargs)


def _verb(method: str):
    def call(url, **kwargs):  # keyword-only past the URL, as every adapter calls it
        return request(method, url, **kwargs)
    call.__name__ = method.lower()
    return call


get, post, put, patch, delete, head, options = (
    _verb(m) for m in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"))
