"""Connector telemetry as a risk dimension (docs/interactive/RISK-TELEMETRY.md).

What connected platforms (EDR, SIEM, identity, pentest, CMDB, EASM) already STORE becomes risk factors
on each asset, a tenant-weighted "telemetry" dimension of the asset score, and so of the overall posture.

Rules this module keeps:
  * Read-only consumer. It never touches providers, adapters, the registry or sync code. It reads by
    CATEGORY (registry + IntegrationConnection.category) and by a normalised record shape, never by
    provider name, so a provider added later feeds the score with no change here.
  * Missing telemetry is "not measured", never "safe": an unmeasured factor leaves the score alone.
  * Telemetry older than the category's freshness window is "stale": shown, not counted.
  * No telemetry at all -> the asset's score is exactly what it was before this module existed.
  * Matching a record to an asset uses the connector framework's own matcher (_match_ci_asset).
"""
from __future__ import annotations

import ipaddress
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .custom_fields import CUSTOM_PREFIX, MAX_CUSTOM_FACTORS, _flag, _num, custom_factor_defs, rule_score, template_field, validate_custom

SEV_POINTS = {"critical": 10.0, "high": 5.0, "medium": 2.0, "low": 1.0, "info": 0.0}
POINTS_CAP = 20.0          # severity points at which a factor is at its maximum (e.g. 2 critical, or 4 high)
MAX_LOOKBACK_DAYS = 365    # nothing older is read at all
logger = logging.getLogger(__name__)
MAX_HISTORY_ROWS = 2000    # shortcut: newest sync runs read per request; add a rolled-up telemetry table if a tenant outgrows it
BAD_AGENT = {"missing", "stale", "offline", "inactive", "disconnected", "unhealthy", "not_installed", "uninstalled"}
RETIRED = {"retired", "decommissioned", "disposed", "end_of_life", "eol"}
DIMENSION_LABEL = "Connector telemetry"
DEFAULT_DIMENSION_WEIGHT = 30.0   # % of the headroom left to 100 that telemetry takes when every switched-on factor is at its maximum

# factor kinds: "severity" = severity points of the matching records; "flag:<field>" = a record field; "attr" = read off the asset
CATALOG: Dict[str, Dict[str, Any]] = {
    "edr": {"label": "Endpoint / EDR", "weight": 30, "fresh_days": 7, "factors": {
        "detections":   {"label": "Active detections", "weight": 60, "kind": "severity", "source": "events[].severity",
                         "points": "critical 10 · high 5 · medium 2 · low 1, capped at 20"},
        "agent_health": {"label": "EDR agent missing or stale", "weight": 25, "kind": "flag:agent_status", "source": "devices[].agent_status",
                         "points": "missing / stale / offline = full, healthy = 0"},
        "isolation":    {"label": "Host isolated by EDR", "weight": 15, "kind": "flag:isolated", "source": "devices[].isolated",
                         "points": "isolated = full, not isolated = 0"},
        # Off by default: an internal host no connected EDR reports (and no EDR running on it per the host agent).
        "no_edr":       {"label": "No EDR reports this host", "weight": 60, "kind": "attr", "enabled": False,
                         "source": "asset.platform_properties.connector_<edr> / security_products.edr_xdr",
                         "points": "active internal host, an EDR connector is connected, none covers it = full · covered = 0"},
    }},
    "siem": {"label": "SIEM", "weight": 20, "fresh_days": 7, "factors": {
        "alerts": {"label": "Alerts on the host", "weight": 100, "kind": "severity", "source": "events[].severity",
                   "points": "critical 10 · high 5 · medium 2 · low 1, capped at 20"},
    }},
    "identity": {"label": "Identity", "weight": 15, "fresh_days": 14, "factors": {
        "risky_signins":     {"label": "Risky sign-ins to the host", "weight": 50, "kind": "severity", "source": "events[].severity",
                              "points": "critical 10 · high 5 · medium 2 · low 1, capped at 20"},
        "privileged_logons": {"label": "Privileged accounts logging in", "weight": 25, "kind": "flag:privileged", "source": "events[].privileged",
                              "points": "1 account = half, 2 or more = full"},
        "mfa_gap":           {"label": "Sign-ins without MFA", "weight": 25, "kind": "flag:mfa", "source": "events[].mfa",
                              "points": "any sign-in without MFA = full"},
    }},
    "pentest": {"label": "Penetration test", "weight": 25, "fresh_days": 90, "factors": {
        "confirmed_exploits": {"label": "Confirmed-exploitable findings", "weight": 100, "kind": "any", "source": "exploits[]",
                               "points": "any confirmed exploit = full"},
    }},
    "cmdb": {"label": "CMDB", "weight": 10, "fresh_days": 30, "factors": {
        "unregistered": {"label": "Not registered in the CMDB", "weight": 60, "kind": "attr", "source": "asset.platform_properties.cmdb",
                         "points": "no configuration item for the asset = full"},
        "lifecycle":    {"label": "Retired in the CMDB but still live", "weight": 40, "kind": "attr", "source": "asset.platform_properties.cmdb.<provider>.status",
                         "points": "retired / decommissioned = full"},
    }},
    # AI Discovery (modules/ai_inventory): an AI child reads its own item, a host the riskiest of its items.
    "ai": {"label": "AI discovery", "weight": 20, "fresh_days": 7, "factors": {
        "exposure":         {"label": "AI runtime exposed on the network", "weight": 23, "kind": "attr", "source": "asset.platform_properties.ai(_rollup).factor_scores.exposure",
                             "points": "non-loopback bind on an AI API port = full, loopback only = 0"},
        "approval":         {"label": "AI tool not approved", "weight": 18, "kind": "attr", "source": "asset.platform_properties.ai(_rollup).factor_scores.approval",
                             "points": "rejected = full · unreviewed 60% · approved with conditions 30% · approved = 0"},
        "mcp_capability":   {"label": "AI agent tools (MCP) on the host", "weight": 13, "kind": "attr", "source": "asset.platform_properties.ai(_rollup).factor_scores.mcp_capability",
                             "points": "shell / file-system MCP server = full, other MCP servers = half"},
        "model_source":     {"label": "Locally stored models of unvetted origin", "weight": 9, "kind": "attr", "source": "asset.platform_properties.ai(_rollup).factor_scores.model_source",
                             "points": "community / hub model = full, other local models = half"},
        "secrets_exposure": {"label": "Data leaving through AI", "weight": 13, "kind": "attr", "source": "asset.platform_properties.ai(_rollup).factor_scores.secrets_exposure",
                             "points": "unauthenticated AI API on the network = full, cloud AI app = half"},
        "assessment":       {"label": "AI system criticality (approved assessment)", "weight": 14, "kind": "attr", "source": "asset.platform_properties.ai(_rollup).factor_scores.assessment",
                             "points": "mission-critical = full · high 75% · moderate 50% · low 25% · not assessed = not measured"},
        "evaluation":       {"label": "LLM failed its evaluation gate", "weight": 10, "kind": "attr", "source": "asset.platform_properties.ai(_rollup).factor_scores.evaluation",
                             "points": "bias / toxicity gate failed = full · other gate failed 60% · passed = 0 · never evaluated = not measured"},
    }},
    # What the CAIVA agent / credentialed scan reads on the host itself (Get-MpComputerStatus,
    # SecurityCenter2, EDR service state): no connector needed.
    "endpoint": {"label": "Endpoint protection (host read)", "weight": 30, "fresh_days": 14, "factors": {
        "av_off":          {"label": "No active antivirus", "weight": 40, "kind": "attr", "source": "asset.platform_properties.defender / security_products.antivirus",
                            "points": "no enabled antivirus = full"},
        "realtime_off":    {"label": "Defender real-time protection off", "weight": 30, "kind": "attr", "source": "asset.platform_properties.defender.realtime_protection",
                            "points": "off = full"},
        "signatures_old":  {"label": "Antivirus definitions out of date", "weight": 15, "kind": "attr", "source": "asset.platform_properties.defender.signature_age_days",
                            "points": "1 day or less = 0, rising to full at 14 days"},
        "tamper_off":      {"label": "Defender tamper protection off", "weight": 10, "kind": "attr", "source": "asset.platform_properties.defender.tamper_protected",
                            "points": "off = full"},
        "edr_stopped":     {"label": "Installed EDR agent not running", "weight": 25, "kind": "attr", "source": "asset.platform_properties.security_products.edr_xdr",
                            "points": "any installed EDR stopped = full"},
    }},
    # Off by default: the outside-in model already scores TLS and transport for external assets, so
    # switching this on counts them a second time. The tenant may still choose to.
    "easm_source": {"label": "EASM", "weight": 10, "fresh_days": 30, "enabled": False, "factors": {
        "tls_expired": {"label": "Expired TLS certificate", "weight": 60, "kind": "attr", "source": "asset.platform_properties.external_probe.tls_expired",
                        "points": "expired = full"},
        "no_https":    {"label": "Live service without HTTPS", "weight": 40, "kind": "attr", "source": "asset.platform_properties.external_probe.https_available",
                        "points": "live and no HTTPS = full"},
    }},
}
# Categories that are not asset telemetry: vulnerability scanners are already the "vuln" dimension (no double count).
NOT_TELEMETRY = {"ticketing", "collab", "transcribe", "vuln_scanner", "cloud", "compliance"}
_GENERIC_FACTORS = {"alerts": {"label": "Alerts on the host", "weight": 100, "kind": "severity", "source": "events[].severity",
                               "points": "critical 10 · high 5 · medium 2 · low 1, capped at 20"}}


def _rule_words(fdef) -> str:
    """The scoring rule of a connector field, in plain words."""
    rule = fdef.score or {}
    if fdef.type == "date" and "older_than_days" in rule:
        return f"older than {rule['older_than_days']} days = full weight"
    if fdef.type == "date":
        when = f"older than {rule['days']:g} days" if rule.get("days") else "date passed"
        return f"{when} = {round(float(rule.get('past', 1)) * 100)}% of the weight"
    if fdef.type == "number":
        return f"{rule.get('lo')} = 0 → {rule.get('hi')} = full weight"
    return " · ".join(f"{k} {round(float(v) * 100)}%" for k, v in rule.items())


def field_factor_key(provider: str, key: str) -> str:
    return f"{provider}__{key}"


def catalog() -> Dict[str, Dict[str, Any]]:
    """The static catalog, a generic "alerts" entry for any category the registry gains later, and one
    factor per scored connector field (ProviderMeta.asset_fields with a `score`): the data a connector
    writes on the asset becomes a factor the tenant can switch on and weight, with no code per field."""
    out = {k: {**v, "factors": dict(v["factors"])} for k, v in CATALOG.items()}
    try:
        from grc.modules.connectors.registry import list_providers
        for p in list_providers():
            if not p.category or p.internal:
                continue
            if p.category in NOT_TELEMETRY:
                if not p.asset_fields:
                    continue
                # not a telemetry feed (its sync runs are never read as records), but its asset fields can score
                out.setdefault(p.category, {"label": p.category.replace("_", " ").title(), "weight": 10, "fresh_days": 7, "factors": {}})
            elif p.category not in out:
                out[p.category] = {"label": p.category.replace("_", " ").title(), "weight": 10, "fresh_days": 7, "factors": dict(_GENERIC_FACTORS)}
            for f in p.asset_fields:
                if f.score:
                    out[p.category]["factors"][field_factor_key(p.provider, f.key)] = {
                        "label": f"{p.label}: {f.label}", "weight": float(f.weight), "kind": "field",
                        "provider": p.provider, "field": f, "source": f"asset.platform_properties.connector_{p.provider}.data.{f.key}",
                        "points": _rule_words(f)}
    except Exception:  # noqa: BLE001 - the registry is optional for scoring
        logger.warning("telemetry catalog: connector fields skipped", exc_info=True)
    return out


def provider_label(key: str) -> str:
    """Display name of a provider key, from the registry (the key itself when unknown)."""
    try:
        from grc.modules.connectors.registry import get_provider_meta
        meta = get_provider_meta(key)
        return meta.label if meta else key
    except Exception:  # noqa: BLE001
        return key


def _providers_by_category() -> Dict[str, List[Dict[str, str]]]:
    out: Dict[str, List[Dict[str, str]]] = {}
    try:
        from grc.modules.connectors.registry import list_providers
        for p in list_providers():
            if not p.internal:
                out.setdefault(p.category, []).append({"provider": p.provider, "label": p.label})
    except Exception:  # noqa: BLE001
        pass
    return out


# ─── Tenant config ─────────────────────────────────────────────────────────────

def default_config(cat: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    cat = cat or catalog()
    return {
        "enabled": True, "weight": DEFAULT_DIMENSION_WEIGHT,
        "categories": {
            ck: {"enabled": bool(c.get("enabled", True)), "weight": float(c["weight"]), "fresh_days": int(c["fresh_days"]),
                 "factors": {fk: {"enabled": bool(f.get("enabled", True)), "weight": float(f["weight"])} for fk, f in c["factors"].items()},
                 "custom_factors": {}, "connectors": {}}
            for ck, c in cat.items()
        },
    }


def validate_config(raw: Any, cat: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Merge a (partial) config over the defaults. Unknown keys and out-of-range values raise ValueError."""
    cat = cat or catalog()
    cfg = default_config(cat)
    if raw is None:
        return cfg
    if not isinstance(raw, dict):
        raise ValueError("config must be an object")
    for k, v in raw.items():
        if k == "enabled":
            cfg["enabled"] = _flag(v, "enabled")
        elif k == "weight":
            cfg["weight"] = _num(v, 0, 100, "weight")
        elif k == "categories":
            if not isinstance(v, dict):
                raise ValueError("categories must be an object")
            for ck, cv in v.items():
                if ck not in cat:
                    raise ValueError(f"unknown category '{ck}'")
                if not isinstance(cv, dict):
                    raise ValueError(f"category '{ck}' must be an object")
                tgt = cfg["categories"][ck]
                for ak, av in cv.items():
                    if ak == "enabled":
                        tgt["enabled"] = _flag(av, f"{ck}.enabled")
                    elif ak == "weight":
                        tgt["weight"] = _num(av, 0, 100, f"{ck}.weight")
                    elif ak == "fresh_days":
                        tgt["fresh_days"] = int(_num(av, 1, MAX_LOOKBACK_DAYS, f"{ck}.fresh_days"))
                    elif ak == "custom_factors":
                        tgt["custom_factors"] = validate_custom(ck, av)
                    elif ak == "connectors":
                        tgt["connectors"] = _validate_connectors(ck, av)
                    elif ak == "factors":
                        if not isinstance(av, dict):
                            raise ValueError(f"{ck}.factors must be an object")
                        for fk, fv in av.items():
                            if fk not in cat[ck]["factors"]:
                                raise ValueError(f"unknown factor '{ck}.{fk}'")
                            if not isinstance(fv, dict):
                                raise ValueError(f"factor '{ck}.{fk}' must be an object")
                            for xk, xv in fv.items():
                                if xk == "enabled":
                                    tgt["factors"][fk]["enabled"] = _flag(xv, f"{ck}.{fk}.enabled")
                                elif xk == "weight":
                                    tgt["factors"][fk]["weight"] = _num(xv, 0, 100, f"{ck}.{fk}.weight")
                                else:
                                    raise ValueError(f"unknown key '{ck}.{fk}.{xk}'")
                    else:
                        raise ValueError(f"unknown key '{ck}.{ak}'")
        else:
            raise ValueError(f"unknown key '{k}'")
    if sum(len(c["custom_factors"]) for c in cfg["categories"].values()) > MAX_CUSTOM_FACTORS:
        raise ValueError(f"at most {MAX_CUSTOM_FACTORS} connector fields can be ticked")
    return cfg


def _validate_connectors(ck: str, raw: Any) -> Dict[str, Dict[str, float]]:
    """One category's per-connector weights: {<registered provider>: {"weight": 0-100}} (missing = 100)."""
    from grc.modules.connectors.registry import get_provider_meta
    if not isinstance(raw, dict):
        raise ValueError(f"{ck}.connectors must be an object")
    out: Dict[str, Dict[str, float]] = {}
    for p, v in raw.items():
        meta = get_provider_meta(str(p))
        if meta is None or meta.internal:
            raise ValueError(f"unknown connector '{ck}.connectors.{p}'")
        if not isinstance(v, dict):
            raise ValueError(f"'{ck}.connectors.{p}' must be an object")
        for xk in v:
            if xk != "weight":
                raise ValueError(f"unknown key '{ck}.connectors.{p}.{xk}'")
        out[str(p)] = {"weight": _num(v.get("weight", 100.0), 0, 100, f"{ck}.connectors.{p}.weight")}
    return out


def resolve_config(db, tenant_id: int) -> Dict[str, Any]:
    """This tenant's telemetry weights: Tenant.settings['risk_telemetry'] over the defaults (the same
    per-tenant settings store the room-scan criticality weights use). A stored key that no longer
    validates falls back to the defaults rather than breaking scoring."""
    from .service import _session_cache
    cache = _session_cache(db)
    ck = ("telemetry_config", tenant_id)
    if ck not in cache:
        raw = None
        try:
            from grc.models import Tenant
            t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
            raw = ((t.settings or {}) if t else {}).get("risk_telemetry")
        except Exception:  # noqa: BLE001 - older schema: defaults
            raw = None
        try:
            cache[ck] = validate_config(_known_only(raw))
        except ValueError:
            cache[ck] = default_config()
    return cache[ck]


def _known_only(raw: Any) -> Any:
    """A stored config without the categories, factors and connectors the catalog no longer has (a connector
    or template field removed since the admin saved), so one stale key drops itself instead of resetting
    every weight the admin set. Saving through the API stays strict (validate_config)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("categories"), dict):
        return raw
    from grc.modules.connectors.registry import get_provider_meta
    cat = catalog()
    cats = {}
    for ck, cv in raw["categories"].items():
        if ck not in cat:
            continue
        if isinstance(cv, dict):
            cv = dict(cv)
            if isinstance(cv.get("factors"), dict):
                cv["factors"] = {fk: fv for fk, fv in cv["factors"].items() if fk in cat[ck]["factors"]}
            if isinstance(cv.get("connectors"), dict):
                cv["connectors"] = {p: v for p, v in cv["connectors"].items()
                                    if (m := get_provider_meta(str(p))) is not None and not m.internal}
            if isinstance(cv.get("custom_factors"), dict):
                cv["custom_factors"] = {fk: fv for fk, fv in cv["custom_factors"].items()
                                        if (hit := template_field(str(fk))) and hit[0].category == ck}
        cats[ck] = cv
    return {**raw, "categories": cats}


# ─── Stored sync data -> normalised records ────────────────────────────────────

def _first(d: Dict[str, Any], *keys: str) -> Any:
    for k in keys:
        v = d.get(k)
        if v not in (None, "", []):
            return v
    return None


def _when(v: Any) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, str) and v:
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
            return (d - d.utcoffset()).replace(tzinfo=None) if d.utcoffset() else d.replace(tzinfo=None)
        except ValueError:
            return None
    return None


def normalise_records(category: str, provider: str, connection_id: int, connection_name: str,
                      sync_metadata: Any, synced_at: Optional[datetime]) -> List[Dict[str, Any]]:
    """One stored sync run (SyncHistory.sync_metadata = the adapter's SyncResult.details) -> flat records.

    Provider-agnostic: every list of objects in the payload is read (today `events` for SIEM / EDR /
    identity and `exploits` for pentest), and well-known field aliases are folded into one shape. A
    record's time is its own timestamp when the provider stores one, else the sync run's completion."""
    out: List[Dict[str, Any]] = []
    if not isinstance(sync_metadata, dict):
        return out
    for kind, rows in sync_metadata.items():
        if not isinstance(rows, list):
            continue
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                continue
            sev = _first(r, "severity")
            out.append({
                "category": category, "provider": provider, "connection_id": connection_id, "connection": connection_name,
                "kind": kind,
                "id": str(_first(r, "id", "source_id", "source_event_id") or f"{kind}-{i}"),
                "title": str(_first(r, "rule", "rule_name", "exploit", "exploit_name", "title", "name") or kind),
                "severity": str(sev).lower() if sev is not None else None,
                "host": _first(r, "host", "hostname", "host_name", "affected_host", "target_host", "device_name", "computer_name"),
                "ip": _first(r, "ip", "ip_address", "affected_ip", "target_ip"),
                "mac": _first(r, "mac", "mac_address"), "serial": _first(r, "serial", "serial_number"),
                "cves": r.get("cves") or r.get("cve_ids") or [],
                "agent_status": (str(r["agent_status"]).lower() if r.get("agent_status") is not None else None),
                "isolated": r.get("isolated") if isinstance(r.get("isolated"), bool) else None,
                "mfa": r.get("mfa") if isinstance(r.get("mfa"), bool) else None,
                "privileged": r.get("privileged") if isinstance(r.get("privileged"), bool) else None,
                "user": _first(r, "user", "username", "account"),
                "observed_at": _when(_first(r, "timestamp", "observed_at", "last_seen")) or synced_at,
            })
    return out


def _is_ip(v: Any) -> bool:
    try:
        ipaddress.ip_address(str(v).strip())
        return True
    except ValueError:
        return False


def match_asset(db, tenant_id: int, rec: Dict[str, Any]):
    """The asset a record is about, by the connector framework's own matcher (serial, MAC, FQDN,
    host name, IP, name: strongest first). No fuzzy matching. A loopback / link-local address is not an
    identity (same rule as the CIS room grouping), so it never matches."""
    from grc.modules.connectors.sync_runner import _match_ci_asset
    from .service import _is_groupable_ip
    host = str(rec.get("host") or "").strip() or None
    ip = str(rec.get("ip") or "").strip() or None
    if host and _is_ip(host):
        ip, host = ip or host, None
    if ip and not _is_groupable_ip(ip):
        ip = None
    ci = SimpleNamespace(serial_number=rec.get("serial") or None, mac_address=rec.get("mac") or None,
                         fqdn=host if host and "." in host else None, host_name=host, ip_address=ip, name=host)
    if not any((ci.serial_number, ci.mac_address, host, ip)):
        return None
    return _match_ci_asset(db, tenant_id, ci)


def load_index(db, tenant_id: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Everything telemetry scoring needs, read once per request: the tenant's telemetry connections, their
    stored sync runs as normalised records, and the asset each record matched."""
    from .service import _session_cache
    cache = _session_cache(db)
    ck = ("telemetry_index", tenant_id)
    if ck in cache:
        return cache[ck]
    from grc.models import IntegrationConnection, SyncHistory
    now = now or datetime.utcnow()
    cats = [c for c in catalog() if c != "easm_source" and c not in NOT_TELEMETRY]
    # Inactive connections are read too: their last telemetry keeps counting until it goes stale.
    conns = db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tenant_id, IntegrationConnection.category.in_(cats),
    ).all()
    by_id = {c.id: c for c in conns}
    records: List[Dict[str, Any]] = []
    if by_id:
        runs = (
            db.query(SyncHistory.connection_id, SyncHistory.completed_at, SyncHistory.started_at, SyncHistory.sync_metadata)
            .filter(SyncHistory.tenant_id == tenant_id, SyncHistory.connection_id.in_(list(by_id)),
                    SyncHistory.status.notin_(["failed", "running"]),
                    SyncHistory.completed_at >= now - timedelta(days=MAX_LOOKBACK_DAYS))
            .order_by(SyncHistory.id.desc()).limit(MAX_HISTORY_ROWS).all()
        )
        seen = set()
        for cid, done, started, meta in runs:   # newest first: a re-pulled record keeps its latest sighting
            c = by_id[cid]
            for rec in normalise_records((c.category or "").lower(), c.integration_type, c.id, c.connection_name, meta, done or started):
                key = (cid, rec["kind"], rec["id"])
                if key not in seen:
                    seen.add(key)
                    records.append(rec)
    matched: Dict[Tuple, Any] = {}
    by_asset: Dict[int, List[Dict[str, Any]]] = {}
    for rec in records:
        ident = (rec.get("serial"), rec.get("mac"), rec.get("host"), rec.get("ip"))
        if ident not in matched:
            a = match_asset(db, tenant_id, rec)
            matched[ident] = (a.id, a.name) if a is not None else None
        hit = matched[ident]
        rec["asset_id"], rec["asset_name"] = hit if hit else (None, None)
        if hit:
            by_asset.setdefault(hit[0], []).append(rec)
    cmdb = [c for c in conns if (c.category or "").lower() == "cmdb"]
    index = {
        "now": now, "records": records, "by_asset": by_asset,
        "connections": [{"id": c.id, "name": c.connection_name, "provider": c.integration_type, "category": (c.category or "").lower(),
                         "status": c.status, "is_active": bool(c.is_active), "last_sync_at": c.last_sync_at} for c in conns],
        "cmdb_synced_at": max((c.last_sync_at for c in cmdb if c.last_sync_at), default=None),
        "cmdb_providers": sorted({c.integration_type for c in cmdb}),
    }
    cache[ck] = index
    return index


# ─── Factors ───────────────────────────────────────────────────────────────────

def factor_records(kind: str, recs: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The records one factor is computed from (also the rows its drill opens)."""
    if kind == "severity":
        return [r for r in recs if r.get("severity") in SEV_POINTS]
    if kind.startswith("flag:"):
        f = kind[5:]
        return [r for r in recs if r.get(f) is not None]
    return list(recs) if kind == "any" else []


def _score_records(kind: str, recs: List[Dict[str, Any]], conn_weights: Optional[Dict[str, float]] = None) -> Tuple[float, str]:
    """(score 0-1, plain-words value) for a factor's records. Severity points are scaled by each record's
    connector weight (missing = 100); the other kinds are scaled by the caller through the factor's strength."""
    n = len(recs)
    if kind == "severity":
        cw = conn_weights or {}
        pts = sum(SEV_POINTS[r["severity"]] * (cw.get(r.get("provider"), 100.0) / 100.0) for r in recs)
        counts = [(s, sum(1 for r in recs if r["severity"] == s)) for s in SEV_POINTS]
        return min(1.0, pts / POINTS_CAP), (", ".join(f"{c} {s}" for s, c in counts if c) or "none")
    if kind == "any":
        return (1.0 if n else 0.0), f"{n} confirmed exploit{'' if n == 1 else 's'}"
    latest = max(recs, key=lambda r: r.get("observed_at") or datetime.min)
    if kind == "flag:agent_status":
        return (1.0 if latest["agent_status"] in BAD_AGENT else 0.0), f"agent {latest['agent_status']}"
    if kind == "flag:isolated":
        return (1.0 if latest["isolated"] else 0.0), ("isolated" if latest["isolated"] else "not isolated")
    if kind == "flag:mfa":
        gap = sum(1 for r in recs if r["mfa"] is False)
        return (1.0 if gap else 0.0), f"{gap} of {n} sign-ins without MFA"
    if kind == "flag:privileged":
        users = {r.get("user") or r["id"] for r in recs if r["privileged"]}
        return min(1.0, len(users) / 2.0), f"{len(users)} privileged account{'' if len(users) == 1 else 's'}"
    return 0.0, ""


def _attr_factor(cat_key: str, fkey: str, asset, index: Dict[str, Any], is_external: bool) -> Optional[Tuple[float, str, Optional[datetime], List[str]]]:
    """Asset-attribute factors (CMDB, EASM): (score, value, observed_at, providers) or None = not measured."""
    pp = getattr(asset, "platform_properties", None)
    pp = pp if isinstance(pp, dict) else {}
    if cat_key == "cmdb":
        markers = {p: m for p, m in (pp.get("cmdb") or {}).items() if isinstance(m, dict) and m.get("ci_id")}
        if fkey == "unregistered":
            # Measurable only when a CMDB connector has synced, and only for hardware identities: the
            # same rule the CMDB push uses (apps, software and external domains are not hardware CIs).
            if not index.get("cmdb_synced_at") or is_external:
                return None
            if not any(getattr(asset, c, None) for c in ("host_name", "ip_address", "primary_mac", "serial_number", "fqdn")):
                return None
            provs = sorted(markers) or list(index.get("cmdb_providers") or [])
            return (0.0, "registered", index["cmdb_synced_at"], provs) if markers else (1.0, "no configuration item", index["cmdb_synced_at"], provs)
        states = {p: str(m.get("status") or m.get("lifecycle") or "").lower() for p, m in markers.items()}
        states = {p: s for p, s in states.items() if s}
        if not states:
            return None   # the CMDB sync does not store a CI status today
        bad = [s for s in states.values() if s in RETIRED]
        return (1.0 if bad else 0.0), (bad[0] if bad else next(iter(states.values()))), index.get("cmdb_synced_at"), sorted(states)
    if cat_key == "easm_source":
        ep = pp.get("external_probe")
        if not isinstance(ep, dict) or not ep.get("probed_at"):
            return None
        at = _when(ep.get("probed_at"))
        if fkey == "tls_expired":
            if ep.get("tls_expired") is None and ep.get("tls_not_after") is None:
                return None
            return (1.0 if ep.get("tls_expired") else 0.0), ("certificate expired" if ep.get("tls_expired") else "certificate valid"), at, ["external probe"]
        live, https = bool(ep.get("live")), bool(ep.get("https_available") or ep.get("scheme") == "https")
        return (1.0 if live and not https else 0.0), ("live without HTTPS" if live and not https else "HTTPS" if https else "not responding"), at, ["external probe"]
    if cat_key == "endpoint":
        return _endpoint_factor(fkey, pp, asset)
    if cat_key == "edr" and fkey == "no_edr":
        return _no_edr_factor(asset, pp, index, is_external)
    if cat_key == "ai":
        blk = pp.get("ai") if isinstance(pp.get("ai"), dict) else pp.get("ai_rollup")
        if not isinstance(blk, dict) or blk.get("status") == "removed":
            return None
        s = (blk.get("factor_scores") or {}).get(fkey)
        if not isinstance(s, (int, float)) or isinstance(s, bool):
            return None
        who = blk.get("riskiest_key") or blk.get("key") or "AI"
        return float(s), f"{who}: {'none' if s <= 0 else 'full' if s >= 1 else f'{s:.0%}'}", _when(blk.get("scored_at")), ["AI discovery"]
    return None


# Windows ships the Defender for Endpoint sensor service (Sense) on every machine; stopped it means
# "not onboarded", not "an EDR that died", so it never counts as a stopped agent.
_BUILTIN_EDR_SERVICES = {"sense"}
_SIG_OK_DAYS, _SIG_BAD_DAYS = 1, 14
# platform_kind / fingerprint device_type / asset_type values that are not an EDR-able host
_NOT_HOST_KINDS = {"database", "network", "cloud", "identity", "cluster", "network_device", "router", "switch", "firewall",
                   "wlc", "access_point", "load_balancer", "printer", "camera", "voip", "ups", "appliance", "iot", "storage"}
_NOT_HOST_TYPES = {"application", "data", "cloud", "third_party", "software", "web", "website", "url", "webapp", "domain"}
_SIG_UNKNOWN_DAYS = 65535  # Defender's "never updated / unknown" value


def _host_data(pp: Dict[str, Any], key: str) -> Optional[Dict[str, Any]]:
    """A host-agent read block's data, only when the read succeeded."""
    blk = pp.get(key)
    return blk.get("data") if isinstance(blk, dict) and blk.get("status") == "discovered" and isinstance(blk.get("data"), dict) else None


def _is_internal_host(asset, pp: Dict[str, Any], is_external: bool) -> bool:
    """An active internal workstation / server: not external / EASM, not tracked software, cloud, data or network gear."""
    if is_external or str(getattr(asset, "status", None) or "active").lower() != "active":
        return False
    if getattr(asset, "parent_asset_id", None) or str(getattr(asset, "asset_role", None) or "").lower() == "application":
        return False
    if str(getattr(asset, "asset_type", None) or "").lower() in _NOT_HOST_TYPES:
        return False
    kinds = {str(getattr(asset, "platform_kind", None) or "").lower(),
             str(((pp.get("fingerprint") or {}) if isinstance(pp.get("fingerprint"), dict) else {}).get("device_type") or "").lower()}
    return not (kinds & _NOT_HOST_KINDS)


def _no_edr_factor(asset, pp: Dict[str, Any], index: Dict[str, Any], is_external: bool) -> Optional[Tuple[float, str, Optional[datetime], List[str]]]:
    """1.0 = an active internal host that no EDR covers, while the tenant has an EDR connector connected.
    Covered = a connected EDR reports it as onboarded and fresh (edr_protection) or the host agent sees an EDR running."""
    from datetime import timezone
    from grc.services.connector_asset import edr_protection
    edrs = sorted({c["provider"] for c in index.get("connections") or []
                   if c.get("category") == "edr" and c.get("is_active") and c.get("status") == "connected"})
    if not edrs or not _is_internal_host(asset, pp, is_external):
        return None
    covered = edr_protection(asset, index["now"].replace(tzinfo=timezone.utc))
    covered += [e.get("product") or e.get("service") for e in (_host_data(pp, "security_products") or {}).get("edr_xdr") or []
                if isinstance(e, dict) and e.get("running")]
    at = getattr(asset, "last_seen_at", None)
    return (0.0, f"covered: {', '.join(str(x) for x in covered)}", at, edrs) if covered else (1.0, "no EDR reports this host", at, edrs)


def _endpoint_factor(fkey: str, pp: Dict[str, Any], asset) -> Optional[Tuple[float, str, Optional[datetime], List[str]]]:
    """The host's own antivirus / EDR read -> (score, value, observed_at, providers), None = not read."""
    d, sp = _host_data(pp, "defender"), _host_data(pp, "security_products")
    if d is not None and str(d.get("engine_version") or "") in ("", "0.0.0.0")             and (d.get("signature_age_days") or 0) >= _SIG_UNKNOWN_DAYS:
        d = None  # Get-MpComputerStatus answered with its blank placeholder: the read failed, not "Defender off"
    at, src = getattr(asset, "last_seen_at", None), [(d or {}).get("source") or "host agent"]  # a connector fills it too
    if fkey == "av_off":
        if d is None and sp is None:
            return None
        av = [a.get("name") for a in (sp or {}).get("antivirus") or [] if isinstance(a, dict) and a.get("enabled")]
        on = bool((d or {}).get("antivirus_enabled")) or bool(av)
        return (0.0 if on else 1.0), (", ".join(av) or "Microsoft Defender") if on else "none enabled", at, src
    if fkey == "edr_stopped":
        agents = [e for e in (sp or {}).get("edr_xdr") or []
                  if isinstance(e, dict) and str(e.get("service") or "").lower() not in _BUILTIN_EDR_SERVICES]
        if not agents:
            return None
        stopped = [e.get("product") or e.get("service") for e in agents if not e.get("running")]
        return (1.0 if stopped else 0.0), (f"stopped: {', '.join(stopped)}" if stopped else "running"), at, src
    if d is None or not d.get("antivirus_enabled"):
        return None  # Defender's own switches only matter while Defender is the antivirus
    if fkey == "realtime_off" and d.get("realtime_protection") is not None:
        return (0.0 if d["realtime_protection"] else 1.0), ("on" if d["realtime_protection"] else "off"), at, src
    if fkey == "tamper_off" and d.get("tamper_protected") is not None:
        return (0.0 if d["tamper_protected"] else 1.0), ("on" if d["tamper_protected"] else "off"), at, src
    if fkey == "signatures_old" and isinstance(d.get("signature_age_days"), (int, float)):
        days = float(d["signature_age_days"])
        return max(0.0, min(1.0, (days - _SIG_OK_DAYS) / (_SIG_BAD_DAYS - _SIG_OK_DAYS))), f"{days:g} days old", at, src
    return None


def _field_factor(f: Dict[str, Any], asset, now: Optional[datetime] = None) -> Optional[Tuple[float, str, Optional[datetime]]]:
    """A connector field written on the asset -> (score, value, observed_at), or None = not measured
    (the connector does not report this asset, the field is empty, or its value is not scored).
    A field the admin ticked (`rule_def`) is read by that rule, a built-in one by its registry `score`."""
    from grc.services.connector_asset import score_value, section_key
    pp = getattr(asset, "platform_properties", None)
    sec = pp.get(section_key(f["provider"])) if isinstance(pp, dict) else None
    if not isinstance(sec, dict):
        return None
    value = (sec.get("data") or {}).get(f["field"].key)
    score = rule_score(f["rule_def"], value, now or datetime.utcnow()) if "rule_def" in f else score_value(f["field"], value)
    if score is None:
        return None
    return score, str(value), _when(sec.get("last_seen")) or _when(sec.get("synced_at"))


def asset_telemetry(asset, index: Dict[str, Any], cfg: Dict[str, Any], *, is_external: bool = False,
                    cat: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Every telemetry factor for one asset, with its state (measured | stale | not_measured | off),
    and the telemetry dimension score over the measured, switched-on factors."""
    cat = cat or catalog()
    now: datetime = index["now"]
    recs = index["by_asset"].get(asset.id, [])
    factors: List[Dict[str, Any]] = []
    by_category: Dict[str, str] = {}
    # providers whose connection is connected now; an index without connection info (tests, callers) filters nothing
    connected = ({c["provider"] for c in index["connections"] if c.get("is_active") and c.get("status") == "connected"}
                 if "connections" in index else None)
    # a factor's strength multiplier from its connector weight (severity factors carry it in their points instead)
    mult: Dict[str, float] = {}
    for ck, c in cat.items():
        ccfg = cfg["categories"].get(ck) or {"enabled": True, "weight": c["weight"], "fresh_days": c["fresh_days"], "factors": {}}
        cutoff = now - timedelta(days=int(ccfg["fresh_days"]))
        mine = [r for r in recs if r["category"] == ck]
        fresh = [r for r in mine if r.get("observed_at") and r["observed_at"] >= cutoff]
        old = [r for r in mine if r not in fresh]
        # a device record proves the platform covers the host, so "no detections" is a measured zero
        covered = any(r.get("agent_status") is not None or r.get("isolated") is not None for r in fresh)
        cat_state = "not_measured"
        pp = getattr(asset, "platform_properties", None)
        pp = pp if isinstance(pp, dict) else {}
        cw = {p: float(v["weight"]) for p, v in (ccfg.get("connectors") or {}).items()}
        for fk, f in {**c["factors"], **custom_factor_defs(ccfg)}.items():
            if f["kind"] == "field" and (f"connector_{f['provider']}" not in pp or (connected is not None and f["provider"] not in connected)):
                continue   # a connector's fields count only on the assets it reports, and only while it is connected
            own = (ccfg.get("custom_factors") or {}).get(fk[len(CUSTOM_PREFIX):]) if fk.startswith(CUSTOM_PREFIX) else (ccfg["factors"] or {}).get(fk)
            fcfg = own or {"enabled": bool(f.get("enabled", True)), "weight": f["weight"]}
            on = bool(ccfg["enabled"]) and bool(fcfg["enabled"])
            row = {"category": ck, "category_label": c["label"], "factor": fk, "key": f"{ck}.{fk}", "label": f["label"],
                   "source": f["source"], "rule": f["points"], "fresh_days": int(ccfg["fresh_days"]), "enabled": on,
                   "weight": round(float(ccfg["weight"]) * float(fcfg["weight"]) / 100.0, 2),
                   "category_weight": float(ccfg["weight"]), "factor_weight": float(fcfg["weight"]), "connector_weight": 100.0,
                   "state": "not_measured", "score": None, "value": None, "count": None, "providers": [], "connections": [],
                   "last_seen": None, "telemetry_points": 0.0, "points": 0.0}
            kind = f["kind"]
            if kind == "field":
                row["connector_weight"] = cw.get(f["provider"], 100.0)
                got = _field_factor(f, asset, now)
                if got:
                    score, value, at = got
                    state = "measured" if (at is None or at >= cutoff) else "stale"
                    row.update(state=state, score=round(score, 4), value=value, providers=[f["provider"]],
                               last_seen=at.isoformat() if at else None)
            elif kind == "attr":
                got = _attr_factor(ck, fk, asset, index, is_external)
                if got:
                    score, value, at, provs = got
                    state = "measured" if (at is None or at >= cutoff) else "stale"
                    row.update(state=state, score=round(score, 4), value=value, providers=provs, last_seen=at.isoformat() if at else None,
                               connector_weight=max((cw[p] for p in provs if p in cw), default=100.0))
            else:
                use, state = factor_records(kind, fresh), "measured"
                if not use and kind == "severity" and covered:
                    row.update(state="measured", score=0.0, value="none", count=0)
                    use = None
                elif not use:
                    use, state = factor_records(kind, old), "stale"
                if use:
                    score, value = _score_records(kind, use, cw)
                    seen = max((r["observed_at"] for r in use if r.get("observed_at")), default=None)
                    provs = sorted({r["provider"] for r in use})
                    row.update(state=state, score=round(score, 4), value=value, count=len(use),
                               providers=provs, connections=sorted({r["connection"] for r in use}),
                               last_seen=seen.isoformat() if seen else None, connector_weight=max(cw.get(p, 100.0) for p in provs))
            mult[row["key"]] = 1.0 if kind == "severity" else row["connector_weight"] / 100.0
            # a switched-off factor is still listed, but it does not make the asset "measured" or "stale"
            if on and (row["state"] == "measured" or (row["state"] == "stale" and cat_state == "not_measured")):
                cat_state = row["state"]
            row["provider_labels"] = [provider_label(p) for p in row["providers"]]
            factors.append(row)
        by_category[ck] = cat_state

    # Weights are INDEPENDENT STRENGTHS (0-100 = how much of the remaining headroom a source can take), not
    # shares of a total. Combined as "at least one of them" (noisy-OR), inside a category and across categories:
    #     category score  = 1 - prod(1 - factor_weight/100 x connector_weight/100 x factor score)  over its measured factors
    # (a severity factor carries its records' connector weights in its points; every connector defaults to 100)
    #     telemetry score = 1 - prod(1 - category_weight/100 x category score)  over the measured categories
    # Bounded at 1 and monotonic in every weight and every factor score, so raising one source's weight, or one
    # more adverse record, never lowers the score, and never changes an asset that source does not measure.
    live = [f for f in factors if f["enabled"] and f["state"] == "measured" and f["weight"] > 0 and mult[f["key"]] > 0]
    miss = 1.0
    for ck in cat:
        mine = [f for f in live if f["category"] == ck]
        if mine:
            c_miss = 1.0
            for f in mine:
                c_miss *= 1.0 - f["factor_weight"] * mult[f["key"]] / 100.0 * f["score"]
            miss *= 1.0 - mine[0]["category_weight"] / 100.0 * (1.0 - c_miss)
    score = 1.0 - miss
    # each factor's part of the telemetry score, in proportion to its own strength x score (parts sum to the score)
    solo = sum(f["weight"] * mult[f["key"]] * f["score"] for f in live)
    for f in live:
        f["telemetry_points"] = round(score * 100 * f["weight"] * mult[f["key"]] * f["score"] / solo, 2) if solo else 0.0
    states = set(by_category.values())
    return {
        "score": round(score, 4), "known": bool(live),
        "state": "measured" if "measured" in states else "stale" if "stale" in states else "not_measured",
        "by_category": by_category, "factors": factors,
    }


# ─── Hook into the asset score ─────────────────────────────────────────────────

def with_telemetry(db, tenant_id: int, asset, res: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Add the telemetry uplift to a compute_asset_risk() result (internal or outside-in model).

        score = base + uplift,   uplift = (100 - base) x telemetry score x (telemetry weight / 100)

    (telemetry score: see asset_telemetry; weights are independent strengths.) Telemetry only ever ADDS risk on top of the existing composite: it takes a share of the headroom left
    to 100, so the result is capped at 100, and more or worse telemetry never lowers it. The base
    dimensions, their weights, contributions and data quality are returned untouched; the uplift is
    reported as `contributions['telemetry']` and split per factor (`factors[].points`, which sum to it).
    Always attaches `telemetry` (the explanation). Nothing measured and fresh, weight 0 or switched off
    -> the result is exactly the base result."""
    from grc.modules.it_assets.asset_rollup import is_external
    cfg = cfg or resolve_config(db, tenant_id)
    return apply_uplift(res, asset_telemetry(asset, load_index(db, tenant_id), cfg, is_external=bool(is_external(asset))), cfg)


def apply_uplift(res: Dict[str, Any], tel: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Pure: a base score result + one asset's telemetry -> the result with the uplift (see with_telemetry)."""
    from .service import _band_for
    share = float(cfg["weight"]) / 100.0
    out = {**res, "telemetry": {**tel, "enabled": bool(cfg["enabled"]), "weight": share, "label": DIMENSION_LABEL,
                                "counted": False, "base_score": res.get("score"), "uplift": 0.0}}
    if not cfg["enabled"] or share <= 0 or tel["score"] <= 0:
        return out
    base = float(res["score"]) if res.get("score") is not None else 0.0   # an unscored asset with adverse telemetry starts from 0
    headroom = max(0.0, 100.0 - base)
    uplift = round(headroom * tel["score"] * share, 1)
    if uplift <= 0:
        return out
    # split the (rounded) uplift across the factors in proportion to strength x score; the largest absorbs the rounding
    parts = [f for f in tel["factors"] if f["telemetry_points"] > 0]
    for f in parts:
        f["points"] = round(uplift * f["telemetry_points"] / (tel["score"] * 100.0), 1)
    top = max(parts, key=lambda f: f["telemetry_points"])
    top["points"] = round(top["points"] + uplift - sum(f["points"] for f in parts), 1)
    score = round(min(100.0, base + uplift), 1)
    out.update(score=score, band=_band_for(score), contributions={**(res.get("contributions") or {}), "telemetry": uplift})
    out["telemetry"].update(counted=True, uplift=uplift)
    return out


# ─── Tenant roll-up (the Telemetry card) ───────────────────────────────────────

def inventory_assets(db, tenant_id: int, owner_id: Optional[int] = None) -> list:
    """The assets Risk Posture scores. MIRRORS the predicate in service.compute_tenant_posture."""
    return inventory_query(db, tenant_id, owner_id).all()


def inventory_query(db, tenant_id: int, owner_id: Optional[int] = None):
    """inventory_assets as a query, for callers that need only some columns."""
    from sqlalchemy import func, or_
    from grc.models import ITAsset
    from grc.modules.vuln_management._adhoc_filter import not_uncredentialed
    q = db.query(ITAsset).filter(
        ITAsset.tenant_id == tenant_id,
        func.coalesce(ITAsset.status, "") != "adhoc",
        func.coalesce(ITAsset.last_seen_source, "") != "pentest-adhoc",
        *not_uncredentialed(),
    )
    if owner_id is not None:
        q = q.filter(or_(ITAsset.owner_id == owner_id, ITAsset.owner_id.is_(None)))
    return q


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat() if d else None


def public_record(r: Dict[str, Any], cat: Dict[str, Dict[str, Any]], cfg: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    c = cat.get(r["category"]) or {"label": r["category"], "factors": {}}
    days = int((cfg["categories"].get(r["category"]) or {}).get("fresh_days") or c.get("fresh_days") or 7)
    fresh = bool(r.get("observed_at") and r["observed_at"] >= now - timedelta(days=days))
    feeds = [f"{r['category']}.{fk}" for fk, f in c["factors"].items() if f["kind"] != "attr" and factor_records(f["kind"], [r])]
    return {
        "key": f"{r['connection_id']}:{r['kind']}:{r['id']}", "category": r["category"], "category_label": c["label"],
        "provider": r["provider"], "provider_label": provider_label(r["provider"]), "connection": r["connection"], "kind": r["kind"], "title": r["title"], "severity": r["severity"],
        "host": r.get("host") or r.get("ip"), "user": r.get("user"), "asset_id": r.get("asset_id"), "asset_name": r.get("asset_name"),
        "matched": r.get("asset_id") is not None, "scored": False, "fresh": fresh, "observed_at": _iso(r.get("observed_at")), "factors": feeds,
    }


def tenant_summary(db, tenant_id: int, owner_id: Optional[int] = None, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Coverage by source, assets measured / stale / not measured, and the top telemetry drivers.
    Every count is over the per-asset rows returned in `assets`, so a tile number equals its drill total."""
    from grc.modules.it_assets.asset_rollup import is_external
    cat = catalog()
    cfg = cfg or resolve_config(db, tenant_id)
    index = load_index(db, tenant_id)
    providers = _providers_by_category()
    rows: List[Dict[str, Any]] = []
    for a in inventory_assets(db, tenant_id, owner_id):
        ext = bool(is_external(a))
        t = asset_telemetry(a, index, cfg, is_external=ext, cat=cat)
        rows.append({
            "id": a.id, "name": a.name, "host_name": a.host_name, "asset_type": a.asset_type, "criticality": a.criticality,
            "is_external": ext, "state": t["state"], "known": t["known"],
            "score": round(t["score"] * 100, 1) if t["known"] else None, "by_category": t["by_category"],
            "last_seen": max((f["last_seen"] for f in t["factors"] if f["last_seen"]), default=None),
            "factors": [{k: f[k] for k in ("key", "category", "factor", "label", "state", "enabled", "score", "value", "count", "telemetry_points", "providers", "provider_labels", "last_seen", "connector_weight")}
                        for f in t["factors"] if f["state"] != "not_measured"],
        })
    ids = {r["id"] for r in rows}
    # an owner-scoped viewer sees only the records on their own assets
    all_records = index["records"] if owner_id is None else [r for r in index["records"] if r.get("asset_id") in ids]
    count = lambda pred: sum(1 for r in rows if pred(r))  # noqa: E731
    categories = []
    for ck, c in cat.items():
        conns = [x for x in index["connections"] if x["category"] == ck]
        recs = [r for r in all_records if r["category"] == ck]
        categories.append({
            "key": ck, "label": c["label"], "enabled": bool(cfg["categories"][ck]["enabled"]), "weight": cfg["categories"][ck]["weight"],
            "fresh_days": cfg["categories"][ck]["fresh_days"], "providers": providers.get(ck, []),
            "connections": [{**x, "last_sync_at": _iso(x["last_sync_at"])} for x in conns],
            "records": len(recs), "records_matched": sum(1 for r in recs if r.get("asset_id") in ids),
            "measured": count(lambda r: r["by_category"][ck] == "measured"),
            "stale": count(lambda r: r["by_category"][ck] == "stale"),
            "not_measured": count(lambda r: r["by_category"][ck] == "not_measured"),
        })
    drivers = []
    for ck, c in cat.items():
        for fk, f in c["factors"].items():
            hit = [x["telemetry_points"] for r in rows for x in r["factors"] if x["key"] == f"{ck}.{fk}" and x["telemetry_points"] > 0]
            if hit:
                drivers.append({"key": f"{ck}.{fk}", "category": ck, "category_label": c["label"], "factor": fk, "label": f["label"],
                                "assets": len(hit), "avg_points": round(sum(hit) / len(hit), 1)})
    drivers.sort(key=lambda d: (-d["assets"] * d["avg_points"], d["key"]))
    return {
        "config": cfg,
        "catalog": {ck: {"label": c["label"], "factors": {fk: {k: f[k] for k in ("label", "source", "points")} for fk, f in c["factors"].items()}} for ck, c in cat.items()},
        "totals": {"assets": len(rows), "measured": count(lambda r: r["state"] == "measured"),
                   "stale": count(lambda r: r["state"] == "stale"), "not_measured": count(lambda r: r["state"] == "not_measured")},
        "categories": categories, "drivers": drivers, "assets": rows,
        # `scored`: the record sits on one of the hosts Risk Posture scores (a match can also be an ad-hoc or sweep-only asset)
        "records": [{**public_record(r, cat, cfg, index["now"]), "scored": r.get("asset_id") in ids} for r in all_records],
    }
