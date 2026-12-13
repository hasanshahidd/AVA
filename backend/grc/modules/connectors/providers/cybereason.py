"""Cybereason adapter — EDR inbound.

Cybereason's REST API is session-based: POST {server}/login.html with the API
user's username + password sets a JSESSIONID cookie, which every later call
on the same `requests.Session` carries. MalOps (Cybereason's correlated
detections) come from the MalOp inbox:

    POST {server}/rest/detection/inbox   {"startTime": <ms>, "endTime": <ms>}

Sensors (device inventory): POST {server}/rest/sensors/query
{"limit", "offset", "filters", "sortingFieldName", "sortDirection"} -> {"sensors": [...],
"totalResults"}; each sensor has status (Online / Offline / Stale / Archived) and isolated.

The sensor record is the whole documented sensorDetails object (91 fields). Cybereason's API has no installed
software, vulnerability or patch list per machine (noted on each sync).
The account needs the "REST API" role. A failed login is answered with the
login page itself (HTTP 200), so login success is proven by the inbox call
returning JSON rather than HTML.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import epoch, find_cves, http_error, parse_ts, require, sev_word, since_or_default

logger = logging.getLogger(__name__)


_SENSOR_PAGE = 1000
_SENSOR_STATUS = {"online": "online", "offline": "offline", "stale": "stale", "archived": "inactive"}


class CybereasonAdapter(SiemAdapter):
    provider = "cybereason"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._s: Optional[requests.Session] = None  # one login per sync (events + devices)

    def _session(self) -> requests.Session:
        if self._s is None:
            self._s = self._login()
        return self._s

    def _login(self) -> requests.Session:
        user, pwd = require(self.credentials, "Cybereason", "username", "password")
        s = requests.Session()
        s.verify = self.verify_ssl
        resp = s.post(f"{self.console_url}/login.html", data={"username": user, "password": pwd},
                      headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=20)
        if resp.status_code != 200:
            raise http_error("Cybereason login", resp)
        return s

    def _inbox(self, s: requests.Session, start_ms: int, end_ms: int) -> List[Dict[str, Any]]:
        resp = s.post(f"{self.console_url}/rest/detection/inbox",
                      json={"startTime": start_ms, "endTime": end_ms},
                      headers={"Content-Type": "application/json", "Accept": "application/json"},
                      timeout=60)
        if resp.status_code != 200:
            raise http_error("Cybereason MalOp inbox", resp)
        try:
            body = resp.json()
        except ValueError:
            raise RuntimeError("Cybereason login failed (got the login page, not JSON); check the API user")
        return (body or {}).get("malops") or []

    def test_connection(self) -> ConnectionTestResult:
        try:
            now = int(time.time() * 1000)
            self._inbox(self._session(), now - 60_000, now)
            return ConnectionTestResult(success=True, message="Connected to Cybereason.")
        except Exception as exc:
            logger.warning("Cybereason test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        start = int(epoch(since_or_default(since)) * 1000)
        malops = self._inbox(self._session(), start, int(time.time() * 1000))
        malops.sort(key=lambda m: m.get("lastUpdateTime") or 0, reverse=True)
        return [_malop_to_event(m) for m in malops[:limit]]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        s, out, offset = self._session(), [], 0
        while len(out) < limit:
            resp = s.post(f"{self.console_url}/rest/sensors/query",
                          json={"limit": _SENSOR_PAGE, "offset": offset, "filters": [],
                                "sortingFieldName": "machineName", "sortDirection": "ASC"},
                          headers={"Content-Type": "application/json", "Accept": "application/json"}, timeout=60)
            if resp.status_code != 200:
                raise http_error("Cybereason sensors query", resp)
            try:
                body = resp.json() or {}
            except ValueError:
                raise RuntimeError("Cybereason login failed (got the login page, not JSON); check the API user")
            rows = body.get("sensors") or []
            out.extend(_sensor_to_device(x) for x in rows)
            offset += len(rows)
            if len(rows) < _SENSOR_PAGE or offset >= int(body.get("totalResults") or 0):
                break
        rep.start(self)
        self.read_notes["installed software / CVEs"] = "not offered by the Cybereason API"
        return out[:limit]


def _sensor_to_device(x: Dict[str, Any]) -> EndpointDevice:
    status = str(x.get("status") or "").lower()
    # the sensor record names it lastPylumUpdateTimestampMs (epoch ms); the bare name is kept for older servers
    seen = x.get("lastPylumUpdateTimestampMs") or x.get("lastPylumUpdateTimestamp") or x.get("lastPylumInfoMsgUpdateTime")
    return EndpointDevice(
        device_id=str(x.get("sensorId") or x.get("pylumId")),
        host_name=x.get("machineName") or x.get("fqdn"),
        ip_address=x.get("internalIpAddress") or x.get("externalIpAddress") or None,
        serial_number=x.get("serialNumber") or None,
        os_name=x.get("osVersionType") or x.get("osType"),
        agent_status=_SENSOR_STATUS.get(status, status or None),
        isolated=bool(x["isolated"]) if x.get("isolated") is not None else None,
        last_seen=parse_ts(seen) if seen else None,
        raw=x,
    )


def _malop_to_event(m: Dict[str, Any]) -> SecurityEvent:
    machines = m.get("machines") or []
    name = m.get("displayName") or m.get("primaryRootCauseName")
    return SecurityEvent(
        source_event_id=str(m.get("guid")),
        timestamp=parse_ts(m.get("creationTime") or m.get("lastUpdateTime")),
        severity=sev_word(m.get("severity"), default="high"),  # every MalOp is a correlated attack
        rule_name=name or "cybereason_malop",
        cve_ids=find_cves(name, m.get("detectionTypes")),
        affected_host=(machines[0] or {}).get("displayName") if machines else None,
        affected_ip=None,
        message=", ".join(m.get("detectionTypes") or []) or m.get("status"),
        raw=m,
    )


META = ProviderMeta(
    provider="cybereason",
    label="Cybereason",
    category="edr",
    description="Pull MalOps (correlated endpoint detections) and the sensor inventory (status, isolation) from Cybereason. MalOps on hosts in the asset register surface as active-threat signals.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Cybereason server URL", kind="url", is_credential=False,
                      placeholder="https://<tenant>.cybereason.net"),
        ProviderField(key="username", label="API username", kind="text",
                      help_text="A dedicated user with the REST API role."),
        ProviderField(key="password", label="Password", kind="password"),
    ],
    adapter_cls=CybereasonAdapter,
    docs_url="https://api-doc.cybereason.com/en/latest/APIReference/MalopAPI/getMalopsInbox.html",
)
