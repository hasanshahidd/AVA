# Ported from Avacom (avacom/ai/egress.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Where a tenant's AI client may connect. Settings → AI takes any address; the server decides
which machines that address may reach.

The host is resolved when the client connects, every address it resolves to is checked, and the
connection goes to a checked address, so a name that resolves elsewhere later (DNS rebinding) or an
address written another way (0xa9fea9fe, 2852039166) gains nothing. Redirects are not followed, and
no proxy or .netrc from the server's environment is used.

Never reached: link-local addresses (169.254.0.0/16 and fe80::/10, where the cloud metadata
services answer), the metadata addresses outside them (AWS fd00:ec2::254, Azure 168.63.129.16,
Alibaba 100.100.100.200, Oracle 192.0.0.192), and unspecified, multicast and reserved addresses.
Loopback only when AVACOM_AI_ALLOWED_NETWORKS lists it, for a model on the same server.
Private addresses (10/8, 172.16/12, 192.168/16, fc00::/7) are allowed: a bank's own model sits there.
CAIVA's AI model connections (grc.modules.ai_models) pass ``private_ok=False`` unless the connection allows the
private network: every address that is not globally routable is then refused too.
"""

import ipaddress
import os
import socket

import anyio.to_thread
import httpcore
import httpx
from httpcore._backends.auto import AutoBackend

ALLOWED_NETWORKS_ENV = "AVACOM_AI_ALLOWED_NETWORKS"  # comma-separated, e.g. 127.0.0.1/32,::1/128
METADATA = tuple(ipaddress.ip_network(network) for network in (
    "fd00:ec2::254/128", "168.63.129.16/32", "100.100.100.200/32", "192.0.0.192/32"))
NAT64 = ipaddress.ip_network("64:ff9b::/96")
THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")

Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class AddressRefused(httpcore.ConnectError):
    """The AI service's host is, or resolves to, an address AVACOM may not reach."""


def allowed_networks() -> list:
    networks = []
    for text in os.environ.get(ALLOWED_NETWORKS_ENV, "").split(","):
        try:
            networks.append(ipaddress.ip_network(text.strip(), strict=False))
        except ValueError:
            continue  # an empty or malformed entry allows nothing
    return networks


def _embedded(address: Address) -> Address | None:
    """The IPv4 address an IPv6 one carries (::ffff:a.b.c.d, 2002:..., 64:ff9b::a.b.c.d)."""
    if not isinstance(address, ipaddress.IPv6Address):
        return None
    if address in NAT64:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address.ipv4_mapped or address.sixtofour


def refused(address: Address, private_ok: bool = True) -> str | None:
    """Why the AI client may not connect to this address, or None. ``private_ok=False``: also refuse every
    address that is not globally routable (private, CGNAT, unique-local)."""
    inner = _embedded(address)
    if inner is not None:
        return refused(inner, private_ok)
    if address.is_link_local or any(address in network for network in METADATA):
        return "a link-local or cloud metadata address"
    if address.is_unspecified or address in THIS_NETWORK:
        return "an unspecified address"
    if address.is_loopback:
        if any(address in network for network in allowed_networks()):
            return None
        return f"a loopback address, which needs {ALLOWED_NETWORKS_ENV} on the server"
    if address.is_multicast or address.is_reserved:
        return "a multicast or reserved address"
    if not private_ok and not address.is_global:
        return "a private network address, which the connection must allow"
    return None


def checked(host: str, port: int, private_ok: bool = True) -> str:
    """The address to connect to; every address the host resolves to must be allowed."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise httpcore.ConnectError("the AI service's host name could not be resolved") from exc
    addresses = list(dict.fromkeys(info[4][0] for info in found))
    for text in addresses:
        reason = refused(ipaddress.ip_address(text.split("%")[0]), private_ok)  # without an IPv6 zone
        if reason:
            raise AddressRefused(f"the AI service's host resolves to {reason}")
    if not addresses:
        raise httpcore.ConnectError("the AI service's host name could not be resolved")
    return addresses[0]


class _CheckedBackend(httpcore.SyncBackend):
    """Connects to a checked address; TLS still names and verifies the host as written."""

    def __init__(self, private_ok: bool = True):
        self.private_ok = private_ok

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return super().connect_tcp(checked(host, port, self.private_ok), port, timeout=timeout,
                                   local_address=local_address, socket_options=socket_options)


class _CheckedAsyncBackend(AutoBackend):
    """The async twin of _CheckedBackend (the resolver runs in a worker thread)."""

    def __init__(self, private_ok: bool = True):
        self.private_ok = private_ok

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        address = await anyio.to_thread.run_sync(checked, host, port, self.private_ok)
        return await super().connect_tcp(address, port, timeout=timeout, local_address=local_address,
                                         socket_options=socket_options)


def http_client(timeout: float | None, private_ok: bool = True) -> httpx.Client:
    """The HTTP client of a tenant's AI service."""
    transport = httpx.HTTPTransport(retries=0)
    transport._pool._network_backend = _CheckedBackend(private_ok)  # httpx 0.26 takes no backend of its own
    return httpx.Client(transport=transport, follow_redirects=False, trust_env=False,
                        timeout=timeout if timeout is not None else 600)


def async_http_client(timeout: float | None, private_ok: bool = True) -> httpx.AsyncClient:
    """The async HTTP client of a tenant's AI service (streamed answers)."""
    transport = httpx.AsyncHTTPTransport(retries=0)
    transport._pool._network_backend = _CheckedAsyncBackend(private_ok)
    return httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False,
                             timeout=timeout if timeout is not None else 600)
