"""Connector telemetry as a risk dimension (docs/interactive/RISK-TELEMETRY.md).

What connected platforms (EDR, SIEM, identity, pentest, CMDB, EASM) already STORE, and what CAIVA reads itself
(the host agent's endpoint protection, AI discovery, the external probe), becomes risk factors on each asset and
a capped uplift on its score.

Every level is a share of 100%, like the main score's dimensions:
  * a connector (or built-in source) scores 0-1 on an asset: the shares of its ticked checks and fields
    (adding up to 100) x each one's 0-1 reading;
  * a type (EDR, SIEM, ...) scores the highest of its connectors that measure the asset;
  * the asset's connector score = the type shares (adding up to 100) x type score, over ONLY the types that
    measure this asset, rescaled so their shares add up to 100: a type with no data never waters it down;
  * final = main score + (100 - main score) x connector score x the tenant's "up to X%".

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

from .custom_fields import MAX_CUSTOM_FACTORS, _flag, _num, field_def, field_rule_def, rule_score, validate_rule

SEV_POINTS = {"critical": 10.0, "high": 5.0, "medium": 2.0, "low": 1.0, "info": 0.0}
POINTS_CAP = 20.0          # severity points at which a factor is at its maximum (e.g. 2 critical, or 4 high)
MAX_LOOKBACK_DAYS = 365    # nothing older is read at all
logger = logging.getLogger(__name__)
MAX_HISTORY_ROWS = 2000    # shortcut: newest sync runs read per request; add a rolled-up telemetry table if a tenant outgrows it
BAD_AGENT = {"missing", "stale", "offline", "inactive", "disconnected", "unhealthy", "not_installed", "uninstalled"}
RETIRED = {"retired", "decommissioned", "disposed", "end_of_life", "eol"}
DIMENSION_LABEL = "Connector telemetry"
DEFAULT_DIMENSION_WEIGHT = 20.0   # X: % of the gap to 100 connector data adds at connector score 100; chosen so typical PCs score about as before
OLD_DIMENSION_WEIGHT = 30.0       # the default before shares: a saved old-shape weight is scaled by DEFAULT / OLD
CONFIG_VERSION = 2                # a stored config without "version" is the old independent-strengths shape
SHARE_TOLERANCE = 0.5             # shares "add up to 100" within this, like the main score's totals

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
                             "points": "rejected = full · unreviewed 60% · approved (with or without conditions) = 0"},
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
# CAIVA's own readings, one built-in source (a box on the admin page, shown only when the tenant has its data) per
# type. A built-in type's checks belong to that source; connectors of the type (EASM ones) bring only their fields.
BUILTIN: Dict[str, Dict[str, Any]] = {
    "endpoint":    {"key": "caiva_agent", "label": "CAIVA agent", "data_keys": ("defender", "security_products")},
    "ai":          {"key": "caiva_ai", "label": "CAIVA AI discovery", "data_keys": ("ai", "ai_rollup")},
    "easm_source": {"key": "caiva_easm", "label": "CAIVA external probe", "data_keys": ("external_probe",)},
}
_BUILTIN_BY_KEY = {b["key"]: b for b in BUILTIN.values()}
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
    out = {k: {**v, "factors": dict(v["factors"]), "providers": []} for k, v in CATALOG.items()}
    try:
        from grc.modules.connectors.registry import list_providers
        for p in list_providers():
            if not p.category or p.internal:
                continue
            if p.category in NOT_TELEMETRY:
                if not p.asset_fields:
                    continue
                # not a telemetry feed (its sync runs are never read as records), but its asset fields can score
                out.setdefault(p.category, {"label": p.category.replace("_", " ").title(), "weight": 10, "fresh_days": 7, "factors": {}, "providers": []})
            elif p.category not in out:
                out[p.category] = {"label": p.category.replace("_", " ").title(), "weight": 10, "fresh_days": 7, "factors": dict(_GENERIC_FACTORS), "providers": []}
            out[p.category]["providers"].append(p.provider)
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


def source_label(src: str) -> str:
    """Display name of a source: a built-in CAIVA source, or a connector."""
    return _BUILTIN_BY_KEY[src]["label"] if src in _BUILTIN_BY_KEY else provider_label(src)


def type_sources(ck: str, c: Dict[str, Any]) -> List[str]:
    """Every source a type can have: its built-in one (if any), then each registered connector of the type."""
    return ([BUILTIN[ck]["key"]] if ck in BUILTIN else []) + list(c.get("providers") or [])


def source_items(ck: str, c: Dict[str, Any], src: str) -> Dict[str, Dict[str, Any]]:
    """The checks and built-in-rule fields one source offers (catalog factor defs): a connector gets its own
    fields, and the type's checks unless the type has a built-in source (then the checks are that source's)."""
    own = BUILTIN.get(ck, {}).get("key")
    return {fk: f for fk, f in c["factors"].items()
            if (f.get("provider") == src if f["kind"] == "field" else (src == own if own else src not in _BUILTIN_BY_KEY))}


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
#
#   {"version": 2, "enabled": bool, "weight": X (0-100: the most connector data adds, % of the gap to 100),
#    "categories": {<type>: {"share": 0-100, "fresh_days": 1-365,
#                            "sources": {<provider | built-in key>: {"items": {<check | "<provider>__<field>">:
#                                        {"enabled": bool, "share": 0-100[, "rule": <custom_fields rule> | None]}}}}}}}
#
# Shares add up to 100: per source over its ticked items (0 = nothing counted), and over the types the tenant
# sees (checked on save, where the visible types are known). A type with share 0 is off.

def _to_100(weights: Dict[str, float]) -> Dict[str, float]:
    """Whole-number shares adding up to 100, in proportion to `weights` (largest remainder); all zero stays zero."""
    total = sum(weights.values())
    if total <= 0:
        return {k: 0.0 for k in weights}
    raw = {k: w * 100.0 / total for k, w in weights.items()}
    out = {k: float(int(v)) for k, v in raw.items()}
    for k in sorted(raw, key=lambda k: (-(raw[k] - out[k]), k))[:100 - int(sum(out.values()))]:
        out[k] += 1.0
    return out


def default_source(ck: str, c: Dict[str, Any], src: str) -> Dict[str, Any]:
    """A source's items with the catalog's relative weights turned into shares of 100 (off-by-default ones at 0)."""
    items = source_items(ck, c, src)
    shares = _to_100({fk: float(f["weight"]) for fk, f in items.items() if f.get("enabled", True)})
    return {"items": {fk: {"enabled": fk in shares, "share": shares.get(fk, 0.0)} for fk in items}}


def default_config(cat: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Type shares are the catalog's relative weights (the page shows them rescaled over the visible types)."""
    cat = cat or catalog()
    return {
        "version": CONFIG_VERSION, "enabled": True, "weight": DEFAULT_DIMENSION_WEIGHT,
        "categories": {
            ck: {"share": float(c["weight"]) if c.get("enabled", True) else 0.0, "fresh_days": int(c["fresh_days"]),
                 "sources": {src: default_source(ck, c, src) for src in type_sources(ck, c)}}
            for ck, c in cat.items()
        },
    }


def with_type_shares_100(cfg: Dict[str, Any], visible: Iterable[str]) -> Dict[str, Any]:
    """A copy with the visible types' shares rescaled to whole numbers adding up to 100 (scores do not change:
    each asset is rescaled over its own measuring types anyway). All-zero shares stay zero."""
    visible = [ck for ck in visible if ck in cfg["categories"]]
    shares = _to_100({ck: float(cfg["categories"][ck]["share"]) for ck in visible})
    return {**cfg, "categories": {ck: ({**c, "share": shares[ck]} if ck in shares else c) for ck, c in cfg["categories"].items()}}


def validate_config(raw: Any, cat: Optional[Dict[str, Dict[str, Any]]] = None, *,
                    visible: Optional[Iterable[str]] = None, check_sums: bool = True) -> Dict[str, Any]:
    """Merge a (partial) config over the defaults. Unknown keys and out-of-range values raise ValueError, and with
    `check_sums` so do shares that do not add up to 100 (every source; with `visible`, the types the tenant sees).
    A source given in `raw` replaces its default items: an item it does not list is off.
    A config without "version" is the old shape and is converted first (convert_old)."""
    cat = cat or catalog()
    cfg = default_config(cat)
    if raw is None:
        return cfg
    if not isinstance(raw, dict):
        raise ValueError("config must be an object")
    if "version" not in raw:
        raw = convert_old(raw, cat)
    for k, v in raw.items():
        if k == "version":
            if v != CONFIG_VERSION:
                raise ValueError(f"version must be {CONFIG_VERSION}")
        elif k == "enabled":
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
                    if ak == "share":
                        tgt["share"] = _num(av, 0, 100, f"{ck}.share")
                    elif ak == "fresh_days":
                        tgt["fresh_days"] = int(_num(av, 1, MAX_LOOKBACK_DAYS, f"{ck}.fresh_days"))
                    elif ak == "sources":
                        tgt["sources"].update(_validate_sources(ck, cat[ck], av))
                    else:
                        raise ValueError(f"unknown key '{ck}.{ak}'")
        else:
            raise ValueError(f"unknown key '{k}'")
    if sum(1 for c in cfg["categories"].values() for sv in c["sources"].values() for e in sv["items"].values() if "rule" in e) > MAX_CUSTOM_FACTORS:
        raise ValueError(f"at most {MAX_CUSTOM_FACTORS} connector fields can be ticked")
    if check_sums:
        _check_sums(cfg, cat, visible)
    return cfg


def _template_field(src: str, fk: str):
    """The AssetField of a "<provider>__<field>" key of this source, or None."""
    return field_def(src, fk[len(src) + 2:])[1] if fk.startswith(src + "__") and src not in _BUILTIN_BY_KEY else None


def _validate_sources(ck: str, c: Dict[str, Any], raw: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(raw, dict):
        raise ValueError(f"{ck}.sources must be an object")
    known = set(type_sources(ck, c))
    out: Dict[str, Dict[str, Any]] = {}
    for src, sv in raw.items():
        what = f"{ck}.sources.{src}"
        if src not in known:
            raise ValueError(f"unknown connector '{what}'")
        if not isinstance(sv, dict):
            raise ValueError(f"'{what}' must be an object")
        for xk in sv:
            if xk != "items":
                raise ValueError(f"unknown key '{what}.{xk}'")
        items = sv.get("items", {})
        if not isinstance(items, dict):
            raise ValueError(f"{what}.items must be an object")
        offered = source_items(ck, c, src)
        out[str(src)] = {"items": {str(fk): _validate_item(str(src), offered, str(fk), e, f"{what}.items.{fk}") for fk, e in items.items()}}
    return out


def _validate_item(src: str, offered: Dict[str, Dict[str, Any]], fk: str, raw: Any, what: str) -> Dict[str, Any]:
    """One check or field: {"enabled", "share"} and, for a template field, an optional admin `rule` (admin input)."""
    fdef = _template_field(src, fk)
    if fk not in offered and fdef is None:
        raise ValueError(f"unknown factor '{what}'")
    if not isinstance(raw, dict):
        raise ValueError(f"'{what}' must be an object")
    entry: Dict[str, Any] = {"enabled": True, "share": 0.0}
    if fk not in offered:
        entry["rule"] = None   # a field without a built-in rule counts once the admin gives it one
    for xk, xv in raw.items():
        if xk == "enabled":
            entry["enabled"] = _flag(xv, f"{what}.enabled")
        elif xk == "share":
            entry["share"] = _num(xv, 0, 100, f"{what}.share")
        elif xk == "rule" and fdef is not None:
            entry["rule"] = None if xv is None else validate_rule(fdef.type, xv, f"{what}.rule")
        else:
            raise ValueError(f"unknown key '{what}.{xk}'")
    return entry


def _check_sums(cfg: Dict[str, Any], cat: Dict[str, Dict[str, Any]], visible: Optional[Iterable[str]]) -> None:
    for ck, c in cfg["categories"].items():
        for src, sv in c["sources"].items():
            tot = sum(float(e["share"]) for e in sv["items"].values() if e["enabled"])
            if tot > 0 and abs(tot - 100.0) > SHARE_TOLERANCE:
                raise ValueError(f"{cat[ck]['label']} › {source_label(src)}: the ticked shares add up to {tot:g}%, not 100%")
    shown = [ck for ck in (visible or []) if ck in cfg["categories"]]
    if shown:
        tot = sum(float(cfg["categories"][ck]["share"]) for ck in shown)
        if abs(tot - 100.0) > SHARE_TOLERANCE:
            raise ValueError(f"the connector types' shares add up to {tot:g}%, not 100%")


_NO_RULE = object()   # convert_old: an item that carries no "rule" key (a check, or a built-in-rule field)


def _old_num(v: Any, default: float, lo: float = 0.0, hi: float = 100.0) -> float:
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= float(v) <= hi
    return float(v) if ok else float(default)


def convert_old(raw: Dict[str, Any], cat: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """A config saved before shares (independent 0-100 strengths) -> the shares shape. Lenient: a value it cannot
    read takes its default, an unknown key is dropped; it never raises.
      * X = old weight x DEFAULT_DIMENSION_WEIGHT / OLD_DIMENSION_WEIGHT (the old default maps to the new one);
      * a type's share = its old weight (0 when it was switched off); the page rescales the visible ones to 100;
      * a source's items: old factor weight x the old connector weight, normalised over the ticked ones to 100;
      * an old ticked field (custom_factors) keeps its rule; the per-connector weight itself is gone."""
    def obj(v: Any) -> Dict[str, Any]:
        return v if isinstance(v, dict) else {}
    out: Dict[str, Any] = {"version": CONFIG_VERSION,
                           "weight": round(min(100.0, _old_num(raw.get("weight"), OLD_DIMENSION_WEIGHT) * DEFAULT_DIMENSION_WEIGHT / OLD_DIMENSION_WEIGHT), 1)}
    if isinstance(raw.get("enabled"), bool):
        out["enabled"] = raw["enabled"]
    cats: Dict[str, Any] = {}
    for ck, c in cat.items():
        old = obj(obj(raw.get("categories")).get(ck))
        on = old["enabled"] if isinstance(old.get("enabled"), bool) else bool(c.get("enabled", True))
        factors, custom, conns = obj(old.get("factors")), obj(old.get("custom_factors")), obj(old.get("connectors"))
        sources: Dict[str, Any] = {}
        for src in type_sources(ck, c):
            cw = _old_num(obj(conns.get(src)).get("weight"), 100.0) / 100.0
            picked: Dict[str, Tuple[bool, float, Any]] = {}
            for fk, f in source_items(ck, c, src).items():
                fo = obj(factors.get(fk))
                en = fo["enabled"] if isinstance(fo.get("enabled"), bool) else bool(f.get("enabled", True))
                picked[fk] = (en, _old_num(fo.get("weight"), float(f["weight"])) * cw, _NO_RULE)
            for fk, e in custom.items():
                fdef = _template_field(src, str(fk)) if isinstance(e, dict) else None
                if fdef is None:
                    continue
                try:
                    rule = None if e.get("rule") is None else validate_rule(fdef.type, e["rule"], str(fk))
                except ValueError:
                    rule = None
                picked[str(fk)] = (e.get("enabled", True) is True, _old_num(e.get("weight"), 20.0) * cw, rule)
            shares = _to_100({fk: w for fk, (en, w, _) in picked.items() if en})
            sources[src] = {"items": {fk: {"enabled": en, "share": shares.get(fk, 0.0), **({} if rule is _NO_RULE else {"rule": rule})}
                                      for fk, (en, _, rule) in picked.items()}}
        cats[ck] = {"share": _old_num(old.get("weight"), float(c["weight"])) if on else 0.0,
                    "fresh_days": int(_old_num(old.get("fresh_days"), c["fresh_days"], 1, MAX_LOOKBACK_DAYS)), "sources": sources}
    out["categories"] = cats
    return out


def resolve_config(db, tenant_id: int) -> Dict[str, Any]:
    """This tenant's connector-data settings: Tenant.settings['risk_telemetry'] over the defaults (the same
    per-tenant settings store the room-scan criticality weights use). An old-shape config is converted; a stored
    key that no longer validates falls back to the defaults rather than breaking scoring. Sums are not re-checked
    here (they were on save); scoring divides by each source's actual ticked total."""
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
            cache[ck] = validate_config(_known_only(raw), check_sums=False)
        except ValueError:
            cache[ck] = default_config()
    return cache[ck]


def _known_only(raw: Any) -> Any:
    """A stored config without the types, sources and items the catalog no longer has (a connector or template
    field removed since the admin saved), so one stale key drops itself instead of resetting every share the admin
    set. The old shape needs nothing here: convert_old reads only what the catalog has. Saving stays strict."""
    if not isinstance(raw, dict) or "version" not in raw or not isinstance(raw.get("categories"), dict):
        return raw
    cat = catalog()
    cats = {}
    for ck, cv in raw["categories"].items():
        if ck not in cat:
            continue
        if isinstance(cv, dict) and isinstance(cv.get("sources"), dict):
            known = set(type_sources(ck, cat[ck]))
            srcs = {}
            for src, sv in cv["sources"].items():
                if src not in known or not isinstance(sv, dict) or not isinstance(sv.get("items"), dict):
                    continue
                offered = source_items(ck, cat[ck], src)
                srcs[src] = {**sv, "items": {fk: e for fk, e in sv["items"].items() if fk in offered or _template_field(src, str(fk)) is not None}}
            cv = {**cv, "sources": srcs}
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
    allcats = list(catalog())
    cats = {c for c in allcats if c != "easm_source" and c not in NOT_TELEMETRY}   # the ones whose sync runs are records
    # Inactive connections are read too: their last telemetry keeps counting until it goes stale.
    conns = db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tenant_id, IntegrationConnection.category.in_(allcats),
    ).all()
    by_id = {c.id: c for c in conns if (c.category or "").lower() in cats}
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


def _score_records(kind: str, recs: List[Dict[str, Any]]) -> Tuple[float, str]:
    """(score 0-1, plain-words value) for a check's records (one connector's)."""
    n = len(recs)
    if kind == "severity":
        pts = sum(SEV_POINTS[r["severity"]] for r in recs)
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
        return None   # "lifecycle" is read per CMDB connector: _attr_by_source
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
        note = (blk.get("factor_notes") or {}).get(fkey)   # e.g. "AI tool rejected: Cursor — reason: ..."
        return float(s), note or f"{who}: {'none' if s <= 0 else 'full' if s >= 1 else f'{s:.0%}'}", _when(blk.get("scored_at")), ["AI discovery"]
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


def _attr_by_source(ck: str, fk: str, asset, index: Dict[str, Any], is_external: bool) -> Dict[str, Tuple[float, str, Optional[datetime], List[str]]]:
    """An asset-attribute check's reading per source. A built-in type's reading is its built-in source's; a
    connector type's goes to every connector it names (CMDB "not registered", "no EDR"); a CMDB CI's
    lifecycle is read per CMDB connector, from that connector's own CI."""
    if ck == "cmdb" and fk == "lifecycle":
        pp = getattr(asset, "platform_properties", None)
        markers = ((pp if isinstance(pp, dict) else {}).get("cmdb") or {})
        out = {}
        for p, m in markers.items():
            state = str(m.get("status") or m.get("lifecycle") or "").lower() if isinstance(m, dict) and m.get("ci_id") else ""
            if state:   # the CMDB sync does not store a CI status for every provider
                out[p] = (1.0 if state in RETIRED else 0.0, state, index.get("cmdb_synced_at"), [p])
        return out
    got = _attr_factor(ck, fk, asset, index, is_external)
    if not got:
        return {}
    return {BUILTIN[ck]["key"]: got} if ck in BUILTIN else {p: got for p in got[3]}


def _asset_sources(ck: str, c: Dict[str, Any], recs: List[Dict[str, Any]], pp: Dict[str, Any], index: Dict[str, Any],
                   attrs: Dict[str, Dict[str, Any]]) -> List[str]:
    """The sources of one type that can say something about this asset: its built-in one, the tenant's connectors
    of the type, and any connector whose records, asset section or attribute reading is on the asset."""
    from grc.services.connector_asset import section_key
    own = BUILTIN.get(ck, {}).get("key")
    srcs = {r["provider"] for r in recs}
    srcs |= {x["provider"] for x in index.get("connections") or [] if x.get("category") == ck}
    srcs |= {p for p in c.get("providers") or [] if section_key(p) in pp}
    srcs |= {src for by in attrs.values() for src in by}
    srcs.discard(own)
    return ([own] if own else []) + sorted(x for x in srcs if x)


def _item_defs(ck: str, c: Dict[str, Any], src: str, scfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """A source's items: the checks and built-in-rule fields it offers, plus the fields the admin ticked
    (scored by the admin's rule; a built-in-rule field with an admin rule uses the admin's)."""
    defs = dict(source_items(ck, c, src))
    for fk, e in (scfg.get("items") or {}).items():
        if (fk not in defs or (isinstance(e, dict) and e.get("rule"))) and fk.startswith(src + "__"):
            d = field_rule_def(src, fk[len(src) + 2:], e.get("rule") if isinstance(e, dict) else None)
            if d:
                defs[fk] = d
    return defs


def _record_reading(kind: str, mine: List[Dict[str, Any]], cutoff: datetime) -> Optional[Dict[str, Any]]:
    """A record-based check of one connector: its reading over the fresh records, else over the old ones (stale)."""
    fresh = [r for r in mine if r.get("observed_at") and r["observed_at"] >= cutoff]
    old = [r for r in mine if r not in fresh]
    # a device record proves the platform covers the host, so "no detections" is a measured zero
    covered = any(r.get("agent_status") is not None or r.get("isolated") is not None for r in fresh)
    use, state = factor_records(kind, fresh), "measured"
    if not use and kind == "severity" and covered:
        return {"state": "measured", "score": 0.0, "value": "none", "count": 0}
    if not use:
        use, state = factor_records(kind, old), "stale"
    if not use:
        return None
    score, value = _score_records(kind, use)
    seen = max((r["observed_at"] for r in use if r.get("observed_at")), default=None)
    return {"state": state, "score": round(score, 4), "value": value, "count": len(use),
            "connections": sorted({r["connection"] for r in use}), "last_seen": seen.isoformat() if seen else None}


def asset_telemetry(asset, index: Dict[str, Any], cfg: Dict[str, Any], *, is_external: bool = False,
                    cat: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Every check / field of every source on one asset, with its state (measured | stale | not_measured), and the
    asset's connector score 0-1 (module docstring):
        source score = sum(share x reading) / the source's ticked total (100 on a saved config)
        type score   = the highest source score among the type's sources that measure the asset
        score        = sum(type share x type score) / sum(type share), over the types that measure the asset
    `telemetry_points` split score x 100 over the rows of each type's highest source (they add up to it)."""
    cat = cat or catalog()
    now: datetime = index["now"]
    recs = index["by_asset"].get(asset.id, [])
    pp = getattr(asset, "platform_properties", None)
    pp = pp if isinstance(pp, dict) else {}
    from grc.services.connector_asset import section_key
    # providers whose connection is connected now; an index without connection info (tests, callers) filters nothing
    connected = ({c["provider"] for c in index["connections"] if c.get("is_active") and c.get("status") == "connected"}
                 if "connections" in index else None)
    factors: List[Dict[str, Any]] = []
    by_category: Dict[str, str] = {}
    groups: List[Tuple[str, float, str, List[Dict[str, Any]], float]] = []   # (type, type share, source, rows, ticked total)
    for ck, c in cat.items():
        ccfg = cfg["categories"].get(ck) or {"share": float(c["weight"]), "fresh_days": c["fresh_days"], "sources": {}}
        ts, days = float(ccfg["share"]), int(ccfg["fresh_days"])
        cutoff = now - timedelta(days=days)
        mine = [r for r in recs if r["category"] == ck]
        attrs = {fk: _attr_by_source(ck, fk, asset, index, is_external) for fk, f in c["factors"].items() if f["kind"] == "attr"}
        cat_state = "not_measured"
        for src in _asset_sources(ck, c, mine, pp, index, attrs):
            scfg = (ccfg.get("sources") or {}).get(src) or default_source(ck, c, src)
            label = source_label(src)
            rows: List[Dict[str, Any]] = []
            total = 0.0
            for fk, f in _item_defs(ck, c, src, scfg).items():
                e = scfg["items"].get(fk) or {"enabled": False, "share": 0.0}
                share = float(e["share"]) if e["enabled"] else 0.0
                total += share
                if f["kind"] == "field" and (section_key(src) not in pp or (connected is not None and src not in connected)):
                    continue   # a connector's fields count only on the assets it reports, and only while it is connected
                row = {"category": ck, "category_label": c["label"], "connector": src, "connector_label": label,
                       "factor": fk, "key": f"{ck}.{src}.{fk}", "label": f["label"], "source": f["source"], "rule": f["points"],
                       "fresh_days": days, "enabled": ts > 0 and share > 0, "share": share, "type_share": ts,
                       "state": "not_measured", "score": None, "value": None, "count": None,
                       "providers": [] if src in _BUILTIN_BY_KEY else [src], "provider_labels": [label], "connections": [],
                       "last_seen": None, "telemetry_points": 0.0, "points": 0.0, "outscored_by": None}
                if f["kind"] in ("field", "attr"):
                    got = _field_factor(f, asset, now) if f["kind"] == "field" else attrs[fk].get(src)
                    if got:
                        score, value, at = got[:3]
                        row.update(state="measured" if (at is None or at >= cutoff) else "stale", score=round(score, 4), value=value,
                                   last_seen=at.isoformat() if at else None)
                        if src in _BUILTIN_BY_KEY and len(got) > 3:
                            row["providers"] = list(got[3])
                else:
                    got = _record_reading(f["kind"], [r for r in mine if r["provider"] == src], cutoff)
                    if got:
                        row.update(got)
                # a switched-off item is still listed, but it does not make the asset "measured" or "stale"
                if row["enabled"] and (row["state"] == "measured" or (row["state"] == "stale" and cat_state == "not_measured")):
                    cat_state = row["state"]
                rows.append(row)
            factors.extend(rows)
            groups.append((ck, ts, src, rows, total))
        by_category[ck] = cat_state

    best: Dict[str, Tuple[str, float, List[Dict[str, Any]], float, float]] = {}   # type -> (source, score, live rows, total, type share)
    measuring: Dict[str, List[Tuple[str, List[Dict[str, Any]]]]] = {}
    for ck, ts, src, rows, total in groups:
        live = [r for r in rows if r["enabled"] and r["state"] == "measured"]
        if not live or total <= 0:
            continue
        s = min(1.0, sum(r["share"] * r["score"] for r in live) / total)
        measuring.setdefault(ck, []).append((src, rows))
        if ck not in best or s > best[ck][1]:
            best[ck] = (src, s, live, total, ts)
    den = sum(b[4] for b in best.values())
    score = sum(b[4] * b[1] for b in best.values()) / den if den else 0.0
    for ck, (src, _s, live, total, ts) in best.items():
        for r in live:
            r["telemetry_points"] = round(100.0 * ts / den * r["share"] * r["score"] / total, 2)
        for other, rows in measuring[ck]:
            if other != src:
                for r in rows:
                    r["outscored_by"] = source_label(src)
    states = set(by_category.values())
    return {
        "score": round(score, 4), "known": bool(best),
        "state": "measured" if "measured" in states else "stale" if "stale" in states else "not_measured",
        "by_category": by_category, "factors": factors,
    }


# ─── Hook into the asset score ─────────────────────────────────────────────────

def with_telemetry(db, tenant_id: int, asset, res: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Add the telemetry uplift to a compute_asset_risk() result (internal or outside-in model).

        score = base + uplift,   uplift = (100 - base) x connector score x (X / 100)

    (connector score: see asset_telemetry; X = cfg["weight"].) Connector data only ever ADDS risk on top of the
    existing composite: it takes part of the gap left to 100, so the result is capped at 100. The base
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
    # split the (rounded) uplift across the factors in proportion to their part of the score; the largest absorbs the rounding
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
    feeds = [f"{r['category']}.{r['provider']}.{fk}" for fk, f in c["factors"].items()
             if f["kind"] not in ("attr", "field") and factor_records(f["kind"], [r])]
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
            "factors": [{k: f[k] for k in ("key", "category", "connector", "connector_label", "factor", "label", "state", "enabled", "score", "value",
                                           "count", "telemetry_points", "providers", "provider_labels", "last_seen", "share")}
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
            "key": ck, "label": c["label"], "enabled": float(cfg["categories"][ck]["share"]) > 0, "share": cfg["categories"][ck]["share"],
            "fresh_days": cfg["categories"][ck]["fresh_days"], "providers": providers.get(ck, []),
            "connections": [{**x, "last_sync_at": _iso(x["last_sync_at"])} for x in conns],
            "records": len(recs), "records_matched": sum(1 for r in recs if r.get("asset_id") in ids),
            "measured": count(lambda r: r["by_category"][ck] == "measured"),
            "stale": count(lambda r: r["by_category"][ck] == "stale"),
            "not_measured": count(lambda r: r["by_category"][ck] == "not_measured"),
        })
    hits: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        for x in r["factors"]:
            if x["telemetry_points"] > 0:
                d = hits.setdefault(x["key"], {"key": x["key"], "category": x["category"], "factor": x["factor"], "label": x["label"],
                                               "category_label": f"{cat[x['category']]['label']} · {x['connector_label']}", "pts": []})
                d["pts"].append(x["telemetry_points"])
    drivers = [{**{k: v for k, v in d.items() if k != "pts"}, "assets": len(d["pts"]), "avg_points": round(sum(d["pts"]) / len(d["pts"]), 1)}
               for d in hits.values()]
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
