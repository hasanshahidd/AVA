"""Freshservice asset (CMDB) adapter — configuration-item import.

Reads assets via `GET /api/v2/assets?include=type_fields&page=&per_page=100`
with HTTP Basic (`<api key>:X`) → `{"assets": [...]}`. Asset-type specific
attributes live in `type_fields`, whose keys carry the asset-type id as a
suffix (`hostname_21000123`, `serial_number_21000123`, ...), so they are read
by prefix. Vendor / product / location are numeric references and are not
guessed. Also read, each optional and noted when refused: contracts (GET /api/v2/contracts +
/contracts/{id}/associated-assets; only the latest end date is kept) and each asset's components
(GET /api/v2/assets/{display_id}/components), only for the Network Adapter mac_address / ip_addr
that match an asset when type_fields lack them. Installed software and relationships are not read:
connectors bring risk fields only, CAIVA's own scans give software. Rate-limited pages (429) are
retried after Retry-After. Pull-only.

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
_SUFFIX = re.compile(r"_\d+$")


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
            ci = _to_ci(a, contracts, comps_by)
            # components wait for a later sync: the asset keeps what it holds
            ci.partial = str(a.get("display_id")) not in comps_by
            cis.append(ci)
        return cis

    def _contracts(self, known: set) -> Optional[Dict[str, List[Any]]]:
        """display_id -> contract end dates, from GET /api/v2/contracts and GET /api/v2/contracts/{id}/associated-assets."""
        def read():
            rows = []
            for c in self._list("/api/v2/contracts", "contracts"):
                if not c.get("has_associated_assets"):
                    continue
                for a in self._list(f"/api/v2/contracts/{c.get('id')}/associated-assets", "associated_assets"):
                    rows.append({"display_id": a.get("display_id"), "end_date": c.get("end_date")})
            return rows
        got = kit.extra_read(self, "contracts (contracts/{id}/associated-assets)", read)
        if got is None:
            return None
        return {k: [r["end_date"] for r in v] for k, v in
                kit.group(got, lambda r: r.get("display_id"), known, self, "contracts").items()}


def _to_ci(a: Dict[str, Any], contracts=None, comps=None) -> ConfigurationItem:
    tf = {_SUFFIX.sub("", k): v for k, v in (a.get("type_fields") or {}).items()}
    g = lambda k: (str(tf.get(k)).strip() or None) if tf.get(k) not in (None, "") else None  # noqa: E731
    name = (a.get("name") or "").strip() or g("hostname") or g("serial_number") or ""
    os_name = " ".join(x for x in (g("os"), g("os_version")) if x) or None
    host = g("hostname")
    did = str(a.get("display_id"))
    # Whole record (list + include=type_fields returns every attribute), type_fields keyed without the
    # asset-type suffix so registered paths read the same for every type: https://api.freshservice.com/#view_all_assets
    raw: Dict[str, Any] = {**a, "type_fields": tf}
    if contracts is not None and contracts.get(did):
        ends = sorted(str(e) for e in contracts[did] if e)
        if ends:
            raw["contract_latest_end"] = ends[-1]
    nic: Dict[str, Any] = {}
    if comps is not None and comps.get(did):
        nic = next((d for c in comps[did] if str(c.get("component_type")).lower() == "network adapter"
                    for d in c.get("component_data") or [] if isinstance(d, dict)), {})
    return ConfigurationItem(
        source_id=str(a.get("display_id") or a.get("id") or name), name=name,
        host_name=host, fqdn=f"{host}.{g('domain')}" if host and g("domain") and "." not in host else None,
        ip_address=g("computer_ip_address") or g("ip_address") or (nic.get("ip_addr") or None),
        mac_address=g("mac_address") or (nic.get("mac_address") or None),
        serial_number=g("serial_number"), os_name=os_name, status=g("asset_state"), raw=raw,
        criticality=(str(a.get("impact")).strip() or None) if a.get("impact") else None,  # low / medium / high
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
