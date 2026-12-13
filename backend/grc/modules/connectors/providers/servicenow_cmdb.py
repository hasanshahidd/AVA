"""ServiceNow CMDB adapter — configuration-item import.

Reads CIs from a CMDB class table via the Table API
(`GET /api/now/table/<ci_table>`, default `cmdb_ci_computer`), with display
values so reference fields (manufacturer, model, location) arrive as names. No
`sysparm_fields`: the Table API then returns every field of the CI record.
Offset-paginated (`sysparm_offset` / `sysparm_limit`). Auth is the same Basic /
OAuth bearer handling as the ServiceNow ticketing adapter (borrowed, not copied).
Also read, each optional (a refused table is noted, the CIs still land): the CIs'
software installations (`cmdb_sam_sw_install`, installed_on IN <sys_ids>: display_name /
version / publisher, else norm_product / norm_version / norm_publisher) as the host's
program list, and their relationships (`cmdb_rel_ci`, parent or child IN <sys_ids>).
Both are read with sysparm_display_value=all so a reference keeps its sys_id. Pull-only.

API reference: https://developer.servicenow.com/dev.do#!/reference/api/latest/rest/c_TableAPI
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from ._saas_http import base_url, check, probe
from .servicenow import ServiceNowAdapter

LABEL = "ServiceNow CMDB"
_DEFAULT_TABLE = "cmdb_ci_computer"
_DEFAULT_QUERY = "operational_status=1"  # Operational CIs only
_PAGE = 200
_IN_BATCH = 100  # CI sys_ids per installs / relationships query (keeps the URL bounded)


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
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        rows: List[Dict[str, Any]] = []
        offset = 0
        while len(rows) < limit:
            # No sysparm_fields: the whole CI record (every field of the class, custom u_ fields too) comes back.
            params = {"sysparm_display_value": "true",
                      "sysparm_exclude_reference_link": "true",
                      "sysparm_offset": str(offset), "sysparm_limit": str(_PAGE)}
            if self._query():
                params["sysparm_query"] = self._query()
            page = (self._get(params).json() or {}).get("result") or []
            rows.extend(page)
            if len(page) < _PAGE:
                break
            offset += _PAGE
        rows = rows[:limit]
        ids = [str(r.get("sys_id")) for r in rows if r.get("sys_id")]
        installs = kit.extra_read(self, "software installs (cmdb_sam_sw_install)",
                                  lambda: self._by_ci("cmdb_sam_sw_install", "installed_on", ids))
        rels = kit.extra_read(self, "relationships (cmdb_rel_ci)", lambda: self._relationships(ids))
        known = set(ids)
        sw = kit.group(installs or [], lambda r: _value(r.get("installed_on")), known, self, "software installs")
        by_ci: Dict[str, List[Dict[str, Any]]] = {}
        for r in rels or []:
            for side, other, role in (("parent", "child", "parent"), ("child", "parent", "child")):
                me = _value(r.get(side))
                if me in known:
                    by_ci.setdefault(me, []).append({"type": _shown(r.get("type")), "role": role,
                                                     "with": _shown(r.get(other)),
                                                     "with_id": _value(r.get(other))})
        cis = []
        for r in rows:
            sid = str(r.get("sys_id") or "")
            if rels is not None:
                r = {**r, "relationships": by_ci.get(sid, [])}
            if installs is not None and sid in sw:
                r = {**r, "software_installs": len(sw[sid])}
            ci = _to_ci(r)
            ci.software = kit.programs(sw.get(sid), _program) if installs is not None and sid in sw else None
            cis.append(ci)
        return cis

    def _all(self, table: str, query: str) -> List[Dict[str, Any]]:
        """Every row of a table matching `query`, display and stored value of every field (sysparm_display_value
        = all), so a reference names the CI (value = sys_id) and shows its name (display_value)."""
        out: List[Dict[str, Any]] = []
        offset = 0
        while True:
            resp = check(self._request("GET", f"/api/now/table/{table}", params={
                "sysparm_query": query, "sysparm_display_value": "all", "sysparm_exclude_reference_link": "true",
                "sysparm_offset": str(offset), "sysparm_limit": str(_PAGE)}), LABEL, f"{table} read")
            page = (resp.json() or {}).get("result") or []
            out.extend(page)
            if len(page) < _PAGE or len(out) >= kit.EXTRA_ROWS:
                return out
            offset += _PAGE

    def _by_ci(self, table: str, ref: str, ids: List[str]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for i in range(0, len(ids), _IN_BATCH):
            out.extend(self._all(table, f"{ref}IN{','.join(ids[i:i + _IN_BATCH])}"))
        return out

    def _relationships(self, ids: List[str]) -> List[Dict[str, Any]]:
        """cmdb_rel_ci rows with one of these CIs as parent or child (each row once)."""
        seen: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(ids), _IN_BATCH):
            chunk = ",".join(ids[i:i + _IN_BATCH])
            for r in self._all("cmdb_rel_ci", f"parentIN{chunk}^ORchildIN{chunk}"):
                seen[str(_value(r.get("sys_id")) or len(seen))] = r
        return list(seen.values())


def _value(v: Any) -> Optional[str]:
    """Stored value of a sysparm_display_value=all field ({"display_value", "value"}) or a plain value."""
    v = v.get("value") if isinstance(v, dict) else v
    return str(v).strip() or None if v not in (None, "") else None


def _shown(v: Any) -> Optional[str]:
    v = (v.get("display_value") or v.get("value")) if isinstance(v, dict) else v
    return str(v).strip() or None if v not in (None, "") else None


def _program(r: Dict[str, Any]):
    """A cmdb_sam_sw_install row: the discovered name / version / publisher, else the normalized ones."""
    return kit.program(_shown(r.get("display_name")) or _shown(r.get("norm_product")),
                       _shown(r.get("version")) or _shown(r.get("norm_version")),
                       _shown(r.get("publisher")) or _shown(r.get("norm_publisher")), "servicenow_cmdb")


def _to_ci(r: Dict[str, Any]) -> ConfigurationItem:
    g = lambda k: (str(r.get(k)).strip() or None) if r.get(k) not in (None, "") else None  # noqa: E731
    os_name = " ".join(x for x in (g("os"), g("os_version")) if x) or None
    return ConfigurationItem(
        source_id=g("sys_id") or g("name") or "", name=g("name") or g("host_name") or g("serial_number") or "",
        ci_type=g("sys_class_name"), host_name=g("host_name"), fqdn=g("fqdn"), ip_address=g("ip_address"),
        mac_address=g("mac_address"), serial_number=g("serial_number"), manufacturer=g("manufacturer"),
        model=g("model_id"), os_name=os_name, location=g("location"), status=g("operational_status"), raw=r,
        # owned_by / assigned_to name a person: never put on the asset (owner rule). busines_criticality is
        # ServiceNow's own spelling (cmdb_ci_service); a field the class lacks is absent.
        criticality=g("busines_criticality"), environment=g("used_for"),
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
