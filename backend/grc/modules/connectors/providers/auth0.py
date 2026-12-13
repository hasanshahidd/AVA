"""Auth0 (Okta Customer Identity) adapter — identity telemetry inbound.

Pulls Auth0 tenant log events (failed logins, brute-force blocks, breached
passwords, admin API changes) and maps them to SecurityEvents. Modeled as a
SiemAdapter.

Auth: Management API client credentials. POST https://{domain}/oauth/token with
{grant_type: client_credentials, client_id, client_secret,
audience: https://{domain}/api/v2/} returns a bearer token. The machine-to-machine
app needs the read:logs scope (read:users for the Directory import).

Logs API: GET https://{domain}/api/v2/logs?q=date:[<iso> TO *]&sort=date:1&per_page=100&page=0, then checkpoint
pagination GET /api/v2/logs?from=<last log_id>&take=100 (unbounded; a search alone reaches 1,000 results).
Docs: https://auth0.com/docs/api/management/v2/logs/get-logs
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (FETCH_TIMEOUT, TEST_TIMEOUT, CachedToken, iso_z, ok, parse_ts, probe,
                           require_http_url)

logger = logging.getLogger(__name__)

VENDOR = "Auth0"
# Auth0 log event type codes: https://auth0.com/docs/deploy-monitor/logs/log-event-type-codes
_HIGH = {"pwd_leak", "signup_pwd_leak", "reset_pwd_leak"}
_MEDIUM = {"limit_wc", "limit_sul", "limit_mu", "fcpro", "fcoa", "fcp"}
_LOW = {"f", "fp", "fu", "fco", "fcph", "fn", "gd_auth_failed", "gd_otp_rate_limit_exceed"}
# Guardian (Auth0 MFA) outcomes: the event says whether the second factor was satisfied.
_MFA_OK = {"gd_auth_succeed"}
_MFA_FAILED = {"gd_auth_failed", "gd_auth_rejected", "gd_otp_rate_limit_exceed"}
_PER_PAGE = 100  # Auth0 per_page / take ceiling


class Auth0Adapter(SiemAdapter):
    provider = "auth0"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tokens = CachedToken(self._fetch_token)

    def _base(self) -> str:
        return require_http_url(self.console_url, "Auth0 domain")

    def _fetch_token(self):
        cid, secret = self.credentials.get("client_id"), self.credentials.get("client_secret")
        if not (cid and secret):
            raise RuntimeError("Auth0 client id / secret missing")
        base = self._base()
        resp = requests.post(f"{base}/oauth/token", verify=self.verify_ssl, timeout=TEST_TIMEOUT,
                             json={"grant_type": "client_credentials", "client_id": cid,
                                   "client_secret": secret, "audience": f"{base}/api/v2/"})
        body = ok(VENDOR, resp, "token request").json()
        return body.get("access_token"), body.get("expires_in", 86400)

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        return self._call("GET", path, params=params)

    def _call(self, method: str, path: str, **kw: Any) -> requests.Response:
        """Management API call; an expired token (401) is refreshed once."""
        for force in (False, True):
            resp = requests.request(method, f"{self._base()}{path}", verify=self.verify_ssl,
                                    timeout=FETCH_TIMEOUT,
                                    headers={"Authorization": f"Bearer {self._tokens.get(force=force)}"}, **kw)
            if resp.status_code != 401:
                break
        return resp

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: ok(VENDOR, self._get("/api/v2/logs", {"per_page": 1}), "log read"))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        """Every log event since `since` (default: the last day). The first page is a date search, oldest first;
        the rest follow by checkpoint (from=<last log_id>&take=100), which Auth0 documents as unbounded (a date
        search alone stops at 1,000 results). Ends on an empty page or at `limit` (the central SYNC_LIMITS)."""
        since = since or datetime.now(timezone.utc) - timedelta(days=1)
        rows = self._page({"q": f"date:[{iso_z(since)} TO *]", "sort": "date:1", "per_page": _PER_PAGE, "page": 0})
        out = list(rows)
        if len(rows) < _PER_PAGE:  # the search already returned everything
            rows = []
        while rows and len(out) < limit:
            last = rows[-1].get("log_id") or rows[-1].get("_id")
            if not last:
                break
            rows = self._page({"from": last, "take": _PER_PAGE})
            out.extend(rows)
        return [_to_event(r) for r in out[:limit]]

    def _page(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        body = ok(VENDOR, self._get("/api/v2/logs", params), "log read").json()
        return [r for r in body if isinstance(r, dict)] if isinstance(body, list) else []

def _to_event(row: Dict[str, Any]) -> SecurityEvent:
    t = row.get("type") or ""
    severity = "high" if t in _HIGH else "medium" if t in _MEDIUM else "low" if t in _LOW else "info"
    who = row.get("user_name") or row.get("user_id") or "unknown"
    return SecurityEvent(
        source_event_id=str(row.get("log_id") or row.get("_id") or row.get("date")),
        timestamp=parse_ts(row.get("date")),
        severity=severity,
        rule_name=f"auth0_{t or 'event'}",
        affected_ip=row.get("ip"),
        message=f"{who} — {row.get('description') or t}",
        raw=row,
        user=row.get("user_name") or row.get("user_id"),
        mfa=True if t in _MFA_OK else False if t in _MFA_FAILED else None,
    )


AUTH0_FIELDS = [
    ProviderField(key="console_url", label="Auth0 domain", kind="url", required=True, is_credential=False,
                  placeholder="https://your-tenant.eu.auth0.com",
                  help_text="Your tenant domain (or custom domain) as an https:// URL."),
    ProviderField(key="client_id", label="Client ID", kind="text", required=True,
                  help_text="Machine-to-machine application authorised for the Management API."),
    ProviderField(key="client_secret", label="Client secret", kind="password", required=True),
]

META = ProviderMeta(
    provider="auth0",
    label="Auth0",
    category="identity",
    description="Pull Auth0 tenant logs. Failed logins, brute-force blocks and breached-password "
                "detections surface as identity-risk evidence. Needs the read:logs scope.",
    auth_method="client_credentials",
    fields=AUTH0_FIELDS,
    adapter_cls=Auth0Adapter,
    docs_url="https://auth0.com/docs/api/management/v2/logs/get-logs",
)
