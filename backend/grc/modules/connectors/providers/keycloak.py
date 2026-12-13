"""Keycloak / Red Hat build of Keycloak adapter — identity telemetry inbound.

Pulls a realm's stored user events (LOGIN, LOGIN_ERROR, brute-force lockouts…)
from the Admin REST API and maps them to SecurityEvents. Modeled as a
SiemAdapter. Common in on-prem bank estates.

Auth: client credentials against a confidential client in the same realm with
service accounts enabled. POST {base}/realms/{realm}/protocol/openid-connect/token.
The service account needs the realm-management roles view-events (and
view-users for the Directory import). Event saving must be enabled on the realm.

Events API: GET {base}/admin/realms/{realm}/events?dateFrom=YYYY-MM-DD&first=<offset>&max=<n>
Admin events (realm / user / client / role changes made through the admin API or console):
GET {base}/admin/realms/{realm}/admin-events, same paging; needs "Save admin events" on the realm.
Docs: https://www.keycloak.org/docs-api/latest/rest-api/index.html#_realms_admin
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (aware, FETCH_TIMEOUT, TEST_TIMEOUT, CachedToken, ok, parse_ts, probe,
                           require_http_url)

logger = logging.getLogger(__name__)

VENDOR = "Keycloak"
_LOCKOUT_ERRORS = {"user_temporarily_disabled", "user_disabled"}
_PAGE = 100


class KeycloakAdapter(SiemAdapter):
    provider = "keycloak"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tokens = CachedToken(self._fetch_token)

    def _base(self) -> str:
        return require_http_url(self.console_url, "Keycloak base URL")

    def _realm(self) -> str:
        realm = (self.config.get("realm") or "").strip()
        if not realm:
            raise ValueError("Keycloak realm missing")
        return quote(realm, safe="")

    def _fetch_token(self):
        cid, secret = self.credentials.get("client_id"), self.credentials.get("client_secret")
        if not (cid and secret):
            raise RuntimeError("Keycloak client id / secret missing")
        resp = requests.post(f"{self._base()}/realms/{self._realm()}/protocol/openid-connect/token",
                             data={"grant_type": "client_credentials", "client_id": cid,
                                   "client_secret": secret},
                             verify=self.verify_ssl, timeout=TEST_TIMEOUT)
        body = ok(VENDOR, resp, "token request").json()
        return body.get("access_token"), body.get("expires_in", 300)

    def _admin_get(self, path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        url = f"{self._base()}/admin/realms/{self._realm()}{path}"
        for force in (False, True):
            resp = requests.get(url, params=params, verify=self.verify_ssl, timeout=FETCH_TIMEOUT,
                                headers={"Authorization": f"Bearer {self._tokens.get(force=force)}"})
            if resp.status_code != 401:
                break
        return resp

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: ok(VENDOR, self._admin_get("/events", {"max": 1}), "event read"))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        page = max(1, min(limit, _PAGE))
        params: Dict[str, Any] = {"max": page}
        if since:
            params["dateFrom"] = since.strftime("%Y-%m-%d")  # day granularity; filtered precisely below
        self.read_notes: Dict[str, str] = {}
        events = [_to_event(r) for r in self._rows("/events", params, page, limit, "event read")]
        try:  # optional: admin-event saving may be off, or the role may lack it; the login events still sync
            admin = self._rows("/admin-events", params, page, limit - len(events), "admin event read")
            events.extend(_admin_to_event(r) for r in admin)
            self.read_notes["admin events"] = f"{len(admin)} read"
        except Exception as exc:  # noqa: BLE001
            logger.warning("Keycloak admin events not read: %s", exc)
            self.read_notes["admin events"] = f"not read: {str(exc)[:200]}"
        if since:
            events = [e for e in events if e.timestamp >= aware(since)]
        return events[:limit]

    def _rows(self, path: str, params: Dict[str, Any], page: int, limit: int, action: str) -> List[Dict[str, Any]]:
        """Every page of a realm event list (first / max offset paging) up to `limit` rows."""
        rows: List[Dict[str, Any]] = []
        while len(rows) < limit:
            body = ok(VENDOR, self._admin_get(path, {**params, "first": len(rows)}), action).json()
            batch = [r for r in body if isinstance(r, dict)] if isinstance(body, list) else []
            rows.extend(batch)
            if len(batch) < page:
                break
        return rows[:limit]


def _to_event(row: Dict[str, Any]) -> SecurityEvent:
    etype = row.get("type") or "keycloak_event"
    error = row.get("error")
    severity = "medium" if error in _LOCKOUT_ERRORS else "low" if error or etype.endswith("_ERROR") else "info"
    who = (row.get("details") or {}).get("username") or row.get("userId") or "unknown"
    return SecurityEvent(
        source_event_id=str(row.get("id") or f"{row.get('time')}-{row.get('userId')}-{etype}"),
        timestamp=parse_ts(row.get("time")),
        severity=severity,
        rule_name=etype,
        affected_ip=row.get("ipAddress"),
        message=f"{who} — {etype}{f' ({error})' if error else ''}",
        raw=row,
        user=None if who == "unknown" else who,
    )


def _admin_to_event(row: Dict[str, Any]) -> SecurityEvent:
    """An AdminEventRepresentation. A role granted to someone (a role-mapping CREATE) is a privilege change. The
    changed object's JSON (`representation`) is not kept: it can hold the person's details or a credential."""
    op, rtype = row.get("operationType") or "ACTION", row.get("resourceType") or "RESOURCE"
    auth = row.get("authDetails") if isinstance(row.get("authDetails"), dict) else {}
    error = row.get("error")
    grant = op == "CREATE" and "ROLE_MAPPING" in rtype
    return SecurityEvent(
        source_event_id=str(row.get("id") or f"admin-{row.get('time')}-{op}-{row.get('resourcePath')}"),
        timestamp=parse_ts(row.get("time")),
        severity="low" if error else "medium" if grant else "info",
        rule_name=f"ADMIN_{rtype}_{op}",
        affected_ip=auth.get("ipAddress"),
        message=f"admin {op.lower()} {rtype.lower()} {row.get('resourcePath') or ''}".strip()
                + (f" ({error})" if error else ""),
        raw={k: v for k, v in row.items() if k != "representation"},
        user=auth.get("userId"),
        privileged=True if grant and not error else None,
    )


KEYCLOAK_FIELDS = [
    ProviderField(key="console_url", label="Keycloak base URL", kind="url", required=True,
                  is_credential=False, placeholder="https://sso.bank.local",
                  help_text="Server root (add /auth for Keycloak 16 and older)."),
    ProviderField(key="realm", label="Realm", kind="text", required=True, is_credential=False),
    ProviderField(key="client_id", label="Client ID", kind="text", required=True,
                  help_text="Confidential client with service accounts enabled."),
    ProviderField(key="client_secret", label="Client secret", kind="password", required=True),
]

META = ProviderMeta(
    provider="keycloak",
    label="Keycloak",
    category="identity",
    description="Pull Keycloak realm login events. Login errors and brute-force lockouts surface as "
                "identity-risk evidence. Needs the view-events role and event saving on the realm.",
    auth_method="client_credentials",
    fields=KEYCLOAK_FIELDS,
    adapter_cls=KeycloakAdapter,
    docs_url="https://www.keycloak.org/docs-api/latest/rest-api/index.html#_realms_admin",
)
