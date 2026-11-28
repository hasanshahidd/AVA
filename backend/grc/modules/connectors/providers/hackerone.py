"""HackerOne adapter — bug-bounty / PTaaS inbound.

Pulls a program's triaged, retesting and resolved reports — vulnerabilities the
HackerOne triage team reproduced on your assets — and maps each to an
ExploitConfirmation, the same signal the other pen-test adapters feed.

Auth: HTTP basic with an organisation API token (identifier : token), created in
Organization Settings → API Tokens with access to the program.
Reports: GET https://api.hackerone.com/v1/reports?filter[program][]=<handle>
  &filter[state][]=triaged&…&page[size]=100, JSON:API paging via links.next.
Docs: https://api.hackerone.com/customer-resources/#reports-get-all-reports
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, cves_in, host_of, iso_z, ok, parse_ts, probe, same_origin

logger = logging.getLogger(__name__)

VENDOR = "HackerOne"
API = "https://api.hackerone.com/v1"
VALIDATED_STATES = ("triaged", "retesting", "resolved")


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
        if since:
            params.append(("filter[last_activity_at__gt]", iso_z(since)))
        out: List[ExploitConfirmation] = []
        url: Optional[str] = f"{API}/reports"
        for _ in range(100):
            body = ok(VENDOR, self._get(url, params), "report list").json() or {}
            for r in body.get("data") or []:
                out.append(_to_confirmation(r))
                if len(out) >= limit:
                    return out
            url, params = (body.get("links") or {}).get("next"), None
            if not url or not same_origin(url, API):
                break
        return out


def _rel_attrs(report: Dict[str, Any], name: str) -> Dict[str, Any]:
    return (((report.get("relationships") or {}).get(name) or {}).get("data") or {}).get("attributes") or {}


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
        raw={"id": r.get("id"), "state": a.get("state"), "severity": _rel_attrs(r, "severity").get("rating"),
             "asset": asset, "title": a.get("title")},
    )


META = ProviderMeta(
    provider="hackerone",
    label="HackerOne",
    category="pentest",
    description="Pull triaged and resolved HackerOne reports — researcher findings reproduced by "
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
