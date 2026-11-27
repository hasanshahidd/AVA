"""Wazuh adapter — SIEM inbound.

Wazuh 4.x splits two APIs:
  * the manager API (:55000, JWT from /security/user/authenticate), used by
    test_connection to prove the manager credentials;
  * the Wazuh indexer (OpenSearch, :9200, HTTP basic), where alerts actually
    live in the `wazuh-alerts-*` indices. The manager API has NO alerts
    endpoint, so events are pulled with an indexer `_search`.

Only alerts at or above `min_rule_level` (default 7) are pulled; vulnerability
detector alerts carry their CVE in `data.vulnerability.cve`.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import find_cves

logger = logging.getLogger(__name__)


class WazuhAdapter(SiemAdapter):
    provider = "wazuh"

    def _token(self) -> str:
        token = self.oauth_tokens.get("jwt")
        if token:
            return token
        user = self.credentials.get("username") or "wazuh"
        pwd = self.credentials.get("password")
        if not pwd:
            raise RuntimeError("Wazuh credentials missing password")
        resp = requests.post(
            f"{self.console_url}/security/user/authenticate",
            auth=(user, pwd),
            verify=self.verify_ssl,
            timeout=20,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Wazuh auth failed ({resp.status_code}): {resp.text[:200]}"
            )
        token = resp.json().get("data", {}).get("token")
        if not token:
            raise RuntimeError("Wazuh auth returned no token")
        self.oauth_tokens["jwt"] = token
        return token

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self._token()}"}

    def test_connection(self) -> ConnectionTestResult:
        self.oauth_tokens.pop("jwt", None)  # manager JWTs expire in 15 min; never reuse a stored one
        try:
            resp = requests.get(
                f"{self.console_url}/",
                headers=self._headers(),
                verify=self.verify_ssl,
                timeout=20,
            )
            if resp.status_code == 200:
                api_version = (resp.json().get("data") or {}).get("api_version")
                # Alerts come from the indexer, so prove that login too.
                url, auth = self._indexer()
                idx = requests.get(f"{url}/", auth=auth, verify=self.verify_ssl, timeout=20)
                if idx.status_code != 200:
                    return ConnectionTestResult(
                        success=False,
                        message=f"Wazuh manager OK, but the indexer returned {idx.status_code}.",
                    )
                return ConnectionTestResult(
                    success=True,
                    message="Wazuh manager and indexer reachable.",
                    server_version=str(api_version) if api_version else None,
                )
            return ConnectionTestResult(
                success=False,
                message=f"Wazuh returned {resp.status_code}: {resp.text[:200]}",
            )
        except Exception as exc:
            return ConnectionTestResult(success=False, message=str(exc))

    def _indexer(self):
        url = (self.config.get("indexer_url") or "").rstrip("/")
        pwd = self.credentials.get("indexer_password")
        if not url or not pwd:
            raise RuntimeError("Wazuh indexer URL and password are required to pull alerts")
        return url, (self.credentials.get("indexer_username") or "admin", pwd)

    def fetch_events(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[SecurityEvent]:
        url, auth = self._indexer()
        try:
            min_level = int(self.config.get("min_rule_level") or 7)
        except (TypeError, ValueError):
            min_level = 7
        filters: List[Dict[str, Any]] = [{"range": {"rule.level": {"gte": min_level}}}]
        if since:
            filters.append({"range": {"timestamp": {"gt": since.isoformat()}}})
        body = {"size": max(1, min(limit, 1000)),
                "sort": [{"timestamp": {"order": "desc"}}],
                "query": {"bool": {"filter": filters}}}
        resp = requests.post(
            f"{url}/wazuh-alerts-*/_search",
            auth=auth,
            json=body,
            verify=self.verify_ssl,
            timeout=60,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Wazuh indexer search failed ({resp.status_code}): {resp.text[:200]}"
            )
        hits = ((resp.json() or {}).get("hits") or {}).get("hits") or []
        events: List[SecurityEvent] = []
        for hit in hits:
            it = hit.get("_source") or {}
            rule = it.get("rule") or {}
            vuln = (it.get("data") or {}).get("vulnerability") or {}
            agent = it.get("agent") or {}
            events.append(SecurityEvent(
                source_event_id=str(it.get("id") or hit.get("_id")),
                timestamp=_parse_ts(it.get("timestamp")),
                severity=_sev_from_level(rule.get("level")),
                rule_name=rule.get("description") or "wazuh_alert",
                cve_ids=find_cves(vuln.get("cve"), rule.get("description")),
                affected_host=agent.get("name"),
                affected_ip=agent.get("ip"),
                message=it.get("full_log") or rule.get("description"),
                raw=it,
            ))
        return events


def _sev_from_level(level: Any) -> str:
    try:
        lvl = int(level)
    except Exception:
        return "info"
    if lvl >= 13: return "critical"
    if lvl >= 10: return "high"
    if lvl >= 7:  return "medium"
    if lvl >= 4:  return "low"
    return "info"


def _parse_ts(value: Any) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return datetime.now(timezone.utc)


META = ProviderMeta(
    provider="wazuh",
    label="Wazuh",
    category="siem",
    description="Open-source XDR/SIEM. Pull alerts and correlate active exploitation against vulnerabilities.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Wazuh API URL",
                      kind="url", placeholder="https://wazuh.example.com:55000",
                      is_credential=False),
        ProviderField(key="username", label="Username",
                      kind="text", required=False, placeholder="wazuh"),
        ProviderField(key="password", label="Password",
                      kind="password", required=True),
        ProviderField(key="indexer_url", label="Wazuh indexer URL",
                      kind="url", placeholder="https://wazuh-indexer.example.com:9200",
                      help_text="Alerts are stored in the indexer (wazuh-alerts-*), not the manager API.",
                      is_credential=False),
        ProviderField(key="indexer_username", label="Indexer username",
                      kind="text", required=False, placeholder="admin"),
        ProviderField(key="indexer_password", label="Indexer password",
                      kind="password", required=True),
        ProviderField(key="min_rule_level", label="Minimum rule level",
                      kind="text", required=False, placeholder="7",
                      help_text="Only alerts at or above this Wazuh rule level are pulled.",
                      is_credential=False),
    ],
    adapter_cls=WazuhAdapter,
    docs_url="https://documentation.wazuh.com/current/user-manual/api/reference.html",
)
