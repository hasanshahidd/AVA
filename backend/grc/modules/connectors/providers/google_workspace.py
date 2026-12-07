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
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import AppFilter, AppGrant, ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, TEST_TIMEOUT, CachedToken, iso_z, ok, parse_ts, probe

logger = logging.getLogger(__name__)

VENDOR = "Google Workspace"
TOKEN_URI = "https://oauth2.googleapis.com/token"
ADMIN_BASE = "https://admin.googleapis.com/admin"
REPORTS_SCOPE = "https://www.googleapis.com/auth/admin.reports.audit.readonly"
DIRECTORY_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
TOKENS_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.security"   # optional: AI Discovery only

_HIGH = {"suspicious_login", "suspicious_login_less_secure_app", "suspicious_programmatic_login",
         "gov_attack_warning", "account_disabled_password_leak", "account_disabled_hijacked"}
_MEDIUM = {"login_verification", "risky_sensitive_action_blocked", "account_disabled_spamming"}
_LOW = {"login_failure", "login_challenge"}
# login_challenge_method values that are a second factor (password / knowledge / location checks are not).
_SECOND_FACTORS = {"backup_code", "google_authenticator", "google_prompt", "idv_any_phone",
                   "idv_preregistered_phone", "internal_two_factor", "offline_otp", "security_key",
                   "security_key_otp", "sms", "totp"}
_MAX_PAGES = 50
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
        for _ in range(_MAX_PAGES):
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
                "AI Discovery can list the AI apps people granted access to.",
    auth_method="client_credentials",
    fields=GOOGLE_FIELDS,
    adapter_cls=GoogleWorkspaceAdapter,
    oauth_scopes=[REPORTS_SCOPE],
    docs_url="https://developers.google.com/admin-sdk/reports/reference/rest/v1/activities/list",
)
