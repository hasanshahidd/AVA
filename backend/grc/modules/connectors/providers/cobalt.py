"""Cobalt (Pentest-as-a-Service) adapter — pen-test inbound.

Pulls findings that Cobalt's pentesters have validated (state need_fix,
check_fix, wont_fix or carried_over — i.e. confirmed real and not yet fixed or
risk-accepted) and maps each to an ExploitConfirmation, the same signal the
other pen-test adapters feed.

Auth: `Authorization: Bearer <API token>` plus `X-Org-Token: <org token>`
(list your orgs with GET /orgs to find it). Accept: application/vnd.cobalt.v2+json.
Findings: GET https://api.cobalt.io/findings?limit=<n>, cursor paging via
pagination.next_page. Docs: https://docs.cobalt.io/
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import aware, FETCH_TIMEOUT, cves_in, host_of, ok, parse_ts, probe, same_origin

logger = logging.getLogger(__name__)

VENDOR = "Cobalt"
API = "https://api.cobalt.io"
VALIDATED_STATES = {"need_fix", "check_fix", "wont_fix", "carried_over"}


class CobaltAdapter(PenTestAdapter):
    provider = "cobalt"

    def _headers(self, *, org: bool = True) -> Dict[str, str]:
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError("Cobalt API token missing")
        h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.cobalt.v2+json"}
        if org:
            org_token = self.credentials.get("org_token")
            if not org_token:
                raise RuntimeError("Cobalt org token missing")
            h["X-Org-Token"] = org_token
        return h

    def _get(self, url: str, params: Optional[Dict[str, Any]] = None, *, org: bool = True) -> requests.Response:
        return requests.get(url, params=params, headers=self._headers(org=org),
                            verify=self.verify_ssl, timeout=FETCH_TIMEOUT)

    def test_connection(self) -> ConnectionTestResult:
        def check():
            ok(VENDOR, self._get(f"{API}/orgs", org=False), "org list")
            ok(VENDOR, self._get(f"{API}/findings", {"limit": 1}), "finding list (org token)")
        return probe(VENDOR, check)

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        since = aware(since)
        out: List[ExploitConfirmation] = []
        url: Optional[str] = f"{API}/findings"
        params: Optional[Dict[str, Any]] = {"limit": 100}
        for _ in range(100):
            body = ok(VENDOR, self._get(url, params), "finding list").json() or {}
            for item in body.get("data") or []:
                conf = _to_confirmation((item or {}).get("resource") or {})
                if conf and (not since or conf.timestamp >= since):
                    out.append(conf)
                    if len(out) >= limit:
                        return out
            url, params = (body.get("pagination") or {}).get("next_page"), None
            if not url or not same_origin(url, API):
                break
        return out


def _to_confirmation(f: Dict[str, Any]) -> Optional[ExploitConfirmation]:
    if f.get("state") not in VALIDATED_STATES or not f.get("id"):
        return None
    stamps = [e.get("timestamp") for e in f.get("log") or [] if isinstance(e, dict) and e.get("timestamp")]
    targets = f.get("affected_targets") or []
    return ExploitConfirmation(
        source_id=str(f["id"]),
        timestamp=parse_ts(max(stamps) if stamps else None),
        cve_ids=cves_in(f.get("title"), f.get("description")),
        target_host=host_of(targets[0]) if targets else None,
        exploit_name=f.get("title"),
        payload=f.get("type_category"),
        raw=f,
    )


META = ProviderMeta(
    provider="cobalt",
    label="Cobalt",
    category="pentest",
    description="Pull pentester-validated findings from Cobalt PTaaS. Confirmed, unfixed findings "
                "boost the linked vulnerabilities' composite priority.",
    auth_method="token",
    fields=[
        ProviderField(key="api_token", label="API token", kind="password", required=True,
                      help_text="Cobalt app → Profile → API Token."),
        ProviderField(key="org_token", label="Organization token", kind="password", required=True,
                      help_text="The `token` of your organization from GET /orgs."),
    ],
    adapter_cls=CobaltAdapter,
    docs_url="https://docs.cobalt.io/",
)
