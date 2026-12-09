"""ServiceNow CMDB adapter — configuration-item import.

Reads CIs from a CMDB class table via the Table API
(`GET /api/now/table/<ci_table>`, default `cmdb_ci_computer`), with display
values so reference fields (manufacturer, model, location) arrive as names.
Offset-paginated (`sysparm_offset` / `sysparm_limit`). Auth is the same Basic /
OAuth bearer handling as the ServiceNow ticketing adapter (borrowed, not copied).
Pull-only.

API reference: https://developer.servicenow.com/dev.do#!/reference/api/latest/rest/c_TableAPI
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, probe
from .servicenow import ServiceNowAdapter

LABEL = "ServiceNow CMDB"
_DEFAULT_TABLE = "cmdb_ci_computer"
_DEFAULT_QUERY = "operational_status=1"  # Operational CIs only
_PAGE = 200
_FIELDS = ("sys_id,name,host_name,fqdn,ip_address,mac_address,serial_number,manufacturer,"
           "model_id,os,os_version,location,operational_status,sys_class_name,"
           # owner / environment ("Used for") / criticality (cmdb_ci_service's busines_criticality,
           # ServiceNow's own spelling); fields a class lacks are simply absent from the reply.
           "owned_by,used_for,busines_criticality,"
           # kept on the asset (connectors/asset_fields.py)
           "install_status,warranty_expiration,support_group,assignment_group,department,virtual,last_discovered")


class ServiceNowCmdbAdapter(CmdbAdapter):
    provider = "servicenow_cmdb"

    # Same auth + request plumbing as the ticketing adapter (they only use
    # console_url / credentials / oauth_tokens / verify_ssl).
    _auth = ServiceNowAdapter._auth
    _request = ServiceNowAdapter._request

    def _table(self) -> str:
        return (self.config.get("ci_table") or _DEFAULT_TABLE).strip()

    def _query(self) -> str:
        raw = self.config.get("ci_query")
        return _DEFAULT_QUERY if raw is None else raw.strip()

    def _get(self, params: Dict[str, Any]):
        self.console_url = base_url(self.console_url, LABEL)
        return check(self._request("GET", f"/api/now/table/{self._table()}", params=params), LABEL, "CI read")

    def test_connection(self) -> ConnectionTestResult:
        def run():
            resp = self._get({"sysparm_limit": "1", "sysparm_fields": "sys_id"})
            return {"table": self._table(), "total_records": resp.headers.get("X-Total-Count")}
        return probe(LABEL, run, f"Connected to ServiceNow CMDB: read access to '{self._table()}'.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read is cheap at this cap and the upsert is idempotent.
        cis: List[ConfigurationItem] = []
        offset = 0
        while len(cis) < limit:
            params = {"sysparm_fields": _FIELDS, "sysparm_display_value": "true",
                      "sysparm_exclude_reference_link": "true",
                      "sysparm_offset": str(offset), "sysparm_limit": str(_PAGE)}
            if self._query():
                params["sysparm_query"] = self._query()
            rows = (self._get(params).json() or {}).get("result") or []
            cis.extend(_to_ci(r) for r in rows)
            if len(rows) < _PAGE:
                break
            offset += _PAGE
        return cis[:limit]


def _to_ci(r: Dict[str, Any]) -> ConfigurationItem:
    g = lambda k: (str(r.get(k)).strip() or None) if r.get(k) not in (None, "") else None  # noqa: E731
    os_name = " ".join(x for x in (g("os"), g("os_version")) if x) or None
    return ConfigurationItem(
        source_id=g("sys_id") or g("name") or "", name=g("name") or g("host_name") or g("serial_number") or "",
        ci_type=g("sys_class_name"), host_name=g("host_name"), fqdn=g("fqdn"), ip_address=g("ip_address"),
        mac_address=g("mac_address"), serial_number=g("serial_number"), manufacturer=g("manufacturer"),
        model=g("model_id"), os_name=os_name, location=g("location"), status=g("operational_status"), raw=r,
        owner=g("owned_by"), criticality=g("busines_criticality"), environment=g("used_for"),
    )


META = ProviderMeta(
    provider="servicenow_cmdb",
    label="ServiceNow CMDB",
    category="cmdb",
    description="Import configuration items from the ServiceNow CMDB (Table API) into your asset inventory. Matches on serial, MAC, FQDN, hostname and IP.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Instance URL", kind="url",
                      placeholder="https://your-instance.service-now.com", is_credential=False),
        ProviderField(key="username", label="Service account username", kind="text", required=True),
        ProviderField(key="password", label="Service account password", kind="password", required=True),
        ProviderField(key="ci_table", label="CI class table", kind="text", required=False,
                      placeholder=_DEFAULT_TABLE, is_credential=False,
                      help_text="CMDB class to import, e.g. cmdb_ci_computer, cmdb_ci_server, cmdb_ci_hardware. Default: cmdb_ci_computer."),
        ProviderField(key="ci_query", label="Encoded query", kind="text", required=False,
                      placeholder=_DEFAULT_QUERY, is_credential=False,
                      help_text="ServiceNow encoded query limiting which CIs are imported. Default: operational CIs only."),
    ],
    adapter_cls=ServiceNowCmdbAdapter,
    docs_url="https://developer.servicenow.com/dev.do#!/reference/api/latest/rest/c_TableAPI",
)
