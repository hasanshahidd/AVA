"""Palo Alto Prisma Cloud (CSPM) connector.

Pulls open policy alerts (misconfigurations, network exposure, IAM, and
vulnerability policies) through the Prisma Cloud API:

    POST {api_url}/login      {"username": <access key id>, "password": <secret>} → {"token"}
    POST {api_url}/v2/alert   (detailed, paged with nextPageToken)

The JWT goes in `x-redlock-auth`. api_url is the stack API host, e.g.
https://api.prismacloud.io, https://api2.eu.prismacloud.io. The access key's
role needs alert read (e.g. "Account Group Read Only").
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List

import requests

from .base import (CloudFinding, ConnectorCredentialsInvalid, ConnectorHealth,
                   FindingsCloudConnector, ext_id, norm_severity)

logger = logging.getLogger(__name__)

_PAGE = 1000
_MAX_FINDINGS = 10000  # shortcut: per-sync cap; raise for very large estates


def _now() -> str:
    return datetime.utcnow().isoformat()


class PrismaCloudConnector(FindingsCloudConnector):
    provider = "prisma_cloud"
    display_label = "Prisma Cloud"
    vendor = "prisma"
    credentials_schema = {
        "type": "object",
        "required": ["api_url", "access_key_id", "secret_key"],
        "properties": {"api_url": {"type": "string"}, "access_key_id": {"type": "string"},
                       "secret_key": {"type": "string"}},
    }
    credentials_template = {"api_url": "https://api.prismacloud.io", "access_key_id": "", "secret_key": ""}
    setup_summary = ("Create a Prisma Cloud access key (Settings → Access Control → Access Keys) on a "
                     "read-only role and paste it with your stack's API URL. The secret is encrypted at rest.")

    def validate_credentials(self, payload: Dict[str, Any]) -> None:
        for key in ("api_url", "access_key_id", "secret_key"):
            if not str((payload or {}).get(key) or "").strip():
                raise ConnectorCredentialsInvalid(f"{key} is required.")
        if not payload["api_url"].startswith("https://"):
            raise ConnectorCredentialsInvalid("api_url must be an https:// Prisma Cloud API URL.")

    def _base(self) -> str:
        return self.credentials["api_url"].rstrip("/")

    def _token(self) -> str:
        resp = requests.post(f"{self._base()}/login", timeout=20, json={
            "username": self.credentials["access_key_id"], "password": self.credentials["secret_key"]})
        if resp.status_code != 200 or not (resp.json() or {}).get("token"):
            raise RuntimeError(f"Prisma Cloud login failed ({resp.status_code})")
        return resp.json()["token"]

    def _alerts(self, token: str, body: Dict[str, Any]) -> Dict[str, Any]:
        resp = requests.post(f"{self._base()}/v2/alert", json=body, timeout=60,
                             headers={"x-redlock-auth": token, "Content-Type": "application/json"})
        if resp.status_code != 200:
            raise RuntimeError(f"Prisma Cloud /v2/alert returned {resp.status_code}")
        return resp.json() or {}

    def health_check(self) -> ConnectorHealth:
        try:
            self.validate_credentials(self.credentials)
            self._token()
            return ConnectorHealth(status="ok", detail="Prisma Cloud login accepted.", checked_at=_now())
        except Exception as exc:
            return ConnectorHealth(status="error", detail=str(exc)[:300], checked_at=_now())

    def fetch_findings(self) -> List[CloudFinding]:
        token = self._token()
        body: Dict[str, Any] = {
            "detailed": True, "limit": _PAGE,
            "timeRange": {"type": "to_now", "value": "epoch"},
            "filters": [{"name": "alert.status", "operator": "=", "value": "open"}],
        }
        out: List[CloudFinding] = []
        while len(out) < _MAX_FINDINGS:
            page = self._alerts(token, body)
            out.extend(_to_finding(a) for a in page.get("items") or [])
            if not page.get("nextPageToken"):
                break
            body = {**body, "pageToken": page["nextPageToken"]}
        return out[:_MAX_FINDINGS]


def _to_finding(a: Dict[str, Any]) -> CloudFinding:
    policy = a.get("policy") or {}
    res = a.get("resource") or {}
    rec = policy.get("recommendation")
    desc = policy.get("description")
    return CloudFinding(
        resource_id=res.get("rrn") or res.get("id") or "prisma-resource",
        resource_name=res.get("name") or res.get("id") or "prisma-resource",
        title=policy.get("name") or "Prisma Cloud alert",
        description=f"{desc}\n\nRemediation: {rec}" if desc and rec else desc or rec,
        severity=norm_severity(policy.get("severity")),
        location=res.get("region") or res.get("regionId"),
        component=res.get("resourceType"),
        external_id=ext_id("PC-", a.get("id")),
    )
