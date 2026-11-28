"""OneLogin adapter — identity telemetry inbound.

Pulls OneLogin events (sign-ins, failed authentications, risk-scored logins, admin
changes) and maps them to SecurityEvents. Modeled as a SiemAdapter, like okta.py.

Auth: OAuth2 client credentials. POST https://{subdomain}.onelogin.com/auth/oauth2/v2/token
with HTTP basic client_id:client_secret and {"grant_type": "client_credentials"} returns a
bearer token (10 h). The API credential needs the "Read All" (or "Manage All") scope.

Events API: GET https://{subdomain}.onelogin.com/api/1/events?since=<iso>&limit=<n>
  -> {"status": {...}, "pagination": {"after_cursor": ...}, "data": [event, ...]};
the next page is requested with `after_cursor`.
Docs: https://developers.onelogin.com/api-docs/1/events/get-events
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, TEST_TIMEOUT, CachedToken, iso_z, ok, parse_ts, probe

logger = logging.getLogger(__name__)

VENDOR = "OneLogin"
_SUBDOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_PAGE = 50  # OneLogin's events page-size ceiling
_MAX_PAGES = 100


class OneLoginAdapter(SiemAdapter):
    provider = "onelogin"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tokens = CachedToken(self._fetch_token)

    def _base(self) -> str:
        sub = (self.config.get("subdomain") or "").strip().lower()
        if not _SUBDOMAIN_RE.match(sub):
            raise ValueError("OneLogin subdomain must be the <subdomain> of <subdomain>.onelogin.com")
        return f"https://{sub}.onelogin.com"

    def _fetch_token(self):
        cid, secret = self.credentials.get("client_id"), self.credentials.get("client_secret")
        if not (cid and secret):
            raise RuntimeError("OneLogin client id / secret missing")
        resp = requests.post(f"{self._base()}/auth/oauth2/v2/token", auth=(cid, secret),
                             json={"grant_type": "client_credentials"},
                             verify=self.verify_ssl, timeout=TEST_TIMEOUT)
        body = ok(VENDOR, resp, "token request").json()
        return body.get("access_token"), body.get("expires_in", 36000)

    def _get(self, path: str, params: Dict[str, Any]) -> requests.Response:
        for force in (False, True):  # one token refresh on 401
            resp = requests.get(f"{self._base()}{path}", params=params, verify=self.verify_ssl,
                                timeout=FETCH_TIMEOUT,
                                headers={"Authorization": f"Bearer {self._tokens.get(force=force)}",
                                         "Accept": "application/json"})
            if resp.status_code != 401:
                break
        return resp

    def test_connection(self) -> ConnectionTestResult:
        since = datetime.now(timezone.utc) - timedelta(hours=1)
        return probe(VENDOR, lambda: ok(VENDOR, self._get("/api/1/events", {"since": iso_z(since), "limit": 1}),
                                        "event read"))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        since = since or datetime.now(timezone.utc) - timedelta(days=1)
        params: Dict[str, Any] = {"since": iso_z(since), "limit": max(1, min(limit, _PAGE))}
        events: List[SecurityEvent] = []
        for _ in range(_MAX_PAGES):
            body = ok(VENDOR, self._get("/api/1/events", params), "event read").json() or {}
            events.extend(_to_event(r) for r in body.get("data") or [] if isinstance(r, dict))
            cursor = (body.get("pagination") or {}).get("after_cursor")
            if not cursor or len(events) >= limit:
                break
            params = {**params, "after_cursor": cursor}
        return events[:limit]


def _severity(row: Dict[str, Any]) -> str:
    try:
        risk = int(row.get("risk_score") or 0)  # OneLogin adaptive-auth risk score, 0-100
    except (TypeError, ValueError):
        risk = 0
    if risk >= 70:
        return "high"
    if risk >= 40:
        return "medium"
    return "low" if row.get("error_description") else "info"


def _to_event(row: Dict[str, Any]) -> SecurityEvent:
    user = row.get("user_name") or row.get("actor_user_name")
    detail = row.get("error_description") or row.get("notes") or row.get("custom_message")
    return SecurityEvent(
        source_event_id=str(row.get("id") or row.get("created_at")),
        timestamp=parse_ts(row.get("created_at")),
        severity=_severity(row),
        rule_name=f"onelogin_event_{row.get('event_type_id') or 'unknown'}",
        affected_ip=row.get("ipaddr"),
        message=f"{user or 'unknown'} — {detail or 'event ' + str(row.get('event_type_id'))}",
        raw=row,
        user=user,
    )


META = ProviderMeta(
    provider="onelogin",
    label="OneLogin",
    category="identity",
    description="Pull OneLogin events (sign-ins, failed authentications, risk-scored logins, admin "
                "changes). Failed and high-risk sign-ins surface as identity-risk evidence.",
    auth_method="client_credentials",
    fields=[
        ProviderField(key="subdomain", label="OneLogin subdomain", kind="text", required=True,
                      is_credential=False, placeholder="yourbank",
                      help_text="The <subdomain> of https://<subdomain>.onelogin.com."),
        ProviderField(key="client_id", label="API client ID", kind="text", required=True,
                      help_text="Administration → Developers → API Credentials (Read All scope)."),
        ProviderField(key="client_secret", label="API client secret", kind="password", required=True),
    ],
    adapter_cls=OneLoginAdapter,
    docs_url="https://developers.onelogin.com/api-docs/1/events/get-events",
)
