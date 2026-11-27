"""AWS Security Hub connector.

Pulls active ASFF findings (Inspector, GuardDuty, Macie, Config, IAM Access
Analyzer, third-party products — everything Security Hub aggregates) from one
or more regions. Auth is identical to the Inspector connector: cross-account
STS assume-role with an External ID, temporary credentials only.

Required role permissions: securityhub:GetFindings, sts:GetCallerIdentity.
`boto3` is optional; without it health_check/sync report it cleanly.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from .aws_inspector import AwsInspectorConnector, _try_import_boto3
from .base import CloudFinding, ConnectorSyncResult, ext_id, norm_severity, upsert_findings

logger = logging.getLogger(__name__)

_MAX_FINDINGS = 5000  # shortcut: per-sync cap; raise if a client's hub is larger
_FILTERS = {
    "RecordState": [{"Value": "ACTIVE", "Comparison": "EQUALS"}],
    "WorkflowStatus": [{"Value": v, "Comparison": "EQUALS"} for v in ("NEW", "NOTIFIED")],
    "SeverityLabel": [{"Value": v, "Comparison": "EQUALS"} for v in ("CRITICAL", "HIGH", "MEDIUM", "LOW")],
}


class AwsSecurityHubConnector(AwsInspectorConnector):
    provider = "aws_security_hub"
    display_label = "AWS Security Hub"
    vendor = "aws"
    setup_summary = (
        "Same model as AWS Inspector: we never store an AWS key. Create a read-only IAM role "
        "trusted by the platform account with the External ID below, allow "
        "securityhub:GetFindings + sts:GetCallerIdentity, and paste the role ARN and regions."
    )
    credentials_template = {
        "role_arn": "arn:aws:iam::<your-aws-account>:role/CAIVA-SecurityHub-Reader",
        "external_id": "",
        "regions": ["us-east-1"],
    }

    def fetch_findings(self) -> List[CloudFinding]:
        boto3, _errs = _try_import_boto3()
        if boto3 is None:
            raise RuntimeError("boto3_not_installed")
        session = boto3.Session(**self._assume_role(boto3))
        out: List[CloudFinding] = []
        for region in self.credentials.get("regions") or []:
            hub = session.client("securityhub", region_name=region)
            pages = hub.get_paginator("get_findings").paginate(
                Filters=_FILTERS, PaginationConfig={"PageSize": 100, "MaxItems": _MAX_FINDINGS - len(out)})
            for page in pages:
                out.extend(_to_finding(f, region) for f in page.get("Findings", []))
            if len(out) >= _MAX_FINDINGS:
                break
        return out

    def sync(self, db: Session) -> ConnectorSyncResult:
        result = ConnectorSyncResult()
        try:
            findings = self.fetch_findings()
        except Exception as exc:  # noqa: BLE001
            result.errors.append(f"fetch:{str(exc)[:200]}")
            return result
        result.extra["fetched"] = len(findings)
        return upsert_findings(db, self.connector_id, self.provider, self.vendor, findings, result)


def _to_finding(f: Dict[str, Any], region: str) -> CloudFinding:
    res = (f.get("Resources") or [{}])[0]
    vuln = (f.get("Vulnerabilities") or [{}])[0]
    cve = vuln.get("Id") if str(vuln.get("Id") or "").upper().startswith("CVE-") else None
    cvss = next((c.get("BaseScore") for c in vuln.get("Cvss") or [] if c.get("BaseScore") is not None), None)
    pkg = (vuln.get("VulnerablePackages") or [{}])[0]
    res_id = res.get("Id") or f.get("AwsAccountId") or "aws-account"
    return CloudFinding(
        resource_id=res_id,
        resource_name=res_id.rsplit("/", 1)[-1].rsplit(":", 1)[-1],
        title=f.get("Title") or cve or "Security Hub finding",
        description=f.get("Description"),
        severity=norm_severity((f.get("Severity") or {}).get("Label")),
        cve_id=cve.upper() if cve else None,
        cvss_score=cvss,
        component=pkg.get("Name"),
        location=res.get("Region") or region,
        external_id=ext_id("SH-", f.get("Id")),
    )
