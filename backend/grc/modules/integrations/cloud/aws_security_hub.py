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
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from .api_gateway_base import GatewayApi, api_discovery_on, owner_from, upsert_found_apis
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
        "api_discovery": True,
    }

    def fetch_findings(self) -> List[CloudFinding]:
        boto3, _errs = _try_import_boto3()
        if boto3 is None:
            raise RuntimeError("boto3_not_installed")
        session = boto3.Session(**self._assume_role(boto3))
        out: List[CloudFinding] = []
        self.apis: Dict[str, GatewayApi] = {}  # API resources named in the findings (API discovery)
        for region in self.credentials.get("regions") or []:
            hub = session.client("securityhub", region_name=region)
            pages = hub.get_paginator("get_findings").paginate(
                Filters=_FILTERS, PaginationConfig={"PageSize": 100, "MaxItems": _MAX_FINDINGS - len(out)})
            for page in pages:
                for f in page.get("Findings", []):
                    out.append(_to_finding(f, region))
                    apis = [api_of(r, region) for r in f.get("Resources") or []]
                    self.apis.update((a.resource_id, a) for a in apis if a)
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
        result = upsert_findings(db, self.connector_id, self.provider, self.vendor, findings, result)
        if getattr(self, "apis", None) and api_discovery_on(self.credentials, default=True):
            from ....models import CloudConnector
            row = db.query(CloudConnector).filter(CloudConnector.id == self.connector_id).first()
            if row:
                result.extra["api_discovery"] = upsert_found_apis(db, row.tenant_id, self.provider, self.display_label,
                                                                  list(self.apis.values()))
        return result


def _execute_api(api_id: str, region: str, stage: str = "") -> str:
    return f"https://{api_id}.execute-api.{region}.amazonaws.com/{'' if stage == '$default' else stage}".rstrip("/")


def api_of(res: Dict[str, Any], region: str) -> Optional[GatewayApi]:
    """An API named by an ASFF resource: API Gateway REST / HTTP / WebSocket API or stage, AppSync GraphQL API.
    Base URLs match the AWS API Gateway connector's (execute-api host + stage), so both land on one asset."""
    rtype, rid = res.get("Type") or "", str(res.get("Id") or "")
    region = res.get("Region") or region
    d = ((res.get("Details") or {}).get(rtype)) or {}
    parts = rid.split("/")  # arn:aws:apigateway:<region>::/restapis|apis/<id>[/stages/<stage>]
    base = name = version = auth = None
    if rtype == "AwsApiGatewayV2Api":
        base, name, version = d.get("ApiEndpoint"), d.get("Name"), d.get("Version")
    elif rtype == "AwsApiGatewayRestApi":
        base, name, version = (_execute_api(d["Id"], region) if d.get("Id") else None), d.get("Name"), d.get("Version")
    elif rtype in ("AwsApiGatewayStage", "AwsApiGatewayV2Stage") and "stages" in parts:
        i = parts.index("stages")
        stage = d.get("StageName") or (parts[i + 1] if len(parts) > i + 1 else "")
        base, name = (_execute_api(parts[i - 1], region, stage) if i >= 1 else None), f"{parts[i - 1]} {stage}".strip()
    elif rtype == "AwsAppSyncGraphQlApi":
        api_id = d.get("ApiId") or d.get("Id")
        base = f"https://{api_id}.appsync-api.{region}.amazonaws.com/graphql" if api_id else None
        name, auth = d.get("Name"), d.get("AuthenticationType")
    else:
        return None
    types = (d.get("EndpointConfiguration") or {}).get("Types") or []
    return GatewayApi(resource_id=rid or str(base), name=name or rid.rsplit("/", 1)[-1], base_url=base,
                      version=version or None, auth_type=auth, owner=owner_from(res.get("Tags")),
                      internet_facing=(None if not types else "PRIVATE" not in types),
                      details={"resource_type": rtype, "region": region}, raw=res)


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
