"""Google Workspace adapter — identity telemetry inbound.

Pulls Admin SDK Reports "login" activity (successful / failed / suspicious
sign-ins, leaked-password and government-backed-attack warnings) and maps each
event to a SecurityEvent. Modeled as a SiemAdapter, like okta.py / entra.py.

Auth: a service account with domain-wide delegation. We sign an RS256 JWT
(iss=service account, sub=a super-admin to impersonate, scope, aud=token URI)
and exchange it at https://oauth2.googleapis.com/token
(grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer). The client id must be
authorised in Admin console → Security → API controls → Domain-wide delegation
for https://www.googleapis.com/auth/admin.reports.audit.readonly (and
admin.directory.user.readonly for the Directory import).

Reports API: GET https://admin.googleapis.com/admin/reports/v1/activity/users/all/applications/login
Docs: https://developers.google.com/admin-sdk/reports/reference/rest/v1/activities/list

AI Discovery (optional, fetch_app_grants): the OAuth tokens each user issued to third-party apps
(Directory API tokens.list per user, after users.list). It needs two more scopes on the same domain-wide
delegation entry: admin.directory.user.readonly and admin.directory.user.security. Existing installs must add
them in Admin console -> Security -> API controls -> Domain-wide delegation (re-consent); until then only the
AI app list fails (the token request is refused) and the sign-in feed keeps working.

Device inventory (optional, fetch_devices): ChromeOS devices and mobile devices from the Directory API
(GET admin/directory/v1/customer/my_customer/devices/chromeos | /devices/mobile). Each list needs its own
scope on the delegation entry: admin.directory.device.chromeos.readonly and
admin.directory.device.mobile.readonly. A list whose scope is not delegated is skipped; the sign-in feed
never fails on it. The full record is read (projection=FULL); only the registered asset fields are
kept on the asset (asset_fields.py), never owner names / e-mails.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import (SYNC_LIMITS, AppFilter, AppGrant, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter,
                    agent_status_from_last_seen)
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, TEST_TIMEOUT, CachedToken, iso_z, ok, parse_ts, probe

logger = logging.getLogger(__name__)

VENDOR = "Google Workspace"
TOKEN_URI = "https://oauth2.googleapis.com/token"
ADMIN_BASE = "https://admin.googleapis.com/admin"
REPORTS_SCOPE = "https://www.googleapis.com/auth/admin.reports.audit.readonly"
DIRECTORY_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
TOKENS_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.security"   # optional: AI Discovery only
CHROMEOS_SCOPE = "https://www.googleapis.com/auth/admin.directory.device.chromeos.readonly"  # optional: devices
MOBILE_SCOPE = "https://www.googleapis.com/auth/admin.directory.device.mobile.readonly"      # optional: devices
ENDPOINT_SCOPE = "https://www.googleapis.com/auth/cloud-identity.devices.readonly"             # optional: devices

_HIGH = {"suspicious_login", "suspicious_login_less_secure_app", "suspicious_programmatic_login",
         "gov_attack_warning", "account_disabled_password_leak", "account_disabled_hijacked"}
_MEDIUM = {"login_verification", "risky_sensitive_action_blocked", "account_disabled_spamming"}
_LOW = {"login_failure", "login_challenge"}
# login_challenge_method values that are a second factor (password / knowledge / location checks are not).
_SECOND_FACTORS = {"backup_code", "google_authenticator", "google_prompt", "idv_any_phone",
                   "idv_preregistered_phone", "internal_two_factor", "offline_otp", "security_key",
                   "security_key_otp", "sms", "totp"}
_MAX_USER_PAGES = 200   # 500 users a page: 100 000 users


class GoogleWorkspaceAdapter(SiemAdapter):
    provider = "google_workspace"
    scope = REPORTS_SCOPE

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tokens = CachedToken(self._fetch_token)

    def _service_account(self) -> Dict[str, Any]:
        raw = self.credentials.get("service_account_json") or ""
        try:
            sa = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except ValueError as exc:
            raise ValueError("Service account key is not valid JSON") from exc
        if not (sa.get("client_email") and sa.get("private_key")):
            raise ValueError("Service account key JSON must contain client_email and private_key")
        return sa

    def _fetch_token(self, scope: Optional[str] = None):
        import jwt  # PyJWT (+cryptography for RS256) — already a backend dependency
        sa = self._service_account()
        admin = (self.config.get("admin_email") or "").strip()
        if not admin:
            raise ValueError("Admin email to impersonate is missing")
        now = int(time.time())
        assertion = jwt.encode({"iss": sa["client_email"], "sub": admin, "scope": scope or self.scope,
                                "aud": TOKEN_URI, "iat": now, "exp": now + 3600},
                               sa["private_key"], algorithm="RS256")
        resp = requests.post(TOKEN_URI, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                              "assertion": assertion},
                             verify=self.verify_ssl, timeout=TEST_TIMEOUT)
        body = ok(VENDOR, resp, "token request").json()
        return body.get("access_token"), body.get("expires_in", 3600)

    def _get(self, url: str, params: Optional[Dict[str, Any]] = None, tokens: Optional[CachedToken] = None) -> requests.Response:
        for force in (False, True):
            resp = requests.get(url, params=params, verify=self.verify_ssl, timeout=FETCH_TIMEOUT,
                                headers={"Authorization": f"Bearer {(tokens or self._tokens).get(force=force)}"})
            if resp.status_code != 401:
                break
        return resp

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: ok(VENDOR, self._get(
            f"{ADMIN_BASE}/reports/v1/activity/users/all/applications/login", {"maxResults": 1}),
            "login audit read"))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        params: Dict[str, Any] = {"maxResults": max(1, min(limit, 1000))}
        if since:
            params["startTime"] = iso_z(since)
        events: List[SecurityEvent] = []
        while True:
            body = ok(VENDOR, self._get(f"{ADMIN_BASE}/reports/v1/activity/users/all/applications/login",
                                        params), "login audit read").json()
            for item in body.get("items") or []:
                for ev in item.get("events") or []:
                    events.append(_to_event(item, ev))
                    if len(events) >= limit:
                        return events
            token = body.get("nextPageToken")
            if not token:
                break
            params = {**params, "pageToken": token}
        return events

    def fetch_app_grants(self, *, keep: Optional[AppFilter] = None) -> List[AppGrant]:
        """One grant per (user, app token). Google tokens name the app (displayText) but carry no URL, so the
        app is matched by name. Suspended / archived users are skipped. Needs the two optional scopes above."""
        tokens = CachedToken(lambda: self._fetch_token(f"{DIRECTORY_SCOPE} {TOKENS_SCOPE}"))
        out: List[AppGrant] = []
        params: Dict[str, Any] = {"customer": "my_customer", "maxResults": 500,
                                  "fields": "users(id,primaryEmail,suspended,archived),nextPageToken"}
        for _ in range(_MAX_USER_PAGES):
            body = ok(VENDOR, self._get(f"{ADMIN_BASE}/directory/v1/users", params, tokens), "user list").json()
            for u in body.get("users") or []:
                if u.get("suspended") or u.get("archived") or not u.get("id"):
                    continue
                resp = self._get(f"{ADMIN_BASE}/directory/v1/users/{u['id']}/tokens", None, tokens)
                if resp.status_code == 404:
                    continue   # user deleted since the list was read
                items = ok(VENDOR, resp, "token list (admin.directory.user.security)").json().get("items") or []
                for t in items:
                    name = t.get("displayText") or t.get("clientId") or ""
                    if name and (keep is None or keep(name, [])):
                        out.append(AppGrant(name, t.get("clientId"), [], u.get("primaryEmail"), list(t.get("scopes") or [])))
            token = body.get("nextPageToken")
            if not token:
                break
            params = {**params, "pageToken": token}
        return out

    # ─── device list: ChromeOS + mobile devices (Directory API) ──────────
    devices_optional = True

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """Every list, each with its own scope: ChromeOS and mobile devices (Directory API, projection=FULL, the
        mobile ones with their installed apps) and the desktop endpoints Endpoint Verification reports (Cloud Identity
        devices). One that is not delegated is skipped and noted; raises only when none can be read."""
        self.read_notes: Dict[str, str] = {}
        out: List[EndpointDevice] = []
        errors: List[Exception] = []
        for kind, (scope, url, items, page, extra, convert) in _DEVICE_LISTS.items():
            try:
                rows = self._device_rows(kind, scope, url, items, {**extra, _PAGE_PARAM[kind]: page}, limit - len(out))
                if kind == "endpoint":
                    rows = self._with_asset_tags(rows, scope, url, items, page)
                out.extend(convert(r) for r in rows)
                self.read_notes[f"{kind} devices"] = f"{len(rows)} rows"
            except Exception as exc:  # noqa: BLE001 - the other lists may still be readable
                errors.append(exc)
                self.read_notes[f"{kind} devices"] = f"not read: {str(exc)[:200]}"
        if errors and not out:
            raise errors[0]
        for exc in errors:
            logger.warning("Google Workspace device list partly skipped: %s", exc)
        return out[:limit]

    def _device_rows(self, kind: str, scope: str, url: str, items: str, params: Dict[str, Any],
                     limit: int) -> List[Dict[str, Any]]:
        tokens = CachedToken(lambda: self._fetch_token(scope))
        rows: List[Dict[str, Any]] = []
        while len(rows) < limit:
            body = ok(VENDOR, self._get(url, params, tokens), f"{kind} device list ({scope.rsplit('/', 1)[-1]})").json()
            page = [r for r in body.get(items) or [] if isinstance(r, dict)]
            rows.extend(page)
            token = body.get("nextPageToken")
            if not token or not page:
                break
            params = {**params, "pageToken": token}
        return rows[:max(0, limit)]

    def _with_asset_tags(self, rows: List[Dict[str, Any]], scope: str, url: str, items: str,
                         page: int) -> List[Dict[str, Any]]:
        """Desktop endpoints of the USER_ASSIGNED_DEVICES view, plus the asset tag only the COMPANY_INVENTORY view
        carries (best effort: without it the endpoints still land)."""
        rows = [r for r in rows if r.get("deviceType") in _DESKTOP_TYPES]
        try:
            inv = self._device_rows("endpoint", scope, url, items, {"customer": "customers/my_customer",
                                                                   "view": "COMPANY_INVENTORY", "pageSize": page},
                                    SYNC_LIMITS["devices"])
        except Exception as exc:  # noqa: BLE001
            self.read_notes["endpoint asset tags"] = f"not read: {str(exc)[:200]}"
            return rows
        tags = {r.get("name"): r.get("assetTag") for r in inv if r.get("assetTag")}
        self.read_notes["endpoint asset tags"] = f"{len(tags)} tags"
        return [{**r, "assetTag": tags[r.get("name")]} if r.get("name") in tags else r for r in rows]


def _chromeos_device(r: Dict[str, Any]) -> EndpointDevice:
    seen = parse_ts(r["lastSync"]) if r.get("lastSync") else None
    # autoUpdateExpiration (epoch ms) is deprecated for autoUpdateThrough; the date the asset field reads is one ISO value
    eol = r.get("autoUpdateThrough") or (parse_ts(r["autoUpdateExpiration"]).isoformat()
                                         if str(r.get("autoUpdateExpiration") or "").isdigit() else None)
    return EndpointDevice(
        device_id=str(r.get("deviceId")), host_name=r.get("annotatedAssetId") or r.get("serialNumber") or None,
        mac_address=r.get("ethernetMacAddress") or r.get("macAddress") or None,
        serial_number=r.get("serialNumber") or None,
        os_name=f"ChromeOS {r['osVersion']}" if r.get("osVersion") else "ChromeOS",
        agent_status=agent_status_from_last_seen(seen), last_seen=seen,
        raw={**{k: v for k, v in r.items() if k not in _CHROME_PERSONAL}, **({"autoUpdateThrough": eol} if eol else {})})


# ChromeOS keys that name people: the admin-noted user and the recent users' e-mails
_CHROME_PERSONAL = ("annotatedUser", "recentUsers")


def _mobile_device(r: Dict[str, Any]) -> EndpointDevice:
    seen = parse_ts(r["lastSync"]) if r.get("lastSync") else None
    apps = [a for a in r.get("applications") or [] if isinstance(a, dict)]
    raw = {k: v for k, v in r.items() if k not in _MOBILE_PERSONAL and k != "applications"}
    raw["applicationCount"] = len(apps)
    dev = EndpointDevice(
        device_id=str(r.get("resourceId") or r.get("deviceId")), host_name=r.get("serialNumber") or None,
        mac_address=r.get("wifiMacAddress") or None, serial_number=r.get("serialNumber") or None,
        os_name=r.get("os") or None, agent_status=agent_status_from_last_seen(seen), last_seen=seen, raw=raw)
    # the installed apps the device reports (Android work profile / managed device): its program list
    dev.software = [{"name": a.get("displayName") or a.get("packageName") or "", "version": a.get("versionName") or None,
                     "vendor": None, "source": "google"} for a in apps] or None
    return dev


def _endpoint_device(r: Dict[str, Any]) -> EndpointDevice:
    """A Cloud Identity device (Endpoint Verification desktop: Windows, macOS, Linux)."""
    seen = parse_ts(r["lastSyncTime"]) if r.get("lastSyncTime") else None
    macs = [m for m in r.get("wifiMacAddresses") or [] if m]
    raw = {k: v for k, v in r.items() if k not in ("otherAccounts",)}  # e-mail addresses signed in on the device
    signals = (r.get("endpointVerificationSpecificAttributes") or {}).get("additionalSignals") or {}
    dev = EndpointDevice(
        device_id=str(r.get("name") or r.get("deviceId")), host_name=r.get("hostname") or r.get("serialNumber") or None,
        mac_address=macs[0] if macs else None, serial_number=r.get("serialNumber") or None,
        os_name=r.get("osVersion") or None, agent_status=agent_status_from_last_seen(seen), last_seen=seen, raw=raw)
    hotfixes = signals.get("hotfixes")
    if isinstance(hotfixes, str):
        hotfixes = [h.strip() for h in hotfixes.split(",")]
    if isinstance(hotfixes, list) and hotfixes:  # Endpoint Verification's hotfix list: the agent's windows_update shape
        hf = [{"id": str(h), "type": "", "installed": ""} for h in hotfixes if h]
        dev.host_reads = {"windows_update": {"hotfix_count": len(hf), "last_hotfix": "", "last_installed": "",
                                             "days_since_last_patch": None, "recent_hotfixes": hf[:8],
                                             "installed_hotfixes": hf}}
    return dev


# Directory API mobile keys that name people: owner names / e-mails, other accounts signed in on the device.
_MOBILE_PERSONAL = ("name", "email", "otherAccountsInfo")
# Cloud Identity device types the Directory API lists do not already cover (those are ChromeOS / Android / iOS)
_DESKTOP_TYPES = {"WINDOWS", "MAC_OS", "LINUX"}
CLOUD_IDENTITY_DEVICES = "https://cloudidentity.googleapis.com/v1/devices"
_PAGE_PARAM = {"chromeos": "maxResults", "mobile": "maxResults", "endpoint": "pageSize"}
_DIRECTORY_DEVICES = f"{ADMIN_BASE}/directory/v1/customer/my_customer/devices"

# kind -> (scope, URL, response list key, page size ceiling, extra params, converter)
_DEVICE_LISTS = {
    "chromeos": (CHROMEOS_SCOPE, f"{_DIRECTORY_DEVICES}/chromeos", "chromeosdevices", 300, {"projection": "FULL"},
                 _chromeos_device),
    "mobile": (MOBILE_SCOPE, f"{_DIRECTORY_DEVICES}/mobile", "mobiledevices", 100, {"projection": "FULL"},
               _mobile_device),
    "endpoint": (ENDPOINT_SCOPE, CLOUD_IDENTITY_DEVICES, "devices", 100,
                 {"customer": "customers/my_customer", "view": "USER_ASSIGNED_DEVICES"}, _endpoint_device),
}


def _params(ev: Dict[str, Any]) -> Dict[str, Any]:
    """Reports event parameters [{name, value | boolValue | multiValue}] -> {name: value}."""
    out: Dict[str, Any] = {}
    for p in ev.get("parameters") or []:
        if isinstance(p, dict) and p.get("name"):
            out[p["name"]] = next((p[k] for k in ("boolValue", "multiValue", "value", "intValue") if k in p), None)
    return out


def _mfa(params: Dict[str, Any]) -> Optional[bool]:
    """login_challenge_method lists the challenges passed; a 2-Step Verification method = MFA used."""
    if params.get("is_second_factor") is True:
        return True
    methods = params.get("login_challenge_method")
    if not methods:
        return None
    methods = methods if isinstance(methods, list) else [methods]
    return any(m in _SECOND_FACTORS for m in methods)


def _to_event(item: Dict[str, Any], ev: Dict[str, Any]) -> SecurityEvent:
    ident = item.get("id") or {}
    name = ev.get("name") or "login_event"
    severity = "high" if name in _HIGH else "medium" if name in _MEDIUM else "low" if name in _LOW else "info"
    who = (item.get("actor") or {}).get("email") or "unknown"
    return SecurityEvent(
        source_event_id=f"{ident.get('uniqueQualifier') or ident.get('time')}:{name}",
        timestamp=parse_ts(ident.get("time")),
        severity=severity,
        rule_name=name,
        affected_ip=item.get("ipAddress"),
        message=f"{who} — {name}",
        raw={"item": {k: v for k, v in item.items() if k != "events"}, "event": ev},
        user=(item.get("actor") or {}).get("email"),
        mfa=_mfa(_params(ev)),
    )


GOOGLE_FIELDS = [
    ProviderField(key="admin_email", label="Admin email to impersonate", kind="text", required=True,
                  is_credential=False, placeholder="it-admin@bank.com",
                  help_text="A super-admin the service account acts as (domain-wide delegation)."),
    ProviderField(key="service_account_json", label="Service account key (JSON)", kind="textarea",
                  required=True,
                  help_text="The JSON key file of a service account with domain-wide delegation."),
]

META = ProviderMeta(
    provider="google_workspace",
    label="Google Workspace",
    category="identity",
    description="Pull Google Workspace sign-in audit events (failed, suspicious and leaked-password "
                "sign-ins) from the Admin SDK Reports API as identity-risk evidence. Optional: add the "
                "admin.directory.user.readonly and admin.directory.user.security scopes to the delegation so "
                "AI Discovery can list the AI apps people granted access to, and "
                "admin.directory.device.chromeos.readonly / admin.directory.device.mobile.readonly so "
                "ChromeOS and mobile devices land on assets.",
    auth_method="client_credentials",
    fields=GOOGLE_FIELDS,
    adapter_cls=GoogleWorkspaceAdapter,
    oauth_scopes=[REPORTS_SCOPE],
    docs_url="https://developers.google.com/admin-sdk/reports/reference/rest/v1/activities/list",
)
