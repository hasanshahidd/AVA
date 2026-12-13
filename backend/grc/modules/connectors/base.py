"""Connector adapter base classes.

Each connector category exposes a slightly different shape — ticketing
pushes outbound and syncs status back, SIEM pulls events, transcription
pulls recordings + transcripts — but all share `test_connection()` and
a category-specific `run_sync()` operation.

Concrete adapters subclass the category-specific base and implement the
abstract methods. The router calls `test_connection()` on save and
`run_sync()` on the scheduled or on-demand sync.

Every adapter takes its credentials + config dict in `__init__` so the
router never has to know provider-specific shapes.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# Per-sync read limits, high on purpose: a connector must never silently drop data (owner rule). A sync that
# reaches one is flagged on its history row (details["truncated"]) and logged, so the gap is seen, not lost.
# shortcut: a sync holds its records in memory; stream them page by page if a tenant outgrows these.
SYNC_LIMITS = {"devices": 50_000, "events": 20_000, "exploits": 20_000, "transcripts": 1_000,
               "assets": 50_000, "cis": 50_000, "tickets": 50_000, "users": 200_000,
               "software": 300_000, "vulns": 300_000}  # rows of a fleet-wide software / CVE export


# The sync history row (Risk Posture alerts, RCA, the asset alerts tab read it) keeps at most this many events.
# shortcut: the rest are counted, not stored; move events to their own table if a tenant needs every one kept.
EVENTS_KEPT = 2_000
_SEV_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def note_truncated(result: "SyncResult", kind: str, got: int) -> None:
    """Flag a read that stopped at its limit, so the sync history shows that records were left unread."""
    if got >= SYNC_LIMITS[kind]:
        result.details.setdefault("truncated", []).append(kind)
        logger.warning("connector sync read hit the %s limit (%d); the rest was not read", kind, got)


# ─── Shared dataclasses ─────────────────────────────────────────────

@dataclass
class ConnectionTestResult:
    """Returned by `test_connection()` on every adapter."""
    success: bool
    message: str
    server_version: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SyncResult:
    """Returned by `run_sync()` on every adapter.

    The router persists this into `IntegrationConnection.last_sync_stats`
    and adds a `SyncHistory` row from it.
    """
    success: bool
    items_pushed: int = 0
    items_pulled: int = 0
    items_updated: int = 0
    items_closed: int = 0
    errors: List[str] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)


# ─── Base + category bases ──────────────────────────────────────────

class BaseConnectorAdapter(ABC):
    """Common parent of every connector category.

    Subclasses do NOT call this directly — they implement one of the
    category base classes below.
    """

    # Subclasses set these as class attributes so the registry can
    # describe them without instantiating.
    provider: str = ""
    category: str = ""

    def __init__(
        self,
        *,
        console_url: Optional[str],
        credentials: Dict[str, Any],
        config: Optional[Dict[str, Any]] = None,
        oauth_tokens: Optional[Dict[str, Any]] = None,
        verify_ssl: bool = True,
    ):
        self.console_url = (console_url or "").rstrip("/")
        self.credentials = credentials or {}
        self.config = config or {}
        self.oauth_tokens = oauth_tokens or {}
        self.verify_ssl = verify_ssl

    @abstractmethod
    def test_connection(self) -> ConnectionTestResult:
        """Verify credentials work against the live API. Must be cheap —
        the admin save flow blocks on it.
        """

    # `run_sync()` is intentionally NOT abstract here — each category
    # base class declares its own signature.


# ─── Ticketing (ServiceNow / BMC) ───────────────────────────────────

@dataclass
class TicketRequest:
    """Vuln or exception data being pushed to a ticketing system."""
    kind: str  # "vulnerability" | "exception"
    summary: str
    description: str
    severity: str  # critical | high | medium | low
    external_id: str  # vuln/exception PK in our DB
    assignment_group: Optional[str] = None
    extra_fields: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TicketStatus:
    """Reply from the ticketing system describing one ticket's state."""
    external_id: str   # ticket id in the remote system (e.g. INC0010234)
    status: str        # raw status in their system
    normalised_status: str  # one of: new, in_progress, on_hold, resolved, closed, cancelled
    last_updated_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    resolution_note: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ExternalComment:
    """One comment / work note on an external record, as plain text."""
    id: str
    body: str
    public: bool = True
    author: Optional[str] = None
    created_at: Optional[datetime] = None


@dataclass
class ExternalRecord:
    """An external record's two-way-sync fields. status / priority / group are the
    tool's own raw values (what the mapping screen's "external" column holds);
    assignee is an email."""
    external_id: str
    status: Optional[str] = None
    normalised_status: Optional[str] = None   # new | in_progress | on_hold | resolved | closed | cancelled
    priority: Optional[str] = None
    assignee: Optional[str] = None
    group: Optional[str] = None
    resolution: Optional[str] = None
    updated_at: Optional[datetime] = None
    comments: List[ExternalComment] = field(default_factory=list)


@dataclass
class AssetTicket:
    """One OPEN ticket and the device / CI the tool itself links it to (its CI, asset or object field),
    for the per-asset ticket summary (sync_runner). Identity comes from that link, never from ticket text.
    No requester and no free text."""
    ticket_id: str
    kind: str = "incident"            # incident | change
    priority: Optional[str] = None    # the tool's raw value, in the vocabulary of `priority_defaults`
    state: Optional[str] = None
    category: Optional[str] = None
    title: Optional[str] = None       # the short summary line only
    opened_at: Optional[datetime] = None
    ci_id: Optional[str] = None
    name: Optional[str] = None
    host_name: Optional[str] = None
    ip_address: Optional[str] = None
    serial_number: Optional[str] = None
    mac_address: Optional[str] = None
    # SLA, where the tool reports it: its own breach flag, else the resolve-by time it set (past = overdue)
    overdue: Optional[bool] = None
    due_at: Optional[datetime] = None
    # The tool's whole ticket record (custom fields, SLA, linked CIs...); kept minus personal keys and free text.
    raw: Dict[str, Any] = field(default_factory=dict)


_WEBHOOK_ID_KEYS = ("ticket_id", "request_id", "incident_number", "number", "key", "id")


class TicketingAdapter(BaseConnectorAdapter):
    """Outbound ticket push + bidirectional status sync."""
    category = "ticketing"

    # ── Two-way Help Desk sync (itsm_integrations.sync_engine) ──────────
    # Fields the tool exposes (status, priority, assignee, group, resolution). A field
    # not in `readable` is never diffed inbound; one not in `writable` is never pushed
    # (a resolution then goes out as a public comment).
    readable: frozenset = frozenset()
    writable: frozenset = frozenset()
    supports_attachments: bool = False
    # Inbound webhook check: "token" (X-CAIVA-Token or X-CAIVA-Signature HMAC header),
    # "hub_sha256" (X-Hub-Signature), "zendesk" (Zendesk signed webhooks), None = poll only.
    webhook_mode: Optional[str] = "token"
    # Suggested mapping rows: normalised status -> raw status; severity -> raw priority.
    status_defaults: Dict[str, str] = {}
    priority_defaults: Dict[str, str] = {}

    def get_record(self, external_id: str) -> Optional[ExternalRecord]:
        """Current two-way fields + comments of one record; None when it no longer exists."""
        raise NotImplementedError("two-way sync is not supported by this connector")

    def push_changes(self, external_id: str, changes: Dict[str, Any]) -> None:
        """Write raw values for fields in `writable` (keys: status, priority, assignee,
        group, resolution). Raises on failure."""
        raise NotImplementedError("two-way sync is not supported by this connector")

    def add_comment(self, external_id: str, text: str, public: bool) -> None:
        """Add a public comment (public=True) or an internal work note."""
        raise NotImplementedError("two-way sync is not supported by this connector")

    def add_attachment(self, external_id: str, filename: str, content: bytes, content_type: str) -> None:
        raise NotImplementedError("this connector cannot receive attachments")

    def record_url(self, external_id: str) -> Optional[str]:
        """Link to the record in the tool's own UI, when it has a stable one."""
        return None

    # ── Per-asset templates (sync_runner._write_ticket_assets) ──────────
    # Kinds fetch_asset_tickets reads in full: "change" in it means open changes are counted.
    asset_ticket_kinds: frozenset = frozenset({"incident"})

    def fetch_asset_tickets(self, *, limit: int = 5000) -> Optional[List[AssetTicket]]:
        """Open tickets that name a CI / asset. None = not supported or not configured (the asset
        summaries are then left alone); [] = read, nothing open."""
        return None

    def fetch_assets(self, *, limit: int = 5000) -> List["ConfigurationItem"]:
        """The tool's own asset module, when it has one and no separate CMDB connector covers it."""
        return []

    @staticmethod
    def webhook_record_id(payload: Any) -> Optional[str]:
        """The record id a webhook body names: issue.key (Jira), ticket.id / detail.id,
        or a top-level ticket_id / request_id / incident_number / number / key / id."""
        if not isinstance(payload, dict):
            return None
        for outer, inner in (("issue", "key"), ("ticket", "id"), ("detail", "id")):
            nested = payload.get(outer)
            if isinstance(nested, dict) and nested.get(inner) not in (None, ""):
                return str(nested[inner])
        for k in _WEBHOOK_ID_KEYS:
            if payload.get(k) not in (None, "") and not isinstance(payload[k], (dict, list)):
                return str(payload[k]).strip()
        return None

    @abstractmethod
    def create_ticket(self, request: TicketRequest) -> str:
        """Create a ticket. Return the ticket's external id."""

    @abstractmethod
    def update_ticket(self, external_id: str, fields: Dict[str, Any]) -> bool:
        """Update an existing ticket. Return True on success."""

    @abstractmethod
    def close_ticket(self, external_id: str, resolution_note: str) -> bool:
        """Close / resolve a ticket."""

    @abstractmethod
    def fetch_statuses(self, external_ids: List[str]) -> List[TicketStatus]:
        """Pull current status for a batch of tickets the platform has
        already pushed. Used by the inbound-sync side of the ticketing
        flow so resolutions in ServiceNow propagate back to GRC."""

    def run_sync(self, *, requests: List[TicketRequest], known_ids: List[str]) -> SyncResult:
        """Default orchestration: push new `requests`, fetch statuses for
        `known_ids`. Concrete adapters can override for richer flows.
        """
        result = SyncResult(success=True)
        for req in requests:
            try:
                ext_id = self.create_ticket(req)
                result.items_pushed += 1
                result.details.setdefault("created", []).append(
                    {"external_id": ext_id, "kind": req.kind, "ours": req.external_id}
                )
            except Exception as exc:
                logger.exception("create_ticket failed")
                result.errors.append(f"create_ticket: {exc}")
        if known_ids:
            try:
                statuses = self.fetch_statuses(known_ids)
                result.items_updated += len(statuses)
                result.details["statuses"] = [
                    {
                        "external_id": s.external_id,
                        "status": s.normalised_status,
                        "raw_status": s.status,
                    }
                    for s in statuses
                ]
            except Exception as exc:
                logger.exception("fetch_statuses failed")
                result.errors.append(f"fetch_statuses: {exc}")
        result.success = not result.errors
        return result


# ─── SIEM (Splunk / Wazuh / QRadar) ─────────────────────────────────

@dataclass
class SecurityEvent:
    """Normalised event pulled from a SIEM."""
    source_event_id: str
    timestamp: datetime
    severity: str  # critical | high | medium | low | info
    rule_name: str
    cve_ids: List[str] = field(default_factory=list)
    affected_host: Optional[str] = None
    affected_ip: Optional[str] = None   # the event's source / client IP
    message: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)
    # Identity feeds: who signed in, whether MFA was used, whether the account is privileged.
    # None = the vendor's event doesn't say (never guessed).
    user: Optional[str] = None
    mfa: Optional[bool] = None
    privileged: Optional[bool] = None


@dataclass
class EndpointDevice:
    """One endpoint as an EDR console reports it (device inventory beside detections)."""
    device_id: str
    host_name: Optional[str] = None
    ip_address: Optional[str] = None
    mac_address: Optional[str] = None
    serial_number: Optional[str] = None
    os_name: Optional[str] = None
    agent_status: Optional[str] = None   # online | offline | stale | ... from the vendor's status / last-seen
    isolated: Optional[bool] = None      # network-contained by the EDR; None = the API doesn't say
    last_seen: Optional[datetime] = None
    # The vendor's own record; only the provider's registered asset_fields are kept from it (never stored whole).
    raw: Dict[str, Any] = field(default_factory=dict)
    # Optional extra reads, in the shapes the host agent stores them. None = not read (the asset keeps what it has).
    software: Optional[List[Dict[str, Any]]] = None         # installed programs [{name, version, vendor, source}]
    vulnerabilities: Optional[List[Dict[str, Any]]] = None  # open CVEs [{cve, software, version, severity, cvss, ...}]
    vulnerabilities_complete: bool = True                    # False when the read stopped at its limit: never close any
    host_reads: Optional[Dict[str, Dict[str, Any]]] = None  # agent-shape blocks (platform_properties.<key>), e.g. "defender"
    # True when this sync read only part of the device's reports (its per-device reads wait for a later sync):
    # the asset keeps every earlier field this record lacks.
    partial: bool = False
    # With `software`: the names of the programs this sync read, when a per-application read goes round over
    # syncs; the asset's other programs from this connector stay (connector_asset.land_software). None = whole list.
    software_scope: Optional[set] = None


@dataclass
class AppGrant:
    """A third-party app that a user (or an admin, for every user) granted access to the organisation's identity
    or data: an OAuth consent, an app assignment or an issued token. Read by AI Discovery (plan §8.12)."""
    app_name: str
    app_id: Optional[str] = None
    hosts: List[str] = field(default_factory=list)   # DNS names the app is known by (homepage, sign-in / reply URLs)
    user: Optional[str] = None                       # sign-in name / email; None = granted for every user
    scopes: List[str] = field(default_factory=list)


# keep(app_name, hosts) -> bool: which apps are worth expanding to their users (saves one call per other app)
AppFilter = Callable[[str, List[str]], bool]


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def agent_status_from_last_seen(last_seen: Optional[datetime], *, stale_after_days: int = 7) -> Optional[str]:
    """For vendors that give only a last-seen time: seen within a day = online, within
    `stale_after_days` = offline, older = stale. None when the vendor gives no time."""
    if last_seen is None:
        return None
    seen = last_seen if last_seen.tzinfo else last_seen.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - seen
    if age.days < 1:
        return "online"
    return "offline" if age.days < stale_after_days else "stale"


class SiemAdapter(BaseConnectorAdapter):
    """Inbound: pull active-exploit / alert events from a SIEM."""
    category = "siem"
    # SIEM / identity feeds whose device list is extra: a missing device permission is noted, never fails the events sync.
    devices_optional: bool = False

    @abstractmethod
    def fetch_events(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[SecurityEvent]:
        """Pull events newer than `since`. Adapter is responsible for
        translating its query language (SPL, KQL, AQL) into the right
        request.
        """

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """EDR device inventory (agent health + isolation). EDR adapters whose vendor API
        lists devices override this; SIEM / identity event feeds have no devices."""
        return []

    def fetch_app_grants(self, *, keep: Optional[AppFilter] = None) -> List[AppGrant]:
        """Third-party apps people granted access to (identity providers that can list them override this).
        `keep` limits the per-user expansion to the apps it accepts. Raises on an HTTP / permission error."""
        return []

    def run_sync(self, *, since: Optional[datetime] = None) -> SyncResult:
        result = SyncResult(success=True)
        try:
            events = self.fetch_events(since=since, limit=SYNC_LIMITS["events"])
            result.items_pulled = len(events)
            note_truncated(result, "events", len(events))
            if len(events) > EVENTS_KEPT:  # every event was read; the history row keeps the worst / newest
                result.details["events_total"] = len(events)
                events = sorted(events, key=lambda e: (_SEV_RANK.get(str(e.severity or "").lower(), 0),
                                                       _iso_utc(e.timestamp) or ""), reverse=True)[:EVENTS_KEPT]
            result.details["events"] = [
                {
                    "id": e.source_event_id,
                    "severity": e.severity,
                    "cves": e.cve_ids,
                    "host": e.affected_host,
                    "ip": e.affected_ip,
                    "timestamp": _iso_utc(e.timestamp),  # the event's own time, not the sync time
                    "rule": e.rule_name,
                    "user": e.user,
                    "mfa": e.mfa,
                    "privileged": e.privileged,
                }
                for e in events
            ]
        except Exception as exc:
            logger.exception("SIEM fetch_events failed")
            result.success = False
            result.errors.append(str(exc))
        self.devices: List[EndpointDevice] = []   # the sync runner writes each one onto its asset
        try:
            devices = self.devices = self.fetch_devices(limit=SYNC_LIMITS["devices"])
            note_truncated(result, "devices", len(devices))
        except Exception as exc:  # noqa: BLE001 — inventory failing must not hide the detections
            if self.devices_optional:
                logger.warning("%s device list skipped: %s", self.provider, exc)
                result.details["devices_error"] = str(exc)[:500]
            else:
                logger.exception("EDR fetch_devices failed")
                result.success = False
                result.errors.append(f"devices: {exc}")
        else:
            if devices:
                result.details["devices"] = [
                    {"id": d.device_id, "host": d.host_name, "ip": d.ip_address, "mac": d.mac_address,
                     "serial": d.serial_number, "os": d.os_name, "agent_status": d.agent_status,
                     "isolated": d.isolated, "last_seen": _iso_utc(d.last_seen)}
                    for d in devices
                ]
        return result


# ─── Pen-test (Metasploit / Core Impact) ────────────────────────────

@dataclass
class ExploitConfirmation:
    """A confirmed successful exploit attempt on a host."""
    source_id: str
    timestamp: datetime
    cve_ids: List[str]
    target_host: Optional[str] = None
    target_ip: Optional[str] = None
    exploit_name: Optional[str] = None
    payload: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)
    # the vendor's own severity of the finding as critical | high | medium | low | info; None = not given
    severity: Optional[str] = None
    # the finding as the vulnerability register keeps it (sync_runner._finding_rows): title, description,
    # recommendation, cwe, cvss, cvss_vector, url, evidence, kev; only what the vendor documents and sent
    finding: Dict[str, Any] = field(default_factory=dict)


class PenTestAdapter(BaseConnectorAdapter):
    """Inbound: pull successful exploit records to boost vuln priority."""
    category = "pentest"

    @abstractmethod
    def fetch_exploits(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[ExploitConfirmation]:
        """Pull exploit confirmations newer than `since`."""

    def run_sync(self, *, since: Optional[datetime] = None) -> SyncResult:
        result = SyncResult(success=True)
        try:
            confirms = self.exploits = self.fetch_exploits(since=since, limit=SYNC_LIMITS["exploits"])
            result.items_pulled = len(confirms)
            note_truncated(result, "exploits", len(confirms))
            result.details["exploits"] = [
                {
                    "id": c.source_id,
                    "host": c.target_host,
                    "ip": c.target_ip,
                    "cves": c.cve_ids,
                    "exploit": c.exploit_name,
                    "timestamp": _iso_utc(c.timestamp),
                }
                for c in confirms
            ]
        except Exception as exc:
            logger.exception("PenTest fetch_exploits failed")
            result.success = False
            result.errors.append(str(exc))
        return result


# ─── Collaboration (MS Teams / Zoom / Office 365) ───────────────────

@dataclass
class CollabMessage:
    """Outbound notification."""
    title: str
    body_markdown: str
    severity: str = "info"  # info | warning | critical
    link_url: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class MeetingRequest:
    """Request to schedule a committee meeting on the collab platform."""
    subject: str
    body: str
    start_at: datetime
    duration_minutes: int = 60
    attendee_emails: List[str] = field(default_factory=list)


class CollabAdapter(BaseConnectorAdapter):
    """Outbound: send alerts, schedule meetings, optionally fetch recordings."""
    category = "collab"

    @abstractmethod
    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        """Post a notification. Return the message id on success."""

    @abstractmethod
    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        """Schedule a meeting. Return `{join_url, meeting_id, ...}`."""

    @abstractmethod
    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """List recordings available for transcription pickup. Each entry:
        `{recording_id, subject, started_at, ended_at, download_url}`.
        """

    def run_sync(self) -> SyncResult:
        """Collab adapters don't have a periodic sync per se — the router
        calls send_message / schedule_meeting on demand. The "sync" is a
        light health probe."""
        result = SyncResult(success=True)
        try:
            probe = self.test_connection()
            result.success = probe.success
            if not probe.success:
                result.errors.append(probe.message)
            result.details["probe"] = probe.details
        except Exception as exc:
            result.success = False
            result.errors.append(str(exc))
        return result


# ─── Transcription (Fireflies.ai) ───────────────────────────────────

@dataclass
class MeetingTranscript:
    """A meeting transcript pulled from a transcription provider."""
    source_id: str
    title: str
    started_at: datetime
    ended_at: Optional[datetime]
    duration_minutes: Optional[int]
    attendees: List[str]
    transcript_markdown: str
    summary: Optional[str] = None
    action_items: List[str] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)


class TranscribeAdapter(BaseConnectorAdapter):
    """Pull meeting transcripts → CommitteeMeetingMinutes."""
    category = "transcribe"

    @abstractmethod
    def fetch_transcripts(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 50,
    ) -> List[MeetingTranscript]:
        """Pull new transcripts available since `since`."""

    def run_sync(self, *, since: Optional[datetime] = None) -> SyncResult:
        result = SyncResult(success=True)
        try:
            transcripts = self.fetch_transcripts(since=since, limit=SYNC_LIMITS["transcripts"])
            result.items_pulled = len(transcripts)
            note_truncated(result, "transcripts", len(transcripts))
            result.details["transcripts"] = [
                {
                    "id": t.source_id,
                    "title": t.title,
                    "started_at": t.started_at.isoformat() if t.started_at else None,
                    "duration": t.duration_minutes,
                }
                for t in transcripts
            ]
        except Exception as exc:
            logger.exception("Transcribe fetch_transcripts failed")
            result.success = False
            result.errors.append(str(exc))
        return result


# ─── EASM passive source (Shodan / Censys / SecurityTrails) ─────────

class EasmSourceAdapter(BaseConnectorAdapter):
    """Keyed passive attack-surface source. Pull-only: the asset-discovery
    external collector reads these providers directly with the stored API key
    (see asset_discovery/services/external_collect.py). There is no push side
    and no periodic connector sync — the connector row exists purely to hold
    and health-check the credential, so `run_sync` is just the health probe,
    mirroring CollabAdapter."""
    category = "easm_source"

    @abstractmethod
    def test_connection(self) -> ConnectionTestResult:
        """Verify the API key against the provider's health endpoint."""

    def run_sync(self) -> SyncResult:
        result = SyncResult(success=True)
        try:
            probe = self.test_connection()
            result.success = probe.success
            if not probe.success:
                result.errors.append(probe.message)
            result.details["probe"] = probe.details
        except Exception as exc:
            result.success = False
            result.errors.append(str(exc))
        return result


# ─── CMDB (Broadcom CMDB / external asset-import connectors) ─────────

@dataclass
class ConfigurationItem:
    """A configuration item pulled from an external CMDB, normalised for
    mapping onto an ITAsset."""
    source_id: str
    name: str
    ci_type: Optional[str] = None
    host_name: Optional[str] = None
    ip_address: Optional[str] = None
    mac_address: Optional[str] = None
    fqdn: Optional[str] = None
    serial_number: Optional[str] = None
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    os_name: Optional[str] = None
    location: Optional[str] = None
    status: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)
    # Stored at platform_properties.cmdb.<provider>; None when the CMDB doesn't expose it.
    owner: Optional[str] = None
    criticality: Optional[str] = None
    environment: Optional[str] = None
    # Installed programs in the agent's shape [{name, version, vendor, source}]; None = not read (the asset keeps its list).
    software: Optional[List[Dict[str, Any]]] = None
    # CVEs the CMDB reports on the CI [{cve, ...}] -> the vulnerability register (as EndpointDevice); None = not read.
    vulnerabilities: Optional[List[Dict[str, Any]]] = None
    vulnerabilities_complete: bool = True
    partial: bool = False   # as EndpointDevice.partial: the asset keeps every earlier field this record lacks
    software_scope: Optional[set] = None   # as EndpointDevice.software_scope


class CmdbAdapter(BaseConnectorAdapter):
    """Inbound: pull configuration items and map them onto CAIVA assets.
    Optional outbound: push CAIVA assets back as CIs (adapter-specific).

    The connector sync (sync_runner._sync_cmdb) calls fetch_cis() directly and
    owns the CI→ITAsset upsert, so the adapter never needs DB access — mirroring
    how the ticketing fan-out orchestrates the TicketingAdapter."""
    category = "cmdb"

    @abstractmethod
    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List["ConfigurationItem"]:
        """Pull configuration items. `since` is advisory (incremental where the
        source supports it)."""

    def push_ci(self, asset: Any) -> Optional[str]:
        """Push one CAIVA asset to the CMDB as a CI, returning its remote id.
        Default: pull-only (not supported)."""
        raise NotImplementedError("This CMDB connector is pull-only")

    def run_sync(self, *, since: Optional[datetime] = None) -> SyncResult:
        """Generic fetch+count. The real CI→asset upsert lives in the sync
        dispatcher; this exists only for the health-probe / unknown-dispatch path."""
        result = SyncResult(success=True)
        try:
            cis = self.fetch_cis(since=since)
            result.items_pulled = len(cis)
        except Exception as exc:
            logger.exception("CMDB fetch_cis failed")
            result.success = False
            result.errors.append(str(exc))
        return result


# ─── Directory (IdP user import → User Management) ──────────────────

@dataclass
class DirectoryUser:
    """One person pulled from a cloud directory, normalised for the GRCUser
    upsert the connector sync performs (sync_runner._sync_directory)."""
    external_id: str
    email: Optional[str]
    display_name: Optional[str] = None
    username: Optional[str] = None
    active: bool = True
    raw: Dict[str, Any] = field(default_factory=dict)


class DirectoryAdapter(BaseConnectorAdapter):
    """Inbound: list directory users so they can be imported into this tenant's
    User Management — the cloud-IdP counterpart of the on-prem LDAP import
    (sso_router /sso/ldap/sync). The adapter never touches the DB; the sync
    dispatcher owns the GRCUser upsert, mirroring CmdbAdapter."""
    category = "directory"
    # Value written to GRCUser.external_provider; defaults to the provider key.
    external_provider: str = ""
    # Set by fetch_users when the read stopped at a page / size cap: people missing from a cut-short
    # read are unknown, so the sync never deactivates anyone for being missing from it.
    truncated: bool = False

    def _capped(self, out: List[DirectoryUser], limit: int) -> List[DirectoryUser]:
        if len(out) >= limit:
            self.truncated = True
        return out[:limit]

    @abstractmethod
    def fetch_users(self, *, limit: int = 20000) -> List[DirectoryUser]:
        """Pull up to `limit` directory users (all pages)."""

    def run_sync(self, *, since: Optional[datetime] = None) -> SyncResult:
        """Fetch+count only; the real upsert lives in the sync dispatcher."""
        result = SyncResult(success=True)
        try:
            result.items_pulled = len(self.fetch_users())
        except Exception as exc:
            logger.exception("Directory fetch_users failed")
            result.success = False
            result.errors.append(str(exc))
        return result
