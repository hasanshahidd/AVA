"""Elastic Security adapter — SIEM inbound.

Pulls open detection alerts through the Kibana Detection Engine API:

    POST {kibana}/api/detection_engine/signals/search   (Elasticsearch query DSL)

Alerts from Elastic Defend (endpoint) land in the same index, so this also
covers Elastic's EDR. Auth: an Elasticsearch API key (the base64 "Encoded"
value Kibana shows on creation), sent as `Authorization: ApiKey <key>`. The
key's role needs read on the `.alerts-security.alerts-<space>` index.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._common import find_cves, first, http_error, iso_z, parse_ts, sev_word

logger = logging.getLogger(__name__)

_PAGE = 500


def _get(src: Dict[str, Any], path: str) -> Any:
    """Alert docs come back flattened ('kibana.alert.severity') or nested; read either."""
    if path in src:
        return src[path]
    cur: Any = src
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


class ElasticSecurityAdapter(SiemAdapter):
    provider = "elastic_security"

    def _headers(self) -> Dict[str, str]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError("Elastic Security is missing api_key")
        return {"Authorization": f"ApiKey {key}", "kbn-xsrf": "true",
                "Content-Type": "application/json", "Accept": "application/json"}

    def _space_prefix(self) -> str:
        space = (self.config.get("space_id") or "").strip()
        return f"/s/{space}" if space and space != "default" else ""

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = requests.get(f"{self.console_url}/api/status", headers=self._headers(),
                                verify=self.verify_ssl, timeout=20)
            if resp.status_code == 200:
                version = ((resp.json() or {}).get("version") or {}).get("number")
                return ConnectionTestResult(success=True, message="Connected to Kibana / Elastic Security.",
                                            server_version=version)
            return ConnectionTestResult(success=False, message=str(http_error("Kibana", resp)))
        except Exception as exc:
            logger.warning("Elastic test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        filters: List[Dict[str, Any]] = [{"term": {"kibana.alert.workflow_status": "open"}}]
        if since:
            filters.append({"range": {"@timestamp": {"gt": iso_z(since)}}})
        url = f"{self.console_url}{self._space_prefix()}/api/detection_engine/signals/search"
        limit = max(1, limit)
        hits: List[Dict[str, Any]] = []
        seen: set = set()
        upper: Optional[str] = None
        while len(hits) < limit:
            # The signals search body takes query/size/sort but no from/search_after, so pages
            # walk back in time: the next page is @timestamp <= the oldest seen, de-duplicated by _id.
            # shortcut: more than one page of alerts sharing one exact timestamp stops the walk there.
            page_filters = filters + ([{"range": {"@timestamp": {"lte": upper}}}] if upper else [])
            size = min(_PAGE, limit - len(hits))
            resp = requests.post(url, headers=self._headers(), verify=self.verify_ssl, timeout=60,
                                 json={"size": size, "sort": [{"@timestamp": {"order": "desc"}}],
                                       "query": {"bool": {"filter": page_filters}}})
            if resp.status_code != 200:
                raise http_error("Elastic detection alerts search", resp)
            batch = ((resp.json() or {}).get("hits") or {}).get("hits") or []
            fresh = [h for h in batch if h.get("_id") not in seen]
            seen.update(h.get("_id") for h in fresh)
            hits.extend(fresh)
            upper = _get(batch[-1].get("_source") or {}, "@timestamp") if batch else None
            if not fresh or len(batch) < size or not upper:
                break
        return [_hit_to_event(h) for h in hits[:limit]]


def _hit_to_event(hit: Dict[str, Any]) -> SecurityEvent:
    src = hit.get("_source") or {}
    rule = _get(src, "kibana.alert.rule.name") or _get(src, "signal.rule.name")
    reason = _get(src, "kibana.alert.reason")
    return SecurityEvent(
        source_event_id=str(hit.get("_id")),
        timestamp=parse_ts(_get(src, "@timestamp")),
        severity=sev_word(_get(src, "kibana.alert.severity") or _get(src, "signal.rule.severity")),
        rule_name=rule or "elastic_alert",
        cve_ids=find_cves(_get(src, "vulnerability.id"), rule, reason),
        affected_host=first(_get(src, "host.name") or _get(src, "host.hostname")),
        affected_ip=first(_get(src, "source.ip")),  # ECS source address (host.ip is the host itself)
        user=first(_get(src, "user.name")),
        message=reason,
        raw=hit,
    )


META = ProviderMeta(
    provider="elastic_security",
    label="Elastic Security",
    category="siem",
    description="Pull open detection alerts (SIEM rules and Elastic Defend) from Kibana. CVE-tagged and high-severity alerts surface as active-exploitation signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Kibana URL", kind="url", is_credential=False,
                      placeholder="https://kibana.example.com:5601"),
        ProviderField(key="api_key", label="API key (encoded)", kind="password",
                      help_text="Base64 'Encoded' API key from Stack Management → API keys."),
        ProviderField(key="space_id", label="Kibana space", kind="text", required=False,
                      is_credential=False, placeholder="default"),
    ],
    adapter_cls=ElasticSecurityAdapter,
    docs_url="https://www.elastic.co/guide/en/security/current/signals-api-overview.html",
)
