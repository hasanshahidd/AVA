"""Okta adapter — identity inbound.

Pulls Okta System Log events (sign-ins, MFA challenges, policy and
lifecycle changes) and maps them to normalised SecurityEvents, so
identity signals — brute-force sign-ins, MFA resets, admin policy
changes — enrich the same evidence stream the SIEM adapters feed.

Modeled as a SiemAdapter: the System Log is an event feed, one row per
LogEvent, exactly the shape `fetch_events` already expects.

console_url is the Okta org, e.g. https://acme.okta.com — a provider
field (not a credential).

Auth: an Okta API token sent as `Authorization: SSWS <token>` on every
request. The token's admin role must have read access to the System Log
(a read-only admin is enough).

System Log API: GET {console_url}/api/v1/logs?limit=&since=<iso8601>, paged by the
`Link: <...>; rel="next"` header (polling: an empty page ends the run).
Docs: https://developer.okta.com/docs/reference/api/system-log/
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import aware, ok, parse_ts, probe, require_http_url, same_origin

logger = logging.getLogger(__name__)

VENDOR = "Okta"
_MAX_PAGES = 50

# Okta LogEvent.severity is one of DEBUG / INFO / WARN / ERROR.
_SEV_MAP = {
    "DEBUG": "info",
    "INFO": "info",
    "WARN": "medium",
    "ERROR": "high",
}


class OktaAdapter(SiemAdapter):
    provider = "okta"

    def _auth_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"SSWS {self.credentials.get('api_token', '')}",
            "Accept": "application/json",
        }

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        return requests.get(
            f"{self.console_url}{path}",
            headers=self._auth_headers(),
            params=params,
            verify=self.verify_ssl,
            timeout=60,
        )

    # ─── test_connection ────────────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: ok(VENDOR, self._get("/api/v1/logs", params={"limit": 1}), "System Log read"))

    # ─── fetch_events ───────────────────────────────────────────────

    def fetch_events(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[SecurityEvent]:
        base = require_http_url(self.console_url, "Okta org URL")
        # Okta caps page size at 1000; keep our contract's 1..limit window.
        params: Dict[str, Any] = {"limit": max(1, min(limit, 1000))}
        if since:
            params["since"] = aware(since).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

        events: List[SecurityEvent] = []
        resp = self._get("/api/v1/logs", params=params)
        for _ in range(_MAX_PAGES):
            rows = ok(VENDOR, resp, "System Log read").json()
            rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
            events.extend(_log_to_event(r) for r in rows)
            # Without `until` Okta always returns a rel="next" link (polling); an empty page is the end.
            nxt = (resp.links.get("next") or {}).get("url")
            if not rows or not nxt or len(events) >= limit or not same_origin(nxt, base):
                break
            resp = requests.get(nxt, headers=self._auth_headers(), verify=self.verify_ssl, timeout=60)
        return events[:limit]

    # ─── device list: Okta Devices API ────────────────────────────────
    devices_optional = True  # needs okta.devices.read; the System Log syncs without it

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        base = require_http_url(self.console_url, "Okta org URL")
        rows: List[Dict[str, Any]] = []
        resp = self._get("/api/v1/devices", params={"limit": 200})
        for _ in range(_MAX_PAGES):
            page = ok(VENDOR, resp, "devices read").json()
            page = [r for r in page if isinstance(r, dict)] if isinstance(page, list) else []
            rows.extend(page)
            nxt = (resp.links.get("next") or {}).get("url")
            if not page or not nxt or len(rows) >= limit or not same_origin(nxt, base):
                break
            resp = requests.get(nxt, headers=self._auth_headers(), verify=self.verify_ssl, timeout=60)
        return [_device(r) for r in rows[:limit]]


def _device(r: Dict[str, Any]) -> EndpointDevice:
    p = r.get("profile") if isinstance(r.get("profile"), dict) else {}
    seen = parse_ts(r["lastUpdated"]) if r.get("lastUpdated") else None
    return EndpointDevice(
        device_id=str(r.get("id")), host_name=p.get("displayName"),
        serial_number=p.get("serialNumber") or None,
        os_name=" ".join(x for x in (p.get("platform"), p.get("osVersion")) if x) or None,
        last_seen=seen, raw=r)


# Okta event types whose outcome says whether MFA was satisfied.
_MFA_EVENTS = {"user.authentication.auth_via_mfa"}
# Signing into the Okta Admin Console needs an admin role.
_ADMIN_EVENTS = {"user.session.access_admin_app"}


def _log_to_event(row: Dict[str, Any]) -> SecurityEvent:
    client = row.get("client") if isinstance(row.get("client"), dict) else {}
    device = row.get("device") if isinstance(row.get("device"), dict) else {}  # Okta Verify / FastPass device
    actor = row.get("actor") or {}
    etype = row.get("eventType") or "okta_log_event"
    result = str((row.get("outcome") or {}).get("result") or "").upper()
    return SecurityEvent(
        source_event_id=str(row.get("uuid") or parse_ts(row.get("published")).isoformat()),
        timestamp=parse_ts(row.get("published")),
        severity=_SEV_MAP.get(str(row.get("severity") or "").upper(), "info"),
        rule_name=etype,
        cve_ids=[],  # identity events carry no CVE
        affected_host=device.get("name"),
        affected_ip=client.get("ipAddress"),
        message=row.get("displayMessage"),
        raw=row,
        user=actor.get("alternateId") if actor.get("type") == "User" else None,
        mfa=(result == "SUCCESS") if etype in _MFA_EVENTS and result else None,
        privileged=True if etype in _ADMIN_EVENTS and result == "SUCCESS" else None,
    )


META = ProviderMeta(
    provider="okta",
    label="Okta",
    category="identity",
    description="Pull Okta System Log events (sign-ins, MFA, policy and lifecycle changes) as identity evidence. Suspicious sign-in and admin-change signals enrich the security event stream.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Okta Org URL", kind="url",
                      placeholder="https://<your-org>.okta.com",
                      help_text="Your Okta org base URL, e.g. https://acme.okta.com.",
                      is_credential=False),
        ProviderField(key="api_token", label="API Token",
                      kind="password", required=True,
                      help_text="Okta API token (Security → API → Tokens). The token's "
                                "admin role needs read access to the System Log. Sent as "
                                "`Authorization: SSWS <token>`."),
    ],
    adapter_cls=OktaAdapter,
    docs_url="https://developer.okta.com/docs/reference/api/system-log/",
)
