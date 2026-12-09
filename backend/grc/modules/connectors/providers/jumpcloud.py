"""JumpCloud adapter — identity telemetry inbound.

Pulls JumpCloud Directory Insights events (portal / SSO / LDAP / RADIUS / device
logins and admin changes) and maps them to SecurityEvents. Modeled as a
SiemAdapter, like okta.py.

Auth: `x-api-key: <admin API key>`; MSP (multi-tenant) admins also send
`x-org-id`. Insights API: POST https://api.jumpcloud.com/insights/directory/v1/events
with {"service": ["all"], "start_time": "<iso>", "limit": n, "sort": "DESC"}; the next page
is requested with the `X-Search_after` response header as `search_after`.
Docs: https://docs.jumpcloud.com/api/insights/directory/1.0/index.html
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter, agent_status_from_last_seen
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, iso_z, ok, parse_ts, probe

logger = logging.getLogger(__name__)

VENDOR = "JumpCloud"
INSIGHTS_URL = "https://api.jumpcloud.com/insights/directory/v1/events"
CONSOLE_API = "https://console.jumpcloud.com/api"
_MAX_PAGES = 50
_PAGE = 1000


class JumpCloudAdapter(SiemAdapter):
    provider = "jumpcloud"

    def _headers(self) -> Dict[str, str]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError("JumpCloud API key missing")
        h = {"x-api-key": key, "Accept": "application/json"}
        if self.config.get("org_id"):
            h["x-org-id"] = str(self.config["org_id"]).strip()
        return h

    def _events(self, since: datetime, limit: int) -> List[Dict[str, Any]]:
        limit = max(1, limit)
        query: Dict[str, Any] = {"service": ["all"], "start_time": iso_z(since), "sort": "DESC"}
        rows: List[Dict[str, Any]] = []
        for _ in range(_MAX_PAGES):
            page = min(_PAGE, limit - len(rows))
            resp = requests.post(INSIGHTS_URL, headers=self._headers(), verify=self.verify_ssl,
                                 timeout=FETCH_TIMEOUT, json={**query, "limit": page})
            body = ok(VENDOR, resp, "Directory Insights read").json()
            batch = [r for r in body if isinstance(r, dict)] if isinstance(body, list) else []
            rows.extend(batch)
            # The next page's cursor comes back in the X-Search_after header (a JSON array).
            cursor = resp.headers.get("X-Search_after")
            if not cursor or len(batch) < page or len(rows) >= limit:
                break
            try:
                query = {**query, "search_after": json.loads(cursor)}
            except ValueError:
                break
        return rows

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: self._events(datetime.now(timezone.utc) - timedelta(hours=1), 1))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        since = since or datetime.now(timezone.utc) - timedelta(days=1)
        return [_to_event(r) for r in self._events(since, limit)[:limit]]

    # ─── device list: JumpCloud systems ───────────────────────────────
    devices_optional = True

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        rows: List[Dict[str, Any]] = []
        for _ in range(_MAX_PAGES):
            resp = requests.get(f"{CONSOLE_API}/systems", headers=self._headers(), verify=self.verify_ssl,
                                timeout=FETCH_TIMEOUT, params={"limit": _SYS_PAGE, "skip": len(rows)})
            body = ok(VENDOR, resp, "systems read").json() or {}
            batch = [r for r in body.get("results") or [] if isinstance(r, dict)]
            rows.extend(batch)
            if len(batch) < _SYS_PAGE or len(rows) >= limit:
                break
        return [_system_to_device(r) for r in rows[:limit]]


_SYS_PAGE = 100  # the v1 /systems page ceiling


def _system_to_device(r: Dict[str, Any]) -> EndpointDevice:
    # remoteIP is the public / NAT address many systems share, so only a local interface address identifies the host
    ip = next((n.get("address") for n in r.get("networkInterfaces") or []
               if isinstance(n, dict) and n.get("family") == "IPv4" and not n.get("internal") and n.get("address")), None)
    seen = parse_ts(r["lastContact"]) if r.get("lastContact") else None
    return EndpointDevice(
        device_id=str(r.get("_id") or r.get("id")), host_name=r.get("hostname") or r.get("displayName"),
        ip_address=ip, serial_number=r.get("serialNumber") or None,
        os_name=" ".join(x for x in (r.get("os"), r.get("version")) if x) or None,
        agent_status="online" if r.get("active") else agent_status_from_last_seen(seen) or "offline",
        last_seen=seen, raw=r)


def _to_event(row: Dict[str, Any]) -> SecurityEvent:
    etype = row.get("event_type") or "jumpcloud_event"
    failed = row.get("success") is False
    who = (row.get("initiated_by") or {}).get("username") or row.get("username") or "unknown"
    return SecurityEvent(
        source_event_id=str(row.get("id") or row.get("timestamp")),
        timestamp=parse_ts(row.get("timestamp")),
        severity="low" if failed else "info",
        rule_name=etype,
        affected_host=(row.get("system") or {}).get("hostname") if isinstance(row.get("system"), dict) else None,
        affected_ip=row.get("client_ip"),
        message=f"{who} — {etype}{' (failed)' if failed else ''}",
        raw=row,
        user=None if who == "unknown" else who,
        mfa=row["mfa"] if isinstance(row.get("mfa"), bool) else None,
        # initiated_by.type says whether an admin or an end user acted.
        privileged={"admin": True, "user": False}.get(str((row.get("initiated_by") or {}).get("type") or "")),
    )


META = ProviderMeta(
    provider="jumpcloud",
    label="JumpCloud",
    category="identity",
    description="Pull JumpCloud Directory Insights events (portal, SSO, LDAP, RADIUS and device "
                "logins, admin changes). Failed authentications surface as identity-risk evidence.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="JumpCloud admin API key (Admin Portal → My API Key)."),
        ProviderField(key="org_id", label="Organization ID", kind="text", required=False,
                      is_credential=False, help_text="Only for multi-tenant (MSP) admin keys."),
    ],
    adapter_cls=JumpCloudAdapter,
    docs_url="https://docs.jumpcloud.com/api/insights/directory/1.0/index.html",
)
