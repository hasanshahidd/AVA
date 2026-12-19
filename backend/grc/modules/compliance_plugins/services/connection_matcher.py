"""Robust asset <-> integration-connection matching.

Historically an asset matched a connection ONLY when
``lower(asset.host_name) == lower(connection.console_url)`` — exact hostname.
That silently fails for real / auto-discovered inventory:

  * FQDN vs short name   — asset ``server01.corp.com`` vs connection ``server01``
  * IP-configured conn   — connection ``console_url='10.0.0.5'`` and an asset
                           whose ``host_name`` is a name but whose ``ip_address``
                           is 10.0.0.5 (or vice-versa)
  * asset known by IP    — discovery populated ``host_name`` with an IP

…all of which leave a scannable asset showing "not connected".

This widens the match to **hostname + IP + FQDN-short-name** while staying
*exact* on each key (no fuzzy/substring guessing that could mis-target a scan
at the wrong host). Priority is exact-host → IP → short-name, so the safest
match always wins; short-name is last because two hosts can share a short name
across domains (the one accepted ceiling — documented, not silently fuzzy).

Usage mirrors the old ``connections_by_host`` dict pattern:

    index = build_index(connections)          # once per request
    conns = candidates_for_asset(asset, index) # best-key-first, de-duped
    conn  = conns[0] if conns else None

Asset binding (software tracked from a host): a login saved FOR one asset carries
``credentials_extra_json["asset_id"]``. It serves that asset only, found first under
the ``#asset:<id>`` key, never another asset that shares the host's name. A software
asset (an application with a parent host) is otherwise served only by the host's OS
login (WinRM / SSH), so PostgreSQL's login on a host can never be attached to Chrome
on the same host.
"""
from __future__ import annotations

import ipaddress
from typing import List, Optional


def _norm(s) -> str:
    return (s or "").strip().lower()


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def _short(host: str) -> str:
    """``server01.corp.com`` -> ``server01``. IPs and bare names unchanged."""
    h = _norm(host)
    if not h or _is_ip(h):
        return h
    return h.split(".", 1)[0]


def _conn_keys(console_url) -> set:
    """Every key a connection can be found under: its console_url, the host
    part if it's URL-ish (``https://host:443/x`` -> ``host``), and the
    short-name of that."""
    cu = _norm(console_url)
    if not cu:
        return set()
    host = cu.split("://", 1)[-1].split("/", 1)[0]
    # strip a trailing :port (but not the ip itself)
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    keys = {cu, host, _short(host)}
    return {k for k in keys if k}


# the host's own OS logins: the only unbound connections a software asset may use (room scan through its host)
OS_LOGIN_TYPES = ("windows_winrm", "linux_ssh", "netdev_ssh")


def bound_asset_id(connection) -> Optional[int]:
    """The asset a connection was saved for (credentials_extra_json["asset_id"]), else None."""
    extra = getattr(connection, "credentials_extra_json", None)
    if isinstance(extra, dict) and extra.get("asset_id") not in (None, ""):
        try:
            return int(extra["asset_id"])
        except (TypeError, ValueError):
            return None
    return None


def is_software_asset(asset) -> bool:
    """A software tracked as its own asset from a host (Track as asset)."""
    return bool(getattr(asset, "parent_asset_id", None)) and (getattr(asset, "asset_type", "") or "") == "application"


def may_serve(asset, connection) -> bool:
    """Can this connection scan / describe this asset? A bound login serves only its asset; a software asset takes
    an unbound connection only when it is its host's OS login."""
    b = bound_asset_id(connection)
    if b is not None:
        return b == getattr(asset, "id", None)
    if is_software_asset(asset):
        return getattr(connection, "integration_type", None) in OS_LOGIN_TYPES
    return True


def build_index(connections) -> dict:
    """key -> list[connection], encounter order preserved (first-added wins
    the ordering, matching the old dict-build behaviour). A bound connection is
    also filed under ``#asset:<id>``."""
    idx: dict = {}
    for c in connections:
        b = bound_asset_id(c)
        if b is not None:
            idx.setdefault(f"#asset:{b}", []).append(c)
        for k in _conn_keys(getattr(c, "console_url", None)):
            idx.setdefault(k, []).append(c)
    return idx


def _asset_keys(asset) -> List[str]:
    """Ordered lookup keys for an asset: its own binding, exact host, IP, then host short-name."""
    host = _norm(getattr(asset, "host_name", ""))
    ip = _norm(getattr(asset, "ip_address", ""))
    out: List[str] = [f"#asset:{asset.id}"] if getattr(asset, "id", None) is not None else []
    for k in (host, ip, _short(host)):
        if k and k not in out:
            out.append(k)
    return out


def candidates_for_asset(asset, index: dict) -> list:
    """Connections targeting this asset, best-key-first (exact host > IP >
    short-name), de-duplicated, order-preserving."""
    seen = set()
    out: list = []
    for k in _asset_keys(asset):
        for c in index.get(k, []):
            if id(c) not in seen and may_serve(asset, c):
                seen.add(id(c))
                out.append(c)
    return out


def preferred_runner_for_asset(a) -> Optional[str]:
    """Derive the integration_type the operator likely wants to probe
    for this asset. Reads vendor first (operator-curated, more reliable
    than os_normalized which may be missing on manual rows), then os."""
    v = (a.vendor or "").lower().strip()
    if v == "postgresql": return "postgres_sql"
    if v == "mysql": return "mysql_sql"
    if v == "oracle": return "oracle_sql"
    # vendor='Microsoft' can mean Windows OR MSSQL — disambiguate by
    # asset_type. Application + Microsoft → SQL Server.
    if v == "microsoft" and (a.asset_type or "") == "application":
        return "mssql_sql"
    if v == "iis": return "windows_winrm"
    if v in ("apache", "nginx", "tomcat", "red hat"): return "linux_ssh"
    # OS-normalized signal is the secondary source.
    k = (a.os_normalized or "").lower()
    if k.startswith("postgresql") or k.startswith("postgres"): return "postgres_sql"
    if k.startswith("mysql") or k.startswith("mariadb"): return "mysql_sql"
    if k.startswith("mssql") or k.startswith("sql-server"): return "mssql_sql"
    if k.startswith("oracle-db") or k.startswith("oracle"): return "oracle_sql"
    if k.startswith("windows") or k.startswith("iis"): return "windows_winrm"
    if any(k.startswith(p) for p in ("ubuntu","linux","debian","centos","rhel","amazon-linux","rocky","almalinux","oraclelinux","tomcat","apache","nginx")):
        return "linux_ssh"
    return None


def pick_for_asset(asset, connections):
    """THE connection a per-asset scan binds to (and the asset page names as its saved login): among the
    connections targeting the asset (candidates_for_asset), the one of the runner the asset needs
    (preferred_runner_for_asset: a PostgreSQL child of a Windows host -> its postgres_sql login, not the host's
    WinRM login), else the best-key match. None when nothing targets the asset.
    One PC = one method: once an agent took the host over, its connection wins over an older agentless login
    ("Discovery — <host>"); a revoked agent's connection is inactive, so the agentless one serves again."""
    cands = sorted(candidates_for_asset(asset, build_index(connections)),
                   key=lambda c: not getattr(c, "assigned_collector_agent_id", None))   # stable: agent first
    want = preferred_runner_for_asset(asset)
    fit = next((c for c in cands if c.integration_type == want), None) if want else None
    return fit or (cands[0] if cands else None)


if __name__ == "__main__":  # runnable self-check: python -m ...connection_matcher
    class C:
        def __init__(self, url): self.console_url = url
    class A:
        def __init__(self, host="", ip=""): self.host_name = host; self.ip_address = ip

    c_host = C("DESKTOP-CE3EFJB")
    c_ip = C("10.0.0.5")
    c_url = C("https://vc01.corp.com:443")
    idx = build_index([c_host, c_ip, c_url])

    # exact hostname (case-insensitive) — the case that already worked
    assert candidates_for_asset(A(host="desktop-ce3efjb"), idx)[0] is c_host
    # FQDN asset -> short-name connection
    assert candidates_for_asset(A(host="DESKTOP-CE3EFJB.corp.local"), idx)[0] is c_host
    # IP-configured connection matched by the asset's ip_address
    assert candidates_for_asset(A(host="web01", ip="10.0.0.5"), idx)[0] is c_ip
    # URL console_url matched by host part
    assert candidates_for_asset(A(host="vc01.corp.com"), idx)[0] is c_url
    # short-name of a URL host
    assert candidates_for_asset(A(host="vc01"), idx)[0] is c_url
    # no common key -> no match (never mis-target)
    assert candidates_for_asset(A(host="unknown-host", ip="192.168.9.9"), idx) == []
    # exact host wins over short-name collision ordering
    print("connection_matcher self-check: OK")
