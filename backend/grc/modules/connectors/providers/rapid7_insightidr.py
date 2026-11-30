"""Rapid7 InsightIDR adapter — SIEM inbound.

Pulls open investigations from the Insight platform:

    GET https://{region}.api.insight.rapid7.com/idr/v2/investigations

Auth: an Insight platform API key (organisation or user key) sent as
`X-Api-Key`. Connectivity is proven with the platform's `/validate` endpoint.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import find_cves, http_error, iso_z, parse_ts, sev_word

logger = logging.getLogger(__name__)

_REGIONS = ["us", "us2", "us3", "eu", "ca", "au", "ap"]
_PAGE = 100


class InsightIdrAdapter(SiemAdapter):
    provider = "rapid7_insightidr"

    def _base(self) -> str:
        region = (self.config.get("region") or "us").strip().lower()
        if region not in _REGIONS:
            raise RuntimeError(f"Unknown Insight region {region!r}")
        return f"https://{region}.api.insight.rapid7.com"

    def _headers(self) -> Dict[str, str]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError("Rapid7 InsightIDR is missing api_key")
        # v2 investigations require the preview Accept-version header.
        return {"X-Api-Key": key, "Accept": "application/json",
                "Accept-version": "investigations-preview"}

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = requests.get(f"{self._base()}/validate", headers=self._headers(),
                                verify=self.verify_ssl, timeout=20)
            if resp.status_code == 200:
                return ConnectionTestResult(success=True, message="Connected to Rapid7 InsightIDR.")
            return ConnectionTestResult(success=False, message=str(http_error("Rapid7 Insight", resp)))
        except Exception as exc:
            logger.warning("InsightIDR test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        params: Dict[str, Any] = {"statuses": "OPEN,INVESTIGATING", "size": min(limit, _PAGE),
                                  "index": 0, "sort": "created_time,DESC"}
        if since:
            params["start_time"] = iso_z(since)
        events: List[SecurityEvent] = []
        while len(events) < limit:
            resp = requests.get(f"{self._base()}/idr/v2/investigations", headers=self._headers(),
                                params=params, verify=self.verify_ssl, timeout=60)
            if resp.status_code != 200:
                raise http_error("Rapid7 InsightIDR investigations", resp)
            body = resp.json() or {}
            data = body.get("data") or []
            events.extend(_inv_to_event(i) for i in data)
            meta = body.get("metadata") or {}
            if not data or params["index"] + 1 >= int(meta.get("total_pages") or 1):
                break
            params["index"] += 1
        return events[:limit]


def _inv_to_event(inv: Dict[str, Any]) -> SecurityEvent:
    title = inv.get("title")
    return SecurityEvent(
        source_event_id=str(inv.get("rrn") or inv.get("id")),
        timestamp=parse_ts(inv.get("created_time")),
        severity=sev_word(inv.get("priority")),
        rule_name=title or "insightidr_investigation",
        cve_ids=find_cves(title),
        affected_host=None,  # hosts live on the investigation's alerts, not the summary
        affected_ip=None,
        message=f"{inv.get('source') or ''} {inv.get('disposition') or ''}".strip() or title,
        raw=inv,
    )


META = ProviderMeta(
    provider="rapid7_insightidr",
    label="Rapid7 InsightIDR",
    category="siem",
    description="Pull open investigations from Rapid7 InsightIDR. High-priority and CVE-tagged investigations surface as active-exploitation signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="region", label="Insight region", kind="select", is_credential=False,
                      options=[{"value": r, "label": r.upper()} for r in _REGIONS]),
        ProviderField(key="api_key", label="Insight API key", kind="password",
                      help_text="Insight Platform → API Key Management (organisation key recommended)."),
    ],
    adapter_cls=InsightIdrAdapter,
    docs_url="https://help.rapid7.com/insightidr/en-us/api/v2/docs.html",
)
