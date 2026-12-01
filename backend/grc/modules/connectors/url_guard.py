"""SSRF guard for operator-supplied outbound URLs (connector base URLs, chat webhooks).

http/https only, and every address the host resolves to must be a public one: loopback,
link-local (169.254.169.254 cloud metadata, fe80::/10), private (10/8, 172.16/12,
192.168/16, fc00::/7), shared, reserved, unspecified and multicast addresses are refused,
IPv4 and IPv6 alike (an IPv4 address wrapped in IPv6, e.g. ::ffff:127.0.0.1, is checked
as the IPv4 it carries).

Banks run Jira / ServiceNow / Remedy on-prem on private addresses: name such hosts
(exactly as written in the URL, a name or an IP) in ALLOW_PRIVATE_CONNECTOR_HOSTS=host1,host2
on the server and they may resolve to private addresses. Link-local / metadata stays refused
even then.

Every connector adapter reaches the network through guarded_http.py (HTTP) or connect()
below (raw sockets, e.g. SMTP): the URL is checked before the request, and the connection
itself resolves the host ONCE, checks every address, and connects to a checked address, so
a DNS-rebinding host can't flip between check and connect. TLS SNI and the Host header stay
the host name, so certificates verify as usual.
"""
from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlparse

ALLOW_ENV = "ALLOW_PRIVATE_CONNECTOR_HOSTS"
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_V4COMPAT = ipaddress.ip_network("::/96")
# cloud metadata services outside link-local (AWS IPv6, Azure wireserver, Alibaba, Oracle)
_METADATA = tuple(ipaddress.ip_network(n) for n in (
    "fd00:ec2::254/128", "168.63.129.16/32", "100.100.100.200/32", "192.0.0.192/32"))


class UnsafeURL(RuntimeError):
    """The URL is not http(s), or its host is / resolves to an address we may not reach."""


def _resolve(host: str, port: int) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def _allowed_hosts() -> set[str]:
    return {h.strip().lower().rstrip(".") for h in os.environ.get(ALLOW_ENV, "").split(",") if h.strip()}


def _unwrap(ip):
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64 or (ip in _V4COMPAT and int(ip) > 1):  # ::7f00:1 (deprecated IPv4-compatible) = 127.0.0.1
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        return ip.ipv4_mapped or ip.sixtofour or ip
    return ip


def refusal(ip_text: str, allow_private: bool = False) -> str | None:
    """Why this address may not be reached, or None."""
    ip = _unwrap(ipaddress.ip_address(ip_text.split("%")[0]))  # drop an IPv6 zone
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast or any(ip in n for n in _METADATA):
        return "a link-local, metadata, unspecified or multicast address"
    if ip.is_global:
        return None
    return None if allow_private else "a private, loopback or reserved address"


def check_url(url: str, label: str = "URL") -> str:
    """Return the URL unchanged when it is safe to call; raise UnsafeURL otherwise."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UnsafeURL(f"{label}: URL must be an http(s) URL")
    host = parsed.hostname.lower().rstrip(".")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = _resolve(host, port)
    except (OSError, UnicodeError, ValueError) as exc:
        raise UnsafeURL(f"{label}: the host name could not be resolved") from exc
    if not addresses:
        raise UnsafeURL(f"{label}: the host name could not be resolved")
    allow_private = host in _allowed_hosts()
    for addr in addresses:
        reason = refusal(addr, allow_private)
        if reason:
            raise UnsafeURL(f"{label}: the host resolves to {reason}; on-prem hosts must be listed in {ALLOW_ENV}")
    return url


def checked_addresses(host: str, port: int) -> list[str]:
    """Resolve `host` once and return its addresses, raising UnsafeURL unless every one is
    allowed (allow-list by the host name as written, like check_url)."""
    name = (host or "").lower().rstrip(".").strip("[]")
    try:
        addresses = list(dict.fromkeys(_resolve(name, port)))
    except (OSError, UnicodeError, ValueError) as exc:
        raise UnsafeURL(f"{name}: the host name could not be resolved") from exc
    if not addresses:
        raise UnsafeURL(f"{name}: the host name could not be resolved")
    allow_private = name in _allowed_hosts()
    for addr in addresses:
        reason = refusal(addr, allow_private)
        if reason:
            raise UnsafeURL(f"{name} resolves to {reason}; on-prem hosts must be listed in {ALLOW_ENV}")
    return addresses


def connect(host: str, port: int, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None,
            socket_options=None) -> socket.socket:
    """A TCP connection to a CHECKED address of `host` (the pinned connect every guarded
    transport uses). Tries each checked address in turn, like socket.create_connection."""
    from urllib3.util import connection as _conn  # same socket setup urllib3 uses

    last: Exception = OSError(f"{host}: no address to connect to")
    for addr in checked_addresses(host, port):
        try:
            return _conn.create_connection((addr, port), timeout, source_address=source_address,
                                           socket_options=socket_options)
        except OSError as exc:
            last = exc
    raise last
