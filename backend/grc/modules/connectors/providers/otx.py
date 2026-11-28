"""AlienVault OTX adapter — keyed passive EASM source.

Holds a AlienVault OTX API key so the external attack-surface collector can query
OTX passive DNS for a seed domain (see
`asset_discovery/services/external_collect.py:fetch_otx`, wired through
KEYED_SOURCES). Pull-only: no push side, no periodic connector sync — the row
stores and health-checks the key, exactly like shodan.py.

Auth: `X-OTX-API-KEY: <api_key>` header. Health endpoint: GET /api/v1/users/me.

API docs: https://otx.alienvault.com/api
"""
from __future__ import annotations

import logging

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe

logger = logging.getLogger(__name__)

VENDOR = "AlienVault OTX"
HEALTH_URL = "https://otx.alienvault.com/api/v1/users/me"


class OtxAdapter(EasmSourceAdapter):
    provider = "otx"

    def test_connection(self) -> ConnectionTestResult:
        key = self.credentials.get("api_key")
        if not key:
            return ConnectionTestResult(success=False, message="AlienVault OTX API key missing")

        def check():
            resp = requests.get(HEALTH_URL, headers={"X-OTX-API-KEY": key}, verify=self.verify_ssl, timeout=TEST_TIMEOUT)
            body = ok(VENDOR, resp, "API key check").json() or {}
            return {"username": body.get("username")}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="otx",
    label="AlienVault OTX",
    category="easm_source",
    description="Passive external attack-surface source. Supplies hostnames and addresses from AlienVault OTX passive DNS for domain seeds in asset discovery.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="OTX → Settings → OTX Key."),
    ],
    adapter_cls=OtxAdapter,
    docs_url="https://otx.alienvault.com/api",
)
