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

Device list: the machines whose agent reports to the workspace, from the Log Analytics
`Heartbeat` table (latest heartbeat per Computer over 30 days), queried through the
resource-centric Logs API with a second token for https://api.loganalytics.azure.com:

    POST https://api.loganalytics.azure.com/v1/subscriptions/{sub}/resourceGroups/{rg}
         /providers/Microsoft.OperationalInsights/workspaces/{ws}/query   {"query", "timespan"}

Needs read access to the workspace's logs (Sentinel Reader or Log Analytics Reader).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from .. import guarded_http as requests

from ..base import (ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter,
                    agent_status_from_last_seen)
from ..registry import ProviderField, ProviderMeta
from ._common import (BearerTokenMixin, client_credentials_token, find_cves, http_error,
                      iso_z, parse_ts, require, sev_word)
from ._adapter_kit import same_origin

logger = logging.getLogger(__name__)

_ARM = "https://management.azure.com"
_LOGS = "https://api.loganalytics.azure.com"
_API_VERSION = "2024-03-01"
_PAGE = 200
# The whole latest heartbeat row per machine (every column). ComputerIP is the public (NAT)
# address, so it is never used to match.
_HEARTBEAT_KQL = """Heartbeat
| summarize arg_max(TimeGenerated, *) by Computer
| top {limit} by TimeGenerated desc"""


class SentinelAdapter(BearerTokenMixin, SiemAdapter):
    provider = "sentinel"

    def _fetch_token(self, resource: str = _ARM) -> Tuple[str, float]:
        tenant = self.config.get("tenant_id") or self.credentials.get("tenant_id")
        client_id, secret = require(self.credentials, "Microsoft Sentinel", "client_id", "client_secret")
        if not tenant:
            raise RuntimeError("Microsoft Sentinel is missing tenant_id")
        return client_credentials_token(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            data={"grant_type": "client_credentials", "client_id": client_id,
                  "client_secret": secret, "scope": f"{resource}/.default"},
            label="Microsoft Sentinel", verify=self.verify_ssl, ok=(200,))

    def _workspace_path(self) -> str:
        sub, rg, ws = require(self.config, "Microsoft Sentinel",
                              "subscription_id", "resource_group", "workspace_name")
        return (f"/subscriptions/{sub}/resourceGroups/{rg}"
                f"/providers/Microsoft.OperationalInsights/workspaces/{ws}")

    def _incidents_url(self) -> str:
        return f"{_ARM}{self._workspace_path()}/providers/Microsoft.SecurityInsights/incidents"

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

    devices_optional = True  # needs read on the workspace's logs; incidents still sync without it

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        token, _ = self._fetch_token(_LOGS)
        resp = requests.post(f"{_LOGS}/v1{self._workspace_path()}/query", verify=self.verify_ssl, timeout=120,
                             headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                             json={"query": _HEARTBEAT_KQL.format(limit=max(1, int(limit))), "timespan": "P30D"})
        if resp.status_code != 200:
            raise http_error("Microsoft Sentinel Heartbeat query", resp)
        tables = (resp.json() or {}).get("tables") or []
        if not tables:
            return []
        cols = [c.get("name") for c in tables[0].get("columns") or []]
        return [_heartbeat_to_device(dict(zip(cols, row))) for row in tables[0].get("rows") or []
                if isinstance(row, list)]


def _heartbeat_to_device(r: Dict[str, Any]) -> EndpointDevice:
    private = r.get("ComputerPrivateIPs")
    if isinstance(private, str):  # dynamic columns arrive as JSON text
        try:
            private = json.loads(private)
        except ValueError:
            private = [private]
    ver = ".".join(str(x) for x in (r.get("OSMajorVersion"), r.get("OSMinorVersion")) if x not in (None, ""))
    seen = parse_ts(r["TimeGenerated"]) if r.get("TimeGenerated") else None
    return EndpointDevice(
        device_id=str(r.get("Computer")), host_name=r.get("Computer"),
        ip_address=next((str(ip) for ip in private or [] if ip), None) if isinstance(private, list) else None,
        os_name=" ".join(x for x in (r.get("OSName"), ver) if x) or r.get("OSType") or None,
        agent_status=agent_status_from_last_seen(seen), last_seen=seen, raw=r)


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
