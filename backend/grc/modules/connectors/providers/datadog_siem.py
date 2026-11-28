"""Datadog Cloud SIEM adapter — SIEM inbound.

Pulls security signals through the Security Monitoring API:

    POST https://api.{site}/api/v2/security_monitoring/signals/search
         {"filter": {"from", "to", "query"}, "page": {"limit", "cursor"}, "sort": "-timestamp"}

Pages follow `meta.page.after` (sent back as `page.cursor`) until no cursor is returned.
Auth: `DD-API-KEY` + `DD-APPLICATION-KEY` headers; the application key's user (or its
scopes) needs `security_monitoring_signals_read`.
Docs: https://docs.datadoghq.com/api/latest/security-monitoring/#get-a-list-of-security-signals
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import find_cves, first, http_error, iso_z, parse_ts, require, sev_word, since_or_default

logger = logging.getLogger(__name__)

VENDOR = "Datadog"
SITES = ["datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com", "datadoghq.eu",
         "ap1.datadoghq.com", "ap2.datadoghq.com", "ddog-gov.com"]
_PAGE = 1000  # documented page[limit] maximum


class DatadogSiemAdapter(SiemAdapter):
    provider = "datadog_siem"

    def _url(self) -> str:
        site = (self.config.get("site") or "datadoghq.com").strip().lower()
        if site not in SITES:
            raise RuntimeError(f"Unknown Datadog site {site!r}")
        return f"https://api.{site}/api/v2/security_monitoring/signals/search"

    def _headers(self) -> Dict[str, str]:
        api_key, app_key = require(self.credentials, VENDOR, "api_key", "application_key")
        return {"DD-API-KEY": api_key, "DD-APPLICATION-KEY": app_key,
                "Accept": "application/json", "Content-Type": "application/json"}

    def _search(self, start: datetime, limit: int, cursor: Optional[str]) -> Dict[str, Any]:
        flt: Dict[str, Any] = {"from": iso_z(start), "to": iso_z(datetime.now(timezone.utc))}
        query = (self.config.get("query") or "").strip()
        if query:
            flt["query"] = query
        page: Dict[str, Any] = {"limit": limit}
        if cursor:
            page["cursor"] = cursor
        resp = requests.post(self._url(), headers=self._headers(), verify=self.verify_ssl, timeout=60,
                             json={"filter": flt, "page": page, "sort": "-timestamp"})
        if resp.status_code != 200:
            raise http_error(f"{VENDOR} signals search", resp)
        return resp.json() or {}

    def test_connection(self) -> ConnectionTestResult:
        try:
            self._search(datetime.now(timezone.utc) - timedelta(hours=1), 1, None)
            return ConnectionTestResult(success=True, message="Connected to Datadog Cloud SIEM.")
        except Exception as exc:
            logger.warning("Datadog test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        start, limit = since_or_default(since), max(1, limit)
        rows: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        while len(rows) < limit:
            body = self._search(start, min(_PAGE, limit - len(rows)), cursor)
            batch = [d for d in body.get("data") or [] if isinstance(d, dict)]
            rows.extend(batch)
            cursor = ((body.get("meta") or {}).get("page") or {}).get("after")
            if not batch or not cursor:
                break
        return [_signal_to_event(r) for r in rows[:limit]]


def _tag(tags: List[Any], key: str) -> Optional[str]:
    for t in tags:
        if isinstance(t, str) and t.startswith(f"{key}:"):
            return t.split(":", 1)[1]
    return None


def _signal_to_event(sig: Dict[str, Any]) -> SecurityEvent:
    attrs = sig.get("attributes") or {}
    custom = attrs.get("custom") or attrs.get("attributes") or {}  # schema name `custom`; some payloads nest `attributes`
    tags = attrs.get("tags") or []
    rule = ((custom.get("workflow") or {}).get("rule") or {}).get("name")
    title = custom.get("title") or rule or attrs.get("message")
    usr = custom.get("usr") or {}
    return SecurityEvent(
        source_event_id=str(sig.get("id")),
        timestamp=parse_ts(attrs.get("timestamp")),
        severity=sev_word(custom.get("status") or _tag(tags, "status")),
        rule_name=title or "datadog_signal",
        cve_ids=find_cves(title, attrs.get("message"), tags),
        affected_host=first(custom.get("host") or _tag(tags, "host")),
        affected_ip=first(((custom.get("network") or {}).get("client") or {}).get("ip")),
        user=(usr.get("email") or usr.get("name") or usr.get("id")) if isinstance(usr, dict) else None,
        message=attrs.get("message"),
        raw=sig,
    )


META = ProviderMeta(
    provider="datadog_siem",
    label="Datadog Cloud SIEM",
    category="siem",
    description="Pull Datadog Cloud SIEM security signals. CVE-tagged and high-severity signals surface as active-exploitation signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="site", label="Datadog site", kind="select", is_credential=False,
                      options=[{"value": s, "label": s} for s in SITES],
                      help_text="The site your organisation is on (the host you sign in to, without app.)."),
        ProviderField(key="api_key", label="API key", kind="password",
                      help_text="Organization Settings → API Keys."),
        ProviderField(key="application_key", label="Application key", kind="password",
                      help_text="Organization Settings → Application Keys. Needs security_monitoring_signals_read."),
        ProviderField(key="query", label="Signal query", kind="text", required=False, is_credential=False,
                      placeholder="status:(high OR critical)",
                      help_text="Optional Datadog search query to narrow the signals pulled."),
    ],
    adapter_cls=DatadogSiemAdapter,
    docs_url="https://docs.datadoghq.com/api/latest/security-monitoring/#get-a-list-of-security-signals",
)
