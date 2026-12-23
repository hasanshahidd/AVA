"""Re-export the full module API from the split section files.

Imports the last section part, which (via a chain of `from .prev import *`)
transitively loads every section in original order, so every public name
(`from models import X`) resolves exactly as before.
"""

# origin's chain ends at _42_metric_snapshots (→_41→_40_ai_recommendation_store→…).
# The access-review commit added a second _40_* that forks the chain from _39 and
# is not reachable from _42, so import it explicitly to keep those models loaded.
from ._42_metric_snapshots import *  # noqa: F401,F403
from ._43_scorecard_config import *  # noqa: F401,F403 — per-tenant scorecard weight/target overrides
from ._43_framework_templates_models import *  # noqa: F401,F403 — framework template registers + documents
from ._44_control_workbench import *  # noqa: F401,F403 — unified control library work layer
from ._44_business_continuity_management_models import *  # noqa: F401,F403 — BCM plans/BIA/drills/findings
from ._40_access_review_models import *  # noqa: F401,F403
from ._45_report_definitions import *  # noqa: F401,F403 — saved reports from the /reports builder
from ._46_metric_targets import *  # noqa: F401,F403 — per-tenant trend metric targets / RAG thresholds
from ._45_ai_usage import *  # noqa: F401,F403 - tenant-local AI usage ledger
from ._46_ai_budget import *  # noqa: F401,F403 - tenant-local AI token budget/quota config
from ._47_asset_discovery_models import *  # noqa: F401,F403 - discovery campaigns/scopes/runs/jobs/observations
from ._48_statutory_audit_models import *  # noqa: F401,F403 - statutory audit observations
from ._49_document_attestation_models import *  # noqa: F401,F403 - document attestation campaigns
from ._50_risk_quantification_models import *  # noqa: F401,F403 - CRQM loss models + simulation runs
from ._51_control_effectiveness_models import *  # noqa: F401,F403 - control effectiveness evidence (CTEM Phase 2)
from ._52_ctem_scope_models import *  # noqa: F401,F403 - CTEM scopes + cycles (Phase 3)
from ._53_choke_point_models import *  # noqa: F401,F403 - CTEM choke-point analysis (Phase 4)
from ._54_itsm_ticket_link_models import *  # noqa: F401,F403 - ITSM ticket links (Phase 5)
from ._55_ai_control_proposal_models import *  # noqa: F401,F403 - AI control proposals (P5)
from ._56_scf_catalog_models import *  # noqa: F401,F403 - SCF canonical catalog + tenant overlay
from ._pentest_scan_jobs import PentestScanJob  # noqa: F401 - AVA pentest live scan jobs (M2)
from ._pentest_exploit_results import PentestExploitResult  # noqa: F401 - AVA pentest persisted exploit results (M2)
from ._pentest_event_log import PentestEventLog  # noqa: F401 - AVA/GRC pentest all-stage event log
from ._pentest_runs import PentestRun  # noqa: F401 - AVA pentest batch/run domain object (P1)
from ._pentest_run_assets import PentestRunAsset  # noqa: F401 - AVA pentest per-asset run state (P1)
from ._pentest_run_findings import PentestRunFinding  # noqa: F401 - AVA pentest immutable per-run finding snapshot
from ._asset_risk_snapshot import AssetRiskSnapshot  # noqa: F401 - AVA risk posture daily per-asset snapshot
from ._65_db_health_models import DbHealthRun  # noqa: F401 - database health check runs
from ._66_db_health_data_models import DbHealthMetric, DbHealthPlan, DbHealthQueryStat  # noqa: F401 - db health metrics, query samples, plans
from ._67_db_health_ops_models import DbHealthSlo, DbHealthTemplate  # noqa: F401 - db health templates + SLOs
from ._68_db_health_perf_models import DbHealthAlert, DbHealthPerf, DbHealthPerfExt, DbHealthQueryIo, DbHealthView  # noqa: F401 - db health perf samples, alert history, views, query I/O

from ._60_helpdesk_native_models import *  # noqa: F401,F403 - AVA-native Help Desk engine models
from ._61_helpdesk_mail_models import *  # noqa: F401,F403 - AVA-native Help Desk email model
from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 - AVA-native Help Desk ITSM foundation (workbook ingest)
from ._63_helpdesk_escalation_models import *  # noqa: F401,F403 - Help Desk SLA watch + escalation rules
from ._64_helpdesk_major_approval_models import *  # noqa: F401,F403 - HD approval chains + email approval tokens
from ._65_helpdesk_workspace_models import *  # noqa: F401,F403 - Help Desk watchers + worklogs (wave C)
from ._68_helpdesk_channels_models import *  # noqa: F401,F403 - HD WhatsApp channel + message dedupe (wave-f)
from ._70_helpdesk_rfp_contracts_models import *  # noqa: F401,F403 - HD preventive maintenance schedules + run ledger (rfp-b)
from ._67_helpdesk_location_fields_models import *  # noqa: F401,F403 - HD locations, custom fields, change freezes (wave-e)

# Advisory module tables live in their own feature folder (modules/advisories)
# to stay isolated from other work; register them here so create_all builds them.
from ..modules.advisories.models import *  # noqa: F401,F403 - Advisory ingestion/applicability tables
from ..modules.ai_inventory.models import *  # noqa: F401,F403 - AI inventory approvals (grc_ai_approvals)
from ..modules.software_enforce.models import *  # noqa: F401,F403 - software enforcement (grc_software_*)
from ..modules.ai_models.models import *  # noqa: F401,F403 - AI model connections (grc_ai_model_connections)
from ..modules.ai_keys.models import *  # noqa: F401,F403 - AI keys on PCs + provider usage (grc_ai_key_*)
from ..modules.ai_evaluations.models import *  # noqa: F401,F403 - LLM evaluations (grc_ai_eval_*)
from ..modules.ai_observability.models import *  # noqa: F401,F403 - AI observability (grc_ai_obs_*)
from ..modules.data_protection.models import *  # noqa: F401,F403 - Data protection browser keys and events (grc_dp_*)
from ..modules.ai_vendors.models import *  # noqa: F401,F403 - AI vendor facts on grc_vendors (grc_ai_vendor_profiles)
from ..modules.ai_systems.models import *  # noqa: F401,F403 - AI systems register (grc_ai_systems, grc_ai_use_case_links)
from ..modules.cis_dashboard.models import *  # noqa: F401,F403 - CIS dashboard (grc_cis_*)
from ..modules.api_security.models import *  # noqa: F401,F403 - API catalogue specs (grc_api_specs)
from ..modules.api_security.code_discovery.models import *  # noqa: F401,F403 - API list from the code (grc_api_code_reads)
from ._71_helpdesk_rca_models import *  # noqa: F401,F403 - HD AI root cause analysis (ported from Avacom)
from ._76_helpdesk_routing_release_models import *  # noqa: F401,F403 - HD skills routing, cluster suggestions, releases (night-e)
from ._73_helpdesk_mail_notify_models import *  # noqa: F401,F403 - HD mailbox rules, notification prefs/digest, collab posts (night-b)
from ._78_helpdesk_ai_assist_models import *  # noqa: F401,F403 - HD AI form suggestions + pending ticket suggestions (ai-fill)
from ._79_helpdesk_ai_kb_models import *  # noqa: F401,F403 - HD knowledge captured from resolved tickets (ai-kb)
from ._80_helpdesk_itsm_sync_models import *  # noqa: F401,F403 - HD two-way ITSM sync links, mappings, sync log (itsm-sync)
from ._83_helpdesk_mail_ldap_models import *  # noqa: F401,F403 - HD mail Message-ID threading + LDAP first-sign-in attempts (mail-ldap)
from ._86_helpdesk_ticket_family_models import *  # noqa: F401,F403 - HD parent/child tickets (ui-polish)
from ._87_helpdesk_fulfilment_models import *  # noqa: F401,F403 - HD service request fulfilment tasks (r14)
from ._88_helpdesk_link_models import *  # noqa: F401,F403 - HD who-linked stamps (r14 G2)
from ._88_helpdesk_insight_models import *  # noqa: F401,F403 - HD script reports + AI change risk (r5-insight)
from ._89_helpdesk_announcement_models import *  # noqa: F401,F403 - HD portal announcements (r15)
from ._90_helpdesk_virtual_agent_models import *  # noqa: F401,F403 - HD virtual agent conversations (r18)
from ._90_helpdesk_ola_models import *  # noqa: F401,F403 - HD OLA targets + OLA/UC legs (r18)
from ._90_helpdesk_kb_governance_models import *  # noqa: F401,F403 - HD KB version history (r18)
from ..ai_gateway.models import AICallPayload, AIGuardrailEvent  # noqa: F401 - AI gateway guardrail audit log + captured CAIVA prompts
from ..ai_gateway.customer.models import *  # noqa: F401,F403 - customer AI gateway keys, routes, request log
from ..ai_gateway.customer.mcp_models import *  # noqa: F401,F403 - customer AI gateway: MCP servers, grants, tool calls
from ._91_netmon_models import NetAlarm, NetEvent, NetIfSample, NetMaintenance, NetMonSettings  # noqa: F401 - network monitoring
from ._92_netcfg_models import NetConfigDevice, NetConfigVersion, NetDeviceState  # noqa: F401 - config backup, device state
from ._93_netflow_models import NetFlowBucket, NetFlowSeen  # noqa: F401 - traffic analysis (NetFlow / IPFIX / sFlow)
from ._94_netsvc_models import NetService, NetSite  # noqa: F401 - branch collectors, business services + SLA
from ._95_netrollup_models import NetFlowRollup, NetIfRollup  # noqa: F401 - hourly / daily network history
from ._96_netnotify_models import NetNotifyLog  # noqa: F401 - network alarm SMS / Telegram / WhatsApp send log
