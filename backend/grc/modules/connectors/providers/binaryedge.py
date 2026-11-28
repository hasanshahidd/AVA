"""BinaryEdge adapter — keyed passive EASM source.

Holds a BinaryEdge API key so the external attack-surface collector can query
BinaryEdge subdomain enumeration for a seed domain (see
`asset_discovery/services/external_collect.py:fetch_binaryedge`, wired through
KEYED_SOURCES). Pull-only: no push side, no periodic connector sync — the row
stores and health-checks the key, exactly like shodan.py.

Auth: `X-Key: <api_key>` header. Health endpoint: GET /v2/user/subscription.

API docs: https://docs.binaryedge.io/api-v2/
"""
from __future__ import annotations

import logging

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe

logger = logging.getLogger(__name__)

VENDOR = "BinaryEdge"
HEALTH_URL = "https://api.binaryedge.io/v2/user/subscription"


class BinaryEdgeAdapter(EasmSourceAdapter):
    provider = "binaryedge"

    def test_connection(self) -> ConnectionTestResult:
        key = self.credentials.get("api_key")
        if not key:
            return ConnectionTestResult(success=False, message="BinaryEdge API key missing")

        def check():
            resp = requests.get(HEALTH_URL, headers={"X-Key": key}, verify=self.verify_ssl, timeout=TEST_TIMEOUT)
            body = ok(VENDOR, resp, "API key check").json() or {}
            return {"plan": (body.get("subscription") or {}).get("name"), "requests_left": body.get("requests_left")}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="binaryedge",
    label="BinaryEdge",
    category="easm_source",
    description="Passive external attack-surface source. Supplies subdomain enumeration from BinaryEdge for domain seeds in asset discovery.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="BinaryEdge → Account → API."),
    ],
    adapter_cls=BinaryEdgeAdapter,
    docs_url="https://docs.binaryedge.io/api-v2/",
)
