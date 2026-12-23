"""Deep collection — turn a discovered network host into a fully-profiled asset.

A network sweep only proves a host is up. The answers an operator actually wants
— what OS, what software, is there antivirus / an EDR — come from an
AUTHENTICATED probe. This module runs that probe against the hosts a run just
resolved, using the stored CredentialProfiles, and writes the result onto the
asset (installed software → detected_software_json, and via apply_posture the
antivirus/EDR posture).

It reuses the existing agentless collectors (collect_windows / collect_linux),
driven directly from a credential profile — no IntegrationConnection needed.

Safety / isolation:
  * Only runs when the tenant has an active winrm/ssh credential; otherwise a
    complete no-op (no logins attempted).
  * Each host is probed inside its own savepoint, so one unreachable or
    auth-failing host never rolls back another host's collected inventory.
  * Bounded per run so a huge sweep can't fan out into thousands of logins in
    one pass.
"""
from __future__ import annotations

from grc.services.asset_change_log import change_source
import copy
import ipaddress
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from grc.crypto import decrypt_secret
from grc.models import (
    ITAsset, DiscoveryRun, DiscoveryObservation, CredentialProfile,
    IntegrationConnection,
)

logger = logging.getLogger(__name__)



def transport_for_observation(obs: DiscoveryObservation) -> Optional[str]:
    """windows | linux | None, from the sweep evidence alone.

    An unclaimed observation has no asset row to consult, so the open ports are
    all we have: 445/3389 → Windows, 22 → Linux. This is what lets a Windows
    login be tried ONLY against Windows devices — trying a WinRM credential
    against a Linux box is a guaranteed failed login, and enough failed logins
    against a domain account trips lockout.
    """
    raw = obs.raw if isinstance(obs.raw, dict) else {}
    guess = str(raw.get("os_guess") or raw.get("os") or "").lower()
    if guess.startswith("windows"):
        return "windows"
    if guess.startswith(("linux", "ubuntu", "debian", "rhel", "centos")):
        return "linux"
    ports = raw.get("open_ports") or []
    # RDP / WinRM / RPC are Windows-only doors. SMB (445) alone is not: Linux file
    # servers run Samba, so an SSH box with 445 open is a Linux host, not Windows.
    if 3389 in ports or 5985 in ports or 5986 in ports or 135 in ports:
        return "windows"
    if 22 in ports:
        return "linux"
    if 445 in ports:
        return "windows"
    return None


# Login preference when a host answers on several: a real host login beats a
# read-only one. WinRM/SSH give a full credentialed collect; WMI is the Windows
# fallback when WinRM is off; SNMP is read-only device data.
LOGIN_METHOD_ORDER = ("winrm", "ssh", "wmi", "snmp")


def login_methods_from(ports, evidence=None) -> list:
    """The login methods a set of open ports + evidence imply, best-first.
    Pulled out so a MULTI-NIC host (one machine, several interfaces) can be
    judged on the UNION of every NIC's ports, not one interface at a time."""
    try:
        pset = {int(p) for p in (ports or [])}
    except (TypeError, ValueError):
        pset = set()
    ev = [str(e).lower() for e in (evidence or [])]
    found = []
    if pset & {5985, 5986}:
        found.append("winrm")
    if 22 in pset:
        found.append("ssh")
    if 135 in pset:
        found.append("wmi")
    if 161 in pset or any("snmp" in e for e in ev):
        found.append("snmp")
    return [m for m in LOGIN_METHOD_ORDER if m in found]


def login_methods_for_observation(obs: DiscoveryObservation) -> list:
    """Which login methods this device accepts, from what the sweep SAW — WinRM
    (5985/6), SSH (22), WMI/DCOM (135) or SNMP (161 / an SNMP fingerprint).
    Best-first; empty = no login service answered."""
    raw = obs.raw if isinstance(obs.raw, dict) else {}
    return login_methods_from(raw.get("open_ports"), raw.get("evidence"))


def agentless_port_state(obs: DiscoveryObservation, transport: str) -> str:
    """'open' | 'closed' | 'unknown' — is the port the collector will dial
    actually listening?

    Windows discovery finds hosts on 445 (SMB), but the agentless collector
    talks WinRM on 5985/5986. Those are different services: a machine can answer
    on 445 all day with WinRM switched off, which is the default on a
    workstation. Attempting anyway costs a 65-second connect timeout per host
    and then reports "login failed", which reads as a bad password and sends the
    operator to fix the wrong thing.

    'unknown' is returned when the sweep that produced this observation never
    probed the relevant port, so an older observation is never mistaken for
    evidence that the port is shut.
    """
    raw = obs.raw if isinstance(obs.raw, dict) else {}
    probed = raw.get("probed_ports")
    open_ports = raw.get("open_ports") or []
    wanted = (135,) if transport == "wmi" else ((5985, 5986) if transport == "windows" else (22,))
    if not probed or not any(p in probed for p in wanted):
        return "unknown"
    return "open" if any(p in open_ports for p in wanted) else "closed"


# ── Discovery→kind bridge ───────────────────────────────────────────────────
# Map an OPEN SERVICE PORT seen by the sweep to the typed collector that can
# inventory it with its OWN credential kind — so a discovered Postgres box can
# be connected AS a database (databases/schemas/extensions), not merely as a
# generic host. Cloud kinds (aws/azure/do) have no LAN port — wizard-only.
SERVICE_SUGGESTIONS: tuple = (
    # (port, credential kind, integration_type, label, default port)
    (5432, "postgres", "postgres_sql", "PostgreSQL", 5432),
    (3306, "mysql",    "mysql_sql",    "MySQL",      3306),
    (1433, "mssql",    "mssql_sql",    "SQL Server", 1433),
    (1521, "oracle",   "oracle_sql",   "Oracle DB",  1521),
    (6443, "k8s",      "k8s_api",      "Kubernetes", 6443),
    (636,  "ldap",     "ldap_query",   "LDAPS / AD", 636),
    (389,  "ldap",     "ldap_query",   "LDAP / AD",  389),
    (23,   "cisco",    "netdev_ssh",   "Network device (SSH)", 22),  # telnet gear → try SSH mgmt
)

def service_suggestions_for(open_ports) -> List[Dict[str, Any]]:
    """Which typed connects make sense for this device, from sweep evidence.
    De-duplicated by kind (LDAPS wins over LDAP when both answer)."""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    ports = set(open_ports or [])
    for port, kind, itype, label, dport in SERVICE_SUGGESTIONS:
        if port in ports and kind not in seen:
            seen.add(kind)
            out.append({"kind": kind, "integration_type": itype, "label": label,
                        "port": port, "default_port": dport})
    return out


def typed_credentials_dict(kind: str, ip: str, port: int, username: str,
                           password: str, database: Optional[str] = None) -> Dict[str, Any]:
    """Build the creds dict a typed platform collector expects, keyed by its
    prefix contract ({kind}_host/_port/_username/_password; cisco uses ssh_*).
    Secrets stay in-memory only — never logged, never persisted here."""
    if kind == "cisco":
        return {"ssh_host": ip, "ssh_port": port or 22,
                "ssh_username": username, "ssh_password": password,
                "ssh_accept_unknown_hosts": "1"}
    if kind == "ldap":
        return {"ldap_host": ip, "ldap_port": port or 389,
                "ldap_use_ssl": bool(port == 636),
                "ldap_bind_dn": username, "ldap_username": username,
                "ldap_password": password}
    if kind == "k8s":
        return {"k8s_server": f"https://{ip}:{port or 6443}",
                "k8s_token": password}
    if kind == "snmp":
        # No login — the SNMPv2c community string rides in the `password` field.
        return {"snmp_host": ip, "snmp_port": port or 161, "snmp_community": password or "public"}
    d = {f"{kind}_host": ip, f"{kind}_port": port,
         f"{kind}_username": username, f"{kind}_password": password}
    if database:
        d[f"{kind}_database"] = database
        if kind == "oracle":    # the collector and the CIS checks log in to a service
            d["oracle_service_name"] = database
    return d


# Same budget the discovery sweep uses (executor._PROBE_TIMEOUT). The live
# re-check MUST be at least as patient as the sweep that recorded the port open,
# or a WinRM host the sweep saw at 2.5s over a VPN/IPsec tunnel fails this
# "try anyway" re-check as "service not reachable" — the exact false negative.
# Kept on the same DISCOVERY_PROBE_TIMEOUT knob so cranking it fixes BOTH paths.
_LIVE_PORT_TIMEOUT = float(os.getenv("DISCOVERY_PROBE_TIMEOUT", "2.5"))


def live_port_open(ip: Optional[str], ports, timeout: float = _LIVE_PORT_TIMEOUT) -> bool:
    """Fresh TCP check of the login port RIGHT NOW — overrides the (possibly stale)
    sweep result. This is what makes "try anyway" real: a box whose WinRM the sweep
    marked closed but that has since been enabled will connect, and a box that's
    truly off fails in a probe-timeout or two (not a 65s WinRM handshake timeout),
    reported as 'unreachable' — a connection error, never a bad-password lockout.
    """
    import socket
    if not ip:
        logger.warning("live_port_open: no IP given (ports=%s) -> not reachable", list(ports))
        return False
    errs = []
    for p in ports:
        try:
            with socket.create_connection((str(ip), int(p)), timeout=timeout):
                logger.info("live_port_open: %s:%s OPEN (timeout=%.1fs)", ip, p, timeout)
                return True
        except OSError as e:  # diagnostic: name the exact reason each port failed
            errs.append(f"{p}={type(e).__name__}:{e}")
            continue
    # ponytail: diagnostic WARNING (always visible) — refused/timed-out=service off or firewalled,
    # 'no route'/'unreachable'=vantage can't reach this LAN (needs a collector on-net, not a timeout bump)
    logger.warning("live_port_open: %s NOT reachable on %s (timeout=%.1fs) [%s]",
                   ip, list(ports), timeout, "; ".join(errs))
    return False


def classify_collect_error(exc: Exception) -> str:
    """'unreachable' | 'auth' | 'error' — what kind of failure this was.

    A connect timeout and a rejected password are not the same event and must
    not carry the same label: one means the service is off or firewalled, the
    other means the credential is wrong.
    """
    text = f"{type(exc).__name__}: {exc}".lower()
    if any(k in text for k in ("connecttimeout", "timed out", "connection refused",
                               "max retries exceeded", "no route to host",
                               "network is unreachable", "getaddrinfo",
                               "name or service not known", "connectionerror")):
        return "unreachable"
    if any(k in text for k in ("401", "unauthorized", "access is denied", "access denied",
                               "authentication", "auth failed", "bad username",
                               "logon failure", "permission denied")):
        return "auth"
    return "error"


def infer_internet_facing(ip: Optional[str]) -> Optional[bool]:
    """Derive network exposure from the address itself.

    A globally-routable address is reachable from the internet by definition.
    RFC1918 / loopback / link-local / CGNAT space is not — with one honest
    caveat: a private host can still be published via NAT or a port-forward,
    and no local scan can see that. So a False here means "not exposed by its
    address", which is the correct default, and the operator can still tick the
    box in Edit if the host is published.

    Returns None when the address can't be parsed, so callers leave the field
    alone rather than guessing.
    """
    if not ip:
        return None
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return None
    if addr.is_loopback or addr.is_link_local or addr.is_private or addr.is_reserved:
        return False
    return bool(addr.is_global)


def link_orphan_vulns_to_asset(db: Session, asset) -> int:
    """Retro-link scanner findings that were imported BEFORE this asset existed.

    A Nessus/Tenable finding carries the scanned host name. If the asset didn't
    exist yet at import time (e.g. the scan landed before network discovery
    created the host), the finding stayed unlinked. When the asset is later
    created, link any finding whose ``affected_host`` matches this asset's
    host_name / fqdn / ip — the SAME name-first/IP-last identity the scanner sync
    uses — so the register and inventory converge instead of drifting. Best-effort:
    never raises into the caller (a link failure must not fail asset creation)."""
    import logging
    from sqlalchemy import or_, func, String
    from grc.models import Vulnerability, VulnerabilityAssetLink
    try:
        names = {n.lower() for n in (getattr(asset, "host_name", None), getattr(asset, "fqdn", None)) if n}
        ip = getattr(asset, "ip_address", None)
        conds = []
        if names:
            conds.append(func.lower(Vulnerability.affected_host).in_(names))
        if ip:
            conds.append(Vulnerability.affected_host == ip)
        # Nessus findings carry the scanner's internal id in affected_host, so the two
        # matches above never fire for them. They DO carry the real machine identity in
        # host_identity ({host_name, ip}) — match on that too, so a finding imported
        # BEFORE its machine was discovered links itself the moment the machine arrives.
        # JSON column → compare as text (portable across PG/SQLite).
        for n in names:
            conds.append(func.lower(func.cast(Vulnerability.host_identity, String)).like(f'%"host_name": "{n}"%'))
        if ip:
            conds.append(func.cast(Vulnerability.host_identity, String).like(f'%"ip": "{ip}"%'))
        if not conds:
            return 0
        vulns = db.query(Vulnerability).filter(
            Vulnerability.tenant_id == asset.tenant_id,
            Vulnerability.affected_host.isnot(None),
            or_(*conds),
        ).all()
        linked = 0
        for v in vulns:
            if db.query(VulnerabilityAssetLink.id).filter(
                VulnerabilityAssetLink.vulnerability_id == v.id,
                VulnerabilityAssetLink.asset_id == asset.id,
            ).first():
                continue
            db.add(VulnerabilityAssetLink(
                vulnerability_id=v.id, asset_id=asset.id,
                impact_on_asset="Detected by scanner on this host",
                created_by=None, link_source="scanner", auto_linked=True,
            ))
            linked += 1
        if linked:  # the asset may already have these CVEs from another source: one finding per asset + CVE
            from grc.services import same_finding
            db.flush()
            same_finding.merge_asset(db, asset.tenant_id, asset.id)
        return linked
    except Exception:
        logging.getLogger(__name__).exception(
            "link_orphan_vulns_to_asset failed (non-fatal) for asset %s",
            getattr(asset, "id", "?"),
        )
        return 0


def _resolve_or_create_asset(db: Session, obs: DiscoveryObservation) -> Tuple[ITAsset, bool]:
    """Link this observation to an EXISTING asset when identity resolution finds
    exactly one confident match; otherwise create a fresh one. Returns
    (asset, created). Prevents promote from blind-creating a duplicate for a host
    already in inventory under a different identity form (a sibling observation
    promoted first, a manual asset, or richer identity). A single candidate is
    required — an ambiguous multi-match creates a new row rather than guess."""
    from grc.modules.asset_discovery.services.resolver import (
        _create_from, _candidates, _merge_into,
    )
    # Already adopted (uncredentialed) → log into THAT asset; never fork a duplicate.
    if obs.resolved_asset_id:
        adopted = db.get(ITAsset, obs.resolved_asset_id)
        if adopted is not None:
            return adopted, False
    _tier, ids = _candidates(db, obs.tenant_id, obs)
    if len(ids) == 1:
        existing = db.get(ITAsset, ids[0])
        if existing is not None:
            _merge_into(db, existing, obs)
            return existing, False
    return _create_from(db, obs.tenant_id, obs), True


@change_source("discovery")
def promote_observation(db: Session, obs: DiscoveryObservation,
                        profile: CredentialProfile, transport: str) -> ITAsset:
    """Authenticate to an unclaimed device and, ONLY on success, make it an asset.

    This is the discovery→inventory gate. A new asset row is created first (or an
    existing matching one is reused) because collect_host writes onto one, but if
    the collect raises (bad credentials, unreachable, wrong transport) a
    newly-created row is removed again, so a failed attempt leaves inventory
    exactly as it was. Nothing enters IT Asset Inventory without a successful
    authenticated read behind it.
    """
    asset, created = _resolve_or_create_asset(db, obs)
    if created:
        # These are set at CREATION only — a re-link onto an existing asset must
        # not overwrite its curated network_segment / exposure.
        # Network segment IS machine-derived: the scope the sweep found it in.
        raw = obs.raw if isinstance(obs.raw, dict) else {}
        scope = raw.get("scope")
        if scope and not getattr(asset, "network_segment", None):
            asset.network_segment = str(scope)[:100]
        # Exposure is derivable from the address. Both columns are written
        # together on purpose: internet_facing feeds criticality, is_internet_facing
        # feeds risk posture, and nothing keeps them in sync.
        exposed = infer_internet_facing(asset.ip_address)
        if exposed is not None:
            asset.internet_facing = exposed
            if hasattr(asset, "is_internet_facing"):
                asset.is_internet_facing = exposed
    db.flush()
    try:
        # login, software, hardware now; the rest is read once the caller commits (bulk connect stays fast too)
        collect_host_finish_after_commit(db, asset, transport, collect_host_first(db, asset, profile, transport))
    except Exception:
        # Undo ONLY a row we created this call — never delete a pre-existing asset.
        if created:
            db.delete(asset)
            db.flush()
        raise
    # The authoritative "we logged in" flip: a successful authenticated collect means this host is
    # managed, so a previously-unmanaged (surface-only) asset moves into the credentialed inventory view.
    # Best-effort (older schemas may lack the column).
    try:
        asset.discovery_state = "managed"
    except Exception:
        pass
    # Store the EXACT login that just authenticated this host as the asset's own
    # per-PC credential link — the launcher + scan use this for THIS host only,
    # instead of borrowing a CIDR profile that merely covers its IP. Best-effort
    # (older schemas may lack the column).
    try:
        asset.credential_profile_id = profile.id
    except Exception:
        pass
    obs.resolution = "created" if created else "merged"
    obs.resolved_asset_id = asset.id
    obs.resolution_note = f"credential '{profile.name}' succeeded — {'promoted to' if created else 'linked to existing'} asset #{asset.id}"
    # Retro-link any scanner findings imported before this host existed.
    link_orphan_vulns_to_asset(db, asset)
    db.flush()
    return asset


def _transport_for_host(asset: ITAsset, obs: Optional[DiscoveryObservation]) -> Optional[str]:
    """windows | linux | None. Prefer a known OS; otherwise infer from the open
    ports the sweep saw (445/3389 → Windows, 22 → Linux)."""
    fam = (getattr(asset, "os_family", None) or getattr(asset, "os_normalized", None) or "").lower()
    if fam.startswith("windows"):
        return "windows"
    if fam.startswith(("linux", "ubuntu", "debian", "rhel", "centos", "rocky",
                       "almalinux", "oraclelinux", "amazonlinux", "sles", "suse")):
        return "linux"
    ports = []
    if obs is not None and isinstance(obs.raw, dict):
        ports = obs.raw.get("open_ports") or []
    if 445 in ports or 3389 in ports:
        return "windows"
    if 22 in ports:
        return "linux"
    return None


def _cidr_match(ip: Optional[str], cidrs: Optional[List[str]]) -> bool:
    """A profile with no cidrs applies to any host; otherwise the host IP must
    fall inside one of them."""
    if not cidrs:
        return True
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for c in cidrs:
        try:
            if addr in ipaddress.ip_network(c, strict=False):
                return True
        except ValueError:
            continue
    return False


def _best_prefix(ip: Optional[str], cidrs: List[str]) -> Optional[int]:
    """Longest prefix length among `cidrs` that actually contains `ip`, else None."""
    try:
        addr = ipaddress.ip_address(ip)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        return None
    best = None
    for c in cidrs:
        try:
            net = ipaddress.ip_network(c, strict=False)
        except ValueError:
            continue
        if addr in net and (best is None or net.prefixlen > best):
            best = net.prefixlen
    return best


def select_credential(db: Session, tenant_id: int, ip: Optional[str],
                      transport: str) -> Optional[CredentialProfile]:
    """The best active credential of the right kind for this host. A credential
    scoped to a subnet that COVERS the host wins over a tenant-wide (no-CIDR)
    one, most-specific first — otherwise a broad domain account would be tried
    against hosts that have their own dedicated login, and repeated wrong-account
    logins can trip domain lockout. Falls back to the tenant-wide login only when
    no scoped credential covers the host."""
    kind = "winrm" if transport == "windows" else "ssh"
    candidates = db.query(CredentialProfile).filter(
        CredentialProfile.tenant_id == tenant_id,
        CredentialProfile.kind == kind,
        CredentialProfile.is_active.is_(True),
    ).order_by(CredentialProfile.priority, CredentialProfile.id).all()
    scoped: List[Tuple[int, CredentialProfile]] = []
    tenant_wide: Optional[CredentialProfile] = None
    for c in candidates:
        cidrs = c.applies_to_cidrs or []
        if not cidrs:
            if tenant_wide is None:
                tenant_wide = c
            continue
        plen = _best_prefix(ip, cidrs)
        if plen is not None:
            scoped.append((plen, c))
    if scoped:
        # priority first (lower = stronger), then most-specific prefix, then id
        scoped.sort(key=lambda t: (t[1].priority, -t[0], t[1].id))
        return scoped[0][1]
    return tenant_wide


def credential_for_asset(db: Session, asset: ITAsset, transport: str) -> Optional[CredentialProfile]:
    """The login to re-read a known PC with: the one it was last read with (still active, right kind), else the best
    login covering its address. Trying a broader account first would fail on a PC with its own login and repeated
    wrong logins can lock a domain account."""
    kind = "winrm" if transport == "windows" else "ssh"
    linked = db.get(CredentialProfile, asset.credential_profile_id) if asset.credential_profile_id else None
    if linked is not None and linked.tenant_id == asset.tenant_id and linked.kind == kind and linked.is_active:
        return linked
    return select_credential(db, asset.tenant_id, asset.ip_address, transport)


def winrm_port_for(ip: Optional[str], explicit: Optional[int] = None) -> int:
    """The WinRM port that is actually open on `ip`. An explicit port always
    wins; otherwise prefer HTTPS 5986, fall back to HTTP 5985 when only that
    answers (Enable-PSRemoting alone opens 5985 only). Hardwiring 5986 made
    every such host report "service not reachable"."""
    if explicit:
        return int(explicit)
    if live_port_open(ip, [5986]):
        return 5986
    if live_port_open(ip, [5985]):
        return 5985
    return 5986


def winrm_endpoint_for(ip: str, port: int) -> str:
    return f"{'http' if port == 5985 else 'https'}://{ip}:{port}/wsman"


def _credentials_dict(profile: CredentialProfile, ip: str, transport: str) -> Dict[str, Any]:
    """Build the dict shape collect_windows / collect_linux expect from a stored
    profile. The secret is decrypted here and nowhere else."""
    secret = decrypt_secret(profile.secret_encrypted)
    if transport == "wmi":
        # WMI (DCOM) reuses the Windows login; impacket takes domain separately.
        return {
            "wmi_host": ip,
            "wmi_username": profile.username,
            "wmi_password": secret,
            "wmi_domain": profile.domain or "",
        }
    if transport == "windows":
        user = f"{profile.domain}\\{profile.username}" if profile.domain else profile.username
        port = winrm_port_for(ip, profile.port)
        return {
            "winrm_endpoint": winrm_endpoint_for(ip, port),
            "winrm_username": user,
            "winrm_password": secret,
            "winrm_transport": profile.winrm_transport or "ntlm",
            # Discovered hosts routinely present self-signed WinRM certs; skip
            # cert validation for the probe (a profile could tighten this later).
            "winrm_server_cert_validation": "ignore",
        }
    return {
        "ssh_host": ip,
        "ssh_username": profile.username,
        "ssh_password": secret if profile.secret_kind == "password" else None,
        "ssh_private_key": secret if profile.secret_kind == "ssh_key" else None,
        "ssh_port": profile.port or 22,
        # Trust-on-first-use, like typed connects and CIS oscap-ssh: no UI ever sets the
        # profile flag, so every first SSH connect died with "not found in known_hosts".
        "ssh_accept_unknown_hosts": "1",
    }


def _ensure_integration_connection(db: Session, asset: ITAsset,
                                   profile: CredentialProfile, transport: str) -> None:
    """Register (or refresh) an IntegrationConnection for this host so the SAME
    credential that just enriched the asset ALSO powers CIS benchmark runs.

    This is the unification: discovery no longer needs a second, separate login
    set up through the Connect Wizard — the host it just authenticated to is
    registered as a first-class connection, keyed by host, and the CIS runner
    picks it up by runner_type. One credential, two jobs (inventory + CIS).

    Idempotent per (tenant, integration_type, host): a second scan refreshes the
    existing row rather than piling up duplicates. Best-effort — the caller wraps
    this so a registration failure never fails the collect.
    """
    host = asset.host_name or asset.ip_address
    if not host:
        return
    # A WMI host is a Windows host reached over DCOM; register it as a Windows
    # connection (135) so the login is reusable and CIS can attempt it.
    itype = "windows_wmi" if transport == "wmi" else ("windows_winrm" if transport == "windows" else "linux_ssh")
    if transport == "wmi":
        user = f"{profile.domain}\\{profile.username}" if profile.domain else profile.username
        port = 135
    elif transport == "windows":
        user = f"{profile.domain}\\{profile.username}" if profile.domain else profile.username
        port = winrm_port_for(asset.ip_address, profile.port)
    else:
        user = profile.username
        port = profile.port or 22
    conn = db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == asset.tenant_id,
        IntegrationConnection.integration_type == itype,
        IntegrationConnection.console_url == host,
        # never the CAIVA agent's own connection: a login put there would still route every check to the agent
        IntegrationConnection.assigned_collector_agent_id.is_(None),
    ).first()
    if conn is None:
        name = f"Discovery — {host}"
        # names are unique per tenant: two machines can share a hostname (e.g. a PC and the Linux VM on it)
        if asset.ip_address and db.query(IntegrationConnection.id).filter(
                IntegrationConnection.tenant_id == asset.tenant_id,
                IntegrationConnection.connection_name == name).first() is not None:
            name = f"{name} ({asset.ip_address})"
        db.add(IntegrationConnection(
            tenant_id=asset.tenant_id,
            integration_type=itype,
            category="compliance",
            connection_name=name,
            console_url=host,
            console_port=port,
            auth_method="basic",
            username=user,
            # Same grc.crypto scheme as the CredentialProfile, so
            # resolve_credentials_for_connection() decrypts it unchanged.
            password=profile.secret_encrypted,
            is_active=True,
            status="connected",
        ))
    else:
        conn.username = user
        conn.password = profile.secret_encrypted
        conn.console_port = port
        conn.is_active = True
        conn.status = "connected"
    db.flush()


@change_source("discovery")
def promote_observation_typed(db: Session, obs: DiscoveryObservation,
                              kind: str, integration_type: str,
                              creds: Dict[str, Any],
                              credential_profile_id: Optional[int] = None) -> ITAsset:
    """Discovery→kind bridge: authenticate to a discovered device AS its detected
    service (Postgres / MySQL / MSSQL / Oracle / K8s / LDAP / network device) and,
    ONLY on success, promote it to a typed asset carrying that kind's OWN deep
    inventory (platform_kind + platform_properties). Same gate as the host path:
    a failed connect deletes the speculative row — nothing half-born."""
    from grc.modules.asset_discovery.services.platform_collectors import collect_platform
    from grc.modules.asset_discovery.services.cloud_ai import ingest_cloud_ai, with_ai_switch

    asset, created = _resolve_or_create_asset(db, obs)
    if created:
        raw = obs.raw if isinstance(obs.raw, dict) else {}
        scope = raw.get("scope")
        if scope and not getattr(asset, "network_segment", None):
            asset.network_segment = str(scope)[:100]
        exposed = infer_internet_facing(asset.ip_address)
        if exposed is not None:
            asset.internet_facing = exposed
            if hasattr(asset, "is_internet_facing"):
                asset.is_internet_facing = exposed
    db.flush()
    try:
        result = collect_platform(integration_type, with_ai_switch(db, asset.tenant_id, integration_type, creds))
        if result is None:
            raise RuntimeError(f"no collector registered for {integration_type}")
        platform_kind, props = result
        asset.platform_kind = platform_kind
        # Merge over discovery metadata rather than clobbering unrelated keys.
        merged = dict(asset.platform_properties or {})
        merged.update(props or {})
        asset.platform_properties = merged
        # Cloud AI (F14): own savepoint, never fails the connect; findings sync after the caller commits.
        ingest_cloud_ai(db, asset)
        asset.last_seen_at = datetime.utcnow()
        asset.last_seen_source = "agentless"
        # Credentialed typed connect — same upgrade flip as collect_host: managed
        # ⇒ scan_mode='credential' (uncredential→credential when re-connecting an
        # already-swept db/cloud device).
        asset.discovery_state = "managed"
        # Link the saved login that just authenticated, so scans of this DB / cluster /
        # directory run credentialed instead of falling back to surface (as BUG-20 for hosts).
        if credential_profile_id:
            asset.credential_profile_id = credential_profile_id
            if platform_kind == "database":
                from .database_login import register_database
                try:
                    with db.begin_nested():     # CIS + DB Health for this database
                        register_database(db, asset, kind, creds, db.get(CredentialProfile, credential_profile_id))
                except Exception:  # noqa: BLE001 - the login worked: keep the asset, a rescan registers it again
                    logger.exception("database asset %s: version / login not registered", asset.id)
    except Exception:
        if created:
            db.delete(asset)
            db.flush()
        raise
    obs.resolution = "created" if created else "merged"
    obs.resolved_asset_id = asset.id
    obs.resolution_note = f"connected as {kind} — promoted to typed asset #{asset.id}"
    link_orphan_vulns_to_asset(db, asset)
    db.flush()
    return asset


def _hw_blank(asset: ITAsset, col: str) -> bool:
    """May the machine's own reading fill this column? Yes when it's empty, or
    when it's a manufacturer that is only the sweep's NIC vendor (IEEE OUI, which
    the resolver files as manufacturer): an Intel network card doesn't make an
    HP laptop an Intel machine, so the real system manufacturer replaces it."""
    cur = getattr(asset, col, None)
    if cur in (None, "", 0):
        return True
    pp = getattr(asset, "platform_properties", None)
    fp = (pp.get("fingerprint") if isinstance(pp, dict) else None) or {}
    return (col == "manufacturer" and fp.get("vendor_source") == "ieee_oui"
            and cur == fp.get("vendor"))


_UNIT_BYTES = {"": 1, "B": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40, "P": 1 << 50}


def disks_total_gb(disks: Any) -> Optional[int]:
    """Total size of a deep probe's disk list, shared by agent and agentless: Windows size_gb
    (bytes/1GiB, like the WinRM probe); Linux/mac lsblk sizes "1T"/"476.9G" as bytes/1e9 (like `lsblk -b`)."""
    gib, byts = 0.0, 0.0
    for d in disks if isinstance(disks, list) else []:
        if not isinstance(d, dict):
            continue
        try:
            gib += float(d["size_gb"])
            continue
        except (KeyError, TypeError, ValueError):
            pass
        m = re.match(r"\s*([\d.]+)\s*([BKMGTP]?)", str(d.get("size") or d.get("SIZE") or ""), re.I)
        if m:
            byts += float(m.group(1)) * _UNIT_BYTES[m.group(2).upper()]
    return round(gib + byts / 1_000_000_000) or None


def _fill_columns_from_deep(asset: ITAsset, sections: Dict[str, Any]) -> None:
    """Derive the flat hardware columns from the RICH deep sections so the
    summary card and the deep card are always in agreement — the deep collector
    is the single source of truth. Fill-if-empty: a curated value (or one the
    lighter probe already set) is never clobbered.

    Section shapes (Windows Win32_* / Linux lscpu·dmidecode·lsblk), each wrapped
    as {"status","data"}: cpu.data={logical_processors|cpus, model,…};
    memory.data={total_gb,…}; storage.data={physical_disks:[{size_gb}],…} (Linux
    storage_disks is a list); identity.data={manufacturer,model,serial,…}.
    """
    def _data(key: str) -> Any:
        s = sections.get(key)
        return s.get("data") if isinstance(s, dict) and s.get("status") == "discovered" else None

    def _set(col: str, val: Any) -> None:
        if val in (None, "", 0):
            return
        if _hw_blank(asset, col):
            setattr(asset, col, val)

    def _to_int(v: Any) -> Optional[int]:
        try:
            n = int(float(str(v).strip()))
            return n if n > 0 else None
        except (TypeError, ValueError):
            return None

    cpu = _data("cpu")
    if isinstance(cpu, dict):
        _set("cpu_cores", _to_int(cpu.get("logical_processors") or cpu.get("cpus")))

    mem = _data("memory")
    if isinstance(mem, dict):
        _set("memory_gb", _to_int(mem.get("total_gb")))

    # Storage: Windows → {physical_disks:[{size_gb}]}; Linux storage_disks → list.
    all_disks: List[Any] = []
    for key in ("storage", "storage_disks"):
        sd = _data(key)
        disks = sd.get("physical_disks") if isinstance(sd, dict) else (sd if isinstance(sd, list) else None)
        all_disks += disks or []
    _set("storage_gb", disks_total_gb(all_disks))

    idn = _data("identity")
    if isinstance(idn, dict):
        for col, key in (("manufacturer", "manufacturer"), ("model", "model"), ("serial_number", "serial")):
            v = str(idn.get(key) or "").strip()
            if v:
                _set(col, v[:255])


def _sync_ai_findings(db: Session, asset: ITAsset) -> None:
    """After the host's collect is committed: write/close its AI findings (that step may commit)."""
    try:
        from grc.modules.ai_inventory.service import sync_after_commit
    except ImportError:
        return
    sync_after_commit(db, [asset])


def _start_ai_usage(db: Session, asset: ITAsset, creds: Dict[str, Any], transport: str) -> None:
    """AI usage (the AI programs' session files) is read after the collect, in the background with its own DB session:
    it can take minutes and commits as it goes, so it must neither hold the rescan nor commit the collect half-done."""
    try:
        from grc.modules.compliance_plugins.services.ai_usage_agentless import start_in_background
        start_in_background(db.get_bind(), asset.tenant_id, asset.id, dict(creds), transport)
    except Exception:  # noqa: BLE001 — AI usage must never fail the collect
        logger.info("deep_collect: AI usage not started for %s", asset.ip_address, exc_info=True)


def _start_ai_net(db: Session, asset: ITAsset, creds: Dict[str, Any], transport: str) -> None:
    """AI network watch: one sample of the host's connections to AI services, in the background like AI usage."""
    try:
        from grc.modules.compliance_plugins.services.ai_net_agentless import start_in_background
        start_in_background(db.get_bind(), asset.tenant_id, asset.id, dict(creds), transport)
    except Exception:  # noqa: BLE001 — the network watch must never fail the collect
        logger.info("deep_collect: AI network watch not started for %s", asset.ip_address, exc_info=True)


def _start_ai_keys(db: Session, asset: ITAsset, creds: Dict[str, Any], transport: str) -> None:
    """AI provider keys on the host (fingerprints only, computed on the host), in the background like AI usage."""
    try:
        from grc.modules.compliance_plugins.services.ai_keys_agentless import start_in_background
        start_in_background(db.get_bind(), asset.tenant_id, asset.id, dict(creds), transport)
    except Exception:  # noqa: BLE001 — the key read must never fail the collect
        logger.info("deep_collect: AI keys not started for %s", asset.ip_address, exc_info=True)


def agent_managed(asset: ITAsset, active_agent_ids: Optional[Set[int]] = None) -> bool:
    """The CAIVA agent keeps this asset current: agentless never logs in to it (owner rule: one method per PC).
    True when the agent made it, or an active agent is bound to it now (a swept / connector PC that got the agent
    later). active_agent_ids: the tenant's active-agent asset ids, preloaded by list pages (no query per row)."""
    if (getattr(asset, "origin_source", None) or "") == "agent":
        return True
    if active_agent_ids is not None:
        return asset.id in active_agent_ids
    from sqlalchemy.orm import object_session
    from grc.models import ComplianceAgent
    db = object_session(asset)
    if db is None or asset.id is None:
        return False
    return db.query(ComplianceAgent.id).filter(
        ComplianceAgent.tenant_id == asset.tenant_id, ComplianceAgent.asset_id == asset.id,
        ComplianceAgent.status == "active").first() is not None


def active_agent_asset_ids(db: Session, tenant_id: int) -> Set[int]:
    from grc.models import ComplianceAgent
    return {r[0] for r in db.query(ComplianceAgent.asset_id).filter(
        ComplianceAgent.tenant_id == tenant_id, ComplianceAgent.status == "active",
        ComplianceAgent.asset_id.isnot(None)).all()}


def agent_managed_message(asset: ITAsset) -> str:
    return (f"{asset.name or asset.ip_address} is already connected by its CAIVA agent (asset #{asset.id}); "
            "agentless leaves it alone.")


@change_source("discovery")
def collect_host(db: Session, asset: ITAsset, profile: CredentialProfile,
                 transport: str) -> Dict[str, Any]:
    """Authenticate to one host, inventory it, and write the result onto the
    asset (software + hardware + security posture). Raises RuntimeError with a
    human cause on transport/auth failure. Both parts in one go; a caller that wants the first part shown at once
    commits between collect_host_first and collect_host_rest (see collect_host_finish_after_commit)."""
    first = collect_host_first(db, asset, profile, transport)
    collect_host_rest(db, asset, transport, first)
    return {"software": first["software"], "posture": asset.security_posture}


@change_source("discovery")
def collect_host_first(db: Session, asset: ITAsset, profile: CredentialProfile, transport: str) -> Dict[str, Any]:
    """Part 1 (seconds): log in, software + hardware + OS, and mark the host connected. Raises on login failure."""
    if agent_managed(asset):
        raise RuntimeError(agent_managed_message(asset))
    from grc.modules.compliance_plugins.services.agentless_inventory import (
        collect_windows, collect_linux,
    )
    from grc.modules.compliance_plugins.services.software_normaliser import (
        enrich_inventory, preserve_promotions,
    )

    ip = asset.ip_address
    if not ip:
        raise RuntimeError("asset has no ip_address to probe")
    creds = _credentials_dict(profile, ip, transport)
    if transport == "windows":
        raw, hardware = collect_windows(creds)
    elif transport == "wmi":
        from grc.modules.compliance_plugins.services.agentless_inventory import collect_windows_wmi
        raw, hardware = collect_windows_wmi(creds)
    else:
        raw, hardware = collect_linux(creds)

    # Auto-discovered hardware (vCPU / RAM / disk / OEM / serial / fqdn / mac) —
    # fill blanks, never clobber a curated value.
    for col, val in (hardware or {}).items():
        if val is not None and _hw_blank(asset, col):
            setattr(asset, col, val)

    # A wizard-added host arrives with host_name == the IP the operator typed —
    # a placeholder, not its real name (the fill-blanks loop above leaves it
    # untouched because it isn't empty). Once the authenticated probe returns the
    # real hostname, replace the placeholder. A curated name (≠ the IP) is kept.
    real_host = (hardware or {}).get("host_name")
    if real_host and (asset.host_name or "").strip() in ("", (asset.ip_address or "").strip()):
        asset.host_name = real_host
    from grc.modules.compliance_plugins.services.agentless_inventory import name_from_hostname
    name_from_hostname(asset, hardware, {"", (asset.ip_address or "").strip()})

    # Exposure: a public (globally-routable) IP is internet-reachable by
    # definition, but a wizard-added host defaulted to internet_facing=False and
    # rendered "Not exposed". Derive it from the address — fill-only, so a value
    # an operator deliberately changed is never flipped back. Both exposure
    # columns are set together (build_signals reads either).
    try:
        import ipaddress as _ipa
        _ip_obj = _ipa.ip_address((asset.ip_address or "").strip()) if asset.ip_address else None
        if _ip_obj is not None and _ip_obj.is_global and not asset.internet_facing:
            asset.internet_facing = True
            if hasattr(asset, "is_internet_facing"):
                asset.is_internet_facing = True
    except ValueError:
        pass

    # Vendor falls back to the hardware manufacturer when finance hasn't set a
    # procurement vendor — a real machine-derived value, not a fabricated guess.
    if getattr(asset, "manufacturer", None) and not getattr(asset, "vendor", None):
        asset.vendor = asset.manufacturer

    enriched = enrich_inventory(db, raw)

    # Deep-profile each detected product IN THE SAME PASS, while we already hold
    # an authenticated session. Previously these properties were only fetched
    # when an operator promoted the software to an asset, which had two
    # consequences: a promoted app arrived thin if the host was unreachable at
    # that moment, and nothing ever refreshed the values afterwards. Collecting
    # them with the host scan means the facts are already on file BEFORE anyone
    # decides to promote, and every re-scan brings them up to date.
    #
    # Bounded by design: only products with a probe set (see software_profiler)
    # are touched, so a laptop with 28 packages runs probes for the one or two
    # that are real server software, not for Zoom and WinRAR.
    try:
        from grc.modules.compliance_plugins.services.software_profiler import (
            profile_software, probes_for,
        )

        def _run(shell: str, command: str):
            from grc.modules.compliance_plugins.runners.winrm_runner import windows_winrm_runner
            from grc.modules.compliance_plugins.runners.ssh_runner import linux_ssh_runner
            cd = {"shell": shell, "command": command, "expect": {"kind": "exit_zero"}}
            res = (windows_winrm_runner if transport == "windows" else linux_ssh_runner)(cd, creds)
            out = res.raw_output or {}
            return out.get("stdout", ""), out.get("exit_status", 1)

        for entry in enriched:
            key = entry.get("software_key")
            # WMI (DCOM) has no command shell — product probes are WinRM/SSH only.
            if not key or transport == "wmi" or not probes_for(key, transport):
                continue
            attrs = profile_software(_run, key, transport)
            if attrs:
                entry["attributes"] = attrs
    except Exception:  # noqa: BLE001 — profiling must never fail the collect
        logger.info("deep_collect: software profiling failed for %s",
                    asset.ip_address, exc_info=True)

    before = _software_fingerprint(asset.detected_software_json)
    asset.detected_software_json = preserve_promotions(asset.detected_software_json, enriched)

    # OS profile — the network sweep and the hardware probe never set it, but the
    # CIS matcher routes ENTIRELY off os_normalized (a blank key = no benchmark can
    # match). Run the SAME detector the Connect Wizard / "Re-detect OS" button uses,
    # over the WinRM/SSH session we already hold, so a discovered host is fully
    # profiled AND CIS-ready in a single pass — no second connection, no manual
    # re-detect. Best-effort: a detection miss must never fail the collect.
    try:
        from grc.modules.compliance_plugins.services.os_detector import (
            detect_for_runner_full, normalize_os_string,
        )
        if transport == "wmi":
            # No shell over DCOM, but a WMI answer proves Windows; the collector read
            # the caption (no DisplayVersion over plain WMI → a major-level key).
            ver = (hardware or {}).get("os_version")
            fam, norm, build, edition = normalize_os_string(ver or "Windows")
        else:
            runner = "windows_winrm" if transport == "windows" else "linux_ssh"
            fam, ver, norm, build, edition = detect_for_runner_full(runner, creds)
        if fam:
            asset.os_family = fam
        if ver:
            asset.os_version = ver
        if norm:
            asset.os_normalized = norm
        if build and hasattr(asset, "os_build"):
            asset.os_build = build
        if edition and hasattr(asset, "os_edition"):
            asset.os_edition = edition
    except Exception:
        logger.info("deep_collect: OS detection failed for %s", asset.ip_address, exc_info=True)

    # platform_kind stays "server" for an agentless OS host (the UI routes the
    # detail card off it); set it if nothing else has.
    if not getattr(asset, "platform_kind", None):
        asset.platform_kind = "server"

    asset.last_seen_at = datetime.utcnow()
    asset.last_seen_source = "agentless"
    # Authoritative "we logged in" flip: a successful authenticated collect upgrades
    # the asset to managed (credentialed). This is the single sink every host
    # credentialed path routes through (promote_observation AND deep_collect_run
    # re-scans), so it is the one place the uncredential→credential upgrade is
    # guaranteed. scan_mode (assets_router._scan_mode) and scan_depth both derive
    # from discovery_state=='managed', so both flip together.
    asset.discovery_state = "managed"
    # Link the login that just authenticated THIS host. Only promote_observation used to set it, so hosts
    # connected by a credentialed discovery run / reconnect were managed with no login and the scan launcher
    # scanned them unauthenticated by default (JS Bank test, 10.99.0.15).
    if getattr(profile, "id", None):
        asset.credential_profile_id = profile.id
    db.add(asset)
    db.flush()

    # Unify with CIS: register this host as an IntegrationConnection so the same
    # credential can also RUN the CIS benchmark against it — no second, separate
    # Connect-Wizard login for the same machine. Best-effort.
    try:
        with db.begin_nested():   # a failure here undoes only the registration, never the collect it follows
            _ensure_integration_connection(db, asset, profile, transport)
    except Exception:
        logger.info("deep_collect: connection registration failed for %s",
                    asset.ip_address, exc_info=True)


    return {"software": len(enriched), "creds": creds, "at": asset.last_seen_at,
            "software_changed": before != _software_fingerprint(asset.detected_software_json)}


DETAILS_EVERY = timedelta(hours=6)   # the agent's detailsEvery: programs change slowly


def _software_fingerprint(rows) -> frozenset:
    return frozenset((str(r.get("name") or ""), str(r.get("version") or ""))
                     for r in (rows or []) if isinstance(r, dict))


def _details_due(asset: ITAsset, software_changed: bool) -> bool:
    """Read every program in depth again only when a program changed or the last read is older than the agent's 6 h."""
    sd = getattr(asset, "software_details_json", None)
    read_at = sd.get("read_at") if isinstance(sd, dict) else None
    if software_changed or not read_at:
        return True
    try:
        last = datetime.fromisoformat(str(read_at).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return True
    return datetime.utcnow() - last >= DETAILS_EVERY


def _read_deep(ip: Optional[str], creds: Dict[str, Any], transport: str) -> Dict[str, Any]:
    """Deep, OS-appropriate structured inventory (rich per-DIMM / per-disk / per-NIC / GPU / services / security
    detail, each section status-wrapped). Never raises: a hard failure comes back as a visible `_collect` error
    section instead of vanishing. Reads only, so it runs beside the other reads."""
    try:
        from grc.modules.compliance_plugins.services.agentless_inventory import (
            collect_windows_deep, collect_windows_wmi_deep, collect_linux_deep,
        )
        return (collect_windows_deep(creds) if transport == "windows"
                else collect_windows_wmi_deep(creds) if transport == "wmi"
                else collect_linux_deep(creds))
    except Exception as exc:  # noqa: BLE001 — deep inventory must never fail the collect
        logger.info("deep_collect: deep platform inventory failed for %s", ip, exc_info=True)
        from grc.modules.asset_discovery.services.platform_collectors import (
            section as _sec, classify_error as _ce,
        )
        return {"collection_status": _sec(_ce(exc), None, note=f"{type(exc).__name__}: {exc}"[:300])}


def _ai_on(db: Session, asset: ITAsset) -> bool:
    """AI discovery runs unless the tenant turned ai_discovery_enabled off or the ai_inventory module is missing."""
    try:
        from grc.modules.ai_inventory.service import ingest_ai_items  # noqa: F401
    except ImportError:
        return False
    try:
        from grc.modules.ai_inventory.service import ai_discovery_enabled
    except ImportError:
        return True
    try:
        return bool(ai_discovery_enabled(db, asset.tenant_id))
    except Exception:  # noqa: BLE001 — AI discovery must never fail the collect
        logger.info("deep_collect: AI switch unreadable for %s", asset.ip_address, exc_info=True)
        return False


def _read_ai(ip: Optional[str], creds: Dict[str, Any], transport: str) -> Optional[Dict[str, Any]]:
    """Agentless AI discovery over the same login. Reads only; None on failure (never fails the collect)."""
    try:
        from grc.modules.compliance_plugins.services.ai_agentless import collect_ai
        return collect_ai(creds, transport)
    except Exception:  # noqa: BLE001
        logger.info("deep_collect: AI discovery failed for %s", ip, exc_info=True)
        return None


def _store_ai(db: Session, asset: ITAsset, result: Dict[str, Any]) -> None:
    """→ ai_inventory ingest, in its own savepoint: an AI failure never touches the host collect."""
    try:
        from grc.modules.ai_inventory.service import ingest_ai_items
        with db.begin_nested():
            ingest_ai_items(db, asset, result["ai_items"], "agentless", gpu=result["gpu"])
    except Exception:  # noqa: BLE001
        logger.info("deep_collect: AI discovery failed for %s", asset.ip_address, exc_info=True)


def _read_apps(asset: ITAsset, creds: Dict[str, Any], transport: str, details_due: bool) -> bool:
    """Remote reads only (no database): True when the no-login product list changed (tracked copies refresh after)."""
    changed = False
    # Every no-login product on the host, read with the same recipe the CAIVA agent runs (owner rule 2026-12-07):
    # kept on the host (shown under it, counted only once tracked); tracked ones take the fresh read.
    if transport == "windows":
        try:
            import winrm  # type: ignore
            from grc.services.agentless_apps import read_windows_apps
            sess = winrm.Session(creds["winrm_endpoint"], auth=(creds["winrm_username"], creds["winrm_password"]),
                                 transport=(creds.get("winrm_transport") or "ntlm").lower(),
                                 server_cert_validation=(creds.get("winrm_server_cert_validation") or "validate").lower(),
                                 read_timeout_sec=130, operation_timeout_sec=120)
            changed = bool(read_windows_apps(sess, asset))
            # and every program in depth: the same file agent 1.3.6 runs (agent/details/windows.ps1)
            from grc.services.agentless_apps import run_ps_stdin
            from grc.services.software_details import read_agentless
            if details_due:
                read_agentless(lambda s: run_ps_stdin(sess, s, timeout=110), asset, "windows")
        except Exception:  # noqa: BLE001 — app reads must never fail the collect
            logger.info("deep_collect: app reads failed for %s", asset.ip_address, exc_info=True)
    elif transport != "wmi":
        try:
            from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe
            from grc.modules.compliance_plugins.services.agentless_inventory import _ssh_client, with_sudo
            from grc.services.agentless_apps import read_linux_apps
            client = _ssh_client(creds, 30)   # one login for every product; full output (the check runner keeps 8 KB)

            def _ssh(script: str) -> str:
                safe, why = _is_command_safe(script)   # the same read-only gate every SSH check passes
                if not safe:
                    raise RuntimeError(why)
                _in, out, _err = client.exec_command(with_sudo(script), timeout=120)
                return out.read().decode("utf-8", errors="replace")
            try:
                changed = bool(read_linux_apps(_ssh, asset))
                # and every program in depth: the same file agent 1.3.6 runs (agent/details/linux.sh / macos.sh)
                from grc.services.software_details import read_agentless
                _os = "darwin" if "darwin" in str(asset.os_family or "").lower() or "mac" in str(asset.os_family or "").lower() else "linux"
                if details_due:
                    read_agentless(_ssh, asset, _os)
            finally:
                client.close()
        except Exception:  # noqa: BLE001 — app reads must never fail the collect
            logger.info("deep_collect: app reads failed for %s", asset.ip_address, exc_info=True)
    return changed


@change_source("discovery")
def collect_host_rest(db: Session, asset: ITAsset, transport: str, first: Dict[str, Any], release: bool = False) -> None:
    """Part 2 (minutes): the deep sections and the AI tools are read beside the per-program reads (each on its own
    remote shell; only this thread touches the database), then written; then the background AI jobs are queued.
    release=True (part 1 already committed): the transaction is closed during the minutes of remote reads, so no
    connection or table lock is held meanwhile (a held lock stalls any schema change and every read queued behind it)."""
    from grc.modules.compliance_plugins.services.security_classifier import apply_posture
    creds = first["creds"]
    ip = asset.ip_address
    ai_on = transport != "wmi" and _ai_on(db, asset)
    details_due = _details_due(asset, first.get("software_changed", True))
    _ = asset.os_family, asset.detected_software_json   # loaded now, not mid-read
    pp_before = copy.deepcopy(asset.platform_properties or {})
    if release:
        db.commit()
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="host-read") as ex:
        deep_f = ex.submit(_read_deep, ip, creds, transport)
        ai_f = ex.submit(_read_ai, ip, creds, transport) if ai_on else None
        apps_changed = _read_apps(asset, creds, transport, details_due)
        deep_sections = deep_f.result()
        ai = ai_f.result() if ai_f is not None else None
    if release:   # no row lock was held while reading: put only this read's sections on top of what is saved now
        # shortcut: a section both this read and another writer changed keeps this read's copy; fine while only scans write host sections
        mine = {k: v for k, v in (asset.platform_properties or {}).items() if pp_before.get(k) != v}
        db.refresh(asset, ["platform_properties"])
        asset.platform_properties = {**(asset.platform_properties or {}), **mine}
    if apps_changed:
        try:
            from grc.services.software_track import refresh_tracked_from_host
            refresh_tracked_from_host(db, asset, "the credentialed scan")
        except Exception:  # noqa: BLE001 — app reads must never fail the collect
            logger.info("deep_collect: tracked refresh failed for %s", asset.ip_address, exc_info=True)
    if deep_sections:
        props = dict(asset.platform_properties or {})
        props.update(deep_sections)  # merge/refresh sections; keep unrelated keys
        asset.platform_properties = props
        # the flat columns are DERIVED from these sections, so the summary card and the deep card never disagree
        _fill_columns_from_deep(asset, deep_sections)
    if ai is not None:
        _store_ai(db, asset, ai)
    if transport != "wmi":
        _start_ai_usage(db, asset, creds, transport)
        _start_ai_net(db, asset, creds, transport)
        _start_ai_keys(db, asset, creds, transport)
    # After the deep merge: the posture reads THIS run's defender/security_products.
    apply_posture(asset)
    db.add(asset)
    db.flush()
    if transport != "wmi":
        try:   # keep stopped on this PC: re-applied after each read (the agent does it every 5 minutes)
            from grc.modules.software_enforce.agentless import start_after_read
            start_after_read(db, asset)
        except Exception:  # noqa: BLE001 — never fails the read
            logger.info("deep_collect: software keep-stopped re-apply not queued for %s", asset.ip_address, exc_info=True)


def _part1_saved(asset: ITAsset, first: Dict[str, Any]) -> bool:
    at = first.get("at")
    return asset.last_seen_at is not None and (at is None or asset.last_seen_at >= at - timedelta(seconds=1))


def collect_host_finish_after_commit(db: Session, asset: ITAsset, transport: str, first: Dict[str, Any]) -> None:
    """Queue part 2 once the caller commits part 1 (so the screen shows part 1 at once and part 2 reads the saved
    row). Nothing is queued if the caller rolls back."""
    from sqlalchemy import event
    from grc.services import agentless_jobs
    bind, tenant_id, asset_id = db.get_bind(), asset.tenant_id, asset.id

    def _finish() -> None:
        from sqlalchemy.orm import Session as _S
        s = _S(bind=bind, expire_on_commit=False)
        try:
            a = s.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id == asset_id).first()
            if a is None or not _part1_saved(a, first):   # a listener left by a rolled-back part 1: nothing to finish
                return
            s.commit()   # no open transaction (and no held connection) while the PC is read
            collect_host_rest(s, a, transport, first, release=True)
            s.commit()
            _sync_ai_findings(s, a)
        except Exception:  # noqa: BLE001 — part 1 is already saved; the next scan reads the rest again
            s.rollback()
            logger.warning("deep_collect: second part failed for host %s", asset_id, exc_info=True)
        finally:
            s.close()

    event.listen(db, "after_commit", lambda _s: agentless_jobs.submit("host", asset_id, _finish), once=True)


def deep_collect_run(db: Session, run_id: int) -> Dict[str, int]:
    """After a run's observations are resolved, authenticate to each resolved
    host that a credential covers and pull its full inventory. No-op if the
    tenant has no active winrm/ssh credentials. Best-effort, per-host isolated."""
    run = db.get(DiscoveryRun, run_id)
    if run is None:
        return {"collected": 0, "failed": 0, "skipped": 0}

    has_creds = db.query(CredentialProfile.id).filter(
        CredentialProfile.tenant_id == run.tenant_id,
        CredentialProfile.is_active.is_(True),
        CredentialProfile.kind.in_(("winrm", "ssh")),
    ).first()
    if not has_creds:
        return {"collected": 0, "failed": 0, "skipped": 0, "reason": "no_credentials"}

    obs_rows = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.run_id == run_id,
        DiscoveryObservation.resolution.in_(("created", "merged")),
        DiscoveryObservation.resolved_asset_id.isnot(None),
    ).all()

    # Every resolved host, no cap: the shared workers read several at once (AGENTLESS_HOST_WORKERS), each in its own
    # database session; part 1 is committed before part 2, so each host shows on screen within seconds.
    host_ids, seen_assets = [], set()
    for obs in obs_rows:
        if obs.resolved_asset_id not in seen_assets:
            seen_assets.add(obs.resolved_asset_id)
            host_ids.append((obs.resolved_asset_id, obs.id))
    bind, tenant_id = db.get_bind(), run.tenant_id
    from grc.services.agentless_jobs import workers
    with ThreadPoolExecutor(max_workers=workers("host"), thread_name_prefix="run-host") as ex:
        outcomes = list(ex.map(lambda ids: _collect_run_host(bind, tenant_id, run_id, *ids), host_ids))
    # first CIS + vuln scan of each host logged in to, as every other agentless connect (each host committed above)
    from grc.services import agentless_first_scans
    for (asset_id, _obs_id), outcome in zip(host_ids, outcomes):
        if outcome == "collected":
            agentless_first_scans.fire_first_scans_for(db, asset_id, "discovery_campaign")
    return {k: outcomes.count(k) for k in ("collected", "failed", "skipped")}


def _collect_run_host(bind, tenant_id: int, run_id: int, asset_id: int, obs_id: int) -> str:
    """One host of a run, in its own session: collected | failed | skipped. Never raises."""
    from sqlalchemy.orm import Session as _S
    db = _S(bind=bind, expire_on_commit=False)   # after part 1's commit no connection is held while the PC is read
    saved = False
    try:
        asset = db.get(ITAsset, asset_id)
        if asset is None or agent_managed(asset):
            return "skipped"
        transport = _transport_for_host(asset, db.get(DiscoveryObservation, obs_id))
        profile = credential_for_asset(db, asset, transport) if transport else None
        if profile is None:
            return "skipped"
        first = collect_host_first(db, asset, profile, transport)
        db.commit()                      # part 1 on screen now
        saved = True
        collect_host_rest(db, asset, transport, first, release=True)
        db.commit()
        _sync_ai_findings(db, asset)
        return "collected"
    except Exception as exc:  # noqa: BLE001 — one host never stops the run
        db.rollback()
        logger.info("deep_collect: run %s host %s failed%s: %s", run_id, asset_id,
                    " after its software and hardware were saved" if saved else "", exc)
        return "collected" if saved else "failed"
    finally:
        db.close()
