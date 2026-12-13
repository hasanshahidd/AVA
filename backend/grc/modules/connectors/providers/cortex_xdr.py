"""Palo Alto Networks Cortex XDR adapter — EDR inbound.

Pulls alerts through the Cortex XDR public API:

    POST {api_url}/public_api/v1/alerts/get_alerts
         {"request_data": {"filters": [...], "search_from": n, "search_to": m, "sort": {...}}}

and the endpoint inventory through POST {api_url}/public_api/v1/endpoints/get_endpoint
(same search_from / search_to paging, 100 per call): endpoint_status CONNECTED /
DISCONNECTED / LOST / UNINSTALLED and is_isolated AGENT_ISOLATED / AGENT_UNISOLATED / ...

Auth: an API key + its numeric key ID (Settings → Configurations → API Keys).
  * standard key: `Authorization: <key>`, `x-xdr-auth-id: <id>`
  * advanced key: `Authorization: sha256(key + nonce + timestamp_ms)` plus
    `x-xdr-nonce` / `x-xdr-timestamp` headers (replay-protected; recommended).
get_endpoint returns the whole documented endpoint record (cortex-docs .../endpoint-management.md). Installed
applications and per-host CVEs (Host Inventory / Vulnerability Assessment) are not in the REST API: they exist
only as XQL datasets behind the Host Insights add-on, metered by query quota, with no documented field schema,
so they are not read (noted on each sync). A 429 is retried after Retry-After.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import string
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import epoch, find_cves, first, http_error, parse_ts, require, sev_word

logger = logging.getLogger(__name__)

_PAGE = 100  # API maximum per request


class CortexXdrAdapter(SiemAdapter):
    provider = "cortex_xdr"

    def _headers(self) -> Dict[str, str]:
        key_id, key = require(self.credentials, "Cortex XDR", "api_key_id", "api_key")
        headers = {"x-xdr-auth-id": str(key_id), "Content-Type": "application/json",
                   "Accept": "application/json"}
        if (self.config.get("key_type") or "advanced") == "standard":
            return {**headers, "Authorization": key}
        nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(64))
        ts = str(int(time.time() * 1000))
        digest = hashlib.sha256(f"{key}{nonce}{ts}".encode()).hexdigest()
        return {**headers, "x-xdr-nonce": nonce, "x-xdr-timestamp": ts, "Authorization": digest}

    def _alerts(self, request_data: Dict[str, Any]) -> Dict[str, Any]:
        return self._call("alerts/get_alerts", request_data)

    def _call(self, path: str, request_data: Dict[str, Any]) -> Dict[str, Any]:
        resp = rep.with_retry(lambda: requests.post(f"{self.console_url}/public_api/v1/{path}",
                                                    headers=self._headers(), json={"request_data": request_data},
                                                    verify=self.verify_ssl, timeout=60))
        if resp.status_code != 200:
            raise http_error(f"Cortex XDR {path.rsplit('/', 1)[-1]}", resp)
        return (resp.json() or {}).get("reply") or {}

    def test_connection(self) -> ConnectionTestResult:
        try:
            reply = self._alerts({"search_from": 0, "search_to": 1})
            return ConnectionTestResult(success=True, message="Connected to Cortex XDR.",
                                        details={"total_alerts": reply.get("total_count")})
        except Exception as exc:
            logger.warning("Cortex XDR test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        filters = []
        if since:
            filters.append({"field": "creation_time", "operator": "gte",
                            "value": int(epoch(since) * 1000)})
        events: List[SecurityEvent] = []
        offset = 0
        while len(events) < limit:
            reply = self._alerts({"filters": filters, "search_from": offset,
                                  "search_to": offset + _PAGE,
                                  "sort": {"field": "creation_time", "keyword": "desc"}})
            alerts = reply.get("alerts") or []
            events.extend(_alert_to_event(a) for a in alerts)
            offset += _PAGE
            if len(alerts) < _PAGE or offset >= int(reply.get("total_count") or 0):
                break
        return events[:limit]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        devices: List[EndpointDevice] = []
        offset = 0
        while len(devices) < limit:
            reply = self._call("endpoints/get_endpoint", {"filters": [], "search_from": offset,
                                                          "search_to": offset + _PAGE})
            rows = reply.get("endpoints") or []
            devices.extend(_endpoint_to_device(e) for e in rows)
            offset += _PAGE
            if len(rows) < _PAGE or offset >= int(reply.get("total_count") or 0):
                break
        rep.start(self)
        self.read_notes["installed applications / CVEs"] = (
            "not read: only in XQL datasets (Host Insights add-on, query quota) with no documented schema")
        return devices[:limit]


_ENDPOINT_STATUS = {"connected": "online", "disconnected": "offline", "lost": "stale", "uninstalled": "uninstalled"}


def _endpoint_to_device(e: Dict[str, Any]) -> EndpointDevice:
    status = str(e.get("endpoint_status") or "").lower()
    iso = str(e.get("is_isolated") or "").upper()
    return EndpointDevice(
        device_id=str(e.get("endpoint_id")),
        host_name=e.get("endpoint_name") or e.get("host_name"),
        ip_address=first(e.get("ip")),
        mac_address=first(e.get("mac_address")),
        os_name=e.get("os_version") or e.get("os_type"),
        agent_status=_ENDPOINT_STATUS.get(status, status or None),
        # AGENT_ISOLATED, or a pending lift (still isolated until it completes)
        isolated=iso in ("AGENT_ISOLATED", "AGENT_PENDING_ISOLATION_CANCELLATION") if iso else None,
        last_seen=parse_ts(e["last_seen"]) if e.get("last_seen") else None,
        raw=e,
    )


def _alert_to_event(a: Dict[str, Any]) -> SecurityEvent:
    name = a.get("name")
    desc = a.get("description")
    return SecurityEvent(
        source_event_id=str(a.get("alert_id")),
        timestamp=parse_ts(a.get("detection_timestamp") or a.get("creation_time")),
        severity=sev_word(a.get("severity")),
        rule_name=name or a.get("category") or "cortex_xdr_alert",
        cve_ids=find_cves(name, desc),
        affected_host=a.get("host_name"),
        affected_ip=first(a.get("host_ip")),
        message=desc or a.get("action_pretty"),
        raw=a,
    )


META = ProviderMeta(
    provider="cortex_xdr",
    label="Palo Alto Cortex XDR",
    category="edr",
    description="Pull alerts and the endpoint inventory (agent connection, isolation) from Palo Alto Networks Cortex XDR. High-severity alerts on hosts in the asset register surface as active-threat signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="API URL", kind="url", is_credential=False,
                      placeholder="https://api-<tenant>.xdr.<region>.paloaltonetworks.com",
                      help_text="Settings → Configurations → API Keys → Copy API URL."),
        ProviderField(key="api_key_id", label="API key ID", kind="text"),
        ProviderField(key="api_key", label="API key", kind="password"),
        ProviderField(key="key_type", label="Key security level", kind="select", required=False,
                      is_credential=False,
                      options=[{"value": "advanced", "label": "Advanced"},
                               {"value": "standard", "label": "Standard"}]),
    ],
    adapter_cls=CortexXdrAdapter,
    docs_url="https://docs-cortex.paloaltonetworks.com/r/Cortex-XDR-REST-API/Get-all-Alerts",
)
