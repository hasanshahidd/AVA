"""Oracle Cloud Infrastructure — Cloud Guard connector.

Pulls active Cloud Guard problems (configuration and activity detector hits,
per resource) for the whole tenancy via the OCI Python SDK:

    CloudGuardClient.list_problems(compartment_id=<tenancy>, compartment_id_in_subtree=True,
                                   access_level="ACCESSIBLE", lifecycle_state="ACTIVE")

Auth: an OCI API signing key for a read-only IAM user (user OCID, tenancy
OCID, key fingerprint, PEM private key, home region). The user's group needs
`allow group <g> to read cloud-guard-family in tenancy`.

`oci` is an optional dependency, the same pattern as boto3 / the Azure SDK:
without it health_check and sync report it cleanly.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Dict, List

from .base import (CloudFinding, ConnectorCredentialsInvalid, ConnectorHealth,
                   FindingsCloudConnector, ext_id, norm_severity)

logger = logging.getLogger(__name__)

_OCID = re.compile(r"^ocid1\.[a-z]+\.oc\d+\.[a-z0-9-]*\.[a-z0-9]+$")
_MAX_FINDINGS = 10000  # shortcut: per-sync cap; raise for very large tenancies
# Cloud Guard risk levels: CRITICAL, HIGH, MEDIUM, LOW, MINOR.
_RISK = {"MINOR": "low"}


def _now() -> str:
    return datetime.utcnow().isoformat()


def _try_import_oci():
    try:
        import oci  # type: ignore
        return oci
    except Exception:
        return None


class OciCloudGuardConnector(FindingsCloudConnector):
    provider = "oci_cloud_guard"
    display_label = "Oracle Cloud Guard"
    vendor = "oci"
    credentials_schema = {
        "type": "object",
        "required": ["tenancy_ocid", "user_ocid", "fingerprint", "private_key", "region"],
        "properties": {k: {"type": "string"} for k in
                       ("tenancy_ocid", "user_ocid", "fingerprint", "private_key", "region")},
    }
    credentials_template = {"tenancy_ocid": "ocid1.tenancy.oc1..", "user_ocid": "ocid1.user.oc1..",
                            "fingerprint": "aa:bb:...", "private_key": "-----BEGIN PRIVATE KEY-----\n...",
                            "region": "me-jeddah-1"}
    setup_summary = ("Create a read-only OCI user whose group may 'read cloud-guard-family in tenancy', "
                     "add an API signing key, and paste the OCIDs, fingerprint, PEM private key and home "
                     "region. The private key is encrypted at rest.")

    def validate_credentials(self, payload: Dict[str, Any]) -> None:
        p = payload or {}
        for key in self.credentials_schema["required"]:
            if not str(p.get(key) or "").strip():
                raise ConnectorCredentialsInvalid(f"{key} is required.")
        for key in ("tenancy_ocid", "user_ocid"):
            if not _OCID.match(p[key].strip()):
                raise ConnectorCredentialsInvalid(f"{key} doesn't look like an OCI OCID.")
        if "PRIVATE KEY" not in p["private_key"]:
            raise ConnectorCredentialsInvalid("private_key must be the PEM key contents.")

    def _client(self, oci):
        c = self.credentials
        config = {"tenancy": c["tenancy_ocid"], "user": c["user_ocid"], "fingerprint": c["fingerprint"],
                  "key_content": c["private_key"], "region": c["region"]}
        oci.config.validate_config(config)
        return oci.cloud_guard.CloudGuardClient(config)

    def health_check(self) -> ConnectorHealth:
        try:
            self.validate_credentials(self.credentials)
        except ConnectorCredentialsInvalid as exc:
            return ConnectorHealth(status="error", detail=str(exc), checked_at=_now())
        oci = _try_import_oci()
        if oci is None:
            return ConnectorHealth(status="error", detail="The 'oci' SDK is not installed.", checked_at=_now())
        try:
            self._client(oci).list_problems(compartment_id=self.credentials["tenancy_ocid"], limit=1)
            return ConnectorHealth(status="ok", detail="OCI Cloud Guard reachable.", checked_at=_now())
        except Exception as exc:
            return ConnectorHealth(status="error", detail=f"OCI error: {exc.__class__.__name__}", checked_at=_now())

    def fetch_findings(self) -> List[CloudFinding]:
        oci = _try_import_oci()
        if oci is None:
            raise RuntimeError("oci_sdk_not_installed")
        problems = oci.pagination.list_call_get_all_results(
            self._client(oci).list_problems,
            compartment_id=self.credentials["tenancy_ocid"], compartment_id_in_subtree=True,
            access_level="ACCESSIBLE", lifecycle_state="ACTIVE").data
        return [_to_finding(p) for p in list(problems)[:_MAX_FINDINGS]]


def _to_finding(p: Any) -> CloudFinding:
    risk = str(getattr(p, "risk_level", "") or "").upper()
    rule = getattr(p, "detector_rule_id", None) or "Cloud Guard problem"
    details = getattr(p, "description", None) or getattr(p, "recommendation", None)
    return CloudFinding(
        resource_id=getattr(p, "resource_id", None) or getattr(p, "id", "oci-resource"),
        resource_name=getattr(p, "resource_name", None) or getattr(p, "resource_id", "oci-resource"),
        title=rule.replace("_", " ").title() if rule.isupper() else rule,
        description=details,
        severity=_RISK.get(risk) or norm_severity(risk),
        component=getattr(p, "resource_type", None),
        location=getattr(p, "region", None),
        external_id=ext_id("OCI-", getattr(p, "id", "")),
    )
