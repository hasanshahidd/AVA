"""Acunetix (Invicti) adapter — web pen-test inbound.

Pulls open vulnerabilities Acunetix confirmed with 100% confidence (proof-based:
the scanner exploited the flaw safely, e.g. via AcuSensor or out-of-band
interaction) and maps each to an ExploitConfirmation, the same signal the other
pen-test adapters feed.

Auth: `X-Auth: <API key>` (Profile → API Key). Vulnerabilities:
GET {url}/api/v1/vulnerabilities?q=status:open&l=100&c=<cursor>, cursor paging
via pagination.cursors ([current, next]; a single entry = last page), every page. Each finding is read in full:
GET /vulnerabilities/{id} (VulnerabilityDetails: description, impact, recommendation, references, CVSS 2/3/4,
request, details), GET /vulnerabilities/{id}/http_response (the response the proof came back in) and its
target (GET /targets/{target_id}, once per target). Docs: https://www.acunetix.com/support/docs/api/
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (aware, FETCH_TIMEOUT, cves_in, cwe_in, extra_read, finding_of, finding_severity, host_of,
                           ok, parse_ts, plain_text, probe, require_http_url)

logger = logging.getLogger(__name__)

VENDOR = "Acunetix"
CONFIRMED = 100
# `severity` levels as the API's threat filter documents them (4 = critical since v23.8)
SEVERITY = {4: "critical", 3: "high", 2: "medium", 1: "low", 0: "info"}


class AcunetixAdapter(PenTestAdapter):
    provider = "acunetix"

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError("Acunetix API key missing")
        base = require_http_url(self.console_url, "Acunetix URL")
        return requests.get(f"{base}/api/v1{path}", params=params, verify=self.verify_ssl, timeout=FETCH_TIMEOUT,
                            headers={"X-Auth": key, "Accept": "application/json"})

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: {"user": ok(VENDOR, self._get("/me"), "profile read").json().get("email")})

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        since = aware(since)
        out: List[ExploitConfirmation] = []
        params: Dict[str, Any] = {"q": "status:open", "l": 100}
        targets: Dict[str, Any] = {}
        while True:
            body = ok(VENDOR, self._get("/vulnerabilities", params), "vulnerability list").json() or {}
            for v in body.get("vulnerabilities") or []:
                if int(v.get("confidence") or 0) < CONFIRMED:
                    continue
                conf = _to_confirmation(v)
                if not since or conf.timestamp >= since:
                    conf.raw = self._details(v, targets)
                    conf.finding = _finding(conf.raw)
                    out.append(conf)
                    if len(out) >= limit:
                        return out
            cursors = (body.get("pagination") or {}).get("cursors") or []
            cursor = cursors[1] if len(cursors) > 1 else None  # [current, next]
            if not cursor:
                break
            params = {**params, "c": cursor}
        return out

    def _details(self, v: Dict[str, Any], targets: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The list row merged with GET /vulnerabilities/{id} (description, impact, recommendation,
        request, references, CVSS), plus its HTTP response and its target. The list row alone is kept if
        the details read fails; a failed extra read is noted."""
        vid = v.get("vuln_id")
        out = dict(v)
        try:
            resp = self._get(f"/vulnerabilities/{vid}")
            if resp.status_code == 200:
                out = {**v, **(resp.json() or {})}
        except (requests.RequestException, ValueError):
            pass
        body = extra_read(self, "http_response", lambda: ok(VENDOR, self._get(f"/vulnerabilities/{vid}/http_response"),
                                                            "HTTP response read").text)
        if body:
            out["http_response"] = body[:20000]
        tid = v.get("target_id")
        if tid and targets is not None:
            if tid not in targets:
                targets[tid] = extra_read(self, "target", lambda: ok(VENDOR, self._get(f"/targets/{tid}"),
                                                                     "target read").json())
            if isinstance(targets[tid], dict):
                out["target"] = targets[tid]
        return out


def _finding(v: Dict[str, Any]) -> Dict[str, Any]:
    """VulnerabilityDetails -> the register's columns (CWE from the type's tags)."""
    desc = "\n\n".join(x for x in (plain_text(v.get("description")), plain_text(v.get("long_description")),
                                    f"Impact: {plain_text(v.get('impact'))}" if v.get("impact") else None) if x)
    refs = [r.get("href") for r in v.get("references") or [] if isinstance(r, dict) and r.get("href")]
    proof = "\n".join(x for x in (f"Input: {v['affects_detail']}" if v.get("affects_detail") else None,
                                  plain_text(v.get("details")), str(v.get("request") or "")[:2000] or None) if x)
    return finding_of(title=v.get("vt_name"), description=desc[:4000] or None, cwe=cwe_in(v.get("tags") or []),
                      recommendation="\n".join(x for x in (plain_text(v.get("recommendation")),
                                                           *(f"Reference: {r}" for r in refs)) if x) or None,
                      cvss=v.get("cvss_score"), cvss_vector=v.get("cvss3") or v.get("cvss4") or v.get("cvss2"),
                      url=v.get("affects_url"), evidence=proof[:4000] or None,
                      reproduction=str(v.get("http_response") or "")[:4000] or None)


def _to_confirmation(v: Dict[str, Any]) -> ExploitConfirmation:
    return ExploitConfirmation(
        source_id=str(v.get("vuln_id")),
        timestamp=parse_ts(v.get("last_seen")),
        cve_ids=cves_in(v.get("tags") or [], v.get("vt_name")),
        target_host=host_of(v.get("affects_url")),
        exploit_name=v.get("vt_name"),
        payload=v.get("affects_detail") or v.get("affects_url"),
        raw=v,
        severity=finding_severity(v.get("severity"), SEVERITY),
        finding=_finding(v),
    )


META = ProviderMeta(
    provider="acunetix",
    label="Acunetix",
    category="pentest",
    description="Pull open web vulnerabilities Acunetix proved with 100% confidence (proof-based "
                "scanning). Confirmed findings boost the linked vulnerabilities' priority.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Acunetix URL", kind="url", required=True,
                      is_credential=False, placeholder="https://acunetix.bank.local:3443"),
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="Acunetix → Profile → API Key."),
    ],
    adapter_cls=AcunetixAdapter,
    docs_url="https://www.acunetix.com/support/docs/api/",
)
