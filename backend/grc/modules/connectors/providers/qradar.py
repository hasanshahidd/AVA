"""IBM QRadar adapter — SIEM inbound.

Pulls open offenses via the QRadar REST API (`GET /api/siem/offenses`),
newest-updated first. Paging uses QRadar's `Range: items=a-b` HEADER (a
query-string Range is ignored, which silently returned only the default page),
page by page until the `Content-Range: items a-b/<total>` total is reached.
CVE ids are harvested from the offense description when present.

Auth: SEC token issued via the QRadar admin UI, sent as `SEC: <token>`.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import epoch, find_cves, http_error

logger = logging.getLogger(__name__)

_PAGE = 100
# Business / Technical Owner, Contact and User asset properties name people: never kept.
_PERSONAL_PROPERTY = re.compile(r"owner|contact|user", re.I)
# offense_type ids (GET /api/siem/offense_types): 0 Source IP, 1 Destination IP, 3 Username,
# 7 Hostname, 11 Source IPv6, 12 Destination IPv6.
_SOURCE_IP_TYPES = {0, 11}
_HOST_TYPES = {1, 7, 12}
_USERNAME_TYPE = 3


class QRadarAdapter(SiemAdapter):
    provider = "qradar"

    def _headers(self) -> Dict[str, str]:
        token = self.credentials.get("sec_token")
        if not token:
            raise RuntimeError("QRadar credentials missing sec_token")
        return {
            "SEC": token,
            "Accept": "application/json",
            "Version": str(self.config.get("api_version") or "16.0"),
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
            return ConnectionTestResult(success=False, message=str(http_error("QRadar", resp)))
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
        return [_offense_to_event(r) for r in self._ranged("/api/siem/offenses", params, limit)]

    def _ranged(self, path: str, params: Optional[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
        """Every row of a QRadar list, paged by the Range: items=a-b header (Content-Range: items a-b/total)."""
        limit = max(1, limit)
        rows: List[Dict[str, Any]] = []
        while len(rows) < limit:
            lo = len(rows)
            hi = lo + min(_PAGE, limit - lo) - 1
            resp = requests.get(
                f"{self.console_url}{path}",
                headers={**self._headers(), "Range": f"items={lo}-{hi}"},
                params=params,
                verify=self.verify_ssl,
                timeout=60,
            )
            if resp.status_code not in (200, 206):
                raise http_error(f"QRadar {path.removeprefix('/api')}", resp)
            batch = [r for r in resp.json() or [] if isinstance(r, dict)]
            rows.extend(batch)
            total = _range_total(resp.headers.get("Content-Range"))
            if len(batch) < hi - lo + 1 or (total is not None and len(rows) >= total):
                break
        return rows[:limit]

    # ─── device list: the QRadar asset model ──────────────────────────
    devices_optional = True  # needs the Assets capability on the token; offenses sync without it

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        devices = [_asset_to_device(a) for a in self._ranged("/api/asset_model/assets", None, limit)]
        rep.start(self)
        self.read_notes["vulnerabilities (QVM)"] = (
            "not read: per-asset CVEs exist only behind QRadar Vulnerability Manager saved searches (licensed "
            "add-on, asynchronous task); the asset model's vulnerability_count / risk_score_sum are kept")
        return devices


def _offense_to_event(it: Dict[str, Any]) -> SecurityEvent:
    kind, source = it.get("offense_type"), it.get("offense_source")
    return SecurityEvent(
        source_event_id=str(it.get("id")),
        timestamp=_ms_to_dt(it.get("start_time") or it.get("last_updated_time")),
        severity=_qradar_sev(it.get("severity")),
        rule_name=it.get("description") or "qradar_offense",
        cve_ids=find_cves(it.get("description"), it.get("categories")),
        # offense_source is typed by offense_type: the offense is indexed on that property.
        affected_host=source if kind in _HOST_TYPES else None,
        affected_ip=source if kind in _SOURCE_IP_TYPES else None,
        user=source if kind == _USERNAME_TYPE else None,
        message=(it.get("description") or "").strip() or None,
        raw=it,
    )


def _asset_to_device(a: Dict[str, Any]) -> EndpointDevice:
    """An asset-model record: identity from its interfaces / hostnames. The whole record is kept as raw,
    minus the owner / contact / user properties (personal data), with the properties also by name."""
    nics = [n for n in a.get("interfaces") or [] if isinstance(n, dict)]
    ips = [ip.get("value") for n in nics for ip in n.get("ip_addresses") or [] if isinstance(ip, dict) and ip.get("value")]
    names = [h.get("name") for h in a.get("hostnames") or [] if isinstance(h, dict) and h.get("name")]
    kept = [p for p in a.get("properties") or []
            if isinstance(p, dict) and p.get("name") and not _PERSONAL_PROPERTY.search(str(p["name"]))]
    props = {p["name"]: p.get("value") for p in kept}
    raw = {**a, "properties": kept, "property": props, "unified_name": props.get("Unified Name"),
           "asset_type": props.get("Asset Type"), "hostname_list": names, "ip_list": ips,
           "mac_list": [n["mac_address"] for n in nics if n.get("mac_address")]}
    return EndpointDevice(
        device_id=str(a.get("id")), host_name=names[0] if names else props.get("Given Name"),
        ip_address=ips[0] if ips else None,
        mac_address=next((n.get("mac_address") for n in nics if n.get("mac_address")), None),
        raw=raw)


def _range_total(value: Optional[str]) -> Optional[int]:
    try:
        return int(str(value).rsplit("/", 1)[1])
    except (IndexError, ValueError):
        return None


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
