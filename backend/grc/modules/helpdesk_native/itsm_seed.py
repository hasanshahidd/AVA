"""ITSM seeder (spec §3) — idempotent, safe to re-run.

Makes the ITIL-lite surface usable on an existing tenant DB: ALTER-adds the §1
HDTicket extension columns (create_all can't add columns to an existing table),
ensures the priorities / statuses / per-process ticket types the dropdowns need,
creates the four per-process SLAs via the existing `sla.create_sla` validator,
and backfills `process` on existing tickets from their ticket type.

All DB work is gated behind `seed_itsm` / the endpoint; the `__main__` self-check
is pure (matrix + SLA target table) and needs no DB.
"""
from __future__ import annotations

import logging
import os
import re

from fastapi import APIRouter, Depends
from sqlalchemy import func, inspect, or_, text
from sqlalchemy.orm import Session

from ...models import (
    Base,
    GRCUser,
    HDAgent,
    HDAnnouncement,  # r15
    HDAnnouncementDismissal,  # r15
    HDVAConversation,  # r18
    HDOLALeg,  # r18
    HDOLATarget,  # r18
    HDArticleVersion,  # r18
    HDApproval,
    HDApprovalVote,
    HDBusinessService,
    HDCABConfig,
    HDChangeRiskMatrix,
    HDChangeType,
    HDCIAttribute,
    HDCIRelationship,
    HDCIRelationshipType,
    HDCIType,
    HDConfigurationItem,
    HDDepartment,
    HDImportBatch,
    HDIncidentCategory,
    HDProblemCategory,
    HDChangeCategory,
    HDKPI,
    HDPriorityMatrix,
    HDProcessField,
    HDRaci,
    HDRequestItem,
    HDRoleMap,
    HDServiceCategory,
    HDServiceDependency,
    HDServiceLevelAgreement,
    HDSLATarget,
    HDStateTransition,
    HDSupportGroupMap,
    HDTechnicalService,
    HDTicket,
    HDTicketCI,
    HDTicketFeedbackOption,
    HDTicketKBLink,
    HDTicketPriority,
    HDTicketStatus,
    HDTicketTemplate,
    HDTicketType,
    Role,
    RolePermission,
    UserRole,
    get_db,
)
from . import agent_status, custom_fields, sla, sla_unify
from .common import require_edit, tenant_id

logger = logging.getLogger(__name__)

# ─── seed data (spec §3) ─────────────────────────────────────────────────────
# §3.1 — one ALTER per §1 column (Postgres ADD COLUMN IF NOT EXISTS → idempotent).
_ALTER_COLUMNS = [
    ("process", "VARCHAR(20) NOT NULL DEFAULT 'incident'"),
    ("impact", "VARCHAR(10)"),
    ("urgency", "VARCHAR(10)"),
    ("change_type", "VARCHAR(20)"),
    ("change_risk", "VARCHAR(10)"),
    ("planned_start", "TIMESTAMP"),
    ("planned_end", "TIMESTAMP"),
    ("implementation_plan", "TEXT"),
    ("backout_plan", "TEXT"),
    ("test_plan", "TEXT"),  # r14 G1
    ("approval_state", "VARCHAR(20)"),
    ("approved_by", "VARCHAR(255)"),
    ("approved_at", "TIMESTAMP"),
    ("escalation_reason", "TEXT"),
    ("pir", "TEXT"),  # B25 change post-implementation review (JSON object)
    ("root_cause", "TEXT"),
    ("workaround", "TEXT"),
    ("known_error", "BOOLEAN DEFAULT false"),
    ("problem_resolution", "TEXT"),
    ("symptom", "TEXT"),
    ("linked_incident_ids", "TEXT"),
    # Batch 4 linkage A — a change's originating incident/problem (soft self-link).
    ("origin_ticket_id", "INTEGER"),
    ("origin_process", "VARCHAR(20)"),
    ("request_category", "VARCHAR(100)"),
    ("request_subcategory", "VARCHAR(100)"),
    ("resolution_code", "VARCHAR(60)"),  # P2 Resolve dialog
    ("is_major", "BOOLEAN DEFAULT false"),  # wave-b major incident
    ("major_declared_by", "VARCHAR(255)"),  # wave-b
    ("major_declared_at", "TIMESTAMP"),  # wave-b
    ("major_comms_owner", "VARCHAR(255)"),  # wave-b
    ("major_bridge_url", "VARCHAR(500)"),  # wave-b
    ("major_parent_id", "INTEGER"),  # wave-b child -> its major incident
    ("location_id", "INTEGER"),  # wave-e site/building/floor
    ("custom_fields", "TEXT"),  # wave-e typed custom-field values (JSON object)
    ("cancelled_on", "TIMESTAMP"),  # r10-a ended Cancelled/Rejected: no resolution_date
    ("known_issue_published_at", "TIMESTAMP"),  # r18 known error on the portal
    ("known_issue_published_by", "VARCHAR(255)"),  # r18
]

# §A1 — same mechanism for grc_hd_ticket_template (create_all can't add the new
# request-library columns to an existing table). Plain columns; the department_id
# FK constraint is omitted (SQLAlchemy's relationship works off the column, and
# the live grc_hd_ticket ALTERs add no FK either). ponytail: add the FK in a real
# migration only if referential enforcement is ever needed here.
_TEMPLATE_ALTER_COLUMNS = [
    ("department_id", "INTEGER"),
    ("process", "VARCHAR(20) DEFAULT 'incident'"),
    ("default_subject", "VARCHAR(255)"),
    ("default_description", "TEXT"),
    ("default_category", "VARCHAR(100)"),
    ("default_subcategory", "VARCHAR(100)"),
    ("default_impact", "VARCHAR(10)"),
    ("default_urgency", "VARCHAR(10)"),
    ("icon", "VARCHAR(40)"),
    ("enabled", "BOOLEAN DEFAULT true"),
    ("default_team_id", "INTEGER"),  # gaps: template pre-fills the Team picker
]

# ITSM foundation linking columns (workbook ingest, models/_62). Same mechanism.
# These REFERENCE the _62 tables, so `ensure_itsm_tables` must run first (it does,
# in `_add_columns`). The index names mirror what `index=True` would create.
_TICKET_ITSM_ALTER_COLUMNS = [
    ("business_service_id", "INTEGER REFERENCES grc_hd_business_service(id)"),
    ("ci_id", "INTEGER REFERENCES grc_hd_ci(id)"),
    ("request_item_id", "INTEGER REFERENCES grc_hd_request_item(id)"),
    ("incident_category_id", "INTEGER REFERENCES grc_hd_incident_category(id)"),
    ("problem_category_id", "INTEGER REFERENCES grc_hd_problem_category(id)"),
    ("change_category_id", "INTEGER REFERENCES grc_hd_change_category(id)"),
    ("support_group_code", "VARCHAR(40)"),
    ("intake_channel", "VARCHAR(30)"),  # r13 (prod #18): where the ticket was raised
]
# Catalogue request item — optional CI-type (asset kind) association. References
# grc_hd_ci_type, which ensure_itsm_tables creates first (both in _ITSM_MODELS).
_REQUEST_ITEM_ALTER_COLUMNS = [
    ("ci_type_id", "INTEGER REFERENCES grc_hd_ci_type(id)"),
    ("task_template", "JSON"),  # r14: fulfilment task names
]
_PRIORITY_ALTER_COLUMNS = [
    ("code", "VARCHAR(10)"),
    ("rank", "INTEGER"),
]
_STATUS_ALTER_COLUMNS = [
    ("process", "VARCHAR(20)"),
    ("is_initial", "BOOLEAN DEFAULT false"),
    ("is_terminal", "BOOLEAN DEFAULT false"),
    ("sort_order", "INTEGER"),
]

# Phase 2 continuation — additive `code` columns so the workbook's own
# DEPT-*/KBC-*/KB-* codes can upsert idempotently onto the existing Frappe-
# converted engine tables (same ALTER-add mechanism, not a model change).
_DEPARTMENT_ALTER_COLUMNS = [("code", "VARCHAR(40)")]
_SETTINGS_ALTER_COLUMNS = [
    ("sla_warn1_pct", "INTEGER DEFAULT 75"),  # wave-a
    ("sla_warn2_pct", "INTEGER DEFAULT 90"),  # wave-a
    ("assignment_strategy", "VARCHAR(20) DEFAULT 'round_robin'"),  # wave-a
    ("csat_followup_threshold", "INTEGER DEFAULT 2"),  # night-a
    ("time_zone", "VARCHAR(64)"),  # r3-reports
    ("va_enabled", "BOOLEAN DEFAULT true"),  # r18 virtual agent
    ("va_retention_days", "INTEGER DEFAULT 90"),  # r18
    ("widget_origins", "TEXT"),  # r18 website widget
    ("teams_bot_enabled", "BOOLEAN DEFAULT false"),  # r18 Teams bot
    ("teams_app_id", "VARCHAR(64)"),  # r18
]
_ARTICLE_CATEGORY_ALTER_COLUMNS = [("code", "VARCHAR(40)"),
                                   ("controlled", "BOOLEAN DEFAULT false")]  # r18 KB governance
_ARTICLE_ALTER_COLUMNS = [("code", "VARCHAR(40)"),
                          ("visibility", "VARCHAR(10) DEFAULT 'public'"),  # rd-rca-kb: agents-only KB articles
                          ("controlled", "BOOLEAN DEFAULT false"),  # r18 KB governance (kb_governance)
                          ("owner", "VARCHAR(255)"), ("reviewer", "VARCHAR(255)"), ("review_due", "DATE"),  # r18
                          ("review_state", "VARCHAR(20)"), ("review_comment", "TEXT"),  # r18
                          ("reviewed_by", "VARCHAR(255)"), ("reviewed_at", "TIMESTAMP")]  # r18
_APPROVAL_ALTER_COLUMNS = [("stages", "JSON"), ("current_stage", "INTEGER")]  # wave-b approval chains
_APPROVAL_VOTE_ALTER_COLUMNS = [("stage", "INTEGER")]  # wave-b
_ESCALATION_RULE_ALTER_COLUMNS = [("cluster_window_minutes", "INTEGER"), ("cluster_action", "VARCHAR(10)")]  # night-e
_R3_ASSIGN_ALTERS = [("grc_team_members", [("weight", "INTEGER DEFAULT 1")]),  # r3-assign weighted assignment
                     ("grc_hd_customer", [("is_vip", "BOOLEAN NOT NULL DEFAULT FALSE")]),  # r3-assign VIP
                     ("grc_hd_contact", [("is_vip", "BOOLEAN NOT NULL DEFAULT FALSE")]),  # r3-assign VIP
                     ("grc_itsm_api_keys", [("default_department_id", "INTEGER"), ("default_team_id", "INTEGER"),  # r5-ops key routing
                                            ("acting_as", "VARCHAR(255)"), ("ip_allow", "JSON"),  # r18-api REST keys
                                            ("expires_at", "TIMESTAMP"), ("last_used_ip", "VARCHAR(64)")]),
                     ("grc_hd_rca_settings", [("ai_key", "TEXT")]),  # r16 AI provider key (encrypted)
                     ("grc_hd_script_report", [("spec", "TEXT"), ("visibility", "VARCHAR(10)"),
                                               ("shared_role_id", "INTEGER")])]  # r18 no-code report builder
# Microsoft 365 / Graph mailbox on the existing email-account table.
_EMAIL_ACCOUNT_ALTER_COLUMNS = [
    ("account_type", "VARCHAR(20) NOT NULL DEFAULT 'smtp_imap'"),  # wave-d
    ("graph_tenant_id", "VARCHAR(64)"),  # wave-d
    ("graph_client_id", "VARCHAR(64)"),  # wave-d
    ("graph_client_secret", "TEXT"),  # wave-d
]
# Contracts (grc/modules/contracts/models.py): parent/child, contacts, owners, alert windows.
_CONTRACT_ALTER_COLUMNS = [
    ("parent_id", "INTEGER REFERENCES grc_contracts(id) ON DELETE SET NULL"),  # rfp-b
    ("relation", "VARCHAR(20)"),  # rfp-b
    ("primary_contact", "JSON"),  # rfp-b
    ("secondary_contact", "JSON"),  # rfp-b
    ("accountable_type", "VARCHAR(20)"),  # rfp-b
    ("accountable_id", "INTEGER"),  # rfp-b
    ("responsible_type", "VARCHAR(20)"),  # rfp-b
    ("responsible_id", "INTEGER"),  # rfp-b
    ("alert_days", "VARCHAR(40)"),  # rfp-b
    ("alerts_sent", "JSON"),  # rfp-b
    ("hours_total", "DOUBLE PRECISION"),  # night-f
    ("hours_period", "VARCHAR(10)"),  # night-f
    ("hours_rollover", "BOOLEAN NOT NULL DEFAULT FALSE"),  # night-f
    ("hours_alerts_sent", "JSON"),  # night-f
    ("po_number", "VARCHAR(120)"),  # r3-reports
    ("po_date", "TIMESTAMP"),  # r3-reports
    ("uc_response_minutes", "INTEGER"),  # r18: underpinning-contract targets
    ("uc_resolve_minutes", "INTEGER"),  # r18
    ("uc_calendar_sla_id", "INTEGER"),  # r18: whose working hours the UC clock runs on
]
# Directory sync (itsm_integrations/directory_sync.py): Entra source + schedule, department/manager.
_DIRECTORY_SYNC_ALTER_COLUMNS = [
    ("source", "VARCHAR(10) DEFAULT 'ldap'"),  # mail-ldap
    ("entra_connection_id", "INTEGER"),  # mail-ldap
    ("schedule", "VARCHAR(10) DEFAULT 'off'"),  # mail-ldap
    ("last_status", "VARCHAR(20)"),  # mail-ldap
    ("last_error", "TEXT"),  # mail-ldap
    ("last_trigger", "VARCHAR(20)"),  # mail-ldap
    ("bind_secret_enc", "TEXT"),  # r5-directory
]
_DIRECTORY_PERSON_ALTER_COLUMNS = [("department", "VARCHAR(255)"), ("manager_email", "VARCHAR(255)")]  # mail-ldap
_CI_ALTER_COLUMNS = [("location_id", "INTEGER")]  # ui-polish: CMDB CI site › building › floor
# r18: per-catalogue-item request forms reuse grc_hd_custom_field; a mail rule can name the item.
_CUSTOM_FIELD_ALTER_COLUMNS = [("request_item_id", "INTEGER"), ("help_text", "VARCHAR(500)"), ("show_if", "JSON"),
                               ("category_key", "VARCHAR(255)")]  # F16: incident fields scoped to a category
_MAIL_RULE_ALTER_COLUMNS = [("set_request_item_id", "INTEGER")]
# The contract hours bank a billable worklog draws from (contracts/hours.py).
_WORKLOG_ALTER_COLUMNS = [
    ("contract_id", "INTEGER REFERENCES grc_contracts(id) ON DELETE SET NULL"),  # night-f
]

# Every table declared in models/_62_helpdesk_itsm_models.py. create_all (with
# checkfirst) sorts them by FK dependency, so list order is irrelevant.
_ITSM_MODELS = (
    HDImportBatch, HDServiceCategory, HDBusinessService, HDTechnicalService,
    HDServiceDependency, HDRequestItem, HDCIType, HDCIAttribute,
    HDConfigurationItem, HDCIRelationshipType, HDCIRelationship,
    HDPriorityMatrix, HDStateTransition, HDChangeType, HDChangeRiskMatrix,
    HDApproval, HDApprovalVote, HDSupportGroupMap, HDRoleMap,
    HDIncidentCategory, HDProblemCategory, HDChangeCategory,
    HDSLATarget, HDProcessField, HDRaci, HDCABConfig, HDKPI,
    HDTicketCI,  # Batch 4 linkage B — impacted-CI bridge
    HDTicketKBLink,  # Batch 4 linkage C — ticket<->KB article bridge
    HDAnnouncement, HDAnnouncementDismissal,  # r15: portal announcements
    HDVAConversation,  # r18: virtual agent conversations
    HDOLATarget, HDOLALeg,  # r18: OLA targets + OLA / underpinning-contract legs
    HDArticleVersion,  # r18: KB version history
)

# §A2 (v2) — the departments the request library is organized by, each mapped to
# its STANDARD department (full name + code). The request-library keys use short
# names ("IT", "Finance", …) but the standard seeded departments use full names
# ("Information Technology", "Finance & Accounting", …); mapping here keeps both
# resolving to the SAME department instead of creating uncoded duplicates.
_DEPT_STD = {
    "IT": ("Information Technology", "IT"),
    "Sales": ("Sales", "SAL"),
    "Finance": ("Finance & Accounting", "FIN"),
    "HR": ("Human Resources", "HR"),
    "Facilities": ("Facilities", "FAC"),
    "Operations": ("Operations", "OPS"),
    "Legal": ("Legal & Compliance", "LEG"),
    "Marketing": ("Marketing", "MKT"),
    "Security": ("Security", "SEC"),
}
_DEPARTMENTS = list(_DEPT_STD)

# §A2 (v2) — the predefined request/problem library, by department. Each entry:
# (title, process, category, subcategory, impact, urgency, icon, description).
# title == template_name == default_subject; description == default_description.
# category/subcategory are drawn from SERVICE_CATALOG (below). impact/urgency
# feed the priority matrix (outage=high/high, routine=low/low).
_REQUEST_TEMPLATES = {
    "IT": [
        ("Computer running slow", "incident", "Hardware", "Desktop", "medium", "medium", "gauge",
         "My computer has become slow or unresponsive."),
        ("Laptop won't power on", "incident", "Hardware", "Laptop", "high", "high", "laptop",
         "My laptop will not turn on."),
        ("Request a new laptop", "service_request", "Hardware", "Laptop", "low", "low", "laptop",
         "I'd like to request a new laptop."),
        ("Monitor not displaying", "incident", "Hardware", "Monitor", "medium", "medium", "monitor",
         "My external monitor shows no display."),
        ("Install a software application", "service_request", "Software", "Installation", "low", "low", "download",
         "Please install an application on my machine."),
        ("Software license request", "service_request", "Software", "Licensing", "low", "medium", "badge-check",
         "I need a license for a software product."),
        ("Application crashes on launch", "incident", "Software", "Application Error", "medium", "high", "alert-triangle",
         "An application crashes every time I open it."),
        ("VPN won't connect", "incident", "Network", "VPN", "high", "high", "shield",
         "I can't connect to the corporate VPN."),
        ("Wi-Fi keeps dropping", "incident", "Network", "Wi-Fi", "medium", "medium", "wifi",
         "My Wi-Fi connection keeps disconnecting."),
        ("Password reset request", "service_request", "Access & Accounts", "Password Reset", "medium", "high", "key-round",
         "I need my password reset."),
        ("Account locked out", "incident", "Access & Accounts", "Account Lockout", "medium", "high", "lock",
         "My account is locked and I can't sign in."),
        ("Request system access", "service_request", "Access & Accounts", "Access Request", "low", "medium", "user-plus",
         "I need access to a system or application."),
        ("Set up multi-factor authentication", "service_request", "Access & Accounts", "MFA", "low", "low", "smartphone",
         "I need help setting up MFA on my account."),
        ("Email not sending or receiving", "incident", "Email & Collaboration", "Email Delivery", "high", "high", "mail",
         "I'm unable to send or receive email."),
        ("Shared mailbox access", "service_request", "Email & Collaboration", "Mailbox", "low", "low", "mail",
         "I need access to a shared mailbox."),
        ("Printer not printing", "incident", "Printing", "Print Queue", "medium", "medium", "printer",
         "The printer isn't printing my documents."),
        ("Recurring network outages (RCA)", "problem", "Network", "Connectivity", "high", "high", "bug",
         "Investigate the recurring network outages affecting multiple users."),
    ],
    "Sales": [
        ("CRM is down", "incident", "Sales/CRM", "CRM Issue", "high", "high", "trending-down",
         "The CRM is completely down."),
        ("CRM running slowly", "incident", "Sales/CRM", "CRM Issue", "medium", "medium", "gauge",
         "The CRM is slow and unresponsive."),
        ("Can't log in to CRM", "incident", "Sales/CRM", "CRM Access", "high", "high", "lock",
         "I'm unable to log in to the CRM."),
        ("New rep CRM access", "service_request", "Sales/CRM", "CRM Access", "low", "medium", "user-plus",
         "A new sales rep needs CRM access."),
        ("CRM report not loading", "incident", "Sales/CRM", "Reporting", "medium", "medium", "bar-chart",
         "A CRM report fails to load."),
        ("Build a sales dashboard", "service_request", "Sales/CRM", "Reporting", "low", "low", "bar-chart",
         "I'd like a new sales performance dashboard."),
        ("Import leads into CRM", "service_request", "Sales/CRM", "Data Import", "low", "low", "upload",
         "Please import a list of leads into the CRM."),
        ("Quote/contract template change", "service_request", "Sales/CRM", "Quotes/Contracts", "low", "medium", "file-text",
         "I need a change to a quote or contract template."),
        ("Lead routing broken", "incident", "Sales/CRM", "Lead/Opportunity", "high", "medium", "alert-triangle",
         "Leads are not being routed to the right reps."),
        ("Duplicate records in CRM (RCA)", "problem", "Sales/CRM", "Data Import", "medium", "low", "bug",
         "Investigate the duplicate records appearing in the CRM."),
        ("Sales laptop issue", "incident", "Hardware", "Laptop", "medium", "medium", "laptop",
         "I'm having a problem with my sales laptop."),
    ],
    "Finance": [
        ("Submit expense reimbursement", "service_request", "Finance", "Expense", "low", "low", "receipt",
         "I'd like to submit an expense for reimbursement."),
        ("Expense report rejected", "incident", "Finance", "Expense", "low", "medium", "file-text",
         "My expense report was rejected and I need help."),
        ("Purchase order request", "service_request", "Finance", "Procurement", "low", "medium", "shopping-cart",
         "I need to raise a purchase order."),
        ("New vendor setup", "service_request", "Finance", "Vendor", "low", "low", "briefcase",
         "Please set up a new vendor in the system."),
        ("Invoice discrepancy", "incident", "Finance", "Invoicing", "medium", "medium", "file-text",
         "There's a discrepancy on an invoice."),
        ("Payment not processed", "incident", "Finance", "Payment", "high", "high", "banknote",
         "A payment failed to process."),
        ("Accounting software error", "incident", "Software", "Application Error", "medium", "high", "calculator",
         "The accounting software is showing an error."),
        ("Budget access request", "service_request", "Finance", "Budget", "low", "low", "bar-chart",
         "I need access to the budget reports."),
        ("Corporate card request", "service_request", "Finance", "Procurement", "low", "low", "credit-card",
         "I'd like to request a corporate card."),
        ("Month-end close support", "service_request", "Finance", "Invoicing", "medium", "medium", "calendar-clock",
         "I need support with the month-end close."),
        ("Recurring payment failures (RCA)", "problem", "Finance", "Payment", "high", "medium", "bug",
         "Investigate the recurring payment processing failures."),
        ("Tax document request", "service_request", "Finance", "Invoicing", "low", "low", "file-text",
         "I need copies of tax documents."),
    ],
    "HR": [
        ("New employee onboarding", "service_request", "HR", "Onboarding", "medium", "medium", "user-plus",
         "Please onboard a new employee."),
        ("Employee offboarding", "service_request", "HR", "Offboarding", "medium", "high", "user-minus",
         "Please offboard a departing employee."),
        ("Payroll discrepancy", "incident", "HR", "Payroll", "high", "high", "banknote",
         "There's a discrepancy in my paycheck."),
        ("Update personal information", "service_request", "HR", "Personal Info", "low", "low", "user-cog",
         "I'd like to update my personal information."),
        ("Benefits enrollment help", "service_request", "HR", "Benefits", "low", "low", "heart-pulse",
         "I need help enrolling in benefits."),
        ("Leave / time-off request", "service_request", "HR", "Leave/Time-off", "low", "low", "calendar",
         "I'd like to request time off."),
        ("Leave balance incorrect", "incident", "HR", "Leave/Time-off", "low", "medium", "calendar",
         "My leave balance is showing incorrectly."),
        ("Training enrollment request", "service_request", "HR", "Training", "low", "low", "book-open",
         "I'd like to enroll in a training course."),
        ("Employment verification letter", "service_request", "HR", "Personal Info", "low", "low", "file-text",
         "I need an employment verification letter."),
        ("HR policy question", "service_request", "HR", "Policy", "low", "low", "book-open",
         "I have a question about an HR policy."),
        ("Report a workplace concern", "incident", "HR", "Policy", "medium", "high", "alert-triangle",
         "I'd like to report a workplace concern."),
        ("Payroll system outage (RCA)", "problem", "HR", "Payroll", "high", "high", "bug",
         "Investigate the recurring payroll system outages."),
    ],
    "Facilities": [
        ("Office too hot or cold", "incident", "Facilities", "HVAC", "medium", "medium", "thermometer",
         "The office temperature is uncomfortable."),
        ("Broken office equipment", "incident", "Facilities", "Maintenance", "medium", "medium", "wrench",
         "A piece of office equipment is broken."),
        ("Desk or office move", "service_request", "Facilities", "Office Space", "low", "low", "move",
         "I need to request a desk or office move."),
        ("Meeting room booking issue", "incident", "Facilities", "Office Space", "low", "medium", "calendar-clock",
         "There's a problem with a meeting room booking."),
        ("Access badge request", "service_request", "Facilities", "Access Badge", "low", "medium", "badge",
         "I need a new access badge."),
        ("Badge not working", "incident", "Facilities", "Access Badge", "medium", "high", "badge",
         "My access badge isn't working at the door."),
        ("Parking spot request", "service_request", "Facilities", "Parking", "low", "low", "car",
         "I'd like to request a parking spot."),
        ("Lighting not working", "incident", "Facilities", "Lighting", "low", "low", "lightbulb",
         "The lighting in my area isn't working."),
        ("Request office furniture", "service_request", "Facilities", "Furniture", "low", "low", "armchair",
         "I'd like to request office furniture."),
        ("Cleaning request", "service_request", "Facilities", "Cleaning", "low", "low", "sparkles",
         "I'd like to request cleaning for an area."),
        ("Water leak or spill", "incident", "Facilities", "Maintenance", "high", "high", "alert-triangle",
         "There's a water leak or spill that needs attention."),
        ("Plan an office relocation", "change", "Facilities", "Office Space", "medium", "low", "move",
         "Plan and coordinate an office relocation."),
    ],
    "Operations": [
        ("Process not working", "incident", "Operations", "Process", "medium", "medium", "settings",
         "A business process isn't working as expected."),
        ("Request a process change", "change", "Operations", "Process", "medium", "low", "refresh-cw",
         "I'd like to request a change to a process."),
        ("Inventory discrepancy", "incident", "Operations", "Inventory", "medium", "medium", "package",
         "There's a discrepancy in inventory counts."),
        ("Shipment delayed", "incident", "Operations", "Logistics", "high", "high", "truck",
         "A shipment is delayed."),
        ("Schedule change request", "service_request", "Operations", "Scheduling", "low", "low", "calendar",
         "I need a change to a schedule."),
        ("Quality issue report", "incident", "Operations", "Quality", "medium", "high", "alert-triangle",
         "I'd like to report a quality issue."),
        ("Vendor onboarding", "service_request", "Operations", "Vendor Management", "low", "low", "briefcase",
         "Please onboard a new operations vendor."),
        ("Equipment maintenance request", "service_request", "Operations", "Process", "low", "medium", "wrench",
         "I need maintenance scheduled for equipment."),
        ("Logistics system access", "service_request", "Operations", "Logistics", "low", "low", "user-plus",
         "I need access to the logistics system."),
        ("Recurring fulfillment errors (RCA)", "problem", "Operations", "Logistics", "high", "medium", "bug",
         "Investigate the recurring order fulfillment errors."),
        ("Restock inventory request", "service_request", "Operations", "Inventory", "low", "low", "package",
         "Please restock inventory for an item."),
    ],
    "Legal": [
        ("Contract review request", "service_request", "Legal", "Contract Review", "medium", "medium", "file-signature",
         "Please review a contract."),
        ("NDA request", "service_request", "Legal", "NDA", "low", "medium", "file-signature",
         "I need an NDA prepared."),
        ("Compliance question", "service_request", "Legal", "Compliance", "low", "low", "scale",
         "I have a compliance question."),
        ("Policy review request", "service_request", "Legal", "Policy", "low", "low", "book-open",
         "Please review a policy."),
        ("Intellectual property question", "service_request", "Legal", "Intellectual Property", "low", "low", "scale",
         "I have a question about intellectual property."),
        ("Legal dispute escalation", "incident", "Legal", "Dispute", "high", "high", "alert-triangle",
         "I need to escalate a legal dispute."),
        ("Data privacy request", "service_request", "Legal", "Compliance", "medium", "medium", "shield",
         "I have a data privacy / GDPR request."),
        ("Vendor contract renewal", "service_request", "Legal", "Contract Review", "low", "medium", "file-signature",
         "I need a vendor contract renewed."),
        ("Trademark filing request", "service_request", "Legal", "Intellectual Property", "low", "low", "scale",
         "Please file a trademark."),
        ("Litigation hold notice", "change", "Legal", "Dispute", "high", "high", "file-text",
         "Place a litigation hold on records."),
        ("Regulatory filing support", "service_request", "Legal", "Compliance", "medium", "medium", "file-text",
         "I need support with a regulatory filing."),
    ],
    "Marketing": [
        ("Marketing asset request", "service_request", "Marketing", "Asset Request", "low", "low", "image",
         "I'd like to request a marketing asset."),
        ("Campaign setup request", "service_request", "Marketing", "Campaign", "low", "medium", "megaphone",
         "Please set up a marketing campaign."),
        ("Website page update", "service_request", "Marketing", "Website", "low", "medium", "globe",
         "I need a website page updated."),
        ("Website is down", "incident", "Marketing", "Website", "high", "high", "trending-down",
         "The marketing website is down."),
        ("Social media post request", "service_request", "Marketing", "Social Media", "low", "low", "share-2",
         "Please publish a social media post."),
        ("Branding guidelines request", "service_request", "Marketing", "Branding", "low", "low", "palette",
         "I need the branding guidelines."),
        ("Event support request", "service_request", "Marketing", "Event", "low", "medium", "calendar",
         "I need support for an upcoming event."),
        ("Marketing analytics report", "service_request", "Marketing", "Analytics", "low", "low", "bar-chart",
         "I'd like a marketing analytics report."),
        ("Email campaign not sending", "incident", "Marketing", "Campaign", "high", "high", "mail",
         "An email campaign failed to send."),
        ("Landing page build", "service_request", "Marketing", "Website", "low", "low", "globe",
         "Please build a new landing page."),
        ("Logo / design request", "service_request", "Marketing", "Asset Request", "low", "low", "image",
         "I need a logo or design created."),
    ],
    "Security": [
        ("Report a phishing email", "incident", "Security", "Phishing", "high", "high", "alert-triangle",
         "I received a suspicious phishing email."),
        ("Suspected malware infection", "incident", "Security", "Malware", "high", "high", "bug",
         "I think my device is infected with malware."),
        ("Suspicious account activity", "incident", "Security", "Suspicious Activity", "high", "high", "shield",
         "I noticed suspicious activity on my account."),
        ("Report lost or stolen device", "incident", "Security", "Suspicious Activity", "high", "high", "smartphone",
         "My device was lost or stolen."),
        ("Security access review", "service_request", "Security", "Policy Exception", "low", "low", "shield",
         "Please review my security access."),
        ("Request a security exception", "change", "Security", "Policy Exception", "medium", "medium", "shield",
         "I need a security policy exception."),
        ("Firewall rule change", "change", "Network", "Firewall", "medium", "medium", "shield",
         "Please make a firewall rule change."),
        ("SSL certificate renewal", "change", "Security", "Certificate", "high", "medium", "lock",
         "An SSL certificate needs renewal."),
        ("Vulnerability remediation", "problem", "Security", "Vulnerability", "high", "high", "bug",
         "Investigate and remediate a reported vulnerability."),
        ("Data breach investigation", "incident", "Security", "Data Breach", "high", "high", "alert-triangle",
         "Investigate a potential data breach."),
        ("Grant privileged access", "service_request", "Security", "Policy Exception", "medium", "medium", "key-round",
         "I need privileged/admin access granted."),
        ("Security awareness training", "service_request", "Security", "Policy Exception", "low", "low", "book-open",
         "Please enroll me in security awareness training."),
    ],
}

# §3.2 priorities — the workbook's P1 – Critical … P5 – Planning (sla_unify.CANON)
# — and §3.3 statuses (label, category).
_PRIORITIES = [c[1] for c in sla_unify.CANON]
_P = sla_unify.NAMES
_STATUSES = [("Open", "Open"), ("Replied", "Open"),
             ("Resolved", "Resolved"), ("Closed", "Resolved")]

# §3.4 one ticket type per process label (name, process) — default priority Medium.
_TICKET_TYPES = ["Incident", "Problem", "Change", "Service Request", "Question"]

# §3.5 (v2) service catalog — category → subcategories. Served by
# service_request.py via GET /helpdesk/service-catalog; a constant, no new table.
# Also the source of the templates' default_category/default_subcategory above.
SERVICE_CATALOG = {
    "Hardware": ["Laptop", "Desktop", "Monitor", "Peripherals",
                 "Docking Station", "Printer/Scanner", "Audio/Video"],
    "Software": ["Installation", "Licensing", "Updates/Patching",
                 "Application Error", "Configuration", "Access/Permissions"],
    "Network": ["Connectivity", "VPN", "Wi-Fi", "DNS/DHCP",
                "Firewall", "Bandwidth/Performance"],
    "Access & Accounts": ["Password Reset", "Account Lockout", "New Account",
                          "Access Request", "MFA", "Group Membership", "Deprovisioning"],
    "Email & Collaboration": ["Email Delivery", "Mailbox", "Distribution List",
                              "Calendar", "Chat/Teams", "File Sharing", "Video Conferencing"],
    "Security": ["Phishing", "Malware", "Data Breach", "Suspicious Activity",
                 "Policy Exception", "Certificate", "Vulnerability"],
    "Mobile Devices": ["Enrollment", "MDM", "App Install", "Lost/Stolen", "Data Wipe"],
    "Printing": ["Printer Setup", "Print Queue", "Toner/Supplies",
                 "Scan to Email", "Print Quality"],
    "Telephony": ["Desk Phone", "Softphone", "Voicemail", "Conference Line",
                  "Call Routing", "Mobile Plan"],
    "Facilities": ["Office Space", "HVAC", "Lighting", "Furniture",
                   "Access Badge", "Parking", "Cleaning", "Maintenance"],
    "HR": ["Onboarding", "Offboarding", "Payroll", "Benefits",
           "Leave/Time-off", "Personal Info", "Training", "Policy"],
    "Finance": ["Expense", "Procurement", "Invoicing", "Payment", "Budget", "Vendor"],
    "Sales/CRM": ["CRM Access", "CRM Issue", "Lead/Opportunity",
                  "Reporting", "Quotes/Contracts", "Data Import"],
    "Operations": ["Process", "Logistics", "Inventory", "Scheduling",
                   "Quality", "Vendor Management"],
    "Legal": ["Contract Review", "Compliance", "NDA", "Policy",
              "Intellectual Property", "Dispute"],
    "Marketing": ["Asset Request", "Campaign", "Website", "Social Media",
                  "Branding", "Event", "Analytics"],
    "Onboarding/Offboarding": ["New Hire Setup", "Equipment Provisioning",
                               "Access Grant", "Exit Checklist", "Equipment Return"],
}

# §3.6 per-process SLAs: (service_level, condition, {level: (response_s, resolution_s)}).
# Business-hours seconds; resolution ≥ response; Default priority per SLA = Medium.
# P5 – Planning starts equal to P4 – Low (what Planning tickets were already given).
_SLA_DEFS = [
    ("Incident SLA", "doc.process == 'incident'", {
        _P["P1"]: (3600, 14400), _P["P2"]: (7200, 28800),
        _P["P3"]: (14400, 86400), _P["P4"]: (28800, 172800), _P["P5"]: (28800, 172800)}),
    ("Service Request SLA", "doc.process == 'service_request'", {
        _P["P1"]: (14400, 28800), _P["P2"]: (14400, 57600),
        _P["P3"]: (28800, 144000), _P["P4"]: (28800, 288000), _P["P5"]: (28800, 288000)}),
    ("Change SLA", "doc.process == 'change'", {
        _P["P1"]: (14400, 86400), _P["P2"]: (28800, 259200),
        _P["P3"]: (28800, 432000), _P["P4"]: (28800, 864000), _P["P5"]: (28800, 864000)}),
    ("Problem SLA", "doc.process == 'problem'", {
        _P["P1"]: (28800, 259200), _P["P2"]: (28800, 432000),
        _P["P3"]: (28800, 864000), _P["P4"]: (28800, 1728000), _P["P5"]: (28800, 1728000)}),
]

_SERVICE_DAYS = [{"workday": d, "start_time": "09:00:00", "end_time": "17:00:00"}
                 for d in ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]]

# §3.6b ADDITIVE SLA-TARGET BACKFILL — baseline response/resolution clocks.
# The owner's ingested SLA sheet (grc_hd_sla_target) leaves response/resolution
# blank on several non-incident tiers (service_request 'Standard' has no
# resolution, every change tier has no resolution, change 'Emergency' has no
# response). A NULL resolution means the ITSM clock has no resolution_by at all,
# so those tickets showed no due date. This fills ONLY the NULL columns with a
# conservative per-process baseline so every process has a working resolution
# clock; the owner refines real tiers via the admin SLA-targets CRUD
# (governance_admin). Business-minutes. Idempotent: a column already set is never
# overwritten, so it never clobbers the workbook or an admin edit.
_ITSM_SLA_FALLBACK_MINUTES = {
    "incident":        (240, 1440),
    "service_request": (240, 2400),
    "change":          (960, 7200),
    "problem":         (480, 43200),
}
_ITSM_SLA_FALLBACK_DEFAULT = (240, 1440)

# §3 backfill: existing tickets → process from ticket_type.name; else incident.
_TYPE_TO_PROCESS = {"Change": "change", "Problem": "problem",
                    "Service Request": "service_request"}

# Preset HD roles (spec §Agent1.5). perm strings are the matrix contract. The
# Requester role is scoped to raise/track-own/KB (NO agent tickets:* perms, so
# it never reaches the agent console); the Agent role is the full console.
_HD_ROLES = {
    "Help Desk Requester": {
        "description": "Raise and track your own Help Desk requests, and browse the knowledge base.",
        "permissions": [
            "helpdesk:requests:create",
            "helpdesk:requests:view_own",
            "helpdesk:kb:view",
        ],
    },
    "Help Desk Agent": {
        "description": "Work the Help Desk agent queue: tickets, ITIL processes, KB authoring, settings.",
        "permissions": [
            "helpdesk:tickets:view",
            "helpdesk:tickets:edit",
            "helpdesk:tickets:assign",
            "helpdesk:processes:view",
            "helpdesk:processes:manage",
            "helpdesk:kb:view",
            "helpdesk:kb:author",
            "helpdesk:requests:create",
            "helpdesk:requests:view_own",
            "helpdesk:settings:view",
            "helpdesk:reports:view",  # r3-reports: Reports > Help Desk datasets
        ],
    },
    # night-d: the Help Desk administrator — the agent console plus Service Desk
    # Admin (settings:manage) and ticket create/delete. Granted from Agents → Access.
    "Help Desk Admin": {
        "description": "Run the Help Desk: the agent console plus Service Desk Admin settings, SLAs and access.",
        "permissions": [
            "helpdesk:tickets:view",
            "helpdesk:tickets:create",
            "helpdesk:tickets:edit",
            "helpdesk:tickets:delete",
            "helpdesk:tickets:assign",
            "helpdesk:processes:view",
            "helpdesk:processes:manage",
            "helpdesk:kb:view",
            "helpdesk:kb:author",
            "helpdesk:requests:create",
            "helpdesk:requests:view_own",
            "helpdesk:settings:view",
            "helpdesk:settings:manage",
            "helpdesk:reports:view",  # r3-reports
            "helpdesk:reports:script",  # r5-insight: Reports > Script reports (read-only SQL)
        ],
    },
}


# ─── steps ────────────────────────────────────────────────────────────────────
def _alter_add_columns(db: Session, table: str, cols: list) -> int:
    """ALTER-add each column; IF NOT EXISTS makes it a no-op when present, and
    per-column try/except keeps one failure from aborting the rest."""
    added = 0
    for name, ddl in cols:
        try:
            db.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {ddl}"))
            db.commit()
            added += 1
        except Exception:  # noqa: BLE001 — a pre-existing/variant column is non-fatal
            db.rollback()
            logger.warning("itsm_seed: ALTER for %s.%s skipped", table, name, exc_info=True)
    return added


def ensure_itsm_tables(db: Session) -> bool:
    """Create the grc_hd_* ITSM foundation tables (models/_62) on an EXISTING
    tenant DB. New tenant DBs get them from Base.metadata.create_all; this is the
    idempotent equivalent for DBs that pre-date the models (checkfirst => no-op
    when a table already exists). Non-fatal on failure, like the other ensures."""
    # Boot-path hardening: a prior boot step can leave the incoming session in an
    # aborted txn. The old code committed first, which then RAISED on the aborted
    # txn and was swallowed as a warning — so create_all never ran and all 27 ITSM
    # tables were silently missing, while the later ALTERs (separate, post-rollback)
    # still succeeded (columns present, tables absent). Rollback (always safe) to
    # clear the txn, then run DDL on a FRESH isolated connection.
    try:
        db.rollback()
    except Exception:  # noqa: BLE001
        pass
    try:
        bind = db.get_bind()
        engine = bind.engine if hasattr(bind, "engine") else bind
        with engine.begin() as conn:
            Base.metadata.create_all(
                bind=conn,
                tables=[m.__table__ for m in _ITSM_MODELS],
                checkfirst=True,
            )
        return True
    except Exception:  # noqa: BLE001 — non-fatal to boot, but a real problem: log loud
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.error(
            "itsm_seed: ITSM foundation table create FAILED — grc_hd_* ITSM tables "
            "(bridges/ci_type/business_service/change/problem) may be MISSING on this "
            "tenant DB; run ensure_itsm_tables standalone to repair", exc_info=True)
        return False


def _ensure_itsm_indexes(db: Session) -> None:
    """Indexes `index=True` would have made on the new HDTicket link columns."""
    for col in ("business_service_id", "ci_id", "incident_category_id",
                "problem_category_id", "change_category_id", "origin_ticket_id",
                "major_parent_id"):  # wave-b
        try:
            db.execute(text(
                f"CREATE INDEX IF NOT EXISTS ix_grc_hd_ticket_{col} "
                f"ON grc_hd_ticket ({col})"))
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.warning("itsm_seed: index on grc_hd_ticket.%s skipped", col, exc_info=True)


def _add_columns(db: Session) -> int:
    """§3.1 + §A1 — migrate the HDTicket extension columns AND the new
    HDTicketTemplate request-library columns onto existing tenant tables, then
    the ITSM linking columns (tables first: the ticket FKs reference them)."""
    ensure_itsm_tables(db)
    added = (_alter_add_columns(db, "grc_hd_ticket", _ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_ticket_template", _TEMPLATE_ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_ticket", _TICKET_ITSM_ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_request_item", _REQUEST_ITEM_ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_ticket_priority", _PRIORITY_ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_ticket_status", _STATUS_ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_department", _DEPARTMENT_ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_article_category", _ARTICLE_CATEGORY_ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_article", _ARTICLE_ALTER_COLUMNS)
             + _alter_add_columns(db, "grc_hd_settings", _SETTINGS_ALTER_COLUMNS)  # wave-a
             + _alter_add_columns(db, "grc_hd_approval", _APPROVAL_ALTER_COLUMNS)  # wave-b
             + _alter_add_columns(db, "grc_hd_approval_vote", _APPROVAL_VOTE_ALTER_COLUMNS)  # wave-b
             + _alter_add_columns(db, "grc_hd_escalation_rule", _ESCALATION_RULE_ALTER_COLUMNS)  # night-e
             + sum(_alter_add_columns(db, t, c) for t, c in _R3_ASSIGN_ALTERS)  # r3-assign
             + _alter_add_columns(db, "grc_hd_email_account", _EMAIL_ACCOUNT_ALTER_COLUMNS)  # wave-d
             + _alter_add_columns(db, "grc_hd_ticket_worklog", _WORKLOG_ALTER_COLUMNS)  # night-f
             + _alter_add_columns(db, "grc_itsm_directory_sync", _DIRECTORY_SYNC_ALTER_COLUMNS)  # mail-ldap
             + _alter_add_columns(db, "grc_itsm_directory_people", _DIRECTORY_PERSON_ALTER_COLUMNS)  # mail-ldap
             + _alter_add_columns(db, "grc_hd_ci", _CI_ALTER_COLUMNS)  # ui-polish
             + _alter_add_columns(db, "grc_hd_custom_field", _CUSTOM_FIELD_ALTER_COLUMNS)  # r18
             + _alter_add_columns(db, "grc_hd_mail_rule", _MAIL_RULE_ALTER_COLUMNS)  # r18
             + _alter_add_columns(db, "grc_contracts", _CONTRACT_ALTER_COLUMNS))  # rfp-b
    _ensure_itsm_indexes(db)
    ensure_attachment_table(db)  # boot path too: KB attachments need article_id on old tenants
    return added


def ensure_attachment_table(db: Session) -> bool:
    """Attachment persistence (bank-hardening) — create grc_hd_attachment on an
    EXISTING tenant DB (create_all only makes it for brand-new tenants). CREATE
    TABLE IF NOT EXISTS + CREATE INDEX IF NOT EXISTS → idempotent, safe to re-run.
    Mirrors the HDAttachment model in _60_helpdesk_native_models.py. Guarded so a
    pre-existing/variant table is non-fatal."""
    try:
        db.execute(text(
            """
            CREATE TABLE IF NOT EXISTS grc_hd_attachment (
                id SERIAL PRIMARY KEY,
                tenant_id INTEGER NOT NULL REFERENCES grc_tenants(id),
                ticket_id INTEGER NOT NULL REFERENCES grc_hd_ticket(id) ON DELETE CASCADE,
                reply_id INTEGER REFERENCES grc_hd_communication(id) ON DELETE SET NULL,
                filename VARCHAR(255) NOT NULL,
                content_type VARCHAR(140),
                size_bytes INTEGER,
                storage_key VARCHAR(64) NOT NULL,
                uploaded_by VARCHAR(255),
                created_at TIMESTAMP DEFAULT now()
            )
            """
        ))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_hd_attachment_tenant "
            "ON grc_hd_attachment (tenant_id)"))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_hd_attachment_ticket "
            "ON grc_hd_attachment (ticket_id)"))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_hd_attachment_reply "
            "ON grc_hd_attachment (reply_id)"))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_hd_attachment_tenant_ticket "
            "ON grc_hd_attachment (tenant_id, ticket_id)"))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_hd_attachment_storage_key "
            "ON grc_hd_attachment (storage_key)"))
        # KB-article attachments: a row is owned by a ticket OR an article.
        db.execute(text(
            "ALTER TABLE grc_hd_attachment ADD COLUMN IF NOT EXISTS article_id INTEGER "
            "REFERENCES grc_hd_article(id) ON DELETE CASCADE"))
        db.execute(text("ALTER TABLE grc_hd_attachment ALTER COLUMN ticket_id DROP NOT NULL"))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_grc_hd_attachment_article_id "
            "ON grc_hd_attachment (article_id)"))
        db.commit()
        return True
    except Exception:  # noqa: BLE001 — a pre-existing/variant table is non-fatal
        db.rollback()
        logger.warning("itsm_seed: grc_hd_attachment create/index skipped", exc_info=True)
        return False


# Extra name variants (lower-cased) a canonical department has been seen under,
# beyond its standard name + short alias — so the merge below catches them too.
_DEPT_EXTRA_ALIASES = {"IT": {"it support"}}
# Tables whose department_id FK must be repointed before a stray row is deleted.
_DEPT_FK_TABLES = ("grc_hd_ticket", "grc_hd_ticket_type", "grc_hd_ticket_template")


def _merge_department(db: Session, from_id: int, to_id: int, fk_tables) -> None:
    """Repoint every department_id FK off a stray row onto the survivor, so the
    stray can be deleted without orphaning tickets/types/templates. department_id
    is a global PK, so matching on it alone is unambiguous. `fk_tables` is the
    pre-resolved list of FK tables that actually exist (resolved once up front —
    a mid-transaction reflection would ROLLBACK the pending merge)."""
    for tbl in fk_tables:
        db.execute(text(f"UPDATE {tbl} SET department_id = :to WHERE department_id = :frm"),
                   {"to": to_id, "frm": from_id})


def _ensure_departments(db: Session, tid: int) -> dict:
    """§A2 — ensure the request-library departments exist under their STANDARD
    name + code (enabled); return {short_name: id}. Resolving through _DEPT_STD
    means "IT" finds the existing "Information Technology" instead of creating an
    uncoded duplicate.

    DEDUP + HEAL: when a canonical department already has alias twins (QA found
    "Finance" + "Finance & Accounting", "HR" + "Human Resources", "IT" + "IT
    Support" + "Information Technology", "Legal" + "Legal & Compliance" all as
    separate rows), one survivor is kept + canonicalised and every other matched
    row is MERGED into it: its department_id FK references are repointed and the
    stray row deleted. Idempotent — after the first heal no strays remain."""
    # Resolve which FK tables exist ONCE, before any pending mutation: a
    # reflection (inspect().has_table) run mid-transaction emits a ROLLBACK that
    # would discard the pending merges.
    insp = inspect(db.bind)
    fk_tables = [t for t in _DEPT_FK_TABLES if insp.has_table(t)]

    out: dict = {}
    merges: list = []  # (stray_obj, survivor_id) — applied after the resolve loop
    for short in _DEPARTMENTS:
        std_name, code = _DEPT_STD[short]
        aliases = {std_name.lower(), short.lower()} | _DEPT_EXTRA_ALIASES.get(short, set())
        matches = (db.query(HDDepartment)
                   .filter(HDDepartment.tenant_id == tid,
                           or_(func.lower(HDDepartment.name).in_(aliases),
                               HDDepartment.code == code))
                   .all())
        # Survivor: prefer the row already on the standard name/code.
        d = next((m for m in matches if m.name == std_name or m.code == code),
                 matches[0] if matches else None)
        if d is None:
            d = HDDepartment(tenant_id=tid, name=std_name, code=code, enabled=True)
            db.add(d)
            db.flush()
        else:
            if not d.code:
                d.code = code
            if d.name != std_name:
                d.name = std_name  # heal "Finance" -> "Finance & Accounting"
        for m in matches:
            if m.id != d.id:
                merges.append((m, d.id))  # fold every other matched row into d
        out[short] = d.id

    # Repoint FKs off each stray onto its survivor, then delete the stray.
    for stray, survivor_id in merges:
        _merge_department(db, stray.id, survivor_id, fk_tables)
        db.delete(stray)
    db.commit()
    return out


def seed_request_templates(db: Session, tid: int) -> int:
    """§A2 — seed the department-wise request library. Idempotent: skip a template
    whose template_name + department already exists. Returns the count created."""
    dept_ids = {d.name: d.id for d in
                db.query(HDDepartment).filter(HDDepartment.tenant_id == tid).all()}
    created = 0
    for dept_name, entries in _REQUEST_TEMPLATES.items():
        # resolve the library's short name to the STANDARD department (see _DEPT_STD)
        std_name = _DEPT_STD.get(dept_name, (dept_name, None))[0]
        did = dept_ids.get(std_name)
        for title, process, category, subcategory, impact, urgency, icon, desc in entries:
            # idempotency keyed on template_name ALONE — that's the actual unique
            # constraint (uq_hd_ticket_template_name, tenant+name); keying on
            # name+department_id let a re-resolved department re-insert the name and
            # hit the constraint (500).
            exists = (db.query(HDTicketTemplate)
                      .filter(HDTicketTemplate.tenant_id == tid,
                              HDTicketTemplate.template_name == title)
                      .first())
            if exists:
                continue
            db.add(HDTicketTemplate(
                tenant_id=tid, template_name=title, department_id=did,
                process=process, default_subject=title, default_description=desc,
                default_category=category, default_subcategory=subcategory,
                default_impact=impact, default_urgency=urgency, icon=icon,
                enabled=True,
            ))
            created += 1
    db.commit()
    return created


def _ensure_priorities(db: Session, tid: int) -> dict:
    """§3.2 — ensure P1 – Critical … P5 – Planning (legacy rows renamed, ids kept);
    return {name: id}."""
    out = sla_unify.ensure_canonical_priorities(db, tid)
    db.commit()
    return out


def _ensure_statuses(db: Session, tid: int) -> None:
    """§3.3 — ensure the four lifecycle statuses (by label_agent)."""
    for label, category in _STATUSES:
        exists = (db.query(HDTicketStatus)
                  .filter(HDTicketStatus.tenant_id == tid,
                          HDTicketStatus.label_agent == label)
                  .first())
        if not exists:
            db.add(HDTicketStatus(tenant_id=tid, label_agent=label, category=category))
    db.commit()


def _ensure_ticket_types(db: Session, tid: int, medium_priority_id) -> None:
    """§3.4 — one ticket type per process label, default priority Medium."""
    for name in _TICKET_TYPES:
        exists = (db.query(HDTicketType)
                  .filter(HDTicketType.tenant_id == tid, HDTicketType.name == name)
                  .first())
        if not exists:
            db.add(HDTicketType(tenant_id=tid, name=name, priority_id=medium_priority_id))
    db.commit()


def _ensure_slas(db: Session, tid: int, pri_ids: dict) -> list:
    """§3.6 — create each per-process SLA via sla.create_sla (so validation +
    default-priority resolution run); skip when the service_level already exists."""
    created = []
    for service_level, condition, targets in _SLA_DEFS:
        exists = (db.query(HDServiceLevelAgreement)
                  .filter(HDServiceLevelAgreement.tenant_id == tid,
                          HDServiceLevelAgreement.service_level == service_level)
                  .first())
        if exists:
            continue
        priorities = [
            {
                "priority_id": pri_ids[level],
                "default_priority": level == _P["P3"],
                "response_time": resp,
                "resolution_time": reso,
            }
            for level, (resp, reso) in targets.items()
        ]
        sla.create_sla(db, tid, {
            "service_level": service_level,
            "condition": condition,
            "enabled": True,
            "default_sla": False,
            "apply_sla_for_resolution": True,
            "priorities": priorities,
            "service_days": _SERVICE_DAYS,
        })
        created.append(service_level)
    return created


def backfill_sla_target_resolutions(db: Session, tid: int) -> dict:
    """§3.6b — fill NULL response/resolution_minutes on ingested HDSLATarget rows
    so every process's tickets get a resolution clock (see
    _ITSM_SLA_FALLBACK_MINUTES). Only NULL columns are filled; existing values
    are preserved, so re-running (or a later workbook re-import / admin edit) is
    safe. Returns the count of rows touched."""
    filled = 0
    for r in db.query(HDSLATarget).filter(HDSLATarget.tenant_id == tid).all():
        resp_d, reso_d = _ITSM_SLA_FALLBACK_MINUTES.get(
            (r.process or "").lower(), _ITSM_SLA_FALLBACK_DEFAULT)
        changed = False
        if r.response_minutes is None:
            r.response_minutes = resp_d
            changed = True
        if r.resolution_minutes is None:
            r.resolution_minutes = reso_d
            changed = True
        if changed:
            filled += 1
    db.commit()
    return {"filled": filled}


def backfill_process(db: Session, tid: int) -> dict:
    """§3 — set `process` on existing tickets from ticket_type.name
    (Change→change, Problem→problem, Service Request→service_request, else
    incident). Idempotent: re-running only touches rows whose value differs."""
    updated = 0
    for t in db.query(HDTicket).filter(HDTicket.tenant_id == tid).all():
        tname = t.ticket_type.name if t.ticket_type else None
        proc = _TYPE_TO_PROCESS.get(tname, "incident")
        if t.process != proc:
            t.process = proc
            updated += 1
    db.commit()
    return {"updated": updated}


def recompute_all_slas(db: Session, tid: int) -> dict:
    """§1d — recompute the SLA for every ticket in the tenant so tickets created
    before SLA-on-create get response_by / resolution_by / agreement_status
    backfilled. Runs sla.recompute with prev_status_category = the ticket's own
    category (not a status transition — a backfill must not look like a
    pause/resume). Per-ticket guarded so one failure can't abort the backfill.
    Idempotent: recompute is deterministic from the ticket's current state.
    Returns the count recomputed."""
    count = 0
    for t in db.query(HDTicket).filter(HDTicket.tenant_id == tid).all():
        try:
            sla.recompute(db, t, prev_status_category=t.status_category)
            count += 1
        except Exception:  # noqa: BLE001 — a bad row must not block the rest
            logger.warning("itsm_seed: SLA recompute failed for ticket %s", t.id,
                           exc_info=True)
    db.commit()
    return {"recomputed": count}


def seed_hd_roles(db: Session, tid: int) -> list:
    """§Agent1.5 — create the per-tenant preset HD roles (idempotent).

    Mirrors admin_router.create_role: a tenant-scoped Role plus RolePermission
    rows. Crucially it routes every permission through
    admin_router._get_or_create_permission so the `helpdesk:*` rows are INSERTED
    into grc_permissions on-demand — that is what makes them grantable in the
    Admin > Roles matrix on an already-existing tenant (e.g. ava). Re-running
    only adds roles/links that are missing, never duplicates. Admin +
    primary-contact bypass is untouched (they don't need these roles)."""
    from ...routers.admin_router import _get_or_create_permission  # lazy: avoid import cycle

    out: list = []
    for name, spec in _HD_ROLES.items():
        role = (db.query(Role)
                .filter(Role.tenant_id == tid, Role.name == name)
                .first())
        if not role:
            role = Role(tenant_id=tid, name=name,
                        description=spec["description"], is_system_role=False)
            db.add(role)
            db.flush()  # need role.id for the RolePermission rows
        linked = {rp.permission_id for rp in
                  db.query(RolePermission).filter(RolePermission.role_id == role.id).all()}
        for perm_name in spec["permissions"]:
            perm = _get_or_create_permission(db, perm_name)
            if perm and perm.id not in linked:
                db.add(RolePermission(role_id=role.id, permission_id=perm.id))
                linked.add(perm.id)
        db.commit()
        out.append({"id": role.id, "name": role.name,
                    "permissions": spec["permissions"]})
    return out


# Agents = holders of the purpose-built "Help Desk Agent" console role ONLY.
# Deliberately NOT "Administrator": that role is also held by sample/synthetic
# identity-governance users (e.g. *.iga-sailpoint.sample) and admins who aren't
# support staff, so registering it would pull demo accounts into the assign list.
# To make someone assignable, grant them the Help Desk Agent role, then re-seed.
_AGENT_ROLE_NAMES = ("Help Desk Agent",)


def ensure_agents_from_roles(db: Session, tid: int) -> dict:
    """Register every REAL user who holds a console role (Help Desk Agent /
    Administrator) as an HDAgent, so the assign dropdown is populated and tickets
    can actually be routed. Idempotent — skips users already registered, invents
    no fake agents (derived purely from the tenant's real role grants). Granting
    the Agent role in AVA RBAC does not itself create the HDAgent record, so this
    keeps the two in sync."""
    users = (
        db.query(GRCUser)
        .join(UserRole, UserRole.user_id == GRCUser.id)
        .join(Role, Role.id == UserRole.role_id)
        .filter(UserRole.tenant_id == tid,
                Role.name.in_(_AGENT_ROLE_NAMES),
                GRCUser.is_active.is_(True))
        .all()
    )
    by_email = {u.email: u for u in users if u.email}
    if not by_email:
        return {"created": 0, "agents": []}
    existing = {a.user for a in db.query(HDAgent).filter(HDAgent.tenant_id == tid).all()}
    # availability is nullable; list_agents falls back to "Active" when unset, so a
    # tenant with no HD Agent Status catalog configured still gets usable agents.
    try:
        default_avail = agent_status.get_default_agent_status(db, tid)
    except Exception:  # noqa: BLE001 — no default configured yet; leave it unset
        default_avail = None
    created = 0
    for email in sorted(set(by_email) - existing):
        u = by_email[email]
        db.add(HDAgent(tenant_id=tid, user=email,
                       agent_name=(u.display_name or email),
                       is_active=True, availability=default_avail,
                       availability_changed_on=func.now()))
        created += 1
    db.commit()
    return {"created": created, "agents": sorted(by_email)}


def _slug(s: str, maxlen: int = 40) -> str:
    out = re.sub(r"[^A-Za-z0-9]+", "-", s or "").strip("-").upper()
    return out[:maxlen] or "X"


EXAMPLE_FORM_ITEM = ("Hardware", "Laptop")  # r18: the catalogue item that ships with an example request form


def _ensure_service_catalog(db: Session, tid: int) -> dict:
    """Seed the Service Catalogue (grc_hd_service_category + grc_hd_request_item)
    from SERVICE_CATALOG: one category per top-level key, one request item per
    subcategory under it. This is what the 'Request something' wizard and the
    Service Catalogue admin READ — seed_request_templates fills a DIFFERENT table
    (grc_hd_ticket_template), so without this the catalogue tables stayed empty
    (the return dict's 'service_catalog' was only the Python constant, not rows).
    Idempotent: categories matched by name, items by (category, name); single
    commit. Item codes are index-based so they can't collide on truncation."""
    cats = items = 0
    for ci, (cat_name, subs) in enumerate(SERVICE_CATALOG.items()):
        cat = (db.query(HDServiceCategory)
               .filter(HDServiceCategory.tenant_id == tid, HDServiceCategory.name == cat_name)
               .first())
        if not cat:
            cat = HDServiceCategory(tenant_id=tid, code=f"CAT-{_slug(cat_name, 32)}",
                                    name=cat_name, sort_order=ci, enabled=True)
            db.add(cat)
            db.flush()
            cats += 1
        for si, sub in enumerate(subs):
            exists = (db.query(HDRequestItem.id)
                      .filter(HDRequestItem.tenant_id == tid,
                              HDRequestItem.category_id == cat.id,
                              HDRequestItem.name == sub)
                      .first())
            if exists:
                continue
            ri = HDRequestItem(tenant_id=tid, code=f"REQ-{ci:02d}-{si:02d}", name=sub,
                               category_id=cat.id, description=f"{sub} ({cat_name})",
                               approval_required=False, enabled=True)
            db.add(ri)
            items += 1
            if (cat_name, sub) == EXAMPLE_FORM_ITEM:  # r18: only an item created just now gets the example form
                db.flush()
                custom_fields.seed_example_form(db, tid, ri.id)
    db.commit()
    return {"categories_created": cats, "request_items_created": items}


# ── governance + feedback baseline ──────────────────────────────────────────
# These are universal ITIL/ITSM product defaults, not customer-specific config:
# the Change approval engine (approvals.requirements_for_change) resolves CAB/ECAB
# from the tenant's change types + risk matrix, so an empty table silently breaks
# the Change process. The CSAT scale and a starter set of incident categories are
# likewise baseline. (Customer-specific content — CAB membership, KB articles, and
# the actual feedback ratings on tickets — stays empty for the client to fill.)
_CHANGE_TYPES = [
    # code, name, requires_cab, auto_approve, description
    ("standard", "Standard", False, True, "Pre-authorised, low-risk, repeatable change — skips CAB."),
    ("normal", "Normal", True, False, "Assessed and authorised by the CAB before implementation."),
    ("major", "Major", True, False, "High-impact normal change requiring full CAB review."),
    ("emergency", "Emergency", True, False, "Urgent change authorised by the Emergency CAB (ECAB)."),
]
# impact × likelihood (the house low/medium/high vocabulary) → risk_level, cab_required
_RISK_MATRIX = [
    ("low", "low", "low", False), ("low", "medium", "low", False), ("low", "high", "medium", True),
    ("medium", "low", "low", False), ("medium", "medium", "medium", True), ("medium", "high", "high", True),
    ("high", "low", "medium", True), ("high", "medium", "high", True), ("high", "high", "very_high", True),
]
_INCIDENT_CATEGORIES = [
    "Hardware", "Software", "Network", "Access & Accounts",
    "Email & Collaboration", "Security", "Other",
]
_FEEDBACK_OPTIONS = [  # Frappe HD 5-point CSAT scale (rating stored as 0.2 steps)
    (0.2, "Very poor"), (0.4, "Poor"), (0.6, "Neutral"), (0.8, "Good"), (1.0, "Excellent"),
]


def _ensure_change_types(db: Session, tid: int) -> int:
    created = 0
    for code, name, requires_cab, auto_approve, desc in _CHANGE_TYPES:
        if not db.query(HDChangeType).filter_by(tenant_id=tid, code=code).first():
            db.add(HDChangeType(tenant_id=tid, code=code, name=name,
                                requires_cab=requires_cab, auto_approve=auto_approve,
                                description=desc))
            created += 1
    db.commit()
    return created


def _ensure_risk_matrix(db: Session, tid: int) -> int:
    created = 0
    for impact, likelihood, level, cab in _RISK_MATRIX:
        if not (db.query(HDChangeRiskMatrix)
                .filter_by(tenant_id=tid, impact=impact, likelihood=likelihood).first()):
            db.add(HDChangeRiskMatrix(tenant_id=tid, impact=impact, likelihood=likelihood,
                                      risk_level=level, cab_required=cab))
            created += 1
    db.commit()
    return created


def _cell_key(v) -> str:
    return " ".join(str(v or "").lower().split())


def dedupe_risk_matrix(db: Session, tid: int) -> int:
    """r16 boot heal: the risk matrix listed a cell twice. The unique index on (tenant, impact, likelihood) is
    case-sensitive, so an admin's "High" sat beside the seeded "high" (and an older table may lack the index).
    Keep the oldest row per cell (it takes the newest row's level and CAB flag, the latest decision), delete the
    rest, store the keys lower-case, then add a case-blind unique index so it cannot recur. Returns rows deleted."""
    rows = (db.query(HDChangeRiskMatrix).filter(HDChangeRiskMatrix.tenant_id == tid)
            .order_by(HDChangeRiskMatrix.id.asc()).all())
    keep: dict = {}
    dropped = 0
    for r in rows:
        k = (_cell_key(r.impact), _cell_key(r.likelihood))
        first = keep.setdefault(k, r)
        if first is not r:
            first.risk_level, first.cab_required = r.risk_level, r.cab_required
            db.delete(r)
            dropped += 1
    db.flush()
    for (impact, likelihood), r in keep.items():
        r.impact, r.likelihood = impact, likelihood
    db.commit()
    db.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_hd_change_risk_cell_ci ON grc_hd_change_risk_matrix "
                    "(tenant_id, lower(impact), lower(likelihood))"))
    db.commit()
    return dropped


def _ensure_process_categories(db: Session, tid: int, model) -> int:
    """Seed the canonical category tree (SERVICE_CATALOG → category + subcategory)
    into a per-process category table (incident/problem/change). Idempotent — upserts
    on `key`, so expanding the canonical set or re-running only adds what's missing.
    Each process keeps its OWN rows, so it can diverge later. A per-process 'Other'
    catch-all mirrors the incident taxonomy's original design."""
    created = 0
    for ci, (cat, subs) in enumerate(SERVICE_CATALOG.items()):
        ckey = _slug(cat)
        # match the name too: the workbook import keys the same category differently
        parent = (db.query(model).filter_by(tenant_id=tid, key=ckey).first()
                  or db.query(model).filter(model.tenant_id == tid, model.level == "category",
                                            model.parent_id.is_(None),
                                            func.lower(model.name) == cat.lower()).first())
        if not parent:
            parent = model(tenant_id=tid, key=ckey, name=cat, level="category", sort_order=ci)
            db.add(parent)
            db.flush()  # need parent.id for the subcategory FK
            created += 1
        for si, sub in enumerate(subs):
            skey = f"{ckey}/{_slug(sub)}"
            if not (db.query(model).filter_by(tenant_id=tid, key=skey).first()
                    or db.query(model).filter(model.tenant_id == tid, model.parent_id == parent.id,
                                              func.lower(model.name) == sub.lower()).first()):
                db.add(model(tenant_id=tid, key=skey, name=sub, level="subcategory",
                             parent_id=parent.id, sort_order=si))
                created += 1
    okey = _slug("Other")
    if not (db.query(model).filter_by(tenant_id=tid, key=okey).first()
            or db.query(model).filter(model.tenant_id == tid, model.parent_id.is_(None),
                                      func.lower(model.name) == "other").first()):
        db.add(model(tenant_id=tid, key=okey, name="Other", level="category", sort_order=99))
        created += 1
    db.commit()
    return created


def _ensure_incident_categories(db: Session, tid: int) -> int:
    # Expands the original 7 flat incident categories to the canonical catalogue set
    # (the 6 that overlap keep their rows; upsert adds the rest + subcategories).
    return _ensure_process_categories(db, tid, HDIncidentCategory)


def _ensure_problem_categories(db: Session, tid: int) -> int:
    return _ensure_process_categories(db, tid, HDProblemCategory)


def _ensure_change_categories(db: Session, tid: int) -> int:
    return _ensure_process_categories(db, tid, HDChangeCategory)


def _ensure_feedback_options(db: Session, tid: int) -> int:
    created = 0
    for rating, label in _FEEDBACK_OPTIONS:
        if not db.query(HDTicketFeedbackOption).filter_by(tenant_id=tid, rating=rating).first():
            db.add(HDTicketFeedbackOption(tenant_id=tid, rating=rating, label=label, disabled=False))
            created += 1
    db.commit()
    return created


# The governance SLA-targets screen reads grc_hd_sla_target, which is ONLY filled by
# a workbook import — so on a seed-only tenant it's empty even though tickets carry
# live SLA clocks (those come from the SLA engine, HDServiceLevelAgreement). Seed the
# target rows from the SAME _SLA_DEFS the engine uses so the screen is authoritative.
_SLA_PROCESS_BY_NAME = {
    "Incident SLA": "incident", "Service Request SLA": "service_request",
    "Change SLA": "change", "Problem SLA": "problem",
}


def _ensure_sla_targets(db: Session, tid: int) -> int:
    created = 0
    for service_level, _cond, targets in _SLA_DEFS:
        process = _SLA_PROCESS_BY_NAME.get(service_level)
        if not process:
            continue
        # one row per process x code: a workbook row for the code ('High' too) already counts
        have = {sla_unify.target_code(t) for t in db.query(HDSLATarget)
                .filter(HDSLATarget.tenant_id == tid, HDSLATarget.process == process).all()}
        for level, (resp, reso) in targets.items():
            code = sla_unify.code_for(level)
            if code in have:
                continue
            # _SLA_DEFS are business-hours seconds (the policies' calendar)
            db.add(HDSLATarget(tenant_id=tid, process=process, priority_label=level,
                               priority_code=code, service_window="business hours",
                               response_minutes=resp // 60, resolution_minutes=reso // 60,
                               sort_order=int(code[1])))
            created += 1
    db.commit()
    return created


def ensure_governance_baseline(db: Session, tid: int) -> int:
    """Idempotent, cheap (count + insert-missing, no recompute) — safe to run on
    every boot so established tenants that predate this seed heal too. Returns the
    number of rows created across change types, risk matrix, incident categories,
    feedback options and SLA targets."""
    return (_ensure_change_types(db, tid) + _ensure_risk_matrix(db, tid)
            + _ensure_incident_categories(db, tid)
            + _ensure_problem_categories(db, tid) + _ensure_change_categories(db, tid)
            + _ensure_feedback_options(db, tid)
            + _ensure_sla_targets(db, tid))


def _heal_ai_request(db: Session, tid: int) -> dict:
    """The "AI & Data" Help Desk items (Request an AI tool, Register an AI use case). seed_itsm adds them only to an
    empty tenant, so tenants seeded earlier never got them; the seed is idempotent, so run it on every boot."""
    from grc.modules.ai_inventory.seed import seed_ai_request
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    if not ai_discovery_enabled(db, tid):  # AI governance switched off for this tenant: no AI request category
        return {}
    return seed_ai_request(db, tid)


def seed_itsm(db: Session, tid: int) -> dict:
    """§3 — idempotent ITSM seed. Order matters: columns exist before backfill,
    priorities exist before the SLAs reference them, and the SLA backfill runs
    last (needs the per-process SLAs already seeded above)."""
    columns = _add_columns(db)
    attachment_table = ensure_attachment_table(db)
    pri_ids = _ensure_priorities(db, tid)
    _ensure_statuses(db, tid)
    _ensure_ticket_types(db, tid, pri_ids.get("Medium"))
    slas_created = _ensure_slas(db, tid, pri_ids)
    depts = _ensure_departments(db, tid)
    catalog = _ensure_service_catalog(db, tid)   # grc_hd_service_category + grc_hd_request_item
    try:  # AI Discovery: "Request an AI tool" item + its write-back workflow + saved report; optional module
        from grc.modules.ai_inventory.seed import seed_ai_request
        seed_ai_request(db, tid)
    except Exception:  # the catalogue above is already committed, so only the AI seed is undone
        db.rollback()
        logger.warning("AI tool request seed failed for tenant %s", tid, exc_info=True)
    governance_created = ensure_governance_baseline(db, tid)  # change types / risk / incident / feedback
    templates_created = seed_request_templates(db, tid)
    backfill = backfill_process(db, tid)
    sla_targets_filled = backfill_sla_target_resolutions(db, tid)  # §3.6b
    sla_unify.unify(db, tid)  # targets -> policies, one row per priority code
    sla_backfill = recompute_all_slas(db, tid)
    hd_roles = seed_hd_roles(db, tid)
    agents = ensure_agents_from_roles(db, tid)  # populate the assign dropdown
    return {
        "ok": True,
        "agents_registered": agents["created"],
        "agents": agents["agents"],
        "columns_processed": columns,
        "attachment_table": attachment_table,
        "priorities": list(pri_ids),
        "statuses": [s[0] for s in _STATUSES],
        "ticket_types": list(_TICKET_TYPES),
        "service_catalog": list(SERVICE_CATALOG),
        "service_categories_created": catalog["categories_created"],
        "request_items_created": catalog["request_items_created"],
        "slas": [d[0] for d in _SLA_DEFS],
        "slas_created": slas_created,
        "departments": list(depts),
        "templates_created": templates_created,
        "governance_created": governance_created,
        "backfilled": backfill["updated"],
        "sla_targets_filled": sla_targets_filled["filled"],
        "slas_recomputed": sla_backfill["recomputed"],
        "hd_roles": [r["name"] for r in hd_roles],
    }


def seed_if_empty(db: Session, tid: int) -> bool:
    """Boot-time DATA seed. The boot path self-heals the schema (_add_columns) but
    historically NOT the data, so a freshly-deployed tenant had empty admin areas
    (Service Catalogue / priorities / statuses / types / SLAs / departments) until
    someone manually POSTed /helpdesk/itsm/seed — which nobody does on a new box.
    This seeds the full standard reference set for a tenant whose catalogue is
    still empty, so a fresh deploy/tenant is never an empty Help Desk. Guarded on
    emptiness so established tenants aren't re-seeded / SLA-recomputed every boot.
    Idempotent + non-fatal (mirrors _add_columns' boot contract).

    NOTE: this seeds what seed_itsm owns (catalogue + ticket master data + roles)
    plus the governance/feedback BASELINE (universal ITIL change types, risk matrix,
    incident categories and the CSAT scale — see ensure_governance_baseline). That
    baseline runs even on an already-seeded tenant, so boxes that predate it heal.
    CMDB CIs/CI-types still come from the inventory->CMDB sync (needs real assets),
    and the customer-specific content (CAB membership, KB articles, the actual
    feedback ratings on tickets) is left empty for the client to fill."""
    try:
        db.rollback()  # start clean — a prior boot step may have left an aborted txn
    except Exception:  # noqa: BLE001
        pass
    # Governance/feedback baseline + department dedup are cheap + idempotent, so
    # heal them on every boot (established tenants that predate these had empty
    # change types / risk matrix — which silently broke Change approval routing —
    # and duplicate department rows). They run regardless of the catalogue guard,
    # and INDEPENDENTLY of each other and of the catalogue seed below: each starts
    # from a clean transaction so one failing (e.g. a table the schema sync didn't
    # create) never skips the others.
    gov_healed = False
    from . import approvals, approver_resolve, category_dedupe  # round-4: duplicate categories + unanswerable approvals
    from . import change  # r7-flow: a submitted change still showing Draft
    from . import cancelled_end  # r10-a: cancelled tickets stamped as resolved before the rule
    from . import kb_visibility  # r13: platform how-to articles are agents-only
    from . import kb_capture  # deploy 4
    from grc.modules.software_enforce.actions import seed_role as seed_software_enforcement_role
    for _heal in (dedupe_risk_matrix,  # r16: before the baseline re-adds a cell under its lower-case key
                  ensure_governance_baseline, _ensure_departments, sla_unify.unify,
                  category_dedupe.heal, approver_resolve.heal_pending, change.heal_lifecycle_status,
                  cancelled_end.heal, cancelled_end.heal_status,  # r16: a Cancelled status for every tenant
                  kb_visibility.heal, seed_hd_roles,  # r12: preset roles regain missing perms on boot
                  seed_software_enforcement_role,  # the preset "Software Enforcement" role (software_enforce/actions.py)
                  approvals.heal_ended_pending,  # deploy 4: closed tickets no longer "Waiting for approval"
                  kb_capture.apply_mode,  # deploy 4: earlier AI drafts follow "Publish for agents now"
                  _heal_ai_request):  # tenants seeded before AI Discovery get "AI & Data" (request an AI tool / register a use case)
        try:
            db.rollback()
            result = _heal(db, tid)
            if _heal is ensure_governance_baseline:
                gov_healed = (result or 0) > 0
        except Exception:  # noqa: BLE001 — one heal failing must not block the others
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            logger.warning("itsm_seed: boot heal %s failed for tenant %s",
                           getattr(_heal, "__name__", _heal), tid, exc_info=True)
    try:
        already = db.query(HDServiceCategory).filter(
            HDServiceCategory.tenant_id == tid).first() is not None
        if already:
            return gov_healed
        seed_itsm(db, tid)
        logger.info("itsm_seed: boot-seeded standard ITSM data for empty tenant %s", tid)
        return True
    except Exception:  # noqa: BLE001 — never block boot
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.error("itsm_seed: boot data-seed FAILED for tenant %s", tid, exc_info=True)
        return False


def _enabled(disable_env: str) -> bool:
    return os.getenv(disable_env, "").strip().lower() not in ("1", "true", "yes", "on")


def heal_tenant(sess: Session, tid: int, slug: str) -> None:
    """One tenant's Help Desk heal: at every boot, and once when an organization registers."""
    schema_on = _enabled("DISABLE_HELPDESK_SCHEMA_SYNC")
    if schema_on:
        try:
            _add_columns(sess)
        except Exception:  # noqa: BLE001
            sess.rollback()
            logger.warning("helpdesk schema sync failed tenant=%s", slug, exc_info=True)
    if _enabled("DISABLE_HELPDESK_DATA_SEED"):
        try:
            seed_if_empty(sess, tid)
        except Exception:  # noqa: BLE001
            sess.rollback()
            logger.warning("helpdesk data seed failed tenant=%s", slug, exc_info=True)
    if schema_on:
        from .script_reports import ensure_views  # r5-insight: rpt_hd_* views + read-only role
        ensure_views(sess, force=True)


def run_boot_heal() -> None:
    """Per-tenant Help Desk boot heal, invoked from the ROOT app's startup.

    This MUST be called from backend/main.py's on_startup, not grc/main.py's:
    grc_app is MOUNTED as a sub-app and Starlette does not fire startup events for
    mounted sub-apps, so grc/main.py's on_startup never runs in the web process.

    Two independent, idempotent, fault-isolated concerns per tenant:
      * schema self-heal (_add_columns) — gated by DISABLE_HELPDESK_SCHEMA_SYNC.
      * data/governance/dept heal (seed_if_empty) — gated by DISABLE_HELPDESK_DATA_SEED.
    include_inactive=True so a tenant whose is_active is NULL still heals. Never
    raises — one tenant (or either concern) failing must not block startup."""
    schema_on = _enabled("DISABLE_HELPDESK_SCHEMA_SYNC")
    data_on = _enabled("DISABLE_HELPDESK_DATA_SEED")
    if not (schema_on or data_on):
        logger.info("helpdesk boot heal: schema sync AND data seed both disabled by env; skipping")
        return
    try:
        from grc.db import iter_tenant_sessions
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk boot heal skipped (setup failed)", exc_info=True)
        return
    n = 0
    for tid, slug, sess in iter_tenant_sessions(include_inactive=True):
        n += 1
        heal_tenant(sess, tid, slug)
    logger.warning("helpdesk boot heal: processed %d tenant(s) (schema_sync=%s data_seed=%s)",
                   n, schema_on, data_on)


# ─── endpoint (Agent B mounts this router alongside the others) ──────────────
router = APIRouter(prefix="/helpdesk", tags=["Help Desk ITSM"])


@router.post("/itsm/seed")
def _seed_itsm_ep(db: Session = Depends(get_db), _: bool = Depends(require_edit)):
    return seed_itsm(db, tenant_id(db))


if __name__ == "__main__":
    # Pure self-check — the matrix (§4) + the SLA target table (§3.6). No DB.
    from .tickets import priority_name_from_matrix as pm

    assert pm("high", "high") == "P1 – Critical"
    assert pm("high", "medium") == "P2 – High"
    assert pm("high", "low") == "P3 – Medium"
    assert pm("medium", "high") == "P2 – High"
    assert pm("medium", "medium") == "P3 – Medium"
    assert pm("medium", "low") == "P4 – Low"
    assert pm("low", "high") == "P3 – Medium"
    assert pm("low", "medium") == "P4 – Low"
    assert pm("low", "low") == "P5 – Planning"
    assert pm("bogus", "low") is None and pm(None, None) is None

    assert [d[0] for d in _SLA_DEFS] == [
        "Incident SLA", "Service Request SLA", "Change SLA", "Problem SLA"]
    for name, cond, targets in _SLA_DEFS:
        assert cond.startswith("doc.process =="), cond
        assert set(targets) == set(_PRIORITIES), name
        for level, (resp, reso) in targets.items():
            assert resp > 0 and reso >= resp, (name, level)

    # §1a service catalog: 10+ categories, each 5–10 subcategories, no dup subs.
    assert len(SERVICE_CATALOG) >= 10, len(SERVICE_CATALOG)
    for cat, subs in SERVICE_CATALOG.items():
        assert 5 <= len(subs) <= 10, (cat, len(subs))
        assert len(subs) == len(set(subs)), f"duplicate subcategory in {cat}"

    # §1b request library: 9 depts, 100+ templates, valid process/impact/urgency,
    # unique template_names (template_name is unique per tenant), and every
    # category/subcategory drawn from the catalog (catches hand-entry typos).
    assert set(_REQUEST_TEMPLATES) == set(_DEPARTMENTS), _REQUEST_TEMPLATES.keys()
    _procs = {"incident", "problem", "change", "service_request", "question"}
    _levels = {None, "low", "medium", "high"}
    all_titles = []
    per_dept = {}
    for dept, entries in _REQUEST_TEMPLATES.items():
        per_dept[dept] = len(entries)
        assert 10 <= len(entries) <= 18, (dept, len(entries))
        for title, process, category, subcategory, impact, urgency, icon, desc in entries:
            assert process in _procs, process
            assert impact in _levels and urgency in _levels, (title, impact, urgency)
            assert title and icon and desc, title
            assert category in SERVICE_CATALOG, (title, category)
            assert subcategory in SERVICE_CATALOG[category], (title, category, subcategory)
            all_titles.append(title)
    assert len(all_titles) >= 100, len(all_titles)
    assert len(all_titles) == len(set(all_titles)), "duplicate template_name"

    # §Agent1.5 preset roles: every granted perm must be a real string in the
    # PERMISSION_MATRIX helpdesk module (catches a typo that would seed a role
    # with a dead/ungrantable permission).
    from ...permissions import get_all_permissions
    _hd_perms = {p["name"] for p in get_all_permissions()
                 if p["module"] == "helpdesk"}
    assert _hd_perms, "helpdesk module missing from PERMISSION_MATRIX"
    for _role, _spec in _HD_ROLES.items():
        for _p in _spec["permissions"]:
            assert _p in _hd_perms, (_role, _p)
    assert _HD_ROLES["Help Desk Requester"]["permissions"] == [
        "helpdesk:requests:create", "helpdesk:requests:view_own", "helpdesk:kb:view"]

    print(f"itsm_seed self-check ok — {len(SERVICE_CATALOG)} categories, "
          f"{len(all_titles)} templates {per_dept}; "
          f"HD roles {list(_HD_ROLES)} perms ok ({len(_hd_perms)} in matrix)")
