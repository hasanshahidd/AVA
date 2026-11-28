"""Censys adapter — keyed passive EASM source (Censys Platform API v3).

Holds a Censys Personal Access Token (and, for organisation accounts, the
organisation ID) so the external attack-surface collector can run a Platform
global search for a seed domain's hosts (see
`asset_discovery/services/external_collect.py:fetch_censys`). Pull-only: no
push side, no periodic connector sync — the row stores and health-checks the token.

The legacy Search API (search.censys.io/api/v2, API ID + secret) was retired in
2026 in favour of the Platform API; old ID/secret rows must be re-created with a PAT.

Auth: `Authorization: Bearer <PAT>`; organisation accounts add `?organization_id=`.
Health: GET /v3/accounts/organizations/{organization_id}/credits (organisation
accounts) or GET /v3/accounts/users/credits (Free accounts). Neither spends credits.

API docs: https://docs.censys.com/reference/get-started
"""
from __future__ import annotations

import logging
from urllib.parse import quote

from ..base import ConnectionTestResult, EasmSourceAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import TEST_TIMEOUT, ok, probe
from ._saas_http import http

logger = logging.getLogger(__name__)

VENDOR = "Censys"
CENSYS_API = "https://api.platform.censys.io/v3"


class CensysAdapter(EasmSourceAdapter):
    provider = "censys"

    def test_connection(self) -> ConnectionTestResult:
        token = self.credentials.get("personal_access_token")
        if not token:
            legacy = self.credentials.get("api_id")  # a row saved before the Platform API move
            return ConnectionTestResult(success=False, message=(
                "Censys retired the legacy API ID / secret: edit this connector and add a Platform "
                "Personal Access Token." if legacy else "Censys Personal Access Token missing"))
        org = (self.credentials.get("organization_id") or "").strip()
        url = (f"{CENSYS_API}/accounts/organizations/{quote(org, safe='')}/credits" if org
               else f"{CENSYS_API}/accounts/users/credits")

        def check():
            resp = http("GET", url, label=VENDOR, verify=self.verify_ssl, timeout=TEST_TIMEOUT,
                        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
            ok(VENDOR, resp, "credit check")
            return {"account": "organization" if org else "free"}
        return probe(VENDOR, check)


META = ProviderMeta(
    provider="censys",
    label="Censys",
    category="easm_source",
    description="Passive external attack-surface source (Censys Platform). Supplies host names, open ports/services and software CPEs for domain seeds in asset discovery.",
    auth_method="token",
    fields=[
        ProviderField(key="personal_access_token", label="Personal Access Token",
                      kind="password", required=True,
                      help_text="Censys Platform → Account → Personal Access Tokens. The user needs the API Access role."),
        # A credential (not provider_config) because the collector reads only the
        # connector's decrypted credentials (executor.load_easm_source_creds).
        ProviderField(key="organization_id", label="Organization ID",
                      kind="text", required=False,
                      help_text="Starter / Enterprise accounts: Censys Platform → Account → Organization ID. Leave empty on a Free account."),
    ],
    adapter_cls=CensysAdapter,
    docs_url="https://docs.censys.com/reference/get-started",
)
