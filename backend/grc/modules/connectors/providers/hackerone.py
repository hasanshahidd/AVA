"""HackerOne adapter — bug-bounty / PTaaS inbound.

Pulls a program's triaged and retesting reports — vulnerabilities the HackerOne
triage team reproduced on your assets and not yet resolved — and maps each to an
ExploitConfirmation, the same signal the other pen-test adapters feed. Every sync
reads them all: the list is the whole open set, so a report resolved (or closed
as duplicate / informative / not applicable) since stops counting on the asset.

Auth: HTTP basic with an organisation API token (identifier : token), created in
Organization Settings → API Tokens with access to the program.
Reports: GET https://api.hackerone.com/v1/reports?filter[program][]=<handle>
  &filter[state][]=triaged&…&page[size]=100, JSON:API paging via links.next, every page; then, for a report
with activity since the last sync, GET /v1/reports/{id} for what only the single report carries (attachments, summaries, automated
and custom remediation guidance). People are left off: reporter, collaborators, assignee and the activity
feed (a conversation between named people) are not kept.
Docs: https://api.hackerone.com/customer-resources/#reports-get-all-reports
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (FETCH_TIMEOUT, aware, cves_in, cwe_in, extra_read, finding_of, finding_severity, host_of,
                           note_read, ok, parse_ts, probe, same_origin)

logger = logging.getLogger(__name__)

VENDOR = "HackerOne"
API = "https://api.hackerone.com/v1"
VALIDATED_STATES = ("triaged", "retesting")  # open; resolved / duplicate / informative ... = closed
_PEOPLE = ("reporter", "collaborators", "assignee", "activities")  # relationships naming people: never kept


class HackerOneAdapter(PenTestAdapter):
    provider = "hackerone"

    def _get(self, url: str, params: Any = None) -> requests.Response:
        ident, token = self.credentials.get("api_identifier"), self.credentials.get("api_token")
        if not (ident and token):
            raise RuntimeError("HackerOne API identifier / token missing")
        return requests.get(url, params=params, auth=(ident, token), headers={"Accept": "application/json"},
                            verify=self.verify_ssl, timeout=FETCH_TIMEOUT)

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: {"programs": len(ok(VENDOR, self._get(f"{API}/me/programs"),
                                                         "program list").json().get("data") or [])})

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        handle = (self.config.get("program_handle") or "").strip()
        if not handle:
            raise ValueError("HackerOne program handle missing")
        params: List[Any] = [("filter[program][]", handle), ("page[size]", 100)]
        params += [("filter[state][]", s) for s in VALIDATED_STATES]
        since = aware(since)
        self.open_scope = None
        out: List[ExploitConfirmation] = []
        url: Optional[str] = f"{API}/reports"
        while True:
            body = ok(VENDOR, self._get(url, params), "report list").json() or {}
            for r in body.get("data") or []:
                active = (r.get("attributes") or {}).get("last_activity_at")
                quiet = since and active and parse_ts(active) <= since  # read in full by an earlier sync
                out.append(_to_confirmation(r if quiet else self._full(r)))
                if len(out) >= limit:
                    return out
            url, params = (body.get("links") or {}).get("next"), None
            if not url:
                break
            if not same_origin(url, API):
                note_read(self, "reports", "cut short: the next-page link left the HackerOne API host")
                return out
        self.open_scope = "all"  # every open report was read
        return out

    def _full(self, r: Dict[str, Any]) -> Dict[str, Any]:
        """The list report with the single report's extra relationships; people's relationships dropped."""
        detail = extra_read(self, "report detail", lambda: ok(VENDOR, self._get(f"{API}/reports/{r.get('id')}"),
                                                              "report read").json().get("data"))
        rel = {**((detail or {}).get("relationships") or {}), **(r.get("relationships") or {})} \
            if isinstance(detail, dict) else dict(r.get("relationships") or {})
        return {**r, "relationships": {k: v for k, v in rel.items() if k not in _PEOPLE}}


def _rel_attrs(report: Dict[str, Any], name: str) -> Dict[str, Any]:
    data = ((report.get("relationships") or {}).get(name) or {}).get("data") or {}
    if isinstance(data, list):  # to-many relationships (e.g. remediation guidance): the first one
        data = next((d for d in data if isinstance(d, dict)), {})
    return data.get("attributes") or {}


def _to_confirmation(r: Dict[str, Any]) -> ExploitConfirmation:
    a = r.get("attributes") or {}
    asset = _rel_attrs(r, "structured_scope").get("asset_identifier")
    return ExploitConfirmation(
        source_id=str(r.get("id")),
        timestamp=parse_ts(a.get("triaged_at") or a.get("created_at")),
        cve_ids=cves_in(a.get("cve_ids") or [], a.get("title")),
        target_host=host_of(asset),
        exploit_name=a.get("title"),
        payload=_rel_attrs(r, "weakness").get("name"),
        raw=r,  # the whole report, relationships included (people's left out)
        severity=finding_severity(_rel_attrs(r, "severity").get("rating")),
        finding=_finding(r),
    )


def _finding(r: Dict[str, Any]) -> Dict[str, Any]:
    """Report + severity / weakness / scope / remediation guidance -> the register's columns."""
    a = r.get("attributes") or {}
    sev, weak = _rel_attrs(r, "severity"), _rel_attrs(r, "weakness")
    guide = [_rel_attrs(r, "custom_remediation_guidance").get("message"),
             _rel_attrs(r, "automated_remediation_guidance").get("reference")]
    return finding_of(title=a.get("title"), description=str(a.get("vulnerability_information") or "")[:4000] or None,
                      cwe=cwe_in(weak.get("external_id")), cvss=sev.get("score"),
                      cvss_vector=sev.get("cvss_vector_string"),
                      url=_rel_attrs(r, "structured_scope").get("asset_identifier"),
                      recommendation="\n".join(str(g) for g in guide if g) or None,
                      evidence=f"Weakness: {weak.get('name')}" if weak.get("name") else None)


META = ProviderMeta(
    provider="hackerone",
    label="HackerOne",
    category="pentest",
    description="Pull open (triaged, retesting) HackerOne reports — researcher findings reproduced by "
                "HackerOne triage. Confirmed reports boost the linked vulnerabilities' priority.",
    auth_method="basic",
    fields=[
        ProviderField(key="program_handle", label="Program handle", kind="text", required=True,
                      is_credential=False, placeholder="acme-bank"),
        ProviderField(key="api_identifier", label="API token identifier", kind="text", required=True),
        ProviderField(key="api_token", label="API token", kind="password", required=True,
                      help_text="Organization Settings → API Tokens; grant it the program."),
    ],
    adapter_cls=HackerOneAdapter,
    docs_url="https://api.hackerone.com/customer-resources/#reports-get-all-reports",
)
