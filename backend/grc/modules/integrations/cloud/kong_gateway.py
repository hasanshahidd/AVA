"""Kong Gateway connector (Admin API, or Kong Konnect's control-plane API).

Read-only, GET only:
    {admin_url}/services   /routes   /plugins     (paged: ?size=1000&offset=<offset from the last page>)

admin_url is the Kong Admin API (https://kong-admin.bank.local:8444) or, for Konnect,
https://<region>.api.konghq.com/v2/control-planes/<control-plane-id>/core-entities, which serves the
same entities. Token: an RBAC read-only admin token (sent as Kong-Admin-Token) or a Konnect personal /
system access token (sent as a Bearer token). One asset per Kong service, its routes listed with the
auth plugin that guards each (route, else service, else global plugin).

Traffic: the Admin API has no per-API traffic or caller data, so Kong raises only the no-auth finding.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .api_gateway_base import (MAX_PAGES, ApiGatewayConnector, GatewayApi, get_json, owner_from,
                               summarise_auth, version_from)
from .base import ConnectorCredentialsInvalid

# Kong auth plugins -> auth type. A plugin bound to a consumer is not a gate, so it is ignored.
AUTH_PLUGINS = {
    "key-auth": "api-key", "key-auth-enc": "api-key", "jwt": "jwt", "jwt-signer": "jwt",
    "oauth2": "oauth2", "oauth2-introspection": "oauth2", "openid-connect": "oidc",
    "basic-auth": "basic", "hmac-auth": "hmac", "ldap-auth": "ldap", "ldap-auth-advanced": "ldap",
    "mtls-auth": "mtls", "saml": "saml", "vault-auth": "vault",
}


class KongGatewayConnector(ApiGatewayConnector):
    provider = "kong"
    display_label = "Kong Gateway / Konnect"
    gateway_label = "Kong"
    finding_prefix = "KONG-"
    required_fields = ("admin_url",)
    credentials_schema = {
        "type": "object",
        "required": ["admin_url"],
        "properties": {
            "admin_url": {"type": "string", "description": "Kong Admin API URL, or the Konnect core-entities URL"},
            "token": {"type": "string", "description": "Read-only RBAC admin token or Konnect access token"},
            "proxy_url": {"type": "string", "description": "Public URL of the Kong proxy (optional)"},
            "internet_facing": {"type": "boolean"},
        },
    }
    credentials_template = {"admin_url": "https://kong-admin.example.internal:8444", "token": "",
                            "proxy_url": "https://api.example.com", "internet_facing": True, "api_discovery": True}
    setup_summary = ("Give a read-only Kong admin (RBAC role with GET on services, routes and plugins) or, for "
                     "Konnect, a read-only system access token and the core-entities URL of the control plane. "
                     "proxy_url and internet_facing describe the public side of the gateway. A Kong Admin API on a "
                     "private address must be named in ALLOW_PRIVATE_CONNECTOR_HOSTS on the server. Encrypted at rest.")

    def check_credentials(self, payload: Dict[str, Any]) -> None:
        for key in ("admin_url", "proxy_url"):
            url = str(payload.get(key) or "").strip()
            if url and (urlparse(url).scheme not in ("http", "https") or not urlparse(url).hostname):
                raise ConnectorCredentialsInvalid(f"{key} must be an http(s) URL.")

    def _base(self) -> str:
        return str(self.credentials["admin_url"]).strip().rstrip("/")

    def _headers(self) -> Dict[str, str]:
        token = str(self.credentials.get("token") or "").strip()
        if not token:
            return {}
        if (urlparse(self._base()).hostname or "").endswith("konghq.com"):
            return {"Authorization": f"Bearer {token}"}
        return {"Kong-Admin-Token": token}

    def _list(self, entity: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        params: Dict[str, Any] = {"size": 1000}
        for _ in range(MAX_PAGES):
            page = get_json(f"{self._base()}/{entity}", headers=self._headers(), params=params) or {}
            out.extend(page.get("data") or [])
            offset = page.get("offset")
            if not offset:
                return out
            params = {"size": 1000, "offset": offset}
        self.notes.append(f"{entity}: stopped after {MAX_PAGES} pages")
        return out

    def probe(self) -> str:
        get_json(f"{self._base()}/services", headers=self._headers(), params={"size": 1})
        return "Kong answered: services are readable."

    def fetch_apis(self) -> List[GatewayApi]:
        services, routes, plugins = self._list("services"), self._list("routes"), self._list("plugins")
        auth_on: Dict[str, Dict[str, str]] = {"route": {}, "service": {}, "global": {}}
        for p in plugins:
            kind = AUTH_PLUGINS.get(p.get("name") or "")
            if not kind or p.get("enabled") is False or p.get("consumer"):
                continue
            if (p.get("route") or {}).get("id"):
                auth_on["route"][p["route"]["id"]] = kind
            elif (p.get("service") or {}).get("id"):
                auth_on["service"][p["service"]["id"]] = kind
            else:
                auth_on["global"]["*"] = kind
        by_service: Dict[str, List[Dict[str, Any]]] = {}
        for r in routes:
            sid = (r.get("service") or {}).get("id")
            if sid:
                by_service.setdefault(sid, []).append(r)
            else:
                self.notes.append(f"route {r.get('name') or r.get('id')} has no service; not listed")
        proxy = str(self.credentials.get("proxy_url") or "").strip().rstrip("/")
        facing = self.credentials.get("internet_facing")
        out = []
        for s in services:
            sid = s.get("id")
            mine = by_service.get(sid, [])
            api_routes = []
            for r in mine:
                kind = (auth_on["route"].get(r.get("id")) or auth_on["service"].get(sid)
                        or auth_on["global"].get("*") or "none")
                for path in r.get("paths") or ["/"]:
                    api_routes.append({"path": path, "methods": r.get("methods") or ["ANY"],
                                       "auth_type": kind, "hosts": r.get("hosts") or [], "route": r.get("name") or r.get("id")})
            out.append(GatewayApi(
                resource_id=str(sid), name=s.get("name") or s.get("host") or str(sid),
                base_url=_public_url(proxy, mine),
                version=_tag(s.get("tags"), "version") or version_from(*(rt["path"] for rt in api_routes), s.get("path")),
                auth_type=summarise_auth(api_routes) if api_routes else "unknown",
                internet_facing=facing if isinstance(facing, bool) else None,
                owner=owner_from(s.get("tags")),
                routes=api_routes,
                details={"upstream_url": _upstream(s), "protocols": sorted({p for r in mine for p in r.get("protocols") or []}),
                         "enabled": s.get("enabled", True), "tags": s.get("tags") or [],
                         "konnect": (urlparse(self._base()).hostname or "").endswith("konghq.com")},
                raw={"service": s, "routes": mine,
                     "plugins": [p for p in plugins if (p.get("service") or {}).get("id") == sid
                                 or (p.get("route") or {}).get("id") in {r.get("id") for r in mine}
                                 or not (p.get("service") or p.get("route") or p.get("consumer"))]}))
        return out


def _tag(tags: Any, key: str) -> Optional[str]:
    for t in tags or []:
        k, _, v = str(t).partition(":")
        if k.strip().lower() == key and v.strip():
            return v.strip()
    return None


def _upstream(s: Dict[str, Any]) -> Optional[str]:
    if not s.get("host"):
        return None
    return f"{s.get('protocol') or 'http'}://{s['host']}:{s.get('port') or 80}{s.get('path') or ''}"


def _public_url(proxy: str, routes: List[Dict[str, Any]]) -> Optional[str]:
    for r in routes:
        path = (r.get("paths") or ["/"])[0]
        if r.get("hosts"):
            scheme = "https" if "https" in (r.get("protocols") or ["https"]) else "http"
            return f"{scheme}://{r['hosts'][0]}{path}"
        if proxy:
            return f"{proxy}{path}"
    return proxy or None
