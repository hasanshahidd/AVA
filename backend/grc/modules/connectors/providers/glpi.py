"""GLPI adapter — configuration-item import (GLPI REST API, apirest.php).

  * `GET <base>/initSession` with `Authorization: user_token <token>` (+ optional
    `App-Token`) → `{"session_token": ...}`.
  * `GET <base>/Computer?expand_dropdowns=true&with_networkports=true&range=<start>-<end>`
    with the `Session-Token` header → a JSON list of full Computer records (200 full /
    206 partial); the total is in the `Content-Range: <start>-<end>/<total>` header.
  * `GET <base>/killSession` releases the session (best-effort).

Dropdown ids (manufacturer, model, location, state, type) come back as names
thanks to `expand_dropdowns`. IP/MAC live on the network ports (`_networkports`:
mac + NetworkName.IPAddress[].name) and fill the CI's address. getAllItems takes no
with_softwares / with_infocoms (those are Get-an-item only), so the computers' link
tables are read in bulk and joined: Infocom (financial + warranty), Item_OperatingSystem
(+ the OperatingSystem* dropdowns that name it), Item_SoftwareVersion (+ SoftwareVersion,
Software), Contract_Item (+ Contract). Each is optional and noted when refused. Pull-only.

API reference: https://github.com/glpi-project/glpi/blob/main/apirest.md
"""
from __future__ import annotations

import logging
from calendar import monthrange
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from ._saas_http import base_url, check, http, probe

logger = logging.getLogger(__name__)

LABEL = "GLPI"
_PAGE = 100
# Item_OperatingSystem foreign keys -> the dropdown table that names them (glpi_items_operatingsystems)
_OS_FIELDS = {"operatingsystems_id": "OperatingSystem", "operatingsystemversions_id": "OperatingSystemVersion",
              "operatingsystemservicepacks_id": "OperatingSystemServicePack",
              "operatingsystemarchitectures_id": "OperatingSystemArchitecture",
              "operatingsystemkernelversions_id": "OperatingSystemKernelVersion",
              "operatingsystemeditions_id": "OperatingSystemEdition"}
_OS_TABLES = tuple(_OS_FIELDS.values())


class GlpiAdapter(CmdbAdapter):
    provider = "glpi"

    def _headers(self, session: Optional[str] = None) -> Dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.credentials.get("app_token"):
            h["App-Token"] = self.credentials["app_token"]
        if session:
            h["Session-Token"] = session
        return h

    def _get(self, path: str, session: Optional[str] = None, **kw):
        return http("GET", f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, headers={**self._headers(session), **kw.pop("headers", {})}, **kw)

    def _open(self) -> str:
        token = self.credentials.get("user_token")
        if not token:
            raise RuntimeError(f"{LABEL}: user API token is missing")
        resp = check(self._get("/initSession", headers={"Authorization": f"user_token {token}"}), LABEL, "login")
        session = (resp.json() or {}).get("session_token")
        if not session:
            raise RuntimeError(f"{LABEL}: initSession returned no session_token")
        return session

    def _close(self, session: str) -> None:
        try:
            self._get("/killSession", session)
        except Exception:  # noqa: BLE001 — best-effort release
            logger.debug("GLPI killSession failed", exc_info=True)

    def _page(self, session: str, start: int, size: int, itemtype: str = "Computer", expand: bool = True):
        # with_networkports: the computer's network ports (MAC / IP) ride along in `_networkports`.
        params = {"expand_dropdowns": "true" if expand else "false", "range": f"{start}-{start + size - 1}"}
        if itemtype == "Computer":
            params["with_networkports"] = "true"
        resp = check(self._get(f"/{itemtype}", session, params=params), LABEL, f"{itemtype} read", ok=(200, 206))
        total = None
        crange = resp.headers.get("Content-Range") or ""
        if "/" in crange:
            try:
                total = int(crange.rsplit("/", 1)[1])
            except ValueError:
                pass
        return resp.json() or [], total

    def _all(self, session: str, itemtype: str, limit: int, expand: bool) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        while len(out) < limit:
            rows, total = self._page(session, len(out), _PAGE, itemtype, expand)
            out.extend(r for r in rows if isinstance(r, dict))
            # Never ask past the total: GLPI rejects it with ERROR_RANGE_EXCEED_TOTAL.
            if not rows or (total is not None and len(out) >= total) or (total is None and len(rows) < _PAGE):
                break
        return out[:limit]

    def test_connection(self) -> ConnectionTestResult:
        def run():
            session = self._open()
            try:
                return {"total_records": self._page(session, 0, 1)[1]}
            finally:
                self._close(session)
        return probe(LABEL, run, "Connected to GLPI: read access to computers.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        session = self._open()
        try:
            computers = self._all(session, "Computer", limit, True)
            extra = self._extras(session, {str(c.get("id")) for c in computers if c.get("id") is not None})
        finally:
            self._close(session)
        return [_with_extras(c, extra) for c in computers]

    def _extras(self, session: str, known: set) -> Dict[str, Any]:
        """The computers' link tables, read in bulk (getAllItems) and joined here. Link rows are read WITHOUT
        expand_dropdowns: GLPI's API would turn items_id into the item's name (API::parseDropdowns), so the
        dropdown names come from their own tables. Rows of another itemtype are skipped; rows naming a computer
        outside this import are counted as unmatched."""
        def links(itemtype, what):
            rows = kit.extra_read(self, what, lambda: self._all(session, itemtype, kit.EXTRA_ROWS, False))
            if rows is None:
                return None
            return kit.group([r for r in rows if r.get("itemtype") == "Computer"], lambda r: r.get("items_id"),
                             known, self, what.split(" (")[0])

        def names(itemtype, expand=False):
            rows = kit.extra_read(self, f"{itemtype} names", lambda: self._all(session, itemtype, kit.EXTRA_ROWS, expand))
            return {str(r.get("id")): r for r in rows or []}

        out: Dict[str, Any] = {"infocom": links("Infocom", "financial and warranty (Infocom)"),
                               "os": links("Item_OperatingSystem", "operating system (Item_OperatingSystem)"),
                               "software": links("Item_SoftwareVersion", "software installs (Item_SoftwareVersion)"),
                               "contracts": links("Contract_Item", "contracts (Contract_Item)")}
        if out["os"]:
            out["os_names"] = {t: names(t) for t in _OS_TABLES}
        if out["software"]:
            out["versions"], out["softwares"] = names("SoftwareVersion"), names("Software", expand=True)
        if out["contracts"]:
            out["contract_rows"] = names("Contract", expand=True)
        return out


def _name(table: Dict[str, Dict[str, Any]], key: Any) -> Optional[str]:
    row = table.get(str(key)) if key not in (None, "", 0, "0") else None
    return (str(row.get("name")).strip() or None) if row and row.get("name") else None


def _warranty_end(info: Dict[str, Any]) -> Optional[str]:
    """GLPI's own warranty expiry (Infocom::getWarrantyExpir): warranty start + duration in months, minus a day.
    A duration of -1 is GLPI's "lifelong"."""
    start, months = info.get("warranty_date"), info.get("warranty_duration")
    try:
        d, n = date.fromisoformat(str(start)[:10]), int(months or 0)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    y, m = divmod(d.month - 1 + n, 12)
    end = date(d.year + y, m + 1, min(d.day, monthrange(d.year + y, m + 1)[1]))
    return (end - timedelta(days=1)).isoformat()


def _contract_end(c: Dict[str, Any]) -> Optional[str]:
    """Contract end: begin_date + duration months (GLPI Contract), when both are set."""
    return _warranty_end({"warranty_date": c.get("begin_date"), "warranty_duration": c.get("duration")})


def _with_extras(c: Dict[str, Any], x: Dict[str, Any]) -> ConfigurationItem:
    cid = str(c.get("id"))
    rec = dict(c)
    os_name = None
    if x.get("infocom") is not None and x["infocom"].get(cid):
        info = {k: v for k, v in x["infocom"][cid][0].items() if k not in ("id", "items_id", "itemtype")}
        rec["infocom"] = {**info, **({"warranty_end": _warranty_end(info)} if _warranty_end(info) else {})}
    if x.get("os") is not None and x["os"].get(cid):
        o, t = x["os"][cid][0], x.get("os_names") or {}
        rec["operating_system"] = {k: (_name(t[tab], o.get(k)) if tab in t else None) or o.get(k)
                                   for k, tab in _OS_FIELDS.items() if o.get(k) not in (None, "", 0)}
        # owner = the OS's registered owner (a person) and license_number / licenseid = the product key: not kept
        rec["operating_system"].update({k: o[k] for k in ("company", "hostid", "install_date", "is_dynamic")
                                        if o.get(k) not in (None, "")})
        os_name = " ".join(str(rec["operating_system"][k]) for k in ("operatingsystems_id", "operatingsystemversions_id")
                           if rec["operating_system"].get(k)) or None
    software = None
    if x.get("software") is not None:
        vers, sws = x.get("versions") or {}, x.get("softwares") or {}
        rows = [r for r in x["software"].get(cid, []) if not r.get("is_deleted")]
        software = []
        for r in rows:
            v = vers.get(str(r.get("softwareversions_id"))) or {}
            sw = sws.get(str(v.get("softwares_id"))) or {}
            software.append(kit.program(sw.get("name"), v.get("name"), sw.get("manufacturers_id") or None, "glpi"))
        software = [p for p in software if p] if rows else None
        if software is not None:
            rec["software_installs"] = len(software)
    if x.get("contracts") is not None and x["contracts"].get(cid):
        cons = x.get("contract_rows") or {}
        rec["contracts"] = [{k: v for k, v in {
            "name": (cons.get(str(r.get("contracts_id"))) or {}).get("name"),
            "number": (cons.get(str(r.get("contracts_id"))) or {}).get("num"),
            "type": (cons.get(str(r.get("contracts_id"))) or {}).get("contracttypes_id"),
            "begin": (cons.get(str(r.get("contracts_id"))) or {}).get("begin_date"),
            "end": _contract_end(cons.get(str(r.get("contracts_id"))) or {})}.items() if v not in (None, "", 0)}
            for r in x["contracts"][cid]]
    ci = _to_ci(rec)
    ci.os_name, ci.software = os_name, software
    ports = _ports(c.get("_networkports"))
    ci.mac_address = next((p["mac"] for p in ports if p.get("mac")), None)
    ci.ip_address = next((ip for p in ports for ip in p.get("ips", [])), None)
    return ci


def _ports(np: Any) -> List[Dict[str, Any]]:
    """{mac, ips} per network port of `_networkports` (API::getNetworkPorts: {type: [{mac, NetworkName:
    {IPAddress: [{name}]}}]}); loopback / link-local addresses skipped."""
    out = []
    for ports in (np or {}).values() if isinstance(np, dict) else ():
        for p in ports if isinstance(ports, list) else ():
            if not isinstance(p, dict):
                continue
            ips = [str(a.get("name")) for a in ((p.get("NetworkName") or {}).get("IPAddress") or [])
                   if isinstance(a, dict) and a.get("name") and not str(a["name"]).startswith(("127.", "::1", "fe80"))]
            mac = str(p.get("mac") or "").strip()
            out.append({"mac": mac if mac and mac != "00:00:00:00:00:00" else None, "ips": ips})
    return out


def _to_ci(r: Dict[str, Any]) -> ConfigurationItem:
    g = lambda k: (str(r.get(k)).strip() or None) if r.get(k) not in (None, "", 0) else None  # noqa: E731
    name = g("name") or g("serial") or ""
    return ConfigurationItem(
        source_id=str(r.get("id") or name), name=name, ci_type=g("computertypes_id"),
        host_name=g("name"), fqdn=name if "." in name else None, serial_number=g("serial"),
        manufacturer=g("manufacturers_id"), model=g("computermodels_id"),
        location=g("locations_id"), status=g("states_id"), raw=r,
        # users_id / users_id_tech / contact name a person (owner rule: never on the asset); the group in
        # charge of the hardware is kept.
        owner=g("groups_id_tech"),
    )


META = ProviderMeta(
    provider="glpi",
    label="GLPI",
    category="cmdb",
    description="Import computers from GLPI (REST API) with serial, manufacturer, model, location and state into your asset inventory.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="API URL", kind="url",
                      placeholder="https://glpi.example.com/apirest.php", is_credential=False,
                      help_text="Full GLPI REST endpoint, ending in /apirest.php."),
        ProviderField(key="user_token", label="User API token", kind="password", required=True,
                      help_text="Remote access key from the service user's GLPI preferences."),
        ProviderField(key="app_token", label="App token", kind="password", required=False,
                      help_text="API client app token, if your GLPI API client requires one."),
    ],
    adapter_cls=GlpiAdapter,
    docs_url="https://github.com/glpi-project/glpi/blob/main/apirest.md",
)
