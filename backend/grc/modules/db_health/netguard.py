"""SSRF guard for outbound requests made on a user's behalf (alert webhooks, endpoint checks).

Resolves the host and rejects addresses CAIVA itself lives on or cloud metadata services:
loopback, link-local (incl. 169.254.169.254), multicast, unspecified, reserved. Private networks are
allowed only where monitoring them is the point (endpoint checks), never for webhooks.
"""
from __future__ import annotations

import ipaddress
import socket
from typing import List


class BlockedAddress(ValueError):
    pass


class Unresolvable(BlockedAddress):
    pass


# Cloud metadata services that the stdlib flags do not catch (AWS IPv6 IMDS is ULA, Alibaba is not private).
_DENY = {ipaddress.ip_address("fd00:ec2::254"), ipaddress.ip_address("100.100.100.200")}


def resolve(host: str) -> List[ipaddress._BaseAddress]:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise Unresolvable(f"cannot resolve {host}: {exc}") from None
    return list({ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos})


def check_host(host: str, allow_private: bool, allow_loopback: bool = False) -> List[ipaddress._BaseAddress]:
    """Raise BlockedAddress unless every address the host resolves to is allowed; return those addresses
    (connect to one of them, not to the name again, to avoid DNS rebinding)."""
    if not host:
        raise BlockedAddress("no host")
    ips = resolve(host)
    for ip in ips:
        mapped = getattr(ip, "ipv4_mapped", None) or ip
        if (mapped in _DENY or ip in _DENY or (mapped.is_loopback and not allow_loopback) or mapped.is_link_local or mapped.is_multicast
                or mapped.is_unspecified or mapped.is_reserved):
            raise BlockedAddress(f"{host} resolves to {ip}, which CAIVA does not contact (loopback / link-local / metadata)")
        if not allow_private and not mapped.is_global:
            raise BlockedAddress(f"{host} resolves to the non-public address {ip}; webhooks must be public https URLs")
    return ips


def connect_any(ips: List[ipaddress._BaseAddress], port: int, timeout: float) -> socket.socket:
    """Connect to the first checked address that answers, IPv4 first: a dual-stack name must still work
    from a server with no IPv6 route ("Network is unreachable" on the AAAA address)."""
    err: OSError = OSError("no address to connect to")
    for ip in sorted(ips, key=lambda a: a.version):
        try:
            return socket.create_connection((str(ip), port), timeout=timeout)
        except OSError as exc:
            err = exc
    raise err
