"""FOFA adapter — keyed passive EASM source.

Holds a FOFA API key so the external attack-surface collector can query
FOFA's internet-asset search (hosts, IPs, ports, protocols) for a seed domain (see
`asset_discovery/services/external_collect.py:fetch_fofa`, wired through
KEYED_SOURCES). Pull-only: no push side, no periodic connector sync — the row
stores and health-checks the key, exactly like shodan.py.

Auth: `key=<api_key>` query param (plus `email=` for legacy accounts). Health endpoint: GET /api/v1/info/my.

API docs: https://en.fofa.info/api
"""
from __future__ import annotations

import logging

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe
from ._saas_http import http

logger = logging.getLogger(__name__)

VENDOR = "FOFA"
HEALTH_URL = "https://fofa.info/api/v1/info/my"


class FofaAdapter(EasmSourceAdapter):
    provider = "fofa"

    def test_connection(self) -> ConnectionTestResult:
        key = self.credentials.get("api_key")
        if not key:
            return ConnectionTestResult(success=False, message="FOFA API key missing")

        def check():
            params = {"key": key}
            if self.credentials.get("email"):
                params["email"] = self.credentials["email"]  # legacy email+key accounts
            resp = http("GET", HEALTH_URL, label=VENDOR, params=params, verify=self.verify_ssl, timeout=TEST_TIMEOUT)
            body = ok(VENDOR, resp, "API key check").json() or {}
            if body.get("error"):
                raise RuntimeError(f"FOFA rejected the key: {str(body.get('errmsg'))[:200]}")
            return {"vip_level": body.get("vip_level")}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="fofa",
    label="FOFA",
    category="easm_source",
    description="Passive external attack-surface source. Supplies hostnames, IPs, open ports and protocols from FOFA for domain seeds in asset discovery.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="FOFA → Personal Center → API key."),
        ProviderField(key="email", label="Account email", kind="text", required=False,
                      help_text="Only for older FOFA accounts that still authenticate with email + key."),
    ],
    adapter_cls=FofaAdapter,
    docs_url="https://en.fofa.info/api",
)
