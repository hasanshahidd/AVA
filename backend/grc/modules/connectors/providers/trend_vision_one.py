"""Trend Micro Vision One adapter — EDR inbound.

Pulls Workbench alerts through the Vision One v3.0 API:

    GET {region_base}/v3.0/workbench/alerts?startDateTime=..&endDateTime=..

Auth: a Vision One API key (Administration → API Keys) sent as a bearer
token; the role needs "Workbench → View" (and "Endpoint Inventory → View" for
devices). Results page via `nextLink` (followed on the configured host only).
Devices: GET {region_base}/v3.0/endpointSecurity/endpoints (top, nextLink) with
edrSensor.connectivity / lastConnectedDateTime and isolationStatus, then
GET /v3.0/endpointSecurity/endpoints/{agentGuid} per endpoint (capped) for what only the
details carry: interfaces[] (the only MAC source), os{}, description, recommendedActions.
Regional bases: api.xdr.trendmicro.com (US), api.eu.xdr.trendmicro.com,
api.in.xdr.trendmicro.com, api.sg.xdr.trendmicro.com, api.au.xdr.trendmicro.com,
api.xdr.trendmicro.co.jp, api.mea.xdr.trendmicro.com.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter, agent_status_from_last_seen
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import same_origin
from ._common import find_cves, first, http_error, iso_z, parse_ts, sev_word, since_or_default

logger = logging.getLogger(__name__)

_DEFAULT_BASE = "https://api.xdr.trendmicro.com"
_DEVICE_TOP = 100
# shortcut: one details call per endpoint for the first 500 only (rest keep the list record); raise when a sync budget allows
_DETAIL_CAP = 500


class TrendVisionOneAdapter(SiemAdapter):
    provider = "trend_vision_one"

    def _base(self) -> str:
        return self.console_url or _DEFAULT_BASE

    def _headers(self) -> Dict[str, str]:
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError("Trend Vision One is missing api_token")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = requests.get(f"{self._base()}/v3.0/healthcheck/connectivity",
                                headers=self._headers(), verify=self.verify_ssl, timeout=20)
            if resp.status_code == 200:
                return ConnectionTestResult(success=True, message="Connected to Trend Vision One.")
            return ConnectionTestResult(success=False, message=str(http_error("Trend Vision One", resp)))
        except Exception as exc:
            logger.warning("Trend Vision One test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        url: Optional[str] = f"{self._base()}/v3.0/workbench/alerts"
        params: Optional[Dict[str, Any]] = {
            "startDateTime": iso_z(since_or_default(since)),
            "endDateTime": iso_z(datetime.now(timezone.utc)),
            "dateTimeTarget": "createdDateTime",
            "orderBy": "createdDateTime desc",
        }
        return [_alert_to_event(a) for a in self._items(url, params, limit, "workbench alerts")]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        rows = self._items(f"{self._base()}/v3.0/endpointSecurity/endpoints", {"top": _DEVICE_TOP}, limit,
                           "endpoint list")
        return [_endpoint_to_device(e) for e in self._with_details(rows)]

    def _with_details(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Each row merged with its endpoint details; the first failed call (429, no role, error) stops
        further detail calls, so the remaining rows keep the list record only."""
        out, details_ok = [], True
        for i, e in enumerate(rows):
            detail = self._details(e.get("agentGuid")) if details_ok and i < _DETAIL_CAP else None
            details_ok = details_ok and detail is not None
            out.append(_merge(detail or {}, e))
        return out

    def _details(self, guid: Any) -> Optional[Dict[str, Any]]:
        """GET /v3.0/endpointSecurity/endpoints/{agentGuid} (Endpoint Inventory view); None stops further
        detail calls for this sync (no role / API error), so a bad key never costs one call per endpoint."""
        # https://automation.trendmicro.com/xdr/api-v3/#tag/Endpoint-Security/paths/~1v3.0~1endpointSecurity~1endpoints~1%7BendpointId%7D/get
        if not guid:
            return {}
        try:
            resp = requests.get(f"{self._base()}/v3.0/endpointSecurity/endpoints/{quote(str(guid), safe='')}",
                                headers=self._headers(), verify=self.verify_ssl, timeout=60)
        except Exception as exc:  # noqa: BLE001 - the list record is still written
            logger.warning("Trend Vision One endpoint details failed: %s", exc)
            return None
        if resp.status_code != 200:
            logger.warning("Trend Vision One endpoint details returned %s; using list records only", resp.status_code)
            return None
        try:
            body = resp.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else {}

    def _items(self, url: Optional[str], params: Optional[Dict[str, Any]], limit: int,
               action: str) -> List[Dict[str, Any]]:
        """Follow nextLink (it carries the query) on the same host only, so the key never leaves."""
        base, items = self._base(), []
        while url and len(items) < limit:
            resp = requests.get(url, headers=self._headers(), params=params,
                                verify=self.verify_ssl, timeout=60)
            if resp.status_code != 200:
                raise http_error(f"Trend Vision One {action}", resp)
            body = resp.json() or {}
            items.extend(body.get("items") or [])
            nxt = body.get("nextLink")
            url, params = (nxt if nxt and same_origin(nxt, base) else None), None
        return items[:limit]


def _merge(detail: Dict[str, Any], listed: Dict[str, Any]) -> Dict[str, Any]:
    """Details + list record; the list wins on a clash, nested objects (eppAgent, edrSensor) merged one level."""
    out = dict(detail)
    for k, v in listed.items():
        out[k] = {**out[k], **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _endpoint_to_device(e: Dict[str, Any]) -> EndpointDevice:
    sensor = e.get("edrSensor") or {}
    agent = e.get("eppAgent") or {}
    seen_raw = sensor.get("lastConnectedDateTime") or agent.get("lastConnectedDateTime")
    seen = parse_ts(seen_raw) if seen_raw else None
    conn = str(sensor.get("connectivity") or "").lower()
    iso = str(e.get("isolationStatus") or "").lower()
    return EndpointDevice(
        device_id=str(e.get("agentGuid")),
        host_name=e.get("endpointName"),
        ip_address=e.get("lastUsedIp") or first(e.get("ipAddresses")),
        mac_address=next((n.get("macAddress") for n in e.get("interfaces") or []
                          if isinstance(n, dict) and n.get("macAddress")), None),
        serial_number=e.get("serialNumber"),
        os_name=e.get("osName") or (e["os"].get("name") if isinstance(e.get("os"), dict) else None),
        agent_status=("online" if conn == "connected" else "disconnected") if conn else agent_status_from_last_seen(seen),
        isolated=(iso in ("on", "isolated")) if iso else None,
        last_seen=seen,
        raw=e,
    )


def _first_host(alert: Dict[str, Any]) -> Dict[str, Any]:
    for ent in (alert.get("impactScope") or {}).get("entities") or []:
        if ent.get("entityType") == "host" and isinstance(ent.get("entityValue"), dict):
            return ent["entityValue"]
    return {}


def _alert_to_event(a: Dict[str, Any]) -> SecurityEvent:
    host = _first_host(a)
    model = a.get("model")
    return SecurityEvent(
        source_event_id=str(a.get("id")),
        timestamp=parse_ts(a.get("createdDateTime")),
        severity=sev_word(a.get("severity")),
        rule_name=model or "vision_one_alert",
        cve_ids=find_cves(model, a.get("description"), a.get("matchedRules")),
        affected_host=host.get("name"),
        affected_ip=first(host.get("ips")),
        message=a.get("description"),
        raw=a,
    )


META = ProviderMeta(
    provider="trend_vision_one",
    label="Trend Micro Vision One",
    category="edr",
    description="Pull Workbench alerts and the endpoint inventory (sensor connectivity, isolation) from Trend Micro Vision One (XDR). High-severity alerts on hosts in the asset register surface as active-threat signals.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Regional API base URL", kind="url", required=False,
                      is_credential=False, placeholder=_DEFAULT_BASE,
                      help_text="US default. EU https://api.eu.xdr.trendmicro.com, IN/SG/AU/JP/MEA have their own hosts."),
        ProviderField(key="api_token", label="API key", kind="password",
                      help_text="Administration → API Keys. Role needs Workbench view and Endpoint Inventory view."),
    ],
    adapter_cls=TrendVisionOneAdapter,
    docs_url="https://automation.trendmicro.com/xdr/api-v3/",
)
