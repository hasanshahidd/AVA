"""Carbon Black Cloud adapter — EDR inbound.

Pulls open alerts through the Alerts v7 search API:

    POST {hostname}/api/alerts/v7/orgs/{org_key}/alerts/_search

and the device inventory through the Devices API:

    POST {hostname}/appservices/v6/orgs/{org_key}/devices/_search   (rows / start paging)

Auth: an API key of access level "custom" with `org.alerts` READ (and `device`
READ for the inventory), sent as `X-Auth-Token: <api_secret>/<api_id>`.
Severity is 1-10. A device's `quarantined` flag is network isolation.

CVEs (Vulnerability Assessment) are not read from Carbon Black: CAIVA's own scans hold them (owner rule
2026-12-22). The Devices API has no installed-software list (Live Query / osquery only).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter, agent_status_from_last_seen
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import find_cves, http_error, iso_z, parse_ts, require, sev_from_score, since_or_default

logger = logging.getLogger(__name__)

_BANDS = ((9, "critical"), (7, "high"), (4, "medium"), (1, "low"))
_PAGE = 500
_DEVICE_PAGE = 1000


class CarbonBlackAdapter(SiemAdapter):
    provider = "carbon_black"

    def _url(self, kind: str = "alerts") -> str:
        (org,) = require(self.config, "Carbon Black Cloud", "org_key")
        if kind == "devices":
            return f"{self.console_url}/appservices/v6/orgs/{org}/devices/_search"
        return f"{self.console_url}/api/alerts/v7/orgs/{org}/alerts/_search"

    def _headers(self) -> Dict[str, str]:
        api_id, secret = require(self.credentials, "Carbon Black Cloud", "api_id", "api_secret")
        return {"X-Auth-Token": f"{secret}/{api_id}", "Content-Type": "application/json",
                "Accept": "application/json"}

    def _search(self, body: Dict[str, Any], kind: str = "alerts", url: Optional[str] = None,
                params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        resp = rep.with_retry(lambda: requests.post(url or self._url(kind), headers=self._headers(), json=body,
                                                    params=params, verify=self.verify_ssl, timeout=60))
        if resp.status_code != 200:
            raise http_error(f"Carbon Black {kind} search", resp)
        return resp.json() or {}

    def test_connection(self) -> ConnectionTestResult:
        try:
            body = self._search({"rows": 1})
            return ConnectionTestResult(success=True, message="Connected to Carbon Black Cloud.",
                                        details={"num_found": body.get("num_found")})
        except Exception as exc:
            logger.warning("Carbon Black test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        events: List[SecurityEvent] = []
        start = 1
        while len(events) < limit:
            body = self._search({
                "time_range": {"start": iso_z(since_or_default(since)), "end": iso_z(datetime.now(timezone.utc))},
                "criteria": {"workflow_status": ["OPEN", "IN_PROGRESS"]},
                "rows": _PAGE, "start": start,
                "sort": [{"field": "backend_timestamp", "order": "DESC"}],
            })
            results = body.get("results") or []
            events.extend(_alert_to_event(a) for a in results)
            start += _PAGE
            if len(results) < _PAGE or start > int(body.get("num_found") or 0):
                break
        return events[:limit]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        devices: List[EndpointDevice] = []
        start = 0  # the Devices API counts rows from 0 (the Alerts API from 1)
        while len(devices) < limit:
            body = self._search({"rows": _DEVICE_PAGE, "start": start,
                                 "sort": [{"field": "name", "order": "ASC"}]}, kind="devices")
            results = body.get("results") or []
            devices.extend(_device(d) for d in results)
            start += _DEVICE_PAGE
            if len(results) < _DEVICE_PAGE or start >= int(body.get("num_found") or 0):
                break
        return devices[:limit]


# Device status words the risk reader treats as unhealthy; REGISTERED / ACTIVE are judged by last contact.
_DEVICE_STATUS = {"deregistered": "uninstalled", "uninstalled": "uninstalled", "inactive": "inactive",
                  "error": "unhealthy", "bypass": "unhealthy", "bypass_on": "unhealthy", "pending": "not_installed"}


def _device(d: Dict[str, Any]) -> EndpointDevice:
    seen = parse_ts(d["last_contact_time"]) if d.get("last_contact_time") else None
    status = str(d.get("status") or "").lower()
    return EndpointDevice(
        device_id=str(d.get("id")),
        host_name=d.get("name"),
        ip_address=d.get("last_internal_ip_address") or d.get("last_external_ip_address"),
        mac_address=d.get("mac_address"),
        os_name=d.get("os_version") or d.get("os"),
        agent_status=_DEVICE_STATUS.get(status) or agent_status_from_last_seen(seen),
        isolated=bool(d["quarantined"]) if d.get("quarantined") is not None else None,
        last_seen=seen,
        raw=d,
        # the agent's security_products.antivirus entry: the local scanner (NGAV) is active
        host_reads=rep.antivirus("Carbon Black Cloud", ("AV_ACTIVE" in d["av_status"])
                                 if isinstance(d.get("av_status"), list) and d["av_status"] else None),
    )


def _alert_to_event(a: Dict[str, Any]) -> SecurityEvent:
    reason = a.get("reason")
    return SecurityEvent(
        source_event_id=str(a.get("id")),
        timestamp=parse_ts(a.get("backend_timestamp") or a.get("detection_timestamp")),
        severity=sev_from_score(a.get("severity"), _BANDS),
        rule_name=a.get("report_name") or a.get("type") or "carbon_black_alert",
        cve_ids=find_cves(reason, a.get("report_name")),
        affected_host=a.get("device_name"),
        affected_ip=a.get("device_internal_ip") or a.get("device_external_ip"),
        message=reason,
        raw=a,
    )


META = ProviderMeta(
    provider="carbon_black",
    label="Carbon Black Cloud",
    category="edr",
    description="Pull open alerts and the device inventory (last contact, quarantine) from Broadcom Carbon Black Cloud. High-severity alerts on hosts in the asset register surface as active-threat signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Carbon Black hostname", kind="url", is_credential=False,
                      placeholder="https://defense.conferdeploy.net",
                      help_text="Your environment's API hostname (Help → API Resources)."),
        ProviderField(key="org_key", label="Org key", kind="text", is_credential=False),
        ProviderField(key="api_id", label="API ID", kind="text"),
        ProviderField(key="api_secret", label="API secret key", kind="password",
                      help_text="Custom access level with org.alerts READ and device READ."),
    ],
    adapter_cls=CarbonBlackAdapter,
    docs_url="https://developer.carbonblack.com/reference/carbon-black-cloud/platform/latest/alerts-api/",
)
