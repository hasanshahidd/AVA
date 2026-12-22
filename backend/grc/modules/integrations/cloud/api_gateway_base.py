"""API Security phase 3: read-only connectors to a bank's existing API gateway.

Shared part of the Kong, Azure API Management, AWS API Gateway and Apigee connectors.
Each connector reads the gateway's API list (routes, versions, stages, auth plugins /
policies) and, where the vendor offers it, the last day of traffic. This module turns
that into:

  * one IT asset per API: asset_type "api", platform_kind "api", platform_properties
    {gateway, base_url, version, auth_type, internet_facing, owner, routes, traffic,
    gateway_details, gateway_raw}. gateway_raw is the vendor's whole record (owner rule:
    keep every field the vendor gives), with secret-looking string values masked;
  * findings in the Vulnerability Register (plugin_family "API Security"): routes with
    no authentication, high 4xx / 5xx rates, calls from unidentified callers. A finding
    the gateway no longer shows is resolved on the next clean sync.

Gateway credentials are refused when CONNECTOR_MASTER_KEY is unset: without it they would
be stored base64-encoded, not encrypted.
"""
from __future__ import annotations

import abc
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from ...connectors import guarded_http as http
from ....services.connector_credentials import has_master_key
from ...api_security.api_merge import found_by_labels, normalise_base_url  # one rule with the API catalogue
from .base import (CloudConnectorBase, ConnectorCredentialsInvalid, ConnectorHealth,
                   ConnectorSyncResult, ext_id)

logger = logging.getLogger(__name__)

PLUGIN_FAMILY = "API Security"
TIMEOUT = 60
MAX_PAGES = 1000                 # shortcut: stops a looping paginator; raise for gateways with >1000 pages
TRAFFIC_WINDOW_HOURS = 24
MIN_CALLS = 100                  # below this, error rates are noise
SERVER_ERROR_RATE = 0.05         # 5xx share of calls that raises a finding
CLIENT_ERROR_RATE = 0.25         # 4xx share of calls that raises a finding (probing, broken clients)
API_DISCOVERY = "api_discovery"  # the per-connector switch: add the APIs this connector reports to the API list
AUTO_CLOSED = "Closed by the gateway connector: the gateway no longer shows this."
REDACTED = "***redacted***"
_SECRET_KEY = re.compile(r"secret|password|passwd|private_?key|provision_key|token|credential|"
                         r"api_?key$|access_?key|client_?key|signing_?key", re.I)
_VERSION_IN_PATH = re.compile(r"/v(\d+(?:\.\d+)*)(?=/|$)", re.I)


def require_master_key() -> None:
    if not has_master_key():
        raise ConnectorCredentialsInvalid(
            "CONNECTOR_MASTER_KEY is not set on this server, so gateway credentials would be stored "
            "only base64-encoded, not encrypted. Ask your administrator to set it, then add the connector again.")


def keep_raw(obj: Any) -> Any:
    """The vendor record made JSON-safe (dates -> text), every key kept, secret-looking string values masked."""
    def secret(k: Any, v: Any) -> bool:  # text, or a list of texts (Kong keeps client_secret as an array)
        texts = v if isinstance(v, list) else [v]
        return bool(v) and all(isinstance(t, str) for t in texts) and bool(_SECRET_KEY.search(str(k)))

    def walk(o: Any) -> Any:
        if isinstance(o, dict):
            return {k: (REDACTED if secret(k, v) else walk(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o
    return walk(json.loads(json.dumps(obj, default=str)))


def owner_from(tags: Any) -> Optional[str]:
    """Owner from vendor tags / labels: a dict {owner|team: x} or a list of "owner:x" / "owner=x"."""
    if isinstance(tags, dict):
        pairs = [(str(k), v) for k, v in tags.items()]
    else:
        pairs = [tuple(re.split(r"[:=]", str(t), maxsplit=1)) for t in (tags or []) if re.search(r"[:=]", str(t))]
    found = {k.strip().lower(): str(v).strip() for k, v in pairs if str(v).strip()}
    return found.get("owner") or found.get("team")


def version_from(*paths: Optional[str]) -> Optional[str]:
    for p in paths:
        m = _VERSION_IN_PATH.search(p or "")
        if m:
            return f"v{m.group(1)}"
    return None


def summarise_auth(routes: List[Dict[str, Any]]) -> str:
    """One auth label for the API from its routes: none | mixed | unknown | the type(s) used."""
    kinds = {str(r.get("auth_type") or "unknown") for r in routes}
    if not kinds:
        return "unknown"
    if kinds == {"none"}:
        return "none"
    if "none" in kinds:
        return "mixed"
    return ",".join(sorted(kinds - {"unknown"})) or "unknown"


def get_json(url: str, *, headers: Optional[Dict[str, str]] = None, params: Optional[Dict[str, Any]] = None,
             verify: bool = True) -> Any:
    resp = http.get(url, headers=headers or {}, params=params, timeout=TIMEOUT, verify=verify)
    if resp.status_code != 200:
        raise RuntimeError(f"{url.split('?')[0]} returned HTTP {resp.status_code}")
    return resp.json()


@dataclass
class GatewayApi:
    """One API as the gateway describes it. routes: [{path, methods, auth_type}];
    traffic (last TRAFFIC_WINDOW_HOURS): {calls, 4xx, 5xx, unknown_callers}, a value None = not offered."""
    resource_id: str
    name: str
    base_url: Optional[str] = None
    version: Optional[str] = None
    auth_type: Optional[str] = None
    internet_facing: Optional[bool] = None
    owner: Optional[str] = None
    routes: List[Dict[str, Any]] = field(default_factory=list)
    traffic: Optional[Dict[str, Any]] = None
    details: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Signal:
    key: str
    title: str
    severity: str
    description: str
    recommendation: str
    cwe: Optional[str] = None


def signals(api: GatewayApi) -> List[Signal]:
    """Findings this API's gateway data supports. Never guesses: unknown auth or missing traffic raises nothing."""
    out: List[Signal] = []
    open_routes = [r for r in api.routes if r.get("auth_type") == "none"]
    if open_routes:
        shown = ", ".join(f"{'/'.join(r.get('methods') or ['ANY'])} {r.get('path') or '/'}" for r in open_routes[:20])
        more = f" and {len(open_routes) - 20} more" if len(open_routes) > 20 else ""
        out.append(Signal(
            "noauth", f"API route without authentication: {api.name}",
            "high" if api.internet_facing else "medium",
            f"The gateway passes {len(open_routes)} route(s) of this API with no authentication check "
            f"(OWASP API2:2023 Broken Authentication): {shown}{more}.",
            "Attach an authentication plugin or policy (API key, JWT / OAuth2, mTLS) to these routes on the "
            "gateway, or confirm they are meant to be public and accept the finding.", "CWE-306"))
    t = api.traffic or {}
    calls = t.get("calls") or 0
    if calls >= MIN_CALLS:
        for key, limit, what in (("5xx", SERVER_ERROR_RATE, "server errors (5xx)"),
                                 ("4xx", CLIENT_ERROR_RATE, "rejected calls (4xx)")):
            n = t.get(key)
            if n is not None and n / calls >= limit:
                out.append(Signal(
                    key, f"High rate of {what} on API: {api.name}", "medium",
                    f"In the last {TRAFFIC_WINDOW_HOURS} hours {int(n)} of {int(calls)} calls "
                    f"({n / calls:.0%}) were {what}; the alert level is {limit:.0%}.",
                    "Check the gateway logs: many 4xx often mean scanning or credential guessing, "
                    "many 5xx a failing backend or an error that may leak details.",
                    "CWE-209" if key == "5xx" else None))
    if t.get("unknown_callers"):
        out.append(Signal(
            "unknown", f"API called by unidentified callers: {api.name}", "medium",
            f"In the last {TRAFFIC_WINDOW_HOURS} hours {int(t['unknown_callers'])} call(s) reached this API "
            "without a known consumer, app or subscription.",
            "Require every caller to identify itself (consumer key, app, subscription) and review who these callers are.",
            "CWE-284"))
    return out


def unread(api: GatewayApi) -> List[str]:
    """Signal keys this sync could not judge (auth or traffic not read): their open findings stay open."""
    keys = ["noauth"] if not api.routes or any(r.get("auth_type") == "unknown" for r in api.routes) else []
    t = api.traffic or {}
    return keys + [k for k in ("4xx", "5xx") if t.get(k) is None or t.get("calls") is None] + (
        ["unknown"] if t.get("unknown_callers") is None else [])


def _clean(api: GatewayApi) -> GatewayApi:
    """The vendor's record without NUL / control characters (PostgreSQL refuses NUL), before anything is stored."""
    from ...api_security.runner import clean_deep    # lazy: runner pulls in the pentest tools
    return GatewayApi(**clean_deep(dict(vars(api))))


def _cloud_id(vendor: str, resource_id: str) -> str:
    cid = f"{vendor}:{resource_id}"
    return cid if len(cid) <= 255 else f"{vendor}:{hashlib.sha256(resource_id.encode()).hexdigest()}"


def api_discovery_on(settings: Optional[Dict[str, Any]], default: bool) -> bool:
    """The connector's "API discovery" switch (settings["api_discovery"]); unset = the connector type's default."""
    value = (settings or {}).get(API_DISCOVERY)
    if value is None:
        return default
    return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")


def _api_index(db: Session, tenant_id: int) -> Dict[str, Any]:
    """The tenant's API assets by normalised base URL (any source: gateway, other connector, spec upload)."""
    from ....models import ITAsset
    out: Dict[str, Any] = {}
    for a in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.asset_type == "api").order_by(ITAsset.id):
        out.setdefault(normalise_base_url((a.platform_properties or {}).get("base_url") or ""), a)
    out.pop("", None)
    return out


def _api_asset(db: Session, tenant_id: int, provider: str, label: str, cloud_id: str, api: GatewayApi,
               index: Dict[str, Any]) -> Tuple[Any, bool]:
    """This source's own asset for the API; else the asset another source made for the same base URL; else new."""
    from ....models import ITAsset
    from ....services import normalized_assets as na
    key = normalise_base_url(api.base_url or "")
    own = db.query(ITAsset.id).filter(ITAsset.tenant_id == tenant_id, ITAsset.host_name == cloud_id).first()
    if own is None and key in index:
        asset = index[key]
        asset.last_seen_at, asset.last_seen_source = datetime.utcnow(), provider[:50]
        return asset, False
    asset, was_new = na.upsert_cloud_asset(db, tenant_id=tenant_id, source=provider, cloud_resource_id=cloud_id,
                                           name=(api.name or api.resource_id)[:255], asset_type="api", vendor=label)
    if key:
        index.setdefault(key, asset)
    return asset, was_new


def _write_api(asset: Any, api: GatewayApi, provider: str, label: str, cloud_id: str, gateway: bool = True) -> None:
    """gateway=False: a connector that finds APIs (CMDB, identity provider, DAST, cloud findings) but does not
    serve them. It fills only what the asset lacks and keeps its vendor record under sources[provider]."""
    props = dict(asset.platform_properties or {})
    now = datetime.utcnow().isoformat()
    mapped = {"gateway": label if gateway else None, "base_url": api.base_url, "version": api.version,
              "auth_type": api.auth_type or (summarise_auth(api.routes) if gateway else None),
              "internet_facing": api.internet_facing, "owner": api.owner}
    if gateway:
        props.update({k: v for k, v in mapped.items() if v is not None})  # a field the gateway lacks keeps what another source wrote
        props.update({"gateway_provider": provider, "routes": api.routes, "gateway_details": api.details,
                      "gateway_raw": keep_raw(api.raw), "gateway_synced_at": now})
    else:
        props.update({k: v for k, v in mapped.items() if v is not None and props.get(k) in (None, "", [])})
        if api.routes and not props.get("routes"):
            props["routes"] = api.routes
    sources = dict(props.get("sources") or {})
    # a finder that reads only what is new since its last sync (pen-test) adds routes, never drops earlier ones
    kept = [r for r in (sources.get(provider) or {}).get("routes") or [] if r.get("path") not in {
        x.get("path") for x in api.routes}]
    sources[provider] = {"label": label, "seen_at": now, **({} if gateway else {
        "base_url": api.base_url, "routes": kept + api.routes, "details": api.details, "raw": keep_raw(api.raw)})}
    props["sources"] = sources
    props["found_by"] = found_by_labels(sources)
    if gateway and api.traffic is not None:
        props["traffic"] = {**api.traffic, "window_hours": TRAFFIC_WINDOW_HOURS}
    asset.platform_properties = props
    asset.platform_kind = "api"
    if gateway or not asset.cloud_resource_id:
        asset.cloud_resource_id = cloud_id
    if gateway or not asset.source_system:
        asset.source_system = provider[:50]
    if api.internet_facing is not None and (gateway or asset.internet_facing is None):
        asset.internet_facing = api.internet_facing
        asset.is_internet_facing = api.internet_facing
    if api.owner and not asset.owner_name:
        asset.owner_name = api.owner[:255]


def upsert_found_apis(db: Session, tenant_id: int, provider: str, label: str,
                      apis: List[GatewayApi]) -> Dict[str, Any]:
    """APIs a non-gateway connector found: one asset per API (merged by base URL with any other source), tagged
    with this source in found_by. No findings: such a source does not see auth or traffic. Never raises."""
    out: Dict[str, Any] = {"found": len(apis), "new": 0, "updated": 0}
    index = _api_index(db, tenant_id)
    for api in apis:
        try:
            api = _clean(api)
            cloud_id = _cloud_id(provider, api.resource_id)
            asset, was_new = _api_asset(db, tenant_id, provider, label, cloud_id, api, index)
            _write_api(asset, api, provider, label, cloud_id, gateway=False)
            out["new" if was_new else "updated"] += 1
        except Exception as exc:  # noqa: BLE001 — one bad API must not poison the run
            logger.warning("%s: API %s not written: %s", provider, api.resource_id, exc)
            out.setdefault("errors", []).append(f"api:{exc.__class__.__name__}")
    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("%s API discovery commit failed", provider)
        out.setdefault("errors", []).append("commit_failed")
    return out


def upsert_apis(db: Session, connector_id: int, provider: str, label: str, prefix: str,
                apis: List[GatewayApi], result: ConnectorSyncResult) -> ConnectorSyncResult:
    """One asset per API, one finding per signal, stale findings of the synced APIs resolved. Never raises."""
    from ....models import CloudConnector, Vulnerability
    from ....services import normalized_assets as na

    connector = db.query(CloudConnector).filter(CloudConnector.id == connector_id).first()
    if not connector:
        result.errors.append("connector_row_not_found")
        return result
    tenant_id = connector.tenant_id
    seen: set = set()
    synced: List[str] = []
    vendor = provider
    index = _api_index(db, tenant_id)
    for api in apis:
        try:
            api = _clean(api)
            cloud_id = _cloud_id(vendor, api.resource_id)
            asset, was_new = _api_asset(db, tenant_id, provider, label, cloud_id, api, index)
            _write_api(asset, api, provider, label, cloud_id)
            result.assets_new += was_new
            result.assets_updated += not was_new
            for s in signals(api):
                vid = ext_id(prefix, f"{api.resource_id}:{s.key}")
                v, new = na.upsert_cloud_vulnerability(
                    db, tenant_id=tenant_id, source=provider, cve_id=None, title=s.title[:500],
                    description=s.description, severity=s.severity, affected_component=(api.name or "")[:255],
                    affected_host=cloud_id, asset_id=asset.id, external_id=vid)
                v.plugin_family, v.recommendation, v.cwe_id = PLUGIN_FAMILY, s.recommendation, s.cwe
                v.affected_url = (api.base_url or "")[:500] or None
                if v.status == "resolved" and v.resolution_notes == AUTO_CLOSED:  # back again: reopen
                    v.status, v.resolved_at, v.resolution_notes = "open", None, None
                seen.add(v.vuln_id)
                result.vulnerabilities_new += new
                result.vulnerabilities_updated += not new
            seen.update(ext_id(prefix, f"{api.resource_id}:{k}") for k in unread(api))
            synced.append(cloud_id)
        except Exception as exc:  # noqa: BLE001 — one bad API must not poison the run
            logger.warning("%s: API %s not written: %s", provider, api.resource_id, exc)
            result.errors.append(f"api:{exc.__class__.__name__}")
    if synced and not result.errors:
        closed = 0
        for i in range(0, len(synced), 500):
            for v in (db.query(Vulnerability).filter(Vulnerability.tenant_id == tenant_id,
                                                     Vulnerability.vuln_id.like(f"{prefix}%"),
                                                     Vulnerability.status == "open",
                                                     Vulnerability.affected_host.in_(synced[i:i + 500]))):
                if v.vuln_id not in seen:
                    v.status, v.resolved_at, v.resolution_notes = "resolved", datetime.utcnow(), AUTO_CLOSED
                    closed += 1
        result.extra["findings_closed"] = closed
    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("%s sync commit failed", provider)
        result.errors.append("commit_failed")
    return result


class ApiGatewayConnector(CloudConnectorBase):
    """Subclasses set provider / display_label / gateway_label / finding_prefix / required_fields and
    implement probe() and fetch_apis(). `self.notes` collects reads that were skipped (e.g. traffic)."""

    gateway_label: str = ""
    finding_prefix: str = ""
    required_fields: Tuple[str, ...] = ()

    def __init__(self, connector_id: int, credentials: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(connector_id, credentials)
        self.notes: List[str] = []

    def validate_credentials(self, payload: Dict[str, Any]) -> None:
        require_master_key()
        if not isinstance(payload, dict):
            raise ConnectorCredentialsInvalid("Credentials must be a JSON object.")
        for key in self.required_fields:
            if not str(payload.get(key) or "").strip():
                raise ConnectorCredentialsInvalid(f"{key} is required.")
        self.check_credentials(payload)

    def check_credentials(self, payload: Dict[str, Any]) -> None:
        """Provider-specific format checks; raise ConnectorCredentialsInvalid."""

    @abc.abstractmethod
    def probe(self) -> str:
        """Cheap read-only call proving the credentials work; returns a short detail line."""

    @abc.abstractmethod
    def fetch_apis(self) -> List[GatewayApi]:
        """Every API the gateway exposes. May raise; sync() records it."""

    def health_check(self) -> ConnectorHealth:
        now = datetime.utcnow().isoformat()
        try:
            self.validate_credentials(self.credentials)
            return ConnectorHealth(status="ok", detail=self.probe(), checked_at=now)
        except Exception as exc:  # noqa: BLE001
            return ConnectorHealth(status="error", detail=str(exc)[:300], checked_at=now)

    def sync(self, db: Session) -> ConnectorSyncResult:
        result = ConnectorSyncResult()
        if not api_discovery_on(self.credentials, default=True):
            result.extra["api_discovery"] = "off"
            return result
        try:
            self.validate_credentials(self.credentials)
            apis = self.fetch_apis()
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s fetch failed: %s", self.provider, exc)
            result.errors.append(f"fetch:{str(exc)[:200]}")
            return result
        result.extra["fetched"] = len(apis)
        if self.notes:
            result.extra["notes"] = self.notes[:50]
        return upsert_apis(db, self.connector_id, self.provider, self.gateway_label, self.finding_prefix, apis, result)
