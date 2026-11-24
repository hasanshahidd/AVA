"""Trigger catalogue: every event a workflow can start on, with the payload fields it
carries (used by the builder for conditions and {{payload.x}} templates).

Sources: hooks.py (model events), runtime.py periodic checks, engine (run failed).
"""
from __future__ import annotations

from typing import Dict, List

_V = ["vulnerability_id", "title", "severity", "cvss_score", "cve_id", "affected_host", "status", "kev_flag",
      "epss_score", "assigned_to", "due_date"]
_A = ["asset_id", "name", "asset_type", "host_name", "ip_address", "criticality", "status", "internet_facing",
      "owner_id", "lifecycle_state"]
_T = ["ticket_id", "subject", "process", "status_category", "priority_id", "assigned_agent", "raised_by", "impact",
      "urgency", "agreement_status"]
_O = ["observation_id", "run_id", "source", "host_name", "ip_address", "fqdn", "mac_address", "resolution",
      "resolved_asset_id"]
_P = ["pentest_run_id", "mode", "phase", "status", "deep", "total_assets", "assets_done", "created_by"]
_J = ["scan_job_id", "asset_id", "pentest_run_id", "lane", "tool", "target", "status", "findings_count", "error"]
_D = ["advisory_id", "title", "severity", "external_id", "url", "status", "asset_affected_count"]

TRIGGERS: List[Dict] = [
    # Inventory / Discovery
    {"event": "asset.created", "module": "Inventory", "label": "Asset added", "fields": _A},
    {"event": "asset.criticality_changed", "module": "Inventory", "label": "Asset criticality changed", "fields": _A + ["old_criticality"]},
    {"event": "asset.lifecycle_changed", "module": "Inventory", "label": "Asset lifecycle changed", "fields": _A + ["old_lifecycle_state"]},
    {"event": "discovery.device_found", "module": "Discovery", "label": "Unknown device discovered", "fields": _O},
    {"event": "discovery.device_resolved", "module": "Discovery", "label": "Discovered device resolved", "fields": _O + ["old_resolution"]},
    # Vulnerabilities
    {"event": "vulnerability.created", "module": "Vulnerabilities", "label": "Vulnerability found", "fields": _V},
    {"event": "vulnerability.status_changed", "module": "Vulnerabilities", "label": "Vulnerability status changed", "fields": _V + ["old_status", "new_status"]},
    {"event": "vulnerability.kev_flagged", "module": "Vulnerabilities", "label": "Vulnerability added to CISA KEV", "fields": _V},
    {"event": "vulnerability.assigned", "module": "Vulnerabilities", "label": "Vulnerability assigned", "fields": _V + ["old_assigned_to"]},
    {"event": "vulnerability.severity_changed", "module": "Vulnerabilities", "label": "Vulnerability severity changed", "fields": _V + ["old_severity"]},
    {"event": "vulnerability.sla_warning", "module": "Vulnerabilities", "label": "Vulnerability due within 3 days", "fields": _V},
    {"event": "vulnerability.sla_breached", "module": "Vulnerabilities", "label": "Vulnerability past due date", "fields": _V},
    # Scanning / Pentest
    {"event": "scan.job_completed", "module": "Scanning", "label": "Scan job completed", "fields": _J},
    {"event": "scan.job_failed", "module": "Scanning", "label": "Scan job failed", "fields": _J},
    {"event": "pentest.run_status_changed", "module": "AI Pentest", "label": "Pentest run status changed", "fields": _P + ["old_status"]},
    {"event": "pentest.gate_waiting", "module": "AI Pentest", "label": "Pentest waiting for exploit approval", "fields": _P},
    {"event": "pentest.run_completed", "module": "AI Pentest", "label": "Pentest run completed", "fields": _P},
    {"event": "pentest.run_failed", "module": "AI Pentest", "label": "Pentest run failed", "fields": _P},
    # Advisories
    {"event": "advisory.created", "module": "Advisories", "label": "Advisory ingested", "fields": _D},
    {"event": "advisory.assets_affected", "module": "Advisories", "label": "Advisory affects your assets", "fields": _D},
    # Help Desk
    {"event": "ticket.created", "module": "Help Desk", "label": "Ticket created", "fields": _T},
    {"event": "ticket.status_changed", "module": "Help Desk", "label": "Ticket status changed", "fields": _T + ["old_status_category"]},
    {"event": "ticket.assigned", "module": "Help Desk", "label": "Ticket assigned", "fields": _T + ["old_assigned_agent"]},
    {"event": "ticket.sla_breached", "module": "Help Desk", "label": "Ticket SLA breached", "fields": _T},
    # Platform
    {"event": "workflow.run_failed", "module": "Workflows", "label": "Another workflow failed", "fields": ["workflow_id", "workflow_name", "run_id", "error"]},
]

EVENT_NAMES = {t["event"] for t in TRIGGERS}
