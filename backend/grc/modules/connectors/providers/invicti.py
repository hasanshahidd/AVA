"""Invicti Enterprise (formerly Netsparker) adapter — web pen-test inbound.

Invicti's proof-based scanning exploits a vulnerability safely and marks it
confirmed (`LatestVulnerabilityIsConfirmed`); only those that are still present
become ExploitConfirmations, the same signal the other pen-test adapters feed.

Auth: HTTP basic with the API user id and API token (Your account → API
settings). Calls (https://www.netsparkercloud.com/swagger/docs/v1):
  * GET /api/1.0/account/me        -> DisplayName, Email, DateFormat (test_connection)
  * GET /api/1.0/issues/allissues  -> page / pageSize (1-200) / sortType paging,
    envelope {List, HasNextPage, PageNumber, PageCount, TotalItemCount}
Dates in issue rows follow the account's DateFormat, so it is read from
/account/me to parse LastSeenDate.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import FETCH_TIMEOUT, aware, cves_in, host_of, ok, probe, require_http_url

logger = logging.getLogger(__name__)

VENDOR = "Invicti Enterprise"
_DEFAULT_URL = "https://www.netsparkercloud.com"
_PAGE = 200  # API maximum pageSize
_MAX_PAGES = 250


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

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        since = aware(since)
        date_fmt = _strptime_format(self._me().get("DateFormat"))
        out: List[ExploitConfirmation] = []
        for page in range(1, _MAX_PAGES + 1):
            body = ok(VENDOR, self._get("/issues/allissues", {"page": page, "pageSize": _PAGE,
                                                              "sortType": "Descending"}),
                      "issue list").json() or {}
            for issue in body.get("List") or []:
                if not (issue.get("LatestVulnerabilityIsConfirmed") and issue.get("IsPresent")):
                    continue  # not proven, or already fixed
                seen = _parse(issue.get("LastSeenDate"), date_fmt)
                if since and seen and seen < since:
                    continue
                out.append(_to_confirmation(issue, seen))
                if len(out) >= limit:
                    return out
            if not body.get("HasNextPage"):
                break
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
        raw={"id": i.get("Id"), "severity": i.get("Severity"), "state": i.get("State"), "url": i.get("Url"),
             "website": i.get("WebsiteName"), "certainty": i.get("Certainty")},
    )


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
