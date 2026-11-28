"""Trend Micro Vision One adapter — EDR inbound.

Pulls Workbench alerts through the Vision One v3.0 API:

    GET {region_base}/v3.0/workbench/alerts?startDateTime=..&endDateTime=..

Auth: a Vision One API key (Administration → API Keys) sent as a bearer
token; the role needs "Workbench → View". Results page via `nextLink`.
Regional bases: api.xdr.trendmicro.com (US), api.eu.xdr.trendmicro.com,
api.in.xdr.trendmicro.com, api.sg.xdr.trendmicro.com, api.au.xdr.trendmicro.com,
api.xdr.trendmicro.co.jp, api.mea.xdr.trendmicro.com.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import find_cves, first, http_error, iso_z, parse_ts, sev_word, since_or_default

logger = logging.getLogger(__name__)

_DEFAULT_BASE = "https://api.xdr.trendmicro.com"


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
        events: List[SecurityEvent] = []
        while url and len(events) < limit:
            resp = requests.get(url, headers=self._headers(), params=params,
                                verify=self.verify_ssl, timeout=60)
            if resp.status_code != 200:
                raise http_error("Trend Vision One workbench alerts", resp)
            body = resp.json() or {}
            events.extend(_alert_to_event(a) for a in body.get("items") or [])
            url, params = body.get("nextLink"), None  # nextLink carries the query
        return events[:limit]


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
    description="Pull Workbench alerts from Trend Micro Vision One (XDR). High-severity alerts on hosts in the asset register surface as active-threat signals.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Regional API base URL", kind="url", required=False,
                      is_credential=False, placeholder=_DEFAULT_BASE,
                      help_text="US default. EU https://api.eu.xdr.trendmicro.com, IN/SG/AU/JP/MEA have their own hosts."),
        ProviderField(key="api_token", label="API key", kind="password",
                      help_text="Administration → API Keys. Role needs Workbench view."),
    ],
    adapter_cls=TrendVisionOneAdapter,
    docs_url="https://automation.trendmicro.com/xdr/api-v3/",
)
