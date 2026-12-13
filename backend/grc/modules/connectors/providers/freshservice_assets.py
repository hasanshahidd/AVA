"""Freshservice asset (CMDB) adapter — configuration-item import.

Reads assets via `GET /api/v2/assets?include=type_fields&page=&per_page=100`
with HTTP Basic (`<api key>:X`) → `{"assets": [...]}`. Asset-type specific
attributes live in `type_fields`, whose keys carry the asset-type id as a
suffix (`hostname_21000123`, `serial_number_21000123`, ...), so they are read
by prefix. Vendor / product / location are numeric references and are not
guessed. Also read, each optional and noted when refused: software installations (GET
/api/v2/applications, then /applications/{id}/installations: installation_machine_id = the
device's display_id, version, installation_path, installation_date), relationships (GET
/api/v2/relationships + /relationship_types), contracts (GET /api/v2/contracts +
/contracts/{id}/associated-assets) and each asset's components (GET
/api/v2/assets/{display_id}/components: Processor, Memory, Network Adapter mac_address /
ip_addr, Hard Disk...). Rate-limited pages (429) are retried after Retry-After. Pull-only.

API reference: https://api.freshservice.com/#view_all_assets
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from . import _device_reports as rep
from ._saas_http import base_url, check, http, probe

LABEL = "Freshservice"
_PAGE = 100  # Freshservice per_page maximum
# The per-application installations read must finish in one sync (a device's list needs every application), so it
# gets a longer budget than the per-asset reads that go round over syncs.
_INSTALL_SECONDS = 3 * rep.ITEM_SECONDS
_SUFFIX = re.compile(r"_\d+$")
_PEOPLE = ("requester", "agent")   # relationship ends that are people: kind kept, id not
_CONTRACT_KEYS = ("id", "name", "contract_number", "contract_type_id", "status", "start_date", "end_date",
                  "auto_renew", "cost", "vendor_id", "software_id", "license_type", "billing_cycle", "workspace_id")


class FreshserviceAssetsAdapter(CmdbAdapter):
    provider = "freshservice_assets"

    def _get(self, path: str, params: Dict[str, Any], action: str) -> Dict[str, Any]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: API key is missing")
        url = f"{base_url(self.console_url, LABEL)}{path}"
        resp = kit.get_retry(lambda: http("GET", url, label=LABEL, verify=self.verify_ssl, auth=(key, "X"),
                                          params=params, headers={"Content-Type": "application/json"}))
        return check(resp, LABEL, action).json() or {}

    def _page(self, page: int, size: int, include: bool = True) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"page": page, "per_page": size}
        if include:
            params["include"] = "type_fields"
        return self._get("/api/v2/assets", params, "asset read").get("assets") or []

    def _list(self, path: str, *keys: str) -> List[Dict[str, Any]]:
        """Every page (per_page 100) of a Freshservice list; the rows sit under the first of `keys` present."""
        out: List[Dict[str, Any]] = []
        page = 1
        while len(out) < kit.EXTRA_ROWS:
            body = self._get(path, {"page": page, "per_page": _PAGE}, f"{path} read")
            rows = next((body[k] for k in keys if isinstance(body.get(k), list)), [])
            out.extend(r for r in rows if isinstance(r, dict))
            if len(rows) < _PAGE:
                break
            page += 1
        return out

    def test_connection(self) -> ConnectionTestResult:
        def run():
            self._page(1, 1, include=False)
            return {"endpoint": "/api/v2/assets"}
        return probe(LABEL, run, "Connected to Freshservice: read access to assets.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        assets: List[Dict[str, Any]] = []
        page = 1
        while len(assets) < limit:
            rows = self._page(page, _PAGE)
            assets.extend(rows)
            if not rows:  # stop on an empty page: the server may cap per_page below ours
                break
            page += 1
        assets = assets[:limit]
        known = {str(a.get("display_id")) for a in assets if a.get("display_id") is not None}
        sw = self._software(known)
        rels = self._relationships(known)
        contracts = self._contracts(known)
        # one call per asset: a share of the assets each sync (rep.Rotation), the rest on the following syncs
        rot = rep.rotation(self, "components per asset", known, key=str)
        comps = kit.extra_read(self, "components (assets/{display_id}/components)",
                               lambda: [(d, self._list(f"/api/v2/assets/{d}/components", "components")) for d in rot],
                               limit=10 ** 9)
        rep.finish(self, rot)
        comps_by = dict(comps) if comps is not None else {}
        cis = []
        for a in assets:
            ci = _to_ci(a, sw, rels, contracts, comps_by)
            ci.partial = str(a.get("display_id")) not in comps_by  # components wait for a later sync: kept
            cis.append(ci)
        return cis

    def _software(self, known: set) -> Optional[Dict[str, List[Dict[str, Any]]]]:
        """display_id -> [{app, installation}] from GET /api/v2/applications and, per application that is
        installed anywhere, GET /api/v2/applications/{id}/installations (installation_machine_id = the
        device's display id)."""
        def read():
            apps = [a for a in self._list("/api/v2/applications", "applications", "application")
                    if a.get("installation_count") != 0]
            rot = rep.Rotation({}, "installations", apps, key=lambda a: a.get("id"), seconds=_INSTALL_SECONDS)
            rows = [{"app": app, "installation": inst} for app in rot
                    for inst in self._list(f"/api/v2/applications/{app.get('id')}/installations", "installations")]
            if rot.done < len(apps):
                # shortcut: a cut-off read writes no software lists (the assets keep theirs) and starts over next
                # sync; merge per application in land_software if a tenant's applications outgrow _INSTALL_SECONDS
                raise RuntimeError(f"read {rot.done} of {len(apps)} applications within this sync's budget; "
                                   "installed-software lists kept until one sync reads every application")
            return rows
        got = kit.extra_read(self, "software installations (applications/{id}/installations)", read)
        if got is None:
            return None
        return kit.group(got, lambda r: r["installation"].get("installation_machine_id"), known, self,
                         "software installations")

    def _relationships(self, known: set) -> Optional[Dict[str, List[Dict[str, Any]]]]:
        """display_id -> relationships from GET /api/v2/relationships, named by GET /api/v2/relationship_types.
        A relationship to a requester / agent (a person) keeps only its kind, never who."""
        got = kit.extra_read(self, "relationships (relationships)",
                             lambda: self._list("/api/v2/relationships", "relationships"))
        if got is None:
            return None
        types = {str(t.get("id")): t for t in (kit.extra_read(self, "relationship types (relationship_types)",
                 lambda: self._list("/api/v2/relationship_types", "relationship_types")) or [])}
        out: Dict[str, List[Dict[str, Any]]] = {}
        missed = 0
        for r in got:
            t = types.get(str(r.get("relationship_type_id"))) or {}
            hit = False
            for side, other, word in (("primary", "secondary", "downstream_relation"),
                                      ("secondary", "primary", "upstream_relation")):
                if r.get(f"{side}_type") == "asset" and str(r.get(f"{side}_id")) in known:
                    hit = True
                    kind = r.get(f"{other}_type")
                    out.setdefault(str(r[f"{side}_id"]), []).append({k: v for k, v in {
                        "relation": t.get(word) or r.get("relationship_type_id"), "with_type": kind,
                        "with_id": None if kind in _PEOPLE else r.get(f"{other}_id")}.items() if v is not None})
            if not hit and "asset" in (r.get("primary_type"), r.get("secondary_type")):
                missed += 1
        kit.unmatched(self, "relationships", missed)
        return out

    def _contracts(self, known: set) -> Optional[Dict[str, List[Dict[str, Any]]]]:
        """display_id -> contracts, from GET /api/v2/contracts and GET /api/v2/contracts/{id}/associated-assets.
        Contract people (approver, requester, notify_to) and the licence key are not kept."""
        def read():
            rows = []
            for c in self._list("/api/v2/contracts", "contracts"):
                if not c.get("has_associated_assets"):
                    continue
                for a in self._list(f"/api/v2/contracts/{c.get('id')}/associated-assets", "associated_assets"):
                    rows.append({"display_id": a.get("display_id"), "contract": {k: c.get(k) for k in _CONTRACT_KEYS
                                                                                 if c.get(k) not in (None, "")}})
            return rows
        got = kit.extra_read(self, "contracts (contracts/{id}/associated-assets)", read)
        if got is None:
            return None
        return {k: [r["contract"] for r in v] for k, v in
                kit.group(got, lambda r: r.get("display_id"), known, self, "contracts").items()}


def _to_ci(a: Dict[str, Any], sw=None, rels=None, contracts=None, comps=None) -> ConfigurationItem:
    tf = {_SUFFIX.sub("", k): v for k, v in (a.get("type_fields") or {}).items()}
    g = lambda k: (str(tf.get(k)).strip() or None) if tf.get(k) not in (None, "") else None  # noqa: E731
    name = (a.get("name") or "").strip() or g("hostname") or g("serial_number") or ""
    os_name = " ".join(x for x in (g("os"), g("os_version")) if x) or None
    host = g("hostname")
    did = str(a.get("display_id"))
    # Whole record (list + include=type_fields returns every attribute), type_fields keyed without the
    # asset-type suffix so registered paths read the same for every type: https://api.freshservice.com/#view_all_assets
    raw: Dict[str, Any] = {**a, "type_fields": tf}
    installs = (sw or {}).get(did) if sw is not None else None
    if installs is not None:
        raw["software_installations"] = len(installs)
    if rels is not None:
        raw["relationships"] = rels.get(did, [])
    if contracts is not None and contracts.get(did):
        raw["contracts"] = contracts[did]
        ends = sorted(str(c["end_date"]) for c in contracts[did] if c.get("end_date"))
        if ends:
            raw["contract_latest_end"] = ends[-1]
    nic: Dict[str, Any] = {}
    if comps is not None and comps.get(did):
        raw["components"] = {str(c.get("component_type")): c.get("component_data") for c in comps[did]}
        nic = next((d for c in comps[did] if str(c.get("component_type")).lower() == "network adapter"
                    for d in c.get("component_data") or [] if isinstance(d, dict)), {})
    software = kit.programs(installs, lambda r: kit.program(
        r["app"].get("name"), r["installation"].get("version"), None, "freshservice_assets"))
    return ConfigurationItem(
        source_id=str(a.get("display_id") or a.get("id") or name), name=name,
        host_name=host, fqdn=f"{host}.{g('domain')}" if host and g("domain") and "." not in host else None,
        ip_address=g("computer_ip_address") or g("ip_address") or (nic.get("ip_addr") or None),
        mac_address=g("mac_address") or (nic.get("mac_address") or None),
        serial_number=g("serial_number"), os_name=os_name, status=g("asset_state"), raw=raw,
        criticality=(str(a.get("impact")).strip() or None) if a.get("impact") else None,  # low / medium / high
        software=software,
    )


META = ProviderMeta(
    provider="freshservice_assets",
    label="Freshservice CMDB",
    category="cmdb",
    description="Import assets from the Freshservice CMDB with hostname, IP, MAC, serial and OS into your asset inventory.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Freshservice URL", kind="url",
                      placeholder="https://yourcompany.freshservice.com", is_credential=False),
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="API key of an agent with permission to view assets."),
    ],
    adapter_cls=FreshserviceAssetsAdapter,
    docs_url="https://api.freshservice.com/#view_all_assets",
)
