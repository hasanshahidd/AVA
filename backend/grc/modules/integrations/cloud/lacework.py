"""Lacework (FortiCNAPP) connector.

Pulls active host vulnerabilities (CVE per machine) through the Lacework v2 API:

    POST https://{account}.lacework.net/api/v2/access/tokens
         header X-LW-UAKS: <secret>, body {"keyId": .., "expiryTime": 3600} → {"token"}
    POST https://{account}.lacework.net/api/v2/Vulnerabilities/Hosts/search
         (paged via paging.urls.nextPage)

API keys come from Settings → API keys (key ID + secret).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests

from .base import (CloudFinding, ConnectorCredentialsInvalid, ConnectorHealth,
                   FindingsCloudConnector, ext_id, norm_severity)

logger = logging.getLogger(__name__)

_ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}(\.[a-z]{2,4})?$")  # 'acme' or 'acme.fra'
_MAX_FINDINGS = 10000  # shortcut: per-sync cap; raise for very large estates
_LOOKBACK = timedelta(days=1)  # host vuln evaluations refresh daily


def _now() -> str:
    return datetime.utcnow().isoformat()


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class LaceworkConnector(FindingsCloudConnector):
    provider = "lacework"
    display_label = "Lacework FortiCNAPP"
    vendor = "lacework"
    credentials_schema = {
        "type": "object",
        "required": ["account", "key_id", "secret"],
        "properties": {"account": {"type": "string", "description": "acme (from acme.lacework.net)"},
                       "key_id": {"type": "string"}, "secret": {"type": "string"}},
    }
    credentials_template = {"account": "<account>", "key_id": "", "secret": ""}
    setup_summary = ("Create a Lacework API key (Settings → API keys) and paste the account name "
                     "(the <account> in <account>.lacework.net), key ID and secret. Encrypted at rest.")

    def validate_credentials(self, payload: Dict[str, Any]) -> None:
        for key in ("account", "key_id", "secret"):
            if not str((payload or {}).get(key) or "").strip():
                raise ConnectorCredentialsInvalid(f"{key} is required.")
        if not _ACCOUNT_RE.match(payload["account"].strip().lower()):
            raise ConnectorCredentialsInvalid("account must be the subdomain of <account>.lacework.net.")

    def _base(self) -> str:
        return f"https://{self.credentials['account'].strip().lower()}.lacework.net/api/v2"

    def _token(self) -> str:
        resp = requests.post(f"{self._base()}/access/tokens", timeout=20,
                             json={"keyId": self.credentials["key_id"], "expiryTime": 3600},
                             headers={"X-LW-UAKS": self.credentials["secret"], "Content-Type": "application/json"})
        if resp.status_code not in (200, 201) or not (resp.json() or {}).get("token"):
            raise RuntimeError(f"Lacework token request failed ({resp.status_code})")
        return resp.json()["token"]

    def health_check(self) -> ConnectorHealth:
        try:
            self.validate_credentials(self.credentials)
            self._token()
            return ConnectorHealth(status="ok", detail="Lacework API key accepted.", checked_at=_now())
        except Exception as exc:
            return ConnectorHealth(status="error", detail=str(exc)[:300], checked_at=_now())

    def fetch_findings(self) -> List[CloudFinding]:
        headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        end = datetime.now(timezone.utc)
        body = {
            "timeFilter": {"startTime": _iso(end - _LOOKBACK), "endTime": _iso(end)},
            "filters": [{"field": "status", "expression": "in", "values": ["New", "Active", "Reopened"]},
                        {"field": "severity", "expression": "in", "values": ["Critical", "High", "Medium", "Low"]}],
        }
        resp = requests.post(f"{self._base()}/Vulnerabilities/Hosts/search", json=body,
                             headers=headers, timeout=120)
        out: List[CloudFinding] = []
        while True:
            if resp.status_code != 200:
                raise RuntimeError(f"Lacework host vulnerability search returned {resp.status_code}")
            page = resp.json() or {}
            out.extend(f for f in (_to_finding(r) for r in page.get("data") or []) if f)
            nxt: Optional[str] = ((page.get("paging") or {}).get("urls") or {}).get("nextPage")
            if not nxt or len(out) >= _MAX_FINDINGS:
                break
            resp = requests.get(nxt, headers=headers, timeout=120)
        return out[:_MAX_FINDINGS]


def _to_finding(r: Dict[str, Any]) -> Optional[CloudFinding]:
    cve = str(r.get("vulnId") or "")
    if not cve:
        return None
    tags = r.get("machineTags") or {}
    feat = r.get("featureKey") or {}
    host = tags.get("Hostname") or (r.get("evalCtx") or {}).get("hostname")
    mid = str(r.get("mid") or tags.get("InstanceId") or host or "lacework-host")
    nvd = (((r.get("cveProps") or {}).get("metadata") or {}).get("NVD") or {})
    score = (nvd.get("CVSSv3") or {}).get("Score")
    pkg = feat.get("name")
    return CloudFinding(
        resource_id=tags.get("InstanceId") or mid,
        resource_name=host or mid,
        title=f"{cve} in {pkg}" if pkg else cve,
        description=(r.get("cveProps") or {}).get("description"),
        severity=norm_severity(r.get("severity")),
        cve_id=cve.upper() if cve.upper().startswith("CVE-") else None,
        cvss_score=score,
        component=f"{pkg} {feat.get('version_installed') or ''}".strip() if pkg else None,
        location=tags.get("Zone") or tags.get("Region"),
        ip_address=tags.get("InternalIp"),
        external_id=ext_id("LW-", f"{mid}:{cve}:{pkg or ''}"),
    )
