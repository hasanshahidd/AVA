"""BMC Helix CMDB adapter — configuration-item import.

CMDB classes are AR System forms, so CIs are read through the AR REST entry
API: `GET /api/arsys/v1/entry/BMC.CORE:BMC_ComputerSystem?q=<qualification>
&offset=&limit=` → `{"entries": [{"values": {...}}]}`. Default qualification:
production dataset (BMC.ASSET), not marked as deleted. Auth is the AR-JWT flow
of the BMC Helix ITSM adapter (borrowed, not copied); the token is released
after each run. Pull-only.

BMC_ComputerSystem carries no IP address (that lives on BMC_IPEndpoint), so
matching uses serial, hostname/FQDN and name.

API reference: https://docs.bmc.com/docs/ars/91/developing/rest-api-overview
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, probe
from .bmc_remedy import BmcRemedyAdapter

LABEL = "BMC Helix CMDB"
_DEFAULT_FORM = "BMC.CORE:BMC_ComputerSystem"
_DEFAULT_FILTER = "'DatasetId' = \"BMC.ASSET\" AND ('MarkAsDeleted' = $NULL$ OR 'MarkAsDeleted' = \"No\")"
_PAGE = 100


class BmcHelixCmdbAdapter(CmdbAdapter):
    provider = "bmc_helix_cmdb"

    # AR-JWT login / logout / 401-retry request, shared with the ITSM adapter
    # (they only use console_url / credentials / oauth_tokens / verify_ssl).
    _login = BmcRemedyAdapter._login
    _logout = BmcRemedyAdapter._logout
    _request = BmcRemedyAdapter._request

    def _form(self) -> str:
        return (self.config.get("ci_form") or _DEFAULT_FORM).strip()

    def _filter(self) -> Optional[str]:
        raw = self.config.get("ci_filter")
        return _DEFAULT_FILTER if raw is None else (raw.strip() or None)

    def _page(self, offset: int, size: int) -> List[Dict[str, Any]]:
        self.console_url = base_url(self.console_url, LABEL)
        params = {"offset": str(offset), "limit": str(size)}
        if self._filter():
            params["q"] = self._filter()
        resp = self._request("GET", f"/api/arsys/v1/entry/{self._form()}", params=params)
        if resp.status_code == 404:
            return []  # AR answers 404 when no entry matches
        return [e.get("values") or {} for e in (check(resp, LABEL, "CI read").json() or {}).get("entries") or []]

    def test_connection(self) -> ConnectionTestResult:
        def run():
            try:
                self._page(0, 1)
                return {"form": self._form()}
            finally:
                self._logout()
        return probe(LABEL, run, f"Connected to BMC Helix CMDB: read access to '{self._form()}'.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read is cheap at this cap and the upsert is idempotent.
        cis: List[ConfigurationItem] = []
        try:
            offset = 0
            while len(cis) < limit:
                rows = self._page(offset, _PAGE)
                cis.extend(_to_ci(v) for v in rows)
                if len(rows) < _PAGE:
                    break
                offset += _PAGE
        finally:
            self._logout()
        return cis[:limit]


def _to_ci(v: Dict[str, Any]) -> ConfigurationItem:
    g = lambda k: (str(v.get(k)).strip() or None) if v.get(k) not in (None, "") else None  # noqa: E731
    host, domain = g("HostName"), g("Domain")
    fqdn = f"{host}.{domain}" if host and domain and "." not in host else (host if host and "." in host else None)
    return ConfigurationItem(
        source_id=g("InstanceId") or g("ReconciliationIdentity") or g("Name") or "",
        name=g("Name") or host or g("SerialNumber") or "", ci_type=g("ClassId"),
        host_name=host, fqdn=fqdn, serial_number=g("SerialNumber"), manufacturer=g("ManufacturerName"),
        model=g("Model"), location=g("Site"), status=g("AssetLifecycleStatus"), raw=v,
        owner=g("OwnerName"),  # CDM has no criticality / environment attribute on BMC_BaseElement
    )


META = ProviderMeta(
    provider="bmc_helix_cmdb",
    label="BMC Helix CMDB",
    category="cmdb",
    description="Import computer-system CIs from BMC Helix CMDB (production dataset) into your asset inventory. Matches on serial, hostname/FQDN and name.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Helix REST base URL", kind="url",
                      placeholder="https://helix.example.com", is_credential=False,
                      help_text="Base URL of your BMC Helix / AR System REST endpoint."),
        ProviderField(key="username", label="Service account username", kind="text", required=True),
        ProviderField(key="password", label="Service account password", kind="password", required=True),
        ProviderField(key="ci_form", label="CI class form", kind="text", required=False,
                      placeholder=_DEFAULT_FORM, is_credential=False,
                      help_text="CMDB class form to import. Default: BMC.CORE:BMC_ComputerSystem."),
        ProviderField(key="ci_filter", label="Qualification", kind="text", required=False,
                      placeholder=_DEFAULT_FILTER, is_credential=False,
                      help_text="AR qualification limiting which CIs are imported. Default: BMC.ASSET dataset, not marked deleted."),
    ],
    adapter_cls=BmcHelixCmdbAdapter,
    docs_url="https://docs.bmc.com/docs/ars/91/developing/rest-api-overview",
)
