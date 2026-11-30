"""urlscan.io adapter — keyed passive EASM source.

Holds a urlscan.io API key so the external attack-surface collector can search
urlscan's scan history for pages served under a seed domain (hostnames and the
IPs they answered on; see `asset_discovery/services/external_collect.py:fetch_urlscan`,
wired through KEYED_SOURCES). Pull-only: no push side, no periodic connector
sync — the row stores and health-checks the key, exactly like shodan.py.
It surfaces hosts a browser actually reached (microsites, campaign pages)
that DNS-only sources can miss.

Auth: `api-key: <api_key>` header. Health endpoint: GET /api/v1/quotas (no quota spent).

API docs: https://docs.urlscan.io/apis/urlscan-openapi/search
"""
from __future__ import annotations

import logging

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe
from ._saas_http import http

logger = logging.getLogger(__name__)

VENDOR = "urlscan.io"
HEALTH_URL = "https://urlscan.io/api/v1/quotas"


class UrlscanAdapter(EasmSourceAdapter):
    provider = "urlscan"

    def test_connection(self) -> ConnectionTestResult:
        key = self.credentials.get("api_key")
        if not key:
            return ConnectionTestResult(success=False, message="urlscan.io API key missing")

        def check():
            resp = http("GET", HEALTH_URL, label=VENDOR, verify=self.verify_ssl, timeout=TEST_TIMEOUT,
                        headers={"api-key": key, "Accept": "application/json"})
            ok(VENDOR, resp, "API key check")
            return {"key_ok": True}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="urlscan",
    label="urlscan.io",
    category="easm_source",
    description="Passive external attack-surface source. Supplies hostnames and the IPs they served from in urlscan.io scan history for domain seeds in asset discovery.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="urlscan.io → Settings & API → API keys."),
    ],
    adapter_cls=UrlscanAdapter,
    docs_url="https://docs.urlscan.io/apis/urlscan-openapi/search",
)
