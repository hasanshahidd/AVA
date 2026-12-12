"""Cloud-directory user import — the Directory section's IdP connectors.

The on-prem AD/LDAP import (sso_router /sso/ldap/*) is the original Directory
connector. These adapters do the same job for cloud directories: list the
directory's people so the connector sync (sync_runner._sync_directory) can
upsert them into this tenant's User Management, exactly like the LDAP sync
(email-matched, unloginable password, never deleted).

Each one REUSES its identity adapter's auth (token cache, signing, base URL) by
inheriting from it; only the users endpoint and the field mapping are new.
DirectoryAdapter comes first in the bases so its `category` and `run_sync` win.
"""
from __future__ import annotations

import gzip
import json
import logging
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .. import guarded_http as requests

from ..base import ConnectionTestResult, DirectoryAdapter, DirectoryUser
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, first_page_items, ok, probe, require_http_url, same_origin
from .auth0 import AUTH0_FIELDS, Auth0Adapter
from .duo import META as DUO_META, DuoAdapter
from .entra import META as ENTRA_META, EntraAdapter
from .google_workspace import ADMIN_BASE, DIRECTORY_SCOPE, GOOGLE_FIELDS, GoogleWorkspaceAdapter
from .jumpcloud import CONSOLE_API, META as JUMPCLOUD_META, JumpCloudAdapter
from .keycloak import KEYCLOAK_FIELDS, KeycloakAdapter
from .okta import META as OKTA_META, OktaAdapter
from .onelogin import META as ONELOGIN_META, OneLoginAdapter
from .pingone import PINGONE_FIELDS, PingOneAdapter

logger = logging.getLogger(__name__)

_MAX_PAGES = 200  # hard stop for a vendor that keeps returning a next link


def _name(*parts: Any) -> Optional[str]:
    s = " ".join(str(p).strip() for p in parts if p and str(p).strip())
    return s or None


# ─── Microsoft Entra ID ─────────────────────────────────────────────

class EntraDirectoryAdapter(DirectoryAdapter, EntraAdapter):
    provider = "entra_directory"
    # Same key the Entra SSO sign-in writes, so an imported user and their SSO
    # login are one GRCUser (Graph user id == the id-token `oid`).
    external_provider = "entra_id"
    _SELECT = "id,displayName,mail,userPrincipalName,accountEnabled"

    def test_connection(self) -> ConnectionTestResult:
        return probe("Microsoft Entra ID", lambda: ok(
            "Microsoft Entra ID", self._get("/users", {"$top": 1, "$select": "id"}), "user list (User.Read.All)"))

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        out: List[DirectoryUser] = []
        url: Optional[str] = "/users"
        params: Optional[Dict[str, Any]] = {"$top": 999, "$select": self._SELECT}
        for _ in range(_MAX_PAGES):
            body = ok("Microsoft Entra ID", self._get(url, params), "user list").json()
            for u in body.get("value") or []:
                out.append(DirectoryUser(
                    external_id=str(u.get("id")), email=u.get("mail") or u.get("userPrincipalName"),
                    display_name=u.get("displayName"), username=u.get("userPrincipalName"),
                    active=u.get("accountEnabled") is not False, raw=u))
            url, params = body.get("@odata.nextLink"), None
            if not url or len(out) >= limit or not same_origin(url, "https://graph.microsoft.com"):
                break
        else:
            self.truncated = True
        return self._capped(out, limit)


# ─── Okta ───────────────────────────────────────────────────────────

class OktaDirectoryAdapter(DirectoryAdapter, OktaAdapter):
    provider = "okta_directory"
    _INACTIVE = {"SUSPENDED", "DEPROVISIONED"}

    def test_connection(self) -> ConnectionTestResult:
        return probe("Okta", lambda: ok("Okta", self._get("/api/v1/users", {"limit": 1}), "user list"))

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        base = require_http_url(self.console_url, "Okta org URL")
        out: List[DirectoryUser] = []
        # The plain list leaves DEPROVISIONED people out: ask for them too, so they read as disabled.
        for params in ({"limit": 200}, {"limit": 200, "filter": 'status eq "DEPROVISIONED"'}):
            resp = self._get("/api/v1/users", params)
            for _ in range(_MAX_PAGES):
                for u in ok("Okta", resp, "user list").json() or []:
                    p = u.get("profile") or {}
                    out.append(DirectoryUser(
                        external_id=str(u.get("id")), email=p.get("email") or p.get("login"),
                        display_name=_name(p.get("firstName"), p.get("lastName")), username=p.get("login"),
                        active=u.get("status") not in self._INACTIVE, raw=u))
                nxt = (resp.links.get("next") or {}).get("url")  # Okta pages via the Link header
                if not nxt or len(out) >= limit or not same_origin(nxt, base):
                    break
                resp = requests.get(nxt, headers=self._auth_headers(), verify=self.verify_ssl, timeout=FETCH_TIMEOUT)
            else:
                self.truncated = True
        return self._capped(out, limit)


# ─── Google Workspace ───────────────────────────────────────────────

class GoogleDirectoryAdapter(DirectoryAdapter, GoogleWorkspaceAdapter):
    provider = "google_directory"
    scope = DIRECTORY_SCOPE

    def test_connection(self) -> ConnectionTestResult:
        return probe("Google Workspace", lambda: ok("Google Workspace", self._get(
            f"{ADMIN_BASE}/directory/v1/users", {"customer": "my_customer", "maxResults": 1}), "user list"))

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        out: List[DirectoryUser] = []
        params: Dict[str, Any] = {"customer": "my_customer", "maxResults": 500}
        for _ in range(_MAX_PAGES):
            body = ok("Google Workspace", self._get(f"{ADMIN_BASE}/directory/v1/users", params),
                      "user list").json()
            for u in body.get("users") or []:
                out.append(DirectoryUser(
                    external_id=str(u.get("id")), email=u.get("primaryEmail"),
                    display_name=(u.get("name") or {}).get("fullName"), username=u.get("primaryEmail"),
                    active=not u.get("suspended") and not u.get("archived"), raw=u))
            token = body.get("nextPageToken")
            if not token or len(out) >= limit:
                break
            params = {**params, "pageToken": token}
        else:
            self.truncated = True
        return self._capped(out, limit)


# ─── JumpCloud ──────────────────────────────────────────────────────

class JumpCloudDirectoryAdapter(DirectoryAdapter, JumpCloudAdapter):
    provider = "jumpcloud_directory"
    _PAGE = 100

    def _page(self, skip: int, limit: int) -> List[Dict[str, Any]]:
        resp = requests.get(f"{CONSOLE_API}/systemusers", params={"limit": limit, "skip": skip},
                            headers=self._headers(), verify=self.verify_ssl, timeout=FETCH_TIMEOUT)
        return first_page_items(ok("JumpCloud", resp, "user list").json(), "results")

    def test_connection(self) -> ConnectionTestResult:
        return probe("JumpCloud", lambda: self._page(0, 1))

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        out: List[DirectoryUser] = []
        for page in range(_MAX_PAGES):
            rows = self._page(page * self._PAGE, self._PAGE)
            for u in rows:
                out.append(DirectoryUser(
                    external_id=str(u.get("_id") or u.get("id")), email=u.get("email"),
                    display_name=u.get("displayname") or _name(u.get("firstname"), u.get("lastname")),
                    username=u.get("username"),
                    active=bool(u.get("activated", True)) and not u.get("suspended"), raw=u))
            if len(rows) < self._PAGE or len(out) >= limit:
                break
        else:
            self.truncated = True
        return self._capped(out, limit)


# ─── Keycloak ───────────────────────────────────────────────────────

class KeycloakDirectoryAdapter(DirectoryAdapter, KeycloakAdapter):
    provider = "keycloak_directory"
    _PAGE = 100

    def test_connection(self) -> ConnectionTestResult:
        return probe("Keycloak", lambda: ok("Keycloak", self._admin_get("/users", {"max": 1}), "user list"))

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        out: List[DirectoryUser] = []
        for page in range(_MAX_PAGES):
            rows = ok("Keycloak", self._admin_get("/users", {"first": page * self._PAGE, "max": self._PAGE}),
                      "user list").json() or []
            for u in rows:
                out.append(DirectoryUser(
                    external_id=str(u.get("id")), email=u.get("email"),
                    display_name=_name(u.get("firstName"), u.get("lastName")), username=u.get("username"),
                    active=u.get("enabled") is not False, raw=u))
            if len(rows) < self._PAGE or len(out) >= limit:
                break
        else:
            self.truncated = True
        return self._capped(out, limit)


# ─── PingOne ────────────────────────────────────────────────────────

class PingOneDirectoryAdapter(DirectoryAdapter, PingOneAdapter):
    provider = "pingone_directory"

    def test_connection(self) -> ConnectionTestResult:
        return probe("PingOne", lambda: ok("PingOne", self._get(f"{self._api_base()}/users", {"limit": 1}),
                                           "user list"))

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        base = self._api_base()
        out: List[DirectoryUser] = []
        url, params = f"{base}/users", {"limit": 100}
        for _ in range(_MAX_PAGES):
            body = ok("PingOne", self._get(url, params), "user list").json()
            for u in first_page_items(body, "_embedded", "users"):
                n = u.get("name") or {}
                out.append(DirectoryUser(
                    external_id=str(u.get("id")), email=u.get("email"),
                    display_name=n.get("formatted") or _name(n.get("given"), n.get("family")),
                    username=u.get("username"), active=u.get("enabled") is not False, raw=u))
            url, params = ((body.get("_links") or {}).get("next") or {}).get("href"), None
            if not url or len(out) >= limit or not same_origin(url, base):
                break
        else:
            self.truncated = True
        return self._capped(out, limit)


# ─── Auth0 ──────────────────────────────────────────────────────────

class Auth0DirectoryAdapter(DirectoryAdapter, Auth0Adapter):
    """Reads every user through Auth0's users-export job (the users list API stops at 1,000).
    If the job fails or runs too long, the first 1,000 come from the list API instead and the
    read counts as incomplete, so nobody is deactivated for being missing."""
    provider = "auth0_directory"
    _PAGE = 100
    EXPORT_FIELDS = ("user_id", "email", "name", "username", "nickname", "blocked")
    EXPORT_MAX_WAIT = 300      # seconds the sync waits for the export job
    EXPORT_FIRST_POLL = 2      # seconds before the first status check; doubles per check
    EXPORT_MAX_POLL = 30       # longest gap between status checks

    def test_connection(self) -> ConnectionTestResult:
        return probe("Auth0", lambda: ok("Auth0", self._get("/api/v2/users", {"per_page": 1}), "user list"))

    @staticmethod
    def _user(u: Dict[str, Any]) -> DirectoryUser:
        return DirectoryUser(
            external_id=str(u.get("user_id")), email=u.get("email"), display_name=u.get("name"),
            username=u.get("username") or u.get("nickname"), active=not u.get("blocked"), raw=u)

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        try:
            out = self._export_users()
        except Exception as exc:  # noqa: BLE001 - the list API below still gives the first 1,000
            logger.warning("Auth0 users export did not finish (%s); reading the first 1,000 users instead", exc)
            out = self._paged_users(limit)
            self.truncated = True
        return self._capped(out, limit)

    def _export_users(self) -> List[DirectoryUser]:
        # Bulk user export job: https://auth0.com/docs/manage-users/user-migration/bulk-user-exports
        job = ok("Auth0", self._call("POST", "/api/v2/jobs/users-exports", json={
            "format": "json", "fields": [{"name": f} for f in self.EXPORT_FIELDS]}), "users export").json() or {}
        job_id = job.get("id")
        if not job_id:
            raise RuntimeError("Auth0 users export: no job id returned")
        # shortcut: waits at most EXPORT_MAX_WAIT inside one sync; if exports of a very large tenant
        # take longer, keep the job id between syncs and collect it on the next run instead.
        waited, delay = 0, self.EXPORT_FIRST_POLL
        while job.get("status") != "completed":
            if job.get("status") == "failed" or waited >= self.EXPORT_MAX_WAIT:
                raise RuntimeError(f"Auth0 users export {job.get('status') or 'unknown'} after {waited}s")
            time.sleep(delay)
            waited, delay = waited + delay, min(delay * 2, self.EXPORT_MAX_POLL)
            job = ok("Auth0", self._get(f"/api/v2/jobs/{quote(str(job_id), safe='')}"), "export status").json() or {}
        location = str(job.get("location") or "")
        if not location.startswith("https://"):
            raise RuntimeError("Auth0 users export: no https download link")
        # a pre-signed link: no Management API token is sent to it
        data = ok("Auth0", requests.get(location, verify=self.verify_ssl, timeout=FETCH_TIMEOUT),
                  "export download").content
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        rows = (json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip())
        return [self._user(u) for u in rows if isinstance(u, dict)]

    def _paged_users(self, limit: int) -> List[DirectoryUser]:
        out: List[DirectoryUser] = []
        for page in range(10):  # Auth0 serves at most 1,000 users (10 x 100) this way
            rows = ok("Auth0", self._get("/api/v2/users", {"per_page": self._PAGE, "page": page}),
                      "user list").json() or []
            out.extend(self._user(u) for u in rows)
            if len(rows) < self._PAGE or len(out) >= limit:
                break
        return out


# ─── Cisco Duo ──────────────────────────────────────────────────────────

class DuoDirectoryAdapter(DirectoryAdapter, DuoAdapter):
    """Duo Admin API users: GET /admin/v1/users?limit=300&offset=n (signed like the
    log pull), paged by response.metadata.next_offset until it is absent."""
    provider = "duo_directory"
    _PAGE = 300  # Duo's users page-size ceiling
    _INACTIVE = {"disabled", "pending deletion"}  # "locked out" is temporary, "bypass" is an active user

    def _users(self, offset: int, limit: int) -> Dict[str, Any]:
        return ok("Duo", self._get("/admin/v1/users", {"limit": limit, "offset": offset}), "user list").json() or {}

    def test_connection(self) -> ConnectionTestResult:
        return probe("Duo", lambda: self._users(0, 1))

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        out: List[DirectoryUser] = []
        offset = 0
        for _ in range(_MAX_PAGES):
            body = self._users(offset, self._PAGE)
            for u in body.get("response") or []:
                if not isinstance(u, dict):
                    continue
                out.append(DirectoryUser(
                    external_id=str(u.get("user_id")), email=u.get("email"),
                    display_name=u.get("realname") or _name(u.get("firstname"), u.get("lastname")),
                    username=u.get("username"),
                    active=str(u.get("status") or "active").lower() not in self._INACTIVE, raw=u))
            nxt = (body.get("metadata") or {}).get("next_offset")
            if nxt in (None, "") or len(out) >= limit:
                break
            offset = int(nxt)
        else:
            self.truncated = True
        return self._capped(out, limit)


# ─── OneLogin ───────────────────────────────────────────────────────────

class OneLoginDirectoryAdapter(DirectoryAdapter, OneLoginAdapter):
    """OneLogin Users API v2: GET /api/2/users?limit=50 (same OAuth token as the
    event pull), the next page asked for with `cursor` = the After-Cursor response header."""
    provider = "onelogin_directory"
    _PAGE = 50  # OneLogin returns up to 50 users a page
    _SUSPENDED, _REJECTED = 2, 2  # user.status 2 = Suspended; user.state 2 = Rejected

    def test_connection(self) -> ConnectionTestResult:
        return probe("OneLogin", lambda: ok("OneLogin", self._get("/api/2/users", {"limit": 1}), "user list"))

    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        out: List[DirectoryUser] = []
        params: Dict[str, Any] = {"limit": self._PAGE}
        for _ in range(_MAX_PAGES):
            resp = ok("OneLogin", self._get("/api/2/users", params), "user list")
            for u in resp.json() or []:
                if not isinstance(u, dict):
                    continue
                out.append(DirectoryUser(
                    external_id=str(u.get("id")), email=u.get("email"),
                    display_name=_name(u.get("firstname"), u.get("lastname")), username=u.get("username"),
                    active=u.get("status") != self._SUSPENDED and u.get("state") != self._REJECTED, raw=u))
            cursor = resp.headers.get("After-Cursor")
            if not cursor or len(out) >= limit:
                break
            params = {"limit": self._PAGE, "cursor": cursor}
        else:
            self.truncated = True
        return self._capped(out, limit)


# ─── Registry entries ───────────────────────────────────────────────

_IMPORT = " Imported people appear in User Management (no password; they sign in via SSO)."


def _meta(provider, label, adapter, fields, auth, docs, needs):
    return ProviderMeta(provider=provider, label=label, category="directory",
                        description=f"Import users from {label} into User Management.{_IMPORT} {needs}",
                        auth_method=auth, fields=fields, adapter_cls=adapter, docs_url=docs)


METAS = [
    _meta("entra_directory", "Microsoft Entra ID", EntraDirectoryAdapter, ENTRA_META.fields,
          "client_credentials", "https://learn.microsoft.com/en-us/graph/api/user-list",
          "Needs the User.Read.All application permission. Optional: DeviceManagementManagedDevices.Read.All "
          "brings the Intune managed devices onto assets."),
    _meta("okta_directory", "Okta", OktaDirectoryAdapter, OKTA_META.fields, "token",
          "https://developer.okta.com/docs/api/openapi/okta-management/management/tag/User/",
          "The API token's admin role needs read access to users (and devices, for the device list on assets)."),
    _meta("google_directory", "Google Workspace", GoogleDirectoryAdapter, GOOGLE_FIELDS, "client_credentials",
          "https://developers.google.com/admin-sdk/directory/reference/rest/v1/users/list",
          "Delegate the admin.directory.user.readonly scope to the service account. Optional: "
          "admin.directory.device.chromeos.readonly and admin.directory.device.mobile.readonly bring "
          "ChromeOS and mobile devices onto assets."),
    _meta("jumpcloud_directory", "JumpCloud", JumpCloudDirectoryAdapter, JUMPCLOUD_META.fields, "api_key",
          "https://docs.jumpcloud.com/api/1.0/index.html#tag/Systemusers",
          "Uses an admin API key. JumpCloud systems (devices) land on assets."),
    _meta("keycloak_directory", "Keycloak", KeycloakDirectoryAdapter, KEYCLOAK_FIELDS, "client_credentials",
          "https://www.keycloak.org/docs-api/latest/rest-api/index.html#_users",
          "The service account needs the view-users role."),
    _meta("pingone_directory", "Ping Identity (PingOne)", PingOneDirectoryAdapter, PINGONE_FIELDS,
          "client_credentials", "https://apidocs.pingidentity.com/pingone/platform/v1/api/#users",
          "The worker app needs the Identity Data Read Only role."),
    _meta("auth0_directory", "Auth0", Auth0DirectoryAdapter, AUTH0_FIELDS, "client_credentials",
          "https://auth0.com/docs/api/management/v2/users/get-users", "Needs the read:users scope."),
    _meta("onelogin_directory", "OneLogin", OneLoginDirectoryAdapter, ONELOGIN_META.fields, "client_credentials",
          "https://developers.onelogin.com/api-docs/2/users/list-users",
          "The API credential needs the Read Users (or Read All) scope."),
    _meta("duo_directory", "Cisco Duo", DuoDirectoryAdapter, DUO_META.fields, "api_key",
          "https://duo.com/docs/adminapi#retrieve-users",
          "The Admin API application needs \"Grant read resource\". The endpoints that use Duo land on assets."),
]
