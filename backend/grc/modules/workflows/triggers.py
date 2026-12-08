"""Trigger catalogue: every event a workflow can start on, with the payload fields it
carries (used by the builder for conditions and {{payload.x}} templates).

Sources: hooks.py (model events), runtime.py periodic checks, engine (run failed).
"""
from __future__ import annotations

from typing import Dict, List

_V = ["vulnerability_id", "title", "severity", "cvss_score", "cve_id", "affected_host", "status", "kev_flag",
      "epss_score", "assigned_to", "due_date"]
_A = ["asset_id", "name", "asset_type", "host_name", "ip_address", "criticality", "status", "internet_facing",
      "owner_id", "lifecycle_state", "origin_source", "last_seen_at"]
_T = ["ticket_id", "subject", "process", "status_category", "priority_id", "assigned_agent", "raised_by", "impact",
      "urgency", "agreement_status", "request_category"]
_O = ["observation_id", "run_id", "source", "host_name", "ip_address", "fqdn", "mac_address", "resolution",
      "resolved_asset_id"]
_P = ["pentest_run_id", "mode", "phase", "status", "deep", "total_assets", "assets_done", "created_by"]
_J = ["scan_job_id", "asset_id", "pentest_run_id", "lane", "tool", "target", "status", "findings_count", "error"]
_EXC = ["exception_status", "old_exception_status", "exception_expires_at", "exception_justification"]
_RT = ["retest_id", "vulnerability_id", "result", "tester_id", "findings"]
_CIS = ["plugin_run_id", "plugin_id", "asset_id", "status", "result_summary", "error_message", "triggered_by"]
_CISS = ["asset_id", "scope", "passed", "failed", "errors", "skipped", "pass_rate", "started_at"]
_AG = ["agent_id", "status", "kind", "asset_id", "last_heartbeat_at", "revoke_reason"]
_BAND = ["asset_id", "band", "old_band", "score", "dim_vuln", "dim_cis"]
_SY = ["sync_id", "connection_id", "status", "sync_type", "assets_new", "vulns_new", "vulns_closed", "errors_count"]
_REP = ["schedule_id", "name", "status", "error", "recipients"]
_CHG = ["approval_state", "old_approval_state", "change_type", "change_risk"]
_DR = ["discovery_run_id", "campaign_id", "status", "hosts_seen", "observations", "assets_new", "assets_updated", "error"]
_X = ["exploit_result_id", "asset_id", "pentest_run_id", "cve_id", "severity", "tool", "access_proven", "exploit_class", "outcome"]
_PF = ["pentest_run_id", "asset_id", "vulnerability_id", "severity", "cve_id", "title", "cvss", "exploit_status", "assigned_tool"]
_D = ["advisory_id", "title", "severity", "external_id", "url", "status", "asset_affected_count"]
# AI items (emitted by ai_inventory ingest): names and ports only, never model contents or config values
_AI = ["host_asset_id", "host_name", "user", "key", "name", "category", "version", "exposed", "port"]

TRIGGERS: List[Dict] = [
    # Inventory / Discovery
    {"event": "asset.created", "module": "Inventory", "label": "Asset added", "fields": _A},
    {"event": "asset.criticality_changed", "module": "Inventory", "label": "Asset criticality changed", "fields": _A + ["old_criticality"]},
    {"event": "asset.lifecycle_changed", "module": "Inventory", "label": "Asset lifecycle changed", "fields": _A + ["old_lifecycle_state"]},
    {"event": "discovery.device_found", "module": "Discovery", "label": "Unknown device discovered", "fields": _O},
    {"event": "discovery.device_resolved", "module": "Discovery", "label": "Discovered device resolved", "fields": _O + ["old_resolution"]},
    {"event": "health.status_changed", "module": "DB & Device Health", "label": "Database / device health changed",
     "fields": ["connection_id", "connection_name", "engine", "host", "asset_id", "old_status", "new_status", "run_id", "problems"]},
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
    {"event": "advisory.assets_affected", "module": "Advisories",
     "label": "Advisory affects your assets (first time, or more endpoints)",
     "fields": _D + ["cve_ids", "asset_ids", "affected_assets", "matches", "new_asset_ids", "new_affected_assets",
                     "new_matches", "first_alert"]},
    {"event": "advisory.assets_cleared", "module": "Advisories", "label": "Advisory no longer affects any asset",
     "fields": _D + ["previous_count"]},
    # AI Inventory
    {"event": "ai.tool_detected", "module": "AI Inventory", "label": "AI tool found on a host", "fields": _AI},
    {"event": "ai.runtime_exposed", "module": "AI Inventory", "label": "AI runtime reachable from the network", "fields": _AI},
    {"event": "ai.model_added", "module": "AI Inventory", "label": "New AI model found on a host", "fields": _AI + ["model"]},
    {"event": "ai.evaluation_failed", "module": "AI Governance", "label": "LLM failed its evaluation gate",
     "fields": ["experiment_id", "experiment_name", "connection", "provider", "model", "dataset", "failed_metrics",
                "pass_rate", "host_asset_id", "host_name", "key"]},
    {"event": "ai.gateway_budget", "module": "AI Inventory", "label": "AI gateway key reached 80% / 100% of its budget",
     "fields": ["key_id", "key_name", "app_tag", "owner", "threshold", "percent_used", "tokens_used", "cost_used_usd",
                "budget_tokens", "budget_usd", "budget_mode", "month"]},
    # Help Desk
    {"event": "ticket.created", "module": "Help Desk", "label": "Ticket created", "fields": _T},
    {"event": "ticket.status_changed", "module": "Help Desk", "label": "Ticket status changed", "fields": _T + ["old_status_category"]},
    {"event": "ticket.assigned", "module": "Help Desk", "label": "Ticket assigned", "fields": _T + ["old_assigned_agent"]},
    {"event": "ticket.sla_breached", "module": "Help Desk", "label": "Ticket SLA breached", "fields": _T},
    # Inventory hygiene / posture
    {"event": "asset.stale", "module": "Inventory", "label": "Asset not seen for 30 days", "fields": _A},
    {"event": "posture.band_changed", "module": "Risk Posture", "label": "Asset risk band changed", "fields": _BAND},
    {"event": "posture.band_worsened", "module": "Risk Posture", "label": "Asset risk band got worse", "fields": _BAND},
    # Discovery runs
    {"event": "discovery.run_completed", "module": "Discovery", "label": "Discovery run finished", "fields": _DR},
    {"event": "discovery.run_failed", "module": "Discovery", "label": "Discovery run failed", "fields": _DR},
    # Vulnerability exceptions & retests
    {"event": "vulnerability.exception_requested", "module": "Vulnerabilities", "label": "Risk exception requested", "fields": _V + _EXC},
    {"event": "vulnerability.exception_approved", "module": "Vulnerabilities", "label": "Risk exception approved", "fields": _V + _EXC},
    {"event": "vulnerability.exception_denied", "module": "Vulnerabilities", "label": "Risk exception denied", "fields": _V + _EXC},
    {"event": "vulnerability.exception_revoked", "module": "Vulnerabilities", "label": "Risk exception revoked", "fields": _V + _EXC},
    {"event": "vulnerability.exception_expired", "module": "Vulnerabilities", "label": "Risk exception expired", "fields": _V + _EXC},
    {"event": "vulnerability.retest_recorded", "module": "Vulnerabilities", "label": "Retest recorded", "fields": _RT},
    {"event": "vulnerability.retest_passed", "module": "Vulnerabilities", "label": "Retest passed", "fields": _RT},
    {"event": "vulnerability.retest_failed", "module": "Vulnerabilities", "label": "Retest failed", "fields": _RT},
    # CIS hardening & agents
    {"event": "cis.check_failed", "module": "CIS Hardening", "label": "CIS check failed", "fields": _CIS},
    {"event": "cis.check_error", "module": "CIS Hardening", "label": "CIS check could not run", "fields": _CIS},
    {"event": "cis.scan_completed", "module": "CIS Hardening", "label": "CIS scan finished", "fields": _CISS},
    {"event": "agent.enrolled", "module": "CIS Hardening", "label": "Compliance agent enrolled", "fields": _AG},
    {"event": "agent.offline", "module": "CIS Hardening", "label": "Compliance agent offline (10 min)", "fields": _AG},
    {"event": "agent.revoked", "module": "CIS Hardening", "label": "Compliance agent revoked", "fields": _AG},
    # Pentest results
    {"event": "pentest.exploit_confirmed", "module": "AI Pentest", "label": "Exploit confirmed on an asset", "fields": _X},
    {"event": "pentest.finding_exploitable", "module": "AI Pentest", "label": "Pentest finding is exploitable", "fields": _PF},
    # Integrations & reporting
    {"event": "integration.sync_completed", "module": "Integrations", "label": "Scanner/connector sync finished", "fields": _SY},
    {"event": "integration.sync_failed", "module": "Integrations", "label": "Scanner/connector sync failed", "fields": _SY},
    {"event": "cloud.sync_failed", "module": "Integrations", "label": "Cloud connector sync failed", "fields": ["cloud_connector_id", "name", "error"]},
    {"event": "report.delivered", "module": "Reporting", "label": "Scheduled report delivered", "fields": _REP},
    {"event": "report.delivery_failed", "module": "Reporting", "label": "Scheduled report failed", "fields": _REP},
    # Help Desk ITIL
    {"event": "ticket.customer_replied", "module": "Help Desk", "label": "Customer replied to a ticket", "fields": ["ticket_id", "sender", "communication_id"]},
    {"event": "problem.known_error", "module": "Help Desk", "label": "Problem marked known error", "fields": _T},
    {"event": "change.state_changed", "module": "Help Desk", "label": "Change request moved state", "fields": _T + _CHG},
    {"event": "change.pending_approval", "module": "Help Desk", "label": "Change waiting for CAB", "fields": _T + _CHG},
    {"event": "change.approved", "module": "Help Desk", "label": "Change approved", "fields": _T + _CHG},
    {"event": "change.rejected", "module": "Help Desk", "label": "Change rejected", "fields": _T + _CHG},
    {"event": "change.closed", "module": "Help Desk", "label": "Change closed", "fields": _T + _CHG},
    # Platform
    {"event": "workflow.run_failed", "module": "Workflows", "label": "Another workflow failed", "fields": ["workflow_id", "workflow_name", "run_id", "error"]},
]

EVENT_NAMES = {t["event"] for t in TRIGGERS}
