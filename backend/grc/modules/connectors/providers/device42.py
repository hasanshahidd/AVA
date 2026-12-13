"""Device42 adapter — configuration-item import.

Reads devices via `GET /api/1.0/devices/all/?offset=&limit=` (HTTP Basic) →
`{"Devices": [...], "total_count": N}`; each device carries `ip_addresses`
and `mac_addresses` lists, `serial_no`, `hw_model`, `manufacturer`, `os` /
`osver`, `type`, `service_level` (Device42's environment: Production, QA...),
`in_service`, `customer` (the owning department) and `building`. Also read, each optional:
software in use (`GET /api/1.0/software_details/` -> software, version, vendor, device_id /
device, install_date, first_detected, last_updated) as the host's program list, and the
hardware models (`GET /api/2.0/hardwares/` -> hardware_models[].end_of_life_date /
end_of_support_date) joined on the device's hw_model_id. Pull-only.

API reference: https://api.device42.com/#!/Devices/getDevicesAll
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from ._saas_http import base_url, check, http, probe

LABEL = "Device42"
_PAGE = 500


class Device42Adapter(CmdbAdapter):
    provider = "device42"

    def _get(self, path: str, params: Dict[str, Any], action: str = "") -> Dict[str, Any]:
        user, pwd = self.credentials.get("username"), self.credentials.get("password")
        if not (user and pwd):
            raise RuntimeError(f"{LABEL}: credentials missing username/password")
        resp = http("GET", f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, auth=(user, pwd), headers={"Accept": "application/json"}, params=params)
        return check(resp, LABEL, action or f"{path} read").json() or {}

    def _page(self, offset: int, size: int) -> Dict[str, Any]:
        return self._get("/api/1.0/devices/all/", {"offset": offset, "limit": size}, "device read")

    def _list(self, path: str, key: str) -> List[Dict[str, Any]]:
        """Every row of a limit/offset list; stops on a short page, or when a page brings nothing new
        (an endpoint that ignores offset)."""
        out: List[Dict[str, Any]] = []
        seen: set = set()
        while len(out) < kit.EXTRA_ROWS:
            rows = [r for r in self._get(path, {"offset": len(out), "limit": _PAGE}).get(key) or [] if isinstance(r, dict)]
            ident = lambda r: (r.get("id"), r.get("device_id"), r.get("software_id"), r.get("hardware_id"))  # noqa: E731
            new = [r for r in rows if ident(r) not in seen]
            seen.update(ident(r) for r in new)
            out.extend(new)
            if len(rows) < _PAGE or not new:
                break
        return out

    def test_connection(self) -> ConnectionTestResult:
        def run():
            return {"total_records": self._page(0, 1).get("total_count")}
        return probe(LABEL, run, "Connected to Device42: read access to devices.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        devices: List[Dict[str, Any]] = []
        while len(devices) < limit:
            body = self._page(len(devices), _PAGE)
            rows = body.get("Devices") or []
            devices.extend(rows)
            total = body.get("total_count")
            if not rows or (total is not None and len(devices) >= int(total)):
                break
        devices = devices[:limit]
        ids = {str(d.get("device_id") or d.get("id")) for d in devices}
        by_name = {str(d.get("name")).lower(): str(d.get("device_id") or d.get("id")) for d in devices if d.get("name")}
        sw_rows = kit.extra_read(self, "software in use (software_details)",
                                 lambda: self._list("/api/1.0/software_details/", "software_details"))
        sw = kit.group(sw_rows or [], lambda r: str(r.get("device_id")) if str(r.get("device_id")) in ids
                       else by_name.get(str(r.get("device") or "").lower()), ids, self, "software in use")
        models = kit.extra_read(self, "hardware model end of life (hardwares)",
                                lambda: self._list("/api/2.0/hardwares/", "hardware_models"))
        eol = {str(m.get("hardware_id") or m.get("id")): m for m in models or []}
        cis = []
        for d in devices:
            did, rec = str(d.get("device_id") or d.get("id")), dict(d)
            m = eol.get(str(d.get("hw_model_id")))
            if m:
                rec.update({k: m[k] for k in ("end_of_life_date", "end_of_support_date") if m.get(k)})
            installed = sw.get(did) if sw_rows is not None else None
            if installed is not None:
                rec["software_in_use"] = len(installed)
            ci = _to_ci(rec)
            ci.software = kit.programs(installed, lambda r: kit.program(r.get("software"), r.get("version"),
                                                                       r.get("vendor"), "device42"))
            cis.append(ci)
        return cis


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
        owner=g("customer"), environment=g("service_level"),  # customer = the owning department, not a person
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
