"""Graylog adapter — SIEM inbound.

Pulls alerts from the Graylog Events API:

    POST {graylog}/api/events/search   {"filter": {"alerts": "only"}, "page": n, "per_page": m, ...}

paged until `total_events` is reached.

Auth: a Graylog access token sent as HTTP basic `<token>:token` (Graylog's
documented token scheme). Write-ish calls need `X-Requested-By`.

Device list: the Graylog Sidecars, GET {graylog}/api/sidecars (1-based `page` / `per_page`),
each one a host with its OS, IP, sidecar version, `active` flag and collector status
(0 running, 1 unknown, 2 failing, 3 stopped). Needs the sidecars:read permission.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import find_cves, http_error, parse_ts, since_or_default

logger = logging.getLogger(__name__)

_HEADERS = {"Accept": "application/json", "Content-Type": "application/json",
            "X-Requested-By": "caiva-connector"}
# Graylog event priority: 1 low, 2 normal/medium, 3 high, 4 critical (6.x).
_PRIORITY = {1: "low", 2: "medium", 3: "high", 4: "critical"}
_PAGE = 500


class GraylogAdapter(SiemAdapter):
    provider = "graylog"

    def _auth(self):
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError("Graylog is missing api_token")
        return (token, "token")

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = requests.get(f"{self.console_url}/api/system", auth=self._auth(), headers=_HEADERS,
                                verify=self.verify_ssl, timeout=20)
            if resp.status_code == 200:
                return ConnectionTestResult(success=True, message="Connected to Graylog.",
                                            server_version=(resp.json() or {}).get("version"))
            return ConnectionTestResult(success=False, message=str(http_error("Graylog", resp)))
        except Exception as exc:
            logger.warning("Graylog test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        start = since_or_default(since)
        limit = max(1, limit)
        per_page = min(limit, _PAGE)
        timerange = {"type": "absolute", "from": start.astimezone(timezone.utc).isoformat(),
                     "to": datetime.now(timezone.utc).isoformat()}
        events: List[SecurityEvent] = []
        page = 1
        while len(events) < limit:  # 1-based page / per_page, until total_events
            resp = requests.post(f"{self.console_url}/api/events/search", auth=self._auth(), headers=_HEADERS,
                                 json={"query": "", "page": page, "per_page": per_page,
                                       "filter": {"alerts": "only"}, "sort_by": "timestamp",
                                       "sort_direction": "desc", "timerange": timerange},
                                 verify=self.verify_ssl, timeout=60)
            if resp.status_code != 200:
                raise http_error("Graylog events search", resp)
            payload = resp.json() or {}
            defs = (payload.get("context") or {}).get("event_definitions") or {}
            batch = payload.get("events") or []
            events.extend(_to_event(e.get("event") or {}, defs) for e in batch)
            try:
                total = int(payload.get("total_events"))
            except (TypeError, ValueError):
                total = None
            if len(batch) < per_page or (total is not None and page * per_page >= total):
                break
            page += 1
        return events[:limit]

    devices_optional = True  # needs sidecars:read; the alerts still sync without it

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        sidecars: List[Dict[str, Any]] = []
        page = 1
        while len(sidecars) < limit:
            resp = requests.get(f"{self.console_url}/api/sidecars", auth=self._auth(), headers=_HEADERS,
                                params={"page": page, "per_page": _PAGE}, verify=self.verify_ssl, timeout=60)
            if resp.status_code != 200:
                raise http_error("Graylog sidecars", resp)
            body = resp.json() or {}
            batch = [s for s in body.get("sidecars") or [] if isinstance(s, dict)]
            sidecars.extend(batch)
            if len(batch) < _PAGE or len(sidecars) >= int(body.get("total") or 0):
                break
            page += 1
        rep.start(self)
        self.read_notes["installed software / CVEs"] = "not offered: sidecars report collector state only"
        return [_sidecar_to_device(s) for s in sidecars[:limit]]


# Sidecar.Status codes (graylog2-server org.graylog.plugins.sidecar.rest.models.Sidecar)
_SIDECAR_STATUS = {0: "running", 1: "unknown", 2: "failing", 3: "stopped"}


def _sidecar_to_device(s: Dict[str, Any]) -> EndpointDevice:
    nd = s.get("node_details") or {}
    code = (nd.get("status") or {}).get("status")
    seen = s.get("last_seen")
    return EndpointDevice(
        device_id=str(s.get("node_id")), host_name=s.get("node_name"), ip_address=nd.get("ip") or None,
        os_name=nd.get("operating_system") or None,
        agent_status={True: "online", False: "offline"}.get(s.get("active")),
        last_seen=parse_ts(seen) if seen else None,
        raw={**s, "collector_status": _SIDECAR_STATUS.get(code)})  # the status code as Graylog's word


def _to_event(ev: Dict[str, Any], defs: Dict[str, Any]) -> SecurityEvent:
    title = (defs.get(ev.get("event_definition_id")) or {}).get("title")
    fields = ev.get("fields") or {}
    try:
        severity = _PRIORITY.get(int(ev.get("priority")), "info")
    except (TypeError, ValueError):
        severity = "info"
    return SecurityEvent(
        source_event_id=str(ev.get("id")),
        timestamp=parse_ts(ev.get("timestamp")),
        severity=severity,
        rule_name=title or ev.get("message") or "graylog_alert",
        cve_ids=find_cves(ev.get("message"), fields),
        affected_host=fields.get("host") or fields.get("source") or ev.get("source"),
        affected_ip=fields.get("src_ip") or fields.get("source_ip"),
        user=fields.get("user_name") or fields.get("username"),
        message=ev.get("message"),
        raw=ev,
    )


META = ProviderMeta(
    provider="graylog",
    label="Graylog",
    category="siem",
    description="Pull alerts from Graylog event definitions. CVE-tagged and high-priority alerts surface as active-exploitation signals.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Graylog URL", kind="url", is_credential=False,
                      placeholder="https://graylog.example.com:9000"),
        ProviderField(key="api_token", label="Access token", kind="password",
                      help_text="System → Users → Edit tokens. Needs events read permission (and sidecars read for the host list)."),
    ],
    adapter_cls=GraylogAdapter,
    docs_url="https://go2docs.graylog.org/current/setting_up_graylog/rest_api.html",
)
