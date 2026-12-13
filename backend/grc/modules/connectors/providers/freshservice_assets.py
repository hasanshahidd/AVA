"""Freshservice asset (CMDB) adapter — configuration-item import.

Reads assets via `GET /api/v2/assets?include=type_fields&page=&per_page=100`
with HTTP Basic (`<api key>:X`) → `{"assets": [...]}`. Asset-type specific
attributes live in `type_fields`, whose keys carry the asset-type id as a
suffix (`hostname_21000123`, `serial_number_21000123`, ...), so they are read
by prefix. Vendor / product / location are numeric references and are not
guessed. Pull-only.

API reference: https://api.freshservice.com/#view_all_assets
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, probe

LABEL = "Freshservice"
_PAGE = 100  # Freshservice per_page maximum
_SUFFIX = re.compile(r"_\d+$")


class FreshserviceAssetsAdapter(CmdbAdapter):
    provider = "freshservice_assets"

    def _page(self, page: int, size: int, include: bool = True) -> List[Dict[str, Any]]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: API key is missing")
        params: Dict[str, Any] = {"page": page, "per_page": size}
        if include:
            params["include"] = "type_fields"
        resp = http("GET", f"{base_url(self.console_url, LABEL)}/api/v2/assets", label=LABEL,
                    verify=self.verify_ssl, auth=(key, "X"), params=params,
                    headers={"Content-Type": "application/json"})
        return (check(resp, LABEL, "asset read").json() or {}).get("assets") or []

    def test_connection(self) -> ConnectionTestResult:
        def run():
            self._page(1, 1, include=False)
            return {"endpoint": "/api/v2/assets"}
        return probe(LABEL, run, "Connected to Freshservice: read access to assets.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read is cheap at this cap and the upsert is idempotent.
        cis: List[ConfigurationItem] = []
        page = 1
        while len(cis) < limit:
            rows = self._page(page, _PAGE)
            cis.extend(_to_ci(a) for a in rows)
            if not rows:  # stop on an empty page: the server may cap per_page below ours
                break
            page += 1
        return cis[:limit]


def _to_ci(a: Dict[str, Any]) -> ConfigurationItem:
    tf = {_SUFFIX.sub("", k): v for k, v in (a.get("type_fields") or {}).items()}
    g = lambda k: (str(tf.get(k)).strip() or None) if tf.get(k) not in (None, "") else None  # noqa: E731
    name = (a.get("name") or "").strip() or g("hostname") or g("serial_number") or ""
    os_name = " ".join(x for x in (g("os"), g("os_version")) if x) or None
    host = g("hostname")
    return ConfigurationItem(
        source_id=str(a.get("display_id") or a.get("id") or name), name=name,
        host_name=host, fqdn=f"{host}.{g('domain')}" if host and g("domain") and "." not in host else None,
        ip_address=g("computer_ip_address") or g("ip_address"), mac_address=g("mac_address"),
        # Whole record (list + include=type_fields returns every attribute), type_fields keyed without the
        # asset-type suffix so registered paths read the same for every type: https://api.freshservice.com/#view_all_assets
        serial_number=g("serial_number"), os_name=os_name, status=g("asset_state"), raw={**a, "type_fields": tf},
        criticality=(str(a.get("impact")).strip() or None) if a.get("impact") else None,  # low / medium / high
    )


META = ProviderMeta(
    provider="freshservice_assets",
    label="Freshservice CMDB",
    category="cmdb",
    description="Import assets from the Freshservice CMDB with hostname, IP, MAC, serial and OS into your asset inventory.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Freshservice URL", kind="url",
                      placeholder="https://yourcompany.freshservice.com", is_credential=False),
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="API key of an agent with permission to view assets."),
    ],
    adapter_cls=FreshserviceAssetsAdapter,
    docs_url="https://api.freshservice.com/#view_all_assets",
)
