"""VirusTotal adapter — keyed passive EASM source.

Holds a VirusTotal API key so the external attack-surface collector can query
VirusTotal's domain relationships (subdomains + last DNS records) for a seed domain (see
`asset_discovery/services/external_collect.py:fetch_virustotal`, wired through
KEYED_SOURCES). Pull-only: no push side, no periodic connector sync — the row
stores and health-checks the key, exactly like shodan.py.

Auth: `x-apikey: <api_key>` header. Health endpoint: GET /api/v3/domains/virustotal.com (1 lookup of quota).

API docs: https://docs.virustotal.com/reference/domains-relationships
"""
from __future__ import annotations

import logging

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe

logger = logging.getLogger(__name__)

VENDOR = "VirusTotal"
HEALTH_URL = "https://www.virustotal.com/api/v3/domains/virustotal.com"


class VirusTotalAdapter(EasmSourceAdapter):
    provider = "virustotal"

    def test_connection(self) -> ConnectionTestResult:
        key = self.credentials.get("api_key")
        if not key:
            return ConnectionTestResult(success=False, message="VirusTotal API key missing")

        def check():
            resp = requests.get(HEALTH_URL, headers={"x-apikey": key}, verify=self.verify_ssl, timeout=TEST_TIMEOUT)
            body = ok(VENDOR, resp, "API key check").json() or {}
            return {"key_ok": bool(body.get("data"))}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="virustotal",
    label="VirusTotal",
    category="easm_source",
    description="Passive external attack-surface source. Supplies subdomains and their last-seen DNS addresses from VirusTotal domain relationships for domain seeds in asset discovery.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="VirusTotal → profile → API key."),
    ],
    adapter_cls=VirusTotalAdapter,
    docs_url="https://docs.virustotal.com/reference/domains-relationships",
)
