"""FullHunt adapter — keyed passive EASM source.

Holds a FullHunt API key so the external attack-surface collector can query
FullHunt subdomain enumeration for a seed domain (see
`asset_discovery/services/external_collect.py:fetch_fullhunt`, wired through
KEYED_SOURCES). Pull-only: no push side, no periodic connector sync — the row
stores and health-checks the key, exactly like shodan.py.

Auth: `X-API-KEY: <api_key>` header. Health endpoint: GET /api/v1/auth/status.

API docs: https://api-docs.fullhunt.io/
"""
from __future__ import annotations

import logging

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe

logger = logging.getLogger(__name__)

VENDOR = "FullHunt"
HEALTH_URL = "https://fullhunt.io/api/v1/auth/status"


class FullHuntAdapter(EasmSourceAdapter):
    provider = "fullhunt"

    def test_connection(self) -> ConnectionTestResult:
        key = self.credentials.get("api_key")
        if not key:
            return ConnectionTestResult(success=False, message="FullHunt API key missing")

        def check():
            resp = requests.get(HEALTH_URL, headers={"X-API-KEY": key}, verify=self.verify_ssl, timeout=TEST_TIMEOUT)
            body = ok(VENDOR, resp, "API key check").json() or {}
            return {"user": (body.get("user") or {}).get("email") if isinstance(body.get("user"), dict) else None}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="fullhunt",
    label="FullHunt",
    category="easm_source",
    description="Passive external attack-surface source. Supplies subdomain enumeration from FullHunt for domain seeds in asset discovery.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="FullHunt → Settings → API key."),
    ],
    adapter_cls=FullHuntAdapter,
    docs_url="https://api-docs.fullhunt.io/",
)
