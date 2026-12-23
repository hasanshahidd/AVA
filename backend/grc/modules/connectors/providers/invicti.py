"""Invicti Enterprise (formerly Netsparker) adapter — web pen-test inbound.

Invicti's proof-based scanning exploits a vulnerability safely and marks it
confirmed (`LatestVulnerabilityIsConfirmed`); only those that are still present
become ExploitConfirmations, the same signal the other pen-test adapters feed.

Auth: HTTP basic with the API user id and API token (Your account → API
settings). Calls (https://www.netsparkercloud.com/swagger/docs/v1):
  * GET /api/1.0/account/me        -> DisplayName, Email, DateFormat (test_connection)
  * GET /api/1.0/issues/allissues  -> page / pageSize (1-200) / sortType paging,
    envelope {List, HasNextPage, PageNumber, PageCount, TotalItemCount}
  * GET /api/1.0/issues/get/{id}   -> the same issue plus its History
  * GET /api/1.0/issues/getvulnerabilitycontent/{id} -> RequestContent, ResponseContent, InjectionContent
    (the HTTP proof)
Every page is read, every sync: the confirmed, still-present issues are the whole open set (a fixed issue
leaves it, so it stops counting on the asset); only an issue seen since the last sync gets the two detail
reads. Dates in issue rows follow the account's DateFormat, so it is read from
/account/me to parse LastSeenDate.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (FETCH_TIMEOUT, aware, cves_in, cwe_in, extra_read, finding_of, finding_severity, host_of,
                           ok, plain_text, probe, require_http_url)

logger = logging.getLogger(__name__)

VENDOR = "Invicti Enterprise"
_DEFAULT_URL = "https://www.netsparkercloud.com"
_PAGE = 200  # API maximum pageSize


def _strptime_format(dotnet: Optional[str]) -> Optional[str]:
    """Account DateFormat in .NET tokens (e.g. dd/MM/yyyy) -> strftime tokens."""
    if not dotnet:
        return None
    out = dotnet
    for a, b in (("yyyy", "%Y"), ("dd", "%d"), ("MM", "%m")):
        out = out.replace(a, b)
    return out if "%" in out else None


def _parse(value: Any, date_fmt: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    if date_fmt:
        for suffix in (" %H:%M:%S", " %H:%M", ""):
            try:
                return datetime.strptime(text, date_fmt + suffix).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


class InvictiAdapter(PenTestAdapter):
    provider = "invicti"

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        user, token = self.credentials.get("user_id"), self.credentials.get("api_token")
        if not (user and token):
            raise RuntimeError("Invicti API user id / token missing")
        base = require_http_url(self.console_url or _DEFAULT_URL, "Invicti URL")
        return requests.get(f"{base}/api/1.0{path}", params=params, auth=(user, token),
                            headers={"Accept": "application/json"}, verify=self.verify_ssl, timeout=FETCH_TIMEOUT)

    def _me(self) -> Dict[str, Any]:
        return ok(VENDOR, self._get("/account/me"), "account read").json() or {}

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: {"user": self._me().get("Email")})

    def _full(self, issue: Dict[str, Any]) -> Dict[str, Any]:
        """The row plus its History (issues/get) and its HTTP proof (getvulnerabilitycontent)."""
        iid = issue.get("Id")
        out = dict(issue)
        detail = extra_read(self, "issue detail", lambda: ok(VENDOR, self._get(f"/issues/get/{iid}"), "issue read").json())
        if isinstance(detail, dict):
            out = {**detail, **out, **({"History": detail["History"]} if detail.get("History") else {})}
        content = extra_read(self, "vulnerability content", lambda: ok(
            VENDOR, self._get(f"/issues/getvulnerabilitycontent/{iid}"), "vulnerability content read").json())
        if isinstance(content, dict) and content:
            out["VulnerabilityContent"] = content
        return out

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        since = aware(since)
        date_fmt = _strptime_format(self._me().get("DateFormat"))
        self.open_scope = None
        out: List[ExploitConfirmation] = []
        page = 0
        while True:
            page += 1
            body = ok(VENDOR, self._get("/issues/allissues", {"page": page, "pageSize": _PAGE,
                                                              "sortType": "Descending"}),
                      "issue list").json() or {}
            for issue in body.get("List") or []:
                if not (issue.get("LatestVulnerabilityIsConfirmed") and issue.get("IsPresent")):
                    continue  # not proven, or already fixed
                seen = _parse(issue.get("LastSeenDate"), date_fmt)
                old = since and seen and seen < since  # read in full by an earlier sync
                out.append(_to_confirmation(issue if old else self._full(issue), seen))
                if len(out) >= limit:
                    return out
            if not body.get("HasNextPage"):
                break
        self.open_scope = "all"  # every open issue was read
        return out


def _to_confirmation(i: Dict[str, Any], seen: Optional[datetime]) -> ExploitConfirmation:
    versions = [v for v in i.get("VersionIssues") or [] if isinstance(v, dict)]
    return ExploitConfirmation(
        source_id=str(i.get("Id")),
        timestamp=seen or datetime.now(timezone.utc),
        cve_ids=cves_in(i.get("Title"), i.get("ExternalReferences"),
                        [v.get("Title") for v in versions], [v.get("ExternalReferences") for v in versions]),
        target_host=host_of(i.get("Url") or i.get("WebsiteRootUrl")),
        exploit_name=i.get("Title"),
        payload=i.get("Url"),
        raw=i,  # the whole issue, every field Invicti sends
        severity=finding_severity(i.get("Severity")),  # Critical .. Information / BestPractice
        finding=_finding(i),
    )


def _finding(i: Dict[str, Any]) -> Dict[str, Any]:
    """AllIssuesApiModel (+ vulnerability content) -> the register's columns."""
    cls = i.get("Classification") or {}
    content = i.get("VulnerabilityContent") or {}
    desc = "\n\n".join(x for x in (plain_text(i.get("VulnerabilityDetail")),
                                    f"Impact: {plain_text(i.get('Impact'))}" if i.get("Impact") else None) if x)
    fix = "\n".join(x for x in (plain_text(i.get("Remedy")), plain_text(i.get("Actions")),
                                plain_text(i.get("RemedyReferences"), 1000)) if x)
    proof = "\n".join(x for x in (plain_text(i.get("ProofOfConcept")),
                                  f"Request: {str(content['RequestContent'])[:2000]}" if content.get("RequestContent") else None)
                       if x)
    return finding_of(title=i.get("Title"), description=desc[:4000] or None, recommendation=fix[:4000] or None,
                      cwe=cwe_in(f"CWE-{cls['Cwe']}" if str(cls.get("Cwe") or "").isdigit() else cls.get("Cwe")),
                      cvss_vector=i.get("Cvss31VectorString") or i.get("CvssVectorString") or i.get("Cvss40VectorString"),
                      url=i.get("Url"), evidence=proof[:4000] or None,
                      kev=any(isinstance(v, dict) and v.get("IsKev") for v in i.get("VersionIssues") or []),
                      reproduction=str(content.get("ResponseContent") or "")[:4000] or None)


META = ProviderMeta(
    provider="invicti",
    label="Invicti Enterprise (Netsparker)",
    category="pentest",
    description="Pull web vulnerabilities Invicti's proof-based scanning confirmed (exploited safely) and that "
                "are still present. Confirmed issues boost the linked vulnerabilities' priority.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Invicti URL", kind="url", required=False, is_credential=False,
                      placeholder=_DEFAULT_URL,
                      help_text="Leave blank for Invicti Enterprise cloud; on-premises: your Invicti server URL."),
        ProviderField(key="user_id", label="API user ID", kind="text", required=True,
                      help_text="Your account → API settings."),
        ProviderField(key="api_token", label="API token", kind="password", required=True),
    ],
    adapter_cls=InvictiAdapter,
    docs_url="https://www.netsparkercloud.com/docs/index",
)
