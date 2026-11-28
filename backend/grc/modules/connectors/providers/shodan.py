"""Shodan adapter — keyed passive EASM source.

Holds a Shodan API key so the external attack-surface collector can query
Shodan's passive DNS + host data for a seed domain (see
`asset_discovery/services/external_collect.py:fetch_shodan`). Pull-only: there
is no push side and no periodic connector sync — the connector row exists to
store and health-check the key.

Auth: `?key=<api_key>` query param. Health endpoint: GET /api-info.

API docs: https://developer.shodan.io/api
"""
from __future__ import annotations

import logging

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe
from ._saas_http import http

logger = logging.getLogger(__name__)

VENDOR = "Shodan"
SHODAN_API_INFO = "https://api.shodan.io/api-info"


class ShodanAdapter(EasmSourceAdapter):
    provider = "shodan"

    def test_connection(self) -> ConnectionTestResult:
        key = self.credentials.get("api_key")
        if not key:
            return ConnectionTestResult(success=False, message="Shodan API key missing")

        def check():
            # http() keeps transport errors clean: the key rides in the query string,
            # so a raw requests error (which quotes the URL) must never reach the UI.
            resp = http("GET", SHODAN_API_INFO, label=VENDOR, params={"key": key},
                        verify=self.verify_ssl, timeout=TEST_TIMEOUT)
            info = ok(VENDOR, resp, "API key check").json() or {}
            return {"plan": info.get("plan"), "query_credits": info.get("query_credits")}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="shodan",
    label="Shodan",
    category="easm_source",
    description="Passive external attack-surface source. Supplies subdomains, open ports and product/CPE fingerprints for domain seeds in asset discovery.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="Shodan API key (Account → API)."),
    ],
    adapter_cls=ShodanAdapter,
    docs_url="https://developer.shodan.io/api",
)
