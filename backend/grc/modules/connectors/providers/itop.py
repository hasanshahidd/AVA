"""iTop (Combodo) adapter — configuration-item import (iTop REST/JSON API).

Every call is `POST <base>/webservices/rest.php?version=1.3` with form fields
`auth_user`, `auth_pwd` and `json_data` (the operation). iTop answers HTTP 200 with
`{"code": 0, ...}` on success; a non-zero `code` is the error (1 = unauthorized).

  * test: `{"operation": "list_operations"}`
  * CIs:  `{"operation": "core/get", "class": "Server", "key": "<OQL>",
            "output_fields": "*+", "limit": N, "page": P}` → `{"objects": {"Server::12":
            {"class", "key", "fields": {...}}}}`; `limit` / `page` page the result (iTop 3.0+).

Field mapping (iTop standard datamodel): status (production / implementation / stock /
obsolete), owner = org_name (FunctionalCI "Owner organization"), criticality =
business_criticity (high / medium / low), managementip, serialnumber, brand_name,
model_name, location_name, osfamily_name + osversion_name. iTop has no environment
attribute, so environment stays empty. "*+" also returns the CI's link sets:
physicalinterface_list (IPInterface ipaddress / macaddress -> the CI's address),
softwares_list (SoftwareInstance software_id / software_name / software_end_of_support /
path / status; the version and vendor come from one `SELECT Software` read) and
applicationsolution_list. contacts_list names people: dropped from the kept record
(owner rule). Pull-only.

API reference: https://www.itophub.io/wiki/page?id=latest:advancedtopics:rest_json
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from ._saas_http import base_url, check, http, probe


LABEL = "iTop"
_VERSION = "1.3"
_PAGE = 200
_DEFAULT_CLASS = "Server"
# "*+" = every attribute of each object found, subclass attributes included (iTop 2.0.3+). No attribute
# names are listed, so a trimmed data model never rejects the read.
_ALL_FIELDS = "*+"


class ItopAdapter(CmdbAdapter):
    provider = "itop"

    def _op(self, payload: Dict[str, Any], action: str) -> Dict[str, Any]:
        user, pwd = self.credentials.get("username"), self.credentials.get("password")
        if not (user and pwd):
            raise RuntimeError(f"{LABEL}: credentials missing username/password")
        resp = http("POST", f"{base_url(self.console_url, LABEL)}/webservices/rest.php", label=LABEL,
                    verify=self.verify_ssl, params={"version": _VERSION},
                    data={"auth_user": user, "auth_pwd": pwd, "json_data": json.dumps(payload)})
        body = check(resp, LABEL, action).json() or {}
        code = body.get("code")
        if code == 1:
            raise RuntimeError(f"{LABEL}: authentication rejected — check the credentials and the REST profile")
        if code != 0:
            raise RuntimeError(f"{LABEL} {action} failed (code {code}): {str(body.get('message'))[:200]}")
        return body

    def _class(self) -> str:
        return (self.config.get("ci_class") or _DEFAULT_CLASS).strip()

    def _oql(self) -> str:
        return (self.config.get("ci_oql") or "").strip() or f"SELECT {self._class()} WHERE status != 'obsolete'"

    def test_connection(self) -> ConnectionTestResult:
        def run():
            ops = self._op({"operation": "list_operations"}, "test").get("operations") or []
            return {"operations": len(ops)}
        return probe(LABEL, run, "Connected to iTop: REST/JSON API reachable and credentials accepted.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        objs = self._objects(self._class(), self._oql(), _ALL_FIELDS, limit)
        used = {str(i.get("software_id")) for o in objs for i in (o.get("fields") or {}).get("softwares_list") or []
                if isinstance(i, dict) and i.get("software_id")}
        catalogue = None
        if used:  # the version / vendor live on Software, not on the SoftwareInstance link
            got = kit.extra_read(self, "software catalogue (Software)",
                                 lambda: self._objects("Software", "SELECT Software", "name,vendor,version,type,end_of_support",
                                                      kit.EXTRA_ROWS, "Software read"))
            catalogue = {str(o.get("key")): o.get("fields") or {} for o in got or []} if got is not None else None
        return [_to_ci(o, catalogue) for o in objs]

    def _objects(self, cls: str, oql: str, fields: str, limit: int, action: str = "CI read") -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        page = 1
        while len(out) < limit:
            objs = list((self._op({"operation": "core/get", "class": cls, "key": oql,
                                   "output_fields": fields, "limit": _PAGE, "page": page},
                                  action).get("objects") or {}).values())
            out.extend(o for o in objs if isinstance(o, dict))
            # Short page = last; more than asked = a pre-3.0 iTop that ignores limit/page (all in one).
            if len(objs) != _PAGE:
                break
            page += 1
        return out[:limit]


def _to_ci(obj: Dict[str, Any], catalogue: Optional[Dict[str, Dict[str, Any]]] = None) -> ConfigurationItem:
    f = obj.get("fields") or {}
    g = lambda k: (str(f.get(k)).strip() or None) if f.get(k) not in (None, "") else None  # noqa: E731
    name = g("name") or g("serialnumber") or ""
    os_name = " ".join(x for x in (g("osfamily_name"), g("osversion_name")) if x) or None
    nics = [i for i in f.get("physicalinterface_list") or [] if isinstance(i, dict)]
    installs = [i for i in f.get("softwares_list") or [] if isinstance(i, dict)]
    software = None
    if installs and catalogue is not None:
        software = kit.programs(installs, lambda i: kit.program(
            (catalogue.get(str(i.get("software_id"))) or {}).get("name") or i.get("software_name"),
            (catalogue.get(str(i.get("software_id"))) or {}).get("version"),
            (catalogue.get(str(i.get("software_id"))) or {}).get("vendor"), "itop"))
    # contacts_list (lnkContactToFunctionalCI contact_name) names people: not kept (owner rule)
    raw = {**obj, "fields": {k: v for k, v in f.items() if k != "contacts_list"}}
    if installs:  # software end of support per installed product (SoftwareInstance.software_end_of_support)
        eos = sorted(str(i["software_end_of_support"]) for i in installs if i.get("software_end_of_support"))
        raw = {**raw, "software_installs": len(installs), **({"software_eos_first": eos[0]} if eos else {})}
    return ConfigurationItem(
        source_id=f"{obj.get('class')}::{obj.get('key')}", name=name, ci_type=g("finalclass") or obj.get("class"),
        host_name=name or None, fqdn=name if "." in name else None,
        ip_address=g("managementip") or next((str(i["ipaddress"]) for i in nics if i.get("ipaddress")), None),
        mac_address=next((str(i["macaddress"]) for i in nics if i.get("macaddress")), None),
        serial_number=g("serialnumber"), manufacturer=g("brand_name"), model=g("model_name"),
        os_name=os_name, location=g("location_name"), status=g("status"), raw=raw,
        owner=g("org_name") or g("organization_name"), criticality=g("business_criticity"), software=software,
    )


META = ProviderMeta(
    provider="itop",
    label="iTop",
    category="cmdb",
    description="Import configuration items from Combodo iTop (REST/JSON API) with status, owner organisation, business criticality, serial, model and management IP.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="iTop URL", kind="url", is_credential=False,
                      placeholder="https://itop.example.com",
                      help_text="Base URL of your iTop (the folder holding /webservices/rest.php)."),
        ProviderField(key="username", label="REST user", kind="text", required=True,
                      help_text="iTop account with the 'REST Services User' profile and read rights on the CI class."),
        ProviderField(key="password", label="Password", kind="password", required=True),
        ProviderField(key="ci_class", label="CI class", kind="text", required=False, is_credential=False,
                      placeholder=_DEFAULT_CLASS,
                      help_text="iTop class to import, e.g. Server, PC, VirtualMachine, NetworkDevice. Default: Server."),
        ProviderField(key="ci_oql", label="OQL filter", kind="text", required=False, is_credential=False,
                      placeholder="SELECT Server WHERE status != 'obsolete'",
                      help_text="OQL query selecting which CIs to import. Default: every non-obsolete CI of the class."),
    ],
    adapter_cls=ItopAdapter,
    docs_url="https://www.itophub.io/wiki/page?id=latest:advancedtopics:rest_json",
)
