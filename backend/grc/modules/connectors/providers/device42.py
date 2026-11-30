"""Device42 adapter — configuration-item import.

Reads devices via `GET /api/1.0/devices/all/?offset=&limit=` (HTTP Basic) →
`{"Devices": [...], "total_count": N}`; each device carries `ip_addresses`
and `mac_addresses` lists, `serial_no`, `hw_model`, `manufacturer`, `os` /
`osver`, `type`, `service_level` (Device42's environment: Production, QA...),
`in_service`, `customer` (the owning department) and `building`. Pull-only.

API reference: https://api.device42.com/#!/Devices/getDevicesAll
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, probe

LABEL = "Device42"
_PAGE = 500


class Device42Adapter(CmdbAdapter):
    provider = "device42"

    def _page(self, offset: int, size: int) -> Dict[str, Any]:
        user, pwd = self.credentials.get("username"), self.credentials.get("password")
        if not (user and pwd):
            raise RuntimeError(f"{LABEL}: credentials missing username/password")
        resp = http("GET", f"{base_url(self.console_url, LABEL)}/api/1.0/devices/all/", label=LABEL,
                    verify=self.verify_ssl, auth=(user, pwd), headers={"Accept": "application/json"},
                    params={"offset": offset, "limit": size})
        return check(resp, LABEL, "device read").json() or {}

    def test_connection(self) -> ConnectionTestResult:
        def run():
            return {"total_records": self._page(0, 1).get("total_count")}
        return probe(LABEL, run, "Connected to Device42: read access to devices.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read is cheap at this cap and the upsert is idempotent.
        cis: List[ConfigurationItem] = []
        offset = 0
        while len(cis) < limit:
            body = self._page(offset, _PAGE)
            rows = body.get("Devices") or []
            cis.extend(_to_ci(d) for d in rows)
            offset += len(rows)
            total = body.get("total_count")
            if not rows or (total is not None and offset >= int(total)):
                break
        return cis[:limit]


def _first(items: Any, key: str) -> Optional[str]:
    for it in items or []:
        if isinstance(it, dict) and it.get(key):
            return str(it[key])
    return None


def _to_ci(d: Dict[str, Any]) -> ConfigurationItem:
    g = lambda k: (str(d.get(k)).strip() or None) if d.get(k) not in (None, "") else None  # noqa: E731
    name = g("name") or g("serial_no") or ""
    os_name = " ".join(x for x in (g("os"), g("osver")) if x) or None
    in_service = d.get("in_service")
    return ConfigurationItem(
        source_id=str(d.get("device_id") or d.get("id") or name), name=name, ci_type=g("type"),
        host_name=g("name"), fqdn=name if "." in name else None,
        ip_address=_first(d.get("ip_addresses"), "ip"), mac_address=_first(d.get("mac_addresses"), "mac"),
        serial_number=g("serial_no"), manufacturer=g("manufacturer"), model=g("hw_model"),
        os_name=os_name, location=g("building"), raw=d,
        status=None if in_service is None else ("in service" if in_service else "out of service"),
        owner=g("customer"), environment=g("service_level"),
    )


META = ProviderMeta(
    provider="device42",
    label="Device42",
    category="cmdb",
    description="Import devices from Device42 (with IPs, MACs, serials, hardware model and OS) into your asset inventory.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Device42 URL", kind="url",
                      placeholder="https://device42.example.com", is_credential=False),
        ProviderField(key="username", label="API username", kind="text", required=True),
        ProviderField(key="password", label="API password", kind="password", required=True),
    ],
    adapter_cls=Device42Adapter,
    docs_url="https://api.device42.com/",
)
