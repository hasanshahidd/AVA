"""Lansweeper adapter — configuration-item import (Lansweeper Data API).

GraphQL at `https://api.lansweeper.com/api/v2/graphql`, header
`Authorization: Token <personal access token>`. Assets are read with
`site(id) { assetResources(assetPagination: {limit, page, cursor}, fields: [...]) }`
→ `{total, pagination {next}, items}`; the first page is `FIRST`, then `NEXT`
with the returned cursor. Items come back as nested objects keyed by the
requested field paths (`assetBasicInfo.name` → `{"assetBasicInfo": {"name": ...}}`).
One request per page (at most 30 paths): the matching paths plus the risk fields only. Installed software and
CVEs are not read: connectors bring risk fields only, CAIVA's own scans give software and CVEs. Pull-only.

API reference: https://developer.lansweeper.com/docs/data-api/get-started/welcome
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from ._saas_http import base_url, check, http, probe

LABEL = "Lansweeper"
_DEFAULT_URL = "https://api.lansweeper.com/api/v2/graphql"
_PAGE = 500
_FIELDS = [
    "key", "assetBasicInfo.name", "assetBasicInfo.type", "assetBasicInfo.ipAddress",
    "assetBasicInfo.mac", "assetBasicInfo.fqdn", "assetCustom.serialNumber",
    "assetCustom.manufacturer", "assetCustom.model", "assetCustom.location",
    "assetCustom.stateName", "operatingSystem.caption",
    # the Risk Posture fields (asset_fields.py)
    "assetBasicInfo.lastSeen", "assetCustom.warrantyDate", "assetCustom.lastPatched",
    "antiviruses.enabled", "antiviruses.upToDate",
    "recognitionInfo.osMetadata.endOfSupportDate", "recognitionInfo.modelMetadata.endOfSupportDate",
    "airWatchDevice.compromisedStatus", "mobileDeviceManagement.isEncrypted",
]


def _assets_query(site_id: str, page: str, cursor: Optional[str], fields: List[str] = _FIELDS) -> str:
    # Literals inlined (JSON string escaping is valid GraphQL) so no schema
    # input-type names have to be declared for variables.
    cur = f", cursor: {json.dumps(cursor)}" if cursor else ""
    return (f"query {{ site(id: {json.dumps(site_id)}) {{ assetResources("
            f"assetPagination: {{limit: {_PAGE}, page: {page}{cur}}}, fields: {json.dumps(fields)}) "
            f"{{ total pagination {{ next }} items }} }} }}")


_SITES_QUERY = "query { authorizedSites { sites { id name } } }"


class LansweeperAdapter(CmdbAdapter):
    provider = "lansweeper"

    def _gql(self, query: str, variables: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError(f"{LABEL}: personal access token is missing")
        url = base_url(self.console_url or _DEFAULT_URL, LABEL)
        resp = http("POST", url, label=LABEL, verify=self.verify_ssl,
                    headers={"Authorization": f"Token {token}", "Content-Type": "application/json"},
                    json={"query": query, "variables": variables or {}})
        body = check(resp, LABEL, "query").json() or {}
        if body.get("errors"):
            msg = "; ".join(str(e.get("message")) for e in body["errors"] if isinstance(e, dict))
            raise RuntimeError(f"{LABEL}: GraphQL error: {msg[:200]}")
        return body.get("data") or {}

    def _site_id(self) -> str:
        site = (self.config.get("site_id") or "").strip()
        if not site:
            raise RuntimeError(f"{LABEL}: site id is not configured")
        return site

    def test_connection(self) -> ConnectionTestResult:
        def run():
            sites = ((self._gql(_SITES_QUERY).get("authorizedSites") or {}).get("sites")) or []
            site = self._site_id()
            if not any(s.get("id") == site for s in sites):
                raise RuntimeError(f"{LABEL}: token has no access to site '{site}'")
            return {"site_id": site, "sites_visible": len(sites)}
        return probe(LABEL, run, "Connected to Lansweeper: site is accessible.")

    def _read(self, fields: List[str], limit: int) -> List[Dict[str, Any]]:
        """Up to `limit` assets with `fields`."""
        items: List[Dict[str, Any]] = []
        page, cursor = "FIRST", None
        while len(items) < limit:
            res = (self._gql(_assets_query(self._site_id(), page, cursor, fields)).get("site") or {}) \
                .get("assetResources") or {}
            got = [i for i in res.get("items") or [] if isinstance(i, dict)][:limit - len(items)]
            items.extend(got)
            cursor = (res.get("pagination") or {}).get("next")
            if not got or not cursor:
                break
            page = "NEXT"
        return items[:limit]

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        return [_to_ci(i) for i in self._read(_FIELDS, limit)]


def _to_ci(item: Dict[str, Any]) -> ConfigurationItem:
    def g(path: str) -> Optional[str]:
        cur: Any = item
        for part in path.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        return (str(cur).strip() or None) if cur not in (None, "") else None
    name = g("assetBasicInfo.name") or g("assetCustom.serialNumber") or ""
    return ConfigurationItem(
        source_id=g("key") or name, name=name, ci_type=g("assetBasicInfo.type"),
        host_name=g("assetBasicInfo.name"), fqdn=g("assetBasicInfo.fqdn"),
        ip_address=g("assetBasicInfo.ipAddress"), mac_address=g("assetBasicInfo.mac"),
        serial_number=g("assetCustom.serialNumber"), manufacturer=g("assetCustom.manufacturer"),
        model=g("assetCustom.model"), os_name=g("operatingSystem.caption"),
        location=g("assetCustom.location"), status=g("assetCustom.stateName"), raw=item,
    )


META = ProviderMeta(
    provider="lansweeper",
    label="Lansweeper",
    category="cmdb",
    description="Import discovered assets from a Lansweeper site (Data API) with IP, MAC, FQDN, serial, model and OS.",
    auth_method="token",
    fields=[
        ProviderField(key="api_token", label="Personal access token", kind="password", required=True,
                      help_text="Lansweeper Data API personal access token with read access to the site."),
        ProviderField(key="site_id", label="Site id", kind="text", required=True, is_credential=False,
                      help_text="Lansweeper site id to import assets from."),
        ProviderField(key="console_url", label="GraphQL endpoint", kind="url", required=False,
                      placeholder=_DEFAULT_URL, is_credential=False,
                      help_text="Only change for a regional or proxied endpoint."),
    ],
    adapter_cls=LansweeperAdapter,
    docs_url="https://developer.lansweeper.com/docs/data-api/get-started/welcome",
)
