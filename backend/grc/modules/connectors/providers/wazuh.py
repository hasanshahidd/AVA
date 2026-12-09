"""Wazuh adapter — SIEM inbound.

Wazuh 4.x splits two APIs:
  * the manager API (:55000, JWT from /security/user/authenticate), used by
    test_connection to prove the manager credentials;
  * the Wazuh indexer (OpenSearch, :9200, HTTP basic), where alerts actually
    live in the `wazuh-alerts-*` indices. The manager API has NO alerts
    endpoint, so events are pulled with an indexer `_search`.

Only alerts at or above `min_rule_level` (default 7) are pulled, newest first, paged
with from/size; vulnerability detector alerts carry their CVE in
`data.vulnerability.cve`, network alerts their source address in `data.srcip`.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import find_cves, http_error, iso_z, parse_ts

logger = logging.getLogger(__name__)

_PAGE = 500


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
            filters.append({"range": {"timestamp": {"gt": iso_z(since)}}})
        limit = max(1, limit)
        hits: List[Dict[str, Any]] = []
        while len(hits) < limit:  # from/size paging (OpenSearch _search)
            size = min(_PAGE, limit - len(hits))
            resp = requests.post(
                f"{url}/wazuh-alerts-*/_search",
                auth=auth,
                json={"from": len(hits), "size": size, "sort": [{"timestamp": {"order": "desc"}}],
                      "query": {"bool": {"filter": filters}}},
                verify=self.verify_ssl,
                timeout=60,
            )
            if resp.status_code != 200:
                raise http_error("Wazuh indexer search", resp)
            batch = ((resp.json() or {}).get("hits") or {}).get("hits") or []
            hits.extend(batch)
            if len(batch) < size:
                break
        return [_hit_to_event(h) for h in hits[:limit]]

    # ─── device list: manager API agents + their SCA (CIS) score ──────
    devices_optional = True  # the indexer alerts still sync when the manager user cannot list agents

    def _mget(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Manager API GET; one re-login on 401 (JWTs live 15 minutes)."""
        for attempt in (0, 1):
            resp = requests.get(f"{self.console_url}{path}", headers=self._headers(), params=params,
                                verify=self.verify_ssl, timeout=60)
            if resp.status_code == 401 and attempt == 0:
                self.oauth_tokens.pop("jwt", None)
                continue
            if resp.status_code != 200:
                raise http_error(f"Wazuh GET {path}", resp)
            return resp.json() or {}
        return {}

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        agents: List[Dict[str, Any]] = []
        while len(agents) < limit:
            data = self._mget("/agents", {"limit": _PAGE, "offset": len(agents)}).get("data") or {}
            batch = [a for a in data.get("affected_items") or [] if isinstance(a, dict)]
            agents.extend(batch)
            if len(batch) < _PAGE:
                break
        endpoints = [a for a in agents[:limit] if str(a.get("id")) != "000"]  # 000 = the manager itself
        # SCA is one call per agent; a few in parallel keeps a 5000-agent estate to about a minute.
        with ThreadPoolExecutor(max_workers=_SCA_WORKERS) as pool:
            scores = list(pool.map(lambda a: self._sca(str(a.get("id"))), endpoints))
        return [_agent_to_device({**a, "sca": sca}) for a, sca in zip(endpoints, scores)]

    def _sca(self, agent_id: str) -> Optional[Dict[str, Any]]:
        """The agent's worst SCA policy result (lowest score); None when SCA has not run."""
        try:
            items = (self._mget(f"/sca/{agent_id}").get("data") or {}).get("affected_items") or []
        except Exception:  # noqa: BLE001 - a missing SCA result must not drop the agent
            return None
        scored = [p for p in items if isinstance(p, dict) and p.get("score") is not None]
        if not scored:
            return None
        worst = min(scored, key=lambda p: float(p.get("score") or 0))
        return {"score": worst.get("score"), "name": worst.get("name"), "policy_id": worst.get("policy_id"),
                "pass": worst.get("pass"), "fail": worst.get("fail")}


_SCA_WORKERS = 8
_AGENT_STATUS = {"active": "online", "disconnected": "offline", "never_connected": "missing", "pending": "pending"}


def _agent_to_device(a: Dict[str, Any]) -> EndpointDevice:
    os_ = a.get("os") if isinstance(a.get("os"), dict) else {}
    ip = a.get("ip") if a.get("ip") not in (None, "", "any") else None
    seen = a.get("lastKeepAlive")
    return EndpointDevice(
        device_id=str(a.get("id")), host_name=a.get("name"), ip_address=ip,
        os_name=" ".join(x for x in (os_.get("name"), os_.get("version")) if x) or None,
        agent_status=_AGENT_STATUS.get(str(a.get("status") or "").lower()),
        last_seen=parse_ts(seen) if seen and not str(seen).startswith("9999") else None,
        raw=a)


def _hit_to_event(hit: Dict[str, Any]) -> SecurityEvent:
    it = hit.get("_source") or {}
    rule = it.get("rule") or {}
    data = it.get("data") or {}
    vuln = data.get("vulnerability") or {}
    agent = it.get("agent") or {}
    return SecurityEvent(
        source_event_id=str(it.get("id") or hit.get("_id")),
        timestamp=parse_ts(it.get("timestamp")),
        severity=_sev_from_level(rule.get("level")),
        rule_name=rule.get("description") or "wazuh_alert",
        cve_ids=find_cves(vuln.get("cve"), rule.get("description")),
        affected_host=agent.get("name"),
        affected_ip=data.get("srcip"),  # decoded source address; agent.ip is the host itself, not the source
        message=it.get("full_log") or rule.get("description"),
        user=data.get("srcuser") or data.get("dstuser"),
        raw=it,
    )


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
