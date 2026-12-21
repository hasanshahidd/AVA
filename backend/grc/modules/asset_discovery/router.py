"""Asset discovery API — configure campaigns and scopes, read run history.

Scope of this increment (foundation):
  * campaign CRUD + scope CRUD          → live
  * run history (read)                  → live
  * POST .../run (trigger a scan)       → 501 until the execution worker lands

Every write is gated behind `compliance:discover:execute` — the same permission
that guards the existing CIDR/AD probes — because defining a scan scope is a
security-sensitive action even before the scan runs. Reads require auth only.

Tenant isolation: this is a database-per-tenant app, but we still filter every
query by the caller's primary tenant so a stray cross-tenant id cannot leak, and
every nested resource is re-checked against the parent it claims to belong to.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from grc.services.login_input import LoginText, Password, clean_password
from grc.crypto import encrypt_secret, decrypt_secret
from grc.models import (
    GRCUser,
    ITAsset,
    DiscoveryCampaign,
    DiscoveryScope,
    DiscoveryRun,
    DiscoveryObservation,
    CredentialProfile,
    IntegrationConnection,
    get_db,
)
from grc.models._47_asset_discovery_models import CREDENTIAL_KINDS, SECRET_KINDS
from grc.models._47_asset_discovery_models import (
    DISCOVERY_METHODS,
    SCOPE_KINDS,
)
from grc.routers.auth_router import (
    get_user_primary_tenant,
    require_auth,
    require_tenant_permission,
)

logger = logging.getLogger(__name__)

# Defining what to scan is a security-sensitive act — gate writes the same way
# the live CIDR/AD probes are gated.
_require_discover = require_tenant_permission("compliance:discover:execute")

# Reading discovery output (devices, topology, saved-login names, runs) is asset data: same VIEW gate as
# /assets, so a Help Desk-only (or role-less) user cannot enumerate the network map.
_require_view = require_tenant_permission("assets:asset_inventory:view")

router = APIRouter(prefix="/discovery", tags=["Asset Discovery"], dependencies=[Depends(_require_view)])

# Per-campaign run guard. A campaign must not have two runs executing at once —
# overlapping sweeps double the network load and race on the same observations.
# Mirrors the process-level lock the CIS scan-all endpoint uses. Keyed by
# (tenant_id, campaign_id). This is per-process; a multi-process deployment
# additionally relies on the DiscoveryJob lease columns for cross-worker safety.
_RUN_LOCK = threading.Lock()
_ACTIVE_RUNS: Dict[Tuple[int, int], str] = {}


def _acquire_run_lock(tenant_id: int, campaign_id: int) -> bool:
    key = (tenant_id, campaign_id)
    with _RUN_LOCK:
        if key in _ACTIVE_RUNS:
            return False
        _ACTIVE_RUNS[key] = datetime.utcnow().isoformat(timespec="seconds")
        return True


def _release_run_lock(tenant_id: int, campaign_id: int) -> None:
    with _RUN_LOCK:
        _ACTIVE_RUNS.pop((tenant_id, campaign_id), None)


# Live progress for the "try this login on every discovered device" sweep.
# The worker runs in a background thread and writes its outcome to the DB, but
# an operator watching the screen had no way to tell whether it was running,
# finished, or had silently died — every device just sat there. This is the
# progress the UI polls. Per-process and intentionally in-memory: it is a
# transient view of work in flight, and the durable record is the observation
# rows themselves.
_SWEEP_LOCK = threading.Lock()
_SWEEPS: Dict[int, Dict[str, Any]] = {}


def _sweep_start(tenant_id: int, total: int, kind: Optional[str]) -> None:
    with _SWEEP_LOCK:
        _SWEEPS[tenant_id] = {
            "running": True, "total": total, "done": 0, "connected": 0,
            # Deliberately separate outcomes. "rejected" = we had the right kind
            # of login and the device refused it (fix the credential).
            # "no_login" = we hold no credential of that kind covering it (add
            # one). "unknown_type" = the sweep couldn't classify it at all.
            # Collapsing these into one "skipped" hides the only thing that
            # tells the operator what to do next.
            "rejected": 0, "unreachable": 0, "no_login": 0, "unknown_type": 0, "already": 0,
            "kind": kind, "current": None,
            "started_at": datetime.utcnow().isoformat(timespec="seconds"),
            "finished_at": None, "error": None,
        }


def _awaiting_login(db: Session, o: DiscoveryObservation) -> bool:
    """Can an operator still give this device a login? True while it is unclaimed,
    OR adopted only as an uncredentialed (unmanaged) asset — the network sweep
    auto-adopts every live host, and a password is applied AFTERWARDS from
    Connections. False once a login has made its asset managed."""
    if o.resolution in ("ignored", "review"):
        return False
    if not o.resolved_asset_id:
        return o.resolution == "unclaimed"
    a = db.get(ITAsset, o.resolved_asset_id)
    return a is None or (getattr(a, "discovery_state", None) or "") != "managed"


def _sweep_update(tenant_id: int, **fields) -> None:
    with _SWEEP_LOCK:
        s = _SWEEPS.get(tenant_id)
        if s is None:
            return
        for k, v in fields.items():
            if k in ("done", "connected", "rejected", "unreachable", "no_login", "unknown_type", "already"):
                s[k] = s.get(k, 0) + v
            else:
                s[k] = v


def _sweep_finish(tenant_id: int, error: Optional[str] = None) -> None:
    with _SWEEP_LOCK:
        s = _SWEEPS.get(tenant_id)
        if s is None:
            return
        s["running"] = False
        s["current"] = None
        s["error"] = error
        s["finished_at"] = datetime.utcnow().isoformat(timespec="seconds")


# ── Request bodies ───────────────────────────────────────────────────────────

class ScopeIn(BaseModel):
    kind: str = Field(default="cidr")
    value: str = Field(min_length=1, max_length=500)
    exclude: bool = False
    note: Optional[str] = Field(default=None, max_length=500)


class CampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    method: str = Field(default="network")
    is_active: bool = True
    schedule_seconds: Optional[int] = Field(default=None, ge=300)  # >= 5 min if set
    # Comma-separated SNMP read communities for fingerprinting (blank = env default).
    snmp_communities: Optional[str] = Field(default=None, max_length=500)
    scopes: List[ScopeIn] = Field(default_factory=list)


class CampaignPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    method: Optional[str] = None
    is_active: Optional[bool] = None
    schedule_seconds: Optional[int] = Field(default=None, ge=300)
    snmp_communities: Optional[str] = Field(default=None, max_length=500)


# ── Validation helpers ───────────────────────────────────────────────────────

# A registrable domain or subdomain seed for EASM: >=2 dot-separated labels,
# each 1-63 chars, no leading/trailing hyphen, total <=253. No scheme, path, or
# spaces — those are rejected so a pasted URL fails at save, not mid-scan.
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$"
)


def _validate_scope(kind: str, value: str) -> None:
    """Reject a scope the scanner could never act on, at write time rather than
    at scan time — a bad CIDR should fail when the operator saves it, not
    silently produce an empty run later."""
    if kind not in SCOPE_KINDS:
        raise HTTPException(400, f"Invalid scope kind '{kind}'. One of: {', '.join(SCOPE_KINDS)}")
    if kind == "cidr":
        try:
            _net = ipaddress.ip_network(value, strict=False)
        except ValueError:
            raise HTTPException(400, f"'{value}' is not a valid CIDR (e.g. 10.0.0.0/24).")
        _MAX_SWEEP = 65536  # /16; larger ranges are split into their own campaigns
        if _net.num_addresses > _MAX_SWEEP:
            raise HTTPException(400, f"'{value}' covers {_net.num_addresses:,} addresses — too large to sweep in one campaign. Use /16 or smaller (max {_MAX_SWEEP:,} addresses), split into separate campaigns.")
    elif kind == "ip_range":
        parts = value.split("-")
        if len(parts) != 2:
            raise HTTPException(400, f"IP range must be 'start-end' (got '{value}').")
        try:
            ipaddress.ip_address(parts[0].strip())
            ipaddress.ip_address(parts[1].strip())
        except ValueError:
            raise HTTPException(400, f"'{value}' is not a valid IP range.")
    elif kind == "domain":
        if not _DOMAIN_RE.match(value.strip().lower()):
            raise HTTPException(
                400, f"'{value}' is not a valid domain (e.g. example.com — no https://, no path).")
    # ad_ou: any non-empty string is accepted; AD validates it at scan time.


def _validate_method(method: str) -> None:
    if method not in DISCOVERY_METHODS:
        raise HTTPException(400, f"Invalid method '{method}'. One of: {', '.join(DISCOVERY_METHODS)}")


# ── Serializers ──────────────────────────────────────────────────────────────

def _scope_dict(s: DiscoveryScope) -> dict:
    return {"id": s.id, "kind": s.kind, "value": s.value,
            "exclude": s.exclude, "note": s.note}


def _connect_error(prof: Any, host: Optional[str], exc: Exception) -> str:
    """What the operator reads when a connect fails: a rejected SSH / WinRM login is named as one."""
    from grc.modules.asset_discovery.services.deep_collect import classify_collect_error
    raw = str(exc)[:250]
    if classify_collect_error(exc) != "auth":
        return raw
    return (f"Login failed for user {getattr(prof, 'username', None) or '(none)'} on host {host or '(unknown)'}: "
            f"wrong username or password (the host said: {raw})")


def _attempt_status(o: DiscoveryObservation) -> Optional[Dict[str, str]]:
    """Classify what happened the last time we tried to connect this device.

    The worker records its outcome in resolution_note with a stable prefix, so
    both the queue and the Inbox can render the same verdict without either of
    them re-deriving it from free text.
    """
    if o.resolution != "unclaimed":
        return None
    note = o.resolution_note or ""
    if note.lower().startswith("login failed"):
        return {"code": "rejected", "label": "Login rejected", "detail": note}
    if note.startswith("unreachable") or "is not open on" in note:
        return {"code": "unreachable", "label": "Service not reachable", "detail": note}
    if note.startswith("collect error"):
        return {"code": "error", "label": "Collect error", "detail": note}
    if note.startswith("no "):
        return {"code": "no_login", "label": "No login for this type", "detail": note}
    if note.startswith("type unknown"):
        return {"code": "unknown_type", "label": "Type unknown", "detail": note}
    return None


# TCP port -> service name, and UDP-service token -> name. Turns "open ports"
# into readable "services" WITHOUT changing the discovery logic — this is
# presentation of evidence the sweep already gathered.
_PORT_SERVICE = {
    22: "SSH", 23: "Telnet", 53: "DNS", 80: "HTTP", 110: "POP3", 135: "RPC",
    139: "NetBIOS", 143: "IMAP", 389: "LDAP", 443: "HTTPS", 445: "SMB",
    515: "LPD", 554: "RTSP", 631: "IPP", 993: "IMAPS", 1433: "MSSQL",
    3306: "MySQL", 3389: "RDP", 5060: "SIP", 5432: "PostgreSQL", 5900: "VNC",
    5985: "WinRM", 5986: "WinRM/HTTPS", 8080: "HTTP", 8443: "HTTPS", 9100: "JetDirect",
}
_UDP_SERVICE = {"snmp": "SNMP", "dns": "DNS", "sip": "SIP"}
# evidence tag -> the discovery protocol it came from (for "why we identified it").
_EVIDENCE_SOURCE = {
    "snmp_sysdescr": "SNMP", "snmp": "SNMP", "ssh_banner": "SSH",
    "http_server": "HTTP", "http_title": "HTTP", "http_auth": "HTTP", "http_server:embedded": "HTTP",
    "dns": "DNS", "mac_oui": "OUI", "netbios": "NetBIOS", "mdns": "mDNS", "ssdp": "SSDP",
    "dhcp:vendor_class": "DHCP", "port:winrm": "WinRM", "port:rdp": "RDP", "port:smb": "SMB",
    "port:ssh": "SSH", "port:jetdirect": "JetDirect", "port:lpd": "LPD", "port:ipp": "IPP",
    "port:rtsp": "RTSP", "port:sip": "SIP", "port:telnet": "Telnet", "port:http": "HTTP",
    # EASM source tags — external discovery records WHICH intel source surfaced
    # the host, not a fingerprint protocol, so the UI can show "found via Shodan".
    "crt.sh": "Certificate Transparency", "certspotter": "Certificate Transparency",
    "shodan": "Shodan", "censys": "Censys", "securitytrails": "SecurityTrails",
    "virustotal": "VirusTotal", "otx": "AlienVault OTX", "binaryedge": "BinaryEdge",
    "fullhunt": "FullHunt", "fofa": "FOFA", "netlas": "Netlas.io", "urlscan": "urlscan.io",
}


def _services_for(open_ports, fp: dict) -> list:
    out: list = []
    for p in (open_ports or []):
        s = _PORT_SERVICE.get(p)
        if s and s not in out:
            out.append(s)
    for u in (fp.get("udp_services") or []):
        s = _UDP_SERVICE.get(u)
        if s and s not in out:
            out.append(s)
    return out


def _confidence_label(conf) -> Optional[str]:
    if conf is None:
        return None
    return "High" if conf >= 0.8 else ("Medium" if conf >= 0.5 else "Low")


def _discovery_sources(evidence, mac_address, vendor_source) -> list:
    out: list = []
    if mac_address:                       # a MAC means ARP/NDP saw it on the LAN
        out.append("ARP")
    for e in (evidence or []):
        lbl = _EVIDENCE_SOURCE.get(e)
        if lbl and lbl not in out:
            out.append(lbl)
    if vendor_source == "ieee_oui" and "OUI" not in out:
        out.append("OUI")
    return out


def _obs_dict(o: DiscoveryObservation) -> dict:
    """One discovered device, with EVERY field exposed separately (no value is
    concatenated into another). `raw` is retained for the details drawer."""
    raw = o.raw or {}
    fp = raw.get("fingerprint") or {}
    open_ports = raw.get("open_ports") or []
    evidence = raw.get("evidence") or []
    conf = raw.get("confidence")
    return {
        "id": o.id, "run_id": o.run_id, "source": o.source,
        "observed_at": o.observed_at.isoformat() if o.observed_at else None,
        "created_at": o.created_at.isoformat() if getattr(o, "created_at", None) else None,
        # ── identity — each its OWN field, never merged into another ──
        "ip_address": o.ip_address,
        "host_name": o.host_name,
        "device_name": o.host_name,
        "fqdn": o.fqdn,
        "mac_address": o.mac_address,
        "mac_randomized": bool(fp.get("mac_randomized")),
        "vendor": raw.get("vendor"),
        "vendor_source": raw.get("vendor_source"),
        "device_type": raw.get("device_type"),
        "os_guess": raw.get("os_guess"),
        "product": raw.get("product"),                 # OS / firmware / model hint
        "open_ports": open_ports,
        "services": _services_for(open_ports, fp),
        "confidence": conf,
        "confidence_label": _confidence_label(conf),
        "evidence": evidence,
        "discovery_sources": _discovery_sources(evidence, o.mac_address, raw.get("vendor_source")),
        "arp_only": bool(raw.get("arp_only")),
        # ── status / linkage ──
        "resolution": o.resolution,
        "resolved_asset_id": o.resolved_asset_id,
        "asset_id": o.resolved_asset_id,
        "resolution_note": o.resolution_note,
        # full evidence for the details drawer / back-compat
        "raw": o.raw,
    }


def _run_dict(r: DiscoveryRun) -> dict:
    return {
        "id": r.id, "campaign_id": r.campaign_id, "trigger": r.trigger,
        "status": r.status,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "hosts_seen": r.hosts_seen, "observations": r.observations,
        "assets_new": r.assets_new, "assets_updated": r.assets_updated,
        "error": r.error, "created_by_name": r.created_by_name,
    }


def _campaign_dict(c: DiscoveryCampaign, *, scopes=False, runs=False) -> dict:
    out = {
        "id": c.id, "name": c.name, "description": c.description,
        "method": c.method, "is_active": c.is_active,
        "schedule_seconds": c.schedule_seconds,
        "last_run_at": c.last_run_at.isoformat() if c.last_run_at else None,
        "next_run_at": c.next_run_at.isoformat() if c.next_run_at else None,
        "blackout_windows": c.blackout_windows,
        "rate_limit_hosts_per_min": c.rate_limit_hosts_per_min,
        # SNMP community strings are device credentials — never return them in
        # cleartext. Show a mask when set, null when not; editing sends the mask
        # back unchanged (handled in update_campaign).
        "snmp_communities": ("***" if c.snmp_communities else None),
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "created_by_name": c.created_by_name,
        "scope_count": len(c.scopes),
    }
    if scopes:
        out["scopes"] = [_scope_dict(s) for s in c.scopes]
    if runs:
        out["recent_runs"] = [_run_dict(r) for r in c.runs[:10]]
    return out


def _assert_name_available(db: Session, tenant_id: int, name: str,
                           *, exclude_id: Optional[int] = None) -> None:
    """Campaign names are unique per tenant. Check in the app layer so the
    operator gets a clean 409 with a useful message rather than a raw 500 from
    the DB constraint. The constraint is still the backstop against races."""
    q = db.query(DiscoveryCampaign.id).filter(
        DiscoveryCampaign.tenant_id == tenant_id,
        DiscoveryCampaign.name == name,
    )
    if exclude_id is not None:
        q = q.filter(DiscoveryCampaign.id != exclude_id)
    if db.query(q.exists()).scalar():
        raise HTTPException(409, f"A campaign named '{name}' already exists.")


def _get_campaign_or_404(db: Session, tenant_id: int, campaign_id: int) -> DiscoveryCampaign:
    c = db.query(DiscoveryCampaign).filter(
        DiscoveryCampaign.id == campaign_id,
        DiscoveryCampaign.tenant_id == tenant_id,
    ).first()
    if not c:
        raise HTTPException(404, "Campaign not found")
    return c


# ── Campaign endpoints ───────────────────────────────────────────────────────

@router.get("/campaigns")
def list_campaigns(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    tid = get_user_primary_tenant(current_user, db)
    rows = db.query(DiscoveryCampaign).filter(
        DiscoveryCampaign.tenant_id == tid,
    ).order_by(DiscoveryCampaign.id.desc()).all()
    # Scopes ride along: the Connect flow pre-fills a host login's subnet
    # restriction from the campaign that found the devices, so the operator
    # never re-types a range they already defined once.
    return {"campaigns": [_campaign_dict(c, scopes=True) for c in rows]}


@router.get("/campaigns/{campaign_id}")
def get_campaign(
    campaign_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    tid = get_user_primary_tenant(current_user, db)
    c = _get_campaign_or_404(db, tid, campaign_id)
    return _campaign_dict(c, scopes=True, runs=True)


@router.post("/campaigns", status_code=201)
def create_campaign(
    body: CampaignIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    tid = get_user_primary_tenant(current_user, db)
    if not tid:
        raise HTTPException(400, "No tenant for user")
    _validate_method(body.method)
    _assert_name_available(db, tid, body.name)
    for s in body.scopes:
        _validate_scope(s.kind, s.value)

    c = DiscoveryCampaign(
        tenant_id=tid, name=body.name, description=body.description,
        method=body.method, is_active=body.is_active,
        schedule_seconds=body.schedule_seconds,
        snmp_communities=body.snmp_communities,
        # Schedule the first automatic run one interval out — never the moment
        # of creation, so saving a campaign can't kick off a surprise network
        # scan. The operator gets an immediate baseline via the Run button.
        next_run_at=(datetime.utcnow() + timedelta(seconds=body.schedule_seconds))
        if body.schedule_seconds else None,
        created_by_id=current_user.id,
        created_by_name=(getattr(current_user, "display_name", None)
                         or getattr(current_user, "username", None)),
    )
    db.add(c)
    db.flush()
    for s in body.scopes:
        db.add(DiscoveryScope(
            tenant_id=tid, campaign_id=c.id, kind=s.kind,
            value=s.value, exclude=s.exclude, note=s.note,
        ))
    try:
        db.commit()
    except IntegrityError:
        # The unique(tenant_id, name) constraint fired — a concurrent create
        # slipped between the app-level check and here. Same clean 409.
        db.rollback()
        raise HTTPException(409, f"A campaign named '{body.name}' already exists.")
    db.refresh(c)
    return _campaign_dict(c, scopes=True)


@router.patch("/campaigns/{campaign_id}")
def update_campaign(
    campaign_id: int,
    body: CampaignPatch,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    tid = get_user_primary_tenant(current_user, db)
    c = _get_campaign_or_404(db, tid, campaign_id)
    data = body.model_dump(exclude_unset=True)
    # The SNMP community is masked to "***" in responses (a device credential);
    # when the edit form sends that mask back it means "unchanged" — never
    # overwrite the stored community with the mask.
    if data.get("snmp_communities") == "***":
        data.pop("snmp_communities", None)
    if "method" in data and data["method"] is not None:
        _validate_method(data["method"])
    if data.get("name") and data["name"] != c.name:
        _assert_name_available(db, tid, data["name"], exclude_id=c.id)
    schedule_changed = "schedule_seconds" in data and data["schedule_seconds"] != c.schedule_seconds
    for field, value in data.items():
        setattr(c, field, value)
    # Recompute the next automatic run when the cadence changes: a new interval
    # from now, or cleared when scheduling is turned off.
    if schedule_changed:
        c.next_run_at = (datetime.utcnow() + timedelta(seconds=c.schedule_seconds)) \
            if c.schedule_seconds else None
    db.commit()
    db.refresh(c)
    return _campaign_dict(c, scopes=True)


@router.delete("/campaigns/{campaign_id}", status_code=204)
def delete_campaign(
    campaign_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    tid = get_user_primary_tenant(current_user, db)
    c = _get_campaign_or_404(db, tid, campaign_id)
    db.delete(c)  # scopes + runs + jobs + observations cascade
    db.commit()
    return None


@router.delete("/runs/{run_id}", status_code=204)
def delete_run(
    run_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Delete ONE discovery run (a single scan). Its jobs + observations cascade
    (delete-orphan). Assets already adopted from it stay in inventory — deleting
    the scan record never removes an asset."""
    tid = get_user_primary_tenant(current_user, db)
    run = db.query(DiscoveryRun).filter(
        DiscoveryRun.id == run_id, DiscoveryRun.tenant_id == tid).first()
    if run is None:
        raise HTTPException(404, "run not found")
    db.delete(run)  # jobs + observation_rows cascade
    db.commit()
    return None


@router.post("/runs/{run_id}/cancel", status_code=200)
def cancel_run(
    run_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Stop a running scan ASAP. Cooperative: signals the in-process sweep to
    short-circuit its remaining probes, and marks the run 'cancelled' so the UI
    updates immediately. Still 200 (a no-op) if the run already finished."""
    tid = get_user_primary_tenant(current_user, db)
    run = db.query(DiscoveryRun).filter(
        DiscoveryRun.id == run_id, DiscoveryRun.tenant_id == tid).first()
    if run is None:
        raise HTTPException(404, "run not found")
    from .services.executor import request_cancel
    signalled = request_cancel(run_id)
    if run.status in ("running", "queued"):
        run.status = "cancelled"
        db.commit()
    return {"cancelled": True, "was_active": signalled}


# ── Scope endpoints ──────────────────────────────────────────────────────────

@router.post("/campaigns/{campaign_id}/scopes", status_code=201)
def add_scope(
    campaign_id: int,
    body: ScopeIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    tid = get_user_primary_tenant(current_user, db)
    c = _get_campaign_or_404(db, tid, campaign_id)
    _validate_scope(body.kind, body.value)
    s = DiscoveryScope(
        tenant_id=tid, campaign_id=c.id, kind=body.kind,
        value=body.value, exclude=body.exclude, note=body.note,
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return _scope_dict(s)


@router.delete("/scopes/{scope_id}", status_code=204)
def delete_scope(
    scope_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    tid = get_user_primary_tenant(current_user, db)
    s = db.query(DiscoveryScope).filter(
        DiscoveryScope.id == scope_id,
        DiscoveryScope.tenant_id == tid,
    ).first()
    if not s:
        raise HTTPException(404, "Scope not found")
    db.delete(s)
    db.commit()
    return None


# ── Run history ──────────────────────────────────────────────────────────────

@router.get("/runs")
def list_runs(
    campaign_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    tid = get_user_primary_tenant(current_user, db)
    q = db.query(DiscoveryRun).filter(DiscoveryRun.tenant_id == tid)
    if campaign_id is not None:
        q = q.filter(DiscoveryRun.campaign_id == campaign_id)
    rows = q.order_by(DiscoveryRun.id.desc()).limit(limit).all()
    # `assets_new` is now permanently 0 — a sweep no longer creates assets — so
    # reporting it as "New" would be a column that can never move. What the
    # operator actually needs to know is how many of the devices this run found
    # are still waiting for a login, and how many were promoted into inventory.
    from sqlalchemy import func as _func
    run_ids = [r.id for r in rows]
    by_state: Dict[int, Dict[str, int]] = {}
    if run_ids:
        for rid, res, cnt in db.query(
            DiscoveryObservation.run_id, DiscoveryObservation.resolution,
            _func.count(DiscoveryObservation.id),
        ).filter(
            DiscoveryObservation.tenant_id == tid,
            DiscoveryObservation.run_id.in_(run_ids),
        ).group_by(DiscoveryObservation.run_id, DiscoveryObservation.resolution).all():
            by_state.setdefault(rid, {})[res] = cnt
    from .services.executor import live_progress as _live_progress, _LIVE_PROGRESS as _LP
    out = []
    for r in rows:
        d = _run_dict(r)
        st = by_state.get(r.id, {})
        d["awaiting_login"] = st.get("unclaimed", 0)
        d["in_inventory"] = st.get("created", 0)
        d["matched_existing"] = st.get("merged", 0)
        d["needs_review"] = st.get("review", 0)
        d["dismissed"] = st.get("ignored", 0)
        # LIVE sweep progress while running — "N found · M/total scanned" — so the
        # campaign card moves instead of sitting at 0. Drop the stale in-process
        # entry once the run is no longer running.
        _status = getattr(r.status, "value", r.status)
        if _status == "running":
            lp = _live_progress(r.id)
            if lp:
                d["live_found"] = lp.get("found", 0)
                d["live_scanned"] = lp.get("scanned", 0)
                d["live_total"] = lp.get("total", 0)
        else:
            _LP.pop(r.id, None)
        out.append(d)
    return {"runs": out}


@router.post("/campaigns/{campaign_id}/run", status_code=202)
def trigger_run(
    campaign_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Start a campaign's network sweep and return the run immediately (202).

    A real sweep of a /20 can take minutes — far too long to hold an HTTP
    request open (the browser and the Next.js proxy both time out, and the
    client sees a 5xx while the scan actually succeeds). So this follows the
    same production pattern the CIS scan-all endpoint uses: fast synchronous
    preflight, then execute on a background daemon thread with its own
    tenant-bound session, and return a queued run the client polls via
    GET /discovery/runs?campaign_id=. A per-campaign lock rejects a second
    concurrent run with 409.

    Only network scopes (cidr / ip_range) run today. A campaign whose only
    ranges are AD OUs is rejected with a clear message until credential storage
    lands — better than a run that silently finds nothing.
    """
    from .services.executor import create_run, execute_run

    tid = get_user_primary_tenant(current_user, db)
    campaign = _get_campaign_or_404(db, tid, campaign_id)

    # ── Fast preflight (before we commit a run or take the lock) ──
    include = [s for s in campaign.scopes if not s.exclude]
    if not include:
        raise HTTPException(400, "Campaign has no ranges to scan. Add a scope first.")
    if all(s.kind == "ad_ou" for s in include):
        raise HTTPException(
            400,
            "This campaign only has Active Directory OUs, and AD enumeration "
            "needs stored credentials, which aren't built yet. Add a CIDR or IP "
            "range scope to run network discovery now.",
        )

    if not _acquire_run_lock(tid, campaign_id):
        started = _ACTIVE_RUNS.get((tid, campaign_id), "earlier")
        raise HTTPException(
            409, f"A run for this campaign is already in progress (started {started}).",
        )

    # Cross-process guard: the in-process lock only covers this worker. Under a
    # multi-worker deployment a second worker could still start a duplicate run,
    # so also reject if the campaign already has a run the DB shows in flight.
    inflight = db.query(DiscoveryRun.id).filter(
        DiscoveryRun.campaign_id == campaign_id,
        DiscoveryRun.status.in_(("queued", "running")),
    ).first()
    if inflight:
        _release_run_lock(tid, campaign_id)
        raise HTTPException(
            409, f"A run for this campaign is already in progress (run #{inflight[0]}).",
        )

    # Create the run row up front so the client has an id to poll, then hand
    # off to the worker thread. Capture the engine + ids before the request
    # session closes (the thread must not touch this session).
    try:
        run = create_run(db, campaign, trigger="manual", user=current_user)
    except Exception:
        _release_run_lock(tid, campaign_id)
        raise

    tenant_engine = db.get_bind()
    run_id = run.id

    def _execute_in_background() -> None:
        Sess = sessionmaker(bind=tenant_engine, expire_on_commit=False)
        worker_db = Sess()
        try:
            execute_run(worker_db, run_id)
        except Exception:
            logger.exception("discovery run %s failed in worker", run_id)
            # execute_run transitions status itself for job-level errors; a
            # catastrophic failure before that must still leave a terminal
            # status rather than a run stuck 'running'.
            try:
                stuck = worker_db.get(DiscoveryRun, run_id)
                if stuck and stuck.status in ("queued", "running"):
                    stuck.status = "failed"
                    stuck.error = "Run worker crashed; see server logs."
                    stuck.finished_at = datetime.utcnow()
                    worker_db.commit()
            except Exception:
                logger.exception("discovery run %s: could not mark failed", run_id)
        finally:
            worker_db.close()
            _release_run_lock(tid, campaign_id)

    threading.Thread(
        target=_execute_in_background, daemon=True,
        name=f"discovery-run-{tid}-{campaign_id}-{run_id}",
    ).start()

    return _run_dict(run)


# ── Inbox: observations awaiting a decision ──────────────────────────────────

class ResolveIn(BaseModel):
    # adopt = create a new asset · merge = fold into an existing one · ignore = dismiss
    action: str = Field(pattern="^(adopt|merge|ignore)$")
    target_asset_id: Optional[int] = None  # required for merge


@router.get("/easm-scorecard")
def easm_scorecard(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Attack-surface health scorecard — the tenant's external (outside-in) assets
    graded by the EASM probe, aggregated for a fleet dashboard plus a per-asset
    list ranked worst-first. Each asset also carries its own health on its detail
    page; this is the inventory-wide view of those scores."""
    from grc.modules.asset_discovery.services.external_probe import _grade, fresh_tls
    tid = get_user_primary_tenant(current_user, db)
    assets = db.query(ITAsset).filter(
        ITAsset.tenant_id == tid,
        ITAsset.internet_facing.is_(True),
        # INVENTORY ONLY: transient AI-pentest ad-hoc targets are not inventory.
        func.coalesce(ITAsset.status, "") != "adhoc",
        func.coalesce(ITAsset.last_seen_source, "") != "pentest-adhoc",
    ).all()
    grade_counts: Dict[str, int] = {g: 0 for g in ("A", "B", "C", "D", "F")}
    scored: List[dict] = []
    graded = ungraded = 0
    total_score = 0
    for a in assets:
        ep = fresh_tls((a.platform_properties or {}).get("external_probe") or {})
        h = ep.get("health") or {}
        grade, score = h.get("grade"), h.get("score")
        if grade is None or score is None:
            ungraded += 1
            continue
        grade_counts[grade] = grade_counts.get(grade, 0) + 1
        graded += 1
        total_score += score
        comps = h.get("components") or {}
        weak = sorted(k for k, c in comps.items()
                      if isinstance(c, dict) and (c.get("score") or 0) < 0.5)
        scored.append({
            "asset_id": a.id, "name": a.name, "fqdn": a.fqdn or a.host_name,
            "grade": grade, "score": score, "live": ep.get("live"),
            "response_time_ms": ep.get("response_time_ms"),
            "https": bool(ep.get("https_available") or ep.get("scheme") == "https"),
            "tls_expired": ep.get("tls_expired"),
            "tls_days_to_expiry": ep.get("tls_days_to_expiry"),
            "security_headers": len(ep.get("security_headers") or {}),
            "server": ep.get("server"), "weak": weak,
            "probed_at": ep.get("probed_at"),
        })
    scored.sort(key=lambda x: x["score"])  # worst health first
    avg = round(total_score / graded) if graded else None
    return {
        "summary": {
            "graded": graded, "ungraded": ungraded, "total": graded + ungraded,
            "avg_score": avg,
            "avg_grade": _grade(avg) if avg is not None else None,
            "grade_counts": grade_counts,
        },
        "assets": scored,
    }


@router.get("/inbox")
def discovery_inbox(
    status_filter: str = Query(default="open", pattern="^(open|review|pending|all)$"),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Observations that need a human eye. 'open' (default) = anything not yet
    turned into a decision: pending (auto-resolver hasn't run or failed),
    review (ambiguous match), and unclaimed (found on the network, no login
    applied yet). Merged/created/ignored rows are settled and don't show here.

    'unclaimed' MUST be included: since discovery stopped auto-creating assets
    it is the state most devices sit in, and leaving it out of every filter is
    what made this tab come back empty."""
    tid = get_user_primary_tenant(current_user, db)
    q = db.query(DiscoveryObservation).filter(DiscoveryObservation.tenant_id == tid)
    if status_filter == "open":
        q = q.filter(DiscoveryObservation.resolution.in_(("pending", "review", "unclaimed")))
    elif status_filter in ("review", "pending"):
        q = q.filter(DiscoveryObservation.resolution == status_filter)
    rows = q.order_by(DiscoveryObservation.id.desc()).limit(limit).all()
    return {"observations": [_obs_dict(o) for o in rows]}


@router.get("/runs/{run_id}/observations")
def list_run_observations(
    run_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Every device a specific run found — IP, hostname, open ports, and where
    each one landed (new asset / merged / left for review)."""
    from grc.models import ITAsset
    tid = get_user_primary_tenant(current_user, db)
    rows = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.tenant_id == tid,
        DiscoveryObservation.run_id == run_id,
    ).order_by(DiscoveryObservation.ip_address).all()
    out = []
    for o in rows:
        d = _obs_dict(o)
        if o.resolved_asset_id:
            a = db.get(ITAsset, o.resolved_asset_id)
            if a:
                d["asset_name"] = a.name
                d["asset_os_family"] = getattr(a, "os_family", None)
                d["asset_type"] = getattr(a, "asset_type", None)
        out.append(d)
    return {"observations": out}


_LINUX_FAMS = ("linux", "ubuntu", "debian", "rhel", "centos", "rocky", "almalinux",
               "oraclelinux", "amazonlinux", "sles", "suse")


@router.get("/topology")
def network_topology(
    run_id: Optional[int] = Query(
        default=None, description="Scope the map to one discovery run; omit for the current state across all runs."),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Nodes + edges for the network map.

    Nodes are the DISCOVERED DEVICES (deduped observations) — the same set the
    Overview radar / Connect / Review queues show — so every device a sweep found
    appears here, not just the ones promoted to inventory. Edges are computed on
    read: the SNMP-measured switch tree (LLDP/CDP/FDB) where a device answered, and
    the inferred /24 gateway star everywhere else. `measured` flags them apart so
    the UI draws solid vs dashed. Read-only.
    """
    from .services.network_topology import build_topology_view

    tid = get_user_primary_tenant(current_user, db)
    view = build_topology_view(db, tid, run_id)
    nodes = [{
        "id": n["id"],
        "label": n["name"],
        "ip": n["ip"],
        "type": n["type"],
        "subnet": n["subnet"],
        "in_inventory": n["in_inventory"],
    } for n in view["nodes"]]
    edges = [{"source": e["source"], "target": e["target"], "measured": e["measured"]}
             for e in view["edges"]]
    return {"nodes": nodes, "edges": edges}


@router.get("/discovered-devices")
def list_discovered_devices(
    run_id: Optional[int] = Query(
        default=None,
        description="Filter the queue to devices seen in this discovery run. "
                    "Omit for the full backlog (every unclaimed device across all runs)."),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """The devices discovery found — read from OBSERVATIONS, not from inventory.

    A swept device is evidence, not an asset. It lives here as an unclaimed
    observation until a credential authenticates to it; only then is an ITAsset
    created (see promote_observation). Rows already promoted are still listed,
    now carrying their asset_id, so the operator sees the whole pipeline in one
    table: found → connected → in inventory.
    """
    tid = get_user_primary_tenant(current_user, db)
    # Newest observation per device across ALL runs (the backlog). A re-scan
    # writes a fresh row for the same host; we keep the newest so the queue is
    # "every device still unclaimed", not scan history. run_id (optional) scopes
    # the queue to one run without losing the union default.
    q = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.tenant_id == tid,
        # Everything the scan found EXCEPT operator-dismissed rows — so the count
        # matches Scan history and already-in-inventory / needs-review devices
        # stay VISIBLE (clearly tagged) instead of silently dropping out.
        DiscoveryObservation.resolution.in_(
            ("unclaimed", "created", "pending", "review", "merged")),
    )
    if run_id is not None:
        q = q.filter(DiscoveryObservation.run_id == run_id)
    obs_rows = q.order_by(DiscoveryObservation.id.desc()).all()
    # Dedup a host's observations to one row, MAC-first — the strongest stable
    # identity the rest of the pipeline already trusts (resolver tier 3, the
    # known_ips linker). Keying on hostname/IP alone made one machine show twice
    # when a scan missed its name or its IP drifted, and collapsed two distinct
    # hosts that shared a hostname. Fall back to hostname, then IP, then obs id.
    from .services.dhcp_enrich import normalize_mac as _norm_mac
    from .services.deep_collect import login_methods_for_observation as _lm0

    def _ip_shaped(sv: Optional[str]) -> bool:
        try:
            ipaddress.ip_address((sv or "").strip()); return True
        except ValueError:
            return False

    def _ports_of(o: DiscoveryObservation) -> set:
        raw = o.raw if isinstance(o.raw, dict) else {}
        out = set()
        for pp in (raw.get("open_ports") or []):
            try: out.add(int(pp))
            except (TypeError, ValueError): pass
        return out

    # Collapse a machine's observations to ONE row. Key on a REAL hostname first,
    # so a laptop's several NICs (Wi-Fi + Ethernet = 2 MACs, same Windows name)
    # become a single device instead of duplicating; else MAC, else IP. The
    # representative is the most-connectable NIC, and the row carries the UNION of
    # every NIC's open ports — so "reachable on ANY interface" shows as reachable.
    groups: Dict[str, List[DiscoveryObservation]] = {}
    for o in obs_rows:
        rn = (o.host_name or "").strip().lower()
        key = ("name:" + rn) if (rn and not _ip_shaped(rn)) else               (_norm_mac(o.mac_address) or (o.ip_address or f"obs-{o.id}"))
        groups.setdefault(key, []).append(o)

    merged_ports: Dict[int, list] = {}
    other_ips_map: Dict[int, list] = {}
    other_macs_map: Dict[int, list] = {}
    observations: List[DiscoveryObservation] = []
    for grp in groups.values():
        # Only the machine's MOST RECENT sighting decides current open ports, so
        # an old run can't resurrect a port that is now closed. Older sightings
        # still collapse into the same row (no duplicate), they just don't add ports.
        latest_run = max((x.run_id or 0) for x in grp)
        cur = [x for x in grp if (x.run_id or 0) == latest_run] or grp
        rep = max(cur, key=lambda x: (len(_lm0(x)), len(_ports_of(x)), x.id))
        union: set = set()
        ips: list = []
        macs: list = []
        for x in cur:
            union |= _ports_of(x)
            if x.ip_address and x.ip_address not in ips:
                ips.append(x.ip_address)
            m = _norm_mac(x.mac_address)
            if m and m not in macs:
                macs.append(m)
        merged_ports[rep.id] = sorted(union)
        other_ips_map[rep.id] = [i for i in ips if i != rep.ip_address]
        other_macs_map[rep.id] = macs
        observations.append(rep)
    observations = sorted(observations, key=lambda o: (o.ip_address or ""))

    # The latest run id, so the UI can flag devices NOT seen in it as stale
    # (last seen in an older scan — machine may have been powered off).
    latest_run_id = db.query(DiscoveryRun.id).filter(
        DiscoveryRun.tenant_id == tid,
    ).order_by(DiscoveryRun.id.desc()).limit(1).scalar()
    creds = db.query(CredentialProfile).filter(
        CredentialProfile.tenant_id == tid,
        CredentialProfile.is_active.is_(True),
        CredentialProfile.kind.in_(("winrm", "ssh")),
    ).all()
    # Hosts that currently hold an ACTIVE agentless connection — the state the
    # operator thinks of as "connected", and the only state Disconnect applies
    # to. Keyed by console_url, which deep_collect sets to host_name or IP.
    connected_hosts = {
        row[0] for row in db.query(IntegrationConnection.console_url).filter(
            IntegrationConnection.tenant_id == tid,
            IntegrationConnection.is_active.is_(True),
            IntegrationConnection.integration_type.in_(
                ("windows_winrm", "linux_ssh", "netdev_ssh")),
        ).all() if row[0]
    }

    def _covered(ip: Optional[str], transport: Optional[str] = None) -> bool:
        # A saved login "covers" a host only if its KIND matches the host's login
        # transport — a WinRM login does not cover a Linux/SSH host and vice
        # versa. When the transport is unknown (unclassified device), any kind
        # may apply, so we don't filter by kind (advisory badge, never blocks).
        if not ip:
            return False
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        want_kind = {"windows": "winrm", "linux": "ssh"}.get(transport or "")
        for c in creds:
            if want_kind and c.kind != want_kind:
                continue
            cidrs = c.applies_to_cidrs or []
            if not cidrs:
                return True
            for cd in cidrs:
                try:
                    if addr in ipaddress.ip_network(cd, strict=False):
                        return True
                except ValueError:
                    continue
        return False

    from grc.modules.asset_discovery.services.deep_collect import (
        transport_for_observation, agentless_port_state,
        service_suggestions_for as _svc_suggest,
        login_methods_for_observation, login_methods_from, agent_managed, active_agent_asset_ids,
    )
    _agent_ids = active_agent_asset_ids(db, tid)

    # ── Recognise already-inventoried machines the moment they are re-discovered ──
    # A PC's IP and even its shown name change between sweeps; what does not
    # change is the identity the credentialed connect stored on the asset:
    # primary_mac (and serial / known_ips). Match every not-yet-promoted row
    # against those, unchangeable-first (MAC → any known IP → hostname), so the
    # queue tags the SAME machine "In inventory" instead of offering it as a new
    # device to adopt. Read-only annotation — a GET never writes.
    _assets_all = db.query(ITAsset).filter(ITAsset.tenant_id == tid).all()
    _by_mac: Dict[str, ITAsset] = {}
    _by_ip: Dict[str, ITAsset] = {}
    _by_name: Dict[str, ITAsset] = {}
    def _looks_ip(sv: Optional[str]) -> bool:
        try:
            ipaddress.ip_address((sv or "").strip()); return True
        except ValueError:
            return False
    for _a in _assets_all:
        _m = _norm_mac(getattr(_a, "primary_mac", None))
        if _m:
            _by_mac.setdefault(_m, _a)
        for _ipx in ([_a.ip_address] if _a.ip_address else []) + list(getattr(_a, "known_ips", None) or []):
            _by_ip.setdefault(_ipx, _a)
        for _nm in (_a.host_name, _a.name):
            if _nm and not _looks_ip(_nm):
                _by_name.setdefault(_nm.strip().lower(), _a)

    def _match_known_asset(o: DiscoveryObservation) -> Tuple[Optional[ITAsset], Optional[str]]:
        obs_mac = _norm_mac(o.mac_address)
        cand = _by_mac.get(obs_mac) if obs_mac else None
        if cand is not None:
            return cand, "mac"
        def _conflicts(a: ITAsset) -> bool:
            # A DIFFERENT device holding a recycled IP/name must never be tagged
            # as the asset: when both sides know their MAC and they disagree,
            # the weaker tiers are lies (the .182-became-a-phone case).
            am = _norm_mac(getattr(a, "primary_mac", None))
            return bool(obs_mac and am and am != obs_mac)
        cand = _by_ip.get(o.ip_address) if o.ip_address else None
        if cand is not None and not _conflicts(cand):
            return cand, "ip"
        # A real, resolved hostname is a strong same-machine signal EVEN when the
        # MAC differs: a laptop's Wi-Fi and Ethernet NICs have different MACs but
        # the same Windows name, so a MAC-conflict guard here would split one
        # multi-NIC PC into two rows — the exact duplication the owner hit with
        # DESKTOP-EQ55Q8H (.54 Wi-Fi + .146 Ethernet). A recycled IP can't reach
        # this tier: IP-only rows carry no hostname, and placeholder IP-shaped
        # names are excluded from _by_name when it is built.
        nm = (o.host_name or "").strip().lower()
        cand = _by_name.get(nm) if nm else None
        if cand is not None:
            return cand, "hostname"
        return None, None

    out = []
    for o in observations:
        asset = db.get(ITAsset, o.resolved_asset_id) if o.resolved_asset_id else None
        identity_match = None
        if asset is None:
            asset, identity_match = _match_known_asset(o)
        transport = transport_for_observation(o)
        if transport is None and asset is not None:
            fam = (asset.os_family or "").lower()
            transport = "windows" if fam.startswith("windows") else ("linux" if fam.startswith(_LINUX_FAMS) else None)
        # `transport` is only a TYPE guess (445/22 → "looks like Windows/Linux").
        # Connectability is a separate, stronger claim: is the actual login port
        # — WinRM 5985/6, or SSH 22 — confirmed listening? A Windows box with SMB
        # (445) open but WinRM off is "identified, not connectable", NOT a device
        # a host login can reach. login_state: open | closed | unknown | none.
        login_state = agentless_port_state(o, transport) if transport else "none"
        raw = o.raw if isinstance(o.raw, dict) else {}
        # What the device itself says it accepts — decided by the sweep, not by
        # the operator picking a method first. WinRM/SSH/WMI/SNMP are all real
        # ways in, so any one of them makes the device connectable. Judge on the
        # UNION of every NIC of this machine (multi-NIC merge above), so a laptop
        # reachable on its Wi-Fi shows reachable even if the row's representative
        # NIC is the blocked Ethernet one.
        eff_ports = merged_ports.get(o.id)
        if eff_ports is None:
            eff_ports = sorted(_ports_of(o))
        login_methods = login_methods_from(eff_ports, raw.get("evidence"))
        connectable = bool(login_methods)
        host = o.host_name or o.ip_address
        out.append({
            "observation_id": o.id,
            # Present only once the device has been promoted into inventory.
            "asset_id": asset.id if asset else None,
            "in_inventory": bool(asset),
            # In inventory WITH a working login (credentialed). An adopted-but-uncredentialed
            # sweep host is in_inventory yet not managed — it still waits for a password.
            "managed": bool(asset and (getattr(asset, "discovery_state", None) or "") == "managed"),
            # its CAIVA agent keeps it current: agentless never logs in to it
            "agent_managed": bool(asset and agent_managed(asset, _agent_ids)),
            # Defensive: if the asset a device was merged/created into has since
            # been deleted, the row is orphaned — report it as 'unclaimed' so it
            # counts as "needs login", never a ghost "in inventory".
            "resolution": ("unclaimed" if (o.resolution in ("merged", "created") and asset is None) else o.resolution),
            "device_type": raw.get("device_type"),
            "os_guess": raw.get("os_guess"),
            "vendor": raw.get("vendor"),
            "name": o.host_name or o.fqdn or o.ip_address,
            "host_name": o.host_name,
            "ip_address": o.ip_address,
            # The unchangeable identifier — shown as its own column and used above
            # to recognise an already-inventoried machine after its IP/name changes.
            "mac_address": o.mac_address,
            "os_family": asset.os_family if asset else None,
            "transport": transport,
            # login_state = state of the port a host login would actually dial
            # (WinRM/SSH), NOT merely that the box looks like Windows/Linux.
            "login_state": login_state,
            "connectable": connectable,
            # Best-first list, e.g. ["winrm"] or ["wmi","snmp"] — the UI shows
            # WHICH door is open instead of a bare "not confirmed".
            "login_methods": login_methods,
            # Set when an unpromoted row was recognised as an EXISTING asset by
            # stored identity ("mac" | "ip" | "hostname") — the anti-duplicate tag.
            "identity_match": identity_match,
            # Other interfaces of this SAME machine folded into this one row
            # (multi-NIC): the extra IPs/MACs, shown so nothing looks hidden.
            "other_ips": other_ips_map.get(o.id) or [],
            "other_macs": [m for m in (other_macs_map.get(o.id) or []) if m != _norm_mac(o.mac_address)],
            # Discovery→kind bridge: typed connects that make sense from the open
            # ports (e.g. 5432 → connect as PostgreSQL with a postgres credential).
            "service_suggestions": _svc_suggest(raw.get("open_ports")),
            "open_ports": eff_ports,
            # Where discovery saw this device (ARP/fingerprint protocols for LAN
            # scans, EASM intel sources for external ones) — same helper the
            # observation serializer uses, so "found via Shodan" shows here too.
            "discovery_sources": _discovery_sources(raw.get("evidence"), o.mac_address, raw.get("vendor_source")),
            # In inventory with a real collected profile behind it.
            "profiled": bool(asset and asset.os_family),
            "has_credential": _covered(o.ip_address, transport),
            # "connected" requires BOTH a live connection AND an actual asset.
            # A connection that outlived its deleted asset must not read as
            # "In inventory" — that stranded the row with a Disconnect button
            # pointing at a gone asset id.
            "connected": bool(asset and host and host in connected_hosts),
            # Which run last saw this device, and whether that was the latest
            # run. `stale=True` means it was NOT in the most recent scan — the
            # machine may have been powered off — so the UI can dim it.
            "last_seen_run_id": o.run_id,
            "last_seen_at": o.observed_at.isoformat() if o.observed_at else None,
            "stale": bool(latest_run_id and o.run_id != latest_run_id and not asset),
            # The outcome of the last attempt, as a code the UI can style plus
            # the operator-facing reason. Three distinct answers, because each
            # implies a different fix: rejected → the credential is wrong;
            # no_login → you never saved one for this kind; unknown_type → the
            # sweep can't classify the device.
            "attempt": _attempt_status(o),
        })
    # Run list for the queue's filter dropdown — mirrors Scan history EXACTLY:
    # every run (newest first), its hosts_seen count, and the true latest flag.
    # (Previously this counted only still-unclaimed observations per run, so its
    # numbers and "latest" disagreed with Scan history — e.g. 107 vs 108 when one
    # device sat in review, and a fully-resolved latest run dropped off entirely.)
    run_meta_rows = db.query(DiscoveryRun).filter(
        DiscoveryRun.tenant_id == tid,
    ).order_by(DiscoveryRun.id.desc()).limit(50).all()
    runs = [{
        "run_id": r.id,
        "device_count": r.hosts_seen or 0,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        "is_latest": r.id == latest_run_id,
    } for r in run_meta_rows]
    return {"devices": out, "runs": runs, "latest_run_id": latest_run_id,
            "filtered_run_id": run_id}


class DeviceConnectBody(BaseModel):
    # username/password are optional ONLY when reusing a saved login via
    # credential_id (the sibling case — Window B/C reuse Window A's domain login
    # without re-typing). For a first-time connect they're required.
    username: Optional[LoginText] = None
    password: Optional[Password] = None
    domain: Optional[LoginText] = None
    transport: Optional[str] = None
    credential_id: Optional[int] = None  # reuse a saved host login instead


def _resolve_host_profile(db, tid, body, *, name, kind, ip, current_user):
    """Return the CredentialProfile to connect a host with: the saved one when
    `credential_id` is given (reuse — no re-entry), otherwise a new one built
    from the entered username/password. Shared by connect + reconnect."""
    if getattr(body, "credential_id", None):
        prof = db.query(CredentialProfile).filter(
            CredentialProfile.id == body.credential_id,
            CredentialProfile.tenant_id == tid,
            CredentialProfile.is_active.is_(True),
        ).first()
        if not prof:
            raise HTTPException(404, "Saved login not found.")
        return prof
    if not body.username or not body.password:
        raise HTTPException(400, "Provide a username + password, or a credential_id to reuse a saved login.")
    cidr = f"{ip}/32"
    # Upsert by (tenant, name): reuse/refresh an existing same-named profile
    # rather than blind-insert. The unique (tenant_id, name) constraint otherwise
    # 500s the operator's retry after a mistyped password, and a corrected
    # password on retry must actually take effect.
    prof = db.query(CredentialProfile).filter(
        CredentialProfile.tenant_id == tid, CredentialProfile.name == name,
    ).first()
    if prof:
        prof.kind = kind
        prof.username = body.username
        prof.secret_kind = "password"
        prof.secret_encrypted = encrypt_secret(body.password)
        prof.domain = (body.domain or None)
        prof.is_active = True
        if cidr not in (prof.applies_to_cidrs or []):
            prof.applies_to_cidrs = (prof.applies_to_cidrs or []) + [cidr]
    else:
        prof = CredentialProfile(
            tenant_id=tid, name=name, kind=kind, username=body.username,
            secret_kind="password", secret_encrypted=encrypt_secret(body.password),
            domain=(body.domain or None), applies_to_cidrs=[cidr],
            priority=100, is_active=True,
            created_by_id=getattr(current_user, "id", None),
            created_by_name=getattr(current_user, "username", None),
        )
        db.add(prof)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        prof = db.query(CredentialProfile).filter(
            CredentialProfile.tenant_id == tid, CredentialProfile.name == name,
        ).first()
        if prof is None:
            raise
    db.refresh(prof)
    return prof


@router.post("/devices/{observation_id}/connect")
def connect_discovered_device(
    observation_id: int,
    body: DeviceConnectBody,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Give ONE discovered device a login, and promote it if the login works.

    The device is an observation, not an asset, until this succeeds. On success
    it is deep-collected and enters IT Asset Inventory fully populated; on
    failure nothing is created and the reason is recorded against the
    observation so the queue can show it.
    """
    tid = get_user_primary_tenant(current_user, db)
    obs = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.id == observation_id,
        DiscoveryObservation.tenant_id == tid,
    ).first()
    if not obs:
        raise HTTPException(404, "Device not found")
    if not _awaiting_login(db, obs):
        raise HTTPException(400, "This device is already in inventory — disconnect it first to change its login.")
    ip = obs.ip_address
    if not ip:
        raise HTTPException(400, "Device has no IP address to connect to")

    from grc.modules.asset_discovery.services.deep_collect import (
        promote_observation, transport_for_observation,
    )
    transport = (body.transport or "").lower()
    if transport not in ("windows", "linux", "wmi"):
        transport = transport_for_observation(obs) or "windows"
    # WMI is an alternate Windows transport (DCOM) — it reuses a Windows login.
    kind = "winrm" if transport in ("windows", "wmi") else "ssh"
    prof = _resolve_host_profile(
        db, tid, body, name=f"{obs.host_name or ip} - {kind}", kind=kind, ip=ip,
        current_user=current_user,
    )

    result: Dict[str, Any] = {"credential_id": prof.id, "collected": False}
    try:
        asset = promote_observation(db, obs, prof, transport)
        db.commit()
        from grc.services.agentless_first_scans import fire_first_scans_for
        fire_first_scans_for(db, asset.id, "discovery_connect")   # first CIS + vuln scan, as an agent's enrolment
        result.update({"collected": True, "asset_id": asset.id,
                       "os_family": asset.os_family})
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        reason = _connect_error(prof, ip, exc)
        # Record WHY, on the row the operator is looking at.
        obs2 = db.get(DiscoveryObservation, observation_id)
        if obs2 is not None:
            obs2.resolution_note = reason if reason.startswith("Login failed") else f"login failed: {reason}"
            db.commit()
        result["error"] = reason
    return result


@router.get("/devices/{observation_id}/explain")
def explain_discovered_device(
    observation_id: int,
    ai: bool = Query(True, description="Reword with the AI layer; false = deterministic text only"),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Plain-language 'why is this device in this state, and what do I do'.

    The diagnosis + fix are computed deterministically from this device's real
    sweep signals (transport / login-port state / open ports / last connect
    attempt), so the advice is always correct; the AI layer only rewords it and
    is skipped gracefully when no key is configured.
    """
    tid = get_user_primary_tenant(current_user, db)
    obs = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.id == observation_id,
        DiscoveryObservation.tenant_id == tid,
    ).first()
    if not obs:
        raise HTTPException(404, "Device not found")
    from grc.modules.asset_discovery.services import explainer
    signals = explainer.signals_from_observation(db, obs, tid)
    return explainer.explain(signals, use_ai=ai)


@router.get("/explain-nameless")
def explain_nameless_devices(
    count: int = Query(0, ge=0, description="How many nameless devices the queue is showing"),
    ai: bool = Query(True),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Why N discovered devices have no name, and the two ways to fix it."""
    get_user_primary_tenant(current_user, db)  # auth/tenant guard
    from grc.modules.asset_discovery.services import explainer
    return explainer.explain_nameless(count, sources=[], use_ai=ai)


class ServiceConnectBody(BaseModel):
    kind: str                      # postgres | mysql | mssql | oracle | k8s | ldap | cisco
    username: Optional[LoginText] = None # k8s uses token-only (password field)
    password: Optional[Password] = None  # optional when credential_id reuses a saved login
    port: Optional[int] = None
    database: Optional[str] = None # DB kinds: initial database (defaults per engine)
    credential_id: Optional[int] = None  # reuse a saved typed credential instead


@router.post("/devices/{observation_id}/connect-service")
def connect_discovered_service(
    observation_id: int,
    body: ServiceConnectBody,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Discovery→kind bridge: connect a discovered device AS the service the
    sweep detected on it (PostgreSQL on 5432, LDAP on 389/636, …) using that
    kind's OWN credential, and promote it to a TYPED asset carrying the kind's
    deep inventory. Live port check first, so an unreachable service fails fast."""
    from grc.modules.asset_discovery.services.deep_collect import (
        promote_observation_typed, typed_credentials_dict, live_port_open, _sync_ai_findings,
        SERVICE_SUGGESTIONS,
    )
    tid = get_user_primary_tenant(current_user, db)
    obs = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.id == observation_id,
        DiscoveryObservation.tenant_id == tid,
    ).first()
    if not obs:
        raise HTTPException(404, "Device not found")
    if not _awaiting_login(db, obs):
        raise HTTPException(400, "This device is already in inventory.")
    ip = obs.ip_address
    if not ip:
        raise HTTPException(400, "Device has no IP address to connect to")
    kind = (body.kind or "").lower()
    itype = _TYPED_ITYPE.get(kind)
    if itype is None:
        raise HTTPException(400, f"Unsupported kind '{kind}'. One of: {', '.join(_TYPED_ITYPE)}")
    default_port = next((dp for _p, k, _i, _l, dp in SERVICE_SUGGESTIONS if k == kind), None)
    port = int(body.port or default_port or (161 if kind == "snmp" else 0))
    # SNMP is UDP — a TCP reachability precheck would wrongly reject it, so skip
    # it and let the SNMP collector itself determine reachability over UDP/161.
    if port and kind != "snmp" and not live_port_open(ip, [port]):
        reason = f"{kind} port {port} is not reachable on {ip} right now."
        obs.resolution_note = reason; db.commit()
        return {"collected": False, "error": reason}
    # Reuse a saved typed login (credential_id) — decrypt its secret and connect
    # with it, no re-entry — or create a new profile from the entered password.
    if body.credential_id:
        prof = db.query(CredentialProfile).filter(
            CredentialProfile.id == body.credential_id,
            CredentialProfile.tenant_id == tid,
            CredentialProfile.is_active.is_(True),
        ).first()
        if not prof:
            raise HTTPException(404, "Saved login not found.")
        username = prof.username or (body.username or "")
        # AD/LDAP: a saved login keeps its domain separately; a bare sAMAccountName
        # (no @, \ or DN) cannot bind, so bind as user@domain.
        if kind == "ldap" and prof.domain and not any(c in username for c in ("@", "\\", "=")):
            username = f"{username}@{prof.domain}"
        pw = decrypt_secret(prof.secret_encrypted) or ""
        db_name = body.database or (prof.extra_json or {}).get(f"{kind}_database")
        creds = typed_credentials_dict(kind, ip, port, username, pw, db_name)
    else:
        if not body.password:
            raise HTTPException(400, "Provide a password, or a credential_id to reuse a saved login.")
        username = body.username or ""
        creds = typed_credentials_dict(kind, ip, port, username, body.password, body.database)
        # Upsert by (tenant, name) — same reasoning as _resolve_host_profile:
        # a blind insert 500s the retry after a wrong password.
        prof_name = f"{obs.host_name or ip} - {kind}"
        cidr = f"{ip}/32"
        prof = db.query(CredentialProfile).filter(
            CredentialProfile.tenant_id == tid, CredentialProfile.name == prof_name,
        ).first()
        if prof:
            prof.kind = kind
            prof.username = username
            prof.secret_kind = "password"
            prof.secret_encrypted = encrypt_secret(body.password)
            prof.port = port or None
            prof.is_active = True
            if cidr not in (prof.applies_to_cidrs or []):
                prof.applies_to_cidrs = (prof.applies_to_cidrs or []) + [cidr]
        else:
            prof = CredentialProfile(
                tenant_id=tid, name=prof_name, kind=kind,
                username=username, secret_kind="password",
                secret_encrypted=encrypt_secret(body.password),
                port=port or None, applies_to_cidrs=[cidr],
                priority=100, is_active=True,
                created_by_id=getattr(current_user, "id", None),
                created_by_name=getattr(current_user, "username", None),
            )
            db.add(prof)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            prof = db.query(CredentialProfile).filter(
                CredentialProfile.tenant_id == tid, CredentialProfile.name == prof_name,
            ).first()
            if prof is None:
                raise
        db.refresh(prof)
    result: Dict[str, Any] = {"collected": False, "kind": kind, "credential_id": prof.id}
    try:
        asset = promote_observation_typed(db, obs, kind, itype, creds, credential_profile_id=prof.id)
        db.commit()
        _sync_ai_findings(db, asset)   # AI findings after the commit (cloud AI items; no-op without them)
        from grc.services.agentless_first_scans import fire_first_scans_for
        fire_first_scans_for(db, asset.id, "discovery_connect_typed")
        result.update({"collected": True, "asset_id": asset.id, "platform_kind": asset.platform_kind})
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        reason = str(exc)[:300]
        obs2 = db.get(DiscoveryObservation, observation_id)
        if obs2 is not None:
            obs2.resolution_note = f"{kind} connect failed: {reason}"; db.commit()
        result["error"] = reason
    return result


_TYPED_ITYPE = {
    "postgres": "postgres_sql", "mysql": "mysql_sql", "mssql": "mssql_sql",
    "oracle": "oracle_sql", "k8s": "k8s_api", "ldap": "ldap_query", "cisco": "netdev_ssh",
    "snmp": "snmp_v2c",
}


@router.get("/assets/{asset_id}/reading")
def asset_reading(
    asset_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Is the rest of this PC's agentless read (deep details, programs, AI tools) still running? The asset page shows
    a note while it is, and reloads when it is done."""
    tid = get_user_primary_tenant(current_user, db)
    if not db.query(ITAsset.id).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tid).first():
        raise HTTPException(404, "Asset not found")
    from grc.services.agentless_jobs import busy
    since = busy("host", asset_id)
    return {"reading": since is not None, "since": since.isoformat() + "Z" if since else None}


@router.post("/assets/{asset_id}/reconnect")
def reconnect_asset(
    asset_id: int,
    body: DeviceConnectBody,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Re-apply a login to a device that is ALREADY in inventory.

    Used after Disconnect, or to swap a credential. The asset already exists, so
    this re-collects onto it rather than promoting — the row keeps its id, its
    links and its history, and the fresh read updates OS / hardware / software.
    """
    tid = get_user_primary_tenant(current_user, db)
    a = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tid).first()
    if not a:
        raise HTTPException(404, "Asset not found")
    from grc.modules.asset_discovery.services.deep_collect import agent_managed, agent_managed_message
    if agent_managed(a):   # before any login is saved
        raise HTTPException(409, agent_managed_message(a))
    ip = a.ip_address
    if not ip:
        raise HTTPException(400, "Asset has no IP address to connect to")
    transport = (body.transport or "").lower()
    if transport not in ("windows", "linux", "wmi"):
        fam = (a.os_family or "").lower()
        if fam.startswith(_LINUX_FAMS):
            transport = "linux"
        elif fam.startswith("windows"):
            transport = "windows"
        elif getattr(body, "credential_id", None):
            # Unknown OS (e.g. an evidence-only adopted asset): trust the chosen
            # saved login's kind rather than blindly assuming Windows — otherwise
            # an SSH reconnect builds WinRM and fails as a "bad credential".
            ck = db.query(CredentialProfile.kind).filter(
                CredentialProfile.id == body.credential_id,
                CredentialProfile.tenant_id == tid,
            ).scalar()
            transport = "linux" if ck == "ssh" else "windows"
        else:
            transport = "windows"
    kind = "winrm" if transport in ("windows", "wmi") else "ssh"
    prof = _resolve_host_profile(
        db, tid, body, name=f"{a.name or ip} - {kind}", kind=kind, ip=ip,
        current_user=current_user,
    )
    result: Dict[str, Any] = {"credential_id": prof.id, "collected": False, "asset_id": a.id}
    try:
        from grc.modules.asset_discovery.services.deep_collect import (
            collect_host_finish_after_commit, collect_host_first,
        )
        first = collect_host_first(db, a, prof, transport)       # login, software, hardware: seconds
        collect_host_finish_after_commit(db, a, transport, first)  # the rest fills in on screen after this answer
        db.commit()
        from grc.services.agentless_first_scans import fire_first_scans_for
        fire_first_scans_for(db, a.id, "reconnect")   # no-op for an asset scanned before
        result.update({"collected": True, "os_family": a.os_family,
                       "software": first.get("software"), "reading": True})
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        result["error"] = _connect_error(prof, ip, exc)
    return result


@router.post("/devices/{asset_id}/disconnect")
def disconnect_discovered_device(
    asset_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Undo a device connection so a different login can be tried.

    Revokes ONLY what connecting this one device created: the host login scoped
    to its /32, and the IntegrationConnection keyed to its host. A fleet login
    (one that covers a whole subnet, or every host) is deliberately left alone —
    deleting it here would silently disconnect every other device it covers.

    Collected facts (OS, hardware, software, posture) are KEPT. They are a true
    record of what the machine reported at last_seen_at; a credential change is
    not a reason to destroy inventory. The device simply becomes connectable
    again so a new login can be applied.
    """
    tid = get_user_primary_tenant(current_user, db)
    a = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tid).first()
    if not a:
        raise HTTPException(404, "Device not found")

    revoked_creds = 0
    if a.ip_address:
        host_cidr = f"{a.ip_address}/32"
        for prof in db.query(CredentialProfile).filter(
            CredentialProfile.tenant_id == tid,
            CredentialProfile.is_active.is_(True),
        ).all():
            # Exactly this device, and nothing else.
            if (prof.applies_to_cidrs or []) == [host_cidr]:
                prof.is_active = False
                revoked_creds += 1

    deactivated_conns = 0
    host = a.host_name or a.ip_address
    if host:
        for conn in db.query(IntegrationConnection).filter(
            IntegrationConnection.tenant_id == tid,
            IntegrationConnection.console_url == host,
            IntegrationConnection.integration_type.in_(("windows_winrm", "linux_ssh", "netdev_ssh")),
        ).all():
            conn.is_active = False
            conn.status = "disconnected"
            deactivated_conns += 1
    if a.platform_kind == "database" and not a.parent_asset_id:
        from .services.database_login import bound_connections
        for conn in bound_connections(db, tid, [a.id]):
            conn.is_active = False
            conn.status = "disconnected"
            deactivated_conns += 1

    db.commit()
    return {
        "asset_id": asset_id,
        "revoked_credentials": revoked_creds,
        "deactivated_connections": deactivated_conns,
        "kept_profile": True,
    }


@router.get("/connect-progress")
def connect_progress(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Live progress of the credential sweep, so the operator can see whether
    their password is working instead of staring at an unchanged table.

    Returns the in-flight counters when a sweep is running, and the last
    sweep's result once it finishes. `running: false` with `total: 0` means no
    sweep has been started in this process.
    """
    tid = get_user_primary_tenant(current_user, db)
    with _SWEEP_LOCK:
        s = dict(_SWEEPS.get(tid) or {
            "running": False, "total": 0, "done": 0, "connected": 0,
            "rejected": 0, "unreachable": 0, "no_login": 0, "unknown_type": 0, "already": 0,
            "kind": None, "current": None,
            "started_at": None, "finished_at": None, "error": None,
        })
    s["percent"] = round(s["done"] / s["total"] * 100) if s.get("total") else 0
    return s


@router.post("/connect-all-discovered", status_code=202)
def connect_all_discovered(
    kind: Optional[str] = Query(
        None, description="Restrict to one credential type: 'winrm' tries Windows "
                          "devices only, 'ssh' tries Linux only. Omit to try both."),
    run_id: Optional[int] = Query(
        None, description="Scope the sweep to devices from this run. Omit for the "
                          "whole backlog. Matches the queue's run filter."),
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Try the saved login(s) against the devices discovery found, and promote
    the ones that accept.

    Transport-matched by design: a WinRM credential is offered ONLY to devices
    whose sweep evidence says Windows, and an SSH credential only to Linux.
    Trying a Windows password against a Linux box cannot succeed, and a run of
    failed logins against a domain account is how you trip lockout policy.

    Devices that reject the login stay unclaimed with the reason recorded — they
    do NOT become empty inventory rows.
    """
    tid = get_user_primary_tenant(current_user, db)
    kinds = ("winrm", "ssh") if kind not in ("winrm", "ssh") else (kind,)
    has_cred = db.query(CredentialProfile.id).filter(
        CredentialProfile.tenant_id == tid,
        CredentialProfile.is_active.is_(True),
        CredentialProfile.kind.in_(kinds),
    ).first()
    if not has_cred:
        raise HTTPException(400, "No host login saved yet — add one first; it is tried on every discovered device.")

    from grc.modules.asset_discovery.services.deep_collect import transport_for_observation
    wanted = {"winrm": "windows", "ssh": "linux"}
    allowed_transports = {wanted[k] for k in kinds}

    _oq = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.tenant_id == tid,
        DiscoveryObservation.resolution == "unclaimed",
    )
    if run_id is not None:
        _oq = _oq.filter(DiscoveryObservation.run_id == run_id)
    # Newest observation per host, so a host seen in two runs is tried once.
    obs_ids: List[int] = []
    _seen_hosts: set = set()
    for o in _oq.order_by(DiscoveryObservation.id.desc()).all():
        hkey = (o.host_name or "").lower() or (o.ip_address or f"obs-{o.id}")
        if hkey in _seen_hosts:
            continue
        _seen_hosts.add(hkey)
        t = transport_for_observation(o)
        if t in allowed_transports:
            obs_ids.append(o.id)
    if not obs_ids:
        return {"attempted": 0, "message": "No matching devices are waiting for this login."}
    tenant_engine = db.get_bind()

    def _connect_in_background() -> None:
        Sess = sessionmaker(bind=tenant_engine, expire_on_commit=False)
        wdb = Sess()
        try:
            from grc.modules.asset_discovery.services.deep_collect import (
                promote_observation, select_credential, transport_for_observation as _t,
                agentless_port_state as _port_state, classify_collect_error as _classify,
            )
            for oid in obs_ids:
                o = wdb.get(DiscoveryObservation, oid)
                if o is None or o.resolved_asset_id:
                    _sweep_update(tid, done=1, already=1)
                    continue
                _sweep_update(tid, current=(o.host_name or o.ip_address))
                # 1) What is it? Without a transport there is no right kind of
                #    credential to even try, and guessing one guarantees a
                #    failed login against the wrong protocol.
                transport = _t(o)
                if transport is None:
                    o.resolution_note = (
                        "type unknown: network discovery saw no Windows (445/3389) or "
                        "Linux (22) port, so no login type applies"
                    )
                    wdb.commit()
                    _sweep_update(tid, done=1, unknown_type=1)
                    continue
                # 2) Do we hold a login OF THAT KIND that covers this IP? This
                #    is a different answer from "the login was refused" and the
                #    operator needs to tell them apart: one means add a
                #    credential, the other means fix the one you have.
                # 3) Is the port the collector dials actually open? Skipping a
                #    host we KNOW is shut turns a 65-second timeout into an
                #    instant, correct answer.
                if _port_state(o, transport) == "closed":
                    svc = "WinRM (5985/5986)" if transport == "windows" else "SSH (22)"
                    o.resolution_note = (
                        f"{svc} is not open on {o.ip_address} — the host answered network "
                        f"discovery but the agentless service is disabled or firewalled. "
                        f"Enable it, or onboard this machine with an agent."
                    )
                    wdb.commit()
                    _sweep_update(tid, done=1, unreachable=1)
                    continue
                prof = select_credential(wdb, tid, o.ip_address, transport)
                if prof is None:
                    label = "Windows" if transport == "windows" else "Linux/SSH"
                    o.resolution_note = (
                        f"no {label} login saved that covers {o.ip_address} — "
                        f"add one under Connect → Add connection → Agentless"
                    )
                    wdb.commit()
                    _sweep_update(tid, done=1, no_login=1)
                    continue
                try:
                    _a = promote_observation(wdb, o, prof, transport)
                    wdb.commit()
                    from grc.services.agentless_first_scans import fire_first_scans_for
                    fire_first_scans_for(wdb, getattr(_a, "id", None), "discovery_connect_all")
                    _sweep_update(tid, done=1, connected=1)
                except Exception as exc:  # noqa: BLE001 — a host that rejects the login is skipped
                    wdb.rollback()
                    # A timeout is NOT a refused password. Label them apart so
                    # the operator fixes the right thing.
                    cls = _classify(exc)
                    o2 = wdb.get(DiscoveryObservation, oid)
                    if o2 is not None:
                        if cls == "unreachable":
                            svc = "WinRM (5986)" if transport == "windows" else "SSH (22)"
                            o2.resolution_note = (
                                f"unreachable: could not open {svc} on {o.ip_address}. "
                                f"The login was never tested — the service is off or blocked."
                            )
                        elif cls == "auth":
                            o2.resolution_note = _connect_error(prof, o.ip_address, exc)
                        else:
                            o2.resolution_note = f"collect error: {str(exc)[:250]}"
                        wdb.commit()
                    _sweep_update(tid, done=1,
                                  **({"unreachable": 1} if cls == "unreachable" else {"rejected": 1}))
            _sweep_finish(tid)
        except Exception as exc:  # noqa: BLE001
            logger.exception("connect-all-discovered worker failed for tenant %s", tid)
            # A worker that dies must say so — otherwise the UI spins forever.
            _sweep_finish(tid, error=str(exc)[:300])
        finally:
            wdb.close()

    _sweep_start(tid, len(obs_ids), kind if kind in ("winrm", "ssh") else None)

    threading.Thread(
        target=_connect_in_background, daemon=True, name=f"disc-connect-all-{tid}",
    ).start()
    scope = {"winrm": "Windows", "ssh": "Linux"}.get(kind or "", "")
    label = f"{scope} " if scope else ""
    return {
        "attempted": len(obs_ids),
        "message": f"Trying your login on {len(obs_ids)} discovered {label}device"
                   f"{'s' if len(obs_ids) != 1 else ''}… ones that accept it are "
                   f"scanned in depth and added to IT Asset Inventory.",
    }


class ConnectSelectedIn(BaseModel):
    # The devices the operator ticked, and the saved logins they ticked to try.
    # credential_ids empty/omitted = auto-pick the best matching saved login per
    # device (same as connect-all). credential_id is kept for back-compat.
    observation_ids: List[int] = Field(min_length=1)
    credential_ids: Optional[List[int]] = None
    credential_id: Optional[int] = None
    # Bulk connect METHOD: "host" (default; WinRM/SSH by device type) | "wmi"
    # (Windows over DCOM/135, reuses the WinRM login) | "snmp" (community string
    # over UDP/161). credential_ids apply to host/wmi; community applies to snmp.
    method: Optional[str] = None
    community: Optional[str] = None


@router.post("/connect-selected", status_code=202)
def connect_selected(
    body: ConnectSelectedIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Run the ticked saved login(s) against the specific devices the operator
    ticked, and promote the ones that accept a login.

    The checkbox flow: tick logins + tick devices + Run. Each device is offered
    only the ticked login(s) whose KIND matches it (a WinRM login is never tried
    on a Linux box), highest-priority first; port-checked; a rejected login
    leaves the device unclaimed with the reason, never an empty inventory row.
    """
    tid = get_user_primary_tenant(current_user, db)
    # "auto" (the default) = use whatever each device answered on during the
    # sweep, decided per device below. The explicit methods force one way in.
    method = (body.method or "auto").lower()
    if method not in ("auto", "host", "winrm", "ssh", "wmi", "snmp"):
        raise HTTPException(400, "method must be one of: auto, host, wmi, snmp")
    community = (body.community or "").strip()

    wanted_ids: List[int] = list(body.credential_ids or [])
    if body.credential_id is not None:
        wanted_ids.append(body.credential_id)
    wanted_ids = list(dict.fromkeys(wanted_ids))  # de-dupe, keep order

    from grc.modules.asset_discovery.services.deep_collect import transport_for_observation
    _KIND_TRANSPORT = {"winrm": "windows", "ssh": "linux"}

    forced_profiles: List[CredentialProfile] = []
    if method == "snmp":
        # SNMP authenticates with a community string, not a saved host login.
        if not community:
            community = "public"
        covered = None  # any device with an IP is eligible
    else:
        if wanted_ids:
            forced_profiles = db.query(CredentialProfile).filter(
                CredentialProfile.id.in_(wanted_ids),
                CredentialProfile.tenant_id == tid,
                CredentialProfile.is_active.is_(True),
            ).all()
            if not forced_profiles:
                raise HTTPException(404, "None of the chosen logins were found (or active).")
            if any(p.kind not in ("winrm", "ssh") for p in forced_profiles):
                raise HTTPException(400, "Only host logins (WinRM / SSH) can be run against discovered devices.")
        # WMI drives ONLY Windows (over DCOM/135, reusing the WinRM login). Host
        # mode uses the ticked kinds' transports (None = auto, any transport).
        covered = {"windows"} if method == "wmi" else (
            None if method == "auto" else
            {_KIND_TRANSPORT[p.kind] for p in forced_profiles} if forced_profiles else None)

    # Only this tenant's picks still waiting for a login (unclaimed, or adopted
    # uncredentialed); silently drop anything already managed or out of scope
    # rather than erroring the whole batch.
    obs_rows = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.tenant_id == tid,
        DiscoveryObservation.id.in_(body.observation_ids),
    ).all()
    obs_ids: List[int] = []
    skipped_wrong_transport = 0
    for o in obs_rows:
        if not _awaiting_login(db, o):
            continue
        # A device is runnable only if a ticked login of its KIND exists.
        if covered is not None and transport_for_observation(o) not in covered:
            skipped_wrong_transport += 1
            continue
        obs_ids.append(o.id)
    if not obs_ids:
        msg = "None of the ticked logins match the selected devices' type." if skipped_wrong_transport \
              else "None of the selected devices are still waiting for a login."
        return {"attempted": 0, "skipped": skipped_wrong_transport, "message": msg}

    tenant_engine = db.get_bind()
    forced_id_list: List[int] = [p.id for p in forced_profiles]

    def _connect_in_background() -> None:
        Sess = sessionmaker(bind=tenant_engine, expire_on_commit=False)
        wdb = Sess()
        try:
            from grc.modules.asset_discovery.services.deep_collect import (
                promote_observation, promote_observation_typed, typed_credentials_dict,
                select_credential, transport_for_observation as _t,
                login_methods_for_observation as _login_methods,
                live_port_open as _live_open, classify_collect_error as _classify,
            )
            # Load the ticked logins once for this batch (worker session).
            fps = [wdb.get(CredentialProfile, i) for i in forced_id_list]
            fps = [p for p in fps if p is not None]
            for oid in obs_ids:
                o = wdb.get(DiscoveryObservation, oid)
                if o is None or not _awaiting_login(wdb, o):
                    _sweep_update(tid, done=1, already=1)
                    continue
                _sweep_update(tid, current=(o.host_name or o.ip_address))

                # In auto mode the device decides: use the best login service the
                # sweep actually saw answering on it. Nothing open = nothing to try.
                m = method
                if method == "auto":
                    _avail = _login_methods(o)
                    if not _avail:
                        o.resolution_note = ("no login service answered on this device — "
                                             "no WinRM (5985), SSH (22), WMI (135) or SNMP (161)")
                        wdb.commit(); _sweep_update(tid, done=1, unknown_type=1); continue
                    m = "host" if _avail[0] in ("winrm", "ssh") else _avail[0]

                # ── SNMP bulk: community string over UDP/161 (no host login) ──────
                if m == "snmp":
                    if not o.ip_address:
                        _sweep_update(tid, done=1, unknown_type=1); continue
                    try:
                        creds = typed_credentials_dict("snmp", o.ip_address, 161, "", community, None)
                        _a = promote_observation_typed(wdb, o, "snmp", "snmp_v2c", creds)
                        wdb.commit(); _sweep_update(tid, done=1, connected=1)
                        from grc.services.agentless_first_scans import fire_first_scans_for
                        fire_first_scans_for(wdb, getattr(_a, "id", None), "discovery_connect_selected")
                    except Exception as exc:  # noqa: BLE001
                        wdb.rollback()
                        o2 = wdb.get(DiscoveryObservation, oid)
                        if o2 is not None:
                            o2.resolution_note = f"snmp: {str(exc)[:220]}"; wdb.commit()
                        _sweep_update(tid, done=1, rejected=1)
                    continue

                transport = _t(o)
                if transport is None:
                    o.resolution_note = ("type unknown: network discovery saw no Windows (445/3389) "
                                         "or Linux (22) port, so no login type applies")
                    wdb.commit(); _sweep_update(tid, done=1, unknown_type=1); continue

                # ── WMI bulk: Windows over DCOM/135, reusing the WinRM login ──────
                if m == "wmi":
                    if transport != "windows":
                        _sweep_update(tid, done=1, unknown_type=1); continue  # WMI is Windows-only
                    if not _live_open(o.ip_address, (135,)):
                        o.resolution_note = (f"WMI (135) is not reachable on {o.ip_address} right now — the host "
                                             f"answered discovery but DCOM/RPC is disabled or firewalled.")
                        wdb.commit(); _sweep_update(tid, done=1, unreachable=1); continue
                    if forced_id_list:
                        cands = [p for p in fps if p.kind == "winrm"]
                        prof = min(cands, key=lambda p: (p.priority if p.priority is not None else 100)) if cands else None
                    else:
                        prof = select_credential(wdb, tid, o.ip_address, "windows")
                    if prof is None:
                        o.resolution_note = (f"no Windows login saved that covers {o.ip_address} — "
                                             f"add one under Connect → Add connection")
                        wdb.commit(); _sweep_update(tid, done=1, no_login=1); continue
                    try:
                        _a = promote_observation(wdb, o, prof, "wmi")
                        wdb.commit(); _sweep_update(tid, done=1, connected=1)
                        from grc.services.agentless_first_scans import fire_first_scans_for
                        fire_first_scans_for(wdb, getattr(_a, "id", None), "discovery_connect_selected")
                    except Exception as exc:  # noqa: BLE001
                        wdb.rollback()
                        cls = _classify(exc)
                        o2 = wdb.get(DiscoveryObservation, oid)
                        if o2 is not None:
                            o2.resolution_note = (f"unreachable: could not reach WMI (135) on {o.ip_address}. The login was never tested."
                                                  if cls == "unreachable" else _connect_error(prof, o.ip_address, exc)
                                                  if cls == "auth" else f"collect error: {str(exc)[:250]}")
                            wdb.commit()
                        _sweep_update(tid, done=1, **({"unreachable": 1} if cls == "unreachable" else {"rejected": 1}))
                    continue

                # "Try anyway": re-check the login port LIVE (not the stale sweep), so a
                # host that just had WinRM enabled connects, and a truly-off one fails in
                # a probe-timeout or two as unreachable (a connection error, never an auth
                # lockout). Uses the SAME timeout budget as the sweep — a tighter one here
                # made a WinRM host the sweep saw over a slow tunnel read "not reachable".
                login_ports = (5985, 5986) if transport == "windows" else (22,)
                _seen_ports = (o.raw or {}).get("open_ports") if isinstance(o.raw, dict) else None
                logger.warning("login-sweep: host=%r ip=%s transport=%s method=%s ticked_logins=%d "
                               "open_ports_seen=%s -> live re-check ports %s",
                               o.host_name, o.ip_address, transport, m, len(fps),
                               _seen_ports, login_ports)
                if not _live_open(o.ip_address, login_ports):
                    svc = "WinRM (5985/5986)" if transport == "windows" else "SSH (22)"
                    # Tell "login service down" apart from "scanner can't reach this host at all":
                    # re-probe ONE baseline port the sweep saw open. Dead too = a route/vantage gap
                    # (open-ports were recorded on a different network) — no login/timeout change fixes it.
                    _baseline = next((p for p in (_seen_ports or []) if p not in login_ports), None)
                    if _baseline is not None and not _live_open(o.ip_address, [_baseline]):
                        o.resolution_note = (f"no network route to {o.ip_address} from this scanner — its "
                                             f"previously-open port {_baseline} does not answer either. Those "
                                             f"ports were seen from a different network; this scanner is on a "
                                             f"different subnet and can't reach it. Run discovery/login from a "
                                             f"collector on the host's network (or connect this box to it).")
                    else:
                        o.resolution_note = (f"{svc} is not reachable on {o.ip_address} right now — the host "
                                             f"answered discovery but remote login is disabled or firewalled. "
                                             f"Enable it (or the agent) and try again.")
                    wdb.commit(); _sweep_update(tid, done=1, unreachable=1); continue
                if forced_id_list:
                    # Only the ticked logins of THIS device's kind; highest
                    # priority (lowest number) first.
                    kind = "winrm" if transport == "windows" else "ssh"
                    cands = [p for p in fps if p.kind == kind]
                    prof = min(cands, key=lambda p: (p.priority if p.priority is not None else 100)) if cands else None
                else:
                    prof = select_credential(wdb, tid, o.ip_address, transport)
                if prof is None:
                    label = "Windows" if transport == "windows" else "Linux/SSH"
                    o.resolution_note = (f"no {label} login saved that covers {o.ip_address} — "
                                         f"add one under Connect → Add connection")
                    wdb.commit(); _sweep_update(tid, done=1, no_login=1); continue
                try:
                    _a = promote_observation(wdb, o, prof, transport)
                    wdb.commit(); _sweep_update(tid, done=1, connected=1)
                    from grc.services.agentless_first_scans import fire_first_scans_for
                    fire_first_scans_for(wdb, getattr(_a, "id", None), "discovery_connect_selected")
                except Exception as exc:  # noqa: BLE001 — a rejected login is skipped, not fatal
                    wdb.rollback()
                    cls = _classify(exc)
                    o2 = wdb.get(DiscoveryObservation, oid)
                    if o2 is not None:
                        if cls == "unreachable":
                            svc = "WinRM (5986)" if transport == "windows" else "SSH (22)"
                            o2.resolution_note = (f"unreachable: could not open {svc} on {o.ip_address}. "
                                                  f"The login was never tested.")
                        elif cls == "auth":
                            o2.resolution_note = _connect_error(prof, o.ip_address, exc)
                        else:
                            o2.resolution_note = f"collect error: {str(exc)[:250]}"
                        wdb.commit()
                    _sweep_update(tid, done=1,
                                  **({"unreachable": 1} if cls == "unreachable" else {"rejected": 1}))
            _sweep_finish(tid)
        except Exception as exc:  # noqa: BLE001
            logger.exception("connect-selected worker failed for tenant %s", tid)
            _sweep_finish(tid, error=str(exc)[:300])
        finally:
            wdb.close()

    _sweep_start(tid, len(obs_ids), forced_profiles[0].kind if len(forced_profiles) == 1 else None)
    threading.Thread(target=_connect_in_background, daemon=True,
                     name=f"disc-connect-sel-{tid}").start()
    label = ("SNMP (community string)" if method == "snmp"
             else f"WMI · {forced_profiles[0].name}" if method == "wmi" and len(forced_profiles) == 1
             else "WMI (auto Windows login)" if method == "wmi"
             else forced_profiles[0].name if len(forced_profiles) == 1
             else f"{len(forced_profiles)} chosen logins" if forced_profiles
             else "best match per device")
    return {
        "attempted": len(obs_ids),
        "skipped": skipped_wrong_transport,
        "credential": label,
        "message": f"Trying {label} on {len(obs_ids)} device"
                   f"{'s' if len(obs_ids) != 1 else ''}… ones that accept a login are "
                   f"added to IT Asset Inventory.",
    }


class DhcpEnrichIn(BaseModel):
    # A DHCP source = a saved Connect credential (credential_id) pointed at the
    # box that hands out leases (dhcp_ip), plus which kind it is.
    credential_id: int
    dhcp_ip: str
    source_type: str = Field(pattern="^(mikrotik|dnsmasq|isc|windows)$")
    run_id: Optional[int] = None


@router.post("/dhcp/enrich")
def dhcp_enrich_endpoint(
    body: DhcpEnrichIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Read a DHCP server's lease table (via a saved credential) and fold the
    hostnames + vendor-class fingerprints onto discovered devices — the biggest
    single fix for 'silent device, no name'. Enriches in place; creates NO
    inventory (discovery never does). Returns how many observations were matched,
    named, and re-typed."""
    tid = get_user_primary_tenant(current_user, db)
    prof = db.query(CredentialProfile).filter(
        CredentialProfile.id == body.credential_id,
        CredentialProfile.tenant_id == tid,
        CredentialProfile.is_active.is_(True),
    ).first()
    if prof is None:
        raise HTTPException(404, "That saved credential was not found (or is inactive).")

    from .services import dhcp_sources
    sources = [{"profile": prof, "ip": body.dhcp_ip, "source_type": body.source_type}]
    tally = dhcp_sources.run_dhcp_enrichment(db, tid, sources, run_id=body.run_id)
    db.commit()
    return tally


@router.post("/observations/{obs_id}/resolve")
def resolve_observation_endpoint(
    obs_id: int,
    body: ResolveIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Operator decision on an inbox observation: adopt as a new asset, merge
    into an existing one, or dismiss it."""
    from .services import resolver

    tid = get_user_primary_tenant(current_user, db)
    obs = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.id == obs_id,
        DiscoveryObservation.tenant_id == tid,
    ).first()
    if not obs:
        raise HTTPException(404, "Observation not found")
    if obs.resolution in ("created", "merged", "ignored"):
        raise HTTPException(409, f"Observation is already resolved ({obs.resolution}).")

    if body.action == "adopt":
        # An EXPLICIT operator decision (never automatic) to record a device we
        # cannot log into — a printer, a switch, a Chromecast — as an *unmanaged,
        # evidence-only* asset built from IP + MAC + vendor + fingerprint. This is
        # not the silent auto-create the pipeline was rebuilt to stop; it is a
        # human clicking "yes, track this". The asset is flagged unmanaged and
        # left unrated until someone curates it.
        asset = resolver.manual_adopt(db, obs)
        db.commit()
        return {"action": "adopt", "asset_id": asset.id, "unmanaged": True}

    if body.action == "merge":
        if not body.target_asset_id:
            raise HTTPException(400, "target_asset_id is required to merge.")
        target = db.query(ITAsset).filter(
            ITAsset.id == body.target_asset_id, ITAsset.tenant_id == tid,
        ).first()
        if not target:
            raise HTTPException(404, "Target asset not found in this tenant.")
        resolver.manual_merge(db, obs, target)
        db.commit()
        return {"action": "merge", "asset_id": target.id}

    resolver.manual_ignore(db, obs)
    db.commit()
    return {"action": "ignore"}


class BulkResolveIn(BaseModel):
    observation_ids: List[int]
    action: str = Field(default="adopt", pattern="^(adopt)$")  # only adopt is bulk-safe


@router.post("/observations/bulk-resolve")
def bulk_resolve_observations(
    body: BulkResolveIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Adopt many inbox observations as unmanaged (evidence-only) assets in ONE
    transaction — the surface-inventory bulk action. Firewall-echo ghosts and
    already-resolved rows are skipped (never adopted). Returns {adopted, skipped,
    asset_ids}."""
    from .services import resolver

    tid = get_user_primary_tenant(current_user, db)
    rows = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.id.in_(body.observation_ids),
        DiscoveryObservation.tenant_id == tid,
    ).all()
    adopted, asset_ids, skipped = 0, [], 0
    for obs in rows:
        raw = obs.raw if isinstance(obs.raw, dict) else {}
        if obs.resolution in ("created", "merged", "ignored") or raw.get("device_type") == "firewall_echo":
            skipped += 1
            continue
        asset = resolver.manual_adopt(db, obs)
        adopted += 1
        asset_ids.append(asset.id)
    skipped += len(body.observation_ids) - len(rows)  # ids not found in this tenant
    db.commit()
    return {"adopted": adopted, "skipped": skipped, "asset_ids": asset_ids}


# ── Credential profiles (encrypted; secrets never returned) ──────────────────

class CredentialIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: str  # winrm | ssh | ldap
    # Optional: SNMP v2c is community-only and k8s is token-only — no username.
    # Enforced per-kind in create_credential for the kinds that do need one.
    username: Optional[LoginText] = Field(default=None, max_length=255)
    secret: str = Field(min_length=1)          # password / PEM key / community — write-only
    secret_kind: str = "password"              # password | ssh_key
    domain: Optional[LoginText] = None
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    winrm_transport: Optional[str] = None
    ssh_accept_unknown_hosts: bool = False
    applies_to_cidrs: Optional[List[str]] = None
    try_every_device: bool = False             # explicit choice needed when a device login has no subnets
    priority: int = 100

    @model_validator(mode="after")
    def _clean_password(self):
        if self.secret_kind == "password":   # a key / JSON secret is kept byte for byte
            self.secret = clean_password(self.secret)
            if not self.secret:
                raise ValueError("The password is empty.")
        return self


# Logins discovery tries on the devices it finds: with no subnets they are tried everywhere (account lockout,
# a password offered to hosts that are not yours), so that has to be chosen, never the default.
_DEVICE_LOGIN_KINDS = {"winrm", "ssh"}

# kind → coarse category the UI groups saved logins by.
_CRED_CATEGORY = {
    "winrm": "host", "ssh": "host",
    "cisco": "network",
    "postgres": "database", "mysql": "database", "mssql": "database", "oracle": "database",
    "aws": "cloud", "azure": "cloud", "gcp": "cloud", "digitalocean": "cloud",
    "k8s": "cluster",
    "ldap": "identity",
    "github": "repo",
}


def _credential_dict(c: CredentialProfile) -> dict:
    # Deliberately omits the secret. `has_secret` tells the UI a secret is set
    # without ever exposing it — this is the one object we must never serialise
    # in full. (extra_json is also NEVER serialised — it holds encrypted secrets.)
    return {
        "id": c.id, "name": c.name, "kind": c.kind, "username": c.username,
        "integration_type": getattr(c, "integration_type", None),
        "category": _CRED_CATEGORY.get(c.kind, "host"),
        "secret_kind": c.secret_kind,
        "has_secret": bool(c.secret_encrypted) or bool(getattr(c, "extra_json", None)),
        "domain": c.domain, "port": c.port, "winrm_transport": c.winrm_transport,
        "ssh_accept_unknown_hosts": c.ssh_accept_unknown_hosts,
        "applies_to_cidrs": c.applies_to_cidrs, "priority": c.priority,
        # a device login with no subnets is tried on every device discovery finds (chosen, or saved before the choice)
        "tried_on_every_device": c.kind in _DEVICE_LOGIN_KINDS and not c.applies_to_cidrs,
        "try_every_device": getattr(c, "try_every_device", None),
        "is_active": c.is_active,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "created_by_name": c.created_by_name,
        # a database login's endpoint (not secret) so its Edit form can show it; extra_json itself is never sent
        **({"host": (c.extra_json or {}).get(f"{c.kind}_host"), "database": (c.extra_json or {}).get(f"{c.kind}_database")}
           if c.kind in ("postgres", "mysql", "mssql", "oracle") and isinstance(c.extra_json, dict) else {}),
    }


@router.get("/credentials")
def list_credentials(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    tid = get_user_primary_tenant(current_user, db)
    rows = db.query(CredentialProfile).filter(
        CredentialProfile.tenant_id == tid,
    ).order_by(CredentialProfile.priority, CredentialProfile.id).all()
    return {"credentials": [_credential_dict(c) for c in rows]}


@router.get("/credentials/applicable")
def applicable_credentials(
    ip: str,
    kind: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
):
    """Saved logins that could connect the host at `ip` — so the Connect UI can
    offer one-click reuse instead of re-typing.

    This is the "siblings share one domain account" case: connect Window A and
    save its login; when Window B/C on the same network come up, their Connect
    form finds that saved login here and offers to reuse it (no re-entry).

    Ranking (best first): credentials whose applies_to_cidrs explicitly covers
    this IP, then tenant-wide credentials (empty CIDR = any host), then other
    saved host logins of the right kind (the sibling case — same account, saved
    against a different host). Secrets are never returned.
    """
    tid = get_user_primary_tenant(current_user, db)
    from grc.modules.asset_discovery.services.deep_collect import _cidr_match

    q = db.query(CredentialProfile).filter(
        CredentialProfile.tenant_id == tid,
        CredentialProfile.is_active.is_(True),
    )
    if kind:
        q = q.filter(CredentialProfile.kind == kind)
    rows = q.order_by(CredentialProfile.priority, CredentialProfile.id).all()

    out = []
    for c in rows:
        cidrs = c.applies_to_cidrs or []
        covers = bool(cidrs) and _cidr_match(ip, cidrs)
        tenant_wide = not cidrs
        out.append({
            **_credential_dict(c),
            "covers_host": covers,        # explicitly scoped to this IP/subnet
            "tenant_wide": tenant_wide,   # empty CIDR → applies to any host
        })
    # covers-this-host first, then tenant-wide, then other host creds (sibling reuse)
    out.sort(key=lambda x: (
        0 if x["covers_host"] else (1 if x["tenant_wide"] else 2),
        x.get("priority", 100),
    ))
    return {"ip": ip, "credentials": out}


@router.post("/credentials", status_code=201)
def create_credential(
    body: CredentialIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    tid = get_user_primary_tenant(current_user, db)
    if body.kind not in CREDENTIAL_KINDS:
        raise HTTPException(400, f"Invalid kind. One of: {', '.join(CREDENTIAL_KINDS)}")
    if body.secret_kind not in SECRET_KINDS:
        raise HTTPException(400, f"Invalid secret_kind. One of: {', '.join(SECRET_KINDS)}")
    # SNMP (community-only), k8s (token-only), github (PAT-only) and gcp (service-account
    # JSON) carry no username; everything else needs one.
    if body.kind not in ("snmp", "k8s", "github", "gcp") and not (body.username or "").strip():
        raise HTTPException(400, "A username is required for this credential kind.")
    for cidr in (body.applies_to_cidrs or []):
        try:
            ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            raise HTTPException(400, f"'{cidr}' is not a valid CIDR.")
    everywhere = body.kind in _DEVICE_LOGIN_KINDS and not body.applies_to_cidrs
    if everywhere and not body.try_every_device:
        raise HTTPException(422, "Pick the subnets this login is for, or choose 'Try on every device'.")
    if db.query(CredentialProfile.id).filter(
        CredentialProfile.tenant_id == tid, CredentialProfile.name == body.name,
    ).first():
        raise HTTPException(409, f"A credential named '{body.name}' already exists.")

    c = CredentialProfile(
        tenant_id=tid, name=body.name, kind=body.kind, username=(body.username or ""),
        secret_kind=body.secret_kind,
        secret_encrypted=encrypt_secret(body.secret),  # encrypted at rest
        domain=body.domain, port=body.port, winrm_transport=body.winrm_transport,
        ssh_accept_unknown_hosts=body.ssh_accept_unknown_hosts,
        applies_to_cidrs=body.applies_to_cidrs, priority=body.priority,
        try_every_device=True if everywhere else None,
        created_by_id=current_user.id,
        created_by_name=(getattr(current_user, "display_name", None)
                         or getattr(current_user, "username", None)),
    )
    db.add(c)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"A credential named '{body.name}' already exists.")
    db.refresh(c)
    return _credential_dict(c)  # no secret in the response


class CredentialEditIn(BaseModel):
    """What changed on a saved login; omitted / blank = keep. The password / secret is write-only.
    host + database: database logins. domain: WinRM. test_host: the host a WinRM / SSH / Cisco / SNMP login is tested
    against (default: a host that already uses this login)."""
    host: Optional[LoginText] = Field(None, max_length=255, pattern=r"^[A-Za-z0-9._:\-\[\]]*$")
    port: Optional[int] = Field(None, ge=1, le=65535)
    username: Optional[LoginText] = Field(None, max_length=200)
    password: Optional[Password] = Field(None, max_length=500)
    database: Optional[LoginText] = Field(None, max_length=200)
    domain: Optional[LoginText] = Field(None, max_length=255)
    test_host: Optional[LoginText] = Field(None, max_length=255, pattern=r"^[A-Za-z0-9._:\-\[\]]*$")


@router.put("/credentials/{cred_id}")
def edit_credential(
    cred_id: int,
    body: CredentialEditIn,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    """Edit a saved login. The new values are tested live first (the same checks the setup / discovery run); nothing
    is saved when the test fails. Database logins: host / port / user / password / database, and the CIS-scan
    connection of every software asset set up with it. Every other kind: user / password / port (/ domain), and the
    CIS-scan connections discovery made from it for the hosts that use it. Each connection keeps its asset binding
    (credentials_extra_json.asset_id). Never returns a secret."""
    from grc.modules.compliance_plugins.services.preflight import preflight_check
    from .services.login_edit import DB_KINDS, apply_to_connection, apply_to_profile, merged_login

    tid = get_user_primary_tenant(current_user, db)
    c = db.query(CredentialProfile).filter(CredentialProfile.id == cred_id, CredentialProfile.tenant_id == tid).first()
    if not c:
        raise HTTPException(404, "Credential not found")
    kind = (c.kind or "").lower()
    change = {k: v for k, v in body.model_dump().items() if v not in (None, "")}
    if kind not in DB_KINDS:
        return _edit_host_login(db, tid, c, kind, change)
    v, creds = merged_login(kind, c.extra_json, c.username, c.port, change, decrypt_secret(c.secret_encrypted) or "")
    if not v["host"] or not v["username"] or not v["password"]:
        raise HTTPException(400, "Host, username and password are required.")
    pf = preflight_check(v["integration_type"], creds)
    if not pf.ok and v["integration_type"] != "oracle_sql":   # as the setup: Oracle has no preflight yet
        raise HTTPException(400, detail={"preflight_failed": True, "code": pf.code, "message": pf.detail,
                                         "hint": "Nothing was saved. Fix the host, port or login and test again."})
    apply_to_profile(c, kind, v, encrypt_secret)
    # the software assets set up with this login, and their CIS-scan connection(s) bound to them
    aids = {r[0] for r in db.query(ITAsset.id).filter(ITAsset.tenant_id == tid, ITAsset.credential_profile_id == c.id).all()}
    conns = [x for x in db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tid, IntegrationConnection.integration_type == v["integration_type"]).all()
        if isinstance(x.credentials_extra_json, dict) and x.credentials_extra_json.get("asset_id") in aids] if aids else []
    for x in conns:
        apply_to_connection(x, kind, v, encrypt_secret)
    db.commit()
    db.refresh(c)
    return {**_credential_dict(c), "host": v["host"], "database": v["database"], "test": pf.code,
            "connections_updated": len(conns)}


def _edit_host_login(db: Session, tid: int, c: CredentialProfile, kind: str, change: dict) -> dict:
    """PUT /credentials/{id} for every login that is not a database login (see edit_credential)."""
    from grc.modules.compliance_plugins.services.preflight import preflight_check
    from .services.fingerprint import _snmp_get_one
    from .services.login_edit import (LIVE_TEST_KINDS, apply_host_connection, apply_host_profile, host_test_creds,
                                      merged_host_login)

    v = merged_host_login(c.username, c.port, c.domain, change, decrypt_secret(c.secret_encrypted) or "")
    if not v["password"] or (kind not in ("snmp", "k8s", "github", "gcp") and not v["username"]):
        raise HTTPException(400, "A username and a password (or secret) are required.")
    assets = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.credential_profile_id == c.id).all()
    hosts = {h for a in assets for h in (a.host_name, a.ip_address) if h}
    test_host = change.get("test_host") or next((a.ip_address or a.host_name for a in assets if a.ip_address or a.host_name), None)
    code, message = "not_available", f"CAIVA has no live test for {kind} logins yet; saved without one."
    if kind in LIVE_TEST_KINDS:
        if not test_host:
            raise HTTPException(400, detail={"preflight_failed": True, "code": "no_host",
                                             "message": "No host uses this login yet. Type a host to test it against.",
                                             "hint": "Nothing was saved."})
        if kind == "snmp":
            ok = _snmp_get_one(test_host, v["password"].encode(), 3.0) is not None
            code, message = ("ok", "SNMP answered") if ok else ("auth_failed", f"{test_host} did not answer SNMP with this community")
        else:
            itype, creds = host_test_creds(kind, v, test_host, c.secret_kind or "password", c.winrm_transport)
            pf = preflight_check(itype, creds)
            ok, code, message = pf.ok, pf.code, pf.detail
        if not ok:
            raise HTTPException(400, detail={"preflight_failed": True, "code": code, "message": message,
                                             "hint": "Nothing was saved. Fix the login or the test host and test again."})
    apply_host_profile(c, v, encrypt_secret)
    # the CIS-scan connections discovery registered from this login (deep_collect._ensure_integration_connection)
    conns = [x for x in db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tid,
        IntegrationConnection.integration_type.in_(("windows_winrm", "windows_wmi") if kind == "winrm" else ("linux_ssh",))).all()
        if x.console_url in hosts or (isinstance(x.credentials_extra_json, dict)
                                      and x.credentials_extra_json.get("asset_id") in {a.id for a in assets})]         if kind in ("winrm", "ssh", "cisco") and assets else []
    for x in conns:
        apply_host_connection(x, kind, v, c.secret_encrypted)
    db.commit()
    db.refresh(c)
    return {**_credential_dict(c), "test": code, "test_message": message if code != "ok" else None,
            "test_host": test_host if kind in LIVE_TEST_KINDS else None, "connections_updated": len(conns)}


@router.delete("/credentials/{cred_id}", status_code=204)
def delete_credential(
    cred_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(_require_discover),
):
    tid = get_user_primary_tenant(current_user, db)
    c = db.query(CredentialProfile).filter(
        CredentialProfile.id == cred_id, CredentialProfile.tenant_id == tid,
    ).first()
    if not c:
        raise HTTPException(404, "Credential not found")
    from .services.database_login import forget_login, own_connections
    from .services.login_edit import DB_KINDS
    try:
        # a database's own connection: an edit of the login encrypts its copy anew, so it is found by its asset
        kind = (c.kind or "").lower()
        if kind in DB_KINDS:
            used_by = [i for (i,) in db.query(ITAsset.id).filter(ITAsset.credential_profile_id == c.id, ITAsset.tenant_id == tid)]
            for conn in own_connections(db, tid, used_by, DB_KINDS[kind][0]):
                forget_login(conn)
        # assets that scanned with this login fall back to a scan without one (they keep their data)
        db.query(ITAsset).filter(ITAsset.credential_profile_id == c.id, ITAsset.tenant_id == tid) \
            .update({ITAsset.credential_profile_id: None}, synchronize_session=False)
        # discovery copied this login's encrypted secret into a CIS connection per host
        # (deep_collect._ensure_integration_connection): the copies go with the login
        if c.secret_encrypted:
            db.query(IntegrationConnection).filter(
                IntegrationConnection.tenant_id == tid, IntegrationConnection.password == c.secret_encrypted,
            ).update({IntegrationConnection.password: None, IntegrationConnection.is_active: False,
                      IntegrationConnection.status: "disconnected"}, synchronize_session=False)
        db.delete(c)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception("saved login %s delete failed", cred_id)
        raise HTTPException(409, f"Could not delete this login - it is still referenced: {str(exc)[:300]}")
    return None
