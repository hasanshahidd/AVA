"""Cross-module reporting query engine (Reporting Phase 3 — server-side scale).

A single tenant-scoped endpoint that runs filter / sort / search / paginate in
SQL so the browser only ever holds one page. This powers the `/reports` module's
"server mode" for datasets large enough that shipping the whole table to the
client (the Phase 1/2 default) is wasteful.

Design notes
------------
* **Tenant isolation is physical.** `get_db` yields a Session bound to the
  request's tenant database (resolved from the subdomain / `X-Tenant-Slug`
  header by `TenantMiddleware`), so queries need no `tenant_id` predicate.
* **No schema duplication.** Rows are serialized by reflecting the model's real
  table columns over a per-dataset field projection — the shape matches the
  module list APIs the client-side path already consumes, so a dataset can flip
  between client and server mode with no frontend column changes.
* **Only clean-serializing datasets are registered.** A dataset belongs here
  only when its report columns are backed by real model columns. Datasets whose
  columns are computed/join-enriched (e.g. control `automation_status`, the
  governance latest-version number) stay client-side until enrichment is added.
* **Guarded by construction.** Unknown sort/filter columns are skipped rather
  than raising, so a registry key that doesn't resolve to a real column
  degrades to "not server-filterable" instead of a 500.

Adding a dataset = one `SERVER_DATASETS` entry (+ `server: true` on the matching
frontend dataset).
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, String, and_, cast, func, or_
from sqlalchemy.orm import Session

from ..models import (
    CriticalTask, Evidence, GovernanceDocument, GRCUser, InternalControl, Issue, ITAsset,
    MetricSnapshot, MetricTarget, Permission, ReportDefinition, Risk, Role,
    RolePermission, Tenant, UserRole, Vendor, Vulnerability, get_db,
)
# Cyber datasets (Report Builder slice 2) — imported from their submodules
# directly so the registry does not depend on models/__init__ re-exporting them.
from ..models._37_artifact_catalog_tenant_artifacts import CompliancePlugin, CompliancePluginRun
from ..models._60_helpdesk_native_models import (
    HDAgent, HDTicket, HDTicketStatus, HDTicketPriority, HDTicketType, HDDepartment,
)
from ..models._23_track_a_phase_7_cloud_connector_framework_foundation import Team, SoftwareIdentifier
from ..models._47_asset_discovery_models import DiscoveryObservation
from ..models._pentest_exploit_results import PentestExploitResult
from ..models._pentest_scan_jobs import PentestScanJob
from ..models._52_ctem_scope_models import CtemScope
from ..models._asset_risk_snapshot import AssetRiskSnapshot
from ..modules.license_management.models import LicenseEntitlement, LicenseAssignment
from ..modules.advisories.models import Advisory
from ..models import VulnerabilityAssetLink
from ..models._pentest_runs import PentestRun
from ..modules.sbp_inventory.registry import EXPORT_HEADERS as SBP_EXPORT_HEADERS, FIELDS as SBP_FIELDS
from ..services import metric_catalog, metric_snapshots
from ..services import report_linkages
from ..services.hd_report_catalog import LIBRARY as _HD_LIBRARY
from .auth_router import get_user_primary_tenant, get_user_tenants, require_auth

router = APIRouter(prefix="/reporting", tags=["Reporting Engine"])

MAX_LIMIT = 500


class DatasetSpec:
    """Server-side capability description for one report dataset."""

    def __init__(
        self,
        model: Any,
        *,
        permissions: List[str],
        fields: List[str],
        search: List[str],
        sortable: List[str],
        filterable: Dict[str, str],
        default_order: tuple,
        user_fields: Optional[Dict[str, str]] = None,
        ref_fields: Optional[Dict[str, tuple]] = None,
        computed: Optional[Dict[str, Any]] = None,
        row_builder: Optional[Any] = None,
        labels: Optional[Dict[str, str]] = None,
        export_labels: Optional[Dict[str, str]] = None,
        summary_builder: Optional[Any] = None,
        row_post: Optional[Any] = None,
    ) -> None:
        self.model = model
        self.permissions = permissions    # any-of module perms that grant this dataset (same as the frontend)
        self.fields = fields              # columns to serialize (projection — keeps payloads lean)
        self.search = search              # text columns scanned by global search (ILIKE)
        self.sortable = sortable          # column keys allowed in ORDER BY
        self.filterable = filterable      # column key -> type ('text'|'number'|'date'|'badge')
        self.default_order = default_order  # (column_name, 'asc'|'desc')
        # Maps a raw integer FK column (already in `fields`) to the resolved
        # display-name key that the frontend expects (e.g. owner_id -> owner_name).
        self.user_fields: Dict[str, str] = user_fields or {}
        # out_key -> (fk_col, TargetModel, target_attr): resolve a non-user FK id
        # to a readable value from another model (asset name, plugin title, HD
        # status, …). Generalises user_fields (GRCUser-only, single-output).
        self.ref_fields: Dict[str, tuple] = ref_fields or {}
        # out_key -> callable(orm_obj) for a DERIVED (non-column) report cell, e.g.
        # the asset "scan_mode" category computed from origin_source/discovery_state.
        self.computed: Dict[str, Any] = computed or {}
        # callable(db, orm_rows) -> serialized rows, for a dataset whose cells are
        # not model columns at all (the SBP return: 52 derived fields per asset).
        self.row_builder = row_builder
        # column key -> UI header / file header (default: the key, title-cased).
        self.labels: Dict[str, str] = labels or {}
        self.export_labels: Dict[str, str] = export_labels or self.labels
        # callable(db, orm_rows) -> GROUPED rows built over EVERY filtered row (the
        # Help Desk TAT summary): /query pages the groups, /timeline has no axis.
        self.summary_builder = summary_builder
        # callable(db, serialized_rows), in place, after the FK names are resolved: a lookup
        # that isn't an integer FK (the Help Desk agent's name from the email it is stored as).
        self.row_post = row_post


# AI Inventory report columns (key, header); keys never equal an ITAsset column, so a grouped
# breakdown can't silently group by the host's column of the same name.
_AI_FIELDS = (("host", "Host"), ("tool", "AI tool"), ("category", "Category"), ("version", "Version"),
              ("users", "Users"), ("running", "Running"), ("exposed", "Exposed to the network"),
              ("ports", "Listening on"), ("models", "Models"), ("approval", "Approval"),
              ("tracked_asset_id", "Tracked as asset"), ("ai_status", "Status"), ("sources", "Seen by"),
              ("first_seen", "First seen"), ("last_seen", "Last seen"))

def _ai_spec(builder) -> "DatasetSpec":
    return DatasetSpec(
        ITAsset,
        permissions=["assets:asset_inventory:*"],  # same gate as Inventory > AI
        fields=[k for k, _ in _AI_FIELDS],
        labels=dict(_AI_FIELDS),
        search=["name", "host_name", "ip_address"],
        sortable=["name", "host_name", "ip_address", "last_seen_at"],
        filterable={"name": "text", "host_name": "text", "ip_address": "text", "os_family": "badge",
                    "environment": "badge", "last_seen_at": "date"},
        default_order=("name", "asc"),
        # a host carries many items: build them all, then page the items (not the hosts)
        summary_builder=builder,
    )


# Registry — key MUST match the frontend dataset key so the grid can address it.
_ASSET_HW_KEYS = ("cpu_cores", "memory_gb", "storage_gb", "os_edition", "primary_mac",
                  "serial_number", "manufacturer", "model", "host_name", "fqdn")


# Help Desk standard reports (RFP row 32; builders in helpdesk_native/std_reports.py, which a
# test keeps in step with these columns). Ticket rows arrive tenant- and team-scoped.
_HD_PERMS = ["helpdesk:tickets:*", "helpdesk:reports:view"]
_HD_STD: Dict[str, tuple] = {   # key -> (label, [(column, header), ...])
    "hd_std_open_by_team": ("Help Desk: Open tickets by team and priority", [
        ("team", "Team"), ("priority", "Priority"), ("open", "Open"), ("unassigned", "Unassigned"),
        ("breached", "SLA breached"), ("oldest_opened", "Oldest opened"), ("avg_age_days", "Avg age (days)")]),
    "hd_std_sla_breaches": ("Help Desk: SLA breaches this month", [
        ("ticket", "Ticket"), ("subject", "Subject"), ("process", "Process"), ("team", "Team"),
        ("priority", "Priority"), ("assigned_to", "Assigned to"), ("missed", "Missed"), ("due", "Due"),
        ("done", "Done"), ("hours_late", "Hours late")]),
    "hd_std_daily_flow": ("Help Desk: Tickets created vs resolved per day (last 30 days)", [
        ("day", "Day"), ("created", "Created"), ("resolved", "Resolved"), ("net_change", "Net change")]),
    "hd_std_agent_performance": ("Help Desk: Agent performance (last 30 days)", [
        ("agent", "Agent"), ("assigned", "Assigned"), ("resolved", "Resolved"), ("open_now", "Open now"),
        ("avg_first_response_hours", "Avg first response"), ("avg_resolution_hours", "Avg resolution"),
        ("sla_pct", "SLA met % (met / met + breached)"), ("fcr_pct", "First-contact resolution %"),
        ("utilisation_pct", "Utilisation %"), ("logged_hours", "Logged hours")]),
    "hd_std_change_success": ("Help Desk: Change success rate", [
        ("month", "Month"), ("reviewed", "Reviewed"), ("successful", "Successful"),
        ("successful_with_issues", "Successful with issues"), ("failed", "Failed"), ("rolled_back", "Rolled back"),
        ("closed_without_review", "Closed without review"), ("success_rate_pct", "Success rate %")]),
    "hd_std_problem_register": ("Help Desk: Problem and known-error register", [
        ("problem", "Problem"), ("subject", "Subject"), ("status", "Status"), ("priority", "Priority"),
        ("team", "Team"), ("known_error", "Known error"), ("root_cause", "Root cause"), ("workaround", "Workaround"),
        ("linked_incidents", "Linked incidents"), ("opened", "Opened"), ("resolved", "Resolved")]),
    "hd_std_contract_expiry": ("Help Desk: Contracts expiring in the next 90 days", [
        ("reference", "Reference"), ("title", "Title"), ("kind", "Kind"), ("party", "Customer / supplier"),
        ("end_date", "Ends"), ("days_left", "Days left"), ("auto_renew", "Auto-renew"),
        ("notice_days", "Notice (days)"), ("value", "Value"), ("currency", "Currency"), ("owner", "Owner")]),
    "hd_std_csat": ("Help Desk: CSAT summary", [
        ("breakdown", "Breakdown"), ("group", "Group"), ("responses", "Responses"), ("avg_rating", "Avg rating (/5)"),
        ("satisfied_pct", "Satisfied % (4-5 stars)"), ("dissatisfied", "Dissatisfied (1-2 stars)")]),
    "hd_std_ola": ("Help Desk: OLA and underpinning contracts by team and month", [  # r18
        ("month", "Month started"), ("kind", "Agreement"), ("party", "Team / supplier"), ("legs", "Legs"),
        ("met", "Met"), ("breached", "Breached"), ("running", "Still running"),
        ("met_pct", "Met % (met / met + breached)"), ("caused_sla_breach", "Breached on an SLA-breached ticket")]),
    "hd_std_ola_legs": ("Help Desk: OLA and underpinning-contract legs", [  # r18: the drill list of hd_std_ola
        ("ticket", "Ticket"), ("subject", "Subject"), ("month", "Month started"), ("kind", "Agreement"),
        ("party", "Team / supplier"), ("started", "Started"), ("stopped", "Stopped"), ("stop_reason", "Why it stopped"),
        ("response_due", "Respond by"), ("resolve_due", "Part done by"), ("result", "Result"),
        ("ticket_sla", "Ticket SLA"), ("caused_sla_breach", "Caused SLA breach")]),
}


# Halo gap #3: the Help Desk report library (services/hd_report_catalog.py, builders in
# helpdesk_native/report_library.py) - more hd_std_* datasets on the same engine.
_HD_LIB: Dict[str, tuple] = {k: (f"Help Desk: {v['title']}", v["columns"]) for k, v in _HD_LIBRARY.items()}


def _hd_std_builder(key: str):
    def build(db: Session, rows: List[Any]) -> List[Dict[str, Any]]:
        if key in _HD_LIB:
            from ..modules.helpdesk_native import report_library  # lazy: the HD package is heavy to import
            return report_library.build(key, db, rows)
        from ..modules.helpdesk_native import std_reports  # lazy: the HD package is heavy to import
        return std_reports.build(key, db, rows)
    return build


def _hd_std_spec(key: str) -> DatasetSpec:
    from ..modules.contracts.models import Contract  # lazy, like the builders
    cols = (_HD_STD.get(key) or _HD_LIB[key])[1]
    contract = key == "hd_std_contract_expiry"
    return DatasetSpec(
        Contract if contract else HDTicket, permissions=_HD_PERMS,
        fields=[c for c, _ in cols], labels=dict(cols),
        search=["title", "reference"] if contract else ["subject"],
        sortable=["end_date"] if contract else ["created_at"],
        filterable=({"kind": "badge", "status": "badge", "end_date": "date"} if contract else
                    {"created_at": "date", "resolution_date": "date", "assigned_agent": "text", "process": "text",
                     # the report library's parameters (team, department, priority)
                     "agent_group_id": "number", "department_id": "number", "priority_id": "number"}),
        default_order=("end_date", "asc") if contract else ("created_at", "desc"),
        summary_builder=_hd_std_builder(key),
    )


def _hd_opening_date(t: Any) -> Optional[str]:
    from ..modules.report_scheduler import house_dates
    d = house_dates.local_date(t.created_at, house_dates.session_tz(t)) or t.opening_date
    return d.isoformat() if d else None


def _hd_agent_names(db: Session, serialized: List[Dict[str, Any]]) -> None:
    """assigned_agent is stored as the agent's email: show the agent's name (the email only
    when the agent has no name), as the ticket screens do. One query per export."""
    emails = {r.get("assigned_agent") for r in serialized if r.get("assigned_agent")}
    if not emails:
        return
    names = {a.user: a.agent_name for a in db.query(HDAgent).filter(HDAgent.user.in_(emails)).all() if a.agent_name}
    for r in serialized:
        r["assigned_agent"] = names.get(r.get("assigned_agent"), r.get("assigned_agent"))


def _hd_rating5(t: Any) -> Optional[float]:
    """feedback_rating is stored 0..1; people (and the ticket UI's CSAT) read it out of 5."""
    return None if t.feedback_rating is None else round(float(t.feedback_rating) * 5, 1)


def _hd_cancelled(t: Any) -> bool:
    from ..modules.helpdesk_native import sla_state  # lazy: the HD package is heavy to import
    return sla_state.is_cancelled(t)


def _hd_tat_rows(db: Session, rows: List[Any]) -> List[Dict[str, Any]]:
    from ..modules.helpdesk_native import tat  # lazy: the HD package is heavy to import
    return tat.report_rows(db, rows)


# Same order/labels as helpdesk_native/tat.py FIELDS/LABELS (a test keeps them in step;
# importing tat here would load the whole Help Desk package at reporting import time).
_HD_TAT_FIELDS = [
    "dimension", "group", "tickets",
    "responded", "avg_first_response_hours", "median_first_response_hours", "first_response_sla_pct",
    "resolved", "avg_resolution_hours", "median_resolution_hours", "resolution_sla_pct",
]
_HD_TAT_LABELS = {
    "dimension": "Breakdown", "group": "Group", "avg_first_response_hours": "Avg first response",
    "median_first_response_hours": "Median first response",
    "first_response_sla_pct": "First response within SLA %", "avg_resolution_hours": "Avg resolution",
    "median_resolution_hours": "Median resolution", "resolution_sla_pct": "Resolution within SLA %",
}


def _asset_hw(o: Any) -> Dict[str, Any]:
    """Per-row cache of sbp_inventory.hardware_facts (one parse per asset, not per column)."""
    hit = getattr(o, "_report_hw", None)
    if hit is None:
        from ..modules.sbp_inventory.service import hardware_facts  # lazy: no load-time coupling
        hit = hardware_facts(o)
        try:
            o._report_hw = hit
        except AttributeError:
            pass
    return hit


SERVER_DATASETS: Dict[str, DatasetSpec] = {
    "vulnerabilities": DatasetSpec(
        Vulnerability,
        permissions=["vulnerabilities:vulnerability_register:*"],
        # `source` distinguishes scan findings (nessus/… or null) from pentest
        # findings (`ai-pentest:<lane>`, vuln_id `AIPT-*`). The export is all-findings
        # while the register is open-only on managed hosts, so surfacing + filtering
        # `source` is how an auditor reconciles the two populations in one dataset.
        fields=[
            "id", "vuln_id", "title", "severity", "cvss_score", "cve_id", "cwe_id",
            "kev_flag", "epss_score", "status", "source", "affected_host", "affected_component",
            "assigned_to", "due_date", "discovered_at", "resolved_at",
        ],
        search=["title", "vuln_id", "cve_id", "affected_host", "affected_component"],
        sortable=[
            "id", "vuln_id", "title", "severity", "cvss_score", "cve_id", "cwe_id", "status",
            "source", "kev_flag", "due_date", "discovered_at", "resolved_at", "affected_host",
            "affected_component", "assigned_to",
        ],
        filterable={
            "severity": "badge", "status": "badge", "cve_id": "text", "cvss_score": "number",
            "kev_flag": "badge", "due_date": "date", "discovered_at": "date", "title": "text",
            "source": "text",
            # FE vuln-aligned keys (Asset / Owner / Detected) + the rest of the
            # register's identity/classification columns.
            "affected_host": "text", "assigned_to": "number", "resolved_at": "date",
            "vuln_id": "text", "cwe_id": "text", "affected_component": "text",
        },
        default_order=("discovered_at", "desc"),
        # `assigned_to` is a user FK — resolve it to a display name so the report's
        # Owner column shows a name in server mode, not a raw id.
        user_fields={"assigned_to": "assignee_name"},
    ),
    "risks": DatasetSpec(
        Risk,
        permissions=["erm:risks:*"],
        # NB: the risk list API (RiskResponse) has no resolvable owner name — only
        # business_owner_id — so the Owner column was dropped rather than shipped blank.
        # `risk_category` is a real column; the frontend accessor also falls back to
        # `category` (the field RiskResponse exposes) for client mode.
        # `status` is the real lifecycle field (open/active/…), always populated;
        # `closure_status` is only set during the closure workflow (null for most).
        # Both are projected so the report's Status column has real data.
        fields=[
            "id", "title", "risk_category", "register_type",
            "inherent_score", "residual_score", "risk_appetite", "status", "closure_status", "closed_at", "created_at",
        ],
        search=["title", "risk_category"],
        sortable=[
            "id", "title", "risk_category", "register_type",
            "inherent_score", "residual_score", "risk_appetite", "status", "closure_status", "closed_at", "created_at",
        ],
        filterable={
            "risk_category": "badge", "register_type": "text",
            "inherent_score": "number", "residual_score": "number", "risk_appetite": "text",
            "status": "badge", "closure_status": "badge", "closed_at": "date", "created_at": "date", "title": "text",
        },
        default_order=("id", "desc"),
    ),
    "assets": DatasetSpec(
        ITAsset,
        permissions=["assets:asset_inventory:*"],
        computed={"scan_mode": lambda o: _asset_scan_mode(o),
                  # empty hardware / identity columns fall back to what the agent or
                  # deep scan collected (the asset's own value always wins)
                  **{k: (lambda o, k=k: _asset_hw(o).get(k)) for k in _ASSET_HW_KEYS}},
        # Full ITAM-parity projection — identity, ownership, CIA/criticality,
        # exposure & business-impact (the live risk-posture inputs), lifecycle,
        # OS, hardware, procurement and discovery provenance. JSON blobs
        # (known_ips, pci_dss, security_posture, detected_software_json, …) and
        # long free-text (description, *_notes, *_reason) are intentionally left
        # out — they don't serialize to a report cell. owner_name is the
        # denormalized display column, so no owner-FK resolution is needed. NB:
        # there is NO stored `open_findings` column (it's computed live by the
        # inventory API), so it cannot be a report field.
        fields=[
            # Identity
            "id", "name", "host_name", "fqdn", "ip_address", "primary_mac",
            "asset_type", "asset_role", "platform_kind",
            # Ownership
            "owner_name", "custodian", "owning_team", "department",
            "assigned_user", "business_function",
            # Classification & criticality
            "criticality", "criticality_score", "confidentiality_rating",
            "integrity_rating", "availability_rating", "data_classification",
            "regulated_data_type", "valuation",
            # Exposure & business impact (risk-posture inputs)
            "internet_facing", "op_dep_business_impact", "network_segment",
            "environment", "cde_environment",
            # Lifecycle & status
            "status", "lifecycle_state", "discovery_state", "origin_source", "scan_mode",
            "decommissioned_at",
            # Operating system
            "os_family", "os_version", "os_edition",
            # Hardware
            "manufacturer", "model", "serial_number", "cpu_cores", "memory_gb",
            "storage_gb",
            # Procurement
            "vendor", "purchase_cost", "purchase_date", "warranty_expiry", "eol_date",
            # Location & tracking
            "location", "last_seen_source", "first_seen_at", "last_seen_at", "created_at",
        ],
        search=[
            "name", "host_name", "fqdn", "ip_address", "primary_mac",
            "owner_name", "serial_number", "location", "os_version",
        ],
        sortable=[
            "id", "name", "host_name", "ip_address", "asset_type", "asset_role",
            "platform_kind", "owner_name", "department", "business_function",
            "criticality", "criticality_score", "confidentiality_rating",
            "integrity_rating", "availability_rating", "data_classification",
            "regulated_data_type", "valuation", "internet_facing",
            "op_dep_business_impact", "environment", "status", "lifecycle_state",
            "discovery_state", "origin_source", "decommissioned_at", "os_family",
            "manufacturer", "model", "cpu_cores", "memory_gb", "storage_gb",
            "vendor", "purchase_cost", "purchase_date", "warranty_expiry",
            "eol_date", "location", "first_seen_at", "last_seen_at", "created_at",
        ],
        filterable={
            # badges (enums + booleans)
            "asset_type": "badge", "asset_role": "badge", "platform_kind": "badge",
            "criticality": "badge", "data_classification": "badge",
            "regulated_data_type": "badge", "internet_facing": "badge",
            "cde_environment": "badge", "op_dep_business_impact": "badge",
            "environment": "badge", "status": "badge", "lifecycle_state": "badge",
            "discovery_state": "badge", "origin_source": "badge", "os_family": "badge",
            # numbers
            "criticality_score": "number", "confidentiality_rating": "number",
            "integrity_rating": "number", "availability_rating": "number",
            "valuation": "number", "cpu_cores": "number", "memory_gb": "number",
            "storage_gb": "number", "purchase_cost": "number",
            # dates
            "purchase_date": "date", "warranty_expiry": "date", "eol_date": "date",
            "decommissioned_at": "date", "first_seen_at": "date",
            "last_seen_at": "date", "created_at": "date",
            # text
            "name": "text", "host_name": "text", "fqdn": "text", "ip_address": "text",
            "primary_mac": "text", "owner_name": "text", "custodian": "text",
            "owning_team": "text", "department": "text", "assigned_user": "text",
            "business_function": "text", "network_segment": "text",
            "os_version": "text", "os_edition": "text", "manufacturer": "text",
            "model": "text", "serial_number": "text", "vendor": "text",
            "location": "text", "last_seen_source": "text",
        },
        default_order=("id", "desc"),
    ),
    "evidence": DatasetSpec(
        Evidence,
        permissions=["evidence:evidence_library:*", "evidence:evidence_upload:*"],
        fields=[
            "id", "name", "file_type", "evidence_type", "status", "version",
            "uploaded_at", "collection_date", "expiry_date", "is_stale", "owner_id",
        ],
        search=["name", "file_type", "evidence_type"],
        sortable=[
            "id", "name", "file_type", "evidence_type", "status", "uploaded_at",
            "collection_date", "expiry_date", "is_stale", "version",
        ],
        filterable={
            "file_type": "badge", "evidence_type": "badge", "status": "badge",
            "is_stale": "badge", "uploaded_at": "date", "collection_date": "date",
            "expiry_date": "date", "name": "text",
        },
        default_order=("id", "desc"),
        user_fields={"owner_id": "owner_name"},
    ),
    # ── Wave 5 promotions — real columns only; FE columns with no matching
    # model column (nested display-name objects, renamed keys) are covered by
    # an accessor fallback to the scalar FK / real column serialized here
    # rather than shipped blank.
    "issues": DatasetSpec(
        Issue,
        permissions=["issue_management:issues:*"],
        fields=[
            "id", "code", "title", "description", "severity", "workflow_state",
            "issue_type", "category", "source_type", "sla_breached", "assignee_id",
            "created_at", "target_closure_date",
        ],
        search=["title", "code", "description"],
        sortable=[
            "id", "code", "title", "severity", "workflow_state", "issue_type", "category",
            "source_type", "sla_breached", "created_at", "target_closure_date",
        ],
        filterable={
            "severity": "badge", "workflow_state": "badge", "issue_type": "badge",
            "category": "text", "source_type": "badge", "sla_breached": "badge",
            "created_at": "date", "target_closure_date": "date", "title": "text", "code": "text",
        },
        default_order=("created_at", "desc"),
        user_fields={"assignee_id": "assignee_name"},
    ),
    "tasks": DatasetSpec(
        CriticalTask,
        permissions=["critical_tasks:tasks:*", "critical_tasks:reports:view"],
        fields=[
            "id", "title", "status", "priority", "assigned_owner_id", "due_date",
            "created_at", "source_module", "source", "category", "linked_risk_id",
            "linked_issue_id",
        ],
        search=["title"],
        sortable=[
            "id", "title", "status", "priority", "due_date", "created_at",
            "source_module", "source", "category", "linked_risk_id", "linked_issue_id",
        ],
        filterable={
            "status": "badge", "priority": "badge", "due_date": "date", "created_at": "date",
            "source_module": "text", "source": "text", "category": "text", "title": "text",
            "linked_risk_id": "number", "linked_issue_id": "number",
        },
        default_order=("created_at", "desc"),
        user_fields={"assigned_owner_id": "assignee_name"},
    ),
    "vendors": DatasetSpec(
        Vendor,
        permissions=["erm:risks:*"],
        # NB: FE `tier` / `residual_risk_score` / `primary_contact_name` /
        # `website` / `next_reassessment_date` are all real columns — no
        # accessor fallback needed for this dataset.
        fields=[
            "id", "name", "vendor_type", "tier", "data_access_level", "status",
            "primary_contact_name", "website", "residual_risk_score",
            "next_reassessment_date", "created_at",
        ],
        search=["name", "primary_contact_name"],
        sortable=[
            "id", "name", "vendor_type", "tier", "data_access_level", "status",
            "residual_risk_score", "next_reassessment_date", "created_at",
        ],
        filterable={
            "vendor_type": "badge", "tier": "badge", "data_access_level": "badge",
            "status": "badge", "residual_risk_score": "number",
            "next_reassessment_date": "date", "created_at": "date", "name": "text",
        },
        default_order=("created_at", "desc"),
    ),
    "gov_documents": DatasetSpec(
        GovernanceDocument,
        permissions=["governance:policies:*"],
        fields=[
            "id", "title", "doc_type", "status", "classification", "current_version",
            "owner_id", "effective_date", "next_review_date", "last_reviewed_at",
            "approved_at", "published_at", "created_at",
        ],
        search=["title", "document_code"],
        sortable=[
            "id", "title", "doc_type", "status", "classification", "current_version",
            "effective_date", "next_review_date", "last_reviewed_at", "approved_at",
            "published_at", "created_at",
        ],
        filterable={
            "doc_type": "badge", "status": "badge", "classification": "text",
            "effective_date": "date", "next_review_date": "date",
            "last_reviewed_at": "date", "approved_at": "date", "published_at": "date",
            "title": "text",
        },
        default_order=("created_at", "desc"),
        user_fields={"owner_id": "owner_name"},
    ),
    "internal_controls": DatasetSpec(
        InternalControl,
        permissions=["erm:risks:*"],
        fields=[
            "id", "control_id", "name", "category", "control_type", "status",
            "design_effectiveness", "operating_effectiveness", "priority",
            "is_key_control", "owner_id", "next_test_date", "created_at",
        ],
        search=["name", "control_id"],
        sortable=[
            "id", "control_id", "name", "category", "control_type", "status",
            "design_effectiveness", "operating_effectiveness", "priority",
            "is_key_control", "next_test_date", "created_at",
        ],
        filterable={
            "category": "badge", "control_type": "badge", "status": "badge",
            "design_effectiveness": "badge", "operating_effectiveness": "badge",
            "priority": "badge", "is_key_control": "badge", "next_test_date": "date",
            "created_at": "date", "name": "text", "control_id": "text",
        },
        default_order=("created_at", "desc"),
        user_fields={"owner_id": "owner_name"},
    ),
    # ── Ava cyber datasets (Report Builder slice 2) ────────────────────────────
    "cis_results": DatasetSpec(
        CompliancePluginRun,
        permissions=["compliance:scan:*"],
        # asset_name / rule_title / benchmark / severity are resolved from the
        # linked ITAsset + CompliancePlugin (ref_fields) — the run row stores only
        # the FK ids + execution result, not those display values.
        fields=[
            "id", "asset_name", "benchmark", "rule_title", "severity", "status",
            "result_summary", "triggered_by", "duration_ms", "started_at", "completed_at",
        ],
        search=["result_summary"],
        sortable=[
            "id", "status", "triggered_by", "duration_ms", "started_at", "completed_at",
        ],
        filterable={
            "status": "badge", "triggered_by": "badge", "duration_ms": "number",
            "started_at": "date", "completed_at": "date", "result_summary": "text",
        },
        default_order=("started_at", "desc"),
        ref_fields={
            "asset_name": ("asset_id", ITAsset, "name"),
            "rule_title": ("plugin_id", CompliancePlugin, "title"),
            "benchmark": ("plugin_id", CompliancePlugin, "benchmark"),
            "severity": ("plugin_id", CompliancePlugin, "severity"),
        },
    ),
    "helpdesk_tickets": DatasetSpec(
        HDTicket,
        permissions=["helpdesk:tickets:*", "helpdesk:reports:view"],
        # status_name / priority / ticket_type / department / agent_group are
        # resolved from the HD lookup tables + the owning Team (ref_fields);
        # status_category / agreement_status / assigned_agent are real columns.
        fields=[
            "id", "subject", "status_category", "status_name", "priority",
            "ticket_type", "department", "agent_group", "assigned_agent",
            "agreement_status", "opening_date", "opened_at", "response_by", "first_responded_on",
            "first_response_time", "first_response_sla", "resolution_by",
            "resolution_date", "resolution_time", "feedback_rating",
        ],
        search=["subject"],
        sortable=[
            "id", "subject", "status_category", "agreement_status", "assigned_agent",
            "opening_date", "response_by", "first_responded_on", "first_response_time",
            "resolution_by", "resolution_date", "resolution_time", "feedback_rating",
        ],
        filterable={
            "status_category": "badge", "agreement_status": "badge",
            "assigned_agent": "text", "subject": "text", "opening_date": "date",
            "response_by": "date", "first_responded_on": "date", "first_response_time": "number",
            "resolution_by": "date", "resolution_date": "date",
            "resolution_time": "number", "feedback_rating": "number",
        },
        default_order=("opening_date", "desc"),
        # opening_date: the ticket's creation day in the workspace time zone (the stored column
        # is only a legacy fallback), so it matches the day the ticket UI shows.
        # first_response_sla: Met / Breached against response_by (blank = no reply or no target).
        computed={"opening_date": lambda t: _hd_opening_date(t),
                  "opened_at": lambda t: t.created_at.isoformat() if t.created_at else None,
                  "feedback_rating": _hd_rating5,
                  # r10: Cancelled / Rejected finished without a resolution (helpdesk_native/cancelled_end.py)
                  "status_category": lambda t: "Cancelled" if _hd_cancelled(t) else t.status_category,
                  # r12: "Not applicable" as the ticket screens write it (the stored word stays)
                  "agreement_status": lambda t: "Not applicable" if t.agreement_status == "Not Applicable" else t.agreement_status,
                  "first_response_sla": lambda t: (None if not (t.first_responded_on and t.response_by)
                                                   else "Met" if t.first_responded_on <= t.response_by
                                                   else "Breached")},
        labels={"first_response_time": "First response time (working)",
                "first_response_sla": "First response SLA", "opening_date": "Opening date",
                "opened_at": "Opened at", "feedback_rating": "Feedback rating (/5)"},
        row_post=_hd_agent_names,
        ref_fields={
            "status_name": ("status_id", HDTicketStatus, "label_agent"),
            "priority": ("priority_id", HDTicketPriority, "name"),  # "P1 – Critical", as the UI shows
            "ticket_type": ("ticket_type_id", HDTicketType, "name"),
            "department": ("department_id", HDDepartment, "name"),
            "agent_group": ("agent_group_id", Team, "name"),
        },
    ),
    # MIS / TAT (RFP row 35): first-response + resolution time per team / priority / agent
    # over the tickets the filters match (helpdesk_native/tat.py, same maths as the dashboard).
    # A created_at "after -30d" filter is a rolling window for scheduled emails.
    "helpdesk_tat": DatasetSpec(
        HDTicket,
        permissions=["helpdesk:tickets:*", "helpdesk:reports:view"],
        fields=_HD_TAT_FIELDS,
        labels=_HD_TAT_LABELS,
        search=["subject"],
        sortable=["created_at"],
        filterable={"created_at": "date", "resolution_date": "date", "assigned_agent": "text",
                    "process": "text", "subject": "text"},
        default_order=("created_at", "desc"),
        summary_builder=lambda db, rows: _hd_tat_rows(db, rows),
    ),
    "sbp_inventory": DatasetSpec(
        ITAsset,
        permissions=["assets:asset_inventory:*"],
        # The SBP offsite return: the template's own 52 columns, in template order,
        # each cell from the SBP auto-fill (sbp_inventory.service.build_row — the
        # same values as the asset's SBP tab and GET /sbp-inventory/export.xlsx).
        # Files carry the bank's verbatim headers. Filters / sort / search /
        # breakdowns still run in SQL over the asset columns below.
        fields=[f[0] for f in SBP_FIELDS],
        row_builder=lambda db, rows: _sbp_rows(db, rows),
        labels={f[0]: f[2] for f in SBP_FIELDS},
        export_labels=dict(zip((f[0] for f in SBP_FIELDS), SBP_EXPORT_HEADERS)),
        search=["name", "host_name", "ip_address", "os_version"],
        sortable=[
            "id", "name", "host_name", "ip_address", "asset_type", "criticality",
            "data_classification", "os_family", "os_version", "environment", "status",
            "created_at",
        ],
        filterable={
            "asset_type": "badge", "criticality": "badge", "data_classification": "badge",
            "internet_facing": "badge", "environment": "badge", "os_family": "badge",
            "status": "badge", "name": "text", "host_name": "text", "ip_address": "text",
            "network_segment": "text", "business_function": "text", "created_at": "date",
        },
        default_order=("name", "asc"),
    ),
    "discovery": DatasetSpec(
        DiscoveryObservation,
        permissions=["compliance:discover:*"],
        # Discovered-device evidence (grc_discovery_observations) — the pre-asset
        # inbox the identity resolver drains. host/ip/fqdn/mac are the identity
        # hints a scan wrote; `source` is the scan kind (cidr / active_directory);
        # `resolution` is the lifecycle (pending → unclaimed → created/merged/
        # review/ignored); `resolved_asset` resolves resolved_asset_id to the
        # canonical asset name once the resolver links it. Open ports / OS guess
        # live in the `raw` JSON evidence blob (not a column), so they cannot be
        # projected as report cells.
        fields=[
            "id", "host_name", "ip_address", "fqdn", "mac_address", "source",
            "resolution", "resolved_asset", "resolution_note", "observed_at",
            "created_at",
        ],
        search=["host_name", "ip_address", "fqdn", "mac_address"],
        sortable=[
            "id", "host_name", "ip_address", "fqdn", "mac_address", "source",
            "resolution", "observed_at", "created_at",
        ],
        filterable={
            "source": "badge", "resolution": "badge", "host_name": "text",
            "ip_address": "text", "fqdn": "text", "mac_address": "text",
            "resolution_note": "text", "observed_at": "date", "created_at": "date",
        },
        default_order=("observed_at", "desc"),
        ref_fields={
            "resolved_asset": ("resolved_asset_id", ITAsset, "name"),
        },
    ),
    "pentest_findings": DatasetSpec(
        PentestExploitResult,
        permissions=["pentest:workspace:view"],
        # Persisted AI-Pentest exploit results (grc_pentest_exploit_results) — one
        # row per exploit attempt against a finding on an asset. `asset_name`
        # resolves asset_id to the canonical asset name (asset_id is a plain int,
        # no FK — the lookup is simply None for ad-hoc targets). `status` is the
        # operational outcome (executed / error / needs-creds / …); `exploit_status`
        # is the prover's honest verdict (exploitable / not-exploitable / …).
        # Large evidence/log/screenshot/kill_chain/narrative blobs are omitted —
        # they are not report cells.
        fields=[
            "id", "target", "asset_name", "title", "severity", "cve_id", "tool",
            "technique", "status", "exploit_status", "exploit_class", "confirmed",
            "access_proven", "cve_specific", "outcome", "created_at",
        ],
        search=["target", "title", "cve_id", "technique"],
        sortable=[
            "id", "target", "severity", "cve_id", "tool", "status",
            "exploit_status", "exploit_class", "confirmed", "access_proven",
            "cve_specific", "created_at",
        ],
        filterable={
            "severity": "badge", "status": "badge", "exploit_status": "badge",
            "exploit_class": "badge", "confirmed": "badge", "access_proven": "badge",
            "cve_specific": "badge", "tool": "badge", "cve_id": "text",
            "target": "text", "title": "text", "created_at": "date",
        },
        default_order=("created_at", "desc"),
        ref_fields={
            "asset_name": ("asset_id", ITAsset, "name"),
        },
    ),
    "software_inventory": DatasetSpec(
        LicenseAssignment,
        permissions=["assets:asset_inventory:*"],
        # Installed software per asset — the live install list the agents / credentialed scans
        # report (grc_license_assignments, the same rows the Licenses page counts). The old
        # source (grc_software_identifiers) was never populated, so this dataset read 0 rows.
        fields=["id", "asset_name", "detected_name", "detected_version", "software_key",
                "licensed", "assignment_source", "assigned_at"],
        search=["detected_name", "software_key", "detected_version"],
        sortable=["id", "detected_name", "detected_version", "assignment_source", "assigned_at"],
        filterable={"detected_name": "text", "detected_version": "text", "software_key": "text",
                    "assignment_source": "badge", "assigned_at": "date"},
        default_order=("detected_name", "asc"),
        ref_fields={"asset_name": ("asset_id", ITAsset, "name")},
        computed={"licensed": lambda o: "Licensed" if getattr(o, "entitlement_id", None) else "Unlicensed"},
        labels={"asset_name": "Asset", "detected_name": "Software", "detected_version": "Version",
                "software_key": "Software key", "licensed": "Licence", "assignment_source": "Source",
                "assigned_at": "Detected"},
    ),
    "pentest_scans": DatasetSpec(
        PentestScanJob,
        permissions=["pentest:workspace:view"],
        # Live AI-Pentest scan jobs (grc_pentest_scan_jobs) — one row per scan run.
        # `asset_name` resolves asset_id (plain int, no FK; None for ad-hoc targets).
        fields=["id", "target", "asset_name", "lane", "find_mcp", "find_tool",
                "credentialed", "status", "progress", "stage", "findings_count",
                "created_at", "started_at", "finished_at", "error"],
        search=["target", "find_tool", "stage"],
        sortable=["id", "target", "lane", "status", "findings_count", "progress",
                  "created_at", "started_at", "finished_at"],
        filterable={"status": "badge", "lane": "badge", "credentialed": "badge",
                    "find_mcp": "badge", "find_tool": "badge", "target": "text",
                    "stage": "text", "findings_count": "number", "created_at": "date"},
        default_order=("created_at", "desc"),
        ref_fields={"asset_name": ("asset_id", ITAsset, "name")},
    ),
    "ctem_scopes": DatasetSpec(
        CtemScope,
        permissions=["pentest:workspace:view"],
        # CTEM exposure scopes (grc_ctem_scopes) — named, business-owned slices
        # of the attack surface. `business_owner_id` is projected and resolved to
        # `owner_name` via user_fields (the raw FK must be in `fields` for the
        # resolver to see it — same convention as every other user_fields dataset).
        # membership_rule (JSON) is deliberately omitted — not a report cell.
        fields=["id", "name", "description", "cadence", "is_active",
                "created_at", "updated_at", "business_owner_id"],
        search=["name", "description"],
        sortable=["id", "name", "cadence", "is_active", "created_at", "updated_at"],
        filterable={"is_active": "badge", "cadence": "badge", "name": "text",
                    "description": "text", "created_at": "date", "updated_at": "date"},
        default_order=("created_at", "desc"),
        user_fields={"business_owner_id": "owner_name"},
    ),
    "risk_posture": DatasetSpec(
        AssetRiskSnapshot,
        permissions=["assets:asset_inventory:*"],
        # Persisted daily risk-posture snapshots (grc_asset_risk_snapshots) — one
        # row per asset per day. `score` is the composite 0-100 (higher = worse);
        # `band` is the severity label; dim_* are each dimension's contribution to
        # the score (CIS gap / vuln burden / CIA / control coverage / linked risk);
        # `data_quality` is the % of weight covered by measured dimensions.
        # snapshot_date is the day; a Risk Posture report refreshes the current
        # day's rows first (see _refresh_risk_snapshots) so a download is current,
        # and the dated rows form a daily history.
        fields=["id", "asset_name", "score", "band", "data_quality",
                "dim_cis", "dim_vuln", "dim_cia", "dim_ctrl", "dim_risk",
                "known_dimensions", "snapshot_date", "computed_at"],
        search=["asset_name", "band"],
        sortable=["id", "asset_name", "score", "band", "data_quality",
                  "snapshot_date", "computed_at"],
        filterable={"band": "badge", "asset_name": "text", "score": "number",
                    "data_quality": "number", "snapshot_date": "date",
                    "computed_at": "date"},
        default_order=("snapshot_date", "desc"),
    ),
    "licenses": DatasetSpec(
        LicenseEntitlement,
        permissions=["assets:asset_inventory:*"],
        # Software license entitlements (grc_license_entitlements) — what the tenant
        # OWNS: one row per purchased licence line (publisher / product / edition,
        # type + metric, quantity, unit cost, PO, expiry). Consumption and the
        # effective licence position are computed live by modules/license_management
        # (GET /licenses/positions, /licenses/summary) and are deliberately NOT report
        # cells here. `status` is the stored lifecycle (active / expired / retired);
        # lapsed lines are flipped to expired just before this dataset is read (see
        # _refresh_license_status). product_key (encrypted) is never projected.
        fields=["id", "publisher", "product", "edition", "license_type", "license_metric",
                "total_quantity", "unit_cost", "currency", "status", "expiry_date",
                "po_reference", "created_at"],
        search=["publisher", "product", "edition", "po_reference"],
        sortable=["id", "publisher", "product", "edition", "license_type", "license_metric",
                  "total_quantity", "unit_cost", "currency", "status", "expiry_date",
                  "po_reference", "created_at"],
        filterable={"license_type": "badge", "license_metric": "badge", "status": "badge",
                    "currency": "badge", "publisher": "text", "product": "text",
                    "edition": "text", "po_reference": "text", "total_quantity": "number",
                    "unit_cost": "number", "expiry_date": "date", "created_at": "date"},
        default_order=("publisher", "asc"),
    ),
    "advisories": DatasetSpec(
        Advisory,
        permissions=["assets:asset_inventory:*"],  # same gate as the Advisories pages
        # One row per security advisory (CERT/vendor bulletin) with its live match against
        # the estate: assets affected (open finding for one of its CVEs), possibly affected
        # (product installed at an affected version, no finding yet) and assets checked.
        # Schedule it filtered to asset_affected_count > 0 for an "advisories affecting us" email.
        fields=["id", "external_id", "title", "severity", "status", "published_at",
                "asset_affected_count", "asset_possible_count", "asset_total_count", "url", "created_at"],
        search=["title", "external_id"],
        sortable=["id", "external_id", "title", "severity", "status", "published_at",
                  "asset_affected_count", "asset_possible_count", "asset_total_count", "created_at"],
        filterable={"severity": "badge", "status": "badge", "title": "text", "external_id": "text",
                    "asset_affected_count": "number", "asset_possible_count": "number",
                    "asset_total_count": "number", "published_at": "date", "created_at": "date"},
        default_order=("published_at", "desc"),
    ),
    # One row per AI item (host x catalogue key) from the hosts' platform_properties["ai_items"]: what runs where,
    # who runs it, what it listens on (exposed = reachable from the network), its models and its approval.
    # Names, versions, ports and counts only; never model contents or config values. Filters, search and
    # the asset categories apply to the HOSTS (real columns); every item of a matching host is listed.
    "ai_inventory": _ai_spec(lambda db, rows: _ai_rows(db, rows)),
    # The seeded saved report "AI usage & exposure" (ai_inventory/seed.py): items reachable from the network
    # or never reviewed, most recently seen first. A dataset (like the hd_std_* reports) because both
    # conditions are item facts, not host columns the builder's SQL filters could express.
    "ai_usage_exposure": _ai_spec(lambda db, rows: _ai_usage_rows(db, rows)),
}


SERVER_DATASETS.update({k: _hd_std_spec(k) for k in (*_HD_STD, *_HD_LIB)})  # r5-ops standard reports + library


def _ai_gateway_usage_spec() -> DatasetSpec:
    """Customer AI gateway usage (plan §8.23): one row per (day, key, app tag, route, model) over the request log the
    report's filters select. Metadata only; the gateway never stores prompt or answer text here."""
    from ..ai_gateway.customer.models import AiGatewayRequest
    from ..ai_gateway.customer.stats import USAGE_FIELDS, usage_rows
    return DatasetSpec(
        AiGatewayRequest, permissions=["assets:ai_governance:*"],
        fields=[k for k, _ in USAGE_FIELDS], labels=dict(USAGE_FIELDS),
        search=["key_name", "app_tag", "route_name", "model"], sortable=["created_at"],
        filterable={"created_at": "date", "key_name": "text", "app_tag": "text", "route_name": "text",
                    "model": "text", "provider": "badge", "outcome": "badge"},
        default_order=("created_at", "desc"), summary_builder=usage_rows)


SERVER_DATASETS["ai_gateway_usage"] = _ai_gateway_usage_spec()


# Human labels for the dataset keys — used for the PDF report header and as a
# fallback label. (The FE keeps its own copy for the dropdown.)
DATASET_LABELS: Dict[str, str] = {
    "assets": "IT Asset Inventory",
    "vulnerabilities": "Vulnerabilities",
    "cis_results": "CIS Benchmark Results",
    "helpdesk_tickets": "Help Desk Tickets",
    "helpdesk_tat": "Help Desk TAT (MIS)",
    "sbp_inventory": "SBP Offsite IT Asset Inventory",
    "discovery": "IT Asset Discovery",
    "pentest_findings": "AI Pentest Findings",
    "software_inventory": "Software Inventory",
    "pentest_scans": "AI Pentest Scans",
    "ctem_scopes": "CTEM Scopes",
    "risk_posture": "Assets Risk Posture",
    "licenses": "Licenses",
    "advisories": "Security Advisories",
    "ai_inventory": "AI Inventory",
    "ai_usage_exposure": "AI usage & exposure",
    "ai_gateway_usage": "AI gateway usage",
}
DATASET_LABELS.update({k: v[0] for k, v in (*_HD_STD.items(), *_HD_LIB.items())})  # r5-ops + library


def _llm_evaluations_spec() -> "DatasetSpec":
    """One row per LLM evaluation experiment (ai_evaluations, §8.22): what was evaluated, with which judge and
    dataset, how it ended (gate, pass rate) and what it cost. Real columns only."""
    from ..modules.ai_evaluations.models import AiEvalExperiment
    cols = [("id", "ID"), ("name", "Experiment"), ("status", "Status"), ("gate", "Gate"),
            ("target_connection_name", "Connection"), ("target_model", "Model"), ("judge_model", "Judge model"),
            ("dataset_name", "Dataset"), ("dataset_version", "Dataset version"), ("total", "Prompts"),
            ("errors", "Errors"), ("pass_rate", "Pass rate"), ("cost_usd", "Cost (USD)"), ("source", "Started from"),
            ("created_by_name", "Started by"), ("created_at", "Created"), ("completed_at", "Completed")]
    return DatasetSpec(
        AiEvalExperiment, permissions=["assets:ai_governance:*"], fields=[k for k, _ in cols], labels=dict(cols),
        search=["name", "target_model", "dataset_name", "target_connection_name"],
        sortable=["id", "name", "status", "gate", "target_model", "pass_rate", "cost_usd", "created_at", "completed_at"],
        filterable={"status": "badge", "gate": "badge", "source": "badge", "target_model": "text", "name": "text",
                    "dataset_name": "text", "pass_rate": "number", "cost_usd": "number", "created_at": "date",
                    "completed_at": "date"},
        default_order=("created_at", "desc"), row_post=_no_formulas)


def _no_formulas(_db: Session, rows: List[Dict[str, Any]]) -> None:
    """Experiment, model and dataset names are user text: a leading = + - @ is quoted so a CSV / XLSX cell can never
    run as a spreadsheet formula (the shared exporter does not neutralise them)."""
    for r in rows:
        for k, v in r.items():
            if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
                r[k] = "'" + v


SERVER_DATASETS["llm_evaluations"] = _llm_evaluations_spec()
DATASET_LABELS["llm_evaluations"] = "LLM evaluations"


def _ai_observability_evidence_spec() -> "DatasetSpec":
    """AI Observability rule hits (§8.27 O5) as audit evidence: which rule, which source / AI item / host, the model,
    tool or kind of data, when, and the finding it raised. Metadata only: never prompt, reply or tool text."""
    from ..modules.ai_observability.models import AiObsRuleHit
    cols = [("id", "ID"), ("created_at", "When"), ("rule", "Rule"), ("severity", "Severity"), ("source_id", "Source"),
            ("host_asset_id", "Host asset"), ("ai_item_ref", "AI item"), ("subject", "Model / tool / data"),
            ("detail", "Detail"), ("session_id", "Session"), ("turn_id", "Turn"), ("vuln_id", "Finding")]
    return DatasetSpec(
        AiObsRuleHit, permissions=["assets:ai_governance:*"], fields=[k for k, _ in cols], labels=dict(cols),
        search=["subject", "detail", "ai_item_ref"], sortable=["id", "created_at", "rule", "severity", "subject"],
        filterable={"rule": "badge", "severity": "badge", "subject": "text", "ai_item_ref": "text", "created_at": "date"},
        default_order=("created_at", "desc"), row_post=_no_formulas)   # tool / model names come from telemetry


SERVER_DATASETS["ai_observability_evidence"] = _ai_observability_evidence_spec()
DATASET_LABELS["ai_observability_evidence"] = "AI observability evidence"


def _dataset_label(key: str) -> str:
    return DATASET_LABELS.get(key, key.replace("_", " ").title())


# ── Per-dataset authorization ──────────────────────────────────────────────
def _user_perm_names(user: Any, db: Session) -> set:
    """The permission strings granted to a user, or {'*:*:*'} for admins /
    primary contact — mirrors how /auth/me resolves permissions."""
    tenant = db.query(Tenant).first()
    if tenant and getattr(tenant, "primary_contact_email", None) and user.email \
            and tenant.primary_contact_email.lower() == user.email.lower():
        return {"*:*:*"}
    role_ids = [ur.role_id for ur in db.query(UserRole).filter(UserRole.user_id == user.id).all()]
    if not role_ids:
        return set()
    if db.query(Role).filter(Role.id.in_(role_ids), Role.name == "Administrator").first():
        return {"*:*:*"}
    perms = (
        db.query(Permission)
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .filter(RolePermission.role_id.in_(role_ids))
        .all()
    )
    return {p.name for p in perms if p.name}


def _satisfies(granted: set, required: str) -> bool:
    """Same wildcard grammar as the frontend usePermissions / Sidebar."""
    if "*:*:*" in granted or required in granted:
        return True
    parts = required.split(":")
    if required.endswith(":*"):
        prefix = ":".join(parts[:-1]) + ":"          # 'module:sub:'
        if any(g.startswith(prefix) for g in granted):
            return True
    if len(parts) == 3:                               # covering wildcards
        if f"{parts[0]}:{parts[1]}:*" in granted or f"{parts[0]}:*:*" in granted:
            return True
    return False


def _user_can(user: Any, db: Session, required_any: List[str]) -> bool:
    granted = _user_perm_names(user, db)
    return any(_satisfies(granted, r) for r in required_any)


# ── Request / response shapes ──────────────────────────────────────────────
class SortSpec(BaseModel):
    key: str
    dir: str = "asc"


class FilterSpec(BaseModel):
    col: str
    op: str
    value: Optional[Any] = None


class QueryBody(BaseModel):
    dataset: str
    skip: int = 0
    limit: int = 100
    search: Optional[str] = None
    sorts: List[SortSpec] = Field(default_factory=list)
    filters: List[FilterSpec] = Field(default_factory=list)
    logic: str = "AND"  # how `filters` combine: AND | OR
    # ITAsset-backed datasets only: a UNION of discovery categories to include —
    # "credential" | "uncredential" | "easm" | "pci" | "adhoc". None/empty = the
    # inventory default (all categories except ad-hoc pentest targets).
    asset_categories: Optional[List[str]] = None
    # Explicit asset picker: only rows belonging to these ITAsset ids (any
    # asset-based dataset). None/empty = every asset.
    asset_ids: Optional[List[int]] = None


class AggregateMeasureSpec(BaseModel):
    id: str
    field: Optional[str] = None  # empty / omitted for count(*)
    fn: str = "count"  # count | count_distinct | sum | avg | min | max
    pct_of_total: bool = False


class AggregateBody(BaseModel):
    dataset: str
    search: Optional[str] = None
    sorts: List[SortSpec] = Field(default_factory=list)
    filters: List[FilterSpec] = Field(default_factory=list)
    logic: str = "AND"
    group_by: List[str] = Field(default_factory=list)
    measures: List[AggregateMeasureSpec] = Field(default_factory=list)
    asset_categories: Optional[List[str]] = None
    asset_ids: Optional[List[int]] = None


_ALLOWED_AGG_FNS = frozenset({"count", "count_distinct", "sum", "avg", "min", "max"})


def _agg_sql(fn: str, col):
    """Map an allowlisted aggregate name to a SQLAlchemy expression. Never accepts raw SQL."""
    if fn == "count":
        return func.count() if col is None else func.count(col)
    if fn == "count_distinct":
        return func.count(func.distinct(col))
    if fn == "sum":
        return func.sum(col)
    if fn == "avg":
        return func.avg(col)
    if fn == "min":
        return func.min(col)
    if fn == "max":
        return func.max(col)
    return None


def _apply_query_filters(
    q,
    model: Any,
    spec: DatasetSpec,
    body_filters: List[FilterSpec],
    logic: str,
    search: Optional[str],
):
    """Shared WHERE builder for /query and /aggregate. Returns (query, skipped_filters)."""
    if search:
        term = f"%{search.strip()}%"
        search_cols = [c for c in (_col(model, name) for name in spec.search) if c is not None]
        if search_cols:
            q = q.filter(or_(*[c.ilike(term) for c in search_cols]))

    conditions = []
    skipped_filters: List[Dict[str, Any]] = []
    for spec_f in body_filters:
        kind = spec.filterable.get(spec_f.col, "text")
        cond, skip_reason = _build_condition(model, spec_f, kind)
        if cond is not None:
            conditions.append(cond)
        elif skip_reason:
            skipped_filters.append({"col": spec_f.col, "op": spec_f.op, "reason": skip_reason})
    if conditions:
        q = q.filter(or_(*conditions) if logic.upper() == "OR" else and_(*conditions))
    return q, skipped_filters


# ── Helpers ────────────────────────────────────────────────────────────────
def _col(model: Any, name: str):
    """Return the InstrumentedAttribute for a real column, else None (guarded)."""
    if name in model.__table__.columns:
        return getattr(model, name, None)
    return None


def _norm_literal(s: str) -> str:
    """Normalize a display value so 'In Progress' matches raw 'in_progress'."""
    return s.strip().lower().replace("_", " ").replace("-", " ")


def _norm_col(col):
    return func.replace(func.replace(func.lower(col), "_", " "), "-", " ")


def _parse_dt(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    rel = re.fullmatch(r"-(\d{1,4})d", s)
    if rel:  # "-30d" = 30 days before today (UTC): a rolling window a schedule re-reads on every run
        return datetime.combine(datetime.utcnow().date() - timedelta(days=int(rel.group(1))), datetime.min.time())
    try:
        # Accept 'yyyy-mm-dd' and full ISO timestamps.
        return datetime.fromisoformat(s[:19]) if len(s) > 10 else datetime.fromisoformat(s)
    except ValueError:
        return None


def _build_condition(model: Any, spec: FilterSpec, kind: str):
    """Translate one filter condition into a SQLAlchemy expression.

    Returns ``(condition_or_None, skip_reason_or_None)``. `skip_reason` is only
    set when the filter was dropped for a reason the *client* can act on
    (unknown column, an operator this dataset doesn't support, an unparsable
    value) so the caller can surface it as a `warnings.skipped_filters` entry.
    The common "no value typed yet" case stays silent, exactly like before.
    """
    col = _col(model, spec.col)
    if col is None:
        return None, "unknown_column"
    op = spec.op

    # Cross-module linkage filters (linked/notlinked) are a client-side
    # (report-builder) concept — server mode has no join graph here yet.
    if op in ("linked", "notlinked"):
        return None, "unsupported_operator"

    # Emptiness — only string columns have a meaningful "" case; on date/number/
    # boolean columns `col == ""` would be a Postgres type error, so use NULL only.
    if op in ("empty", "notempty"):
        is_text = isinstance(col.type, String)
        if op == "empty":
            return (or_(col.is_(None), col == "") if is_text else col.is_(None)), None
        return (and_(col.isnot(None), col != "") if is_text else col.isnot(None)), None

    val = spec.value
    if val is None or val == "":
        return None, None  # nothing to filter on yet — not an error

    if kind == "number":
        try:
            num = float(val)
        except (TypeError, ValueError):
            return None, "invalid_value"
        expr = {
            "eq": col == num, "neq": col != num, "gt": col > num,
            "lt": col < num, "gte": col >= num, "lte": col <= num,
        }.get(op)
        return expr, (None if expr is not None else "unsupported_operator")

    if kind == "date":
        d = _parse_dt(val)
        if d is None:
            return None, "invalid_value"
        if op == "before":
            return col < d, None
        if op == "after":
            # "after <day>" means strictly after that calendar day (matches client).
            return col >= d + timedelta(days=1), None
        if op == "on":
            return and_(col >= d, col < d + timedelta(days=1)), None
        return None, "unsupported_operator"

    # Boolean-backed badge columns (kev_flag, internet_facing): coerce truthy text
    # (func.lower / ilike on a boolean column is a Postgres type error).
    if isinstance(col.type, Boolean):
        if op not in ("eq", "neq"):
            return None, "unsupported_operator"
        truthy = str(val).strip().lower() in ("1", "true", "yes", "y", "on")
        expr = col.is_(True) if truthy else or_(col.is_(False), col.is_(None))
        return (~expr if op == "neq" else expr), None

    # text / badge
    s = str(val)
    if op == "eq":
        return _norm_col(col) == _norm_literal(s), None
    if op == "neq":
        return _norm_col(col) != _norm_literal(s), None
    if op == "contains":
        return col.ilike(f"%{s}%"), None
    if op == "notcontains":
        return ~col.ilike(f"%{s}%"), None
    if op == "starts":
        return col.ilike(f"{s}%"), None
    return None, "unsupported_operator"


def _serialize(spec: DatasetSpec, obj: Any) -> Dict[str, Any]:
    """Project the row to its report fields, ISO-encoding date/datetime values."""
    cols = spec.model.__table__.columns
    out: Dict[str, Any] = {}
    for f in spec.fields:
        v = getattr(obj, f, None) if f in cols else None
        if isinstance(v, (datetime, date)):
            v = v.isoformat()
        out[f] = v
    for k, fn in spec.computed.items():
        try:
            out[k] = fn(obj)
        except Exception:
            out[k] = None
    return out


def _report_columns(spec: DatasetSpec) -> List[str]:
    """Export column order: the projected fields, each user-FK id shown as its
    resolved display-name key (owner_id -> owner_name)."""
    return [spec.user_fields.get(f, f) for f in spec.fields]


# Short forms that read as capitals in a header ("cve_id" -> "CVE ID", not "Cve Id").
_ACRONYMS = frozenset({
    "id", "ip", "os", "cve", "cvss", "cwe", "kev", "epss", "cpe", "url", "mac", "eol",
    "pci", "cde", "cis", "db", "dns", "ssl", "tls", "sla", "fqdn", "api", "edr", "xdr",
    "dlp", "siem", "bmc", "kb", "easm", "ctem", "hd", "it", "uat", "dr",
})


def _col_label(key: str) -> str:
    """snake_case column key -> human header (matches /aggregate's labelling)."""
    return " ".join(w.upper() if w in _ACRONYMS else w.capitalize() for w in key.split("_") if w)


_ISO_DT = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$")


# Duration columns stored as seconds (helpdesk SLA metrics) -> "2d 3h" in exported files.
_DURATION_COLUMNS = frozenset({"resolution_time", "first_response_time", "user_resolution_time"})
# Average / median times stored as hours (Help Desk TAT + agent performance) -> "2m" / "3.7h" / "2.3d",
# the dashboard's unit (house_dates.fmt_hours == frontend lib/hdFormat fmtDuration).
_HOUR_COLUMNS = frozenset({"avg_first_response_hours", "median_first_response_hours",
                           "avg_resolution_hours", "median_resolution_hours"})


def _duration_cell(c: str, v: Any) -> Any:
    if c in _DURATION_COLUMNS:
        return _fmt_duration(v)
    if c in _HOUR_COLUMNS:
        from ..modules.report_scheduler import house_dates
        return house_dates.fmt_hours(v)
    return v


def _fmt_duration(v: Any) -> Any:
    """Seconds -> a human duration ('45s', '12m', '3h 5m', '2d 4h'); non-numbers pass through."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return v
    secs = int(round(v))
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m, sec = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m" if m else f"{sec}s"


_HD_CODE_WORD = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")


def _hd_code_cell(v: Any) -> Any:
    """A Help Desk code word ("incident", "supplier", "service_request") as a person reads it;
    the same rule as the Reports preview (ReportPreview.tsx cellText). Names, emails and
    sentences never match (capitals, '@', '.', spaces)."""
    if isinstance(v, str) and _HD_CODE_WORD.match(v):
        s = v.replace("_", " ")
        return s[:1].upper() + s[1:]
    return v


def _cell_text(v: Any, tz: Any = None) -> Any:
    """A file cell as a person reads it: Yes/No, not True/False; '24 Sep 2026, 22:39' in the
    workspace zone `tz`, not '2026-09-24T22:39:57.027399' (a midnight timestamp shows as the date)."""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, float):
        # binary float noise (92.20999999999999) never reaches a file; real precision is kept
        return float(f"{v:.10g}")
    if tz is not None:
        from ..modules.report_scheduler import house_dates
        return house_dates.cell(v, tz)
    if isinstance(v, datetime):
        v = v.isoformat()
    if isinstance(v, str):
        m = _ISO_DT.match(v)
        if m:
            return m.group(1) if m.group(2) == "00:00" and not (m.group(3) or "").strip(":0.") else f"{m.group(1)} {m.group(2)}"
    return v


def _apply_sort(q, model: Any, spec: DatasetSpec, sorts: List[SortSpec]):
    """ORDER BY over whitelisted columns (else the dataset default), with the PK
    appended as a stable pagination tiebreaker. Shared by /query and /export."""
    order_clauses = []
    for s in sorts:
        if s.key not in spec.sortable:
            continue
        col = _col(model, s.key)
        if col is None:
            continue
        order_clauses.append(col.desc() if str(s.dir).lower() == "desc" else col.asc())
    if not order_clauses:
        dcol = _col(model, spec.default_order[0])
        if dcol is not None:
            order_clauses.append(dcol.desc() if spec.default_order[1] == "desc" else dcol.asc())
    if not any(s.key == "id" for s in sorts):
        pk = _col(model, "id")
        if pk is not None:
            order_clauses.append(pk.asc())
    return q.order_by(*order_clauses) if order_clauses else q


def _resolve_user_fields(spec: DatasetSpec, serialized: List[Dict[str, Any]], db: Session) -> None:
    """Batch-resolve each user-FK id column to a display name, in place. Shared by
    /query and /export."""
    if not (spec.user_fields and serialized):
        return
    user_id_set: set = set()
    for fk_col in spec.user_fields:
        for row in serialized:
            uid = row.get(fk_col)
            if uid is not None:
                try:
                    user_id_set.add(int(uid))
                except (TypeError, ValueError):
                    pass
    if not user_id_set:
        return
    users = db.query(GRCUser).filter(GRCUser.id.in_(list(user_id_set))).all()
    user_map: Dict[int, str] = {u.id: (u.display_name or u.username or str(u.id)) for u in users}
    for row in serialized:
        for fk_col, name_col in spec.user_fields.items():
            uid = row.get(fk_col)
            if uid is not None:
                try:
                    row[name_col] = user_map.get(int(uid))
                except (TypeError, ValueError):
                    pass


def _tenant_scope(q, model: Any, user: Any, db: Session):
    """Scope a dataset query to the caller's tenant(s).

    Ava is per-tenant-DB, but the rest of the app still filters by the
    `tenant_id` column (get_user_tenants returns the self-tenant id), so a bare
    `db.query(model)` can miss the tenant's rows and return nothing. Match that
    pattern: filter by tenant_id when the model carries it; leave join/lookup
    models that have no tenant_id untouched.
    """
    if hasattr(model, "tenant_id"):
        q = q.filter(model.tenant_id.in_(get_user_tenants(user, db)))
    if model is HDTicket:  # Help Desk "restrict tickets to own team" (helpdesk_native/team_scope.py)
        from ..modules.helpdesk_native import team_scope
        from ..modules.helpdesk_native.common import tenant_id as _hd_tid
        scope = team_scope.for_user(db, _hd_tid(db), user)
        if scope is not None:
            q = q.filter(team_scope.clause(scope))
    return q


def _resolve_ref_fields(spec: DatasetSpec, rows: List[Any], serialized: List[Dict[str, Any]], db: Session) -> None:
    """Resolve each ref_fields out_key from its target model, in place.

    Reads the raw FK id off the ORM row (so the FK need not be a projected
    field) and writes the looked-up attribute into the matching serialized dict.
    One batched query per (fk_col, target model). Generalises user-name
    resolution to any related model (asset name, plugin title, HD status, …).
    """
    if not spec.ref_fields or not rows:
        return
    from collections import defaultdict
    groups: Dict[tuple, List[tuple]] = defaultdict(list)  # (fk_col, model) -> [(out_key, attr)]
    for out_key, (fk_col, model, attr) in spec.ref_fields.items():
        groups[(fk_col, model)].append((out_key, attr))
    for (fk_col, model), outs in groups.items():
        ids: set = set()
        for obj in rows:
            v = getattr(obj, fk_col, None)
            if v is not None:
                try:
                    ids.add(int(v))
                except (TypeError, ValueError):
                    pass
        objmap: Dict[int, Any] = {}
        if ids:
            for o in db.query(model).filter(model.id.in_(list(ids))).all():
                objmap[o.id] = o
        for obj, row in zip(rows, serialized):
            v = getattr(obj, fk_col, None)
            tgt = None
            if v is not None:
                try:
                    tgt = objmap.get(int(v))
                except (TypeError, ValueError):
                    tgt = None
            for out_key, attr in outs:
                row[out_key] = getattr(tgt, attr, None) if tgt is not None else None


# Ava is a cyber-only product: only these datasets surface in the builder's
# dropdown. GRC-inherited specs (risks, evidence, issues, tasks, vendors,
# gov_documents, internal_controls) stay registered in SERVER_DATASETS — other
# callers rely on them — but are filtered out of /reporting/datasets. Edit this
# allowlist to expose more.
AVA_DATASET_ALLOWLIST = [
    "assets", "vulnerabilities", "cis_results", "helpdesk_tickets", "helpdesk_tat", "sbp_inventory",
    "discovery", "pentest_findings", "software_inventory", "pentest_scans", "ctem_scopes",
    "risk_posture", "licenses", "advisories", "ai_inventory", "ai_usage_exposure", "ai_gateway_usage", *_HD_STD, *_HD_LIB,
]
AVA_DATASET_ALLOWLIST.append("llm_evaluations")   # ai_evaluations (§8.22)
AVA_DATASET_ALLOWLIST.append("ai_observability_evidence")   # ai_observability (§8.27)


# ── Endpoints ──────────────────────────────────────────────────────────────
@router.get("/datasets")
def list_server_datasets(db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Capability discovery — which datasets support server mode and how.

    Filtered to AVA_DATASET_ALLOWLIST so GRC-only datasets never reach the UI, and to the
    datasets the caller may report on (a Help Desk-only user sees only Help Desk datasets).
    """
    granted = _user_perm_names(user, db)
    return {
        "datasets": [
            {
                "key": key,
                "fields": spec.fields,
                "user_fields": spec.user_fields,
                "sortable": spec.sortable,
                "filterable": spec.filterable,
                "search": spec.search,
                "labels": spec.labels,
                "asset_scoped": _asset_key_col(spec.model) is not None,
            }
            for key, spec in SERVER_DATASETS.items()
            if key in AVA_DATASET_ALLOWLIST and any(_satisfies(granted, r) for r in spec.permissions)
        ]
    }


_ASSET_CATEGORIES = ("credential", "uncredential", "easm", "pci", "adhoc", "api")
_INVENTORY_CATEGORIES = ("credential", "uncredential", "easm", "pci")


def _asset_scan_mode(obj: Any) -> Optional[str]:
    """easm | credential | uncredential | None — mirrors assets_router._scan_mode
    (origin_source='easm' > discovery_state='managed' > origin_source='network_sweep').
    Shown as the report's "Scan mode" column."""
    if (getattr(obj, "origin_source", None) or "") == "easm":
        return "easm"
    if getattr(obj, "discovery_state", None) == "managed":
        return "credential"
    if (getattr(obj, "origin_source", None) or "") == "network_sweep":
        return "uncredential"
    return None


def _apply_vuln_asset_categories(q, categories: Optional[List[str]]):
    """Scope the Vulnerabilities dataset by asset category (the same marks as the
    assets report): a finding is kept when it is linked to an asset in a selected
    category. The ad-hoc category admits the AI-pentest targets the register hides
    by default (see _default_scope, which skips exclude_adhoc when 'adhoc' is chosen).

    Non-regressive: empty, the full inventory set, or all categories apply NO link
    narrowing, so manual (unlinked) register entries survive exactly as before. Only
    a strict subset narrows to that subset's assets."""
    db = q.session
    cats = {c.strip().lower() for c in (categories or [])
            if isinstance(c, str) and c.strip().lower() in _ASSET_CATEGORIES}
    inv = cats & set(_INVENTORY_CATEGORIES)
    if not cats or inv == set(_INVENTORY_CATEGORIES):
        return q  # default scope governs the ad-hoc dimension and keeps unlinked manual entries
    asset_ids = _apply_asset_categories(db.query(ITAsset.id), ITAsset, list(cats))
    linked = (db.query(VulnerabilityAssetLink.vulnerability_id)
              .filter(VulnerabilityAssetLink.asset_id.in_(asset_ids)))
    return q.filter(Vulnerability.id.in_(linked))


def _apply_asset_categories(q, model: Any, categories: Optional[List[str]]):
    """Scope an ITAsset report dataset to a UNION of discovery categories the user
    marks in the report builder: credential | uncredential | easm | pci | adhoc.
    None/empty = inventory default (all categories except ad-hoc pentest targets).
    Ad-hoc are transient AI-pentest targets (status/last_seen_source), never
    inventory. The scan-mode predicates mirror assets_router.list_assets exactly."""
    if model is Vulnerability:
        return _apply_vuln_asset_categories(q, categories)
    if model is not ITAsset:
        return q
    A = ITAsset
    not_adhoc = and_(
        func.coalesce(A.status, "") != "adhoc",
        func.coalesce(A.last_seen_source, "") != "pentest-adhoc",
    )
    is_adhoc = or_(
        func.coalesce(A.status, "") == "adhoc",
        func.coalesce(A.last_seen_source, "") == "pentest-adhoc",
    )
    uncred = and_(func.coalesce(A.origin_source, "") == "network_sweep",
                  func.coalesce(A.discovery_state, "") != "managed")
    # credential = inventory that is neither easm nor uncredential (managed scans +
    # manual/import rows, matching the register's scan_mode-null-folds-to-credential).
    cred = and_(func.coalesce(A.origin_source, "") != "easm",
                or_(func.coalesce(A.origin_source, "") != "network_sweep",
                    func.coalesce(A.discovery_state, "") == "managed"))
    per_cat = {
        "easm": and_(not_adhoc, func.coalesce(A.origin_source, "") == "easm"),
        "credential": and_(not_adhoc, cred),
        "uncredential": and_(not_adhoc, uncred),
        "pci": and_(not_adhoc, A.cde_environment.is_(True)),
        "adhoc": is_adhoc,
        "api": and_(not_adhoc, A.asset_type == "api"),     # API catalogue (grc.modules.api_security)
    }
    cats = [c.strip().lower() for c in (categories or [])
            if isinstance(c, str) and c.strip().lower() in per_cat]
    if not cats:
        cats = list(_INVENTORY_CATEGORIES)
    if set(cats) >= set(_ASSET_CATEGORIES):
        return q  # every category incl. ad-hoc -> no filter
    return q.filter(or_(*[per_cat[c] for c in cats]))


@router.get("/asset-categories")
def asset_category_counts(db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """How many of the tenant's assets fall in each Report Builder asset category:
    the counts shown beside each category, using the exact filter the report applies."""
    if not _user_can(user, db, SERVER_DATASETS["assets"].permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access to asset reports.")
    base = _tenant_scope(db.query(func.count(ITAsset.id)), ITAsset, user, db)
    return {"counts": {c: _apply_asset_categories(base, ITAsset, [c]).scalar() or 0
                       for c in _ASSET_CATEGORIES}}


@router.get("/report-assets")
def report_assets(categories: Optional[str] = None, db: Session = Depends(get_db),
                  user=Depends(require_auth)) -> Dict[str, Any]:
    """Assets the report builder's asset picker may offer, scoped to the chosen
    categories (comma-separated) so one picker respects the other: ad-hoc AI-pentest
    targets appear only when 'adhoc' is selected, inventory otherwise. Reuses the
    exact category predicate the report applies, so the picker never offers an asset
    the category selection would exclude."""
    if not _user_can(user, db, SERVER_DATASETS["assets"].permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access to asset reports.")
    cats = [c.strip() for c in (categories or "").split(",") if c.strip()] or None
    q = _tenant_scope(db.query(ITAsset), ITAsset, user, db)
    q = _apply_asset_categories(q, ITAsset, cats)
    rows = q.order_by(ITAsset.name).limit(2000).all()
    return {"assets": [{"id": a.id, "name": a.name, "ip_address": a.ip_address,
                        "host_name": a.host_name} for a in rows]}


def _asset_key_col(model: Any):
    """The column that ties a dataset row to an ITAsset id, else None (not asset-based)."""
    if model is ITAsset:
        return ITAsset.id
    if model is DiscoveryObservation:
        return DiscoveryObservation.resolved_asset_id
    if model is Vulnerability:
        return Vulnerability.id  # resolved through VulnerabilityAssetLink in _apply_asset_ids
    return _col(model, "asset_id")


def _apply_asset_ids(q, model: Any, asset_ids: Optional[List[int]]):
    """The builder's explicit asset picker: keep only rows belonging to the chosen
    assets. None/empty = no restriction; ignored for datasets with no asset link."""
    col = _asset_key_col(model)
    if not asset_ids or col is None:
        return q
    if model is Vulnerability:
        linked = (VulnerabilityAssetLink.__table__.select()
                  .with_only_columns(VulnerabilityAssetLink.vulnerability_id)
                  .where(VulnerabilityAssetLink.asset_id.in_(asset_ids)))
        return q.filter(Vulnerability.id.in_(linked))
    return q.filter(col.in_(asset_ids))


def _default_scope(q, model: Any, body: Any):
    """What each dataset reads BY DEFAULT = what its own page shows (owner-approved
    2026-11-25). Everything else stays reachable through filters. Shared by /query,
    /export and the aggregate endpoints via _scope_assets, so preview, download and
    breakdown cards always agree."""
    from sqlalchemy import text as _t
    db = q.session
    ds = getattr(body, "dataset", None)
    has_status_filter = any((getattr(f, "col", None) or "") == "status" for f in (getattr(body, "filters", None) or []))
    if ds == "vulnerabilities":
        # Register: inventory findings only (no AI-pentest lab targets), false positives are
        # not findings; open by default, closed reachable with a Status filter.
        from ..modules.vuln_management._adhoc_filter import exclude_adhoc
        from ..modules.vuln_management.dedup_count import real_findings_only, RESOLVED_STATUSES
        cats = {str(c).strip().lower() for c in (getattr(body, "asset_categories", None) or [])}
        q = q.filter(real_findings_only())
        if "adhoc" not in cats:  # register hides AI-pentest targets by default; the ad-hoc category admits them
            q = q.filter(exclude_adhoc(db))
        if not has_status_filter:
            q = q.filter(or_(Vulnerability.status.is_(None), Vulnerability.status.notin_(RESOLVED_STATUSES)))
        return q
    if ds == "cis_results":
        # CIS page: the LATEST result per (asset, rule), only for rules of the asset's CURRENT
        # benchmark (results from a superseded benchmark are history, not posture).
        from ..modules.compliance_plugins.services.strict_matcher import applicable_plugins_for_asset
        latest = db.execute(_t(
            "select distinct on (asset_id, plugin_id) id, asset_id, plugin_id "
            "from grc_compliance_plugin_runs where asset_id is not null "
            "order by asset_id, plugin_id, started_at desc nulls last, id desc")).fetchall()
        assets = {a.id: a for a in db.query(ITAsset).filter(
            ITAsset.id.in_({r[1] for r in latest}),
            func.coalesce(ITAsset.status, "") != "adhoc").all()}
        cache: Dict[Any, set] = {}
        keep = []
        for rid, aid, pid in latest:
            a = assets.get(aid)
            if a is None:
                continue
            osn = getattr(a, "os_normalized", None)
            if osn:
                key = (a.tenant_id, osn)
                if key not in cache:
                    plugins, _ = applicable_plugins_for_asset(db, a.tenant_id, osn)
                    cache[key] = {p.id for p in plugins}
                if cache[key] and pid not in cache[key]:
                    continue
            keep.append(rid)
        return q.filter(model.id.in_(keep or [-1]))
    if ds == "discovery":
        # One row per device: its latest sighting (by IP, else host name).
        ids = [r[0] for r in db.execute(_t(
            "select distinct on (coalesce(ip_address, host_name, id::text)) id "
            "from grc_discovery_observations "
            "order by coalesce(ip_address, host_name, id::text), observed_at desc nulls last, id desc"))]
        return q.filter(model.id.in_(ids or [-1]))
    if ds == "risk_posture":
        # Risk Posture page: the CURRENT score per scored inventory asset (not the daily history,
        # not ad-hoc lab targets, not sweep-only devices).
        ids = [r[0] for r in db.execute(_t(
            "select distinct on (s.asset_id) s.id from grc_asset_risk_snapshots s "
            "join grc_it_assets a on a.id = s.asset_id "
            "where coalesce(a.status,'') <> 'adhoc' "
            "and not (coalesce(a.origin_source,'') = 'network_sweep' and coalesce(a.discovery_state,'') <> 'managed') "
            "order by s.asset_id, s.snapshot_date desc, s.computed_at desc nulls last, s.id desc"))]
        return q.filter(model.id.in_(ids or [-1]))
    if ds in ("ai_inventory", "ai_usage_exposure"):
        # shortcut: a text match on the JSON, portable across Postgres and sqlite; a JSONB ? index if it gets slow
        return q.filter(cast(ITAsset.platform_properties, String).like('%"ai_items"%'))
    if ds == "pentest_findings":
        # Exploit page: results that belong to an engagement that still exists.
        return q.filter(model.run_id.in_(db.query(PentestRun.id)))
    return q


def _scope_assets(q, model: Any, body: Any):
    """Category scope + explicit asset picker + per-dataset default scope — shared by /query, /export, /aggregate."""
    q = _default_scope(q, model, body)
    q = _apply_asset_categories(q, model, body.asset_categories)
    return _apply_asset_ids(q, model, body.asset_ids)


def _sbp_rows(db: Session, rows: List[Any]) -> List[Dict[str, Any]]:
    """One SBP return row per asset, keyed by the template field keys."""
    from ..modules.sbp_inventory import service as sbp  # lazy: pulls vendor feeds
    return [{f["key"]: f["value"] for f in sbp.build_row(db, a.tenant_id, a)} for a in rows]


def _ai_items_of(host: Any) -> List[Dict[str, Any]]:
    v = (getattr(host, "platform_properties", None) or {}).get("ai_items") or []
    v = v.values() if isinstance(v, dict) else v
    return [i for i in v if isinstance(i, dict)]


def _ai_seen(item: Dict[str, Any], key: str, pick) -> Optional[str]:
    """The item's own first/last seen, else the earliest/latest over its collectors (agent, agentless, probe)."""
    if item.get(key):
        return item[key]
    vals = [s.get(key) for s in (item.get("sources") or {}).values() if isinstance(s, dict) and s.get(key)]
    return pick(vals) if vals else None


def _ai_rows(db: Session, hosts: List[Any]) -> List[Dict[str, Any]]:
    """AI Inventory report rows: one per item on each host, ordered by host then tool."""
    out = []
    for h in hosts:
        host = h.host_name or h.name
        for it in _ai_items_of(h):
            appr = it.get("approval")
            appr_status = (appr.get("status") if isinstance(appr, dict) else appr) or "unreviewed"
            listen = [l for l in (it.get("listen") or []) if isinstance(l, dict)]
            out.append({
                "id": f"{h.id}:{it.get('key') or ''}",
                "host": host, "host_asset_id": h.id,
                "tool": it.get("name") or it.get("key"), "key": it.get("key"),
                "category": (it.get("category") or "").replace("_", " ") or None,
                "version": it.get("version"), "users": ", ".join(u for u in (it.get("users") or []) if u) or None,
                "running": "Yes" if it.get("running") else "No",
                "exposed": "Yes" if it.get("exposed") else "No",
                "ports": ", ".join(f"{l.get('bind')}:{l.get('port')}" for l in listen) or None,
                "models": len(it.get("models") or []),
                "approval": appr_status.replace("_", " ").capitalize(),
                "tracked_asset_id": it.get("tracked_asset_id"),
                "ai_status": "No longer seen" if it.get("status") == "removed" else "Present",
                "sources": ", ".join(sorted((it.get("sources") or {}).keys())) or None,
                "first_seen": _ai_seen(it, "first_seen", min), "last_seen": _ai_seen(it, "last_seen", max),
            })
    return sorted(out, key=lambda r: ((r["host"] or "").lower(), (r["tool"] or "").lower()))


def _ai_usage_rows(db: Session, hosts: List[Any]) -> List[Dict[str, Any]]:
    """AI usage & exposure: the items reachable from the network or never reviewed, last seen first."""
    rows = [r for r in _ai_rows(db, hosts) if r["exposed"] == "Yes" or r["approval"] == "Unreviewed"]
    return sorted(rows, key=lambda r: r["last_seen"] or "", reverse=True)


def _serialize_rows(spec: DatasetSpec, rows: List[Any], db: Session) -> List[Dict[str, Any]]:
    """ORM rows -> report rows (FK names resolved). Shared by /query and /export."""
    if spec.row_builder is not None:
        return spec.row_builder(db, rows)
    if spec.summary_builder is not None:
        return spec.summary_builder(db, rows)
    serialized = [_serialize(spec, r) for r in rows]
    _resolve_user_fields(spec, serialized, db)
    _resolve_ref_fields(spec, rows, serialized, db)
    if spec.row_post is not None:
        spec.row_post(db, serialized)
    return serialized


@router.post("/query")
def query_dataset(body: QueryBody, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Run a paginated, filtered, sorted query for one registered dataset."""
    spec = SERVER_DATASETS.get(body.dataset)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Dataset '{body.dataset}' is not available in server mode.",
        )

    # Authorization: reporting must never be a side door onto a module the user
    # can't open. Gate on the same permission strings the frontend uses.
    if not _user_can(user, db, spec.permissions):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You do not have permission to report on '{body.dataset}'.",
        )

    # Risk Posture is computed live; refresh its daily snapshot right now so this
    # read (preview or download) reflects current risk. Write-on-change, so a
    # no-op write when nothing moved. Must run before we read the snapshot table.
    if body.dataset == "risk_posture":
        _refresh_risk_snapshots(db, user)
    if body.dataset == "licenses":
        _refresh_license_status(db, user)
    if body.dataset == "helpdesk_tickets":
        _refresh_hd_sla(db)

    model = spec.model
    q = db.query(model)
    q = _tenant_scope(q, model, user, db)
    q = _scope_assets(q, model, body)

    q, skipped_filters = _apply_query_filters(
        q, model, spec, body.filters, body.logic, body.search,
    )

    skip = max(0, body.skip)
    limit = max(1, min(body.limit, MAX_LIMIT))
    if spec.summary_builder is not None:
        # grouped dataset: build over every match (same cap as export), then page the groups
        groups = spec.summary_builder(db, q.limit(MAX_EXPORT_ROWS).all())
        total, serialized = len(groups), groups[skip:skip + limit]
    else:
        total = q.count()
        # Sorting — whitelisted columns, dataset default, PK tiebreaker (see _apply_sort).
        q = _apply_sort(q, model, spec, body.sorts)
        rows = q.offset(skip).limit(limit).all()
        serialized = _serialize_rows(spec, rows, db)

    result: Dict[str, Any] = {
        "rows": serialized,
        "total": total,
        "skip": skip,
        "limit": limit,
    }
    if skipped_filters:
        result["warnings"] = {"skipped_filters": skipped_filters}
    return result


MAX_EXPORT_ROWS = 10000


class ExportBody(QueryBody):
    """A /query request plus the chosen output columns and file format."""
    columns: List[str] = Field(default_factory=list)
    format: str = "xlsx"


def _pdf_response(filename_stem: str, dataset_label: str, tenant_name: Optional[str],
                  headers: List[str], rows: List[List[Any]], scope: str = ""):
    """Clean, unbranded PDF: the dataset as title, a meta line (generated, tenant,
    rows, scope), then the selected columns as a paginated table (landscape when
    wide), columns sized to their content, page numbers in the footer."""
    try:
        from reportlab.lib.pagesizes import letter, landscape
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, PageBreak
        from reportlab.lib import colors
        from reportlab.lib.units import inch
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="PDF export is unavailable: the reportlab library is not installed on the server.",
        )
    import html as _html
    import io as _io

    wide = len(headers) > 5
    page = landscape(letter) if wide else letter
    margin = 0.5 * inch
    buf = _io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=margin, rightMargin=margin,
                            topMargin=margin, bottomMargin=margin, title=dataset_label)
    styles = getSampleStyleSheet()
    DARK = colors.HexColor("#0f172a")
    BRAND = colors.HexColor("#005B96")  # the app shell's --color-base
    MUTED = colors.HexColor("#64748b")
    BORDER = colors.HexColor("#e2e8f0")
    ROW_ALT = colors.HexColor("#f8fafc")

    title_style = ParagraphStyle("RBTitle", parent=styles["Title"], fontSize=18, leading=22,
                                 textColor=BRAND, alignment=0, spaceAfter=4)
    meta_style = ParagraphStyle("RBMeta", parent=styles["BodyText"], fontSize=9,
                                textColor=MUTED, spaceAfter=12)
    cell_style = ParagraphStyle("RBCell", parent=styles["BodyText"], fontSize=7, leading=9, textColor=DARK)
    head_style = ParagraphStyle("RBHead", parent=cell_style, fontName="Helvetica-Bold", textColor=colors.white,
                                alignment=1)  # centred, same as the Excel header

    MAX_PDF_ROWS = 2000
    MAX_PDF_CELL = 600
    HEAD_CHAR_PT = 4.6  # ~width of one 7pt bold Helvetica character
    CELL_CHAR_PT = 4.1  # ~width of one 7pt Helvetica character (digits, caps)
    MAX_TOKEN = 18      # IPs, MACs, host names stay on one line; longer tokens may wrap
    PDF_BAND_COLS = 10
    shown = rows[:MAX_PDF_ROWS]

    def esc(v: Any) -> str:
        return _html.escape("" if v is None else str(v))

    story: List[Any] = [Paragraph(esc(dataset_label), title_style)]
    gen = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    meta = (f"Generated: {esc(gen)} &nbsp;&middot;&nbsp; Tenant: {esc(tenant_name or '—')}"
            f" &nbsp;&middot;&nbsp; {len(rows)} row(s)")
    if len(rows) > MAX_PDF_ROWS:
        meta += f" &nbsp;&middot;&nbsp; showing first {MAX_PDF_ROWS} (download Excel for the full set)"
    if scope:
        meta += f"<br/>{esc(scope)}"
    story.append(Paragraph(meta, meta_style))

    def weight(c: int) -> float:
        # a column's share of the page: its longest header word vs its typical value
        word = max((len(w) for w in str(headers[c]).split()), default=4)
        sample = [len("" if r[c] is None else str(r[c])) for r in shown[:200]]
        typical = sum(sample) / len(sample) if sample else 0
        return min(40.0, max(6.0, float(word), typical))

    def band_widths(band: List[int]) -> List[float]:
        # every column first gets room for its longest header word (no "Subn-et"
        # splits), then the rest of the page is shared by typical value length
        # ...and for its longest unbreakable value (an IP / MAC / host name never splits)
        def token(c: int) -> int:
            return min(MAX_TOKEN, max((len(w) for r in shown[:200] for w in str(r[c] or "").split()), default=0))
        mins = [max(max((len(x) for x in str(headers[c]).split()), default=4) * HEAD_CHAR_PT,
                    token(c) * CELL_CHAR_PT) + 10
                for c in band]
        w = [weight(c) for c in band]
        widths = [m + max(0.0, avail - sum(mins)) * x / sum(w) for m, x in zip(mins, w)]
        scale = min(1.0, avail / sum(widths))
        return [x * scale for x in widths]

    def footer(canvas, doc_) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(margin, margin / 2, f"{dataset_label} · {gen}")
        canvas.drawRightString(page[0] - margin, margin / 2, f"Page {doc_.page}")
        canvas.restoreState()

    def cell(v: Any) -> str:
        # A row can't split across pages: cap a PDF cell so one row always fits a page
        # (CSV/XLSX keep the full value).
        t = "" if v is None else str(v)
        return esc(t if len(t) <= MAX_PDF_CELL else t[:MAX_PDF_CELL] + "…")

    # Wide datasets (the 52-column SBP return) can't fit one page width: print the
    # columns in bands of PDF_BAND_COLS, each band repeating the first (identity) column.
    ncols = max(1, len(headers))
    rest = list(range(1, ncols))
    bands = ([[0] + rest[i:i + PDF_BAND_COLS - 1] for i in range(0, len(rest), PDF_BAND_COLS - 1)]
             if ncols > PDF_BAND_COLS else [list(range(ncols))])
    avail = page[0] - 2 * margin
    for bi, band in enumerate(bands):
        if len(bands) > 1:
            if bi:
                story.append(PageBreak())
            first = 1 if bi == 0 else band[1] + 1
            story.append(Paragraph(f"Part {bi + 1} of {len(bands)} · columns {first}–{band[-1] + 1} of {ncols}",
                                   meta_style))
        data = [[Paragraph(esc(headers[c]).replace("\n", "<br/>"), head_style) for c in band]]
        data += [[Paragraph(cell(r[c]), cell_style) for c in band] for r in shown]
        table = Table(data, colWidths=band_widths(band), repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), BRAND),
            ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ROW_ALT]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(table)
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    buf.seek(0)
    # Non-streamed Response: a StreamingResponse here crashes under the audit
    # BaseHTTPMiddleware ("Unexpected message received: http.request"). The PDF is
    # already fully rendered in memory.
    from fastapi.responses import Response
    return Response(
        content=buf.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename_stem}.pdf"'},
    )


def _html_response(filename_stem: str, dataset_label: str, tenant_name: Optional[str],
                   headers: List[str], rows: List[List[Any]], scope: str = ""):
    """Clean, unbranded standalone HTML report: a title + meta header, then the
    selected columns/rows as a styled table (sticky header + first column, wraps
    long text, prints landscape). Downloads as .html (self-contained, openable in
    any browser)."""
    import html as _html
    from datetime import datetime as _dt
    esc = lambda v: _html.escape("" if v is None else str(v))
    gen = _dt.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    thead = "".join(f"<th>{esc(h).replace(chr(10), '<br>')}</th>" for h in headers)
    body_rows = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in r) + "</tr>" for r in rows)
    if not body_rows:
        body_rows = f'<tr><td colspan="{max(1, len(headers))}" class="empty">No rows match the selected filters.</td></tr>'
    doc = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{esc(dataset_label)} report</title><style>"
        ":root{color-scheme:light}"
        "body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#0f172a;margin:28px;background:#fff}"
        "h1{font-size:22px;margin:0 0 6px;color:#005B96}"
        ".meta{color:#64748b;font-size:12.5px;margin-bottom:4px}"
        ".scope{color:#334155;font-size:12.5px;margin-bottom:18px}"
        ".wrap{overflow:auto;max-height:80vh;border:1px solid #cbd5e1;border-radius:8px}"
        "table{border-collapse:separate;border-spacing:0;width:100%;font-size:12.5px}"
        "th,td{border-bottom:1px solid #e2e8f0;border-right:1px solid #e2e8f0;padding:7px 10px;text-align:left;vertical-align:top}"
        "th{min-width:110px;max-width:260px}"
        "td{max-width:380px;overflow-wrap:anywhere;background:#fff}"
        "thead th{background:#005B96;color:#fff;position:sticky;top:0;z-index:2;font-weight:700;text-align:center;vertical-align:middle}"
        "tbody tr:nth-child(even) td{background:#eef3f8}"
        "th:first-child,td:first-child{position:sticky;left:0;z-index:1;font-weight:600}"
        "thead th:first-child{z-index:3}"
        "td.empty{text-align:center;color:#64748b;padding:22px}"
        "@media print{@page{size:landscape;margin:12mm}body{margin:0}.wrap{overflow:visible;max-height:none;border:0}"
        "thead{display:table-header-group}th,td{position:static!important}tr{break-inside:avoid}}"
        "</style></head><body>"
        f"<h1>{esc(dataset_label)}</h1>"
        f'<div class="meta">Generated: {esc(gen)} &middot; Tenant: {esc(tenant_name or "—")} &middot; {len(rows)} row(s)</div>'
        f'<div class="scope">{esc(scope or "All rows")}</div>'
        f'<div class="wrap"><table><thead><tr>{thead}</tr></thead><tbody>{body_rows}</tbody></table></div>'
        "</body></html>"
    )
    from fastapi.responses import HTMLResponse
    return HTMLResponse(content=doc, headers={"Content-Disposition": f'attachment; filename="{filename_stem}.html"'})


def _refresh_risk_snapshots(db: Session, user) -> None:
    """Recompute + persist the current risk snapshot for the caller's tenant(s)
    right before a Risk Posture report is read, so a downloaded report reflects
    risk current to THIS moment — not just the last time someone opened the
    dashboard. The snapshot writer (risk_posture.service) is write-on-change +
    deduped per day, so this is a no-op write when nothing changed. Non-fatal:
    a refresh failure must not block the export (the report just reads whatever
    snapshot is already there)."""
    try:
        from ..modules.risk_posture.service import compute_tenant_posture
        for tid in (get_user_tenants(user, db) or []):
            compute_tenant_posture(db, tid)  # side effect: persists the snapshot
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


def _refresh_license_status(db: Session, user) -> None:
    """Flip lapsed licence lines to status='expired' right before the Software
    Licenses dataset is read, so a downloaded report agrees with the register
    (expiry is otherwise only swept when someone opens the licensing pages).
    Cheap, write-on-change, non-fatal."""
    try:
        from ..modules.license_management.service import sweep_expired
        for tid in (get_user_tenants(user, db) or []):
            sweep_expired(db, tid)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


def _refresh_hd_sla(db: Session) -> None:
    """Persist each Help Desk ticket's live SLA status (helpdesk_native/sla_state.py)
    right before the tickets dataset is read, so the report's agreement_status column,
    filters and breakdowns count breaches exactly as the Help Desk dashboard does, even
    when the 5-minute beat sweep hasn't run. Write-on-change; non-fatal."""
    try:
        from ..modules.helpdesk_native import sla_state
        from ..modules.helpdesk_native.common import tenant_id as _hd_tid
        tid = _hd_tid(db)
        if tid is not None:
            sla_state.sync_stored(db, tid)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("reporting: help desk SLA refresh failed", exc_info=True)
        try:
            db.rollback()
        except Exception:
            pass


@router.post("/export")
def export_dataset(body: ExportBody, db: Session = Depends(get_db), user=Depends(require_auth)):
    """Stream one registered dataset to CSV/XLSX through the SAME filter/sort engine
    as /query. Columns default to the full projection (user FKs shown as names).
    Reuses search_router._report_export so there is one file-building path."""
    spec = SERVER_DATASETS.get(body.dataset)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Dataset '{body.dataset}' is not available for export.",
        )
    if not _user_can(user, db, spec.permissions):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You do not have permission to report on '{body.dataset}'.",
        )

    # Risk Posture is computed live; refresh its daily snapshot right now so this
    # read (preview or download) reflects current risk. Write-on-change, so a
    # no-op write when nothing moved. Must run before we read the snapshot table.
    if body.dataset == "risk_posture":
        _refresh_risk_snapshots(db, user)
    if body.dataset == "licenses":
        _refresh_license_status(db, user)
    if body.dataset == "helpdesk_tickets":
        _refresh_hd_sla(db)

    model = spec.model
    q = db.query(model)
    q = _tenant_scope(q, model, user, db)
    q = _scope_assets(q, model, body)
    q, _ = _apply_query_filters(q, model, spec, body.filters, body.logic, body.search)
    q = _apply_sort(q, model, spec, body.sorts)
    # ponytail: hard row cap so one export can't OOM the worker; raise if a tenant
    # legitimately needs a bigger single file.
    rows = q.limit(MAX_EXPORT_ROWS).all()

    serialized = _serialize_rows(spec, rows, db)

    valid = set(spec.fields) | set(spec.user_fields.values())
    chosen = [c for c in body.columns if c in valid] or _report_columns(spec)
    headers = [spec.export_labels.get(c) or _col_label(c) for c in chosen]
    from ..modules.report_scheduler import house_dates, tenant_tz
    tz_name = tenant_tz.tenant_tz_name(db, _tenant_id(user, db))
    tz = tenant_tz.zone(tz_name)
    out_rows = [[_cell_text(_duration_cell(c, row.get(c)), tz) for c in chosen]
                for row in serialized]
    if body.dataset.startswith(("helpdesk_", "hd_std_")):
        out_rows = [[_hd_code_cell(v) for v in r] for r in out_rows]

    fmt = (body.format or "csv").lower()
    label = _dataset_label(body.dataset)
    scope = _scope_line(db, user, body)
    tenant = db.query(Tenant).first()
    tenant_name = (getattr(tenant, "name", None) or getattr(tenant, "display_name", None)
                   or getattr(tenant, "slug", None))
    if fmt == "pdf":
        return _pdf_response(body.dataset, label, tenant_name, headers, out_rows, scope)
    if fmt == "html":
        return _html_response(body.dataset, label, tenant_name, headers, out_rows, scope)

    from .search_router import _report_export  # lazy import: no load-time coupling
    info = [("Report", label), ("Generated", f"{house_dates.fmt_datetime(datetime.utcnow(), tz)} ({tz_name})"),
            ("Tenant", tenant_name or "—"), ("Rows", len(out_rows)), ("Columns", len(headers)),
            ("Scope", scope)]
    if body.dataset == "sbp_inventory":
        info = None  # the bank's return stays a single-sheet workbook
    return _report_export(body.dataset, headers, out_rows, fmt, title=label, info=info)


SCOPE_NAMES_SHOWN = 8


def _scope_line(db: Session, user: Any, body: Any) -> str:
    """What the file covers, in words: picked assets (by name), filters, search."""
    parts: List[str] = []
    ids = body.asset_ids or []
    if ids:
        q = db.query(ITAsset.name).filter(ITAsset.id.in_(ids[:SCOPE_NAMES_SHOWN]))
        q = _tenant_scope(q, ITAsset, user, db)
        names = [n or "(unnamed)" for (n,) in q.all()]
        more = len(ids) - len(names)
        parts.append(f"Assets ({len(ids)}): " + ", ".join(names) + (f" +{more} more" if more > 0 else ""))
    if body.filters:
        joiner = f" {'OR' if str(body.logic).upper() == 'OR' else 'AND'} "
        parts.append("Filters: " + joiner.join(
            f"{_col_label(f.col)} {f.op} {'' if f.value is None else f.value}".strip() for f in body.filters))
    if body.search:
        parts.append(f"Search: {body.search}")
    return " · ".join(parts) or "All rows"


TIMELINE_MONTHS = 12


class TimelineBody(QueryBody):
    """A /query scope (filters, asset picker, categories) for the month-by-month trend."""
    months: int = TIMELINE_MONTHS


_TIME_COLUMNS = ("created_at", "discovered_at", "observed_at", "started_at", "opening_date")


def _timeline_column(spec: DatasetSpec):
    """The dataset's own time axis: its default sort column when that is a date/time,
    else the first date/time column of _TIME_COLUMNS it has."""
    for name in (spec.default_order[0],) + _TIME_COLUMNS:
        col = _col(spec.model, name)
        try:
            if col is not None and col.type.python_type in (datetime, date):
                return col
        except NotImplementedError:
            continue
    return None


@router.post("/timeline")
def timeline_dataset(body: TimelineBody, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Rows per calendar month over the last `months` months (oldest first, empty
    months included), on the dataset's own date column, with the same scope as
    /query. {"column": None} when the dataset has no time axis."""
    spec = SERVER_DATASETS.get(body.dataset)
    if spec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Dataset '{body.dataset}' is not available.")
    if not _user_can(user, db, spec.permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"You do not have permission to report on '{body.dataset}'.")
    col = None if spec.summary_builder is not None else _timeline_column(spec)  # groups: no time axis
    if col is None:
        return {"column": None, "points": []}
    months = max(1, min(int(body.months or TIMELINE_MONTHS), 36))
    now = datetime.utcnow()
    keys = []
    y, m = now.year, now.month
    for _ in range(months):
        keys.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    keys.reverse()
    start = datetime(int(keys[0][:4]), int(keys[0][5:]), 1)
    bucket = (func.strftime("%Y-%m", col) if db.get_bind().dialect.name == "sqlite"
              else func.to_char(col, "YYYY-MM"))
    q = db.query(bucket.label("month"), func.count().label("n")).select_from(spec.model)
    q = _tenant_scope(q, spec.model, user, db)
    q = _scope_assets(q, spec.model, body)
    q, _ = _apply_query_filters(q, spec.model, spec, body.filters, body.logic, body.search)
    counts = {m_: int(n) for m_, n in q.filter(col >= start).group_by(bucket).all() if m_}
    return {"column": col.key, "points": [{"month": k, "count": counts.get(k, 0)} for k in keys]}


@router.post("/aggregate")
def aggregate_dataset(body: AggregateBody, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Run allowlisted GROUP BY + aggregate measures for one server dataset.

    Filters apply first (WHERE), then grouping. Only columns present on the
    model and functions in ``_ALLOWED_AGG_FNS`` are accepted — never raw SQL.
    """
    spec = SERVER_DATASETS.get(body.dataset)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Dataset '{body.dataset}' is not available in server mode.",
        )
    if not _user_can(user, db, spec.permissions):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You do not have permission to report on '{body.dataset}'.",
        )
    if not body.measures:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one measure is required.",
        )
    if body.dataset == "licenses":
        _refresh_license_status(db, user)
    if body.dataset == "helpdesk_tickets":
        _refresh_hd_sla(db)

    model = spec.model
    # Allowlist: real table columns that are filterable, sortable, or projected.
    allowed_cols = set(spec.fields) | set(spec.sortable) | set(spec.filterable.keys())

    skipped_group_by: List[str] = []
    group_cols = []
    group_keys: List[str] = []
    for key in body.group_by:
        if key not in allowed_cols:
            skipped_group_by.append(key)
            continue
        col = _col(model, key)
        if col is None:
            skipped_group_by.append(key)
            continue
        group_cols.append(col)
        group_keys.append(key)

    skipped_measures: List[str] = []
    select_exprs = list(group_cols)
    measure_meta: List[Dict[str, Any]] = []  # parallel to measure aliases after group cols

    for m in body.measures:
        fn = (m.fn or "count").lower().strip()
        if fn not in _ALLOWED_AGG_FNS:
            skipped_measures.append(m.id)
            continue
        field = (m.field or "").strip() or None
        col = None
        if fn == "count" and not field:
            col = None
        else:
            if not field or field not in allowed_cols:
                skipped_measures.append(m.id)
                continue
            col = _col(model, field)
            if col is None:
                skipped_measures.append(m.id)
                continue
            # sum/avg only on numeric-typed filterable columns (or any real column
            # when the dataset didn't declare a type — still safer than free SQL).
            if fn in ("sum", "avg"):
                kind = spec.filterable.get(field)
                if kind is not None and kind != "number":
                    skipped_measures.append(m.id)
                    continue

        expr = _agg_sql(fn, col)
        if expr is None:
            skipped_measures.append(m.id)
            continue
        alias = f"m_{m.id}"
        select_exprs.append(expr.label(alias))
        measure_meta.append({
            "id": m.id,
            "alias": alias,
            "fn": fn,
            "field": field,
            "pct_of_total": bool(m.pct_of_total) and fn in ("count", "count_distinct"),
            "label": _measure_label(fn, field, spec),
        })

    if not measure_meta:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No valid measures after allowlist checks.",
        )

    q = db.query(*select_exprs).select_from(model)
    q = _tenant_scope(q, model, user, db)
    q = _scope_assets(q, model, body)
    q, skipped_filters = _apply_query_filters(
        q, model, spec, body.filters, body.logic, body.search,
    )
    if group_cols:
        q = q.group_by(*group_cols)

    # Optional sort — only over group keys or measure aliases.
    order_clauses = []
    labeled = {getattr(se, "key", None) or getattr(se, "name", None): se for se in select_exprs}
    for s in body.sorts:
        key = s.key
        col_expr = None
        if key in group_keys:
            col_expr = _col(model, key)
        elif key in labeled:
            col_expr = labeled[key]
        elif key.startswith("m_") and key in labeled:
            col_expr = labeled[key]
        if col_expr is None:
            continue
        order_clauses.append(col_expr.desc() if str(s.dir).lower() == "desc" else col_expr.asc())
    if order_clauses:
        q = q.order_by(*order_clauses)
    elif group_cols:
        q = q.order_by(*[c.asc() for c in group_cols])

    raw_rows = q.limit(MAX_LIMIT).all()

    # Grand totals for pct_of_total (ungrouped aggregates over the same filter).
    grand_vals: Dict[str, Any] = {}
    need_pct = any(mm["pct_of_total"] for mm in measure_meta)
    if need_pct:
        g_exprs = []
        for mm in measure_meta:
            field = mm["field"]
            col = _col(model, field) if field else None
            g_exprs.append(_agg_sql(mm["fn"], col).label(mm["alias"]))
        gq = db.query(*g_exprs).select_from(model)
        gq = _tenant_scope(gq, model, user, db)
        gq = _scope_assets(gq, model, body)
        gq, _ = _apply_query_filters(gq, model, spec, body.filters, body.logic, body.search)
        g_row = gq.one()
        g_map = g_row._mapping if hasattr(g_row, "_mapping") else None
        for i, mm in enumerate(measure_meta):
            raw_v = g_map[mm["alias"]] if g_map is not None else g_row[i]
            grand_vals[mm["alias"]] = _num_or_none(raw_v)

    out_rows: List[Dict[str, Any]] = []
    for raw in raw_rows:
        mapping = raw._mapping if hasattr(raw, "_mapping") else None
        row: Dict[str, Any] = {}
        for i, key in enumerate(group_keys):
            v = mapping[key] if mapping is not None else raw[i]
            if isinstance(v, (datetime, date)):
                v = v.isoformat()
            row[key] = v
        for mi, mm in enumerate(measure_meta):
            alias = mm["alias"]
            v = mapping[alias] if mapping is not None else raw[len(group_keys) + mi]
            v = _num_or_none(v)
            row[alias] = v
            if mm["pct_of_total"]:
                g = grand_vals.get(alias)
                row[f"{alias}_pct"] = (
                    round((float(v) / float(g)) * 100, 1)
                    if g and v is not None and float(g) > 0
                    else None
                )
        out_rows.append(row)

    columns: List[Dict[str, Any]] = []
    for key in group_keys:
        kind = spec.filterable.get(key, "text")
        columns.append({"key": key, "label": key.replace("_", " ").title(), "type": kind})
    for mm in measure_meta:
        columns.append({"key": mm["alias"], "label": mm["label"], "type": "number"})
        if mm["pct_of_total"]:
            columns.append({"key": f"{mm['alias']}_pct", "label": "% of total", "type": "number"})

    result: Dict[str, Any] = {
        "rows": out_rows,
        "total": len(out_rows),
        "columns": columns,
        "grand": {mm["alias"]: grand_vals.get(mm["alias"]) for mm in measure_meta} if need_pct else None,
    }
    warnings: Dict[str, Any] = {}
    if skipped_filters:
        warnings["skipped_filters"] = skipped_filters
    if skipped_group_by:
        warnings["skipped_group_by"] = skipped_group_by
    if skipped_measures:
        warnings["skipped_measures"] = skipped_measures
    if warnings:
        result["warnings"] = warnings
    return result


def _num_or_none(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _measure_label(fn: str, field: Optional[str], _spec: DatasetSpec) -> str:
    labels = {
        "count": "Count",
        "count_distinct": "Distinct",
        "sum": "Sum",
        "avg": "Avg",
        "min": "Min",
        "max": "Max",
    }
    prefix = labels.get(fn, fn)
    if fn == "count" and not field:
        return prefix
    pretty = (field or "").replace("_", " ").title()
    if fn == "count_distinct":
        return f"Distinct {pretty}"
    return f"{prefix} {pretty}"


# ── Saved reports ──────────────────────────────────────────────────────────
_REPORT_TABLE_ENSURED: set = set()


def _ensure_report_table(db: Session) -> None:
    """Self-heal grc_report_definitions for tenant DBs that predate the model.

    This app has no Alembic; create_all runs at tenant provisioning, so existing
    tenants need a checkfirst create on first use (same pattern as MetricTarget).
    """
    try:
        key = str(getattr(db.get_bind(), "url", "default"))
    except Exception:  # noqa: BLE001
        key = "default"
    if key in _REPORT_TABLE_ENSURED:
        return
    try:
        ReportDefinition.__table__.create(bind=db.get_bind(), checkfirst=True)
        _REPORT_TABLE_ENSURED.add(key)
    except Exception:  # noqa: BLE001 — never block the caller
        pass


class ReportDefIn(BaseModel):
    slug: str
    name: str
    dataset: str
    spec: Dict[str, Any] = Field(default_factory=dict)
    is_shared: bool = False


def _report_out(r: ReportDefinition, user_id: Optional[int]) -> Dict[str, Any]:
    return {
        "slug": r.slug,
        "name": r.name,
        "dataset": r.dataset,
        "spec": r.spec or {},
        "is_shared": bool(r.is_shared),
        "is_mine": r.created_by == user_id,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


@router.get("/reports")
def list_reports(db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Reports the caller can see: their own, plus anything shared in the tenant."""
    _ensure_report_table(db)
    rows = (
        db.query(ReportDefinition)
        .filter(or_(ReportDefinition.created_by == user.id, ReportDefinition.is_shared.is_(True)))
        .order_by(ReportDefinition.updated_at.desc())
        .all()
    )
    return {"reports": [_report_out(r, user.id) for r in rows]}


@router.get("/reports/{slug}")
def get_report(slug: str, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Fetch one saved report by slug (own or shared-in-tenant)."""
    _ensure_report_table(db)
    own = (
        db.query(ReportDefinition)
        .filter(ReportDefinition.slug == slug, ReportDefinition.created_by == user.id)
        .first()
    )
    if own is not None:
        return _report_out(own, user.id)
    shared = (
        db.query(ReportDefinition)
        .filter(ReportDefinition.slug == slug, ReportDefinition.is_shared.is_(True))
        .first()
    )
    if shared is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found.")
    return _report_out(shared, user.id)


@router.post("/reports")
def upsert_report(body: ReportDefIn, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Create or update one of the caller's own reports (keyed by slug).

    A shared report belonging to someone else is never mutated here — saving it
    creates the caller's own copy under the same slug, which the (slug, owner)
    uniqueness allows.
    """
    _ensure_report_table(db)
    row = (
        db.query(ReportDefinition)
        .filter(ReportDefinition.slug == body.slug, ReportDefinition.created_by == user.id)
        .first()
    )
    if row is None:
        try:
            tenant_id = get_user_primary_tenant(user, db)
        except Exception:
            tenant_id = None
        row = ReportDefinition(slug=body.slug, created_by=user.id, tenant_id=tenant_id)
        db.add(row)

    row.name = body.name
    row.dataset = body.dataset
    row.spec = body.spec
    row.is_shared = body.is_shared
    db.commit()
    db.refresh(row)
    return _report_out(row, user.id)


@router.delete("/reports/{slug}")
def delete_report(slug: str, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Delete one of the caller's own reports. Shared reports owned by someone
    else are not the caller's to remove."""
    _ensure_report_table(db)
    row = (
        db.query(ReportDefinition)
        .filter(ReportDefinition.slug == slug, ReportDefinition.created_by == user.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found (or not yours to delete).")
    db.delete(row)
    db.commit()
    return {"deleted": slug}


# ── Cross-module linkage enrichment ───────────────────────────────────────────

class EnrichBody(BaseModel):
    dataset: str
    rows: List[Dict[str, Any]] = Field(default_factory=list)
    includes: List[str] = Field(default_factory=list)
    # Open column keys to project (xmod_<dataset>__<field>, link_*, …)
    project: List[str] = Field(default_factory=list)


@router.get("/linkages")
def list_linkages(dataset: str, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Return linkable modules + column definitions for a dataset.

    Prefer the open catalog (every other module's fields). Legacy aggregate
    fields are merged in when present.
    """
    catalog = report_linkages.get_linkage_catalog(dataset)
    spec = SERVER_DATASETS.get(dataset)
    if spec and not _user_can(user, db, spec.permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot access this dataset.")
    return {"dataset": dataset, "linkages": catalog}


@router.post("/enrich")
def enrich_dataset_rows(body: EnrichBody, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Merge cross-module linkage columns into report rows (batch, tenant-scoped)."""
    spec = SERVER_DATASETS.get(body.dataset)
    if spec and not _user_can(user, db, spec.permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot access this dataset.")
    enriched = report_linkages.enrich_rows(
        db,
        dataset=body.dataset,
        rows=body.rows,
        includes=body.includes,
        project=body.project or None,
    )
    return {"rows": enriched, "includes": body.includes}


# ── Trends (cross-module time-series) ──────────────────────────────────────────
# Historical snapshots live in grc_metric_snapshot (written daily by the same
# per-tenant sweep that writes the risk KPIs). These endpoints read that history,
# compute period-over-period deltas + a RAG status against each metric's target,
# and let a user set targets or capture a snapshot on demand. Every metric is
# gated by the SAME module permission its /reports dataset uses.

_TARGET_ENSURED: set = set()


def _ensure_target_table(db: Session) -> None:
    try:
        key = str(getattr(db.get_bind(), "url", "default"))
    except Exception:  # noqa: BLE001
        key = "default"
    if key in _TARGET_ENSURED:
        return
    try:
        MetricTarget.__table__.create(bind=db.get_bind(), checkfirst=True)
        _TARGET_ENSURED.add(key)
    except Exception:  # noqa: BLE001 — never block the caller
        pass


def _tenant_id(user: Any, db: Session) -> int:
    tids = get_user_tenants(user, db)
    if tids:
        return tids[0]
    try:
        return get_user_primary_tenant(user, db) or 0
    except Exception:  # noqa: BLE001
        return 0


def _targets_map(db: Session, tenant_id: int) -> Dict[tuple, MetricTarget]:
    _ensure_target_table(db)
    rows = db.query(MetricTarget).filter(MetricTarget.tenant_id == tenant_id).all()
    return {(r.metric, r.dimension, r.dimension_value): r for r in rows}


def _effective_target(mdef, targets: Dict[tuple, MetricTarget],
                      dimension: str = "overall", dimension_value: str = "all"):
    """A tenant override for this exact scope, else the overall override, else the
    catalog default."""
    row = targets.get((mdef.key, dimension, dimension_value)) or targets.get((mdef.key, "overall", "all"))
    if row is not None:
        return row.target, row.warn, row.critical
    return mdef.target, mdef.warn, mdef.critical


def _series_stats(points: List[dict], mdef, target, warn) -> Dict[str, Any]:
    """Current value, period-over-period delta (vs ~30 days earlier, else the
    earliest point) and RAG status for a single series."""
    if not points:
        return {"current": None, "previous": None, "delta_abs": None,
                "delta_pct": None, "status": "none", "as_of": None}
    current = points[-1]["value"]
    as_of = points[-1]["date"]
    previous = None
    try:
        cutoff = date.fromisoformat(as_of[:10]) - timedelta(days=30)
        for p in points[:-1]:
            if date.fromisoformat(p["date"][:10]) <= cutoff:
                previous = p["value"]
    except (ValueError, TypeError):
        previous = None
    if previous is None and len(points) > 1:
        previous = points[0]["value"]
    delta_abs = (current - previous) if (current is not None and previous is not None) else None
    delta_pct = (round(delta_abs / previous * 100, 1)
                 if (delta_abs is not None and previous not in (None, 0)) else None)
    return {
        "current": current,
        "previous": previous,
        "delta_abs": round(delta_abs, 1) if delta_abs is not None else None,
        "delta_pct": delta_pct,
        "status": metric_catalog.rag_status(current, mdef.direction, target, warn),
        "as_of": as_of,
    }


def _metric_meta(mdef, target, warn, critical) -> Dict[str, Any]:
    return {
        "key": mdef.key, "label": mdef.label, "module": mdef.module,
        "module_label": metric_catalog.MODULE_LABELS.get(mdef.module, mdef.module),
        "unit": mdef.unit, "direction": mdef.direction, "dimension": mdef.dimension,
        "definition": mdef.definition, "target": target, "warn": warn, "critical": critical,
    }


@router.get("/trends/catalog")
def trends_catalog(db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Metrics the caller can trend, with metadata + effective targets, grouped by module."""
    tenant_id = _tenant_id(user, db)
    granted = _user_perm_names(user, db)
    targets = _targets_map(db, tenant_id)
    metrics_out = []
    for m in metric_catalog.METRICS:
        if not any(_satisfies(granted, r) for r in m.permissions):
            continue
        t, w, c = _effective_target(m, targets)
        metrics_out.append(_metric_meta(m, t, w, c))
    modules = [{"key": k, "label": metric_catalog.MODULE_LABELS[k]}
               for k in metric_catalog.MODULE_ORDER
               if any(x["module"] == k for x in metrics_out)]
    return {"modules": modules, "metrics": metrics_out}


@router.get("/trends/overview")
def trends_overview(days: int = 180, db: Session = Depends(get_db),
                    user=Depends(require_auth)) -> Dict[str, Any]:
    """One card per accessible overall metric: current value, delta, RAG status,
    target and the full series — enough to render the whole Trends board."""
    days = max(7, min(days, 730))
    tenant_id = _tenant_id(user, db)
    tids = [tenant_id]
    metric_snapshots.ensure_table(db)
    granted = _user_perm_names(user, db)
    targets = _targets_map(db, tenant_id)
    cards = []
    for m in metric_catalog.METRICS:
        if not any(_satisfies(granted, r) for r in m.permissions):
            continue
        points = metric_snapshots.read_trend(db, tids, m.key, days)
        t, w, c = _effective_target(m, targets)
        card = _metric_meta(m, t, w, c)
        card.update(_series_stats(points, m, t, w))
        card["points"] = points
        cards.append(card)
    return {"days": days, "cards": cards}


@router.get("/trends/series")
def trends_series(metric: str, days: int = 180, dimension: str = "overall",
                  dimension_value: str = "all", db: Session = Depends(get_db),
                  user=Depends(require_auth)) -> Dict[str, Any]:
    """One metric's time-series (optionally a single dimension slice) + stats."""
    m = metric_catalog.get(metric)
    if m is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown metric '{metric}'.")
    if not _user_can(user, db, m.permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot view this metric.")
    days = max(7, min(days, 730))
    tenant_id = _tenant_id(user, db)
    metric_snapshots.ensure_table(db)
    points = metric_snapshots.read_trend(db, [tenant_id], metric, days, dimension, dimension_value)
    targets = _targets_map(db, tenant_id)
    t, w, c = _effective_target(m, targets, dimension, dimension_value)
    out = _metric_meta(m, t, w, c)
    out.update(_series_stats(points, m, t, w))
    out["points"] = points
    out["dimension_value"] = dimension_value
    return out


@router.get("/trends/breakdown")
def trends_breakdown(metric: str, days: int = 180, db: Session = Depends(get_db),
                     user=Depends(require_auth)) -> Dict[str, Any]:
    """Every dimension slice of a dimensional metric as parallel series — e.g.
    open vulnerabilities by severity, or completion by framework, over time."""
    m = metric_catalog.get(metric)
    if m is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown metric '{metric}'.")
    if not _user_can(user, db, m.permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot view this metric.")
    if not m.dimension:
        return {"metric": metric, "dimension": None, "label": m.label, "unit": m.unit, "series": []}
    days = max(7, min(days, 730))
    tenant_id = _tenant_id(user, db)
    metric_snapshots.ensure_table(db)
    cutoff = date.today() - timedelta(days=days)
    values = [r[0] for r in (
        db.query(MetricSnapshot.dimension_value)
        .filter(MetricSnapshot.tenant_id == tenant_id, MetricSnapshot.metric == metric,
                MetricSnapshot.dimension == m.dimension, MetricSnapshot.as_of_date >= cutoff)
        .distinct().all()) if r[0] is not None]
    series = [{"key": dv, "points": metric_snapshots.read_trend(db, [tenant_id], metric, days, m.dimension, dv)}
              for dv in sorted(values)]
    return {"metric": metric, "dimension": m.dimension, "label": m.label, "unit": m.unit, "series": series}


class TargetIn(BaseModel):
    metric: str
    dimension: str = "overall"
    dimension_value: str = "all"
    target: Optional[float] = None
    warn: Optional[float] = None
    critical: Optional[float] = None


@router.put("/trends/targets")
def set_target(body: TargetIn, db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Set (or clear) the target/thresholds for one metric scope. Anyone who can
    view the metric can tune its target."""
    m = metric_catalog.get(body.metric)
    if m is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown metric '{body.metric}'.")
    if not _user_can(user, db, m.permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot set this metric's target.")
    tenant_id = _tenant_id(user, db)
    _ensure_target_table(db)
    row = (db.query(MetricTarget)
           .filter(MetricTarget.tenant_id == tenant_id, MetricTarget.metric == body.metric,
                   MetricTarget.dimension == body.dimension,
                   MetricTarget.dimension_value == body.dimension_value).first())
    if row is None:
        row = MetricTarget(tenant_id=tenant_id, metric=body.metric,
                           dimension=body.dimension, dimension_value=body.dimension_value)
        db.add(row)
    row.target = body.target
    row.warn = body.warn
    row.critical = body.critical
    row.updated_by = getattr(user, "id", None)
    db.commit()
    return {"ok": True, "metric": body.metric, "target": row.target, "warn": row.warn, "critical": row.critical}


@router.delete("/trends/targets")
def reset_target(metric: str, dimension: str = "overall", dimension_value: str = "all",
                 db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Remove a tenant override so the metric falls back to its catalog default."""
    m = metric_catalog.get(metric)
    if m is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown metric '{metric}'.")
    if not _user_can(user, db, m.permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot reset this metric's target.")
    tenant_id = _tenant_id(user, db)
    _ensure_target_table(db)
    row = (db.query(MetricTarget)
           .filter(MetricTarget.tenant_id == tenant_id, MetricTarget.metric == metric,
                   MetricTarget.dimension == dimension,
                   MetricTarget.dimension_value == dimension_value).first())
    if row is not None:
        db.delete(row)
        db.commit()
    return {"ok": True, "metric": metric, "target": m.target, "warn": m.warn, "critical": m.critical}


@router.post("/trends/snapshot")
def capture_snapshot(db: Session = Depends(get_db), user=Depends(require_auth)) -> Dict[str, Any]:
    """Capture today's cross-module snapshot on demand (idempotent per day) so a
    user doesn't have to wait for the nightly sweep to see a fresh point."""
    tenant_id = _tenant_id(user, db)
    written = metric_snapshots.write_daily(db, tenant_id)
    return {"written": written, "as_of": date.today().isoformat()}
