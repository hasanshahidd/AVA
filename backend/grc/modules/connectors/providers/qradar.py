"""IBM QRadar adapter — SIEM inbound.

Pulls open offenses via the QRadar REST API (`GET /api/siem/offenses`),
newest-updated first. Paging uses QRadar's `Range: items=a-b` HEADER (a
query-string Range is ignored, which silently returned only the default page).
CVE ids are harvested from the offense description when present.

Auth: SEC token issued via the QRadar admin UI, sent as `SEC: <token>`.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import epoch, find_cves

logger = logging.getLogger(__name__)


class QRadarAdapter(SiemAdapter):
    provider = "qradar"

    def _headers(self) -> Dict[str, str]:
        token = self.credentials.get("sec_token")
        if not token:
            raise RuntimeError("QRadar credentials missing sec_token")
        return {
            "SEC": token,
            "Accept": "application/json",
            "Version": self.config.get("api_version", "16.0"),
        }

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = requests.get(
                f"{self.console_url}/api/system/about",
                headers=self._headers(),
                verify=self.verify_ssl,
                timeout=20,
            )
            if resp.status_code == 200:
                body = resp.json()
                return ConnectionTestResult(
                    success=True,
                    message="QRadar reachable.",
                    server_version=body.get("release_name"),
                )
            return ConnectionTestResult(
                success=False,
                message=f"QRadar /api/system/about returned {resp.status_code}",
            )
        except Exception as exc:
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[SecurityEvent]:
        flt = ["status=OPEN"]
        if since:
            flt.append(f"last_updated_time>={int(epoch(since) * 1000)}")
        params: Dict[str, Any] = {"filter": " AND ".join(flt), "sort": "-last_updated_time"}
        resp = requests.get(
            f"{self.console_url}/api/siem/offenses",
            headers={**self._headers(), "Range": f"items=0-{max(1, limit) - 1}"},
            params=params,
            verify=self.verify_ssl,
            timeout=60,
        )
        if resp.status_code not in (200, 206):
            raise RuntimeError(
                f"QRadar /siem/offenses failed ({resp.status_code}): {resp.text[:200]}"
            )
        events: List[SecurityEvent] = []
        for it in resp.json() or []:
            sev = _qradar_sev(it.get("severity"))
            events.append(SecurityEvent(
                source_event_id=str(it.get("id")),
                timestamp=_ms_to_dt(it.get("last_updated_time")),
                severity=sev,
                rule_name=it.get("description") or "qradar_offense",
                cve_ids=find_cves(it.get("description"), it.get("categories")),
                affected_host=it.get("offense_source"),
                affected_ip=None,
                message=it.get("offense_type"),
                raw=it,
            ))
        return events


def _qradar_sev(level: Any) -> str:
    try:
        lvl = int(level)
    except Exception:
        return "info"
    if lvl >= 9:  return "critical"
    if lvl >= 7:  return "high"
    if lvl >= 4:  return "medium"
    return "low"


def _ms_to_dt(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


META = ProviderMeta(
    provider="qradar",
    label="IBM QRadar",
    category="siem",
    description="Pull open offenses from QRadar. High-severity offenses tagged with hostnames matching the asset register surface as exploitation signals.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="QRadar console URL",
                      kind="url", placeholder="https://qradar.example.com",
                      is_credential=False),
        ProviderField(key="sec_token", label="SEC token",
                      kind="password", required=True),
        ProviderField(key="api_version", label="API version",
                      kind="text", required=False, placeholder="16.0",
                      is_credential=False),
    ],
    adapter_cls=QRadarAdapter,
    docs_url="https://www.ibm.com/docs/en/qsip/7.5?topic=overview-rest-api",
)
