"""Burp Suite Enterprise / DAST adapter — web pen-test inbound.

Pulls issues Burp reported with CERTAIN confidence (Burp confirmed the
behaviour, e.g. an out-of-band interaction or a reflected payload) at high or
medium severity from recently completed scans, and maps each to an
ExploitConfirmation, the same signal the other pen-test adapters feed.

Auth: an API user's key in the `Authorization` header of POST {url}/graphql/v1.
Queries used: scans (succeeded, newest first) and scan(id){issues}.
Docs: https://portswigger.net/burp/documentation/enterprise/api-documentation/graphql-api
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import aware, FETCH_TIMEOUT, cves_in, finding_severity, host_of, ok, parse_ts, probe, require_http_url

logger = logging.getLogger(__name__)

VENDOR = "Burp Suite Enterprise"
_MAX_SCANS = 25
_ISSUE_PAGE = 500
_MAX_ISSUES = 20000  # per scan
CONFIRMED_SEVERITIES = {"high", "medium"}

SCANS_Q = """query Scans($limit: Int!) {
  scans(offset: 0, limit: $limit, scan_status: [succeeded], sort_column: end, sort_order: desc) {
    id site_name end status
  }
}"""
ISSUES_Q = """query Issues($id: ID!, $start: Int!, $count: Int!) {
  scan(id: $id) {
    id
    issues(start: $start, count: $count) {
      serial_number severity confidence origin path novelty
      issue_type { name type_index }
    }
  }
}"""
# Every documented scalar of Issue / IssueType (portswigger.net/burp/extensibility/enterprise/graphql-api/
# issue.html). An older Burp that lacks one rejects the query, so the base ISSUES_Q is the fallback.
ISSUES_FULL_Q = ISSUES_Q.replace(
    "serial_number severity confidence origin path novelty\n      issue_type { name type_index }",
    "serial_number severity original_severity confidence original_confidence origin path novelty\n"
    "      accepted_risk description_html remediation_html fingerprint\n"
    "      issue_type { name type_index description_html remediation_html references_html "
    "vulnerability_classifications_html }")


class BurpEnterpriseAdapter(PenTestAdapter):
    provider = "burp_enterprise"

    def _gql(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError("Burp Suite Enterprise API key missing")
        base = require_http_url(self.console_url, "Burp Suite Enterprise URL")
        resp = requests.post(f"{base}/graphql/v1", json={"query": query, "variables": variables},
                             headers={"Authorization": key}, verify=self.verify_ssl, timeout=FETCH_TIMEOUT)
        body = ok(VENDOR, resp, "GraphQL query").json() or {}
        if body.get("errors"):
            raise RuntimeError(f"Burp GraphQL error: {str(body['errors'][0].get('message'))[:200]}")
        return body.get("data") or {}

    def _issues(self, variables: Dict[str, Any]) -> Dict[str, Any]:
        if not getattr(self, "_base_issues", False):
            try:
                return self._gql(ISSUES_FULL_Q, variables)
            except RuntimeError as exc:
                if "GraphQL error" not in str(exc):
                    raise
                self._base_issues = True  # this Burp lacks a newer field: the base selection from now on
        return self._gql(ISSUES_Q, variables)

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: {"scans_visible": len(self._gql(SCANS_Q, {"limit": 1}).get("scans") or [])})

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        since = aware(since)
        out: List[ExploitConfirmation] = []
        for scan in self._gql(SCANS_Q, {"limit": _MAX_SCANS}).get("scans") or []:
            ended = parse_ts(scan.get("end"))
            if since and ended < since:
                break  # newest first — the rest were pulled by an earlier sync
            for start in range(0, _MAX_ISSUES, _ISSUE_PAGE):  # issues(start, count) paging
                issues = (self._issues({"id": scan["id"], "start": start, "count": _ISSUE_PAGE})
                          .get("scan") or {}).get("issues") or []
                for i in issues:
                    if i.get("confidence") == "certain" and i.get("severity") in CONFIRMED_SEVERITIES:
                        out.append(_to_confirmation(i, scan, ended))
                        if len(out) >= limit:
                            return out
                if len(issues) < _ISSUE_PAGE:
                    break
        return out


def _to_confirmation(i: Dict[str, Any], scan: Dict[str, Any], ended: datetime) -> ExploitConfirmation:
    name = (i.get("issue_type") or {}).get("name")
    return ExploitConfirmation(
        source_id=f"{scan.get('id')}:{i.get('serial_number')}",
        timestamp=ended,
        cve_ids=cves_in(name),
        target_host=host_of(i.get("origin")),
        exploit_name=name,
        payload=f"{i.get('origin') or ''}{i.get('path') or ''}" or None,
        raw={"issue": i, "scan_id": scan.get("id"), "site": scan.get("site_name")},
        severity=finding_severity(i.get("severity")),  # info | low | medium | high
    )


META = ProviderMeta(
    provider="burp_enterprise",
    label="Burp Suite Enterprise",
    category="pentest",
    description="Pull high/medium web issues Burp Suite Enterprise (DAST) confirmed with certain "
                "confidence. Confirmed issues boost the linked vulnerabilities' priority.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Burp Enterprise URL", kind="url", required=True,
                      is_credential=False, placeholder="https://burp.bank.local:8443"),
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="Key of an API user (Team → Add user → API key login)."),
    ],
    adapter_cls=BurpEnterpriseAdapter,
    docs_url="https://portswigger.net/burp/documentation/enterprise/api-documentation/graphql-api",
)
