"""Track A — Abstract base + result types for cloud connectors.

Every connector implements three operations:

  * `validate_credentials(payload)` — does the provider accept these keys?
    Called at admin-page save time; rejects on invalid creds *before* the
    encrypted blob hits the DB so we never store something that can't sync.
  * `health_check()` — quick "is the provider reachable, are creds still
    good?" probe. Fires from the admin page health pill + a daily Celery
    beat (not in this PR).
  * `sync(db)` — fetch assets + vulns + advisories, write them through the
    normalized data layer (Track B, deferred). Returns a `ConnectorSyncResult`
    so the orchestrator can record counts/errors uniformly.

Concrete adapters live in `aws_inspector.py`, `azure_defender.py`,
`gcp_scc.py`. Adapters are registered on import via `register_connector()`;
the package's `__init__.py` imports each one so the registry is populated
before the orchestrator boots.

Failure semantics:
  * `validate_credentials` raises `ConnectorCredentialsInvalid` with a
    user-safe message on bad keys, or returns `None` on success.
  * `health_check` returns a `ConnectorHealth` — never raises.
  * `sync` returns a `ConnectorSyncResult` — never raises; per-record
    failures roll up into `errors` so a single bad finding doesn't poison
    the whole run.
"""
from __future__ import annotations

import abc
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Type

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class ConnectorCredentialsInvalid(ValueError):
    """Raised from `validate_credentials` with a user-safe message. Caller
    maps to 400. Don't include cloud-provider error codes that could leak
    account identifiers — the message goes back to the operator."""


@dataclass
class ConnectorHealth:
    """Snapshot from `health_check()`. Stored on `CloudConnector.health_metrics`
    and `last_health_status` so the admin page can render a colored pill."""
    status: str  # "ok", "degraded", "error"
    detail: Optional[str] = None
    latency_ms: Optional[int] = None
    checked_at: Optional[str] = None  # ISO timestamp, populated by the caller


@dataclass
class ConnectorSyncResult:
    """Return value from `sync()`. The orchestrator records the counts so
    operators can see "imported 47 assets / 312 vulns / 0 errors" without
    parsing logs."""
    assets_new: int = 0
    assets_updated: int = 0
    vulnerabilities_new: int = 0
    vulnerabilities_updated: int = 0
    errors: List[str] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)


# ─── Registry ────────────────────────────────────────────────────────────────
# Maps `CloudConnector.provider` strings to concrete classes. Populated by
# `register_connector()`; the cloud package's __init__ pre-imports every
# adapter so the registry is filled before any orchestrator query runs.

PROVIDER_REGISTRY: Dict[str, Type["CloudConnectorBase"]] = {}


def register_connector(cls: Type["CloudConnectorBase"]) -> Type["CloudConnectorBase"]:
    if not getattr(cls, "provider", None):
        raise ValueError(f"{cls.__name__} must set a non-empty `provider` class attribute.")
    PROVIDER_REGISTRY[cls.provider] = cls  # type: ignore[index]
    return cls


def get_connector_class(provider: str) -> Optional[Type["CloudConnectorBase"]]:
    return PROVIDER_REGISTRY.get((provider or "").strip().lower())


# ─── Abstract base ───────────────────────────────────────────────────────────


class CloudConnectorBase(abc.ABC):
    """Subclass + set `provider` and `display_label`, then implement the
    three abstract methods. The orchestrator instantiates one adapter per
    `CloudConnector` row, passing the decrypted credentials and the
    `CloudConnector.id` for stamping back results."""

    #: Stable provider string. Must match `CloudConnector.provider`.
    provider: str = ""
    #: Human-readable label shown in the admin page picker.
    display_label: str = ""
    #: JSON schema-ish description of the credentials shape this connector
    #: expects. Used by the admin page to render the right form fields.
    credentials_schema: Dict[str, Any] = {}
    #: Prefilled credentials JSON + one-paragraph security note served by
    #: /cloud-connectors/setup-info for providers without a bespoke guide.
    credentials_template: Dict[str, Any] = {}
    setup_summary: str = ""

    def __init__(self, connector_id: int, credentials: Optional[Dict[str, Any]] = None) -> None:
        self.connector_id = connector_id
        self.credentials = credentials or {}

    # Subclasses override these three:

    @abc.abstractmethod
    def validate_credentials(self, payload: Dict[str, Any]) -> None:
        """Raise `ConnectorCredentialsInvalid` if `payload` won't work."""
        ...

    @abc.abstractmethod
    def health_check(self) -> ConnectorHealth:
        """Quick liveness/auth probe. Should complete in <5s."""
        ...

    @abc.abstractmethod
    def sync(self, db: Session) -> ConnectorSyncResult:
        """Full sync. Writes via the normalized data layer (Track B); for
        now adapters may write directly to `ITAsset` + `Vulnerability` as
        long as they keep the `last_seen_source` field populated."""
        ...


# ─── Findings-based connectors (REST CNAPP / posture APIs) ──────────────────


@dataclass
class CloudFinding:
    """One vendor finding, normalised for the register. `resource_id` keys the
    cloud asset; `external_id` keys the vulnerability (<=50 chars, see ext_id)."""
    resource_id: str
    resource_name: str
    title: str
    severity: str
    external_id: str
    cve_id: Optional[str] = None
    description: Optional[str] = None
    cvss_score: Optional[float] = None
    component: Optional[str] = None
    location: Optional[str] = None
    ip_address: Optional[str] = None


def ext_id(prefix: str, raw: Any) -> str:
    """Stable vuln_id from a vendor id. vuln_id is 50 chars; long ids (ARNs,
    OCIDs) are hashed instead of truncated so two findings never collide."""
    import hashlib
    raw = str(raw)
    if len(prefix) + len(raw) <= 50:
        return f"{prefix}{raw}"
    return f"{prefix}{hashlib.sha256(raw.encode()).hexdigest()[:50 - len(prefix)]}"


_SEVERITIES = {"critical", "high", "medium", "low", "info"}


def norm_severity(value: Any, default: str = "medium") -> str:
    word = str(value or "").strip().lower()
    if word in ("informational", "information", "minor", "none"):
        return "info" if word != "minor" else "low"
    return word if word in _SEVERITIES else default


def upsert_findings(db: Session, connector_id: int, source: str, vendor: str,
                    findings: List[CloudFinding], result: ConnectorSyncResult) -> ConnectorSyncResult:
    """Write findings through the normalized data layer (same helpers the
    Inspector / Defender / SCC connectors use): one cloud asset per resource,
    one vulnerability per finding, linked. Per-finding failures roll into
    `result.errors`; never raises."""
    from ....models import CloudConnector
    from ....services import normalized_assets as na

    connector = db.query(CloudConnector).filter(CloudConnector.id == connector_id).first()
    if not connector:
        result.errors.append("connector_row_not_found")
        return result
    assets: Dict[str, int] = {}
    for f in findings:
        try:
            cloud_id = f"{vendor}:{f.resource_id}"
            if cloud_id not in assets:
                asset, was_new = na.upsert_cloud_asset(
                    db, tenant_id=connector.tenant_id, source=source, cloud_resource_id=cloud_id,
                    name=f.resource_name or f.resource_id, asset_type="cloud",
                    ip_address=f.ip_address, vendor=vendor, location=f.location)
                assets[cloud_id] = asset.id
                if was_new:
                    result.assets_new += 1
                else:
                    result.assets_updated += 1
            _v, was_new = na.upsert_cloud_vulnerability(
                db, tenant_id=connector.tenant_id, source=source, cve_id=f.cve_id,
                title=f.title, description=f.description, severity=f.severity,
                cvss_score=f.cvss_score, affected_component=f.component,
                affected_host=cloud_id, asset_id=assets[cloud_id], external_id=f.external_id)
            if was_new:
                result.vulnerabilities_new += 1
            else:
                result.vulnerabilities_updated += 1
        except Exception as exc:  # noqa: BLE001 — one bad finding must not poison the run
            result.errors.append(f"finding:{exc.__class__.__name__}")
    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("%s sync commit failed", source)
        result.errors.append("commit_failed")
    return result


class FindingsCloudConnector(CloudConnectorBase):
    """Base for REST connectors: implement validate_credentials, health_check
    and fetch_findings(); sync() does the register write."""

    vendor: str = ""

    @abc.abstractmethod
    def fetch_findings(self) -> List[CloudFinding]:
        """Pull open findings from the vendor. May raise; sync() records it."""

    def sync(self, db: Session) -> ConnectorSyncResult:
        result = ConnectorSyncResult()
        try:
            self.validate_credentials(self.credentials)
            findings = self.fetch_findings()
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s fetch failed: %s", self.provider, exc)
            result.errors.append(f"fetch:{str(exc)[:200]}")
            return result
        result.extra["fetched"] = len(findings)
        return upsert_findings(db, self.connector_id, self.provider, self.vendor, findings, result)
