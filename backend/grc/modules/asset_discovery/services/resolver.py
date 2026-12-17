"""Identity resolution — turn discovery observations into canonical assets.

This is the seam the whole discovery design defers to. A scan only ever writes
`DiscoveryObservation` rows (resolution='pending'); NOTHING becomes an asset at
scan time. This module is the separate, deliberate step that reads pending
observations and decides, per observation:

    confident single match  → MERGE  into the existing asset (enrich + last_seen)
    no match                → CREATE a new asset, tagged discovery_state='discovered'
    more than one candidate  → REVIEW (leave for a human; never guess)

Matching is strict precedence, strongest key first — the rule that stops the
same host from two sources becoming two assets:

    1. external identity   (source_system, external_id) in grc_asset_external_identities
    2. hardware serial      obs.raw['serial_number'] == asset.serial_number
    3. MAC address          obs.mac_address == asset.primary_mac   (case-insensitive)
    4. FQDN                 obs.fqdn == asset.fqdn                  (case-insensitive)
    5. hostname             obs.host_name == asset.host_name        (case-insensitive)
    6. IP (bare)            obs.ip_address == asset.ip_address when the observation has
                            no hostname — the weakest tier, used so a reverse-DNS-less
                            sweep is still idempotent. Prefers an asset with no real
                            hostname; else one that learned its name later (credentialed
                            connect / agent). A MAC that missed tier 3 only matches an
                            asset with no MAC on file. Ad-hoc pentest targets never match.

The first tier with any hit decides. If that tier matches >1 asset the
observation goes to REVIEW rather than merging two real hosts together.

Merging only ever FILLS BLANKS and bumps last_seen — it never overwrites a
value an operator curated. Creating tags the asset `discovery_state='discovered'`
and `source_system='discovery'` so the UI can separate freshly-found devices
from confirmed inventory instead of dumping raw scan hits into the register.
"""
from __future__ import annotations

from grc.services.asset_change_log import change_source
import ipaddress
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import (
    ITAsset, DiscoveryObservation, DiscoveryRun, AssetExternalIdentity,
)

logger = logging.getLogger(__name__)


def _obj(obs: DiscoveryObservation) -> Dict[str, Any]:
    return obs.raw if isinstance(obs.raw, dict) else {}


def _candidates(db: Session, tenant_id: int, obs: DiscoveryObservation) -> Tuple[str, List[int]]:
    """Return (tier, [asset_ids]) for the strongest tier with any match, or
    ('', []) if nothing matches. Case-insensitive on string keys."""
    raw = _obj(obs)

    def ids(query) -> List[int]:
        return [row[0] for row in query.limit(5).all()]

    # Ad-hoc pentest targets (status='adhoc', host_name=IP) are not inventory — never merge a sighting into one.
    from grc.modules.vuln_management._adhoc_filter import inventory_assets_only
    base = db.query(ITAsset.id).filter(ITAsset.tenant_id == tenant_id, *inventory_assets_only())
    # A program tracked as its own asset copies its PC's host name and IP: it is not a machine, so a sighting never
    # matches it (else the PC itself went to review as "ambiguous" and was never re-read after a program was tracked).
    from sqlalchemy import or_ as _or_
    base = base.filter(_or_(ITAsset.parent_asset_id.is_(None), ITAsset.asset_type.is_(None),
                            ITAsset.asset_type != "application"))

    # 1 — external identity (only for sourced observations that carry one)
    src = raw.get("source_system") or obs.source
    ext = raw.get("external_id")
    if ext and src:
        rows = [r[0] for r in db.query(AssetExternalIdentity.asset_id).filter(
            AssetExternalIdentity.tenant_id == tenant_id,
            AssetExternalIdentity.source_system == src,
            AssetExternalIdentity.external_id == str(ext),
        ).limit(5).all()]
        if rows:
            return "external_id", rows

    # 2 — hardware serial
    serial = raw.get("serial_number")
    if serial:
        hit = ids(base.filter(func.lower(ITAsset.serial_number) == str(serial).lower()))
        if hit:
            return "serial", hit

    # 3 — MAC
    if obs.mac_address:
        hit = ids(base.filter(func.lower(ITAsset.primary_mac) == obs.mac_address.lower()))
        if hit:
            return "mac", hit

    # 4 — FQDN
    if obs.fqdn:
        hit = ids(base.filter(func.lower(ITAsset.fqdn) == obs.fqdn.lower()))
        if hit:
            return "fqdn", hit

    # 5 — hostname. Guard against a reverse-DNS / round-robin PTR name shared by
    # several hosts: if this observation carries a MAC, don't match an asset whose
    # primary_mac is set AND different (that's a DIFFERENT machine that merely
    # resolves the same name). Without this, two hosts sharing a PTR name merge
    # into one asset and the survivor wrongly accrues the other's IP.
    if obs.host_name:
        from sqlalchemy import or_
        hq = base.filter(func.lower(ITAsset.host_name) == obs.host_name.lower())
        if obs.mac_address:
            hq = hq.filter(or_(ITAsset.primary_mac.is_(None),
                               func.lower(ITAsset.primary_mac) == obs.mac_address.lower()))
        hit = ids(hq)
        if hit:
            return "hostname", hit

    # 5b — DNS alias: a name folded into a host-centric asset (dns_aliases).
    # Without this, the next EASM run would re-create ftp.liztek.ca as its own
    # row right after the collapse merged it away. JSON-as-text LIKE, same
    # pattern the orphan-vuln linker uses for host_identity.
    from sqlalchemy import String as _Str, cast as _cast
    for candidate in (obs.fqdn, obs.host_name):
        if not candidate:
            continue
        hit = ids(base.filter(
            ITAsset.dns_aliases.isnot(None),
            func.lower(_cast(ITAsset.dns_aliases, _Str)).like(f'%"{candidate.lower()}"%'),
        ))
        if hit:
            return "dns_alias", hit

    # 6 — bare IP, only when neither the observation nor the asset has a hostname
    if obs.ip_address and not obs.host_name:
        from sqlalchemy import or_ as _or
        q6 = base.filter(ITAsset.ip_address == obs.ip_address)
        if obs.mac_address:   # its MAC missed tier 3 -> same box only if the asset has no MAC on file
            q6 = q6.filter(ITAsset.primary_mac.is_(None))
        # A host_name that is just the IP (connect wizard / manual add store it that way) is not a real
        # hostname — without this, discovery re-created a wizard-connected DB server as a 2nd asset.
        hit = ids(q6.filter(_or(ITAsset.host_name.is_(None), ITAsset.host_name == obs.ip_address)))
        if hit:
            return "ip", hit
        # The asset LEARNED its real hostname later (credentialed connect / agent). A name-less sweep of a
        # routed subnet (no MAC, no reverse DNS) must still find it — without this every re-sweep duplicated
        # it (JS Bank test: linux01..linux014 re-created as assets 19-22). >1 match still goes to REVIEW.
        hit = ids(q6)
        if hit:
            return "ip", hit

    return "", []


def _record_external_identity(db: Session, tenant_id: int, asset_id: int,
                              source_system: str, external_id: str,
                              id_type: Optional[str] = None) -> None:
    """Upsert the (source_system, external_id) → asset mapping so a later
    observation with the same external id resolves at tier 1."""
    now = datetime.utcnow()
    row = db.query(AssetExternalIdentity).filter(
        AssetExternalIdentity.tenant_id == tenant_id,
        AssetExternalIdentity.source_system == source_system,
        AssetExternalIdentity.external_id == str(external_id),
    ).first()
    if row:
        row.asset_id = asset_id
        row.last_seen_at = now
    else:
        db.add(AssetExternalIdentity(
            tenant_id=tenant_id, asset_id=asset_id, source_system=source_system,
            external_id=str(external_id), id_type=id_type,
            first_seen_at=now, last_seen_at=now,
        ))


@change_source("discovery")
def _merge_into(db: Session, asset: ITAsset, obs: DiscoveryObservation) -> None:
    """Enrich an existing asset from an observation. Fills blanks only; never
    clobbers a curated value. Always bumps last-seen."""
    raw = _obj(obs)
    now = datetime.utcnow()
    if obs.host_name and not asset.host_name:
        asset.host_name = obs.host_name
    if obs.ip_address:
        if not asset.ip_address:
            asset.ip_address = obs.ip_address
        # Record every address discovery sees this machine at into its IP history.
        # Discovery matched it by MAC / hostname (not IP — see the resolver ladder),
        # so this is a PROVEN association: the box really answers on this IP. A
        # later IP-only scanner finding at this address then links with no human
        # step. Additive — never clobbers the curated primary above.
        _ips = list(asset.known_ips or [])
        if obs.ip_address not in _ips:
            asset.known_ips = _ips + [obs.ip_address]
    if obs.fqdn and not asset.fqdn:
        asset.fqdn = obs.fqdn
    if obs.mac_address and not asset.primary_mac:
        asset.primary_mac = obs.mac_address
    if asset.first_seen_at is None:
        asset.first_seen_at = asset.created_at or now
    asset.last_seen_at = now
    asset.last_seen_source = obs.source or "discovery"
    ext = raw.get("external_id")
    src = raw.get("source_system") or obs.source
    if ext and src:
        _record_external_identity(db, asset.tenant_id, asset.id, src, ext, raw.get("id_type"))
    # Enrich with the protocol-aware classification — fill blanks only.
    _apply_classification(asset, _classification(obs), fill_only=True)
    # Refresh surface evidence (open ports / banners / credential-free bucket-B
    # enrichment) — observation, not a curated field, so a re-scan keeps it current.
    _apply_surface(asset, raw)
    _apply_connectors(asset, raw)


# ── Discovery classification -> inventory mapping ───────────────────────────
# A protocol fingerprint (SNMP sysDescr / SSH banner / DNS) is evidence of a
# DEVICE, so a confidently-identified router / printer / DNS box is inventory,
# not a rumour — unlike a bare TCP host, which still needs a login to be real.
_PLATFORM_KIND = {
    "network_device": "network", "printer": "printer", "dns_server": "server",
    "host": "server", "hypervisor": "server", "storage": "storage",
    "camera": "camera", "voip": "voip", "ups": "ups",
}
_DEVICE_LABEL = {
    "network_device": "network device", "printer": "printer",
    "dns_server": "DNS server", "appliance": "appliance",
    "hypervisor": "hypervisor", "storage": "storage", "camera": "camera",
    "voip": "VoIP phone", "ups": "UPS",
}


def _classification(obs: DiscoveryObservation) -> Dict[str, Any]:
    raw = _obj(obs)
    return {
        "device_type": raw.get("device_type"), "os_guess": raw.get("os_guess"),
        "vendor": raw.get("vendor"), "product": raw.get("product"),
        "confidence": raw.get("confidence"), "evidence": raw.get("evidence") or [],
        "fingerprint": raw.get("fingerprint") or {},
    }


def _confidently_identified(cls: Dict[str, Any]) -> bool:
    """True when the fingerprint identifies a NON-host device well enough to be
    inventory on its own — an SNMP sysDescr naming a Cisco switch / HP printer,
    or a DNS responder. Hosts (Windows/Linux) are deliberately excluded: a bare
    sweep hit is a rumour until a login + deep-collect proves it. This is what
    lets network gear you can't SSH into still enter inventory."""
    dt = cls.get("device_type")
    if dt in (None, "host", "unknown", "appliance"):
        return False  # hosts wait for a login; unknowns aren't identified
    conf = cls.get("confidence") or 0
    ev = cls.get("evidence") or []
    strong = any(e in ("snmp_sysdescr", "ssh_banner", "http_server") for e in ev)
    return conf >= 0.7 and (strong or dt == "dns_server")


def _display_name(obs: DiscoveryObservation, cls: Dict[str, Any]) -> str:
    if obs.host_name:
        return obs.host_name
    if obs.fqdn:
        return obs.fqdn
    label = _DEVICE_LABEL.get(cls.get("device_type"))
    if label:
        vendor = cls.get("vendor")
        return (f"{vendor + ' ' if vendor else ''}{label} ({obs.ip_address})").strip()
    return obs.ip_address or "discovered-host"


@change_source("discovery")
def _apply_classification(asset: ITAsset, cls: Dict[str, Any], *, fill_only: bool) -> None:
    """Write the protocol-aware classification onto an asset. On create
    (fill_only=False) sets everything; on merge (fill_only=True) fills blanks
    only — never clobbers a curated value, matching the merge contract."""
    dt = cls.get("device_type")
    vendor = cls.get("vendor")
    os_guess = cls.get("os_guess")

    def _set(field: str, value: Any) -> None:
        if value is None:
            return
        if fill_only and getattr(asset, field, None):
            return
        setattr(asset, field, value)

    _set("vendor", vendor)
    _set("manufacturer", vendor)
    _set("os_family", os_guess if os_guess in ("windows", "linux") else None)
    _set("asset_role", "host" if dt == "host" else None)
    _set("description", cls.get("product"))
    _set("platform_kind", _PLATFORM_KIND.get(dt))
    # platform_properties: refresh the discovery block (it's evidence, not a
    # curated field), preserving any other keys already there.
    pp = dict(asset.platform_properties or {})
    pp["discovery_classification"] = {
        "device_type": dt, "vendor": vendor, "product": cls.get("product"),
        "confidence": cls.get("confidence"), "evidence": cls.get("evidence"),
    }
    if cls.get("fingerprint"):
        pp["fingerprint"] = cls["fingerprint"]
    asset.platform_properties = pp


@change_source("discovery")
def _apply_surface(asset: ITAsset, raw: Dict[str, Any]) -> None:
    """Carry the sweep's SURFACE evidence (open ports / banners / device type)
    onto the asset under platform_properties['surface']. These live in the
    observation raw and were previously dropped on adoption, so the inventory
    'surface' view had nothing to show for a device we can't log into. Additive:
    preserves every other platform_properties key, and omits blanks."""
    fp = raw.get("fingerprint") if isinstance(raw.get("fingerprint"), dict) else {}
    ports = raw.get("open_ports")
    banners = {k: fp[k] for k in ("ssh_banner", "http_server", "http_title", "snmp_sysdescr")
               if fp.get(k)}
    surface = {
        "open_ports": ports if isinstance(ports, list) else None,
        "banners": banners or None,
        "device_type": raw.get("device_type"),
    }
    # Credential-free bucket-B enrichment captured by the sweep (SMB identity,
    # service+version, TLS certs, SNMP installed-software). Merged flat so the
    # inventory 'surface' view finds each field predictably.
    enrich = fp.get("surface_scan") if isinstance(fp.get("surface_scan"), dict) else {}
    for k in ("services", "smb", "tls_certs", "snmp_host_resources", "ai_services", "provenance"):
        if enrich.get(k):
            surface[k] = enrich[k]
    # EASM vendors (Shodan / Censys / FOFA ...) put their services and CPEs at the top of the raw;
    # the sweep's own probe (versions included) wins when both exist.
    for k in ("services", "cpes"):
        if raw.get(k) and k not in surface:
            surface[k] = raw[k]
    surface = {k: v for k, v in surface.items() if v is not None}
    if not surface:
        return
    pp = dict(asset.platform_properties or {})
    prev = pp.get("surface")
    pp["surface"] = {**prev, **surface} if isinstance(prev, dict) else surface
    asset.platform_properties = pp


@change_source("discovery")
def _apply_connectors(asset: ITAsset, raw: Dict[str, Any]) -> None:
    """Each EASM source's registered fields + full record for this name (raw['connectors'], kept by
    external_collect) -> its own connector_<provider> card, as EDR / CMDB connectors write theirs."""
    sections = raw.get("connectors")
    if not isinstance(sections, dict):
        return
    from grc.modules.connectors.registry import get_provider_meta
    from grc.services.connector_asset import write_section
    for provider, sec in sections.items():
        meta = get_provider_meta(provider)
        if not meta or not isinstance(sec, dict) or not (sec.get("data") or sec.get("raw")):
            continue
        write_section(asset, provider=provider, label=meta.label, category=meta.category,
                      connection_id=sec.get("connection_id"), record_id=sec.get("record_id"),
                      data=sec.get("data") or {}, last_seen=datetime.utcnow(), raw=sec.get("raw"),
                      partial=bool(sec.get("partial")))  # a name the source did not fully read keeps its fields


def _create_from(db: Session, tenant_id: int, obs: DiscoveryObservation) -> ITAsset:
    """Create a new asset from an observation, tagged as discovered, carrying the
    protocol-aware classification so a network device / printer / DNS box keeps
    its real identity instead of collapsing to bare 'infrastructure'."""
    raw = _obj(obs)
    cls = _classification(obs)
    now = datetime.utcnow()
    asset = ITAsset(
        origin_source="easm" if (obs.source or "") == "external" else "network_sweep",  # stamped once at birth; never mutated
        tenant_id=tenant_id,
        name=_display_name(obs, cls),
        asset_type="infrastructure",
        host_name=obs.host_name,
        ip_address=obs.ip_address,
        fqdn=obs.fqdn,
        primary_mac=obs.mac_address,
        # A sweep cannot assess criticality — unrated until a human rates it.
        criticality=None,
        source_system="discovery",
        last_seen_source=obs.source or "discovery",
        last_seen_at=now,
        first_seen_at=now,
        discovery_state="discovered",
    )
    _apply_classification(asset, cls, fill_only=False)
    _apply_surface(asset, raw)  # keep the sweep's open-ports/banners for the surface view
    _apply_connectors(asset, raw)
    # Store the CIDR/scope this host was swept from so the Uncredential inventory
    # view can group by it. network_segment is the authoritative CIDR field; the
    # sweep writes scope into obs.raw['scope'] (executor). EASM (domain) obs carry
    # no scope, so this is skipped for them.
    scope = raw.get("scope")
    if scope and not getattr(asset, "network_segment", None):
        asset.network_segment = str(scope)[:100]
    db.add(asset)
    db.flush()  # assign id for the external-identity link + later same-run matches
    ext = raw.get("external_id")
    src = raw.get("source_system") or obs.source
    if ext and src:
        _record_external_identity(db, tenant_id, asset.id, src, ext, raw.get("id_type"))
    try:
        from grc.services.asset_criticality import recompute_for_asset
        recompute_for_asset(asset)
    except Exception:
        logger.exception("resolver: criticality recompute failed for new asset")
    return asset


def _prior_ignored(db: Session, tenant_id: int, obs: DiscoveryObservation) -> bool:
    """Has a previous observation for this same host/IP been explicitly ignored?
    If so a later scan must NOT resurrect it as new inventory or re-queue it for
    review — a dismissal has to stick across scans, not just for one run."""
    from sqlalchemy import or_
    conds = []
    if obs.host_name:
        conds.append(func.lower(DiscoveryObservation.host_name) == obs.host_name.lower())
    if obs.ip_address:
        conds.append(DiscoveryObservation.ip_address == obs.ip_address)
    if not conds:
        return False
    q = db.query(DiscoveryObservation.id).filter(
        DiscoveryObservation.tenant_id == tenant_id,
        DiscoveryObservation.resolution == "ignored",
        DiscoveryObservation.id != obs.id,
        or_(*conds),
    )
    return db.query(q.exists()).scalar()


@change_source("discovery")
def _mark_internet_facing(asset: ITAsset) -> None:
    """Assert internet exposure and re-rate criticality so the exposure boost
    lands. An external (outside-in) sighting is proof of a public face; the
    recompute inside _create_from ran BEFORE this flag was set, so it must run
    again here for the internet-facing boost to reach the score.

    BOTH exposure columns are written together — the same contract deep_collect
    follows — because a consumer that reads is_internet_facing first (e.g.
    exploitability._other_linked_assets) never falls through to internet_facing
    (is_internet_facing is NOT NULL, so it's never the sentinel None). Setting
    one and not the other is how the two scores end up disagreeing about the same
    fact."""
    asset.internet_facing = True
    if hasattr(asset, "is_internet_facing"):
        asset.is_internet_facing = True
    try:
        from grc.services.asset_criticality import recompute_for_asset
        recompute_for_asset(asset)
    except Exception:
        logger.exception("resolver: criticality recompute failed for internet-facing asset")


# Docker bridges, loopback and link-local are host-internal plumbing, never a
# device ON the network — so they must NOT be auto-adopted into inventory no
# matter what CIDR is swept. This is exactly what let the box's own docker0
# (172.17.0.1) and a container (172.17.0.2) land as assets #85/#86.
# shortcut: 172.17/16 + 172.18/16 are docker's DEFAULT bridge ranges; a real
# network deliberately using those would also be skipped — upgrade to per-host
# docker-subnet detection (read the scanner's docker0/br-* ifaces) if that comes up.
_NON_INVENTORY_NETS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "169.254.0.0/16", "172.17.0.0/16", "172.18.0.0/16"))


def _is_non_inventory_ip(ip: Optional[str]) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in _NON_INVENTORY_NETS)


def resolve_observation(db: Session, obs: DiscoveryObservation) -> Dict[str, Any]:
    """Resolve one observation. Mutates the observation (and possibly creates or
    updates an asset). Caller commits. Returns a small decision dict."""
    if obs.resolution not in ("pending", "review"):
        return {"action": "skip", "reason": f"already {obs.resolution}"}

    # Never auto-adopt host-internal plumbing (docker/loopback/link-local) — it's
    # not a device on the network. Still recorded as an observation (resolution
    # 'ignored') so a sweep of such a range isn't silently empty.
    if obs.source != "external" and _is_non_inventory_ip(obs.ip_address):
        obs.resolution = "ignored"
        obs.resolved_asset_id = None
        obs.resolution_note = (
            "docker / loopback / link-local address — host-internal plumbing, "
            "not added to inventory")
        return {"action": "ignored", "reason": "non_inventory_ip"}

    tier, candidate_ids = _candidates(db, obs.tenant_id, obs)
    # Link any scanner findings already imported for a just-adopted external host
    # (lazy import avoids a resolver<->deep_collect cycle).
    from .deep_collect import link_orphan_vulns_to_asset

    if len(candidate_ids) == 1:
        asset = db.get(ITAsset, candidate_ids[0])
        if asset is None:  # vanished between query and fetch — treat as no match
            tier, candidate_ids = "", []
        else:
            # A confident match still enriches the known asset even if a sibling
            # host was once ignored — ignore suppresses NEW inventory, not the
            # last-seen update of an asset we already track.
            _merge_into(db, asset, obs)
            # An external sighting proves internet exposure — assert it on the
            # matched asset too, even one first discovered on the internal network.
            if obs.source == "external":
                _mark_internet_facing(asset)
                link_orphan_vulns_to_asset(db, asset)
            obs.resolution = "merged"
            obs.resolved_asset_id = asset.id
            obs.resolution_note = f"matched existing asset #{asset.id} by {tier}"
            return {"action": "merged", "asset_id": asset.id, "tier": tier}

    # Weak outcome (would create or review) — honour a standing dismissal first.
    if _prior_ignored(db, obs.tenant_id, obs):
        obs.resolution = "ignored"
        obs.resolved_asset_id = None
        obs.resolution_note = "auto-dismissed (this host was previously ignored)"
        return {"action": "ignored"}

    if len(candidate_ids) > 1:
        obs.resolution = "review"
        obs.resolved_asset_id = None
        obs.resolution_note = (
            f"ambiguous: {len(candidate_ids)} assets match by {tier} "
            f"({', '.join('#' + str(i) for i in candidate_ids)})"
        )
        return {"action": "review", "candidates": candidate_ids, "tier": tier}

    # EASM carve-out: an external (outside-in) find can never be logged into — we
    # reached it from the public internet, so there is no credential to wait for.
    # Adopt it now as an evidence-only, unmanaged, internet-facing asset instead
    # of parking it in the Connect queue as 'unclaimed' (which asks for a login
    # that can never come). manual_adopt reuses _create_from — including the
    # external-identity record (external_id=fqdn) that makes a re-scan idempotent.
    if obs.source == "external":
        asset = manual_adopt(db, obs)
        _mark_internet_facing(asset)
        # Carry known scanner findings for this host into the new internet-facing
        # asset, so it isn't stuck at 0 findings when a CTEM scope picks it up.
        link_orphan_vulns_to_asset(db, asset)
        obs.resolution_note = (
            f"external attack surface — evidence-only asset #{asset.id} (internet-facing)")
        return {"action": "created", "asset_id": asset.id, "external": True}

    # No match, nothing ignored. A swept host is taken into inventory DIRECTLY as
    # an uncredential (evidence-only, surface) asset — no credential required. The
    # owner's model: finding a device on the managed network IS owning it; the
    # login later just ADDS depth (uncredential → credential), it isn't the gate
    # for the device to exist. This replaces the old 'unclaimed'/Waiting-to-connect
    # park. Idempotent: a re-sweep of the same host matches the row created here
    # (hostname/MAC/IP tiers above) and merges instead of duplicating.
    #
    # Category: _create_from stamps origin_source='network_sweep'; manual_adopt
    # sets discovery_state='unmanaged' (surface). That pair derives scan_mode
    # ='uncredential' in the API (see assets_router._scan_mode). A later
    # credentialed collect flips discovery_state='managed' → scan_mode='credential'.
    asset = manual_adopt(db, obs)
    cls = _classification(obs)
    dt = cls.get("device_type")
    identified = bool(dt and dt not in ("host", "unknown", None)
                      and (cls.get("confidence") or 0) >= 0.7)
    obs.resolution_note = (
        f"identified as {dt} via {', '.join(cls.get('evidence') or [])} — "
        f"added to inventory (uncredential); connect a credential to deep-scan"
        if identified else
        "found on the network — added to inventory (uncredential); "
        "connect a credential to deep-scan"
    )
    return {"action": "created", "asset_id": asset.id, "uncredential": True,
            "identified": identified}


# ── Operator-driven resolution (the Inbox actions) ──────────────────────────
# The auto-resolver leaves ambiguous observations in 'review'. These are the
# explicit decisions a human makes from the inbox; the caller commits.

def manual_adopt(db: Session, obs: DiscoveryObservation) -> ITAsset:
    """Operator explicitly adopts a device we cannot log into (printer / switch /
    IoT) as an UNMANAGED, evidence-only asset — IP + MAC + vendor + fingerprint,
    no authenticated deep-collect. Flagged unmanaged so the inventory clearly
    distinguishes it from a fully-profiled, credentialed host."""
    asset = _create_from(db, obs.tenant_id, obs)
    try:
        asset.discovery_state = "unmanaged"
    except Exception:  # column may not exist on older schemas — best-effort flag
        pass
    obs.resolution = "created"
    obs.resolved_asset_id = asset.id
    obs.resolution_note = f"operator adopted as unmanaged (evidence-only) asset #{asset.id}"
    return asset


def manual_merge(db: Session, obs: DiscoveryObservation, asset: ITAsset) -> None:
    """Operator says 'this is that existing asset' — merge into their choice."""
    _merge_into(db, asset, obs)
    obs.resolution = "merged"
    obs.resolved_asset_id = asset.id
    obs.resolution_note = f"operator merged into asset #{asset.id}"


def manual_ignore(db: Session, obs: DiscoveryObservation) -> None:
    """Operator says 'not an asset I care about' — dismiss it. The evidence row
    stays (so it isn't rediscovered as new every scan) but produces no asset."""
    obs.resolution = "ignored"
    obs.resolved_asset_id = None
    obs.resolution_note = "operator dismissed"


def _ingest_probed_ai(db: Session, obs: DiscoveryObservation) -> Optional[ITAsset]:
    """Hand the sweep's AI probe items (surface_scan.ai_services) to ai_inventory for
    the asset this observation resolved to. Best-effort, own savepoint; re-checks
    the tenant switch so a run started before it was turned off ingests nothing.
    Returns the asset when it ingested, so the caller syncs findings after its commit."""
    fp = _obj(obs).get("fingerprint")
    se = fp.get("surface_scan") if isinstance(fp, dict) else None
    items = se.get("ai_services") if isinstance(se, dict) else None
    if not items:
        return None
    try:
        from grc.modules.ai_inventory.service import ingest_ai_items
    except ImportError:
        return None
    try:
        from .ai_probe import ai_discovery_on
        if not ai_discovery_on(db, obs.tenant_id):
            return None
        asset = db.get(ITAsset, obs.resolved_asset_id)
        if asset is None:
            return None
        with db.begin_nested():
            ingest_ai_items(db, asset, items, "probe")
        return asset
    except Exception:  # noqa: BLE001 — AI ingest must never fail the resolve
        logger.info("resolver: AI probe ingest failed for observation %s", obs.id, exc_info=True)
        return None


def resolve_run(db: Session, run_id: int) -> Dict[str, int]:
    """Resolve every pending observation for a run. Confident matches are
    applied automatically; ambiguous ones are left in 'review'. Updates the
    run's assets_new / assets_updated counters. Commits. Returns the tally."""
    run = db.get(DiscoveryRun, run_id)
    if run is None:
        raise ValueError(f"discovery run {run_id} not found")

    pending = db.query(DiscoveryObservation).filter(
        DiscoveryObservation.run_id == run_id,
        DiscoveryObservation.resolution == "pending",
    ).order_by(DiscoveryObservation.id).all()

    created = updated = review = ignored = unclaimed = 0
    ai_hosts: Dict[int, ITAsset] = {}
    for obs in pending:
        try:
            # Savepoint per observation: a failure resolving one host rolls back
            # only that host's work, never the assets already created/merged for
            # earlier observations in this run.
            with db.begin_nested():
                decision = resolve_observation(db, obs)
        except Exception:
            logger.exception("resolver: observation %s failed", obs.id)
            continue
        if obs.resolved_asset_id:
            ai_host = _ingest_probed_ai(db, obs)
            if ai_host is not None:
                ai_hosts[ai_host.id] = ai_host
        action = decision["action"]
        if action == "created":
            created += 1
        elif action == "merged":
            updated += 1
        elif action == "review":
            review += 1
        elif action == "ignored":
            ignored += 1
        elif action == "unclaimed":
            unclaimed += 1
        db.flush()  # so same-run duplicates of a host see the row we just created

    run = db.get(DiscoveryRun, run_id)
    # assets_new counts rows that actually entered inventory. Both a network sweep
    # (CIDR) and an external (EASM) run now increment it: an unmatched swept host
    # is taken into inventory directly as an uncredential asset — no login to wait
    # for — exactly as an outside-in EASM find is. A credential later adds depth,
    # it is not the gate for the asset to exist.
    run.assets_new = (run.assets_new or 0) + created
    run.assets_updated = (run.assets_updated or 0) + updated
    db.commit()
    if ai_hosts:  # findings may commit, so they run only after the run's own commit
        from grc.modules.ai_inventory.service import sync_after_commit
        sync_after_commit(db, ai_hosts.values())
    return {"created": created, "updated": updated, "review": review,
            "ignored": ignored, "unclaimed": unclaimed}
