"""Bugcrowd adapter — bug-bounty / pentest inbound.

Pulls submissions Bugcrowd's triage team validated (state triaged, unresolved
or resolved) and maps each to an ExploitConfirmation, the same signal the other
pen-test adapters feed.

Auth: `Authorization: Token <username>:<password>` with an API credential from
Bugcrowd → Profile → API Credentials, and
`Accept: application/vnd.bugcrowd.v4+json`.
Submissions: GET https://api.bugcrowd.com/submissions?filter[state]=…&sort=submitted-desc
  &page[limit]=100&page[offset]=n (JSON:API). Docs: https://docs.bugcrowd.com/api/
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import aware, FETCH_TIMEOUT, cves_in, finding_severity, host_of, ok, parse_ts, probe

logger = logging.getLogger(__name__)

VENDOR = "Bugcrowd"
API = "https://api.bugcrowd.com"
VALIDATED_STATES = ("triaged", "unresolved", "resolved")
_PAGE = 100
SEVERITY = {1: "critical", 2: "high", 3: "medium", 4: "low", 5: "info"}  # P1..P5


class BugcrowdAdapter(PenTestAdapter):
    provider = "bugcrowd"

    def _get(self, params: Dict[str, Any]) -> requests.Response:
        user, pw = self.credentials.get("api_username"), self.credentials.get("api_password")
        if not (user and pw):
            raise RuntimeError("Bugcrowd API username / password missing")
        return requests.get(f"{API}/submissions", params=params, verify=self.verify_ssl, timeout=FETCH_TIMEOUT,
                            headers={"Authorization": f"Token {user}:{pw}",
                                     "Accept": "application/vnd.bugcrowd.v4+json"})

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: ok(VENDOR, self._get({"page[limit]": 1}), "submission list"))

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        since = aware(since)
        out: List[ExploitConfirmation] = []
        for page in range(100):
            body = ok(VENDOR, self._get({"filter[state]": ",".join(VALIDATED_STATES), "sort": "submitted-desc",
                                         "page[limit]": _PAGE, "page[offset]": page * _PAGE}),
                      "submission list").json() or {}
            rows = body.get("data") or []
            for s in rows:
                conf = _to_confirmation(s)
                if since and conf.timestamp < since:
                    return out  # sorted newest-first: everything after this is older
                if (s.get("attributes") or {}).get("state") in VALIDATED_STATES:
                    out.append(conf)
                    if len(out) >= limit:
                        return out
            if len(rows) < _PAGE:
                break
        return out


def _to_confirmation(s: Dict[str, Any]) -> ExploitConfirmation:
    a = s.get("attributes") or {}
    return ExploitConfirmation(
        source_id=str(s.get("id")),
        timestamp=parse_ts(a.get("submitted_at")),
        cve_ids=cves_in(a.get("title"), a.get("description")),
        target_host=host_of(a.get("bug_url")),
        exploit_name=a.get("title"),
        payload=a.get("vrt_id"),
        raw=s,  # the whole submission, every attribute Bugcrowd sends
        severity=finding_severity(a.get("severity"), SEVERITY),
    )


META = ProviderMeta(
    provider="bugcrowd",
    label="Bugcrowd",
    category="pentest",
    description="Pull Bugcrowd submissions validated by Bugcrowd triage (triaged, unresolved, "
                "resolved). Confirmed findings boost the linked vulnerabilities' priority.",
    auth_method="token",
    fields=[
        ProviderField(key="api_username", label="API username", kind="text", required=True,
                      help_text="Bugcrowd → Profile → API Credentials."),
        ProviderField(key="api_password", label="API password", kind="password", required=True),
    ],
    adapter_cls=BugcrowdAdapter,
    docs_url="https://docs.bugcrowd.com/api/",
)
