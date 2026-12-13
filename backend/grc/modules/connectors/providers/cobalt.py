"""Cobalt (Pentest-as-a-Service) adapter — pen-test inbound.

Pulls findings that Cobalt's pentesters have validated (state need_fix,
check_fix, wont_fix or carried_over — i.e. confirmed real and not yet fixed or
risk-accepted) and maps each to an ExploitConfirmation, the same signal the
other pen-test adapters feed.

Auth: `Authorization: Bearer <API token>` plus `X-Org-Token: <org token>`
(list your orgs with GET /orgs to find it). Accept: application/vnd.cobalt.v2+json.
Findings: GET {api}/findings?limit=<n>&updated_at_gte=<since>, cursor paging via
pagination.next_page, a path relative to the API host ("/findings?cursor=...").
Findings carry their CVEs in `cves[].cve_id`, CVSS in `cvsss[]`, CWEs in `cwes[]`. Every page is read (limit 1000,
the documented maximum); each finding also keeps its Cobalt asset (GET /assets/{id}, once per asset) and its
pentest (GET /pentests, every page; points of contact left off). API host: https://api.us.cobalt.io
(the server the API reference documents).
Docs: https://api.us.cobalt.io/cobalt-api-docs/swagger-ui/index.html
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (FETCH_TIMEOUT, aware, cves_in, extra_read, finding_of, finding_severity, host_of, iso_z,
                           ok, parse_ts, probe, same_origin)

logger = logging.getLogger(__name__)

VENDOR = "Cobalt"
API = "https://api.us.cobalt.io"  # the server the Cobalt API reference documents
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
        params: Optional[Dict[str, Any]] = {"limit": 1000}
        if since:
            params["updated_at_gte"] = iso_z(since)
        assets: Dict[str, Any] = {}
        pentests: Optional[Dict[str, Any]] = None
        while True:
            body = ok(VENDOR, self._get(url, params), "finding list").json() or {}
            for item in body.get("data") or []:
                conf = _to_confirmation((item or {}).get("resource") or {})
                if conf and (not since or conf.timestamp >= since):
                    if pentests is None:
                        pentests = self._pentests()
                    conf.raw = self._context(conf.raw, item, assets, pentests)
                    out.append(conf)
                    if len(out) >= limit:
                        return out
            nxt = (body.get("pagination") or {}).get("next_page")
            url, params = (urljoin(API + "/", nxt) if nxt else None), None  # next_page is a relative path
            if not url or not same_origin(url, API):
                break
        return out

    def _pages(self, path: str) -> List[Dict[str, Any]]:
        """Every resource of a cursor-paged list (GET /pentests)."""
        rows: List[Dict[str, Any]] = []
        url: Optional[str] = f"{API}{path}"
        params: Optional[Dict[str, Any]] = {"limit": 1000}
        while url:
            body = ok(VENDOR, self._get(url, params), f"{path} list").json() or {}
            rows += [(i or {}).get("resource") or {} for i in body.get("data") or []]
            nxt = (body.get("pagination") or {}).get("next_page")
            url, params = (urljoin(API + "/", nxt) if nxt else None), None
            if url and not same_origin(url, API):
                break
        return rows

    def _pentests(self) -> Dict[str, Any]:
        rows = extra_read(self, "pentests", lambda: self._pages("/pentests"), default=[])
        return {str(p.get("id")): {k: v for k, v in p.items() if k != "point_of_contacts"} for p in rows if p.get("id")}

    def _context(self, f: Dict[str, Any], item: Dict[str, Any], assets: Dict[str, Any],
                 pentests: Dict[str, Any]) -> Dict[str, Any]:
        """The finding plus its UI link, its Cobalt asset and its pentest."""
        out = {**f, **({"links": item["links"]} if (item or {}).get("links") else {})}
        aid = f.get("asset_id")
        if aid:
            if aid not in assets:
                assets[aid] = extra_read(self, "assets", lambda: ok(VENDOR, self._get(f"{API}/assets/{aid}"),
                                                                    "asset read").json())
            a = assets[aid]
            if isinstance(a, dict):
                out["asset"] = a.get("resource") or a
        if pentests.get(str(f.get("pentest_id"))):
            out["pentest"] = pentests[str(f["pentest_id"])]
        return out


def _to_confirmation(f: Dict[str, Any]) -> Optional[ExploitConfirmation]:
    if f.get("state") not in VALIDATED_STATES or not f.get("id"):
        return None
    stamps = [e.get("timestamp") for e in f.get("log") or [] if isinstance(e, dict) and e.get("timestamp")]
    cves = [c.get("cve_id") for c in f.get("cves") or [] if isinstance(c, dict)]
    targets = f.get("affected_targets") or []
    return ExploitConfirmation(
        source_id=str(f["id"]),
        timestamp=parse_ts(f.get("updated_at") or (max(stamps) if stamps else None)),
        cve_ids=cves_in(cves, f.get("title"), f.get("description")),
        target_host=host_of(targets[0]) if targets else None,
        exploit_name=f.get("title"),
        payload=f.get("type_category"),
        raw=f,
        severity=finding_severity(f.get("severity")),
        finding=_finding(f),
    )


def _finding(f: Dict[str, Any]) -> Dict[str, Any]:
    """A v2 finding -> the register's columns (cvsss[], cwes[], cves[].threat_intel)."""
    cvss = next((c for c in f.get("cvsss") or [] if isinstance(c, dict)), {})
    cwe = next((c for c in f.get("cwes") or [] if isinstance(c, dict) and c.get("id") is not None), {})
    return finding_of(title=f.get("title"), description=str(f.get("description") or "")[:4000] or None,
                      recommendation=str(f.get("suggested_fix") or "")[:4000] or None,
                      cwe=f"CWE-{cwe['id']}" if cwe else None, cvss=f.get("highest_cvss") or cvss.get("score"),
                      cvss_vector=cvss.get("vector"),
                      url=next((t for t in f.get("affected_targets") or [] if t), None),
                      evidence=str(f.get("proof_of_concept") or "")[:4000] or None,
                      reproduction="\n".join(str(x) for x in (f.get("prerequisites"), f.get("http_request")) if x)[:4000] or None,
                      kev=bool(f.get("kev_listed")), epss=f.get("highest_epss_score"))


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
    docs_url="https://api.us.cobalt.io/cobalt-api-docs/swagger-ui/index.html",
)
