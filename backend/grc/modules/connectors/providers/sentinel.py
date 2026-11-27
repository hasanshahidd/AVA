"""Microsoft Sentinel adapter — SIEM inbound.

Pulls open incidents from a Sentinel workspace through the Azure Resource
Manager SecurityInsights API:

    GET https://management.azure.com/subscriptions/{sub}/resourceGroups/{rg}
        /providers/Microsoft.OperationalInsights/workspaces/{ws}
        /providers/Microsoft.SecurityInsights/incidents?api-version=2024-03-01

Auth: Entra ID (Azure AD) OAuth2 client credentials, scope
https://management.azure.com/.default. The app registration needs the
**Microsoft Sentinel Reader** role on the workspace (or its resource group).
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import (BearerTokenMixin, client_credentials_token, find_cves, http_error,
                      iso_z, parse_ts, require, sev_word)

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
        url: Optional[str] = self._incidents_url()
        params: Optional[Dict[str, Any]] = {
            "api-version": _API_VERSION, "$filter": flt,
            "$orderby": "properties/lastModifiedTimeUtc desc", "$top": min(limit, _PAGE),
        }
        events: List[SecurityEvent] = []
        while url and len(events) < limit:
            resp = self._authed("get", url, params=params)
            if resp.status_code != 200:
                raise http_error("Microsoft Sentinel incidents", resp)
            body = resp.json() or {}
            events.extend(_incident_to_event(i) for i in body.get("value") or [])
            url, params = body.get("nextLink"), None  # nextLink already carries the query
        return events[:limit]


def _incident_to_event(item: Dict[str, Any]) -> SecurityEvent:
    p = item.get("properties") or {}
    return SecurityEvent(
        source_event_id=str(item.get("name") or p.get("incidentNumber")),
        timestamp=parse_ts(p.get("createdTimeUtc") or p.get("lastModifiedTimeUtc")),
        severity=sev_word(p.get("severity")),
        rule_name=p.get("title") or "sentinel_incident",
        cve_ids=find_cves(p.get("title"), p.get("description"), p.get("labels")),
        affected_host=None,  # entities need a per-incident call; title/description carry the host
        affected_ip=None,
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
