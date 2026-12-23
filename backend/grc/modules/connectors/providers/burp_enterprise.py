"""Burp Suite Enterprise / DAST adapter — web pen-test inbound.

Pulls issues Burp reported with CERTAIN confidence (Burp confirmed the
behaviour, e.g. an out-of-band interaction or a reflected payload) at high or
medium severity from each site's newest succeeded scan, and maps each to an
ExploitConfirmation, the same signal the other pen-test adapters feed. Every sync
reads them all: a site's newest scan is its whole open set, so an issue a later
scan no longer reports stops counting on the asset.

Auth: an API user's key in the `Authorization` header of POST {url}/graphql/v1.
Queries used: scans (succeeded, newest first, every page by offset) and scan(id){issues} (every page) of each
site's newest scan; a scan that ended since the last sync has each issue with every documented Issue / IssueType
field and its evidence (request / response segments, HTTP
interactions, descriptive evidence) and tickets; an older Burp that rejects a field steps down a selection.
Docs: https://portswigger.net/burp/documentation/enterprise/api-documentation/graphql-api
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (aware, FETCH_TIMEOUT, cves_in, cwe_in, finding_of, finding_severity, host_of, note_read,
                           ok, parse_ts, plain_text, probe, require_http_url)

logger = logging.getLogger(__name__)

VENDOR = "Burp Suite Enterprise"
_SCAN_PAGE = 100
_ISSUE_PAGE = 500
CONFIRMED_SEVERITIES = {"high", "medium"}

SCANS_Q = """query Scans($limit: Int!, $offset: Int) {
  scans(offset: $offset, limit: $limit, scan_status: [succeeded], sort_column: end, sort_order: desc) {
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
# Evidence union + segment union (portswigger.net/burp/extensibility/dast/graphql-api/issue.html), tickets and the
# extension / BCheck that raised it.
_SEG = "{ ... on DataSegment { data_html } ... on HighlightSegment { highlight_html } ... on SnipSegment { snip_length } }"
ISSUES_EVIDENCE_Q = ISSUES_FULL_Q.replace(
    "accepted_risk description_html remediation_html fingerprint\n",
    "accepted_risk description_html remediation_html fingerprint\n"
    "      evidence { ... on Request { request_index request_count request_segments " + _SEG + " }"
    " ... on Response { response_index response_count response_segments " + _SEG + " }"
    " ... on HttpInteraction { title description_html request " + _SEG + " response " + _SEG + " }"
    " ... on DescriptiveEvidence { title description_html } }\n"
    "      tickets { link_id link_url date_added } generated_by_extension { name } generated_by_bcheck { name }\n")
_ISSUE_QUERIES = (ISSUES_EVIDENCE_Q, ISSUES_FULL_Q, ISSUES_Q)  # richest first; an older Burp steps down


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
        tier = getattr(self, "_issue_tier", 0)
        while tier < len(_ISSUE_QUERIES) - 1:
            try:
                return self._gql(_ISSUE_QUERIES[tier], variables)
            except RuntimeError as exc:
                if "GraphQL error" not in str(exc):
                    raise
                tier = self._issue_tier = tier + 1  # this Burp lacks a newer field: a smaller selection from now on
                note_read(self, "issue fields", f"not read: {'evidence / tickets' if tier == 1 else 'newer Issue fields'}"
                                                f" (this Burp's schema rejects them: {str(exc)[:150]})")
        return self._gql(_ISSUE_QUERIES[-1], variables)

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: {"scans_visible": len(self._gql(SCANS_Q, {"limit": 1}).get("scans") or [])})

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        since = aware(since)
        self.open_scope = None
        out: List[ExploitConfirmation] = []
        for scan in self._newest_scans():
            ended = parse_ts(scan.get("end"))
            old = since and ended < since  # its issues were read in full by an earlier sync
            start = 0
            while True:  # issues(start, count) paging, every page
                variables = {"id": scan["id"], "start": start, "count": _ISSUE_PAGE}
                issues = ((self._gql(ISSUES_Q, variables) if old else self._issues(variables))
                          .get("scan") or {}).get("issues") or []
                for i in issues:
                    if i.get("confidence") == "certain" and i.get("severity") in CONFIRMED_SEVERITIES:
                        out.append(_to_confirmation(i, scan, ended))
                        if len(out) >= limit:
                            return out
                if len(issues) < _ISSUE_PAGE:
                    break
                start += _ISSUE_PAGE
        self.open_scope = "all"  # every site's newest scan was read
        return out

    def _newest_scans(self) -> List[Dict[str, Any]]:
        """The newest succeeded scan of each site (scans come newest first)."""
        newest: Dict[str, Dict[str, Any]] = {}
        offset = 0
        while True:
            scans = self._gql(SCANS_Q, {"limit": _SCAN_PAGE, "offset": offset}).get("scans") or []
            for scan in scans:
                newest.setdefault(scan.get("site_name") or str(scan.get("id")), scan)
            if len(scans) < _SCAN_PAGE:
                return list(newest.values())
            offset += _SCAN_PAGE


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
        finding=_finding(i),
    )


def _evidence_text(evidence: Any) -> str:
    """The issue's evidence items as text: titles, descriptions, then request / response segment data."""
    def segs(items):
        return "".join(plain_text(x.get("data_html") or x.get("highlight_html"), 2000) or ""
                       for x in items or [] if isinstance(x, dict))
    parts = []
    for e in evidence or []:
        if not isinstance(e, dict):
            continue
        parts += [x for x in (e.get("title"), plain_text(e.get("description_html"), 1000)) if x]
        for k in ("request_segments", "request", "response_segments", "response"):
            if e.get(k):
                parts.append(f"{k.split('_')[0].title()}: {segs(e[k])}")
    return "\n".join(parts)[:4000]


def _finding(i: Dict[str, Any]) -> Dict[str, Any]:
    """Issue + IssueType -> the register's columns (CWE from vulnerability_classifications_html)."""
    t = i.get("issue_type") or {}
    refs = plain_text(t.get("references_html"), 1500)
    fix = plain_text(i.get("remediation_html") or t.get("remediation_html"))
    return finding_of(title=t.get("name"), description=plain_text(i.get("description_html") or t.get("description_html")),
                      recommendation="\n".join(x for x in (fix, f"References: {refs}" if refs else None) if x) or None,
                      cwe=cwe_in(t.get("vulnerability_classifications_html")),
                      url=f"{i.get('origin') or ''}{i.get('path') or ''}" or None,
                      evidence=_evidence_text(i.get("evidence")) or None)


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
