"""BMC Helix CMDB adapter — configuration-item import.

CMDB classes are AR System forms, so CIs are read through the AR REST entry
API: `GET /api/arsys/v1/entry/BMC.CORE:BMC_ComputerSystem?q=<qualification>
&offset=&limit=` → `{"entries": [{"values": {...}}]}`. Default qualification:
production dataset (BMC.ASSET), not marked as deleted. Auth is the AR-JWT flow
of the BMC Helix ITSM adapter (borrowed, not copied); the token is released
after each run. Pull-only.

BMC_ComputerSystem carries no IP / MAC address: they live on BMC_IPEndpoint (Address) and BMC_LANEndpoint
(MACAddress), linked by BMC_HostedAccessPoint. Installed software is BMC_Product, linked by
BMC_HostedSystemComponents. Both are read through BMC.CORE:BMC_BaseRelationship (Source.InstanceId /
Destination.InstanceId / Source.ClassId / Destination.ClassId / Name, CDM BaseRelationship attributes),
then the destination forms by InstanceId; each of these reads is optional and noted when refused.

API reference: https://docs.bmc.com/docs/ars/91/developing/rest-api-overview
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from ._saas_http import base_url, check, probe
from .bmc_remedy import BmcRemedyAdapter

LABEL = "BMC Helix CMDB"
_DEFAULT_FORM = "BMC.CORE:BMC_ComputerSystem"
_DEFAULT_FILTER = "'DatasetId' = \"BMC.ASSET\" AND ('MarkAsDeleted' = $NULL$ OR 'MarkAsDeleted' = \"No\")"
_PAGE = 100
_ID_BATCH = 50   # instance ids per OR-qualification
_REL_FORM = "BMC.CORE:BMC_BaseRelationship"
# Hosted classes read through the CI's relationships: destination ClassId -> (form, report name)
_HOSTED = {"BMC_PRODUCT": ("BMC.CORE:BMC_Product", "installed products (BMC_Product)"),
           "BMC_IPENDPOINT": ("BMC.CORE:BMC_IPEndpoint", "IP addresses (BMC_IPEndpoint)"),
           "BMC_LANENDPOINT": ("BMC.CORE:BMC_LANEndpoint", "MAC addresses (BMC_LANEndpoint)")}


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

    def _page(self, offset: int, size: int, form: Optional[str] = None, q: Optional[str] = "") -> List[Dict[str, Any]]:
        self.console_url = base_url(self.console_url, LABEL)
        params = {"offset": str(offset), "limit": str(size)}
        q = self._filter() if q == "" else q
        if q:
            params["q"] = q
        resp = self._request("GET", f"/api/arsys/v1/entry/{form or self._form()}", params=params)
        if resp.status_code == 404:
            return []  # AR answers 404 when no entry matches
        return [e.get("values") or {} for e in (check(resp, LABEL, "CI read").json() or {}).get("entries") or []]

    def _entries(self, form: str, q: str) -> List[Dict[str, Any]]:
        """Every entry of a CDM form matching qualification `q` (all fields of the class)."""
        out: List[Dict[str, Any]] = []
        while True:
            page = self._page(len(out), _PAGE, form, q)
            out.extend(page)
            if len(page) < _PAGE or len(out) >= kit.EXTRA_ROWS:
                return out

    def _by_ids(self, form: str, attr: str, ids: List[str]) -> List[Dict[str, Any]]:
        """Entries whose `attr` is one of `ids`, in OR-qualifications of _ID_BATCH ids."""
        out: List[Dict[str, Any]] = []
        for i in range(0, len(ids), _ID_BATCH):
            ors = " OR ".join(f"'{attr}' = \"{x}\"" for x in ids[i:i + _ID_BATCH])
            out.extend(self._entries(form, f"({ors}) AND ('MarkAsDeleted' = $NULL$ OR 'MarkAsDeleted' = \"No\")"))
        return out

    def test_connection(self) -> ConnectionTestResult:
        def run():
            try:
                self._page(0, 1)
                return {"form": self._form()}
            finally:
                self._logout()
        return probe(LABEL, run, f"Connected to BMC Helix CMDB: read access to '{self._form()}'.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        rows: List[Dict[str, Any]] = []
        try:
            while len(rows) < limit:
                page = self._page(len(rows), _PAGE)
                rows.extend(page)
                if len(page) < _PAGE:
                    break
            rows = rows[:limit]
            extra = self._related([str(v.get("InstanceId")) for v in rows if v.get("InstanceId")])
        finally:
            self._logout()
        return [_with_related(v, extra) for v in rows]

    def _relationships(self, ids: List[str]) -> List[Dict[str, Any]]:
        """BMC_BaseRelationship entries with one of these CIs as source or destination (each once)."""
        seen: Dict[str, Dict[str, Any]] = {}
        for attr in ("Source.InstanceId", "Destination.InstanceId"):
            for r in self._by_ids(_REL_FORM, attr, ids):
                seen[str(r.get("InstanceId") or len(seen))] = r
        return list(seen.values())

    def _related(self, ids: List[str]) -> Dict[str, Any]:
        """The CI's relationships (BMC_BaseRelationship, the CI as source or destination) and, through them,
        its installed products (BMC_HostedSystemComponents -> BMC_Product) and addresses (BMC_HostedAccessPoint
        -> BMC_IPEndpoint / BMC_LANEndpoint). Each report is optional: a refused one is noted, the CI still lands."""
        known = set(ids)
        rels = kit.extra_read(self, "relationships (BMC_BaseRelationship)", lambda: self._relationships(ids))
        by_ci: Dict[str, List[Dict[str, Any]]] = {}
        hosted: Dict[str, Dict[str, List[str]]] = {}   # destination class -> {destination id: [CI ids]}
        missed = 0
        for r in rels or []:
            src, dst = str(r.get("Source.InstanceId") or ""), str(r.get("Destination.InstanceId") or "")
            hit = False
            for me, other, role, cls in ((src, dst, "source", r.get("Destination.ClassId")),
                                         (dst, src, "destination", r.get("Source.ClassId"))):
                if me in known:
                    hit = True
                    by_ci.setdefault(me, []).append({"name": r.get("Name"), "relationship": r.get("ClassId"),
                                                     "role": role, "class": cls, "with_id": other})
            if not hit:
                missed += 1
            if src in known and str(r.get("Destination.ClassId") or "").upper() in _HOSTED:
                hosted.setdefault(str(r["Destination.ClassId"]).upper(), {}).setdefault(dst, []).append(src)
        kit.unmatched(self, "relationships", missed)
        found: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        for cls, (form, what) in _HOSTED.items():
            if rels is None:
                break
            dests = hosted.get(cls, {})
            got = kit.extra_read(self, what, lambda: self._by_ids(form, "InstanceId", list(dests))) if dests else None
            for e in got or []:
                for ci in dests.get(str(e.get("InstanceId")), []):
                    found.setdefault(cls, {}).setdefault(ci, []).append(e)
            if got is None and dests:
                found[cls] = None  # type: ignore[assignment]  # not read: the assets keep what they hold
        return {"relationships": by_ci if rels is not None else None, **found}


def _with_related(v: Dict[str, Any], extra: Dict[str, Any]) -> ConfigurationItem:
    iid = str(v.get("InstanceId") or "")
    rec = dict(v)
    if extra.get("relationships") is not None:
        rec["relationships"] = extra["relationships"].get(iid, [])
    products = (extra.get("BMC_PRODUCT") or {}).get(iid) if extra.get("BMC_PRODUCT") is not None else None
    ips = [e.get("Address") for e in ((extra.get("BMC_IPENDPOINT") or {}).get(iid) or []) if e.get("Address")]
    macs = [e.get("MACAddress") for e in ((extra.get("BMC_LANENDPOINT") or {}).get(iid) or []) if e.get("MACAddress")]
    if products is not None:
        rec["installed_products"] = len(products)
    if ips:
        rec["ip_addresses"] = ips
    if macs:
        rec["mac_addresses"] = macs
    ci = _to_ci(rec)
    ci.ip_address, ci.mac_address = ips[0] if ips else None, macs[0] if macs else None
    ci.software = kit.programs(products, lambda e: kit.program(e.get("Name"), e.get("VersionNumber"),
                                                               e.get("ManufacturerName"), "bmc_helix_cmdb"))
    return ci


def _to_ci(v: Dict[str, Any]) -> ConfigurationItem:
    g = lambda k: (str(v.get(k)).strip() or None) if v.get(k) not in (None, "") else None  # noqa: E731
    host, domain = g("HostName"), g("Domain")
    fqdn = f"{host}.{domain}" if host and domain and "." not in host else (host if host and "." in host else None)
    return ConfigurationItem(
        source_id=g("InstanceId") or g("ReconciliationIdentity") or g("Name") or "",
        name=g("Name") or host or g("SerialNumber") or "", ci_type=g("ClassId"),
        host_name=host, fqdn=fqdn, serial_number=g("SerialNumber"), manufacturer=g("ManufacturerName"),
        model=g("Model"), location=g("Site"), status=g("AssetLifecycleStatus"), raw=v,
        # OwnerName / OwnerContact / AssignedTo name a person: never put on the asset (owner rule). CDM has no
        # criticality / environment attribute on BMC_BaseElement.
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
