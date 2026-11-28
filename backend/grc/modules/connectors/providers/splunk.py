"""Splunk Enterprise / Splunk Cloud adapter — SIEM inbound.

Uses the Splunk REST search API with a saved or ad-hoc SPL query to
pull alerts whose semantics map to "this CVE is being exploited
in your environment right now".

Recommended SPL (configurable per tenant via `provider_config['spl_query']`):

    index=main sourcetype=stash | search "CVE-*"
    | stats latest(_time) as ts, values(cve) as cves, count by host

When the canonical SPL is not configured, defaults to the Enterprise Security
notable events (needs Splunk ES):

    search `notable` | search severity!=informational

Flow: POST /services/search/jobs (exec_mode=blocking, earliest_time=<last sync>)
-> sid; GET /services/search/jobs/{sid}/results?offset=&count= pages the rows;
DELETE the job afterwards.

Auth: API token (Splunk recommends `Authorization: Bearer <token>`)
or username/password. Token preferred.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import epoch, find_cves, first, http_error, parse_ts, sev_word, since_or_default

logger = logging.getLogger(__name__)

_DEFAULT_SPL = "search `notable` | search severity!=informational"
_PAGE = 1000


class SplunkAdapter(SiemAdapter):
    provider = "splunk"

    def _auth_kw(self) -> Dict[str, Any]:
        token = self.credentials.get("api_token")
        if token:
            return {"headers": {"Authorization": f"Bearer {token}"}}
        user, pwd = self.credentials.get("username"), self.credentials.get("password")
        if not (user and pwd):
            raise RuntimeError("Splunk needs an API token or a username and password")
        return {"auth": (user, pwd)}

    def _spl(self, limit: int) -> str:
        spl = (self.config.get("spl_query") or _DEFAULT_SPL).strip()
        if not spl.startswith(("search ", "|")):
            spl = f"search {spl}"  # the jobs API needs an explicit generating command
        return f"{spl} | head {limit}"

    def _call(self, method: str, path: str, *, timeout: int = 60, **kw) -> requests.Response:
        return requests.request(method, f"{self.console_url}{path}", verify=self.verify_ssl,
                                timeout=timeout, **self._auth_kw(), **kw)

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = self._call("GET", "/services/server/info", params={"output_mode": "json"}, timeout=20)
            if resp.status_code != 200:
                return ConnectionTestResult(success=False, message=str(http_error("Splunk", resp)))
            content = ((resp.json() or {}).get("entry") or [{}])[0].get("content") or {}
            return ConnectionTestResult(success=True, message="Connected to Splunk.",
                                        server_version=content.get("version"),
                                        details={"build": content.get("build")})
        except Exception as exc:
            logger.warning("Splunk test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        # exec_mode=blocking returns the sid once the job is done; results are then paged
        # with offset/count (GET /services/search/jobs/{sid}/results).
        limit = max(1, limit)
        resp = self._call("POST", "/services/search/jobs", timeout=300,
                          data={"search": self._spl(limit), "exec_mode": "blocking", "output_mode": "json",
                                "earliest_time": int(epoch(since_or_default(since))), "latest_time": "now"})
        if resp.status_code not in (200, 201):
            raise http_error("Splunk search job", resp)
        sid = (resp.json() or {}).get("sid")
        if not sid:
            raise RuntimeError("Splunk search job response had no sid")
        rows: List[Dict[str, Any]] = []
        try:
            while len(rows) < limit:
                count = min(_PAGE, limit - len(rows))
                page = self._call("GET", f"/services/search/jobs/{quote(sid, safe='')}/results",
                                  params={"output_mode": "json", "offset": len(rows), "count": count})
                if page.status_code != 200:
                    raise http_error("Splunk search results", page)
                batch = [r for r in (page.json() or {}).get("results") or [] if isinstance(r, dict)]
                rows.extend(batch)
                if len(batch) < count:
                    break
        finally:
            try:
                self._call("DELETE", f"/services/search/jobs/{quote(sid, safe='')}", timeout=15)
            except Exception:  # noqa: BLE001 — finished jobs expire on their own (ttl)
                logger.debug("Splunk job delete failed")
        return [_row_to_event(r) for r in rows[:limit]]


def _row_to_event(row: Dict[str, Any]) -> SecurityEvent:
    ts = parse_ts(row.get("_time"))  # REST results carry _time as ISO-8601 (epoch for some exports)
    return SecurityEvent(
        source_event_id=str(row.get("event_id") or row.get("_cd") or ts.isoformat()),
        timestamp=ts,
        severity=sev_word(row.get("severity") or row.get("urgency")),
        rule_name=row.get("rule_name") or row.get("search_name") or row.get("source") or "splunk_event",
        cve_ids=find_cves(row.get("cve"), row.get("cves"), row.get("CVE"), row.get("rule_name")),
        affected_host=first(row.get("dest") or row.get("host")),
        affected_ip=first(row.get("src_ip") or row.get("src")),  # CIM source address
        message=row.get("_raw") or row.get("message"),
        user=first(row.get("user")),
        raw=row,
    )


META = ProviderMeta(
    provider="splunk",
    label="Splunk",
    category="siem",
    description="Pull notable alerts and CVE-tagged events from Splunk Enterprise or Splunk Cloud. Active-exploitation signals enrich vuln priority.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Splunk REST URL", kind="url",
                      placeholder="https://splunk.example.com:8089",
                      help_text="Splunk management port (default 8089).",
                      is_credential=False),
        ProviderField(key="api_token", label="API token (preferred)",
                      kind="password", required=False,
                      help_text="HEC or REST API token. Leave blank to use username/password."),
        ProviderField(key="username", label="Username (fallback)",
                      kind="text", required=False),
        ProviderField(key="password", label="Password (fallback)",
                      kind="password", required=False),
        ProviderField(key="spl_query", label="SPL query",
                      kind="textarea", required=False,
                      placeholder="search `notable` | search severity!=informational",
                      help_text="SPL that returns the events to ingest. Each row is one event.",
                      is_credential=False),
    ],
    adapter_cls=SplunkAdapter,
    docs_url="https://docs.splunk.com/Documentation/Splunk/latest/RESTREF",
)
