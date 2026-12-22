"""API discovery from connectors (main framework): the "API discovery" switch per connector, and the finders that
turn what a connector already reads (or one more documented read-only call of the same vendor) into API assets.

The assets are written by the API gateway connectors' own writer (integrations.cloud.api_gateway_base
.upsert_found_apis): one asset per API, merged with any other source by normalised base URL, every vendor field kept
under platform_properties.sources[<provider>].raw, and the source listed in platform_properties.found_by.

Finders (provider -> what they read):
  * pen-test / DAST (Burp Enterprise, Acunetix, Invicti, Cobalt, HackerOne, Bugcrowd): the URL of each finding
    the sync pulled, when it is an API URL (an /api, /rest, /graphql, /v1 ... segment, an api.* host) or the
    vendor marks the tested asset as an API (Cobalt asset_type "api"). No extra call.
  * CMDB (all nine): configuration items whose class / type names an API or web service (a CMDB read with its CI
    class or table set to one, e.g. ServiceNow cmdb_ci_endpoint_http). No extra call.
  * Auth0: the tenant's APIs (GET /api/v2/resource-servers, scope read:resource_servers).
  * Okta: the authorization servers and their audiences (GET /api/v1/authorizationServers).
  * Microsoft Entra ID: app registrations that expose an API (GET /applications; Application.Read.All or the
    Directory.Read.All the AI app list already uses).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

from .registry import ProviderField

logger = logging.getLogger(__name__)

KEY = "api_discovery"  # same switch name as the cloud connectors (api_gateway_base.API_DISCOVERY)
PENTEST = ("burp_enterprise", "acunetix", "invicti", "cobalt", "hackerone", "bugcrowd")
CMDB = ("servicenow_cmdb", "bmc_helix_cmdb", "broadcom_cmdb", "device42", "lansweeper", "glpi", "snipeit",
        "freshservice_assets", "itop")

# A path segment that starts an API: /api, /rest, /graphql, /v2 ... (the base URL ends at it, plus a version after it)
_MARKER = re.compile(r"^(api|apis|rest|graphql|gql|soap|odata|ws|v\d+(\.\d+)*)$", re.I)
_VERSION = re.compile(r"^v\d+(\.\d+)*$", re.I)
_API_HOST = re.compile(r"^(api|apis|graphql|gateway|apigw)([.-]|\d)", re.I)
# A CMDB class / type naming an API or web service (cmdb_ci_api..., "Web Service", "HTTP(S) Endpoint", ...)
_API_CLASS = re.compile(r"(?<![a-z])(apis?|web[ _-]?services?|graphql|soap|openapi|swagger|"
                        r"https?(\(s\))?[ _-]?endpoints?|endpoints?[ _-]?https?)(?![a-z])", re.I)


def toggle_field(provider: str) -> Optional[ProviderField]:
    """The setup form's "API discovery" switch for a provider that has a finder (off by default here: none of these
    connectors is a gateway, WAF, cloud or Kubernetes source)."""
    if provider not in FINDERS:
        return None
    return ProviderField(key=KEY, label="API discovery", kind="toggle", required=False, is_credential=False,
                         placeholder="Add the APIs this connector reports to the API list",
                         help_text=HELP.get(provider, "Each API becomes an asset, tagged with this connector "
                                                      "in 'found by'."))


def add_toggle(meta: Any) -> None:
    """Registry hook. A provider without a finder never shows the switch, even one built from another's field list."""
    field = toggle_field(meta.provider)
    rest = [f for f in meta.fields if f.key != KEY]
    meta.fields = [*rest, field] if field else rest


# ─── Shared URL helpers ─────────────────────────────────────────────

def split_api_url(url: str, force: bool = False):
    """(base URL, route) of an API URL, or None when the URL is not one. The base ends at the first API segment
    (/api, /rest, /v1 ...) and the version right after it; force=True keeps a non-API-looking URL (origin + path)."""
    sp = urlsplit((url or "").strip())
    if sp.scheme not in ("http", "https") or not sp.hostname:
        return None
    origin = f"{sp.scheme}://{sp.netloc}"
    segs = [s for s in sp.path.split("/") if s]
    for i, seg in enumerate(segs):
        if _MARKER.match(seg):
            end = i + 2 if i + 1 < len(segs) and not _VERSION.match(seg) and _VERSION.match(segs[i + 1]) else i + 1
            return f"{origin}/{'/'.join(segs[:end])}", "/" + "/".join(segs[end:])
    if force or _API_HOST.match(sp.hostname):
        return origin, sp.path or "/"
    return None


def _version(base: str) -> Optional[str]:
    seg = base.rstrip("/").rsplit("/", 1)[-1]
    return seg.lower() if _VERSION.match(seg) else None


def _first_url(*values: Any) -> Optional[str]:
    for v in values:
        if isinstance(v, str) and v.strip().lower().startswith(("http://", "https://")):
            return v.strip()
    return None


# ─── Finders ────────────────────────────────────────────────────────

def pentest_apis(adapter: Any) -> list:
    """APIs among the URLs of the findings this sync pulled (adapter.exploits). One API per base URL; its routes
    are the paths the findings were on; every finding record kept."""
    from ..integrations.cloud.api_gateway_base import GatewayApi
    apis: Dict[str, Any] = {}
    for conf in getattr(adapter, "exploits", None) or []:
        raw = conf.raw or {}
        url = (conf.finding or {}).get("url")
        marked = str(((raw.get("asset") or {}) if isinstance(raw.get("asset"), dict) else {}).get("asset_type")
                     or "").lower() == "api"
        got = split_api_url(url or "", force=marked)
        if not got:
            continue
        base, route = got
        api = apis.get(base)
        if api is None:
            api = apis[base] = GatewayApi(resource_id=base, name=base.split("://", 1)[-1], base_url=base,
                                          version=_version(base), details={"finding_ids": []}, raw={"findings": []})
        if not any(r["path"] == route for r in api.routes):
            api.routes.append({"path": route, "methods": ["ANY"], "auth_type": "unknown"})
        api.details["finding_ids"].append(conf.source_id)
        api.raw["findings"].append(raw)
    return list(apis.values())


def cmdb_apis(adapter: Any) -> list:
    """Configuration items whose class / type names an API (adapter.cis, the CIs this sync read)."""
    from ..integrations.cloud.api_gateway_base import GatewayApi
    out = []
    for ci in getattr(adapter, "cis", None) or []:
        raw = ci.raw or {}
        kinds = " ".join(str(v) for v in (ci.ci_type, raw.get("sys_class_name"), raw.get("class"),
                                          raw.get("type"), raw.get("category")) if v)
        if not _API_CLASS.search(kinds):
            continue
        url_keys = [k for k in raw if re.search(r"url|uri|endpoint|address|href", str(k), re.I)]
        base = _first_url(*(raw[k] for k in url_keys)) or (f"https://{ci.fqdn}" if ci.fqdn else None)
        out.append(GatewayApi(resource_id=str(ci.source_id), name=ci.name or str(ci.source_id), base_url=base,
                              version=_version(base or ""), owner=ci.owner,
                              details={"ci_type": ci.ci_type, "environment": ci.environment,
                                       "criticality": ci.criticality, "status": ci.status},
                              raw=raw))
    return out


def auth0_apis(adapter: Any) -> list:
    """Auth0 APIs (resource servers), the tenant's own Management API left out."""
    from ..integrations.cloud.api_gateway_base import GatewayApi
    from .providers._adapter_kit import ok
    rows: List[Dict[str, Any]] = []
    for page in range(1000):  # shortcut: 50,000 APIs at most; Auth0 caps a tenant far lower
        body = ok("Auth0", adapter._get("/api/v2/resource-servers", {"page": page, "per_page": 50}),
                  "API list (resource servers)").json()
        batch = body.get("resource_servers") if isinstance(body, dict) else body
        batch = [r for r in batch or [] if isinstance(r, dict)]
        rows += batch
        if len(batch) < 50:
            break
    return [GatewayApi(resource_id=str(r.get("id") or r.get("identifier")), name=r.get("name") or r.get("identifier"),
                       base_url=_first_url(r.get("identifier")), auth_type="oauth2",
                       details={"identifier": r.get("identifier"), "scopes": [s.get("value") for s in
                                                                              r.get("scopes") or [] if isinstance(s, dict)]},
                       raw=r)
            for r in rows if not r.get("is_system") and (r.get("id") or r.get("identifier"))]


def okta_apis(adapter: Any) -> list:
    """Okta authorization servers: each guards an API (its audience)."""
    from ..integrations.cloud.api_gateway_base import GatewayApi
    rows = list(adapter._pages("/api/v1/authorizationServers", {"limit": 200}, "authorization server list"))
    return [GatewayApi(resource_id=str(r["id"]), name=r.get("name") or r["id"],
                       base_url=_first_url(*(r.get("audiences") or [])), auth_type="oauth2",
                       details={"audiences": r.get("audiences"), "issuer": r.get("issuer"), "status": r.get("status")},
                       raw=r)
            for r in rows if r.get("id")]


def entra_apis(adapter: Any) -> list:
    """Entra app registrations that expose an API (delegated scopes or an identifier URI)."""
    from ..integrations.cloud.api_gateway_base import GatewayApi
    from .base import SYNC_LIMITS
    from .providers.entra import VENDOR, graph_list
    rows = graph_list(adapter._get, VENDOR, "/applications", {"$top": 999}, SYNC_LIMITS["assets"],
                      "app registration list")
    out = []
    for r in rows:
        api = r.get("api") or {}
        if not (api.get("oauth2PermissionScopes") or r.get("identifierUris")):
            continue
        out.append(GatewayApi(resource_id=str(r.get("id") or r.get("appId")), name=r.get("displayName") or r.get("appId"),
                              base_url=_first_url(*(r.get("identifierUris") or [])), auth_type="oauth2",
                              details={"app_id": r.get("appId"), "identifier_uris": r.get("identifierUris"),
                                       "scopes": [s.get("value") for s in api.get("oauth2PermissionScopes") or []
                                                  if isinstance(s, dict)]},
                              raw=r))
    return out


FINDERS: Dict[str, Callable[[Any], list]] = {
    **{p: pentest_apis for p in PENTEST}, **{p: cmdb_apis for p in CMDB},
    "auth0": auth0_apis, "okta": okta_apis, "entra": entra_apis,
}
HELP = {
    **{p: "APIs among the URLs of the findings each sync pulls (an /api, /rest, /graphql or /v1 path, an api.* host)."
       for p in PENTEST},
    **{p: "Configuration items whose class or type is an API or web service (set the CI class / table to one)."
       for p in CMDB},
    "auth0": "Reads the tenant's APIs (resource servers): one more read, needs the read:resource_servers scope.",
    "okta": "Reads the authorization servers and their audiences: one more read, a read-only admin has it.",
    "entra": "Reads app registrations that expose an API: one more read, needs Application.Read.All "
             "(or Directory.Read.All).",
}


def discover_apis(adapter: Any, conn: Any, db: Any, result: Any) -> None:
    """After a sync: when the connection's switch is on, write the APIs its finder reports. Never fails the sync."""
    from ..integrations.cloud.api_gateway_base import api_discovery_on, upsert_found_apis
    from .registry import get_provider_meta
    finder = FINDERS.get(conn.integration_type)
    if finder is None or not api_discovery_on(conn.provider_config or {}, default=False):
        return
    meta = get_provider_meta(conn.integration_type)
    try:
        apis = finder(adapter)
    except Exception as exc:  # noqa: BLE001 - an extra read the credentials lack must not fail the sync
        logger.warning("%s API discovery skipped: %s", conn.integration_type, exc)
        result.details["api_discovery"] = {"error": str(exc)[:300]}
        return
    result.details["api_discovery"] = upsert_found_apis(db, conn.tenant_id, conn.integration_type,
                                                        meta.label if meta else conn.integration_type, apis)
