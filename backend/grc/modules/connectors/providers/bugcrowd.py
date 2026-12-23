"""Bugcrowd adapter — bug-bounty / pentest inbound.

Pulls submissions Bugcrowd's triage team validated and not yet fixed (state
triaged or unresolved) and maps each to an ExploitConfirmation, the same signal
the other pen-test adapters feed. Every sync reads them all: the list is the
whole open set, so a submission resolved since stops counting on the asset.

Auth: `Authorization: Token <username>:<password>` with an API credential from
Bugcrowd → Profile → API Credentials, and
`Accept: application/vnd.bugcrowd.v4+json`.
Submissions: GET https://api.bugcrowd.com/submissions?filter[state]=…&sort=submitted-desc
  &page[limit]=100&page[offset]=n&include=cvss_vector,target (JSON:API), every page: each submission keeps
its CVSS metrics and its target from `included`. The researcher is never included (personal data).
Docs: https://docs.bugcrowd.com/api/
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, cves_in, finding_of, finding_severity, host_of, note_read, ok, parse_ts, probe

logger = logging.getLogger(__name__)

VENDOR = "Bugcrowd"
API = "https://api.bugcrowd.com"
VALIDATED_STATES = ("triaged", "unresolved")  # open; "resolved" = fixed
_PAGE = 100
_INCLUDE = "cvss_vector,target"  # documented include= values that describe the finding, not a person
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
        self.open_scope = None
        out: List[ExploitConfirmation] = []
        page = 0
        while True:
            params = {"filter[state]": ",".join(VALIDATED_STATES), "sort": "submitted-desc",
                      "page[limit]": _PAGE, "page[offset]": page * _PAGE, "include": _INCLUDE}
            try:
                body = ok(VENDOR, self._get(params), "submission list").json() or {}
            except RuntimeError as exc:
                if not page:
                    raise
                # tokens older than version 2025-04-23 stop at offset 9,900 (Bugcrowd's documented paging cap)
                note_read(self, "submissions", f"cut short at offset {page * _PAGE}: {str(exc)[:150]}")
                return out
            rows = body.get("data") or []
            included = {(i.get("type"), str(i.get("id"))): i for i in body.get("included") or [] if isinstance(i, dict)}
            for s in rows:
                if (s.get("attributes") or {}).get("state") in VALIDATED_STATES:
                    out.append(_to_confirmation(_with_included(s, included)))
                    if len(out) >= limit:
                        return out
            if len(rows) < _PAGE:
                break
            page += 1
        self.open_scope = "all"  # every open submission was read
        return out


def _with_included(s: Dict[str, Any], included: Dict[Any, Dict[str, Any]]) -> Dict[str, Any]:
    """The submission plus the attributes of its included cvss_vector and target."""
    out = dict(s)
    for rel in ("cvss_vector", "target"):
        ref = ((s.get("relationships") or {}).get(rel) or {}).get("data")
        if isinstance(ref, dict):
            obj = included.get((ref.get("type"), str(ref.get("id"))))
            if obj:
                out[rel] = obj.get("attributes") or {}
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
        finding=finding_of(title=a.get("title"), description=str(a.get("description") or "")[:4000] or None,
                           recommendation="\n".join(str(x) for x in (a.get("remediation_advice"),
                                                                     a.get("vulnerability_references")) if x)[:4000] or None,
                           cvss=(s.get("cvss_vector") or {}).get("score"), url=a.get("bug_url"),
                           evidence="\n".join(str(x) for x in (f"VRT: {a['vrt_id']}" if a.get("vrt_id") else None,
                                                               a.get("http_request"), a.get("extra_info")) if x)[:4000] or None),
    )


META = ProviderMeta(
    provider="bugcrowd",
    label="Bugcrowd",
    category="pentest",
    description="Pull open Bugcrowd submissions validated by Bugcrowd triage (triaged, unresolved). "
                "Confirmed findings boost the linked vulnerabilities' priority.",
    auth_method="token",
    fields=[
        ProviderField(key="api_username", label="API username", kind="text", required=True,
                      help_text="Bugcrowd → Profile → API Credentials."),
        ProviderField(key="api_password", label="API password", kind="password", required=True),
    ],
    adapter_cls=BugcrowdAdapter,
    docs_url="https://docs.bugcrowd.com/api/",
)
