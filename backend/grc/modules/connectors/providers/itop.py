"""iTop (Combodo) adapter — configuration-item import (iTop REST/JSON API).

Every call is `POST <base>/webservices/rest.php?version=1.3` with form fields
`auth_user`, `auth_pwd` and `json_data` (the operation). iTop answers HTTP 200 with
`{"code": 0, ...}` on success; a non-zero `code` is the error (1 = unauthorized).

  * test: `{"operation": "list_operations"}`
  * CIs:  `{"operation": "core/get", "class": "Server", "key": "<OQL>",
            "output_fields": "...", "limit": N, "page": P}` → `{"objects": {"Server::12":
            {"class", "key", "fields": {...}}}}`; `limit` / `page` page the result (iTop 3.0+).

Field mapping (iTop standard datamodel): status (production / implementation / stock /
obsolete), owner = org_name (FunctionalCI "Owner organization"), criticality =
business_criticity (high / medium / low), managementip, serialnumber, brand_name,
model_name, location_name, osfamily_name + osversion_name. iTop has no environment
attribute, so environment stays empty. Pull-only.

API reference: https://www.itophub.io/wiki/page?id=latest:advancedtopics:rest_json
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, probe

logger = logging.getLogger(__name__)

LABEL = "iTop"
_VERSION = "1.3"
_PAGE = 200
_DEFAULT_CLASS = "Server"
_BASE_FIELDS = ("name,status,org_name,business_criticity,serialnumber,brand_name,model_name,location_name,"
                "osfamily_name,osversion_name,managementip,finalclass")
# + kept on the asset (asset_fields.py): standard PhysicalDevice / Server attributes. A trimmed data model
# that lacks one rejects the whole read, so fetch_cis falls back to the base list.
_SERVER_FIELDS = _BASE_FIELDS + ",asset_number,purchase_date,end_of_warranty,move2production,cpu,ram"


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
        # `since` ignored: a full read is cheap at this cap and the upsert is idempotent.
        cls = self._class()
        if cls != _DEFAULT_CLASS:
            return self._read(cls, "*", limit)  # other classes: their own attribute set
        try:
            return self._read(cls, _SERVER_FIELDS, limit)
        except RuntimeError as exc:
            if "attribute" not in str(exc).lower():
                raise
            logger.warning("iTop: extra Server attributes unavailable, reading the base set: %s", exc)
            return self._read(cls, _BASE_FIELDS, limit)

    def _read(self, cls: str, fields: str, limit: int) -> List[ConfigurationItem]:
        cis: List[ConfigurationItem] = []
        page = 1
        while len(cis) < limit:
            objs = list((self._op({"operation": "core/get", "class": cls, "key": self._oql(),
                                   "output_fields": fields, "limit": _PAGE, "page": page},
                                  "CI read").get("objects") or {}).values())
            cis.extend(_to_ci(o) for o in objs if isinstance(o, dict))
            # Short page = last; more than asked = a pre-3.0 iTop that ignores limit/page (all in one).
            if len(objs) != _PAGE:
                break
            page += 1
        return cis[:limit]


def _to_ci(obj: Dict[str, Any]) -> ConfigurationItem:
    f = obj.get("fields") or {}
    g = lambda k: (str(f.get(k)).strip() or None) if f.get(k) not in (None, "") else None  # noqa: E731
    name = g("name") or g("serialnumber") or ""
    os_name = " ".join(x for x in (g("osfamily_name"), g("osversion_name")) if x) or None
    return ConfigurationItem(
        source_id=f"{obj.get('class')}::{obj.get('key')}", name=name, ci_type=g("finalclass") or obj.get("class"),
        host_name=name or None, fqdn=name if "." in name else None, ip_address=g("managementip"),
        serial_number=g("serialnumber"), manufacturer=g("brand_name"), model=g("model_name"),
        os_name=os_name, location=g("location_name"), status=g("status"), raw=obj,
        owner=g("org_name"), criticality=g("business_criticity"),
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
