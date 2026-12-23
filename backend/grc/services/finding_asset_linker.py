"""Backfill — link scanner findings to the assets they were found on, by host.

Nessus stamps every finding with ``affected_host`` (the host it was detected on)
and, separately, creates asset rows carrying ``host_name`` / ``ip_address`` /
``fqdn``. The live sync links the two ONLY when a per-connection ``link_assets``
toggle is on AND the host resolved to an asset in the very same pass — so
historically-imported findings routinely sit UNLINKED. An unlinked finding is
not cosmetic: the per-host score reads its internet-exposure as 0/10 and its
asset-criticality as "assumed medium", and a CTEM scope (which resolves through
asset links) can't see it at all. That is the single biggest reason the data
looks thin.

This service closes the gap independently of the sync: match a finding's
``affected_host`` to an asset by its identity fields and create the link.

Matching, most-specific first, and NEVER a guess:
  1. EXACT on a clean identity field (host_name / ip / fqdn / name).
  2. NESSUS-ID RECOMPUTE — Nessus stores ``affected_host`` as a one-way hash of
     the host (``nessus-<sha>``), matched to the asset's ``external_asset_id``.
     When the asset that minted that id is deleted and a DIFFERENT asset now
     represents the same host, the hash points nowhere and can't be reversed. So
     we recompute that hash from each LIVE asset's name/ip and match on it — the
     only re-association possible without storing the raw host on the finding.
  3. Guarded substring on the display name (so "DESKTOP-CE3EFJB" still matches an
     asset named "PostgreSQL 18 @ DESKTOP-CE3EFJB").

Two hosts can genuinely share a name/ip, so any identity claimed by more than one
asset is AMBIGUOUS and is refused outright — a finding is never attached to
whichever box sorted first. Idempotent (one link per vuln×asset, guarded by the
unique index and an explicit existence check); the caller owns the commit unless
``commit=True``.
"""

from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session
from grc.services.asset_change_log import change_source

# A host token shorter than this is too ambiguous for the substring fallback
# ("db", "01") — exact-match only below it.
_MIN_FALLBACK_LEN = 4

# Sentinel for an identity claimed by 2+ assets — the matcher refuses it.
_AMBIGUOUS = object()


def _norm(v: Optional[str]) -> Optional[str]:
    return v.strip().lower() if isinstance(v, str) and v.strip() else None


def _norm_mac(v: Optional[str]) -> Optional[str]:
    """MAC -> lowercase hex only (strip :-. separators), or None if it isn't a full
    MAC. Lets 90:CC:DF:1C:C6:90 match 90-cc-df-1c-c6-90 or a bare-hex form."""
    if not isinstance(v, str):
        return None
    h = "".join(ch for ch in v.lower() if ch in "0123456789abcdef")
    return h if len(h) >= 12 else None


def _looks_like_ip(s: str) -> bool:
    """True for an IPv4 dotted-quad or an IPv6-ish literal. Deliberately loose —
    it only gates which tokens we're willing to LEARN as an asset alias, so a
    false negative just skips a learn, never a wrong link."""
    parts = s.split(".")
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return True
    return ":" in s


def _iter_asset_ips(ip_address: Optional[str], known_ips: Any) -> List[str]:
    """Every normalized IP an asset answers on: its primary ``ip_address`` plus
    every entry in ``known_ips`` (multi-NIC / DHCP history). Deduped, order-stable,
    blanks dropped. Tolerates ``known_ips`` being None, a JSON list, or a stray
    string — so a legacy row (NULL) and a hand-seeded row both behave."""
    vals: List[Any] = [ip_address]
    if isinstance(known_ips, (list, tuple)):
        vals.extend(known_ips)
    elif isinstance(known_ips, str):
        vals.append(known_ips)
    out: List[str] = []
    seen: Set[str] = set()
    for v in vals:
        n = _norm(v)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _finding_ip(host: Optional[str], host_identity: Any) -> Optional[str]:
    """The bare IP a finding was taken at, if any — from its ``host_identity``
    ({ip, ip_address}) or an IP-literal ``affected_host``. Used only to TEACH the
    matched asset a new address; returns None for name-only hosts (nothing to
    learn)."""
    hi = host_identity if isinstance(host_identity, dict) else {}
    for cand in (hi.get("ip"), hi.get("ip_address"), host):
        n = _norm(cand)
        if n and _looks_like_ip(n):
            return n
    return None


def _nessus_ids_for(host_name: Optional[str], ip: Optional[str], tenant_id: int) -> Set[str]:
    """Every ``nessus-<hash>`` id a Nessus finding scanned on THIS asset could
    carry. Mirrors ``NessusTransformer._stable_asset_id`` (key = name-or-ip),
    computing BOTH the name-keyed and ip-keyed variants (a scan with no resolved
    name keys on ip). Degrades to empty if the transformer can't be imported, so
    this optional path never crashes the backfill."""
    ids: Set[str] = set()
    try:
        from ..modules.integrations.adapters.nessus_transformer import NessusTransformer
        sid = NessusTransformer._stable_asset_id
    except Exception:  # noqa: BLE001 — recompute is best-effort enrichment
        return ids
    hn = (host_name or "").strip()
    ip_ = (ip or "").strip()
    if hn:
        ids.add(sid(hn, ip_, tenant_id))
    if ip_:
        ids.add(sid("", ip_, tenant_id))
    return {i.lower() for i in ids if i}


def _index_put(idx: Dict[str, Any], key: Optional[str], asset_id: int) -> None:
    """Map identity->asset, flipping it to AMBIGUOUS if a DIFFERENT asset already
    claims it (two hosts can share a name/ip — we must not pick one)."""
    if not key:
        return
    if key in idx and idx[key] != asset_id:
        idx[key] = _AMBIGUOUS
    else:
        idx.setdefault(key, asset_id)


def _build_asset_index(
    db: Session, tenant_id: int
) -> Tuple[Dict[str, Any], List[Tuple[str, int]], Dict[str, Set[int]], int]:
    """(exact identity -> asset_id|AMBIGUOUS, [(name, asset_id)],
        nessus_id -> {asset_ids}, asset_count)."""
    from ..models import ITAsset
    exact: Dict[str, Any] = {}
    names: List[Tuple[str, int]] = []
    nessus: Dict[str, Set[int]] = {}
    rows = db.query(
        ITAsset.id, ITAsset.host_name, ITAsset.name, ITAsset.ip_address, ITAsset.fqdn,
        ITAsset.known_ips, ITAsset.primary_mac,
    ).filter(ITAsset.tenant_id == tenant_id).order_by(ITAsset.id.asc()).all()
    for a in rows:
        ips = _iter_asset_ips(a.ip_address, a.known_ips)
        for ident in (a.host_name, a.fqdn, *ips):
            _index_put(exact, _norm(ident), a.id)
        mac = _norm_mac(a.primary_mac)
        if mac:
            _index_put(exact, "mac:" + mac, a.id)
        n = _norm(a.name)
        if n:
            _index_put(exact, n, a.id)
            names.append((n, a.id))
        for ip in (ips or [None]):
            for sid in _nessus_ids_for(a.host_name, ip, tenant_id):
                nessus.setdefault(sid, set()).add(a.id)
    return exact, names, nessus, len(rows)


def _match(host: str, exact: Dict[str, Any], names: List[Tuple[str, int]],
           nessus: Dict[str, Set[int]]) -> Tuple[Optional[int], str]:
    """(asset_id, reason). reason: exact | nessus | name | ambiguous | none.
    2+ candidate assets always returns (None, "ambiguous") — never a guess."""
    aid = exact.get(host)
    if aid is _AMBIGUOUS:
        return None, "ambiguous"
    if aid is not None:
        return aid, "exact"
    if host.startswith("nessus-"):
        cands = nessus.get(host)
        if cands:
            return (next(iter(cands)), "nessus") if len(cands) == 1 else (None, "ambiguous")
    if len(host) >= _MIN_FALLBACK_LEN:
        hits = {asset_id for name, asset_id in names if host in name}
        if len(hits) == 1:
            return next(iter(hits)), "name"
        if len(hits) > 1:
            return None, "ambiguous"
    return None, "none"


def _match_by_identity(host_identity: Any, exact: Dict[str, Any],
                       names: List[Tuple[str, int]]) -> Tuple[Optional[int], str]:
    """Fallback when ``affected_host`` (the scanner's opaque hash id) didn't
    resolve: match on the finding's REAL ``host_identity`` — the {host_name, ip}
    the sync stamps alongside the hash (see Vulnerability.host_identity). This is
    the single biggest reason findings sit unlinked: the hash no longer maps to
    an asset, but the real host is right there on the finding. Same never-guess
    rule — an identity claimed by 2+ assets returns (None, 'ambiguous')."""
    if not isinstance(host_identity, dict):
        return None, "none"
    # MAC first — the one identity that never changes with the network.
    mac = _norm_mac(host_identity.get("mac"))
    if mac:
        aid = exact.get("mac:" + mac)
        if aid is _AMBIGUOUS:
            return None, "ambiguous"
        if aid is not None:
            return aid, "identity_mac"
    for raw in (host_identity.get("host_name"), host_identity.get("ip"),
                host_identity.get("ip_address"), host_identity.get("fqdn")):
        n = _norm(raw)
        if not n:
            continue
        aid = exact.get(n)
        if aid is _AMBIGUOUS:
            return None, "ambiguous"
        if aid is not None:
            return aid, "identity"
    hn = _norm(host_identity.get("host_name"))
    if hn and len(hn) >= _MIN_FALLBACK_LEN:
        hits = {asset_id for name, asset_id in names if hn in name or name in hn}
        if len(hits) == 1:
            return next(iter(hits)), "identity_name"
        if len(hits) > 1:
            return None, "ambiguous"
    return None, "none"


def _build_apex_context(db: Session, tenant_id: int):
    """(ip -> {asset_ids}, apex_domain -> apex_asset_id, asset_id -> apex_domain).
    Lets a machine-level (IP-only) finding that is AMBIGUOUS across several
    subdomains of ONE apex attach to that apex asset (the shared machine) instead
    of being refused. Degrades to empty maps if the apex helper can't be
    imported, so this optional path never breaks the backfill."""
    try:
        from ..modules.asset_discovery.services.domain_hierarchy import registrable_domain
    except Exception:  # noqa: BLE001 — optional enrichment
        return {}, {}, {}
    from ..models import ITAsset
    ip_assets: Dict[str, Set[int]] = {}
    apex_asset: Dict[str, int] = {}
    asset_apex: Dict[int, str] = {}
    rows = db.query(
        ITAsset.id, ITAsset.host_name, ITAsset.name, ITAsset.ip_address, ITAsset.fqdn,
        ITAsset.known_ips,
    ).filter(ITAsset.tenant_id == tenant_id).all()
    for a in rows:
        for ip in _iter_asset_ips(a.ip_address, a.known_ips):
            ip_assets.setdefault(ip, set()).add(a.id)
        dns = _norm(a.fqdn) or _norm(a.host_name) or _norm(a.name)
        if not dns:
            continue
        apex = registrable_domain(dns)
        if not apex:
            continue
        asset_apex[a.id] = apex
        if apex == dns:                 # this asset IS the apex (registrable domain)
            apex_asset.setdefault(apex, a.id)
    return ip_assets, apex_asset, asset_apex


def _apex_for_shared_ip(ip: Optional[str], ip_assets: Dict[str, Set[int]],
                        apex_asset: Dict[str, int], asset_apex: Dict[int, str]) -> Optional[int]:
    """When ``ip`` is shared by 2+ assets that are ALL subdomains of one apex, and
    that apex is itself an asset, return the apex asset id — an IP-only finding on
    that shared machine belongs to the machine (the apex). Returns None when the
    sharers span different domains (genuinely ambiguous — keep refusing)."""
    ids = ip_assets.get(ip or "") or set()
    if len(ids) < 2:
        return None
    apexes = {asset_apex.get(i) for i in ids}
    apexes.discard(None)
    if len(apexes) == 1:
        return apex_asset.get(next(iter(apexes)))
    return None


@change_source("scan")
def backfill_host_links(db: Session, tenant_id: int, *, commit: bool = False,
                        assign_unmatched_to_asset_id: Optional[int] = None) -> Dict[str, Any]:
    """Link every unlinked finding to the asset its ``affected_host`` names.

    Returns a report: assets seen, findings carrying a host, matched, newly
    linked vs already linked, unmatched (no asset), ambiguous (2+ candidate
    assets — refused), and assigned-unmatched.

    ``assign_unmatched_to_asset_id`` is the human-in-the-loop escape hatch for
    findings whose host matches NO asset (the opaque-Nessus-key case): the
    operator names the asset those findings belong to and they are linked there
    with ``link_source=manual_bulk``. It applies to UNMATCHED findings only —
    AMBIGUOUS ones (a host shared by 2+ assets) are left for a per-finding human
    decision, never blanket-assigned. The target must be a real asset in this
    tenant or it is ignored (never links to a stranger)."""
    from ..models import Vulnerability, VulnerabilityAssetLink, ITAsset
    exact, names, nessus, n_assets = _build_asset_index(db, tenant_id)
    ip_assets, apex_asset, asset_apex = _build_apex_context(db, tenant_id)
    report: Dict[str, Any] = {
        "assets": n_assets, "findings_with_host": 0, "matched": 0,
        "matched_via_identity": 0, "apex_routed": 0, "newly_linked": 0,
        "already_linked": 0, "unmatched": 0, "ambiguous": 0, "assigned_unmatched": 0,
        "ips_learned": 0,
    }
    # asset_id -> IPs seen on findings we linked to it that it didn't already
    # list. Applied after the loop so a matched scan (or a one-time manual assign)
    # teaches the asset that address — the next sync links it with no human touch.
    learned: Dict[int, Set[str]] = {}
    touched: Set[int] = set()  # assets that got a newly linked finding
    if not exact and not nessus:
        return report

    # Validate the override target belongs to this tenant before trusting it.
    override_id = None
    if assign_unmatched_to_asset_id is not None:
        ok = db.query(ITAsset.id).filter(
            ITAsset.id == assign_unmatched_to_asset_id,
            ITAsset.tenant_id == tenant_id,
        ).first()
        override_id = assign_unmatched_to_asset_id if ok else None

    from sqlalchemy import or_
    findings = db.query(
        Vulnerability.id, Vulnerability.affected_host, Vulnerability.host_identity
    ).filter(
        Vulnerability.tenant_id == tenant_id,
        or_(Vulnerability.affected_host.isnot(None),
            Vulnerability.host_identity.isnot(None)),
    ).all()
    for f in findings:
        host = _norm(f.affected_host)
        asset_id, reason = None, "none"
        if host:
            report["findings_with_host"] += 1
            asset_id, reason = _match(host, exact, names, nessus)
        # The scanner's affected_host is often an opaque hash that no longer maps
        # to an asset — fall back to the finding's REAL host_identity.
        if asset_id is None and reason != "ambiguous":
            aid2, reason2 = _match_by_identity(f.host_identity, exact, names)
            if aid2 is not None:
                asset_id, reason = aid2, reason2
            elif reason2 == "ambiguous":
                reason = "ambiguous"
        # #2 — a machine-level (IP-only) finding whose IP is shared by several
        # subdomains of ONE apex attaches to that apex (the machine), rather than
        # being refused. Mixed-domain shared IPs stay ambiguous.
        if asset_id is None and reason == "ambiguous":
            hi = f.host_identity if isinstance(f.host_identity, dict) else {}
            for ipc in (host, _norm(hi.get("ip")), _norm(hi.get("ip_address"))):
                apx = _apex_for_shared_ip(ipc, ip_assets, apex_asset, asset_apex)
                if apx is not None:
                    asset_id, reason = apx, "apex_shared_ip"
                    break
        if asset_id is None:
            if reason == "ambiguous":
                report["ambiguous"] += 1
                continue                       # 2+ candidate hosts — never guess
            report["unmatched"] += 1
            if override_id is None:
                continue
            asset_id, source = override_id, "manual_bulk"
            report["assigned_unmatched"] += 1
        else:
            report["matched"] += 1
            if reason in ("identity", "identity_name"):
                report["matched_via_identity"] += 1
            if reason == "apex_shared_ip":
                report["apex_routed"] += 1
            source = ("apex_shared_ip" if reason == "apex_shared_ip"
                      else "identity_match" if reason in ("identity", "identity_name")
                      else "host_match")
        exists = db.query(VulnerabilityAssetLink.id).filter(
            VulnerabilityAssetLink.vulnerability_id == f.id,
            VulnerabilityAssetLink.asset_id == asset_id,
        ).first()
        # Also skip if a link for this (vuln, asset) is already PENDING in this
        # session — e.g. the scanner already linked this apex by shared IP earlier
        # in the same sync txn. Without this, both flush together and collide on
        # uq_vuln_asset_link (a vuln on a shared IP hits the apex + subdomains).
        pending_dup = any(
            isinstance(o, VulnerabilityAssetLink)
            and o.vulnerability_id == f.id and o.asset_id == asset_id
            for o in db.new
        )
        if exists or pending_dup:
            report["already_linked"] += 1
            continue
        db.add(VulnerabilityAssetLink(
            vulnerability_id=f.id, asset_id=asset_id,
            notes=("Bulk-assigned to this asset by an operator (orphaned scanner host)"
                   if source == "manual_bulk"
                   else "Auto-linked by host match (backfill)"),
            link_source=source, auto_linked=True,
        ))
        report["newly_linked"] += 1
        touched.add(asset_id)
        # Teach the asset the address this finding was taken at. Matching by name
        # (or a manual assign) onto a machine whose IP has since moved records the
        # new IP, so future IP-only findings on it link with no human step.
        fip = _finding_ip(host, f.host_identity)
        if fip:
            learned.setdefault(asset_id, set()).add(fip)

    # Fold learned addresses into each asset's known_ips (dedup against what it
    # already answers on). One extra query per taught asset, only when something
    # new was seen — so a steady state does zero writes here.
    if learned:
        from ..models import ITAsset
        for aid, ips in learned.items():
            a = db.get(ITAsset, aid)
            if a is None:
                continue
            current = _iter_asset_ips(a.ip_address, a.known_ips)
            merged = current + [ip for ip in sorted(ips) if ip not in current]
            if len(merged) != len(current):
                a.known_ips = merged
                report["ips_learned"] += len(merged) - len(current)

    # a finding held for a host now linked to an asset that already has the same CVE (from CAIVA or another
    # scanner): one finding per asset + CVE (services/same_finding.py)
    if touched:
        from . import same_finding
        db.flush()
        report["merged"] = sum(same_finding.merge_asset(db, tenant_id, aid) for aid in touched)
    if commit:
        db.commit()
    return report
