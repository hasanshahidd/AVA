"""Netlas.io adapter — keyed passive EASM source.

Holds a Netlas API key so the external attack-surface collector can search
Netlas' domain index (subdomains and their A records) for a seed domain (see
`asset_discovery/services/external_collect.py:fetch_netlas`, wired through
KEYED_SOURCES). Pull-only: no push side, no periodic connector sync — the row
stores and health-checks the key, exactly like shodan.py.

Auth: `Authorization: Bearer <api_key>` (the older X-API-Key header is deprecated).
Health endpoint: GET https://app.netlas.io/api/users/current/ (profile; no search quota spent).

API docs: https://docs.netlas.io/automation/
"""
from __future__ import annotations

import logging

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe
from ._saas_http import http

logger = logging.getLogger(__name__)

VENDOR = "Netlas"
HEALTH_URL = "https://app.netlas.io/api/users/current/"


class NetlasAdapter(EasmSourceAdapter):
    provider = "netlas"

    def test_connection(self) -> ConnectionTestResult:
        key = self.credentials.get("api_key")
        if not key:
            return ConnectionTestResult(success=False, message="Netlas API key missing")

        def check():
            resp = http("GET", HEALTH_URL, label=VENDOR, verify=self.verify_ssl, timeout=TEST_TIMEOUT,
                        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
            ok(VENDOR, resp, "API key check")
            return {"key_ok": True}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="netlas",
    label="Netlas.io",
    category="easm_source",
    description="Passive external attack-surface source. Supplies subdomains and their DNS A records from the Netlas domain index for domain seeds in asset discovery.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="Netlas → Profile → API key."),
    ],
    adapter_cls=NetlasAdapter,
    docs_url="https://docs.netlas.io/automation/",
)
