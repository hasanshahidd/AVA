"""Sophos Central adapter — EDR inbound.

Auth: OAuth2 client credentials against Sophos ID
(POST https://id.sophos.com/api/v2/oauth2/token, scope=token). The token is
then used on `GET https://api.central.sophos.com/whoami/v1`, which returns the
tenant id and its data-region API host. Every data call carries `X-Tenant-ID`.

Alerts come from the SIEM integration API
(`GET {dataRegion}/siem/v1/alerts`), which includes the endpoint hostname
(`location`) and source IP, so detections can be matched to the asset register.
That API only serves the last 24 hours, so the cursor is clamped to it.
Devices: GET {dataRegion}/endpoint/v1/endpoints?view=full (pageSize<=500, key paging
via pages.nextKey -> pageFromKey) gives online, health.overall, lastSeenAt and
isolation.status ("isolated" / "notIsolated"). view=full is the whole documented endpoint record
(developer.sophos.com/assets/specs/endpoint-v1.yaml). The Endpoint API offers no per-endpoint installed software,
patch or vulnerability list (only Live Discover osquery), and GET /endpoints/{id}/tamper-protection returns the
tamper passwords, so it is never called. Rate limits (developer.sophos.com/concepts/rate-limits): 100 calls a
minute enforced; a 429 is retried after Retry-After.
The API credential must be created at TENANT level (not partner/organisation).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter, agent_status_from_last_seen
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import (BearerTokenMixin, client_credentials_token, epoch, find_cves, first, http_error,
                      parse_ts, require, sev_word)

logger = logging.getLogger(__name__)

_ID_URL = "https://id.sophos.com/api/v2/oauth2/token"
_WHOAMI = "https://api.central.sophos.com/whoami/v1"
_WINDOW = timedelta(hours=24)
_PAGE = 1000
_DEVICE_PAGE = 500  # endpoint API maximum pageSize


class SophosCentralAdapter(BearerTokenMixin, SiemAdapter):
    provider = "sophos_central"

    def _fetch_token(self) -> Tuple[str, float]:
        client_id, secret = require(self.credentials, "Sophos Central", "client_id", "client_secret")
        return client_credentials_token(
            _ID_URL, data={"grant_type": "client_credentials", "client_id": client_id,
                           "client_secret": secret, "scope": "token"},
            label="Sophos Central", verify=self.verify_ssl, ok=(200,))

    def _whoami(self) -> Tuple[str, str]:
        resp = self._authed("get", _WHOAMI, timeout=20)
        if resp.status_code != 200:
            raise http_error("Sophos Central whoami", resp)
        body = resp.json() or {}
        if body.get("idType") != "tenant":
            raise RuntimeError(f"Sophos credential is {body.get('idType')}-level; create it at tenant level")
        region = (body.get("apiHosts") or {}).get("dataRegion")
        if not region:
            raise RuntimeError("Sophos whoami returned no data region")
        return body["id"], region.rstrip("/")

    def test_connection(self) -> ConnectionTestResult:
        try:
            tenant, region = self._whoami()
            return ConnectionTestResult(success=True, message="Connected to Sophos Central.",
                                        details={"data_region": region})
        except Exception as exc:
            logger.warning("Sophos test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        tenant, region = self._whoami()
        floor = datetime.now(timezone.utc) - _WINDOW + timedelta(minutes=1)
        start = max(epoch(since), floor.timestamp()) if since else floor.timestamp()
        params: Dict[str, Any] = {"limit": _PAGE, "from_date": int(start)}
        events: List[SecurityEvent] = []
        while len(events) < limit:
            resp = self._authed("get", f"{region}/siem/v1/alerts", params=params,
                                headers={"X-Tenant-ID": tenant})
            if resp.status_code != 200:
                raise http_error("Sophos Central alerts", resp)
            body = resp.json() or {}
            events.extend(_alert_to_event(a) for a in body.get("items") or [])
            if not body.get("has_more") or not body.get("next_cursor"):
                break
            params = {"limit": _PAGE, "cursor": body["next_cursor"]}
        return events[:limit]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        tenant, region = self._whoami()
        params: Dict[str, Any] = {"pageSize": _DEVICE_PAGE, "view": "full"}
        devices: List[EndpointDevice] = []
        while len(devices) < limit:
            resp = rep.with_retry(lambda: self._authed("get", f"{region}/endpoint/v1/endpoints", params=params,
                                                       headers={"X-Tenant-ID": tenant}))
            if resp.status_code != 200:
                raise http_error("Sophos Central endpoints", resp)
            body = resp.json() or {}
            devices.extend(_endpoint_to_device(e) for e in body.get("items") or [])
            nxt = (body.get("pages") or {}).get("nextKey")
            if not nxt:
                break
            params = {"pageSize": _DEVICE_PAGE, "view": "full", "pageFromKey": nxt}
        rep.start(self)
        self.read_notes["installed software / CVEs"] = "not offered by the Sophos Central API (Live Discover only)"
        return devices[:limit]


def _endpoint_to_device(e: Dict[str, Any]) -> EndpointDevice:
    seen = parse_ts(e["lastSeenAt"]) if e.get("lastSeenAt") else None
    if e.get("online") is False:
        status = "stale" if agent_status_from_last_seen(seen) == "stale" else "offline"
    elif str((e.get("health") or {}).get("overall") or "").lower() == "bad":
        status = "unhealthy"
    elif e.get("online"):
        status = "online"
    else:
        status = agent_status_from_last_seen(seen)
    iso = str((e.get("isolation") or {}).get("status") or "")
    products = {str(p.get("code")): str(p.get("status") or "").lower()
                for p in e.get("assignedProducts") or [] if isinstance(p, dict)}
    services = str(((e.get("health") or {}).get("services") or {}).get("status") or "").lower()
    av_on = (None if not products else
             any(products.get(c) == "installed" for c in _AV_PRODUCTS) and services != "bad")
    return EndpointDevice(
        device_id=str(e.get("id")),
        host_name=e.get("hostname"),
        ip_address=first(e.get("ipv4Addresses")),
        mac_address=first(e.get("macAddresses")),
        serial_number=e.get("serialNumber"),
        os_name=(e.get("os") or {}).get("name"),
        agent_status=status,
        isolated=(iso == "isolated") if iso else None,
        last_seen=seen,
        raw=e,
        host_reads=rep.antivirus("Sophos Intercept X", av_on),  # the agent's security_products.antivirus entry
    )


_AV_PRODUCTS = ("endpointProtection", "interceptX")


def _alert_to_event(a: Dict[str, Any]) -> SecurityEvent:
    data = a.get("data") or {}
    desc = a.get("description")
    return SecurityEvent(
        source_event_id=str(a.get("id")),
        timestamp=parse_ts(a.get("created_at") or a.get("when")),
        severity=sev_word(a.get("severity")),
        rule_name=a.get("threat") or a.get("type") or "sophos_alert",
        cve_ids=find_cves(desc, a.get("threat")),
        affected_host=a.get("location"),
        affected_ip=(data.get("source_info") or {}).get("ip"),
        message=desc,
        raw=a,
    )


META = ProviderMeta(
    provider="sophos_central",
    label="Sophos Central",
    category="edr",
    description="Pull endpoint and server alerts and the endpoint inventory (online state, health, isolation) from Sophos Central (Intercept X). High-severity detections on hosts in the asset register surface as active-threat signals.",
    auth_method="client_credentials",
    fields=[
        ProviderField(key="client_id", label="API Client ID", kind="text",
                      help_text="Sophos Central → Global Settings → API Credentials Management (tenant level)."),
        ProviderField(key="client_secret", label="API Client Secret", kind="password"),
    ],
    adapter_cls=SophosCentralAdapter,
    docs_url="https://developer.sophos.com/docs/siem-v1/1/overview",
)
