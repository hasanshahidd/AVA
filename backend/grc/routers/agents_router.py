"""Compliance Agent fleet API — the backend the /admin/agents page calls.

Two audiences:
  * USER-facing (require_auth): enroll / list / revoke / bulk-enroll — the console.
  * AGENT-facing (token auth, NO user session): the installed agent on a customer
    device calls enroll → gets a long-lived api_token → then report / heartbeat.

The agent runs the up-front discovery + inventory collection LOCALLY on the host
(for machines we can't reach over the network or where the client won't share
credentials) and POSTs the result here; we land it on the asset the same way the
agentless path does (ITAsset + platform_properties), so both converge on one
record. (CIS/compliance execution by the agent is Phase 2.)

Token model: a short-lived ENROLLMENT token (one install) is exchanged for a
long-lived API token. Only SHA-256 hashes are stored; plaintext is returned once.
"""
from __future__ import annotations

from grc.services.asset_change_log import change_source
import hashlib
import json
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import os

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from grc.models import get_db, ITAsset
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.routers.auth_router import get_user_primary_tenant, require_auth, GRCUser

router = APIRouter(prefix="/agents", tags=["Compliance Agents"])

# A heartbeat older than this flips an active agent to "stale" — computed
# server-side (the old UI only derived it in the browser, so nothing authoritative
# ever marked an agent stale).
STALE_AFTER = timedelta(minutes=10)

# The agent version currently shipped in agent-dist. Returned on heartbeat so a
# running agent self-updates when it differs (bump this AND the Go agentVersion
# together, and rebuild the binaries, to roll a new version to the fleet).
AGENT_VERSION = "1.5.4"
# First agent whose self-update reads the whole binary: older agents stop every download at 1 MiB and would
# swap in a truncated, crashing binary (5 Dec 2026), so they are never offered an update; reinstall them instead.
SAFE_UPDATER = (1, 3, 4)
# First agent that reads every no-login product on its host itself, right after each hourly inventory
# (GET /agents/app-specs); the job poll then only carries software a user just tracked.
SELF_READS = (1, 3, 5)


def _version_tuple(v: Optional[str]) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in (v or "").split("."))


def offered_version(running: Optional[str]) -> str:
    """The version a heartbeat advertises: the fleet version only to an agent that can self-update safely."""
    return AGENT_VERSION if _version_tuple(running) >= SAFE_UPDATER else (running or "")
ENROLLMENT_TTL = timedelta(hours=24)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# Matches a `sudo` / `/usr/bin/sudo` command WORD (at start or after a shell
# delimiter) plus its trailing space — used to drop sudo from the agent CIS
# payload, since the endpoint agent already runs as root. The macOS plugins use
# plain `sudo <cmd>` (no -u/options), so removing the token leaves a valid cmd.
import re as _re
_SUDO_WORD_RE = _re.compile(r'(^|[\s(|;&])(?:/usr/bin/)?sudo\s+')


def _effective_status(a: ComplianceAgent, now: datetime) -> str:
    """Authoritative status: revoked/pending as stored; active decays to stale
    when the heartbeat goes quiet."""
    if a.status == "revoked":
        return a.status
    if getattr(a, "kind", None) == "fleet":
        # A fleet token is a reusable enrollment COMMAND (GPO-pushed to many machines), NOT a device -> it
        # never heartbeats, so it must NOT read as a 'stale'/'pending' device. Show whether the token is
        # still usable ('fleet') or past its 24h window ('expired'). Each machine it enrolled is its own
        # 'spawned' child agent with its own heartbeat / active-stale status.
        exp = getattr(a, "enrollment_expires_at", None)
        return "expired" if (exp and now > exp) else "fleet"
    if a.status == "pending":
        # A never-used enrollment past its expiry reads 'expired', not PENDING forever — the orphan the
        # owner hit when a host enrolled on a DIFFERENT token and the unused one lingered as pending.
        exp = getattr(a, "enrollment_expires_at", None)
        return "expired" if (exp and now > exp) else "pending"
    if a.last_heartbeat_at and (now - a.last_heartbeat_at) > STALE_AFTER:
        return "stale"
    return a.status or "active"


def _agent_dict(a: ComplianceAgent, now: datetime) -> Dict[str, Any]:
    return {
        "id": a.id, "agent_name": a.agent_name, "mode": a.mode,
        "os_family": a.os_family, "agent_version": a.agent_version,
        "hostname": a.hostname, "ip_address": a.ip_address,
        "status": _effective_status(a, now), "asset_id": a.asset_id,
        "last_heartbeat_at": a.last_heartbeat_at.isoformat() if a.last_heartbeat_at else None,
        "last_result_at": a.last_result_at.isoformat() if a.last_result_at else None,
        "enrolled_at": a.enrolled_at.isoformat() if a.enrolled_at else None,
        "created_at": a.created_at.isoformat() if a.created_at else None,
        "allowed_domain": a.allowed_domain,
        "kind": a.kind,
        "spawned_from_agent_id": a.spawned_from_agent_id,
    }


def _install_hint(enrollment_token: str, os_family: Optional[str]) -> Dict[str, str]:
    """One-liners the console shows next to a fresh enrollment token. The real
    binary is served from /agents/installer/* (wired when the agent ships); the
    token is what matters for the handshake."""
    return {
        "linux": f"curl -fsSL $AVA_URL/api/agents/installer/linux | sudo AVA_ENROLL={enrollment_token} sh",
        "windows": f"iwr $AVA_URL/api/agents/installer/windows -UseB | iex   # AVA_ENROLL={enrollment_token}",
    }


# ── USER-facing (console) ──────────────────────────────────────────────────
class EnrollIn(BaseModel):
    agent_name: str
    mode: Optional[str] = "collector"
    asset_id: Optional[int] = None
    os_family: Optional[str] = None
    allowed_domain: Optional[str] = None   # AD domain the enrolling PC must be joined to; blank = any
    reachability: Optional[str] = "public"  # 'public' (testing: the host the browser used) or 'private' (production: AVA_AGENT_PRIVATE_URL)


class BulkHost(BaseModel):
    hostname: str
    mode: Optional[str] = "collector"
    os_family: Optional[str] = None
    asset_id: Optional[int] = None


class BulkEnrollIn(BaseModel):
    hosts: List[BulkHost]
    backend_url: Optional[str] = None


def _new_agent(db: Session, tenant_id: int, *, name: str, mode: str,
               os_family: Optional[str], asset_id: Optional[int],
               user_id: Optional[int], hostname: Optional[str] = None,
               allowed_domain: Optional[str] = None) -> tuple[ComplianceAgent, str]:
    now = datetime.utcnow()
    enr = "enr_" + secrets.token_urlsafe(32)
    # agent_name is UNIQUE per tenant. The console auto-names by OS ("windows
    # agent"), so enrolling a second host of the same OS would collide and 500.
    # Suffix to keep it unique and readable: "windows agent", "windows agent 2", …
    base, n = name, 1
    while db.query(ComplianceAgent.id).filter(
            ComplianceAgent.tenant_id == tenant_id,
            ComplianceAgent.agent_name == name).first():
        n += 1
        name = f"{base} {n}"
    agent = ComplianceAgent(
        tenant_id=tenant_id, agent_name=name, mode=(mode or "collector"),
        os_family=os_family, asset_id=asset_id, hostname=hostname,
        status="pending",
        # DOMAIN-LOCKED command -> FLEET token: reusable for 24h, GPO-pushed to every domain machine
        # (each spawns its own child agent, deduped by hostname). NO domain -> single-use, burns on first use.
        kind=("fleet" if (allowed_domain and allowed_domain.strip()) else "single"),
        enrollment_token_hash=_hash(enr),
        enrollment_max_uses=(None if (allowed_domain and allowed_domain.strip()) else 1), enrollment_uses=0,
        enrollment_expires_at=now + ENROLLMENT_TTL,
        allowed_domain=(allowed_domain.strip() or None) if allowed_domain else None,
        created_by_user_id=user_id, created_at=now, updated_at=now,
    )
    db.add(agent)
    return agent, enr


@router.get("")
def list_agents(current_user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)):
    tenant_id = get_user_primary_tenant(current_user, db)
    now = datetime.utcnow()
    rows = (db.query(ComplianceAgent)
            .filter(ComplianceAgent.tenant_id == tenant_id)
            .order_by(ComplianceAgent.created_at.desc()).all())
    return {"items": [_agent_dict(a, now) for a in rows]}


@router.post("")
def enroll_agent(body: EnrollIn, request: Request,
                 current_user: GRCUser = Depends(require_auth),
                 db: Session = Depends(get_db)):
    if not body.agent_name.strip():
        raise HTTPException(422, "agent_name is required")
    tenant_id = get_user_primary_tenant(current_user, db)
    agent, enr = _new_agent(db, tenant_id, name=body.agent_name.strip(),
                            mode=body.mode or "collector", os_family=body.os_family,
                            asset_id=body.asset_id, user_id=current_user.id,
                            allowed_domain=body.allowed_domain)
    db.commit(); db.refresh(agent)
    slug = getattr(request.state, "tenant_slug", None) or ""
    return {"id": agent.id, "agent_name": agent.agent_name, "status": agent.status,
            "enrollment_token": enr, "expires_in": int(ENROLLMENT_TTL.total_seconds()),
            "tenant_slug": slug, "commands": _install_commands(request, enr, slug, body.reachability),
            "install": _install_hint(enr, body.os_family)}


@router.post("/vuln-rescan/{asset_id}")
def agent_vuln_rescan(asset_id: int, current_user: GRCUser = Depends(require_auth),
                      db: Session = Depends(get_db)):
    """Re-run the host-CVE match for an AGENT-managed asset on its latest telemetry. Agent hosts can't
    be remote-scanned, so 'rescan' here re-evaluates the agent's reported inventory against the CVE DB.
    Fire-and-forget: creates a trackable scan job the Vulnerabilities tab polls. Returns {ok}."""
    tenant_id = get_user_primary_tenant(current_user, db)
    asset = db.get(ITAsset, asset_id)
    if asset is None or asset.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="asset not found")
    _auto_vuln_first_scan(db.get_bind(), tenant_id, asset_id)
    return {"ok": True}


@router.post("/bulk-enroll")
def bulk_enroll(body: BulkEnrollIn, current_user: GRCUser = Depends(require_auth),
                db: Session = Depends(get_db)):
    if not body.hosts:
        raise HTTPException(422, "hosts is empty")
    tenant_id = get_user_primary_tenant(current_user, db)
    out = []
    for h in body.hosts:
        agent, enr = _new_agent(db, tenant_id, name=h.hostname.strip() or "agent",
                                mode=h.mode or "collector", os_family=h.os_family,
                                asset_id=h.asset_id, user_id=current_user.id,
                                hostname=h.hostname.strip() or None)
        out.append({"hostname": h.hostname, "agent_id": agent.id, "enrollment_token": enr})
    db.commit()
    return {"count": len(out), "enrollments": out}


@router.post("/{agent_id}/revoke")
def revoke_agent(agent_id: int, reason: Optional[str] = None,
                 current_user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)):
    tenant_id = get_user_primary_tenant(current_user, db)
    agent = (db.query(ComplianceAgent)
             .filter(ComplianceAgent.id == agent_id, ComplianceAgent.tenant_id == tenant_id).first())
    if not agent:
        raise HTTPException(404, "Agent not found")
    now = datetime.utcnow()
    agent.status = "revoked"
    agent.revoked_at = now
    agent.revoked_by_user_id = current_user.id
    agent.revoke_reason = reason
    agent.api_token_hash = None          # the agent can no longer report
    agent.enrollment_token_hash = None   # and the install link is dead
    agent.updated_at = now
    # its connection goes too (as on a re-install): it would keep winning the host's scans over its agentless login
    from grc.models import IntegrationConnection
    (db.query(IntegrationConnection)
     .filter(IntegrationConnection.assigned_collector_agent_id == agent.id)
     .update({"is_active": False, "status": "revoked"}, synchronize_session=False))
    db.commit()
    return {"ok": True, "id": agent_id, "status": "revoked"}


# ── AGENT-facing (token auth, no user session) ──────────────────────────────
class AgentEnrollIn(BaseModel):
    enrollment_token: str
    hostname: Optional[str] = None
    os_family: Optional[str] = None
    agent_version: Optional[str] = None
    ip_address: Optional[str] = None
    domain: Optional[str] = None            # AD/DNS domain the machine is joined to (WORKGROUP if none)
    part_of_domain: Optional[bool] = None   # true only when actually AD-joined


class ReportIn(BaseModel):
    hostname: Optional[str] = None
    os_name: Optional[str] = None
    os_family: Optional[str] = None
    ip_address: Optional[str] = None
    agent_version: Optional[str] = None
    software: Optional[List[Dict[str, Any]]] = None   # [{name, version, ...}]
    inventory: Optional[Dict[str, Any]] = None         # hardware/os/network block
    deep: Optional[str] = None                         # raw stdout of the deep probe (JSON on win, sectioned on linux)
    recon: Optional[Dict[str, Any]] = None             # {open_ports:[{port,proto,service,version,evidence}], packages:[{name,version}], collected_at}
    ai: Optional[Dict[str, Any]] = None                # {ai_items:[...], gpu:[...]} (AI Discovery; omitted when the collector did not run)


def _agent_by_api_token(db: Session, authorization: Optional[str]) -> ComplianceAgent:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer api_token")
    token = authorization.split(" ", 1)[1].strip()
    agent = (db.query(ComplianceAgent)
             .filter(ComplianceAgent.api_token_hash == _hash(token)).first())
    if not agent or agent.status == "revoked":
        raise HTTPException(401, "Invalid or revoked api_token")
    return agent


def _domain_allowed(allowed_domain: Optional[str], reported: Optional[str],
                    part_of_domain: Optional[bool]) -> bool:
    """Whether a machine reporting (reported, part_of_domain) may enrol under
    allowed_domain. No binding (None/blank) → always allowed. Match is
    case-insensitive; a dotted AD domain additionally requires a real domain
    join, so merely renaming a workgroup to the domain name won't pass."""
    if not allowed_domain or not allowed_domain.strip():
        return True
    want = allowed_domain.strip().lower()
    got = (reported or "").strip().lower()
    if got != want:
        return False
    if "." in want and not part_of_domain:
        return False
    return True


@router.post("/enroll")
def agent_enroll(body: AgentEnrollIn, db: Session = Depends(get_db)):
    """The installed agent exchanges its one-time enrollment token for a
    long-lived api_token. No user session — the enrollment token IS the auth."""
    agent = (db.query(ComplianceAgent)
             .filter(ComplianceAgent.enrollment_token_hash == _hash(body.enrollment_token)).first())
    if not agent or agent.status == "revoked":
        raise HTTPException(401, "Invalid or revoked enrollment token")
    now = datetime.utcnow()
    if agent.enrollment_expires_at and now > agent.enrollment_expires_at:
        raise HTTPException(401, "Enrollment token expired")
    if agent.enrollment_max_uses is not None and (agent.enrollment_uses or 0) >= agent.enrollment_max_uses:
        raise HTTPException(401, "Enrollment token already used")
    # Domain binding: refuse a machine that isn't joined to the required domain,
    # even with a valid token — this is what stops a leaked install command from
    # onboarding an outside PC (it reports WORKGROUP / a different domain).
    # shortcut: trusts the agent's self-reported domain; upgrade to a machine-cert
    # / AD-attested join proof if spoofing by a token-holder becomes a concern.
    if not _domain_allowed(agent.allowed_domain, body.domain, body.part_of_domain):
        raise HTTPException(
            403,
            f"This machine is not joined to the required domain "
            f"('{agent.allowed_domain}'); enrollment refused.")
    # FLEET token (domain-locked, reusable): each machine spawns/UPDATES its OWN child agent, deduped by
    # hostname so a re-install (even days later with a fresh command) maps to the SAME device, not a new one.
    # The token is NOT burned (stays reusable until its 24h expiry). Single tokens keep burn-on-use.
    if agent.kind == "fleet":
        host = (body.hostname or "").strip()
        target = None
        if host:
            target = (db.query(ComplianceAgent)
                      .filter(ComplianceAgent.tenant_id == agent.tenant_id,
                              ComplianceAgent.hostname == host,
                              ComplianceAgent.kind == "spawned",
                              ComplianceAgent.status != "revoked").first())
        if target is None:
            cbase = f"{(body.os_family or agent.os_family or 'agent')} - {host or 'host'}"
            cname, k = cbase, 1
            while db.query(ComplianceAgent.id).filter(
                    ComplianceAgent.tenant_id == agent.tenant_id,
                    ComplianceAgent.agent_name == cname).first():
                k += 1
                cname = f"{cbase} ({k})"
            target = ComplianceAgent(
                tenant_id=agent.tenant_id, agent_name=cname, mode=agent.mode,
                os_family=body.os_family or agent.os_family, hostname=host or None,
                status="pending", kind="spawned", spawned_from_agent_id=agent.id,
                allowed_domain=agent.allowed_domain,
                enrollment_max_uses=0, enrollment_uses=0,
                created_by_user_id=agent.created_by_user_id, created_at=now, updated_at=now)
            db.add(target)
            db.flush()
        agent.enrollment_uses = (agent.enrollment_uses or 0) + 1   # count enrolments; token stays reusable
    else:
        target = agent
        agent.enrollment_token_hash = None  # single-use: burn it
        agent.enrollment_uses = (agent.enrollment_uses or 0) + 1

    api_token = "aak_" + secrets.token_urlsafe(32)
    target.api_token_hash = _hash(api_token)
    target.status = "active"
    target.enrolled_at = now
    target.last_heartbeat_at = now
    if body.hostname:
        target.hostname = body.hostname
    if body.os_family:
        target.os_family = body.os_family
    if body.agent_version:
        target.agent_version = body.agent_version
    if body.ip_address:
        target.ip_address = body.ip_address
    target.updated_at = now
    db.commit()
    return {"agent_id": target.id, "api_token": api_token, "report_interval_s": 3600}


def _is_link_local(ip: Optional[str]) -> bool:
    import ipaddress
    try:
        return ipaddress.ip_address((ip or "").strip()).is_link_local
    except ValueError:
        return False


def _routed_ipv4(network: Any) -> Optional[str]:
    """The host's real address from the deep probe's adapter list: an IPv4 on an
    adapter that has a default gateway, skipping link-local / loopback."""
    import ipaddress
    data = (network or {}).get("data") if isinstance(network, dict) else None
    for nic in data if isinstance(data, list) else []:
        if not isinstance(nic, dict) or not any(nic.get("gateway") or []):
            continue
        for ip in nic.get("ipv4") or []:
            try:
                a = ipaddress.ip_address(str(ip).strip())
            except ValueError:
                continue
            if a.version == 4 and not (a.is_link_local or a.is_loopback):
                return str(a)
    return None


def _routed_mac(network: Any) -> Optional[str]:
    """MAC of the adapter that has a default gateway (the one _routed_ipv4 reads), normalised."""
    from grc.modules.asset_discovery.services.dhcp_enrich import normalize_mac
    data = (network or {}).get("data") if isinstance(network, dict) else None
    for nic in data if isinstance(data, list) else []:
        if isinstance(nic, dict) and any(nic.get("gateway") or []) and normalize_mac(nic.get("mac")):
            return normalize_mac(nic.get("mac"))
    return None


def _apply_deep_identity(asset: ITAsset, pp: Dict[str, Any]) -> None:
    """Copy the agent's own hardware identity and routed IP onto the asset's columns.
    The deep probe already reports them (pp['identity'], pp['network']) but they only
    lived in platform_properties, so the record showed no maker/model/serial and kept
    whatever IP the first adapter happened to have (often a 169.254 placeholder)."""
    from grc.modules.compliance_plugins.services.agentless_inventory import _clean_hw
    idn = pp.get("identity") if isinstance(pp.get("identity"), dict) else {}
    data = idn.get("data") if isinstance(idn.get("data"), dict) else {}
    hw = _clean_hw({"manufacturer": data.get("manufacturer"), "model": data.get("model"),
                    "serial_number": data.get("serial") or data.get("bios_serial")})
    for col, val in hw.items():
        if not getattr(asset, col, None):
            setattr(asset, col, val)
    ip = _routed_ipv4(pp.get("network"))
    # The agent is ground truth for its own host: refresh a missing / link-local / changed address.
    if ip and ip != asset.ip_address:
        asset.ip_address = ip
    mac = _routed_mac(pp.get("network"))   # same field + format the agentless path fills (_clean_hw)
    if mac and mac != asset.primary_mac:
        asset.primary_mac = mac




def _storage_gb(storage: Any) -> Optional[int]:
    """Total disk size from the deep probe's storage section, read as the agentless deep read reads it."""
    from grc.modules.asset_discovery.services.deep_collect import disks_total_gb
    data = (storage or {}).get("data") if isinstance(storage, dict) else None
    return disks_total_gb(data.get("physical_disks") if isinstance(data, dict) else None)


def _memory_gb(mem: Any) -> Optional[int]:
    """The agent inventory's memory string: "16303152 kB" (Linux /proc/meminfo) or "31.7 GB" (Windows/mac)."""
    m = _re.match(r"\s*([\d.]+)\s*([kMG])B", str(mem or ""), _re.I)
    if not m:
        return None
    return round(float(m.group(1)) / {"k": 1 << 20, "m": 1 << 10, "g": 1}[m.group(2).lower()]) or None


def _linux_mac(network: Any, ip: Optional[str]) -> Optional[str]:
    """MAC of the Linux interface that holds the host's address (agentless reads the default-route NIC's)."""
    from grc.modules.asset_discovery.services.dhcp_enrich import normalize_mac
    data = (network or {}).get("data") if isinstance(network, dict) else None
    ifaces = data.get("interfaces") if isinstance(data, dict) else None
    for nic in ifaces if isinstance(ifaces, list) and ip else []:
        if isinstance(nic, dict) and any(str(a).split("/")[0] == ip for a in nic.get("ipv4") or []):
            return normalize_mac(nic.get("mac"))
    return None


def _reported_mac(network: Any) -> Optional[str]:
    """The agent's own MAC list (it needs no tool on the host): the primary adapter's (agent >= 1.5.3), or the only one."""
    from grc.modules.asset_discovery.services.dhcp_enrich import normalize_mac
    net = network if isinstance(network, dict) else {}
    macs = [m for m in net.get("macs") or [] if m]
    return normalize_mac(net.get("primary_mac") or (macs[0] if len(macs) == 1 else None))


def _fill_agent_columns(asset: ITAsset, inventory: Dict[str, Any], pp: Dict[str, Any]) -> None:
    """The columns agentless fills from its probe, from the agent's own report: empty columns only
    (upsert_reported_asset's rule), so a curated or connector value is never replaced."""
    from grc.modules.compliance_plugins.services.agentless_inventory import _clean_hw
    from grc.services.connector_asset import fill_empty
    hw = inventory.get("hardware") if isinstance(inventory.get("hardware"), dict) else {}
    idn = (pp.get("identity") or {}).get("data") if isinstance(pp.get("identity"), dict) else None
    idn = idn if isinstance(idn, dict) else {}
    cols = _clean_hw({"cpu_cores": hw.get("cpu_count"), "memory_gb": _memory_gb(hw.get("memory")),
                      "storage_gb": _storage_gb(pp.get("storage")), "fqdn": idn.get("fqdn"),
                      "primary_mac": _linux_mac(pp.get("network"), asset.ip_address) or _reported_mac(inventory.get("network"))})
    if asset.ip_address and not asset.known_ips:   # discovery records the address it saw; the agent is that proof here
        asset.known_ips = [asset.ip_address]
    if not asset.manufacturer:   # no DMI (a VM, WSL): discovery's MAC-vendor lookup, as on the agentless asset
        from grc.modules.asset_discovery.services.executor import _oui_vendor
        cols["manufacturer"] = _oui_vendor(asset.primary_mac or cols.get("primary_mac"))
    cols["vendor"] = asset.manufacturer or cols.get("manufacturer")   # discovery sets both to the same maker
    cols["platform_kind"] = "server"      # the agentless host default (deep_collect)
    cols["asset_role"] = "host"
    fill_empty(asset, cols)


@change_source("agent")
def _upsert_asset_from_report(db: Session, agent: ComplianceAgent, body: ReportIn, now: datetime) -> int:
    """Land the agent's locally-collected inventory on an ITAsset — additive,
    mirroring the agentless credentialed path (platform_properties + software).
    Matches the agent's linked asset, else by hostname within the tenant, else
    creates one. Returns the asset id."""
    asset: Optional[ITAsset] = None
    if agent.asset_id:
        asset = db.get(ITAsset, agent.asset_id)
    host = (body.hostname or agent.hostname or "").strip()
    if asset is None and host:
        # The connectors' matcher: any case, short vs full name (Defender reports "desktop-ce3efjb" for the
        # agent's "DESKTOP-CE3EFJB"), never a software child carrying the host's name (prod 2026-12-09).
        # No IP: a DHCP-reused address must not bind this PC to another machine's asset.
        from types import SimpleNamespace
        from grc.modules.connectors.sync_runner import _match_ci_asset
        asset = _match_ci_asset(db, agent.tenant_id, SimpleNamespace(
            serial_number=None, mac_address=None, fqdn=host if "." in host else None,
            host_name=host, ip_address=None, name=host))
    if asset is None:
        asset = ITAsset(
            tenant_id=agent.tenant_id, name=host or f"agent-{agent.id}",
            asset_type="infrastructure", host_name=host or None,
            ip_address=body.ip_address, origin_source="agent",
            source_system="agent", discovery_state="discovered",
            first_seen_at=now,
        )
        db.add(asset)
        db.flush()
    # Fill blanks only for curated identity; always refresh observed telemetry.
    # A link-local 169.254.x address is a disconnected adapter, never the host's address.
    if body.ip_address and not asset.ip_address and not _is_link_local(body.ip_address):
        asset.ip_address = body.ip_address
    if body.os_family:
        asset.os_family = body.os_family
    # Normalize the reported OS caption to the benchmark key (e.g. "Microsoft
    # Windows 11 Pro" → "windows-11"). Without os_normalized the CIS scan's
    # per-asset benchmark filter skips every plugin for an agent host (the
    # pinned-asset NO-OS guard), so local CIS would silently run nothing.
    if body.os_name:
        from grc.modules.compliance_plugins.services.os_detector import normalize_os_string
        _fam, _norm, _build, _edition = normalize_os_string(body.os_name)
        if _norm:
            asset.os_normalized = _norm
            if not asset.os_version:
                asset.os_version = body.os_name
    pp = dict(asset.platform_properties or {})
    pp["agent"] = {
        "provenance": "agent", "agent_id": agent.id,
        "os_name": body.os_name, "os_family": body.os_family,
        "agent_version": body.agent_version, "reported_at": now.isoformat(),
        "inventory": body.inventory or {},
    }
    # Rich local telemetry: the agent runs the SAME deep probe the credentialed
    # path uses, but locally (LocalSystem/root — no creds), so we parse it with
    # the SAME parser and merge the {status,data} domains (os/cpu/memory/storage/
    # defender/firewall/security_products/bitlocker/…) at the top level. The
    # Overview then renders an agent host exactly like an agentless credentialed
    # scan. A parse hiccup must never fail the report.
    if body.deep:
        fam = (body.os_family or "").lower()
        try:
            from grc.modules.compliance_plugins.services.agentless_inventory import (
                _parse_deep_windows, _parse_deep_linux, _parse_deep_mac,
            )
            if fam == "windows":
                sections = _parse_deep_windows(body.deep)
            elif fam in ("linux", "unix"):
                sections = _parse_deep_linux(body.deep)
            elif fam in ("darwin", "macos"):
                sections = _parse_deep_mac(body.deep)
            else:
                sections = {}
            for k, v in (sections or {}).items():
                pp[k] = v
        except Exception:
            pass
        _apply_deep_identity(asset, pp)
    _fill_agent_columns(asset, body.inventory or {}, pp)
    # Local recon (ground truth from the host itself): namespaced under 'recon'
    # so the pentest arming can read authoritative open ports/services. Projected
    # to the agreed keys (evidence is dropped here — it rides the finding rows).
    if body.recon:
        # Keep the agent's recon block as-is (os_family + windows surface + any
        # future keys the pentest lane reads) and only strip the per-port evidence
        # (that rides the finding rows, not platform_properties).
        _rec = dict(body.recon)
        _rec["open_ports"] = [
            {"port": _p.get("port"), "proto": _p.get("proto"),
             "service": _p.get("service"), "version": _p.get("version")}
            for _p in (body.recon.get("open_ports") or []) if isinstance(_p, dict)
        ]
        _rec.setdefault("os_family", (body.os_family or "").lower() or None)
        _rec.setdefault("collected_at", now.isoformat())
        pp["recon"] = _rec
    asset.platform_properties = pp
    if body.software:
        # Windows registers some products under more than one uninstall key, so
        # the raw list can carry the same (name, version) twice. Collapse to one.
        _seen, _sw = set(), []
        for s in body.software:
            k = (s.get("name"), s.get("version"), s.get("release"))   # rpm: two kernels can share a version
            if k in _seen:
                continue
            _seen.add(k)
            _sw.append(s)
        iis = iis_software_entry(pp.get("services"), body.os_name, _sw)
        if iis:
            _sw.append(iis)
        # a new inventory replaces the list: keep the tracked-software links and keys we stored on its entries
        from grc.modules.compliance_plugins.services.software_normaliser import (
            annotate_agent_inventory, preserve_promotions)
        _sw = annotate_agent_inventory(db, _sw, (body.recon or {}).get("open_ports"))
        asset.detected_software_json = preserve_promotions(asset.detected_software_json, _sw)
    asset.last_seen_at = now
    asset.last_seen_source = "agent"
    # Recompute the security posture from the fresh deep data + software, so the
    # agent host's antivirus/EDR/endpoint-protected summary reflects what the
    # agent just reported — the agentless path does this via apply_posture, and
    # without it an enriched agent host stays stuck at its pre-enrichment
    # "unprotected" summary even though Defender/EDR data is now present.
    try:
        from grc.modules.compliance_plugins.services.security_classifier import apply_posture
        apply_posture(asset)
    except Exception:
        pass
    return asset.id


def _ensure_agent_connection(db: Session, agent: ComplianceAgent, asset: ITAsset, now: datetime) -> None:
    """Give a Linux agent a host-pinned connection tagged with itself as the
    collector, so a UI/scheduled CIS scan on the agent's asset is dispatched to
    the agent (run_service.execute_plugin collector branch) rather than attempting
    an agentless SSH reach we don't have for a NAT'd / firewalled endpoint.

    The connection's integration_type is the transport family the scan's
    per-plugin filter requires: ``linux_ssh`` for Linux (oscap runs locally) and
    ``windows_winrm`` for Windows (the agent runs the plugin's PowerShell check
    locally and ships raw stdout; the server scores it). Either way the collector
    tag (assigned_collector_agent_id) makes execute_plugin create a PENDING agent
    job instead of a remote reach we don't have for a NAT'd / firewalled endpoint.
    macOS also uses ``linux_ssh`` — its CIS benchmark plugins are shell-command
    checks (osascript/defaults/sw_vers), which the macOS endpoint agent runs
    LOCALLY (as root) and ships raw stdout for the server to score, exactly like
    the Windows path. The connection's console_url is the asset host, so it
    matches ONLY this asset (connection_matcher) and never another host.
    Idempotent on the agent id."""
    from grc.models import IntegrationConnection
    fam = (agent.os_family or "").lower()
    itype = ("linux_ssh" if fam in ("linux", "unix", "darwin", "macos")
             else "windows_winrm" if fam == "windows" else None)
    if itype is None:
        return
    host = (asset.host_name or asset.ip_address or "").strip()
    if not host:
        return
    existing = (db.query(IntegrationConnection)
                .filter(IntegrationConnection.tenant_id == agent.tenant_id,
                        IntegrationConnection.assigned_collector_agent_id == agent.id)
                .first())
    if existing is not None:
        existing.console_url = host  # asset IP/name can drift; keep it current
        existing.integration_type = itype  # OS could be learned after first report
        existing.is_active = True
        existing.status = "connected"
        existing.updated_at = now
        return
    db.add(IntegrationConnection(
        tenant_id=agent.tenant_id,
        integration_type=itype,                  # transport family the scan filter accepts
        category="collector",
        connection_name=f"Agent · {agent.agent_name} (#{agent.id})"[:200],
        console_url=host,
        assigned_collector_agent_id=agent.id,
        is_active=True,
        status="connected",
        created_at=now, updated_at=now,
    ))


_FIRST_SCAN_WHY = {
    "no_benchmark_key": "Not started yet: CAIVA does not know its version, so no CIS benchmark is picked. It starts on the "
                        "agent's next report once the version is known.",
    "locked": "Not started: a scan of it is already running.",
    "no_actor": "Not started: no active user to record the scan under.",
    "error": "Not started: the scan stopped with an error (see the server log); it is retried on the next report.",
}


def _mark_first_scan(wdb, asset, agent_id, outcome: str, hint: Optional[str] = None) -> None:
    """What the agent's first CIS scan did, on the asset (shown there): started with N rules, or why not."""
    n = int(outcome.split(":")[1]) if outcome.startswith("queued:") else None
    why = (None if n else ("No CIS rule could run: " + (hint or "none of its benchmark's rules is runnable here."))
           if n == 0 else _FIRST_SCAN_WHY.get(outcome))
    pp = dict(asset.platform_properties or {})
    pp["agent_first_scan"] = {"agent_id": agent_id, "at": datetime.utcnow().isoformat(), "cis": outcome,
                              "rules": n, "reason": why}
    asset.platform_properties = pp
    wdb.commit()


def _first_cis_scan(wdb, tenant_id: int, asset_id: int, agent_id: Optional[int] = None) -> str:
    """One fire-once CIS sweep of a freshly reporting agent's asset. Returns the outcome
    and LOGS every outcome (queued N rules / why it was skipped / the error), so a first
    report that scans nothing is never silent again. Never raises.
    With `agent_id` (the agent the asset just became backed by) it runs once PER AGENT, even when the asset was
    scanned before another way (tracked agentless, then given its agent), and the outcome is kept on the asset."""
    import logging
    from grc.modules.compliance_plugins.router import _do_scan_all, _scan_lock_acquire, _scan_lock_release
    from grc.models._37_artifact_catalog_tenant_artifacts import CompliancePluginRun
    log = logging.getLogger(__name__)
    acquired = False
    try:
        asset = wdb.get(ITAsset, asset_id)
        if asset is None:
            return "no_asset"
        mark = (lambda o, h=None: _mark_first_scan(wdb, asset, agent_id, o, h)) if agent_id else (lambda o, h=None: None)
        _pp = getattr(asset, "platform_properties", None)
        done = _pp.get("agent_first_scan") if isinstance(_pp, dict) else None
        if agent_id and isinstance(done, dict) and done.get("agent_id") == agent_id and (done.get("rules") or 0) > 0:
            return "already_scanned"
        if not asset.os_normalized:
            log.warning("agent auto-CIS: asset %s has no benchmark key yet; no first scan", asset_id)
            mark("no_benchmark_key")
            return "no_benchmark_key"
        # runs that only errored (an agentless login that never worked) are not a scan
        prior = None if agent_id else (wdb.query(CompliancePluginRun.id)
                 .filter(CompliancePluginRun.tenant_id == tenant_id, CompliancePluginRun.asset_id == asset_id,
                         CompliancePluginRun.status != "error").first())
        if prior is not None:
            log.info("agent auto-CIS: asset %s already scanned; no first scan", asset_id)
            return "already_scanned"
        actor = wdb.query(GRCUser).filter(GRCUser.is_active.is_(True)).order_by(GRCUser.id).first()
        if actor is None:
            log.warning("agent auto-CIS: no active user to attribute the scan of asset %s to", asset_id)
            mark("no_actor")
            return "no_actor"
        if not _scan_lock_acquire(tenant_id, asset_id):
            log.info("agent auto-CIS: a scan of asset %s is already running", asset_id)
            mark("locked")
            return "locked"
        acquired = True
        res = _do_scan_all(wdb, tenant_id, asset_id, actor, benchmark=None, runner_type=None, connection_id=None) or {}
        n = len(res.get("runs") or [])
        if n:
            log.info("agent auto-CIS: asset %s first scan queued %s rule(s)", asset_id, n)
            mark(f"queued:{n}")
            return f"queued:{n}"
        log.warning("agent auto-CIS: asset %s first scan queued nothing (%s)", asset_id, res.get("hint") or "no runnable rule")
        mark("queued:0", res.get("hint"))
        return "queued:0"
    except Exception:
        log.exception("agent auto-CIS first scan of asset %s failed (non-fatal)", asset_id)
        try:
            wdb.rollback()
            a2 = wdb.get(ITAsset, asset_id)
            if a2 is not None and agent_id:
                _mark_first_scan(wdb, a2, agent_id, "error")
        except Exception:  # noqa: BLE001
            pass
        return "error"
    finally:
        if acquired:
            _scan_lock_release(tenant_id, asset_id)


def _auto_cis_first_scan(tenant_engine, tenant_id: int, asset_id: int, agent_id: Optional[int] = None) -> None:
    """Enrolment IS the trigger — the agent host shouldn't have to click 'Scan'.
    On a fresh install's FIRST report we auto-run its CIS sweep in the background
    (the collector connection + os_normalized are already in place by now, so the
    scan dispatches to the agent). Fire-once is durable, not just in-memory: we
    skip if ANY prior compliance run exists for this asset, and the per-asset scan
    lock stops a concurrent re-fire mid-window (restart, re-report, heartbeat).
    A later manual 'Scan' re-runs as normal. Never raises into the report path."""
    import threading
    import logging

    def _worker():
        from sqlalchemy.orm import sessionmaker
        wdb = sessionmaker(bind=tenant_engine, expire_on_commit=False)()
        try:
            _first_cis_scan(wdb, tenant_id, asset_id, agent_id)
        finally:
            wdb.close()

    threading.Thread(target=_worker, daemon=True,
                     name=f"agent-cis-autoscan-t{tenant_id}-a{asset_id}").start()


def _auto_vuln_first_scan(tenant_engine, tenant_id: int, asset_id: int) -> None:
    """Enrolment ALSO triggers the host's VULN sweep — the agent can't reach a CVE
    db itself, so it reports its installed-package / patch surface and HERE we turn
    that into host-linked CVE findings the SAME way a pentest scan job does:
    Windows -> KB->CVE patch-state, Linux/macOS -> packages -> grype on a synthesized
    SBOM, then enrich + arm + adjudicate (the exact tail _run_scan_job runs for an
    agent host). Runs in the background on the FIRST report (a re-install resets the
    agent row, so it fires again); a later manual 'Scan' re-runs as normal. grype
    runs a container (heavy, ~minutes), so this never runs inline on the report path.
    Never raises into the report.
    shortcut: fires once at install; re-run via manual Scan. Upgrade: re-fire when the
    reported package-set changes."""
    import threading
    import logging
    from types import SimpleNamespace

    def _worker():
        from sqlalchemy.orm import sessionmaker
        from grc.modules.pentest import matcher_slots, service as _pt
        Sess = sessionmaker(bind=tenant_engine, expire_on_commit=False)
        wdb = Sess()
        log = logging.getLogger(__name__)
        sj = None
        try:
            asset = wdb.get(ITAsset, asset_id)
            if asset is None:
                return
            recon = _pt._asset_recon(wdb, asset_id)
            if not recon:
                return
            if not (recon.get("packages") or recon.get("windows")):
                return  # nothing to match → don't spin up grype for an empty set
            target = (asset.host_name or asset.ip_address or "") or ""
            # Trackable scan-job row so the asset Vulnerabilities tab can show a "scanning"
            # state (parity with CIS) instead of a misleading empty list while this background
            # CVE sweep runs. Fire-and-forget worker; this never blocks the agent report path.
            from grc.models import PentestScanJob as _PSJ
            from datetime import datetime as _dtnow
            sj = _PSJ(tenant_id=tenant_id, asset_id=asset_id, target=target, lane="host",
                      find_mcp="agent", status="queued", stage=matcher_slots.WAITING, progress=0)
            wdb.add(sj); wdb.commit()
            asset = recon = None            # nothing of the host stays in memory, and no connection, while it waits
            if not _pt.wait_for_matcher(wdb, sj.id, "host-cve"):
                sj = None                   # another process took it over, or a user removed it
                return
            recon = _pt._asset_recon(wdb, asset_id)
            if not recon:
                raise LookupError(f"asset {asset_id} is gone")
            job = SimpleNamespace(asset_id=asset_id, tenant_id=tenant_id,
                                  target=target, id=f"agent-vuln-a{asset_id}")
            _pt._scan_watch_start()   # honest verdict when the CVE matchers' containers can't start
            _count = _pt._ingest_agent_recon(wdb, job, recon)
            matcher_slots.slots.give()
            for _fn in (lambda: _pt._enrich_cve_metadata(wdb, asset_id, tenant_id),
                        lambda: _pt._arm_cve_signals(wdb, asset_id, tenant_id),
                        lambda: _pt._arm_service_version_signals(wdb, asset_id, tenant_id)):
                try:
                    _fn()
                except Exception:
                    log.warning("agent auto-vuln enrich/arm pass failed (non-fatal)", exc_info=True)
            try:
                _pt.llm_classify(wdb, tenant_id, asset_id, candidates_only=True)
            except Exception:
                log.warning("agent auto-vuln adjudicate failed (non-fatal)", exc_info=True)
            _gap_status, _gap_note = _pt._scan_gap_verdict(_count or 0)
            sj.status = _gap_status or "done"; sj.progress = 100; sj.finished_at = _dtnow.utcnow()
            sj.findings_count = _count or 0
            if _gap_note:
                sj.error = _gap_note
            wdb.commit()
        except Exception:
            log.exception("agent auto-vuln first scan failed (non-fatal)")
            if sj is not None:
                try:
                    sj.status = "failed"; sj.finished_at = _dtnow.utcnow(); wdb.commit()
                except Exception:
                    pass
        finally:
            matcher_slots.slots.give()
            _pt._scan_watch_stop()
            wdb.close()

    threading.Thread(target=_worker, daemon=True,
                     name=f"agent-vuln-autoscan-t{tenant_id}-a{asset_id}").start()


_EPHEMERAL_PORT_MIN = 49152  # IANA dynamic/private port range start


def _recon_rows(asset_id: int, host: str, ports: list) -> list:
    """Normalized finding rows (the pentest _lrow shape) from recon open ports —
    one info row per port, affected_component = service + version (what the
    pentest arming keys on). Stable vid so a re-report UPSERTS instead of
    duplicating. Pure (no DB), so it is unit-checkable."""
    import hashlib
    rows = []
    for p in ports:
        if not isinstance(p, dict):
            continue
        try:
            port = int(p.get("port"))
        except (TypeError, ValueError):
            continue
        if port <= 0:
            continue
        proto = str(p.get("proto") or "tcp").lower()[:8]
        # UDP in the dynamic range is a transient client socket (browser QUIC/WebRTC, svchost),
        # not a listening service; a new random port each report used to pile up as new findings.
        if proto == "udp" and port >= _EPHEMERAL_PORT_MIN:
            continue
        service = str(p.get("service") or "").strip()
        version = str(p.get("version") or "").strip()
        component = (f"{service} {version}".strip() or service)[:120] or None
        title = f"Open port {port}/{proto}: {service or 'unknown service'}"
        if version:
            title = f"{title} ({version})"
        title = title[:500]
        digest = hashlib.sha1(f"recon|{title}|{port}/{proto}".encode("utf-8", "replace")).hexdigest()[:12]
        fields = {
            "title": title, "severity": "info", "affected_host": (host or "")[:255],
            "evidence": str(p.get("evidence") or title)[:4000], "status": "open",
            "source": "agent:recon", "plugin_family": "Agent Recon", "affected_port": port,
        }
        if component:
            fields["affected_component"] = component
        rows.append({
            "vid": f"AGENT-RECON-{asset_id}-{digest}"[:50], "kind": "network",
            "source_slug": "recon", "title": title, "affected_url": None,
            "affected_component": component, "affected_port": port, "cve_id": None,
            "fields": fields,
        })
    return rows


def _ingest_recon_findings(db: Session, tenant_id: int, asset_id: int, host: str,
                           recon: Dict[str, Any]) -> int:
    """Persist agent recon open ports as 'agent:recon' register findings through the
    SAME writer the pentest engine uses (dedup + grc_vulnerability_asset_links), so
    agent-reported ground truth lands in the register exactly like engine findings."""
    rows = _recon_rows(asset_id, host, list(recon.get("open_ports") or []))
    if not rows:
        return 0
    from grc.modules.pentest import service as _pt
    return _pt._write_rows(db, tenant_id, asset_id, _pt._dedup_findings(rows))


@router.post("/report")
def agent_report(body: ReportIn, authorization: Optional[str] = Header(default=None),
                 db: Session = Depends(get_db)):
    """The agent POSTs its locally-collected inventory. Authed by the api_token."""
    agent = _agent_by_api_token(db, authorization)
    now = datetime.utcnow()
    first_report = agent.last_result_at is None  # capture before we stamp it below
    asset_id = _upsert_asset_from_report(db, agent, body, now)
    agent.asset_id = asset_id
    _asset = db.get(ITAsset, asset_id)
    if _asset is not None:
        _ensure_agent_connection(db, agent, _asset, now)
    agent.last_result_at = now
    agent.last_heartbeat_at = now
    agent.status = "active"
    if body.hostname and not agent.hostname:
        agent.hostname = body.hostname
    if body.agent_version:
        agent.agent_version = body.agent_version
    agent.updated_at = now
    # One agent per host (take-over): a freshly (re)installed agent reporting for
    # this asset supersedes any OLDER agent bound to the same asset — the new one
    # takes over, the old row is revoked and its collector connection retired, so
    # re-installing never leaves a duplicate/stale agent in the list.
    from grc.models import IntegrationConnection
    for old in (db.query(ComplianceAgent)
                .filter(ComplianceAgent.tenant_id == agent.tenant_id,
                        ComplianceAgent.asset_id == asset_id,
                        ComplianceAgent.id != agent.id,
                        ComplianceAgent.status != "revoked").all()):
        old.status = "revoked"
        old.revoked_at = now
        old.revoke_reason = f"superseded by re-install (agent #{agent.id})"
        old.api_token_hash = None
        old.enrollment_token_hash = None
        old.updated_at = now
        (db.query(IntegrationConnection)
         .filter(IntegrationConnection.assigned_collector_agent_id == old.id)
         .update({"is_active": False, "status": "revoked"}, synchronize_session=False))
    db.commit()
    # Local recon → register findings (best-effort; isolated so it never fails the
    # report, like the deep-probe parse above). Agent hosts are refused REMOTE scan
    # by the pentest engine, so this ground truth is how they get into the register.
    if body.recon:
        try:
            _a2 = db.get(ITAsset, asset_id)
            _rh = (_a2.host_name or _a2.ip_address or "") if _a2 else ""
            _ingest_recon_findings(db, agent.tenant_id, asset_id, _rh, body.recon)
        except Exception:
            db.rollback()
    # AI Discovery: the agent's AI items (+ AI read off its installed software). Isolated: never fails the report.
    try:
        from grc.modules.ai_inventory.service import ai_discovery_enabled, ingest_ai_items, sync_ai_findings
        _a3 = db.get(ITAsset, asset_id)
        if _a3 is not None and ai_discovery_enabled(db, agent.tenant_id):
            _ai = body.ai if isinstance(body.ai, dict) else None
            _ar = ingest_ai_items(db, _a3, (_ai.get("ai_items") or []) if _ai is not None else None, "agent",
                                  gpu=_ai.get("gpu") if _ai is not None else None,
                                  listen_read=not (_ai or {}).get("listen_error"))
            db.commit()
            if (_ai or {}).get("listen_error"):
                import logging
                logging.getLogger(__name__).warning("AI inventory: asset %s sent no port list (%s); known ports kept",
                                                    asset_id, str(_ai["listen_error"])[:200])
            if _ar.get("findings_due"):
                sync_ai_findings(db, _a3)
    except Exception:
        db.rollback()
        import logging
        logging.getLogger(__name__).warning("AI inventory ingest failed for asset %s (non-fatal)", asset_id, exc_info=True)
    # Fresh install → auto-run CIS + VULN once, no click needed (guards inside).
    if first_report and asset_id:
        _auto_cis_first_scan(db.get_bind(), agent.tenant_id, asset_id)
        _auto_vuln_first_scan(db.get_bind(), agent.tenant_id, asset_id)
    return {"ok": True, "asset_id": asset_id}


@router.get("/ai-catalogue")
def agent_ai_catalogue(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    """The AI catalogue the agent's AI collector matches against (versioned; the agent caches it). Agent token
    auth. AI Discovery switched off for the tenant -> an empty catalogue, so the agent collects nothing."""
    agent = _agent_by_api_token(db, authorization)
    from grc.modules.ai_inventory.catalogue import get_catalogue
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    cat = get_catalogue()
    if not ai_discovery_enabled(db, agent.tenant_id):
        return {**cat, "enabled": False, "entries": []}
    from grc.modules.ai_observability.local_usage import agent_spec
    from grc.modules.ai_observability.net_usage import agent_spec as net_spec
    return {**cat, "enabled": True, "usage": agent_spec(db, agent.tenant_id, agent.agent_version or "0"),   # agents >= 1.4.0 read AI usage
            "net": net_spec()}                                                     # agents >= 1.4.1 watch AI services


AI_USAGE_MAX_BODY = 16 << 20       # the agent sends ~2 MB pushes; anything far larger is refused before it is parsed


@router.post("/ai-usage")
async def agent_ai_usage(request: Request, authorization: Optional[str] = Header(default=None),
                         db: Session = Depends(get_db)):
    """New lines of the AI programs' session files on the agent's host (agent >= 1.4.0, every few minutes). Stored
    idempotently; anything but 200 makes the agent keep its read position and send the chunk again."""
    from starlette.concurrency import run_in_threadpool
    agent = await run_in_threadpool(_agent_by_api_token, db, authorization)
    raw = bytearray()
    async for part in request.stream():
        raw += part
        if len(raw) > AI_USAGE_MAX_BODY:
            raise HTTPException(413, "push too large")
    try:
        body = json.loads(bytes(raw))
    except ValueError:
        raise HTTPException(400, "not JSON")
    if not isinstance(body, dict):
        raise HTTPException(400, "expected an object")
    return await run_in_threadpool(_store_ai_usage, db, agent, body)


def _store_ai_usage(db: Session, agent, body: Dict[str, Any]) -> Dict[str, Any]:
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    from grc.modules.ai_observability.local_usage import store_push
    if not ai_discovery_enabled(db, agent.tenant_id):
        # not 200: the agent keeps its position, so turning AI discovery back on loses no history
        raise HTTPException(409, "AI discovery is off for this tenant")
    host = db.get(ITAsset, agent.asset_id) if agent.asset_id else None
    if host is None or host.tenant_id != agent.tenant_id:
        raise HTTPException(409, "report the host first")
    from grc.modules.ai_observability.local_usage import holds_history, wanted_since
    if body.get("resumed") is True and not holds_history(db, agent.tenant_id, host.id):
        # the agent read this host's history before but none of it is here (the asset was deleted and re-added):
        # agents >= 1.4.2 drop their positions and send it all again
        return {"ok": True, "reset": True}
    out = {"ok": True, **store_push(db, agent.tenant_id, host, body, "agent")}
    out["want"] = wanted_since(db, agent.tenant_id, host.id)   # agents >= 1.4.2 read that history next
    if out["want"]:
        from grc.modules.ai_observability.local_usage import note_sent
        note_sent(db, agent.tenant_id, host.id)                  # the request reached the PC (shown on the reading bar)
    if _version_tuple(getattr(agent, "agent_version", None)) >= (1, 4, 6):
        from grc.modules.ai_observability.local_usage import reread_keys
        keys = reread_keys(db, agent.tenant_id, host.id)
        if keys:
            out["reset_keys"] = keys        # agents >= 1.4.6 read these programs' files again from the start
    return out


AI_NET_MAX_BODY = 4 << 20         # a day of minutes for a busy PC is well under 1 MB


@router.post("/ai-net")
async def agent_ai_net(request: Request, authorization: Optional[str] = Header(default=None),
                       db: Session = Depends(get_db)):
    """AI network watch (agent >= 1.4.1, every 5 minutes): per user, program and AI service, the minutes it was seen
    and the connections open then. No content. Anything but 200 makes the agent keep the minutes and send them again."""
    from starlette.concurrency import run_in_threadpool
    agent = await run_in_threadpool(_agent_by_api_token, db, authorization)
    raw = bytearray()
    async for part in request.stream():
        raw += part
        if len(raw) > AI_NET_MAX_BODY:
            raise HTTPException(413, "push too large")
    try:
        body = json.loads(bytes(raw))
    except ValueError:
        raise HTTPException(400, "not JSON")
    if not isinstance(body, dict):
        raise HTTPException(400, "expected an object")
    return await run_in_threadpool(_store_ai_net, db, agent, body)


def _store_ai_net(db: Session, agent, body: Dict[str, Any]) -> Dict[str, Any]:
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    from grc.modules.ai_observability.net_usage import store_push
    if not ai_discovery_enabled(db, agent.tenant_id):
        raise HTTPException(409, "AI discovery is off for this tenant")
    host = db.get(ITAsset, agent.asset_id) if agent.asset_id else None
    if host is None or host.tenant_id != agent.tenant_id:
        raise HTTPException(409, "report the host first")
    return {"ok": True, **store_push(db, agent.tenant_id, host, body, "agent")}


AI_KEYS_MAX_BODY = 1 << 20        # 500 items of short fields is well under 1 MB


@router.post("/ai-keys")
async def agent_ai_keys(request: Request, authorization: Optional[str] = Header(default=None),
                        db: Session = Depends(get_db)):
    """AI provider keys found on the agent's host: {"scanned_at", "items": [...]}, the full current set (places not
    reported any more are marked gone). Only a fingerprint and the last 4 characters of each key; never the key."""
    from starlette.concurrency import run_in_threadpool
    agent = await run_in_threadpool(_agent_by_api_token, db, authorization)
    raw = bytearray()
    async for part in request.stream():
        raw += part
        if len(raw) > AI_KEYS_MAX_BODY:
            raise HTTPException(413, "push too large")
    try:
        body = json.loads(bytes(raw))
    except ValueError:
        raise HTTPException(400, "not JSON")
    if not isinstance(body, dict):
        raise HTTPException(400, "expected an object")
    return await run_in_threadpool(_store_ai_keys, db, agent, body)


def _store_ai_keys(db: Session, agent, body: Dict[str, Any]) -> Dict[str, Any]:
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    from grc.modules.ai_keys.service import InvalidSightings, store_sightings
    if not ai_discovery_enabled(db, agent.tenant_id):
        raise HTTPException(409, "AI discovery is off for this tenant")
    host = db.get(ITAsset, agent.asset_id) if agent.asset_id else None
    if host is None or host.tenant_id != agent.tenant_id:
        raise HTTPException(409, "report the host first")
    scanned_at = None
    if body.get("scanned_at") is not None:
        try:
            scanned_at = datetime.fromisoformat(str(body["scanned_at"]).replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(422, "scanned_at is an ISO 8601 time")
    try:
        return {"ok": True, **store_sightings(db, agent.tenant_id, host.id, body.get("items"), "agent", scanned_at)}
    except InvalidSightings as exc:
        db.rollback()
        raise HTTPException(422, str(exc))


@router.get("/collect-script/{os_family}", response_class=PlainTextResponse)
def agent_collect_script(os_family: str, authorization: Optional[str] = Header(default=None),
                         db: Session = Depends(get_db)):
    """The deep inventory probe the agent runs LOCALLY (as LocalSystem/root, so no
    credentials are needed). It is the SAME script the agentless credentialed path
    runs over WinRM/SSH — served whole here because local execution has no command-
    line size limit. Token-gated: only an enrolled agent fetches it."""
    _agent_by_api_token(db, authorization)  # authz: must be a valid agent token
    from grc.modules.compliance_plugins.services.agentless_inventory import (
        _WIN_DEEP_PS, _LINUX_DEEP_SH, _MAC_DEEP_SH,
    )
    fam = (os_family or "").lower()
    if fam == "windows":
        return _WIN_DEEP_PS
    if fam in ("linux", "unix"):
        return _LINUX_DEEP_SH
    if fam in ("darwin", "macos"):
        return _MAC_DEEP_SH
    raise HTTPException(404, "No deep probe for this OS")


class HeartbeatIn(BaseModel):
    privileged: Optional[bool] = None   # 1.5.4: runs as administrator / LocalSystem / root (older agents send {})


@router.post("/heartbeat")
def agent_heartbeat(body: Optional[HeartbeatIn] = None, authorization: Optional[str] = Header(default=None),
                    db: Session = Depends(get_db)):
    agent = _agent_by_api_token(db, authorization)
    now = datetime.utcnow()
    agent.last_heartbeat_at = now
    if body is not None and body.privileged is not None:
        agent.privileged = body.privileged
    if agent.status != "active":
        agent.status = "active"
    agent.updated_at = now
    db.commit()
    # Tell the agent whether a scan-now was requested, and the version it should be
    # running (it self-updates when this differs from its own).
    return {"ok": True, "scan_now": bool(agent.pending_scan_at), "agent_version": offered_version(agent.agent_version)}


# ── Agent CIS jobs (local compliance execution) ─────────────────────────────
class CisResultIn(BaseModel):
    run_id: int
    status: Optional[str] = None      # final verdict (oscap path); None for windows raw
    summary: Optional[str] = ""
    raw_output: Optional[Dict[str, Any]] = None
    # Windows checks: the agent ships the RAW command output and the server
    # scores it with the same evaluator the credentialed WinRM path uses.
    stdout: Optional[str] = None
    exit_status: Optional[int] = None
    stderr: Optional[str] = None
    # Database checks (software agents): the rows the agent's read-only query
    # returned (first rows only) + the full row count, or the query error. The
    # server scores them with the SAME evaluator the agentless SQL runners use.
    rows: Optional[List[List[Any]]] = None
    rowcount: Optional[int] = None
    error: Optional[str] = None


_SQL_RUNNERS = ("postgres_sql", "mysql_sql", "mssql_sql")
# agent shell exit codes that mean the check never produced a verdict (graded "error", not "failed")
_UNEVALUABLE_EXIT = {-1: "the check timed out or could not start", 127: "the check command was not found"}


def _score_agent_sql(plugin, r: "CisResultIn"):
    """RunnerResult for a SQL rule the software agent ran locally."""
    from grc.modules.compliance_plugins.runners.registry import RunnerResult
    from grc.modules.compliance_plugins.runners.extended_runners import _evaluate_sql_row
    cd = plugin.check_definition if isinstance(plugin.check_definition, dict) else {}
    sql = cd.get("sql") or cd.get("command")
    if r.error:
        return RunnerResult(status="error", summary=f"Agent query failed: {r.error}"[:4000],
                            error_message=r.error[:500], raw_output={"sql": sql, "engine": "agent-sql"})
    rowcount = int(r.rowcount or 0)
    first = (r.rows or [None])[0] if r.rows else None
    ok, detail = _evaluate_sql_row(first, cd.get("expect") or {"kind": "row_count_nonzero"}, rowcount)
    msg = (cd.get("pass_message") or "Check passed.") if ok else (cd.get("fail_message") or "Check failed.")
    return RunnerResult(status="passed" if ok else "failed", summary=f"{msg} ({detail})",
                        raw_output={"sql": sql, "rowcount": rowcount, "first_row": first,
                                    "expectation_detail": detail, "engine": "agent-sql"})


class CisResultsIn(BaseModel):
    results: List[CisResultIn]


@router.get("/jobs")
def agent_jobs(authorization: Optional[str] = Header(default=None),
               db: Session = Depends(get_db)):
    """Pending CIS rules this agent must run locally. Each carries the oscap
    datastream+profile+rule_id so the agent runs `oscap xccdf eval` itself and
    posts verdicts to /agents/jobs/results. These rows were created as 'pending'
    by the agentless executor's collector branch (run_service.execute_plugin)."""
    from grc.models import CompliancePlugin, CompliancePluginRun
    from grc.modules.compliance_plugins.runners.winrm_runner import is_command_safe
    agent = _agent_by_api_token(db, authorization)
    rows = (db.query(CompliancePluginRun, CompliancePlugin)
            .join(CompliancePlugin, CompliancePlugin.id == CompliancePluginRun.plugin_id)
            .filter(CompliancePluginRun.executed_by_agent_id == agent.id,
                    CompliancePluginRun.status == "pending").all())
    jobs = []
    for run, plugin in rows:
        cd = plugin.check_definition if isinstance(plugin.check_definition, dict) else {}
        # A rule for another OS family (Linux-only shell check on a Windows host, ...) is Not applicable,
        # never sent to fail or error on the wrong OS.
        from grc.modules.compliance_plugins.services.run_service import agent_not_applicable
        na = agent_not_applicable(cd, plugin.runner_type, agent.os_family)
        if na is not None:
            from grc.modules.compliance_plugins.services.run_service import _finalize_run
            _finalize_run(db, run, na, plugin=plugin, tenant_id=agent.tenant_id, user_id=None, triggered_by="agent")
            continue
        # Windows CIS: the agent runs the plugin's PowerShell/cmd check locally
        # (as SYSTEM, no creds) and ships raw stdout — the server scores it with
        # the SAME evaluator the credentialed WinRM path uses. Only ship a command
        # that passes the read-only safety gate, so a mutating command never runs
        # on the endpoint. Unsafe curated content (rare) is left pending.
        win = None
        if plugin.runner_type == "windows_winrm" or _windows_variant(cd, agent):
            # check_definition is usually FLAT ({shell,command,expect,...}); some
            # may nest it under a "windows_winrm" key. Prefer the nested form,
            # else use cd itself — mirrors run_service's effective_check handling.
            wcd = cd.get("windows_winrm") if isinstance(cd.get("windows_winrm"), dict) else cd
            cmd = (wcd or {}).get("command")
            if wcd and isinstance(cmd, str) and is_command_safe(cmd)[0]:
                win = {"shell": (wcd.get("shell") or "powershell"),
                       "command": cmd,
                       "timeout": int(wcd.get("timeout_seconds") or 30)}
        # macOS CIS: the benchmark plugins are shell-command checks (runner_type
        # 'linux_ssh'). The macOS endpoint agent runs the command LOCALLY (as root,
        # no creds) and ships raw stdout — the server scores it with the SAME
        # evaluator the credentialed SSH path uses. Gate with the SSH read-only
        # safety check so a mutating command never runs on the endpoint. Linux OS
        # agents run it from 1.3.3 (older ones get it closed below); Windows ignores it.
        sh = None
        if plugin.runner_type in ("linux_ssh", "netdev_ssh"):
            from grc.modules.compliance_plugins.runners.ssh_runner import (
                _is_command_safe as _ssh_safe, _sanitize_command as _ssh_sanitize,
            )
            scd = cd.get("linux_ssh") if isinstance(cd.get("linux_ssh"), dict) else cd
            scmd = (scd or {}).get("command")
            if scd and isinstance(scmd, str):
                # The endpoint agent runs as root (LaunchDaemon), so `sudo` is
                # redundant for it — and the read-only safety gate BLOCKS sudo,
                # which would otherwise silently drop every sudo-based macOS check.
                # Strip the sudo token (command word only) for the AGENT payload;
                # the STORED command is untouched, so the agentless SSH path (a
                # non-root user that DOES need sudo) is unchanged.
                scmd = _SUDO_WORD_RE.sub(lambda m: m.group(1), scmd)
                scmd = _ssh_sanitize(scmd)
                if _ssh_safe(scmd)[0]:
                    sh = {"command": scmd, "timeout": int(scd.get("timeout_seconds") or 30)}
        # Database CIS (software agents): ship the rule's SQL only when it passes the
        # read-only gate the agentless SQL runners apply; an unsafe statement is
        # finalized as an error here instead of being sent (or left pending forever).
        sql = None
        if plugin.runner_type in _SQL_RUNNERS:
            from grc.modules.compliance_plugins.runners.extended_runners import _is_sql_readonly
            q = cd.get("sql") or cd.get("command")
            safe, why = _is_sql_readonly(q if isinstance(q, str) else "")
            if not safe:
                from grc.modules.compliance_plugins.runners.registry import RunnerResult
                from grc.modules.compliance_plugins.services.run_service import _finalize_run
                _finalize_run(db, run, RunnerResult(status="error", summary=why, error_message="unsafe_sql"),
                              plugin=plugin, tenant_id=agent.tenant_id, user_id=None, triggered_by="agent")
                continue
            sql = {"sql": q, "timeout": int(cd.get("timeout_seconds") or 30)}
        if sh and not (win or sql or cd.get("oscap")):
            # a Linux OS agent before 1.3.3 never runs shell jobs: close it with the reason instead of pending forever
            from grc.modules.compliance_plugins.services.run_service import agent_shell_gap, _finalize_run
            gap = agent_shell_gap(agent)
            if gap:
                from grc.modules.compliance_plugins.runners.registry import RunnerResult
                _finalize_run(db, run, RunnerResult(status="error", summary=gap, error_message="agent_cannot_run_shell"),
                              plugin=plugin, tenant_id=agent.tenant_id, user_id=None, triggered_by="agent")
                continue
        if not (win or sh or sql or cd.get("oscap")):
            # nothing the agent may run (no command, or blocked by the read-only gate): finalize instead of
            # shipping an empty job, which the agent skips and this endpoint re-sent every poll, pending forever
            _finalize_unrunnable(db, run, plugin, agent.tenant_id)
            continue
        jobs.append({
            "run_id": run.id, "plugin_id": plugin.id,
            "rule_id": plugin.rule_id, "plugin_key": plugin.plugin_key,
            "benchmark": plugin.benchmark, "runner_type": plugin.runner_type,
            "oscap": cd.get("oscap"),  # {rule_id, datastream, profile} for linux oscap rules
            "win": win,                # {shell, command, timeout} for windows checks
            "sh": sh,                  # {command, timeout} for macOS shell checks
            "sql": sql,                # {sql, timeout} for database checks (software agents)
        })
    software = _software_requests(db, agent)
    if agent.pending_scan_at is not None:  # work pulled — clear the nudge
        agent.pending_scan_at = None
        db.commit()
    # `software`: tracked software on this agent's host waiting for an agent-side scan (asset Track-as-asset,
    # services/software_track.queue_agent_scan). Agents that do not know the field ignore it; the agent posts what
    # it finds to POST /agents/software-results.
    from grc.modules.ai_observability.local_usage import wants_reading
    # a user asked for older AI history than read so far: the agent (>= 1.4.5) starts reading it within ~15 s
    out = {"jobs": jobs, "count": len(jobs), "software": software,
           "ai_usage": bool(agent.asset_id) and wants_reading(db, agent.tenant_id, agent.asset_id)}
    # rejected AI tools this PC's agent (>= 1.5.0) must block: the whole wanted list, so a dropped tool is unblocked;
    # left out when it cannot be read, so the agent changes nothing (ai_inventory/pc_block.py)
    from grc.modules.ai_inventory.pc_block import unix_enabled, wanted_for_agent
    block = wanted_for_agent(db, agent)
    if block is not None:
        out["ai_block"] = block
        out["ai_block_unix"] = unix_enabled(db, agent.tenant_id)   # 1.5.1: Linux/macOS block only when this is true
    # software enforcement, signed, only to 1.5.4+ (software_enforce/): one-time actions ("sw_actions": stop now /
    # preview), the standing keep-stopped list of non-AI software ("sw_block") and the websites / extensions blocked
    # in the browsers ("br_block")
    from grc.modules.software_enforce import actions as sw_actions, browser as sw_browser, decisions as sw_decisions, \
        signing as sw_signing
    for field, read in (("sw_actions", sw_actions.for_agent), ("sw_block", sw_decisions.wanted_for_agent),
                        ("br_block", sw_browser.wanted_for_agent)):
        try:
            got = read(db, agent)
        except Exception:  # noqa: BLE001 — never break the CIS / software poll
            import logging
            db.rollback()
            logging.getLogger(__name__).warning("%s not read for agent %s", field, agent.id, exc_info=True)
            got = None
        if got is not None:
            out[field] = got
            out["action_key"] = sw_signing.public_key()
    return out


class AiBlockResultsIn(BaseModel):
    results: List[Dict[str, Any]]


@router.post("/ai-block-results")
def agent_ai_block_results(body: AiBlockResultsIn, authorization: Optional[str] = Header(default=None),
                           db: Session = Depends(get_db)):
    """What the agent did with its "ai_block" list: per tool blocked / unblocked / failed / not_supported / not_found
    and program file names. Stored and audit-logged by ai_inventory/pc_block.record_results."""
    agent = _agent_by_api_token(db, authorization)
    from grc.modules.ai_inventory.pc_block import record_results
    return {"ok": True, "stored": record_results(db, agent, body.results)}


@router.post("/sw-action-results")
def agent_sw_action_results(body: AiBlockResultsIn, authorization: Optional[str] = Header(default=None),
                            db: Session = Depends(get_db)):
    """What the agent (1.5.4+) did with each signed "sw_actions" entry: done / partly / not_found / changed / refused
    / needs_admin / not_supported / failed, counts, program file names; a preview also the exact files and processes
    it would touch. Stored and audited by software_enforce/actions.py."""
    agent = _agent_by_api_token(db, authorization)
    from grc.modules.software_enforce.actions import record_results
    return {"ok": True, "stored": record_results(db, agent, body.results)}


@router.post("/br-block-results")
def agent_br_block_results(body: AiBlockResultsIn, authorization: Optional[str] = Header(default=None),
                           db: Session = Depends(get_db)):
    """What the agent (1.5.4+) reports for its "br_block" (websites / extensions blocked in the browsers) entries.
    software_enforce/browser.py."""
    agent = _agent_by_api_token(db, authorization)
    from grc.modules.software_enforce.browser import record_agent_results
    return {"ok": True, "stored": record_agent_results(db, agent, body.results)}


@router.post("/sw-block-results")
def agent_sw_block_results(body: AiBlockResultsIn, authorization: Optional[str] = Header(default=None),
                           db: Session = Depends(get_db)):
    """What the agent (1.5.4+) reports for its "sw_block" (keep stopped) entries. software_enforce/decisions.py."""
    agent = _agent_by_api_token(db, authorization)
    from grc.modules.software_enforce.decisions import record_block_results
    return {"ok": True, "stored": record_block_results(db, agent, body.results)}


_IIS_NAME = _re.compile(r"internet information services|^iis\b(?!.*express)", _re.I)


def iis_software_entry(services, os_name: Optional[str], software: list) -> Optional[dict]:
    """IIS is a Windows feature, not an installed program, so it is never in the Uninstall-key inventory: add an
    "Internet Information Services" entry when the host has the W3SVC service. On Windows 10/11 and Server
    2016-2025 the only IIS is 10.0 (the OS agent does not send InetStp yet; its software agent reads it)."""
    rows = services.get("data") if isinstance(services, dict) else services
    if not isinstance(rows, list):
        return None
    w3 = next((s for s in rows if isinstance(s, dict) and str(s.get("name") or "").lower() == "w3svc"), None)
    if w3 is None or any(_IIS_NAME.search(str(s.get("name") or "")) for s in software if isinstance(s, dict)):
        return None
    osn = (os_name or "").lower()
    version = "10.0" if _re.search(r"windows (10|11)\b|server (2016|2019|2022|2025)", osn) else None
    from grc.modules.compliance_plugins.services.software_normaliser import normalise_software
    name = "Internet Information Services"
    return {"name": name, "version": version, "publisher": "Microsoft Corporation", "source": "windows_feature",
            "software_key": normalise_software(f"{name} {version or ''}".strip(), version),
            "attributes": {"service_name": "W3SVC", "service_state": w3.get("state")}}


def _windows_variant(cd, agent) -> bool:
    """A shell rule that also carries a Windows payload, on a Windows agent: run and score the Windows one."""
    return (str(getattr(agent, "os_family", "") or "").lower() == "windows"
            and isinstance(cd, dict) and isinstance(cd.get("windows_winrm"), dict))


def _finalize_unrunnable(db: Session, run, plugin, tenant_id: int) -> None:
    from grc.modules.compliance_plugins.runners.registry import RunnerResult
    from grc.modules.compliance_plugins.services.run_service import _finalize_run
    why = ("This check cannot run on the agent: its command is missing or is blocked by the read-only safety gate "
           "(the rule content needs review).")
    _finalize_run(db, run, RunnerResult(status="error", summary=why, error_message="not_runnable_on_agent"),
                  plugin=plugin, tenant_id=tenant_id, user_id=None, triggered_by="agent")


def _software_requests(db: Session, agent, mode: Optional[str] = None) -> list:
    """What the host's agent reads this round (services/software_track.host_agent_requests): tracked software waiting
    for it, tracked no-login software (hourly), and untracked no-login software into the host (asset_id 0).
    An agent >= 1.3.5 reads the hourly ones itself (/app-specs), so its job poll only carries just-tracked ones."""
    from grc.models import ITAsset
    from grc.routers.software_agents_router import host_agent_request
    from grc.services.software_track import host_agent_requests
    host = db.get(ITAsset, agent.asset_id) if agent.asset_id else None
    if host is None or host.tenant_id != agent.tenant_id:
        return []
    children = db.query(ITAsset).filter(ITAsset.tenant_id == agent.tenant_id, ITAsset.parent_asset_id == host.id).all()
    mode = mode or ("waiting" if _version_tuple(agent.agent_version) >= SELF_READS else "poll")
    reqs = host_agent_requests(agent, host, children, mode=mode)
    if reqs:
        db.commit()                     # the ask stamps: a read that never answers is not re-run every poll
    by_id = {a.id: a for a in children}
    return [{**r, **host_agent_request(by_id.get(r["asset_id"], host), r)} for r in reqs]


@router.get("/app-specs")
def agent_app_specs(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    """The host agent's hourly self-read (agent >= 1.3.5): how to read every no-login product installed on its host
    (library key + AppSpec recipe; asset_id of the tracked asset, or 0 = kept on the host until tracked), and the
    installed products it must skip because they have their own login (databases)."""
    from grc.models import ITAsset
    from grc.services.software_track import untracked_software
    agent = _agent_by_api_token(db, authorization)
    software = _software_requests(db, agent, mode="self")
    host = db.get(ITAsset, agent.asset_id) if agent.asset_id else None
    needs_login = sorted({r["name"] for r in untracked_software(host) if r["needs_login"]}) if host is not None else []
    return {"software": software, "needs_login": needs_login}


class SoftwareDetailsIn(BaseModel):
    os: str
    raw: str


@router.post("/software-details")
def agent_software_details(body: SoftwareDetailsIn, authorization: Optional[str] = Header(default=None),
                           db: Session = Depends(get_db)):
    """Agent 1.3.6+: the in-depth read of every program on its host (agent/details/*), kept on the host; the
    software pages under the host and the tracked software assets show it."""
    from grc.models import ITAsset
    from grc.services.software_details import store
    from grc.services.software_track import refresh_tracked_from_host
    agent = _agent_by_api_token(db, authorization)
    host = db.get(ITAsset, agent.asset_id) if agent.asset_id else None
    if host is None or host.tenant_id != agent.tenant_id:
        raise HTTPException(404, "This agent has no host asset yet")
    if body.os not in ("windows", "linux", "darwin") or len(body.raw) > 20_000_000:
        raise HTTPException(422, "Unsupported os or output too large")
    try:
        n = store(host, body.os, body.raw, "host_agent")
    except ValueError as e:              # malformed JSON from the Windows read: keep the last good read
        raise HTTPException(422, f"Could not read the output: {e}") from e
    refresh_tracked_from_host(db, host, "the host agent")
    db.commit()
    return {"programs": n}


class SoftwareResultIn(BaseModel):
    asset_id: int
    result: Dict[str, Any] = {}


@router.post("/software-results")
def agent_software_results(body: SoftwareResultIn,
                           authorization: Optional[str] = Header(default=None),
                           db: Session = Depends(get_db)):
    """What the agent found for one queued software scan. Accepted only for a software asset on this agent's own
    host that is waiting for this agent; stored as the asset's agent scan result."""
    from datetime import datetime as _dt
    from grc.models import ITAsset
    agent = _agent_by_api_token(db, authorization)
    if body.asset_id == 0:
        # untracked no-login software read into its host: kept hidden there until someone tracks it
        from grc.routers.software_agents_router import library_key_for, _MAX_PROPS_BYTES
        from grc.services.software_track import host_reads, store_host_facts
        host = db.get(ITAsset, agent.asset_id) if agent.asset_id else None
        key = library_key_for(str(body.result.get("software_key") or ""))
        if host is None or host.tenant_id != agent.tenant_id or not key or host_reads(None, key) != key:
            raise HTTPException(404, "No host read is expected for that software.")
        if len(json.dumps(body.result, default=str)) > _MAX_PROPS_BYTES:
            raise HTTPException(413, "Report too large")
        store_host_facts(host, key, body.result)
        db.commit()
        return {"ok": True, "landed": "host"}
    a = db.query(ITAsset).filter(ITAsset.id == body.asset_id, ITAsset.tenant_id == agent.tenant_id,
                                 ITAsset.parent_asset_id == agent.asset_id).first()
    req = (a.platform_properties or {}).get("agent_software_scan") if a is not None and isinstance(a.platform_properties, dict) else None
    if not isinstance(req, dict) or req.get("agent_id") != agent.id:
        raise HTTPException(404, "No software scan is waiting for this agent on that asset.")
    if body.result.get("product") is not None and isinstance(body.result.get("properties"), dict):
        # a collector report (the same shape a software agent sends): version, facts, history on the asset
        from grc.routers.software_agents_router import land_host_agent_result, _auto_software_vuln_scan
        first = req.get("status") != "done"
        changed = land_host_agent_result(db, agent, a, body.result)
        db.commit()
        # the software is now agent-backed: its CIS (once per agent) and its vulnerability pass start, as on enroll
        _auto_cis_first_scan(db.get_bind(), agent.tenant_id, a.id, agent.id)
        if first or changed:
            _auto_software_vuln_scan(db.get_bind(), agent.tenant_id, a.id)
        return {"ok": True, "landed": True}
    pp = dict(a.platform_properties)
    pp["agent_software_scan"] = {**req, "status": "done", "completed_at": _dt.utcnow().isoformat(),
                                 "result": body.result}
    a.platform_properties = pp
    db.commit()
    return {"ok": True, "landed": False}


@router.post("/jobs/results")
def agent_jobs_results(body: CisResultsIn,
                       authorization: Optional[str] = Header(default=None),
                       db: Session = Depends(get_db)):
    """Accept locally-produced CIS verdicts and finalize the pending run rows
    through the SAME path agentless uses — identical scoring, cascades and
    audit (run_service._finalize_run)."""
    from grc.models import CompliancePlugin, CompliancePluginRun
    from grc.modules.compliance_plugins.runners.registry import RunnerResult
    from grc.modules.compliance_plugins.services.run_service import _finalize_run
    agent = _agent_by_api_token(db, authorization)
    applied, skipped = 0, 0
    for r in body.results:
        run = db.get(CompliancePluginRun, r.run_id)
        if (run is None or run.executed_by_agent_id != agent.id
                or run.tenant_id != agent.tenant_id or run.status != "pending"):
            skipped += 1
            continue
        plugin = db.get(CompliancePlugin, run.plugin_id)
        if plugin is None:
            skipped += 1
            continue
        if plugin.runner_type in _SQL_RUNNERS and (r.rowcount is not None or r.error):
            result = _score_agent_sql(plugin, r)
        elif r.exit_status == -1 and (r.stderr or "").startswith("check is not runnable on"):
            # an older server shipped a check for the other OS family; the agent refused it
            result = RunnerResult(status="skipped", summary="Not applicable: " + (r.stderr or "")[:300],
                                  raw_output={"not_applicable": True})
        elif r.exit_status in _UNEVALUABLE_EXIT:
            # timed out / could not start (-1) or command not found (127): no evidence either way
            result = RunnerResult(
                status="error", summary=f"Could not evaluate: {_UNEVALUABLE_EXIT[r.exit_status]}.",
                error_message=(r.stderr or "")[:500] or _UNEVALUABLE_EXIT[r.exit_status],
                raw_output={"exit_status": r.exit_status, "stdout": (r.stdout or "")[:8192],
                            "stderr": (r.stderr or "")[:2048]})
        elif r.exit_status is not None and (plugin.runner_type == "windows_winrm"
                                            or _windows_variant(plugin.check_definition, agent)):
            # Windows: score the agent's raw output server-side with the SAME
            # evaluator (expect kinds + no-evidence guard) the WinRM runner uses,
            # so an agent verdict is identical to a credentialed-scan verdict.
            from grc.modules.compliance_plugins.runners.winrm_runner import evaluate_windows_result
            cd = plugin.check_definition if isinstance(plugin.check_definition, dict) else {}
            wcd = cd.get("windows_winrm") if isinstance(cd.get("windows_winrm"), dict) else cd
            result = evaluate_windows_result(wcd, r.stdout or "", int(r.exit_status), r.stderr or "")
        elif plugin.runner_type in ("linux_ssh", "netdev_ssh") and r.exit_status is not None:
            # macOS (and any shell-check) run locally by the agent: score the raw
            # output with the SAME evaluator the credentialed SSH runner uses, so an
            # agent verdict is identical to a credentialed-scan verdict.
            from grc.modules.compliance_plugins.runners.ssh_runner import evaluate_ssh_result
            cd = plugin.check_definition if isinstance(plugin.check_definition, dict) else {}
            scd = cd.get("linux_ssh") if isinstance(cd.get("linux_ssh"), dict) else cd
            result = evaluate_ssh_result(scd, r.stdout or "", int(r.exit_status), r.stderr or "")
        else:
            status = r.status if r.status in ("passed", "failed", "error", "skipped") else "error"
            result = RunnerResult(
                status=status, summary=(r.summary or "")[:4000],
                raw_output=r.raw_output or {},
                error_message=(r.summary or "")[:500] if status == "error" else None)
        _finalize_run(db, run, result, plugin=plugin, tenant_id=agent.tenant_id,
                      user_id=None, triggered_by="agent")
        applied += 1
    now = datetime.utcnow()
    agent.last_result_at = now
    agent.last_heartbeat_at = now
    db.commit()
    return {"ok": True, "applied": applied, "skipped": skipped}


# SCAP content roots the agent may fetch a datastream from. Serving the server's
# OWN datastream to the agent means it runs oscap against the exact same content
# the cloud uses, so rule IDs align perfectly and the host needs only the oscap
# binary (no local SCAP content to install or keep in sync).
_SCAP_DIRS = ("/opt/ssg", "/usr/share/xml/scap")


@router.get("/datastream")
def download_datastream(p: str, authorization: Optional[str] = Header(default=None),
                        db: Session = Depends(get_db)):
    """Stream a SCAP datastream to an enrolled agent. Whitelisted to the SCAP
    content dirs and realpath-checked, so `p` can't traverse out."""
    agent = _agent_by_api_token(db, authorization)  # token-gated
    real = os.path.realpath(p)
    if not any(real.startswith(d + os.sep) for d in _SCAP_DIRS) or not os.path.isfile(real):
        raise HTTPException(404, "datastream not available")
    from grc.modules.compliance_plugins.runners import scap_content
    host = db.get(ITAsset, agent.asset_id) if agent.asset_id else None
    path = scap_content.path_for_host(real, host.os_normalized if host else None)
    return FileResponse(path, media_type="application/xml", filename=os.path.basename(real))


# ── Installer download (the "Download agent" buttons) ───────────────────────
# Compiled binaries live outside git (built on the droplet), served from here.
AGENT_DIST = os.environ.get("AVA_AGENT_DIST", "/root/AVA/agent-dist")
_BIN = {
    "linux": "ava-agent-linux",
    "windows": "ava-agent-windows.exe",
    # macOS ships per-arch; the installer picks by `uname -m`.
    "darwin-amd64": "ava-agent-darwin-amd64",
    "darwin-arm64": "ava-agent-darwin-arm64",
}


def _public_base(request: Request) -> str:
    """The cloud origin the agent reports to — the same host the operator
    downloaded from, via the reverse proxy's X-Forwarded-* (nginx terminates TLS)."""
    override = os.environ.get("CONNECT_WIZARD_PUBLIC_URL", "").strip().rstrip("/")
    if override:
        return override
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host")
            or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


def _agent_base(request: Request, reachability: Optional[str]) -> str:
    """Where the installed agent phones home FOREVER (baked into the service).
      • 'public'  — the host the operator reached the console on (default; good
                    for testing, reachable from anywhere).
      • 'private' — the production address agents reach the server over their own
                    network (VPN / internal DNS), set once by ops in
                    AVA_AGENT_PRIVATE_URL. NOT the droplet's VPC private IP: that
                    is reachable only by other droplets in the VPC, not by agents
                    on client machines. We only pick which base to bake; the
                    actual private value is ops's to configure."""
    if (reachability or "public").strip().lower() == "private":
        priv = os.environ.get("AVA_AGENT_PRIVATE_URL", "").strip().rstrip("/")
        if not priv:
            raise HTTPException(409, "Private agent reachability is not configured on "
                                "the server. Set AVA_AGENT_PRIVATE_URL to the VPN / "
                                "internal address agents should reach, or use Public.")
        return priv
    return _public_base(request)


def _install_commands(request: Request, token: str, tenant: str,
                      reachability: Optional[str] = "public") -> Dict[str, str]:
    """One-line install commands the console shows for a fresh enrollment token —
    run in an elevated terminal on the target host. This is the primary install
    path (no downloaded .ps1/.sh to "open with…"): the one-liner fetches the
    personalised installer and executes it. ``?tenant_slug`` is carried so the
    tenant is baked even though the fetch has no browser session (TenantMiddleware
    resolves it from the query param). ``?reach`` is carried so the installer the
    agent fetches bakes the SAME base (public vs private) the console chose, rather
    than re-deriving it from the fetch host."""
    base = _agent_base(request, reachability)
    params = []
    if tenant:
        params.append(f"tenant_slug={tenant}")
    if (reachability or "public").strip().lower() == "private":
        params.append("reach=private")
    q = ("?" + "&".join(params)) if params else ""
    return {
        # Elevated PowerShell. iwr → iex runs the installer in the current session.
        "windows": f'iwr "{base}/api/agents/installer/windows/{token}{q}" -UseBasicParsing | iex',
        "linux": f'curl -fsSL "{base}/api/agents/installer/linux/{token}{q}" | sudo sh',
        "macos": f'curl -fsSL "{base}/api/agents/installer/macos/{token}{q}" | sudo sh',
    }


@router.get("/installer/{os_family}/bin")
def download_agent_binary(os_family: str):
    """The raw compiled agent binary. No auth — the enrollment token (needed to
    actually report) is what gates access to the tenant's data."""
    name = _BIN.get(os_family)
    if not name:
        raise HTTPException(404, "Unknown OS")
    path = os.path.join(AGENT_DIST, name)
    if not os.path.exists(path):
        raise HTTPException(503, "Agent binary not built yet for this platform")
    return FileResponse(path, media_type="application/octet-stream", filename=name)


def _linux_installer(url: str, token: str, tenant: str) -> str:
    return f"""#!/bin/sh
# Ava Compliance Agent installer (Linux). Downloads the agent, installs it as a
# systemd service, enrolls, and sends the first inventory to the cloud.
set -e
AVA_URL="{url}"
AVA_ENROLL="{token}"
AVA_TENANT="{tenant}"
[ "$(id -u)" -eq 0 ] || {{ echo "Run as root (sudo)"; exit 1; }}
install -d /opt/ava-agent
# Idempotent re-install: stop any running agent so the binary isn't busy (ETXTBSY).
systemctl stop ava-agent 2>/dev/null || true
# Clear the saved token so this (re)install claims the FRESH enrollment (take-over).
rm -f /etc/ava-agent/agent.json
echo "Downloading agent..."
curl -fsSL "$AVA_URL/api/agents/installer/linux/bin" -o /opt/ava-agent/ava-agent
chmod +x /opt/ava-agent/ava-agent
# OpenSCAP binary for the CIS scan (the datastream content is fetched from the
# server per job, so only the oscap engine is needed here). Best-effort —
# inventory still works without it.
echo "Installing the compliance scanner (OpenSCAP)..."
if command -v apt-get >/dev/null 2>&1; then
  apt-get update -qq >/dev/null 2>&1 || true
  apt-get install -y openscap-scanner >/dev/null 2>&1 || apt-get install -y libopenscap8 >/dev/null 2>&1 || true
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y openscap-scanner >/dev/null 2>&1 || true
elif command -v yum >/dev/null 2>&1; then
  yum install -y openscap-scanner >/dev/null 2>&1 || true
fi
cat > /etc/systemd/system/ava-agent.service <<UNIT
[Unit]
Description=Ava Compliance Agent
After=network-online.target
Wants=network-online.target
[Service]
Environment=AVA_URL=$AVA_URL
Environment=AVA_ENROLL=$AVA_ENROLL
Environment=AVA_TENANT=$AVA_TENANT
Environment=HTTPS_PROXY=${{HTTPS_PROXY:-}}
ExecStart=/opt/ava-agent/ava-agent
Restart=always
RestartSec=10
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now ava-agent
echo "Ava agent installed and started. It will appear in your console shortly."
"""


def _windows_installer(url: str, token: str, tenant: str) -> str:
    return f"""# Ava Compliance Agent installer (Windows). Run in an elevated PowerShell.
$ErrorActionPreference = "Stop"
# Not elevated -> the locked agent folder gives a bare "Access denied" later; say so now. (throw, not exit: iex runs in the user's shell)
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {{ throw "Run this in PowerShell opened as Administrator (right-click PowerShell > Run as administrator), then paste the same command again." }}
$AvaUrl = "{url}"
$AvaEnroll = "{token}"
$AvaTenant = "{tenant}"
$dir = "$env:ProgramData\\AvaAgent"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
# Lock the dir to SYSTEM + Administrators only — it holds the api_token + enrollment
# token, and default ProgramData is world-readable. New files inherit this ACL.
icacls "$dir" /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" 2>$null | Out-Null
# Idempotent re-install + migrate off the old scheduled-task installs: stop the
# service (if any), remove the old task, and free the .exe. ALL best-effort — a
# fresh PC has no service/task, so these are EXPECTED to "fail". schtasks writes
# that failure to stderr, which PowerShell 5.1 turns into a TERMINATING error
# under -ErrorAction Stop (and 2>$null does not always suppress it), so we lower
# the preference here and let cmd own the redirection (no NativeCommandError).
$ErrorActionPreference = "SilentlyContinue"
# A running prior agent HOLDS ava-agent.exe open, so overwriting it below would fail
# with 'file in use'. The SCM failure-action (restart/5000) would also resurrect the
# process right after a kill and re-lock the file. So: clear the failure action FIRST
# (a kill no longer triggers a restart), stop + fully DELETE the service (SCM can no
# longer restart it), kill any lingering process, then WAIT until the .exe is actually
# free before downloading. All best-effort — a fresh PC has no service/task.
sc.exe failure AvaAgent reset= 0 actions= "" 2>$null | Out-Null
sc.exe stop AvaAgent 2>$null | Out-Null
cmd /c "schtasks /End /TN AvaAgent >nul 2>nul"
cmd /c "schtasks /Delete /TN AvaAgent /F >nul 2>nul"
Stop-Process -Name ava-agent -Force -ErrorAction SilentlyContinue
sc.exe delete AvaAgent 2>$null | Out-Null
# Clear the saved token so this (re)install claims the FRESH enrollment — the new
# agent takes over and the backend supersedes the old row (one agent per host).
Remove-Item "$dir\\agent.json" -Force -ErrorAction SilentlyContinue
# Block until ava-agent.exe can be opened for exclusive write (process gone + lock
# released), re-killing if the SCM was mid-restart. Up to ~20s, then proceed anyway.
$exe = "$dir\\ava-agent.exe"
for ($i = 0; $i -lt 20; $i++) {{
  if (-not (Test-Path $exe)) {{ break }}
  try {{ $fh = [System.IO.File]::Open($exe, 'Open', 'ReadWrite', 'None'); $fh.Close(); break }}
  catch {{ Stop-Process -Name ava-agent -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 1000 }}
}}
$ErrorActionPreference = "Stop"
Write-Host "Downloading agent..."
Invoke-WebRequest "$AvaUrl/api/agents/installer/windows/bin" -OutFile "$dir\\ava-agent.exe" -UseBasicParsing
# Config the service reads at startup. A Windows service does NOT reliably inherit
# Machine env vars set in this same session, so the file — not the registry — is
# the dependable source; Machine env is kept only for an interactive/debug run.
# Optional corporate proxy: set $env:HTTPS_PROXY before running this installer.
$cfg = @{{ URL = $AvaUrl; Tenant = $AvaTenant; Enroll = $AvaEnroll; Proxy = $env:HTTPS_PROXY }} | ConvertTo-Json -Compress
[IO.File]::WriteAllText("$dir\\config.json", $cfg, (New-Object Text.UTF8Encoding $false))   # no BOM: the agent JSON reader rejects one
[Environment]::SetEnvironmentVariable('AVA_URL', $AvaUrl, 'Machine')
[Environment]::SetEnvironmentVariable('AVA_ENROLL', $AvaEnroll, 'Machine')
[Environment]::SetEnvironmentVariable('AVA_TENANT', $AvaTenant, 'Machine')
# Real Windows service: auto-start at boot AND auto-restart on crash (SCM failure
# actions). 'create' no-ops if it already exists; 'config' then updates it.
$bin = "`"$dir\\ava-agent.exe`""
sc.exe create AvaAgent binPath= $bin start= auto obj= LocalSystem DisplayName= "Ava Compliance Agent" 2>$null | Out-Null
sc.exe config AvaAgent binPath= $bin start= auto obj= LocalSystem | Out-Null
sc.exe failure AvaAgent reset= 86400 actions= restart/5000/restart/5000/restart/5000 | Out-Null
sc.exe description AvaAgent "Ava Compliance Agent - inventory + CIS hardening checks" | Out-Null
sc.exe start AvaAgent | Out-Null
Write-Host "Ava agent installed as an auto-restarting Windows service. It will appear in your console shortly."
"""


def _macos_installer(url: str, token: str, tenant: str) -> str:
    return f"""#!/bin/sh
# Ava Compliance Agent installer (macOS). Downloads the agent, installs it as a
# LaunchDaemon, enrolls, and sends the first inventory to the cloud. macOS agents
# report hardware/software inventory; local CIS (OpenSCAP) is Linux-only.
set -e
AVA_URL="{url}"
AVA_ENROLL="{token}"
AVA_TENANT="{tenant}"
[ "$(id -u)" -eq 0 ] || {{ echo "Run with sudo"; exit 1; }}
case "$(uname -m)" in
  arm64) BIN="darwin-arm64" ;;
  x86_64) BIN="darwin-amd64" ;;
  *) echo "Unsupported architecture: $(uname -m)"; exit 1 ;;
esac
install -d /opt/ava-agent
# Idempotent re-install: unload any running agent so the binary isn't busy.
launchctl bootout system /Library/LaunchDaemons/io.caiva.agent.plist 2>/dev/null || launchctl unload /Library/LaunchDaemons/io.caiva.agent.plist 2>/dev/null || true
# Clear the saved token so this (re)install claims the FRESH enrollment (take-over).
rm -f /etc/ava-agent/agent.json
echo "Downloading agent..."
curl -fsSL "$AVA_URL/api/agents/installer/$BIN/bin" -o /opt/ava-agent/ava-agent
chmod +x /opt/ava-agent/ava-agent
cat > /Library/LaunchDaemons/io.caiva.agent.plist <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>io.caiva.agent</string>
  <key>ProgramArguments</key><array><string>/opt/ava-agent/ava-agent</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>AVA_URL</key><string>$AVA_URL</string>
    <key>AVA_ENROLL</key><string>$AVA_ENROLL</string>
    <key>AVA_TENANT</key><string>$AVA_TENANT</string>
    <key>HTTPS_PROXY</key><string>${{HTTPS_PROXY:-}}</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
PLIST
launchctl load -w /Library/LaunchDaemons/io.caiva.agent.plist
echo "Ava agent installed and started. It will appear in your console shortly."
"""


@router.get("/installer/{os_family}/{enrollment_token}", response_class=PlainTextResponse)
def download_installer(os_family: str, enrollment_token: str, request: Request,
                       reach: str = "public"):
    """Personalised one-shot installer script with the tenant's enrollment token
    AND tenant slug baked in (the agent sends the slug as X-Tenant-Slug so the
    backend routes to the right per-tenant DB). The token IS the auth (same model
    as the connect wizard), so this is intentionally not user-session gated — but
    the tenant slug comes from the authenticated browser that downloads it. ``reach``
    (from the one-liner) decides whether AVA_URL is baked public or private."""
    url = _agent_base(request, reach)
    tenant = getattr(request.state, "tenant_slug", None) or ""
    if os_family == "linux":
        return _linux_installer(url, enrollment_token, tenant)
    if os_family == "windows":
        return _windows_installer(url, enrollment_token, tenant)
    if os_family in ("macos", "darwin"):
        return _macos_installer(url, enrollment_token, tenant)
    raise HTTPException(404, "Unknown OS")


if __name__ == "__main__":  # self-check — pure logic, no DB
    assert _hash("x") == _hash("x") and _hash("x") != _hash("y")
    assert len(_hash("anything")) == 64  # fits String(128)

    class _A:
        def __init__(self, status, hb):
            self.status = status; self.last_heartbeat_at = hb
    now = datetime.utcnow()
    assert _effective_status(_A("pending", None), now) == "pending"
    assert _effective_status(_A("revoked", now), now) == "revoked"
    assert _effective_status(_A("active", now), now) == "active"
    assert _effective_status(_A("active", now - timedelta(minutes=30)), now) == "stale"
    assert _effective_status(_A("active", now - timedelta(minutes=5)), now) == "active"

    lin = _linux_installer("https://app.caiva.io", "enr_abc", "ava")
    assert 'AVA_URL="https://app.caiva.io"' in lin and 'AVA_ENROLL="enr_abc"' in lin
    assert 'AVA_TENANT="ava"' in lin and "Environment=AVA_TENANT=$AVA_TENANT" in lin
    assert "/api/agents/installer/linux/bin" in lin and "systemctl enable --now ava-agent" in lin
    win = _windows_installer("https://app.caiva.io", "enr_xyz", "ava")
    assert '$AvaEnroll = "enr_xyz"' in win and '$AvaTenant = "ava"' in win

    # Domain binding gate.
    assert _domain_allowed(None, "WORKGROUP", False)          # no binding → any machine
    assert _domain_allowed("", "anything", False)             # blank binding → any machine
    assert _domain_allowed("bank.local", "bank.local", True)  # joined to the right AD domain
    assert _domain_allowed("bank.local", "BANK.LOCAL", True)  # case-insensitive
    assert not _domain_allowed("bank.local", "WORKGROUP", False)   # home/off-domain PC refused
    assert not _domain_allowed("bank.local", "other.local", True)  # wrong domain refused
    assert not _domain_allowed("bank.local", "bank.local", False)  # dotted domain requires real join
    assert _domain_allowed("WORKGROUP", "WORKGROUP", False)   # non-dotted name (e.g. test box) matches by name
    assert "ava-agent.exe" in win and "schtasks" in win and "AVA_TENANT" in win
    assert _BIN["linux"] == "ava-agent-linux" and _BIN["windows"] == "ava-agent-windows.exe"

    # Reachability: public derives from the request host; private uses the ops env
    # (and refuses when unset). A tiny fake Request is enough for the pure logic.
    class _Url:
        scheme = "https"; netloc = "app.caiva.io"
    class _Req:
        headers = {"host": "app.caiva.io"}; url = _Url()
    req = _Req()
    os.environ.pop("CONNECT_WIZARD_PUBLIC_URL", None)
    os.environ.pop("AVA_AGENT_PRIVATE_URL", None)
    assert _agent_base(req, "public") == "https://app.caiva.io"
    try:
        _agent_base(req, "private"); assert False, "private must refuse when unset"
    except HTTPException as e:
        assert e.status_code == 409
    os.environ["AVA_AGENT_PRIVATE_URL"] = "https://ava.internal/"
    assert _agent_base(req, "private") == "https://ava.internal"   # trailing slash stripped
    cmd_pub = _install_commands(req, "enr_1", "ava", "public")
    assert "app.caiva.io" in cmd_pub["linux"] and "tenant_slug=ava" in cmd_pub["linux"]
    assert "reach=private" not in cmd_pub["linux"]
    cmd_priv = _install_commands(req, "enr_1", "ava", "private")
    assert "ava.internal" in cmd_priv["linux"] and "reach=private" in cmd_priv["linux"]
    os.environ.pop("AVA_AGENT_PRIVATE_URL", None)

    # Recon finding rows: contract shape for the pentest gate (source/severity/
    # component/stable vid), and junk ports dropped.
    rr = _recon_rows(7, "10.0.0.5", [
        {"port": 22, "proto": "tcp", "service": "sshd", "version": "OpenSSH 8.9", "evidence": "x"},
        {"port": 80, "proto": "tcp", "service": "nginx", "version": ""},
        {"port": 0, "proto": "tcp", "service": "bad"},   # dropped: port <= 0
        {"port": "nope"},                                 # dropped: non-int
        {"port": 51972, "proto": "udp", "service": "chrome"},  # dropped: ephemeral UDP client socket
        "not-a-dict",                                     # dropped: not a mapping
    ])
    assert len(rr) == 2, rr
    r0 = rr[0]
    assert r0["fields"]["source"] == "agent:recon" and r0["fields"]["severity"] == "info"
    assert r0["fields"]["plugin_family"] == "Agent Recon" and r0["fields"]["status"] == "open"
    assert r0["fields"]["affected_port"] == 22 and r0["affected_component"] == "sshd OpenSSH 8.9"
    assert r0["fields"]["title"] == "Open port 22/tcp: sshd (OpenSSH 8.9)"
    assert r0["vid"].startswith("AGENT-RECON-7-") and len(r0["vid"]) <= 50
    assert rr[1]["affected_component"] == "nginx" and rr[1]["fields"]["title"] == "Open port 80/tcp: nginx"
    # Stable vid: re-reporting the same port upserts (does not duplicate).
    assert _recon_rows(7, "10.0.0.5", [{"port": 22, "proto": "tcp", "service": "sshd", "version": "OpenSSH 8.9"}])[0]["vid"] == r0["vid"]
    # Low UDP (a real service like DNS) and high TCP listeners are kept.
    assert len(_recon_rows(7, "h", [{"port": 53, "proto": "udp", "service": "dns"},
                                   {"port": 49664, "proto": "tcp", "service": "lsass"}])) == 2
    print("agents_router self-check PASSED")
