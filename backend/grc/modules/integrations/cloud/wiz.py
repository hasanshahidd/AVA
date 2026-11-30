"""Wiz connector.

Pulls open vulnerability findings (CVE-level, per cloud resource) from the
Wiz GraphQL API.

Auth: a Wiz service account (Settings → Service Accounts, scope
`read:vulnerabilities`). OAuth2 client credentials at
https://auth.app.wiz.io/oauth/token (audience=wiz-api) return a bearer token
used against the tenant's regional endpoint, e.g.
https://api.us17.app.wiz.io/graphql (Tenant Info → API Endpoint URL).
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

from .base import (CloudFinding, ConnectorCredentialsInvalid, ConnectorHealth,
                   FindingsCloudConnector, ext_id, norm_severity)

logger = logging.getLogger(__name__)

_AUTH_URL = "https://auth.app.wiz.io/oauth/token"
_PAGE = 500
_MAX_FINDINGS = 10000  # shortcut: per-sync cap; raise for very large estates

_QUERY = """
query VulnerabilityFindings($first: Int, $after: String, $filterBy: VulnerabilityFindingFilters) {
  vulnerabilityFindings(first: $first, after: $after, filterBy: $filterBy) {
    nodes {
      id name severity score CVEDescription detailedName version fixedVersion
      vulnerableAsset {
        ... on VulnerableAssetBase { id type name region cloudPlatform providerUniqueId }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""


def _now() -> str:
    return datetime.utcnow().isoformat()


class WizConnector(FindingsCloudConnector):
    provider = "wiz"
    display_label = "Wiz"
    vendor = "wiz"
    credentials_schema = {
        "type": "object",
        "required": ["client_id", "client_secret", "api_endpoint"],
        "properties": {
            "client_id": {"type": "string"},
            "client_secret": {"type": "string"},
            "api_endpoint": {"type": "string", "description": "e.g. https://api.us17.app.wiz.io/graphql"},
        },
    }
    credentials_template = {"client_id": "", "client_secret": "",
                            "api_endpoint": "https://api.<region>.app.wiz.io/graphql"}
    setup_summary = ("Create a Wiz service account with the read:vulnerabilities scope and paste its "
                     "client ID/secret and your tenant's API endpoint URL. The secret is encrypted at rest.")

    def validate_credentials(self, payload: Dict[str, Any]) -> None:
        for key in ("client_id", "client_secret", "api_endpoint"):
            if not str((payload or {}).get(key) or "").strip():
                raise ConnectorCredentialsInvalid(f"{key} is required.")
        host = urlparse(payload["api_endpoint"]).hostname or ""
        if not payload["api_endpoint"].startswith("https://") or not host.endswith(".wiz.io"):
            raise ConnectorCredentialsInvalid("api_endpoint must be your https://api.<region>.app.wiz.io/graphql URL.")

    def _token(self) -> str:
        resp = requests.post(_AUTH_URL, timeout=20, data={
            "grant_type": "client_credentials", "audience": "wiz-api",
            "client_id": self.credentials["client_id"], "client_secret": self.credentials["client_secret"]},
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        if resp.status_code != 200 or not (resp.json() or {}).get("access_token"):
            raise RuntimeError(f"Wiz token request failed ({resp.status_code})")
        return resp.json()["access_token"]

    def _gql(self, token: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        resp = requests.post(self.credentials["api_endpoint"], timeout=60,
                             json={"query": _QUERY, "variables": variables},
                             headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        if resp.status_code != 200:
            raise RuntimeError(f"Wiz GraphQL returned {resp.status_code}")
        body = resp.json() or {}
        if body.get("errors"):
            raise RuntimeError(f"Wiz GraphQL error: {str(body['errors'][0].get('message'))[:200]}")
        return (body.get("data") or {}).get("vulnerabilityFindings") or {}

    def health_check(self) -> ConnectorHealth:
        try:
            self.validate_credentials(self.credentials)
            self._gql(self._token(), {"first": 1, "filterBy": {"status": ["OPEN"]}})
            return ConnectorHealth(status="ok", detail="Wiz API reachable.", checked_at=_now())
        except Exception as exc:
            return ConnectorHealth(status="error", detail=str(exc)[:300], checked_at=_now())

    def fetch_findings(self) -> List[CloudFinding]:
        token = self._token()
        out: List[CloudFinding] = []
        after: Optional[str] = None
        while len(out) < _MAX_FINDINGS:
            page = self._gql(token, {"first": _PAGE, "after": after, "filterBy": {"status": ["OPEN"]}})
            out.extend(_to_finding(n) for n in page.get("nodes") or [])
            info = page.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
        return out[:_MAX_FINDINGS]


def _to_finding(n: Dict[str, Any]) -> CloudFinding:
    asset = n.get("vulnerableAsset") or {}
    name = n.get("name") or ""
    cve = name.upper() if name.upper().startswith("CVE-") else None
    pkg = n.get("detailedName")
    return CloudFinding(
        resource_id=asset.get("providerUniqueId") or asset.get("id") or "wiz-asset",
        resource_name=asset.get("name") or asset.get("id") or "wiz-asset",
        title=f"{name} in {pkg}" if pkg else name or "Wiz vulnerability",
        description=n.get("CVEDescription"),
        severity=norm_severity(n.get("severity")),
        cve_id=cve,
        cvss_score=n.get("score"),
        component=f"{pkg} {n.get('version') or ''}".strip() if pkg else None,
        location=asset.get("region"),
        external_id=ext_id("WIZ-", n.get("id")),
    )
