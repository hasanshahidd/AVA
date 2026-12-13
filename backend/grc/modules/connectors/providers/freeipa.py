"""FreeIPA / Red Hat Identity Management (IdM) adapter — on-prem directory user import.

Lists the IPA domain's users so the connector sync (sync_runner._sync_directory)
can upsert them into this tenant's User Management, like the LDAP import.

Auth: session login. POST {server}/ipa/session/login_password (form user=, password=,
with a Referer of {server}/ipa) answers 200 and sets the `ipa_session` cookie; a bad
password is a 401 with an X-IPA-Rejection-Reason header. Sessions expire (default
20 minutes of inactivity), so a 401 on a call triggers one fresh login.

JSON-RPC: POST {server}/ipa/session/json {"method", "params": [args, options], "id"}.
Users are listed the way the IPA web UI lists them: `user_find` with pkey_only
(every uid in one cheap call), then `batch` of `user_show` (all=True) in chunks of
100. A `user_find` reply flagged `truncated` means the server's search size limit
cut the list; that is logged so an admin can raise it.

Hosts (fetch_devices): `host_find` with all=True, the IPA host registry (fqdn, OS, platform, location,
MAC addresses, Kerberos delegation flags, certificate, group / rule membership). host_find does not
compute enrolment (has_keytab / has_password: host_show does), so those two are read by a `batch` of
`host_show` in chunks of 100; a failed batch leaves them unmeasured. The sync runner writes each host
onto its asset after the user import.

Docs: https://freeipa.readthedocs.io/en/latest/api/basic_usage.html
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, DirectoryAdapter, DirectoryUser, EndpointDevice
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, TEST_TIMEOUT, ok, probe, require_http_url

logger = logging.getLogger(__name__)

VENDOR = "FreeIPA"
_BATCH = 100
_MAX_USERS = 20000


def _first(entry: Dict[str, Any], attr: str) -> Optional[str]:
    """IPA returns every LDAP attribute as a list; take the first value."""
    v = entry.get(attr)
    if isinstance(v, list):
        v = v[0] if v else None
    return str(v) if v not in (None, "") else None


def _locked(entry: Dict[str, Any]) -> bool:
    v = entry.get("nsaccountlock")
    if isinstance(v, list):
        v = v[0] if v else False
    return v is True or str(v).upper() == "TRUE"


class FreeIpaDirectoryAdapter(DirectoryAdapter):
    provider = "freeipa_directory"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cookie: Optional[str] = None

    def _base(self) -> str:
        return require_http_url(self.console_url, "FreeIPA server URL")

    def _login(self) -> str:
        user, password = self.credentials.get("username"), self.credentials.get("password")
        if not (user and password):
            raise RuntimeError("FreeIPA username / password missing")
        base = self._base()
        resp = requests.post(f"{base}/ipa/session/login_password", data={"user": user, "password": password},
                             headers={"Referer": f"{base}/ipa", "Accept": "text/plain"},
                             verify=self.verify_ssl, timeout=TEST_TIMEOUT, allow_redirects=False)
        if resp.status_code == 401:
            reason = (resp.headers.get("X-IPA-Rejection-Reason") or "").strip()[:60]
            raise RuntimeError(f"{VENDOR} rejected the credentials (401{': ' + reason if reason else ''}) during login.")
        ok(VENDOR, resp, "login")
        cookie = resp.cookies.get("ipa_session")
        if not cookie:
            raise RuntimeError(f"{VENDOR} login returned no ipa_session cookie")
        return cookie

    def _rpc(self, method: str, args: List[Any], options: Dict[str, Any]) -> Dict[str, Any]:
        base = self._base()
        for retry in (False, True):  # one fresh login when the session has expired
            if retry or not self._cookie:
                self._cookie = self._login()
            resp = requests.post(f"{base}/ipa/session/json",
                                 json={"method": method, "params": [args, options], "id": 0},
                                 headers={"Referer": f"{base}/ipa", "Accept": "application/json",
                                          "Cookie": f"ipa_session={self._cookie}"},
                                 verify=self.verify_ssl, timeout=FETCH_TIMEOUT, allow_redirects=False)
            if resp.status_code != 401:
                break
        body = ok(VENDOR, resp, method).json() or {}
        err = body.get("error")
        if err:
            name = err.get("name") if isinstance(err, dict) else None
            msg = err.get("message") if isinstance(err, dict) else err
            raise RuntimeError(f"{VENDOR} {method} failed ({name or 'error'}): {str(msg)[:200]}")
        return body.get("result") or {}

    def test_connection(self) -> ConnectionTestResult:
        def check():
            res = self._rpc("user_find", [], {"pkey_only": True, "sizelimit": 1})
            return {"users_visible": bool(res.get("count"))}
        return probe(VENDOR, check)

    def fetch_users(self, *, limit: int = _MAX_USERS) -> List[DirectoryUser]:
        found = self._rpc("user_find", [], {"pkey_only": True, "sizelimit": 0})
        if found.get("truncated"):
            self.truncated = True
            logger.warning("FreeIPA user_find was truncated by the server search size limit "
                           "(ipasearchrecordslimit); only the first %s users are imported", found.get("count"))
        uids = [u for u in (_first(e, "uid") for e in found.get("result") or [] if isinstance(e, dict)) if u][:limit]
        out: List[DirectoryUser] = []
        for i in range(0, len(uids), _BATCH):
            calls = [{"method": "user_show", "params": [[uid], {"all": True}]} for uid in uids[i:i + _BATCH]]
            for item in self._rpc("batch", calls, {}).get("results") or []:
                entry = (item or {}).get("result") if isinstance(item, dict) else None
                if not isinstance(entry, dict):  # that user vanished between find and show
                    continue
                uid = _first(entry, "uid")
                given, sn = _first(entry, "givenname"), _first(entry, "sn")
                out.append(DirectoryUser(
                    external_id=_first(entry, "ipauniqueid") or uid or "", email=_first(entry, "mail"),
                    display_name=_first(entry, "cn") or (" ".join(p for p in (given, sn) if p) or None),
                    username=uid, active=not _locked(entry), raw=entry))
        return out

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        self.read_notes: Dict[str, str] = {}
        found = self._rpc("host_find", [], {"all": True, "sizelimit": 0})
        if found.get("truncated"):
            self.read_notes["hosts"] = "truncated by the server search size limit (ipasearchrecordslimit)"
            logger.warning("FreeIPA host_find was truncated by the server search size limit "
                           "(ipasearchrecordslimit); only the first %s hosts are read", found.get("count"))
        hosts = [e for e in (found.get("result") or [])[:limit] if isinstance(e, dict) and _first(e, "fqdn")]
        enrolment = self._host_enrolment([_first(e, "fqdn") for e in hosts])
        out: List[EndpointDevice] = []
        for e in hosts:
            # one-value LDAP lists flattened, so the asset fields read plain values
            raw = {k: v[0] if isinstance(v, list) and len(v) == 1 else v
                   for k, v in {**e, **(enrolment.get(_first(e, "fqdn")) or {})}.items()}
            out.append(EndpointDevice(device_id=_first(e, "ipauniqueid") or _first(e, "fqdn"),
                                      host_name=_first(e, "fqdn"), mac_address=_first(e, "macaddress"),
                                      os_name=_first(e, "nsosversion"), raw=raw))
        return out

    def _host_enrolment(self, fqdns: List[Optional[str]]) -> Dict[str, Dict[str, Any]]:
        """{fqdn: the whole host_show (all=True) entry}: everything host_find gives plus what only host_show computes
        (has_keytab / has_password enrolment, the decoded certificate, managing hosts). Best effort: a failed batch
        leaves those hosts with their host_find record, noted in read_notes."""
        out: Dict[str, Dict[str, Any]] = {}
        names = [f for f in fqdns if f]
        failed = 0
        for i in range(0, len(names), _BATCH):
            calls = [{"method": "host_show", "params": [[f], {"all": True}]} for f in names[i:i + _BATCH]]
            try:
                results = self._rpc("batch", calls, {}).get("results") or []
            except Exception:  # noqa: BLE001 - the registry itself still lands; enrolment stays unmeasured
                logger.warning("FreeIPA host_show batch failed; host enrolment not read", exc_info=True)
                failed += len(calls)
                continue
            for item in results:
                entry = (item or {}).get("result") if isinstance(item, dict) else None
                if isinstance(entry, dict) and _first(entry, "fqdn"):
                    out[_first(entry, "fqdn")] = entry
        self.read_notes["host_show"] = f"{len(out)} of {len(names)} read" + (f", {failed} failed" if failed else "")
        return out


META = ProviderMeta(
    provider="freeipa_directory",
    label="FreeIPA / Red Hat IdM",
    category="directory",
    description="Import users from FreeIPA or Red Hat Identity Management into User Management. Imported "
                "people appear in User Management (no password; they sign in via SSO). Uses a read-only "
                "IPA account; disabled (locked) users are not created. The IPA host registry (fqdn, OS, MAC, "
                "location, enrolment) lands on assets.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="IPA server URL", kind="url", required=True,
                      is_credential=False, placeholder="https://ipa.bank.local",
                      help_text="The IPA server (or replica) root, without /ipa."),
        ProviderField(key="username", label="Username", kind="text", required=True,
                      help_text="A dedicated IPA service user; reading users needs no admin role."),
        ProviderField(key="password", label="Password", kind="password", required=True),
    ],
    adapter_cls=FreeIpaDirectoryAdapter,
    docs_url="https://freeipa.readthedocs.io/en/latest/api/basic_usage.html",
)
