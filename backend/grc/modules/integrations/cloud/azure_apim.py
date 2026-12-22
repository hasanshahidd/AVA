"""Azure API Management connector (ARM REST, read-only).

    POST https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token   (client credentials, ARM scope)
    GET  /subscriptions/{sub}/providers/Microsoft.ApiManagement/service          every APIM instance
    GET  {service}/policies, {service}/apis, {api}/operations, {api}/policies, {api}/products,
         {product}/policies                                                          (paged via nextLink)
    GET  {service}/reports/byApi      calls per API over the last day (blocked = 401/403/429, failed = errors)
    GET  {service}/reports/byRequest  sample of recent requests: calls with no subscription and no user

The service principal needs only the "API Management Service Reader Role" on the subscription.
Auth is what the gateway ENFORCES: a required subscription key, or a validate-jwt / validate-azure-ad-token /
validate-client-certificate / check-header Authorization policy at global, API or product level.
authenticationSettings is portal documentation only, so it is kept but never counted as auth.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from .api_gateway_base import (MAX_PAGES, TRAFFIC_WINDOW_HOURS, ApiGatewayConnector, GatewayApi,
                               get_json, http, owner_from, version_from)
from .base import ConnectorCredentialsInvalid

ARM = "https://management.azure.com"
API_VERSION = "2022-08-01"
REQUEST_SAMPLE = 1000  # shortcut: byRequest sample per sync; unknown-caller counts are a floor beyond it
_GUID = re.compile(r"^[0-9a-fA-F-]{36}$")
_POLICY_AUTH = (("jwt", r"<validate-(?:jwt|azure-ad-token)\b"), ("mtls", r"<validate-client-certificate\b"),
                ("header-check", r"<check-header[^>]*name=\"Authorization\""))


def policy_auth(xml: str) -> List[str]:
    return [kind for kind, pattern in _POLICY_AUTH if re.search(pattern, xml or "", re.I)]


class AzureApimConnector(ApiGatewayConnector):
    provider = "azure_apim"
    display_label = "Azure API Management"
    gateway_label = "Azure API Management"
    finding_prefix = "APIM-"
    required_fields = ("tenant_id", "client_id", "client_secret", "subscription_id")
    credentials_schema = {
        "type": "object",
        "required": list(required_fields),
        "properties": {"tenant_id": {"type": "string"}, "client_id": {"type": "string"},
                       "client_secret": {"type": "string"}, "subscription_id": {"type": "string"},
                       "service_name": {"type": "string", "description": "Only this APIM instance (optional)"}},
    }
    credentials_template = {"tenant_id": "00000000-0000-0000-0000-000000000000",
                            "client_id": "00000000-0000-0000-0000-000000000000",
                            "client_secret": "", "subscription_id": "00000000-0000-0000-0000-000000000000",
                            "service_name": "", "api_discovery": True}
    setup_summary = ("Register an app in Microsoft Entra ID, create a client secret, and give the app the "
                     "'API Management Service Reader Role' on the subscription (read-only). Leave service_name "
                     "empty to read every API Management instance in the subscription. Encrypted at rest.")

    def check_credentials(self, payload: Dict[str, Any]) -> None:
        for key in ("tenant_id", "client_id", "subscription_id"):
            if not _GUID.match(str(payload.get(key) or "").strip()):
                raise ConnectorCredentialsInvalid(f"{key} must be a GUID.")

    def _token(self) -> str:
        c = self.credentials
        resp = http.post(f"https://login.microsoftonline.com/{c['tenant_id'].strip()}/oauth2/v2.0/token", timeout=30,
                         data={"grant_type": "client_credentials", "client_id": c["client_id"].strip(),
                               "client_secret": c["client_secret"], "scope": f"{ARM}/.default"})
        token = (resp.json() or {}).get("access_token") if resp.status_code == 200 else None
        if not token:
            raise RuntimeError(f"Azure sign-in failed (HTTP {resp.status_code})")
        return token

    def _list(self, path: str, params: Optional[Dict[str, Any]] = None, *, pages: int = MAX_PAGES) -> List[Dict[str, Any]]:
        url, query = f"{ARM}{path}", {"api-version": API_VERSION, **(params or {})}
        out: List[Dict[str, Any]] = []
        for _ in range(pages):
            body = get_json(url, headers=self._auth, params=query) or {}
            out.extend(body.get("value") or [])
            url, query = body.get("nextLink"), None  # nextLink carries its own query
            if not url:
                break
            if not url.startswith(f"{ARM}/"):  # never send the ARM token to another host
                self.notes.append(f"{path}: nextLink to another host not followed")
                break
        return out

    def _services(self) -> List[Dict[str, Any]]:
        self._auth = {"Authorization": f"Bearer {self._token()}"}
        sub = self.credentials["subscription_id"].strip()
        services = self._list(f"/subscriptions/{sub}/providers/Microsoft.ApiManagement/service")
        only = str(self.credentials.get("service_name") or "").strip().lower()
        return [s for s in services if not only or str(s.get("name") or "").lower() == only]

    def probe(self) -> str:
        return f"{len(self._services())} API Management instance(s) readable."

    def fetch_apis(self) -> List[GatewayApi]:
        out: List[GatewayApi] = []
        for svc in self._services():
            out.extend(self._service_apis(svc))
        return out

    def _optional(self, what: str, fn, default):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — a missing optional read never fails the sync
            self.notes.append(f"{what}: {str(exc)[:150]}")
            return default

    def _service_apis(self, svc: Dict[str, Any]) -> List[GatewayApi]:
        sid, sp = svc["id"], svc.get("properties") or {}
        internet = (sp.get("virtualNetworkType") or "None") != "Internal" and sp.get("publicNetworkAccess") != "Disabled"
        global_pol = self._optional(f"{svc.get('name')} global policy", lambda: self._list(f"{sid}/policies"), [])
        global_auth = policy_auth(" ".join((p.get("properties") or {}).get("value") or "" for p in global_pol))
        end = datetime.utcnow()
        window = f"timestamp ge {(end - timedelta(hours=TRAFFIC_WINDOW_HOURS)).strftime('%Y-%m-%dT%H:%M:%SZ')} " \
                 f"and timestamp le {end.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        by_api = self._optional(f"{svc.get('name')} traffic", lambda: self._list(f"{sid}/reports/byApi", {"$filter": window}), None)
        sample = self._optional(f"{svc.get('name')} request sample", lambda: self._list(
            f"{sid}/reports/byRequest", {"$filter": window, "$top": REQUEST_SAMPLE}, pages=1), None)
        anonymous: Dict[str, int] = {}
        for r in sample or []:
            if not r.get("subscriptionId") and not r.get("userId"):
                key = str(r.get("apiId") or "").rsplit("/", 1)[-1]
                anonymous[key] = anonymous.get(key, 0) + 1
        reports = {str(r.get("apiId") or r.get("name") or "").rsplit("/", 1)[-1]: r for r in by_api or []}
        out = []
        for api in self._list(f"{sid}/apis"):
            out.append(self._api(svc, api, internet, global_pol, global_auth, reports, anonymous,
                                 traffic_read=by_api is not None, sample_read=sample is not None))
        return out

    def _api(self, svc, api, internet, global_pol, global_auth, reports, anonymous, *, traffic_read, sample_read) -> GatewayApi:
        aid, p = api["id"], api.get("properties") or {}
        ops = self._list(f"{aid}/operations")
        pols = self._list(f"{aid}/policies")
        kinds = (["subscription-key"] if p.get("subscriptionRequired", True) else []) + global_auth + policy_auth(
            " ".join((x.get("properties") or {}).get("value") or "" for x in pols))
        products, product_pols = [], []
        if not kinds:  # nothing at API / global level: a product policy may still enforce a token
            products = self._list(f"{aid}/products")
            for prod in products:
                product_pols += self._list(f"{prod['id']}/policies")
            kinds = policy_auth(" ".join((x.get("properties") or {}).get("value") or "" for x in product_pols))
        auth = "+".join(sorted(set(kinds))) or "none"
        base = f"/{p.get('path') or ''}".rstrip("/")
        routes = [{"path": f"{base}{(o.get('properties') or {}).get('urlTemplate') or ''}" or "/",
                   "methods": [(o.get("properties") or {}).get("method") or "ANY"], "auth_type": auth,
                   "operation": (o.get("properties") or {}).get("displayName")} for o in ops] or \
                 [{"path": base or "/", "methods": ["ANY"], "auth_type": auth}]
        name = api.get("name") or ""
        row = reports.get(name)
        traffic = None
        if traffic_read:
            row_ = row or {}
            traffic = {"calls": row_.get("callCountTotal", 0), "4xx": row_.get("callCountBlocked", 0),
                       "5xx": row_.get("callCountFailed", 0),
                       "unknown_callers": anonymous.get(name, 0) if sample_read else None}
        contact = p.get("contact") or {}
        gateway = (svc.get("properties") or {}).get("gatewayUrl") or ""
        return GatewayApi(
            resource_id=aid, name=p.get("displayName") or name,
            base_url=f"{gateway}{base}" if gateway else None,
            version=p.get("apiVersion") or version_from(base, p.get("serviceUrl")),
            auth_type=auth,
            internet_facing=internet,
            owner=contact.get("name") or contact.get("email") or owner_from(api.get("tags")),
            routes=routes, traffic=traffic,
            details={"service": svc.get("name"), "backend_url": p.get("serviceUrl"), "protocols": p.get("protocols"),
                     "api_type": p.get("type") or p.get("apiType"), "revision": p.get("apiRevision"),
                     "is_current": p.get("isCurrent"), "subscription_required": p.get("subscriptionRequired", True),
                     "virtual_network": (svc.get("properties") or {}).get("virtualNetworkType")},
            raw={"service": svc, "api": api, "operations": ops, "policies": pols, "global_policies": global_pol,
                 "products": products, "product_policies": product_pols, "report": row})
