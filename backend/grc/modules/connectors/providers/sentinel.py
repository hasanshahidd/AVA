"""Microsoft Sentinel adapter — SIEM inbound.

Pulls open incidents from a Sentinel workspace through the Azure Resource
Manager SecurityInsights API:

    GET https://management.azure.com/subscriptions/{sub}/resourceGroups/{rg}
        /providers/Microsoft.OperationalInsights/workspaces/{ws}
        /providers/Microsoft.SecurityInsights/incidents?api-version=2024-03-01

Each incident's IP / host / account entities come from
POST .../incidents/{id}/entities (the list carries none).

Auth: Entra ID (Azure AD) OAuth2 client credentials, scope
https://management.azure.com/.default. The app registration needs the
**Microsoft Sentinel Reader** role on the workspace (or its resource group).
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import (BearerTokenMixin, client_credentials_token, find_cves, http_error,
                      iso_z, parse_ts, require, sev_word)
from ._adapter_kit import same_origin

logger = logging.getLogger(__name__)

_ARM = "https://management.azure.com"
_API_VERSION = "2024-03-01"
_PAGE = 200


class SentinelAdapter(BearerTokenMixin, SiemAdapter):
    provider = "sentinel"

    def _fetch_token(self) -> Tuple[str, float]:
        tenant = self.config.get("tenant_id") or self.credentials.get("tenant_id")
        client_id, secret = require(self.credentials, "Microsoft Sentinel", "client_id", "client_secret")
        if not tenant:
            raise RuntimeError("Microsoft Sentinel is missing tenant_id")
        return client_credentials_token(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            data={"grant_type": "client_credentials", "client_id": client_id,
                  "client_secret": secret, "scope": f"{_ARM}/.default"},
            label="Microsoft Sentinel", verify=self.verify_ssl, ok=(200,))

    def _incidents_url(self) -> str:
        sub, rg, ws = require(self.config, "Microsoft Sentinel",
                              "subscription_id", "resource_group", "workspace_name")
        return (f"{_ARM}/subscriptions/{sub}/resourceGroups/{rg}"
                f"/providers/Microsoft.OperationalInsights/workspaces/{ws}"
                f"/providers/Microsoft.SecurityInsights/incidents")

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = self._authed("get", self._incidents_url(),
                                params={"api-version": _API_VERSION, "$top": 1})
            if resp.status_code == 200:
                return ConnectionTestResult(success=True, message="Connected to Microsoft Sentinel.")
            if resp.status_code == 403:
                return ConnectionTestResult(
                    success=False,
                    message="Authenticated, but the app lacks the Microsoft Sentinel Reader role on the workspace (403).")
            return ConnectionTestResult(success=False, message=str(http_error("Microsoft Sentinel", resp)))
        except Exception as exc:
            logger.warning("Sentinel test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        flt = "properties/status ne 'Closed'"
        if since:
            flt += f" and properties/lastModifiedTimeUtc gt {iso_z(since)}"
        base = self._incidents_url()
        url: Optional[str] = base
        params: Optional[Dict[str, Any]] = {
            "api-version": _API_VERSION, "$filter": flt,
            "$orderby": "properties/lastModifiedTimeUtc desc", "$top": min(limit, _PAGE),
        }
        items: List[Dict[str, Any]] = []
        while url and len(items) < limit:
            resp = self._authed("get", url, params=params)
            if resp.status_code != 200:
                raise http_error("Microsoft Sentinel incidents", resp)
            body = resp.json() or {}
            items.extend(i for i in body.get("value") or [] if isinstance(i, dict))
            url, params = body.get("nextLink"), None  # nextLink already carries the query
            if url and not same_origin(url, _ARM):
                raise RuntimeError("Microsoft Sentinel returned a nextLink outside management.azure.com")
        return [_incident_to_event(i, self._entities(base, i)) for i in items[:limit]]

    def _entities(self, base: str, item: Dict[str, Any]) -> Dict[str, Any]:
        """Source IP / host / account of an incident: POST incidents/{id}/entities
        (the incident summary carries no entities). A failed lookup keeps the incident."""
        name = item.get("name")
        if not name:
            return {}
        try:
            resp = self._authed("post", f"{base}/{quote(str(name), safe='')}/entities",
                                params={"api-version": _API_VERSION})
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sentinel entities lookup failed: %s", exc)
            return {}
        if resp.status_code != 200:
            logger.warning("Sentinel entities lookup for an incident returned %s", resp.status_code)
            return {}
        found: Dict[str, Any] = {}
        for ent in (resp.json() or {}).get("entities") or []:
            kind, props = ent.get("kind"), ent.get("properties") or {}
            if kind == "Ip" and props.get("address"):
                found.setdefault("ip", props["address"])
            elif kind == "Host" and props.get("hostName"):
                found.setdefault("host", props["hostName"])
            elif kind == "Account" and props.get("accountName"):
                upn = props.get("upnSuffix")
                found.setdefault("user", f"{props['accountName']}@{upn}" if upn else props["accountName"])
        return found


def _incident_to_event(item: Dict[str, Any], ents: Dict[str, Any]) -> SecurityEvent:
    p = item.get("properties") or {}
    return SecurityEvent(
        source_event_id=str(item.get("name") or p.get("incidentNumber")),
        timestamp=parse_ts(p.get("firstActivityTimeUtc") or p.get("createdTimeUtc") or p.get("lastModifiedTimeUtc")),
        severity=sev_word(p.get("severity")),
        rule_name=p.get("title") or "sentinel_incident",
        cve_ids=find_cves(p.get("title"), p.get("description"), p.get("labels")),
        affected_host=ents.get("host"),
        affected_ip=ents.get("ip"),
        user=ents.get("user"),
        message=p.get("description"),
        raw=item,
    )


META = ProviderMeta(
    provider="sentinel",
    label="Microsoft Sentinel",
    category="siem",
    description="Pull open incidents from a Microsoft Sentinel workspace. CVE-tagged and high-severity incidents surface as active-exploitation signals.",
    auth_method="oauth2",
    fields=[
        ProviderField(key="tenant_id", label="Entra ID Tenant ID", kind="text", is_credential=False,
                      help_text="Directory (tenant) ID of the app registration."),
        ProviderField(key="client_id", label="Application (Client) ID", kind="text"),
        ProviderField(key="client_secret", label="Client Secret", kind="password"),
        ProviderField(key="subscription_id", label="Subscription ID", kind="text", is_credential=False),
        ProviderField(key="resource_group", label="Resource group", kind="text", is_credential=False,
                      help_text="Resource group of the Log Analytics workspace."),
        ProviderField(key="workspace_name", label="Workspace name", kind="text", is_credential=False,
                      help_text="Log Analytics workspace that Sentinel is enabled on."),
    ],
    adapter_cls=SentinelAdapter,
    oauth_scopes=["Microsoft Sentinel Reader"],
    docs_url="https://learn.microsoft.com/en-us/rest/api/securityinsights/incidents/list",
)
