"""Ping Identity PingOne adapter — identity telemetry inbound.

Pulls PingOne audit activities (sign-ons, MFA, lockouts, admin changes) and maps
them to SecurityEvents, like okta.py / entra.py. Modeled as a SiemAdapter.

Auth: OAuth2 client credentials against a PingOne worker application.
POST https://auth.pingone.{tld}/{environmentId}/as/token (HTTP basic client_id:
client_secret, grant_type=client_credentials) returns a bearer token (~1 h).
The worker app needs the Identity Data Read Only (or Environment Admin) role.

Audit API: GET https://api.pingone.{tld}/v1/environments/{envId}/activities
  ?filter=recordedat gt "<iso>"&limit=<n>  -> _embedded.activities[], next page at _links.next.href
Docs: https://apidocs.pingidentity.com/pingone/platform/v1/api/#audit-activities
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (FETCH_TIMEOUT, TEST_TIMEOUT, CachedToken, first_page_items,
                           iso_z, ok, parse_ts, probe, same_origin)

logger = logging.getLogger(__name__)

VENDOR = "PingOne"
_REGIONS = {"com": "North America", "eu": "Europe", "ca": "Canada", "asia": "Asia-Pacific"}


class PingOneAdapter(SiemAdapter):
    provider = "pingone"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tokens = CachedToken(self._fetch_token)

    # ─── auth ───────────────────────────────────────────────────────

    def _tld(self) -> str:
        tld = (self.config.get("region") or "com").strip().lower()
        if tld not in _REGIONS:
            raise ValueError(f"Unknown PingOne region {tld!r}")
        return tld

    def _env(self) -> str:
        env = (self.config.get("environment_id") or "").strip()
        if not env:
            raise ValueError("PingOne environment id missing")
        return env

    def _api_base(self) -> str:
        return f"https://api.pingone.{self._tld()}/v1/environments/{self._env()}"

    def _fetch_token(self):
        cid, secret = self.credentials.get("client_id"), self.credentials.get("client_secret")
        if not (cid and secret):
            raise RuntimeError("PingOne client id / secret missing")
        resp = requests.post(f"https://auth.pingone.{self._tld()}/{self._env()}/as/token",
                             data={"grant_type": "client_credentials"}, auth=(cid, secret),
                             verify=self.verify_ssl, timeout=TEST_TIMEOUT)
        body = ok(VENDOR, resp, "token request").json()
        return body.get("access_token"), body.get("expires_in", 3600)

    def _get(self, url: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        for force in (False, True):  # one token refresh on 401
            resp = requests.get(url, params=params, verify=self.verify_ssl, timeout=FETCH_TIMEOUT,
                                headers={"Authorization": f"Bearer {self._tokens.get(force=force)}",
                                         "Accept": "application/json"})
            if resp.status_code != 401:
                break
        return resp

    # ─── SiemAdapter ────────────────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        def check():
            since = datetime.now(timezone.utc) - timedelta(hours=1)
            ok(VENDOR, self._get(f"{self._api_base()}/activities",
                                 {"filter": f'recordedat gt "{iso_z(since)}"', "limit": 1}),
               "audit activity read")
        return probe(VENDOR, check)

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        since = since or datetime.now(timezone.utc) - timedelta(days=1)
        base = self._api_base()
        url: Optional[str] = f"{base}/activities"
        params: Optional[Dict[str, Any]] = {"filter": f'recordedat gt "{iso_z(since)}"',
                                            "limit": max(1, min(limit, 1000))}
        events: List[SecurityEvent] = []
        while url and len(events) < limit:
            body = ok(VENDOR, self._get(url, params), "audit activity read").json()
            page = [_activity_to_event(r) for r in first_page_items(body, "_embedded", "activities")]
            events.extend(page)
            url, params = ((body.get("_links") or {}).get("next") or {}).get("href"), None  # href carries the query
            if not page or (url and not same_origin(url, base)):
                break
        return events[:limit]


def _activity_to_event(row: Dict[str, Any]) -> SecurityEvent:
    action = (row.get("action") or {}).get("type") or "pingone_activity"
    result = row.get("result") or {}
    failed = str(result.get("status") or "").upper() == "FAILED"
    user = ((row.get("actors") or {}).get("user") or {}).get("name") or "unknown"
    severity = "info"
    if failed:
        severity = "medium" if any(k in action for k in ("LOCK", "RISK", "FRAUD")) else "low"
    return SecurityEvent(
        source_event_id=str(row.get("id") or row.get("recordedAt")),
        timestamp=parse_ts(row.get("recordedAt")),
        severity=severity,
        rule_name=action,
        affected_ip=(row.get("client") or {}).get("ipAddress") if isinstance(row.get("client"), dict) else None,
        message=f"{user} — {result.get('description') or result.get('status') or action}",
        raw=row,
        user=None if user == "unknown" else user,
    )


PINGONE_FIELDS = [
    ProviderField(key="region", label="Region", kind="select", required=True, is_credential=False,
                  options=[{"value": k, "label": f"{v} (pingone.{k})"} for k, v in _REGIONS.items()],
                  help_text="The PingOne region your environment lives in."),
    ProviderField(key="environment_id", label="Environment ID", kind="text", required=True,
                  is_credential=False, help_text="PingOne environment id (Settings → Environment)."),
    ProviderField(key="client_id", label="Worker app client ID", kind="text", required=True),
    ProviderField(key="client_secret", label="Worker app client secret", kind="password", required=True,
                  help_text="Client secret of a PingOne worker application."),
]

META = ProviderMeta(
    provider="pingone",
    label="Ping Identity (PingOne)",
    category="identity",
    description="Pull PingOne audit activities (sign-ons, MFA, lockouts, admin changes). Failed and "
                "risk-related activities surface as identity-risk evidence.",
    auth_method="client_credentials",
    fields=PINGONE_FIELDS,
    adapter_cls=PingOneAdapter,
    docs_url="https://apidocs.pingidentity.com/pingone/platform/v1/api/#audit-activities",
)
