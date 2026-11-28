"""Carbon Black Cloud adapter — EDR inbound.

Pulls open alerts through the Alerts v7 search API:

    POST {hostname}/api/alerts/v7/orgs/{org_key}/alerts/_search

Auth: an API key of access level "custom" with `org.alerts` READ, sent as
`X-Auth-Token: <api_secret>/<api_id>`. Severity is 1-10.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import find_cves, http_error, iso_z, parse_ts, require, sev_from_score, since_or_default

logger = logging.getLogger(__name__)

_BANDS = ((9, "critical"), (7, "high"), (4, "medium"), (1, "low"))
_PAGE = 500


class CarbonBlackAdapter(SiemAdapter):
    provider = "carbon_black"

    def _url(self) -> str:
        (org,) = require(self.config, "Carbon Black Cloud", "org_key")
        return f"{self.console_url}/api/alerts/v7/orgs/{org}/alerts/_search"

    def _headers(self) -> Dict[str, str]:
        api_id, secret = require(self.credentials, "Carbon Black Cloud", "api_id", "api_secret")
        return {"X-Auth-Token": f"{secret}/{api_id}", "Content-Type": "application/json",
                "Accept": "application/json"}

    def _search(self, body: Dict[str, Any]) -> Dict[str, Any]:
        resp = requests.post(self._url(), headers=self._headers(), json=body,
                             verify=self.verify_ssl, timeout=60)
        if resp.status_code != 200:
            raise http_error("Carbon Black alerts search", resp)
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
    description="Pull open alerts from Broadcom Carbon Black Cloud. High-severity alerts on hosts in the asset register surface as active-threat signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Carbon Black hostname", kind="url", is_credential=False,
                      placeholder="https://defense.conferdeploy.net",
                      help_text="Your environment's API hostname (Help → API Resources)."),
        ProviderField(key="org_key", label="Org key", kind="text", is_credential=False),
        ProviderField(key="api_id", label="API ID", kind="text"),
        ProviderField(key="api_secret", label="API secret key", kind="password",
                      help_text="Custom access level with org.alerts READ."),
    ],
    adapter_cls=CarbonBlackAdapter,
    docs_url="https://developer.carbonblack.com/reference/carbon-black-cloud/platform/latest/alerts-api/",
)
