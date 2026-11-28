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

shortcut: the host is checked when the URL is used, not pinned for the connection, so a
DNS-rebinding host can still flip between check and connect; upgrade to a pinned-address
transport like helpdesk_native/rca/ai/egress.py if that threat matters.
"""
from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlparse

ALLOW_ENV = "ALLOW_PRIVATE_CONNECTOR_HOSTS"
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class UnsafeURL(RuntimeError):
    """The URL is not http(s), or its host is / resolves to an address we may not reach."""


def _resolve(host: str, port: int) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def _allowed_hosts() -> set[str]:
    return {h.strip().lower().rstrip(".") for h in os.environ.get(ALLOW_ENV, "").split(",") if h.strip()}


def _unwrap(ip):
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        return ip.ipv4_mapped or ip.sixtofour or ip
    return ip


def refusal(ip_text: str, allow_private: bool = False) -> str | None:
    """Why this address may not be reached, or None."""
    ip = _unwrap(ipaddress.ip_address(ip_text.split("%")[0]))  # drop an IPv6 zone
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return "a link-local, unspecified or multicast address"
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
