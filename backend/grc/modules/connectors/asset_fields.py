"""What each connector writes onto the asset it reports, and how it counts in Risk Posture.

Owner rule 2026-12-22: a connector keeps ONLY the fields that count in Risk Posture, each with a built-in
rule and a share (the shares of one connector total 100), plus a few show-only fields CAIVA shows nowhere
else. Asset details (OS, maker, model, serial), installed software and CVEs come from CAIVA's own agent and
agentless scans, so connectors no longer bring them. Everything taken out is packed, verbatim, in
asset_fields_archive.py.

One entry per provider: the fields kept at platform_properties.connector_<provider>.data, read from the
vendor's own record (EndpointDevice.raw / ConfigurationItem.raw) by dotted path.

    facet=True    -> an inventory filter and count ("assets by Defender exposure level")
    score={...}   -> a Risk Posture factor in the provider's category, switched on with the
                     default `weight` (its share, 0-100). Admins re-weight or switch it off per tenant.
                     Values the score does not name are shown, not scored, so a vendor that
                     spells a value differently never adds risk by mistake.
    no score      -> show-only: on the connector's page under the asset; an admin may give it a rule.

A missing vendor key leaves the field empty and the factor "not measured" (never "safe").
Personal data (logged-in user names, e-mails) is deliberately not kept.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Dict, List

from .registry import AssetField as F

_SEV4 = {"high": 1.0, "medium": 0.5, "low": 0.2, "informational": 0.0, "none": 0.0}
_YES = {"true": 1.0, "false": 0.0}
_NO = {"false": 1.0, "true": 0.0}

ASSET_FIELDS: Dict[str, List[F]] = {}

# ─── Defender (EDR); chat / e-mail and ticketing: nothing kept ───────────────────────────────────────────
ASSET_FIELDS["defender"] = [
    # CVEs and programs come from CAIVA's own scans; the software export is read only to count end-of-support.
    # Values per https://learn.microsoft.com/en-us/defender-endpoint/api/machine and device-health-api-methods-properties
    F("risk_score", "Defender risk score", "riskScore", "enum", facet=True, score=_SEV4, weight=15),
    F("exposure_level", "Exposure level", "exposureLevel", "enum", facet=True, score=_SEV4, weight=12),
    F("av_status", "Defender Antivirus status", "defenderAvStatus", "enum", facet=True, weight=10,
      score={"disabled": 1.0, "notreporting": 0.6, "notupdated": 0.5, "updated": 0.0}),
    F("health", "Sensor health", "healthStatus", "enum", facet=True, weight=10,
      score={"inactive": 1.0, "nosensordata": 1.0, "nosensordataimpairedcommunication": 1.0,
             "impairedcommunication": 0.5, "active": 0.0}),
    F("av_signatures_current", "AV signatures up to date", "avHealth.avIsSignatureUpToDate", "enum", facet=True,
      score=_NO, weight=8),
    F("onboarding", "Onboarding status", "onboardingStatus", "enum", facet=True, weight=5,
      score={"canbeonboarded": 0.8, "unsupported": 0.5, "insufficientinfo": 0.3, "onboarded": 0.0}),
    F("av_mode", "Antivirus mode (0 active, 1 passive, 2 disabled, 4 EDR block, 5 passive audit)",
      "avHealth.avMode", "enum", facet=True, score={"2": 1.0, "0": 0.0}, weight=5),
    F("excluded", "Excluded from Defender", "isExcluded", "bool", facet=True, score=_YES, weight=5),
    F("end_of_support_programs", "Programs past end of support", "tvm.end_of_support", "number",
      score={"lo": 0, "hi": 5}, weight=5),
    F("config_high_impact_failed", "Failed high-impact configurations", "secure_config.high_impact_failed",
      "number", score={"lo": 0, "hi": 10}, weight=5),
    F("av_engine_current", "AV engine up to date", "avHealth.avIsEngineUpToDate", "enum", facet=True,
      score=_NO, weight=4),
    F("av_platform_current", "AV platform up to date", "avHealth.avIsPlatformUpToDate", "enum", facet=True,
      score=_NO, weight=4),
    F("av_quick_scan_time", "Last quick scan", "avHealth.quickScanTime", "date", score={"older_than_days": 14},
      weight=4),
    F("av_quick_scan_result", "Last quick scan result", "avHealth.quickScanResult", "enum",
      score={"failed": 1.0, "canceled": 0.5, "completed": 0.0}, weight=3),
    F("risky_extensions", "High-risk browser extensions", "browser_extensions.high_risk", "number",
      score={"lo": 0, "hi": 3}, weight=3),
    F("expired_certificates", "Expired certificates", "certificates.expired", "number",
      score={"lo": 0, "hi": 3}, weight=2),
]

# Chat / e-mail and ticketing: nothing kept (owner decision 2026-12-22; ticket priority is IT urgency, not
# security, and the bank uses CAIVA's Help Desk). With no fields these connectors write nothing on assets.
for _p in ("webex", "smtp_email", "mattermost", "msteams", "office365", "rocketchat", "slack", "zoom", "zulip",
           "servicenow", "bmc_remedy", "broadcom_service_desk", "freshservice", "manageengine_sdp", "topdesk",
           "halo_itsm", "jira_service_management"):
    ASSET_FIELDS[_p] = []


# ─── EDR ─────────────────────────────────────────────────────────────────────────────────────────────────
# ─── EDR (owner rule 2026-12-22: Risk Posture fields only; no columns, CVEs or installed software) ───

# POST /devices/entities/devices/v2 host record + Discover GET /discover/combined/applications/v1 verdict counts
ASSET_FIELDS["crowdstrike"] = [
    F("rfm", "Reduced functionality mode", "reduced_functionality_mode", "enum", facet=True, weight=20,
      score={"yes": 1.0, "no": 0.0}),
    F("prevention_applied", "Prevention policy applied", "device_policies.prevention.applied", "bool",
      facet=True, score=_NO, weight=20),
    F("malicious_apps", "Malicious applications (Discover)", "discover.malicious", "number",
      score={"lo": 0, "hi": 1}, weight=20),
    F("suspicious_apps", "Suspicious applications (Discover)", "discover.suspicious", "number",
      score={"lo": 0, "hi": 3}, weight=10),
    F("last_seen", "Last seen", "last_seen", "date", score={"older_than_days": 30}, weight=15),
    F("sensor_update_applied", "Sensor update policy applied", "device_policies.sensor_update.applied", "bool",
      score=_NO, weight=10),
    # absent when the firewall module is not licensed: not measured, never "risky"
    F("firewall_applied", "Firewall policy applied", "device_policies.firewall.applied", "bool", score=_NO, weight=5),
]

# GET /web/api/v2.1/agents agent record (operationalState values: v2.1 swagger, matches the adapter's _DISABLED_STATES)
ASSET_FIELDS["sentinelone"] = [
    F("infected", "Infected", "infected", "bool", facet=True, score=_YES, weight=25),
    F("active_threats", "Active threats", "activeThreats", "number", score={"lo": 0, "hi": 3}, weight=20),
    F("operational_state", "Operational state", "operationalState", "enum", facet=True, weight=15,
      score={"fully_disabled": 1.0, "disabled_error": 1.0, "db_corruption": 1.0, "partially_disabled": 0.5,
             "na": 0.0}),
    F("mitigation_mode", "Mitigation mode", "mitigationMode", "enum", facet=True, weight=12,
      score={"detect": 1.0, "protect": 0.0}),
    F("up_to_date", "Agent up to date", "isUpToDate", "bool", facet=True, score=_NO, weight=8),
    F("last_active", "Last active", "lastActiveDate", "date", score={"older_than_days": 30}, weight=10),
    F("reboot_required", "Reboot required after threat", "threatRebootRequired", "bool", facet=True, score=_YES,
      weight=5),
    F("mitigation_mode_suspicious", "Mitigation mode (suspicious)", "mitigationModeSuspicious", "enum", facet=True,
      weight=5, score={"detect": 1.0, "protect": 0.0}),
    # show only: what the agent needs (reboot, upgrade, permissions); values not published, so not scored
    F("user_actions_needed", "Actions needed", "userActionsNeeded", "list"),
]

# GET /endpoint/v1/endpoints?view=full (developer.sophos.com/assets/specs/endpoint-v1.yaml)
_EDR_SOPHOS_HEALTH = {"bad": 1.0, "suspicious": 0.5, "good": 0.0}
ASSET_FIELDS["sophos_central"] = [
    F("threat_status", "Threat health", "health.threats.status", "enum", facet=True, score=_EDR_SOPHOS_HEALTH,
      weight=30),
    F("health", "Overall health", "health.overall", "enum", facet=True, score=_EDR_SOPHOS_HEALTH, weight=15),
    F("tamper_protection", "Tamper protection", "tamperProtectionEnabled", "bool", facet=True, score=_NO, weight=15),
    F("services_status", "Services health", "health.services.status", "enum", score=_EDR_SOPHOS_HEALTH, weight=10),
    F("encryption", "Disk encryption", "encryption.overallStatus", "enum", facet=True, weight=10,
      score={"notencrypted": 1.0, "suspended": 0.7, "encrypting": 0.3, "encrypted": 0.0}),
    F("protection_package_status", "Protection package status", "packages.protection.status", "enum", facet=True,
      weight=8, score={"unlicensed": 1.0, "unsupported": 0.6, "unassigned": 0.5, "upgradable": 0.3, "assigned": 0.0}),
    F("maintenance_mode", "Maintenance mode", "maintenanceMode.actualState", "bool", facet=True, score=_YES, weight=5),
    F("last_seen", "Last seen", "lastSeenAt", "date", score={"older_than_days": 30}, weight=7),
]

# POST /public_api/v1/endpoints/get_endpoint (operational_status is spelled both ways across vendor docs)
ASSET_FIELDS["cortex_xdr"] = [
    F("operational_status", "Protection status", "operational_status", "enum", facet=True, weight=50,
      score={"unprotected": 1.0, "partially_protected": 0.5, "partially protected": 0.5, "protected": 0.0}),
    F("endpoint_status", "Endpoint status", "endpoint_status", "enum", facet=True, weight=30,
      score={"lost": 1.0, "uninstalled": 1.0, "disconnected": 0.3, "connected": 0.0}),
    F("last_content_update", "Last content update", "last_content_update_time", "date",
      score={"older_than_days": 7}, weight=20),
    # show only: why the endpoint is only partially protected
    F("status_description", "Protection status detail", "operational_status_description"),
]

# POST /appservices/v6/orgs/{org}/devices/_search (Devices API reference enums)
ASSET_FIELDS["carbon_black"] = [
    F("av_status", "AV status", "av_status", "list", weight=20,
      score={"av_bypass": 1.0, "onaccess_scan_disabled": 1.0, "av_deregistered": 0.8, "signature_update_disabled": 0.6,
             "av_not_registered": 0.5, "product_update_disabled": 0.4, "ondemand_scan_disabled": 0.3,
             "av_active": 0.0, "av_registered": 0.0}),
    F("sensor_states", "Sensor states", "sensor_states", "list", weight=20,
      score={"self_protect_disabled": 1.0, "driver_init_error": 1.0, "remgr_init_error": 1.0,
             "db_corruption_detected": 1.0, "sensor_shutdown": 1.0, "sensor_unregistered": 1.0,
             "panics_detected": 0.8, "driver_load_not_granted": 0.8, "full_disk_access_not_granted": 0.8,
             "unsupported_os": 0.7, "loop_detected": 0.6, "driver_init_reboot_required": 0.5,
             "os_version_mismatch": 0.5, "auto_update_disabled": 0.4, "debug_mode_enabled": 0.3,
             "poc_mode_enabled": 0.3, "security_center_optln_disabled": 0.3, "active": 0.0}),
    F("status", "Device status", "status", "enum", facet=True, weight=15,
      score={"bypass": 1.0, "deregistered": 0.8, "pending": 0.5, "registered": 0.0}),
    F("passive_mode", "Passive mode", "passive_mode", "bool", facet=True, score=_YES, weight=15),
    F("sensor_out_of_date", "Sensor out of date", "sensor_out_of_date", "bool", facet=True, score=_YES, weight=10),
    F("last_contact", "Last contact", "last_contact_time", "date", score={"older_than_days": 30}, weight=15),
    # NOT_ENABLED is not scored: the firewall is off wherever it is not licensed
    F("firewall_status", "Host firewall", "host_based_firewall_status", "enum", facet=True, weight=5,
      score={"errors": 1.0, "warning": 0.5, "active": 0.0}),
]

# GET /v3.0/endpointSecurity/endpoints (+ /{agentGuid} details) and CREM asrm/highRiskDevices + vulnerableDevices
# (sp-api-open-v3.0.json enums). componentUpdateStatus is pause|onSchedule|notSupported: the old "outdated" never fired.
_EDR_TREND_PAUSED = {"pause": 1.0, "onschedule": 0.0}
_EDR_TREND_DSA = {"out of date": 1.0, "up to date": 0.0}
ASSET_FIELDS["trend_vision_one"] = [
    F("risk_score", "Device risk score (CREM)", "crem.risk_score", "number", score={"lo": 30, "hi": 90}, weight=20),
    F("exploit_attempts", "Exploit attempts seen (CREM)", "crem.exploit_attempts", "number",
      score={"lo": 0, "hi": 1}, weight=15),
    F("epp_component_version", "Protection components", "eppAgent.componentVersion", "enum", weight=15,
      score={"outdatedversion": 1.0, "latestversion": 0.0, "controlledlatestversion": 0.0}),
    F("edr_sensor_status", "EDR sensor status", "edrSensor.status", "enum", facet=True, weight=10,
      score={"disabled": 1.0, "disabling": 0.8, "enabled": 0.0}),
    F("epp_last_connected", "Protection agent last connected", "eppAgent.lastConnectedDateTime", "date",
      score={"older_than_days": 30}, weight=10),
    F("component_update", "Component update status", "eppAgent.componentUpdateStatus", "enum",
      score=_EDR_TREND_PAUSED, weight=8),
    F("agent_update_status", "Agent update status", "agentUpdateStatus", "enum", facet=True, weight=5,
      score={"disable": 1.0, "pause": 0.6, "onschedule": 0.0}),
    F("dsa_component_update", "Server & Workload component update", "eppAgent.dsaComponentUpdateStatus", "enum",
      score=_EDR_TREND_DSA, weight=5),
    F("edr_monitoring_level", "EDR monitoring level", "edrSensor.edrSettings.monitoringLevel", "enum", weight=5,
      score={"off": 1.0, "cautious": 0.3}),
    F("edr_component_update", "EDR sensor component update", "edrSensor.componentUpdateStatus", "enum",
      score=_EDR_TREND_PAUSED, weight=4),
    F("dsa_agent_update", "Server & Workload agent update", "eppAgent.dsaAgentUpdateStatus", "enum",
      score=_EDR_TREND_DSA, weight=3),
    # show only: Trend's own list of fixes for the endpoint (free text)
    F("recommended_actions", "Recommended actions", "recommendedActions", "list"),
]

# POST /rest/sensors/query sensor record (Query Sensors schema). The old prevention / anti-malware rules used
# disabled/enabled, which the API never sends (it sends ENABLE|DISABLE|... and AM_INSTALLED|AM_UNINSTALLED).
ASSET_FIELDS["cybereason"] = [
    F("prevention_status", "Prevention", "preventionStatus", "enum", facet=True, weight=15,
      score={"disable": 1.0, "uninstall": 1.0, "enable": 0.0}),
    F("service_status", "Anti-malware service", "serviceStatus", "enum", facet=True, weight=15,
      score={"disabled": 1.0, "detect": 0.4, "prevent": 0.0}),
    F("am_status", "Anti-malware installed", "amStatus", "enum", facet=True, weight=10,
      score={"am_uninstalled": 1.0, "am_installed": 0.0}),
    F("ransomware", "Anti-ransomware", "ransomwareStatus", "enum", facet=True, weight=10,
      score={"disabled": 1.0, "detect_only": 0.5, "detect_and_suspend": 0.2, "detect_suspend_prevent": 0.0}),
    F("collection", "Data collection", "collectionStatus", "enum", facet=True, weight=10,
      score={"disabled": 1.0, "suspended": 0.7, "enabled": 0.0}),
    F("outdated", "Sensor outdated", "outdated", "bool", facet=True, score=_YES, weight=10),
    F("anti_exploit", "Anti-exploit", "antiExploitStatus", "enum", facet=True, weight=5,
      score={"disabled": 1.0, "enabled": 0.0}),
    F("powershell_protection", "PowerShell protection", "powerShellStatus", "enum", facet=True, weight=5,
      score={"ps_disabled": 1.0, "ps_enabled": 0.0}),
    F("static_prevent", "Static analysis (prevent)", "staticAnalysisPreventMode", "enum", weight=5,
      score={"disabled": 1.0, "cautious": 0.3, "moderate": 0.0, "aggressive": 0.0}),
    F("policy_compliant", "Policy compliant", "compliance", "bool", facet=True, score=_NO, weight=5),
    F("status", "Sensor status", "status", "enum", facet=True, weight=5,
      score={"stale": 1.0, "online": 0.0, "offline": 0.0}),
    F("av_db_updated", "AV signatures updated", "avDbLastUpdateTime", "date", score={"older_than_days": 7}, weight=5),
]

# network getManagedEndpointDetails (support article 77211-128484)
ASSET_FIELDS["bitdefender_gravityzone"] = [
    F("malware_infected", "Malware detected", "malwareStatus.infected", "bool", facet=True, score=_YES, weight=25),
    F("risk_score", "Risk score", "riskScore.value", "number", score={"lo": 0, "hi": 100}, weight=20),
    F("malware_detected_24h", "Malware detected (24h)", "malwareStatus.detection", "bool", facet=True, score=_YES,
      weight=10),
    F("signature_outdated", "Signatures outdated", "agent.signatureOutdated", "bool", score=_YES, weight=10),
    F("antimalware", "Antimalware module", "modules.antimalware", "bool", score=_NO, weight=7),
    F("product_outdated", "Product outdated", "agent.productOutdated", "bool", score=_YES, weight=5),
    F("policy_applied", "Policy applied", "policy.applied", "bool", score=_NO, weight=5),
    # 0 pending, 1 active, 2 expired; 6 (none / not applicable) is not scored
    F("licensed", "Licence state", "agent.licensed", "enum", facet=True, score={"2": 1.0, "0": 0.5, "1": 0.0},
      weight=5),
    F("signature_update_disabled", "Signature updates disabled", "agent.signatureUpdateDisabled", "bool", score=_YES,
      weight=5),
    F("last_seen", "Last seen", "lastSeen", "date", score={"older_than_days": 30}, weight=5),
    F("product_update_disabled", "Product updates disabled", "agent.productUpdateDisabled", "bool", score=_YES,
      weight=3),
]


# ─── Identity and directories ────────────────────────────────────────────────────────────────────────────
# ─── Identity family (audit/identity.md): risk fields only ───────────────────────────────────────
_ID_ON_OFF = {"off": 1.0, "disabled": 1.0, "on": 0.0, "enabled": 0.0}
_ID_OFF_ON = {"on": 1.0, "enabled": 1.0, "off": 0.0, "disabled": 0.0}
_ID_WSC = {"poor": 1.0, "snoozed": 0.5, "good": 0.0}   # Windows Security Center health words
_ID_DHA = "deviceHealthAttestationState."
_ID_WPS = "windowsProtectionState."
_ID_ED = "entraDevice."
_ID_EV = "endpointVerificationSpecificAttributes."
_ID_SI = "insights."

ASSET_FIELDS["duo"] = [  # GET /admin/v1/endpoints (Duo Desktop health)
    F("disk_encryption", "Disk encryption", "disk_encryption_status", "enum", facet=True, score={"off": 1.0, "on": 0.0},
      weight=30),
    F("os_support", "OS support status", "os_software_status", "enum", facet=True, weight=30,
      score={"end-of-life": 1.0, "out-of-date": 0.5, "up-to-date": 0.0, "supported-up-to-date": 0.0,
             "supported-latest": 0.0}),
    F("firewall", "Firewall", "firewall_status", "enum", facet=True, score={"off": 1.0, "on": 0.0}, weight=20),
    F("password", "Local password set", "password_status", "enum", facet=True, score={"unset": 1.0, "set": 0.0},
      weight=10),
    F("trusted_endpoint", "Trusted endpoint", "trusted_endpoint", "enum", facet=True, score={"no": 0.5, "yes": 0.0},
      weight=10),
]

ASSET_FIELDS["okta"] = [  # GET /api/v1/devices?expand=user (managementStatus lifted off the embedded users)
    F("disk_encryption", "Disk encryption", "profile.diskEncryptionType", "enum", facet=True, weight=35,
      score={"none": 1.0, "user": 0.3, "system_volume": 0.2, "full": 0.0, "all_internal_volumes": 0.0}),
    F("jailbroken", "Jailbroken / rooted", "profile.integrityJailbreak", "bool", facet=True, score=_YES, weight=30),
    F("managed", "Managed by MDM", "managementStatus", "enum", facet=True,
      score={"not_managed": 1.0, "managed": 0.0}, weight=20),
    F("secure_hardware", "Secure hardware (TPM / Secure Enclave)", "profile.secureHardwarePresent", "bool",
      facet=True, score=_NO, weight=15),
]

ASSET_FIELDS["entra"] = [  # Intune managedDevices (+ windowsProtectionState batch) joined to Entra GET /devices
    F("compliance", "Intune compliance", "complianceState", "enum", facet=True, weight=13,
      score={"noncompliant": 1.0, "conflict": 0.6, "error": 0.5, "ingraceperiod": 0.4, "compliant": 0.0}),
    F("encrypted", "Disk encrypted", "isEncrypted", "bool", facet=True, score=_NO, weight=10),
    F("jailbroken", "Jailbroken / rooted", "jailBroken", "enum", facet=True, score={"true": 1.0, "false": 0.0},
      weight=10),
    F("threat_state", "Mobile threat state", "partnerReportedThreatState", "enum", facet=True, weight=7,
      score={"compromised": 1.0, "highseverity": 1.0, "mediumseverity": 0.5, "misconfigured": 0.4,
             "unresponsive": 0.3, "lowseverity": 0.2, "secured": 0.0}),
    F("android_patch", "Android security patch", "androidSecurityPatchLevel", "date",
      score={"older_than_days": 90}, weight=3),
    F("mgmt_cert_expiry", "Management certificate expires", "managementCertificateExpirationDate", "date",
      score={"past": 0.5}, weight=2),
    F("dha_secure_boot", "Secure Boot (health attestation)", _ID_DHA + "secureBoot", "enum", facet=True,
      score=_ID_ON_OFF, weight=6),
    F("dha_code_integrity", "Code integrity", _ID_DHA + "codeIntegrity", "enum", facet=True, score=_ID_ON_OFF,
      weight=4),
    F("dha_boot_debugging", "Boot debugging", _ID_DHA + "bootDebugging", "enum", facet=True, score=_ID_OFF_ON,
      weight=3),
    F("dha_kernel_debugging", "Kernel debugging", _ID_DHA + "operatingSystemKernelDebugging", "enum", facet=True,
      score=_ID_OFF_ON, weight=3),
    F("dha_test_signing", "Test signing allowed", _ID_DHA + "testSigning", "enum", facet=True, score=_ID_OFF_ON,
      weight=3),
    F("av_on", "Defender Antivirus on", _ID_WPS + "malwareProtectionEnabled", "bool", facet=True, score=_NO,
      weight=5),
    F("av_device_state", "Antivirus device health", _ID_WPS + "deviceState", "enum", facet=True, weight=6,
      score={"critical": 1.0, "manualstepspending": 0.6, "rebootpending": 0.4, "fullscanpending": 0.3,
             "offlinescanpending": 0.3, "clean": 0.0}),
    F("av_signatures_overdue", "Antivirus signatures out of date", _ID_WPS + "signatureUpdateOverdue", "bool",
      facet=True, score=_YES, weight=5),
    F("av_full_scan_required", "Full scan required", _ID_WPS + "fullScanRequired", "bool", facet=True, score=_YES,
      weight=3),
    F("av_reboot_required", "Reboot required (antivirus)", _ID_WPS + "rebootRequired", "bool", facet=True,
      score=_YES, weight=2),
    F("av_quick_scan_overdue", "Quick scan overdue", _ID_WPS + "quickScanOverdue", "bool", facet=True, score=_YES,
      weight=2),
    F("entra_managed", "Entra: managed by an MDM", _ID_ED + "isManaged", "bool", facet=True, score=_NO, weight=6),
    F("entra_last_signin", "Entra: last sign-in", _ID_ED + "approximateLastSignInDateTime", "date",
      score={"older_than_days": 30}, weight=5),
    F("entra_compliance_expiry", "Entra: compliance expires", _ID_ED + "complianceExpirationDateTime", "date",
      score={"past": 0.6}, weight=2),
    # show only: company vs personal (BYOD) decides how the device is handled; CAIVA's agent cannot tell
    F("ownership", "Ownership", "managedDeviceOwnerType", "enum", facet=True),
]

ASSET_FIELDS["google_workspace"] = [  # Directory API chromeosdevices + mobiledevices (FULL); Cloud Identity desktops
    F("auto_update_end", "ChromeOS updates end", "autoUpdateThrough", "date", score={"past": 1.0}, weight=14),
    F("boot_mode", "Boot mode", "bootMode", "enum", facet=True, score={"dev": 1.0, "verified": 0.0}, weight=10),
    F("os_compliance", "OS version compliance", "osVersionCompliance", "enum", facet=True, weight=6,
      score={"not_compliant": 0.6, "pending": 0.2, "compliant": 0.0}),
    F("status", "Google device status", "status", "enum", facet=True, score={"delinquent": 0.6, "active": 0.0},
      weight=3),
    # Admin-console words (help "View mobile device details"); the API reference lists no values. "Unresolved" is shown.
    F("compromised", "Rooted / jailbroken", "deviceCompromisedStatus", "enum", facet=True, weight=14,
      score={"compromise detected": 1.0, "compromised": 1.0, "no compromise detected": 0.0,
             "not compromised": 0.0}),
    F("encryption", "Device encryption", "encryptionStatus", "enum", facet=True,
      score={"not encrypted": 1.0, "encrypted": 0.0}, weight=8),
    F("password", "Screen lock password", "devicePasswordStatus", "enum", facet=True, score={"off": 1.0, "on": 0.0},
      weight=5),
    F("unknown_sources", "Apps from unknown sources allowed", "unknownSourcesStatus", "bool", facet=True,
      score=_YES, weight=5),
    F("adb", "USB debugging (ADB) on", "adbStatus", "bool", facet=True, score=_YES, weight=5),
    F("encryption_state", "Disk encryption", "encryptionState", "enum", facet=True,
      score={"not_encrypted": 1.0, "encrypted": 0.0}, weight=8),
    F("ev_av_enabled", "Antivirus enabled", _ID_EV + "additionalSignals.av_enabled", "bool", facet=True, score=_NO,
      weight=7),
    F("ev_firewall", "OS firewall on", _ID_EV + "additionalSignals.is_os_native_firewall_enabled", "bool",
      facet=True, score=_NO, weight=6),
    F("ev_secure_boot", "Secure Boot on", _ID_EV + "additionalSignals.is_secure_boot_enabled", "bool", facet=True,
      score=_NO, weight=4),
    F("safe_browsing", "Chrome Safe Browsing level",
      _ID_EV + "browserAttributes.0.chromeBrowserInfo.safeBrowsingProtectionLevel", "enum", facet=True,
      score={"disabled": 1.0, "standard": 0.0, "enhanced": 0.0}, weight=3),
    F("last_sync_time", "Last Endpoint Verification sync", "lastSyncTime", "date", score={"older_than_days": 30},
      weight=2),
]

ASSET_FIELDS["jumpcloud"] = [  # GET /api/systems + System Insights tables (osquery), joined on system_id
    F("disk_encryption", "Disk encryption on", "fde.active", "bool", facet=True, score=_NO, weight=17),
    F("policy_failed", "Policies failing", "policyStats.failed", "number", score={"lo": 0, "hi": 5}, weight=12),
    F("ssh_root_login", "SSH root login allowed", "allowSshRootLogin", "bool", facet=True, score=_YES, weight=8),
    F("wsc_firewall", "Windows Security Center: firewall", _ID_SI + "windows_security_center.firewall", "enum",
      facet=True, score=_ID_WSC, weight=8),
    F("mac_firewall", "macOS firewall state", _ID_SI + "alf.global_state", "enum", facet=True,
      score={"0": 1.0, "1": 0.0, "2": 0.0}, weight=8),
    F("ssh_password_auth", "SSH password login allowed", "allowSshPasswordAuthentication", "bool", facet=True,
      score=_YES, weight=6),
    F("mfa", "Login MFA allowed", "allowMultiFactorAuthentication", "bool", facet=True, score=_NO, weight=6),
    F("secure_boot", "Secure Boot on", _ID_SI + "secureboot.secure_boot", "enum", facet=True,
      score={"0": 1.0, "1": 0.0}, weight=6),
    F("sip", "System Integrity Protection on", _ID_SI + "sip_enabled", "enum", facet=True,
      score={"0": 1.0, "1": 0.0}, weight=6),
    F("days_since_patch", "Days since the last patch", _ID_SI + "patches.days_since_last", "number",
      score={"lo": 30, "hi": 120}, weight=6),
    F("last_contact", "Last contact", "lastContact", "date", score={"older_than_days": 30}, weight=4),
    F("wsc_autoupdate", "Windows Security Center: automatic updates", _ID_SI + "windows_security_center.autoupdate",
      "enum", facet=True, score=_ID_WSC, weight=4),
    F("wsc_uac", "Windows Security Center: UAC", _ID_SI + "windows_security_center.user_account_control", "enum",
      facet=True, score=_ID_WSC, weight=4),
    F("certificates_expired", "Expired machine certificates", _ID_SI + "certificates_summary.expired", "number",
      score={"lo": 0, "hi": 5}, weight=3),
    F("sharing_internet", "Internet sharing on", _ID_SI + "sharing_preferences.internet_sharing", "enum", facet=True,
      score={"1": 1.0, "0": 0.0}, weight=2),
]

ASSET_FIELDS["freeipa_directory"] = [  # JSON-RPC host_find (all=True) + host_show (has_keytab / has_password)
    F("unconstrained_delegation", "Trusted for delegation (unconstrained)", "ipakrbokasdelegate", "bool", facet=True,
      score=_YES, weight=30),
    F("protocol_transition", "Trusted to authenticate as user (S4U2Self)", "ipakrboktoauthasdelegate", "bool",
      facet=True, score=_YES, weight=25),
    F("preauth_required", "Kerberos pre-authentication required", "ipakrbrequirespreauth", "bool", facet=True,
      score=_NO, weight=15),
    F("enrolled", "Enrolled (has keytab)", "has_keytab", "bool", facet=True, score=_NO, weight=15),
    F("otp_pending", "One-time enrolment password set", "has_password", "bool", facet=True, score=_YES, weight=10),
    F("cert_expiry", "Certificate expires", "valid_not_after", "date", score={"past": 0.5}, weight=5),
    # show only: which sudo rules grant root on this host (IdM policy CAIVA cannot see)
    F("sudo_rules", "Sudo rules", "memberof_sudorule", "list"),
]

# Directory variants read the same devices through the same adapters and count risk the same way (owner decision 5).
ASSET_FIELDS["google_directory"] = list(ASSET_FIELDS["google_workspace"])
ASSET_FIELDS["entra_directory"] = list(ASSET_FIELDS["entra"])
ASSET_FIELDS["okta_directory"] = list(ASSET_FIELDS["okta"])
ASSET_FIELDS["jumpcloud_directory"] = list(ASSET_FIELDS["jumpcloud"])
ASSET_FIELDS["duo_directory"] = list(ASSET_FIELDS["duo"])


# ─── CMDB ────────────────────────────────────────────────────────────────────────────────────────────────
# ─── CMDB ─────────────────────────────────────────────────────────
# Risk Posture fields only (owner rule 22 Dec). sync_runner._apply_ci always writes ci_type / status / owner /
# criticality / environment / location; a key registered here on the vendor path overwrites it with the same value.

# ServiceNow Table API, display values (cmdb_ci_computer and subclasses). The default query reads operational CIs,
# so Retired / Stolen / Absent is retired-but-live.
ASSET_FIELDS["servicenow_cmdb"] = [
    F("install_status", "Install status", "install_status", "enum", facet=True, weight=25,
      score={"retired": 1.0, "stolen": 1.0, "absent": 0.8, "pending repair": 0.3, "in maintenance": 0.2,
             "installed": 0.0}),
    F("last_discovered", "Last discovered", "last_discovered", "date", score={"older_than_days": 30}, weight=20),
    # busines_criticality is ServiceNow's own spelling; absent on cmdb_ci_computer (then "not measured")
    F("criticality", "Business criticality", "busines_criticality", "enum", weight=15,
      score={"1 - most critical": 1.0, "2 - somewhat critical": 0.6, "3 - less critical": 0.3, "4 - not critical": 0.0}),
    F("life_cycle_stage", "Lifecycle stage (CSDM)", "life_cycle_stage", "enum", facet=True, weight=15,
      score={"end of life": 1.0, "operational": 0.0}),
    F("life_cycle_stage_status", "Lifecycle status (CSDM)", "life_cycle_stage_status", "enum", facet=True, weight=15,
      score={"end of support": 1.0, "in use": 0.0}),
    F("warranty_end", "Warranty expires", "warranty_expiration", "date", score={"past": 1}, weight=10),
    F("support_group", "Support group", "support_group", "enum", facet=True),
]

# CA CMDB `nr` common attributes; SDM dates are epoch seconds (score_value parses epoch).
ASSET_FIELDS["broadcom_cmdb"] = [
    F("warranty_end", "Warranty expires", "warranty_end", "date", score={"past": 1}, weight=100),
]

# AR REST entry values of the class form, CDM attribute names. The default filter reads the production dataset
# without MarkAsDeleted, so End of Life / Disposed / Delete is retired-but-live.
ASSET_FIELDS["bmc_helix_cmdb"] = [
    F("lifecycle_status", "Asset lifecycle status", "AssetLifecycleStatus", "enum", weight=45,
      score={"end of life": 1.0, "disposed": 1.0, "delete": 1.0, "return to vendor": 0.8, "down": 0.5,
             "deployed": 0.0}),
    F("last_scan", "Last scan", "LastScanDate", "date", score={"older_than_days": 30}, weight=30),
    F("supported", "Supported", "Supported", "enum", facet=True, score={"no": 1.0, "yes": 0.0}, weight=25),
]

# Lansweeper Data API GraphQL: the paths providers/lansweeper.py asks for in its one request per page.
ASSET_FIELDS["lansweeper"] = [
    F("os_end_of_support", "OS end of support", "recognitionInfo.osMetadata.endOfSupportDate", "date",
      score={"past": 1}, weight=20),
    F("last_patched", "Last patched", "assetCustom.lastPatched", "date", score={"older_than_days": 60}, weight=15),
    F("antivirus_enabled", "Antivirus enabled", "antiviruses.0.enabled", "bool", facet=True, score=_NO, weight=15),
    F("mdm_compromised", "Compromised (AirWatch)", "airWatchDevice.compromisedStatus", "bool", facet=True,
      score=_YES, weight=15),
    F("last_seen", "Last seen by Lansweeper", "assetBasicInfo.lastSeen", "date", score={"older_than_days": 30},
      weight=10),
    F("antivirus_up_to_date", "Antivirus up to date", "antiviruses.0.upToDate", "bool", facet=True, score=_NO,
      weight=10),
    F("model_end_of_support", "Model end of support", "recognitionInfo.modelMetadata.endOfSupportDate", "date",
      score={"past": 1}, weight=5),
    F("warranty_end", "Warranty expires", "assetCustom.warrantyDate", "date", score={"past": 1}, weight=5),
    F("mdm_encrypted", "Encrypted (Intune)", "mobileDeviceManagement.isEncrypted", "bool", facet=True,
      score=_NO, weight=5),
]

# iTop REST core/get output_fields "*+": attributes inside obj["fields"] (datamodel.itop-config-mgmt.xml).
ASSET_FIELDS["itop"] = [
    F("os_end_of_support", "OS end of support", "fields.os_end_of_support", "date", score={"past": 1}, weight=35),
    F("business_criticity", "Business criticality", "fields.business_criticity", "enum", facet=True,
      score={"high": 1.0, "medium": 0.5, "low": 0.0}, weight=20),
    F("model_end_of_support", "Model end of support", "fields.model_end_of_support", "date", score={"past": 1},
      weight=15),
    F("warranty_end", "Warranty expires", "fields.end_of_warranty", "date", score={"past": 1}, weight=15),
    # earliest SoftwareInstance.software_end_of_support of softwares_list (providers/itop.py)
    F("software_eos_first", "Earliest software end of support", "software_eos_first", "date", score={"past": 1},
      weight=15),
]

# Device42 GET /api/1.0/devices/all/ + /api/2.0/hardwares/ model dates joined on hw_model_id.
ASSET_FIELDS["device42"] = [
    # in_service "false" while the device still reports is out-of-service-but-live
    F("in_service", "In service", "in_service", "bool", facet=True, score=_NO, weight=35),
    F("model_end_of_support", "Hardware model end of support", "end_of_support_date", "date", score={"past": 1},
      weight=30),
    F("agent_last_checkin", "Discovery agent last check-in", "agent_last_checkin_date", "date",
      score={"older_than_days": 30}, weight=25),
    F("model_end_of_life", "Hardware model end of life", "end_of_life_date", "date", score={"past": 1}, weight=10),
]

# Freshservice GET /api/v2/assets?include=type_fields (suffix-free type_fields keys) + contract end dates.
ASSET_FIELDS["freshservice_assets"] = [
    F("end_of_life", "End of life", "end_of_life", "date", score={"past": 1}, weight=25),
    F("asset_state", "Asset state", "type_fields.asset_state", "enum", weight=25,
      score={"missing": 1.0, "retired": 1.0, "in use": 0.0}),
    F("impact", "Impact (criticality)", "impact", "enum", score={"high": 1.0, "medium": 0.5, "low": 0.0}, weight=20),
    F("warranty_end", "Warranty expires", "type_fields.warranty_expiry_date", "date", score={"past": 1}, weight=20),
    F("contract_end", "Latest contract end", "contract_latest_end", "date", score={"past": 1}, weight=10),
]

# GLPI GET /Computer + Infocom joined (providers/glpi.py); warranty_end derived like Infocom::getWarrantyExpir.
ASSET_FIELDS["glpi"] = [
    # a decommission date that has passed while the computer still reports = retired-but-live
    F("decommission_date", "Decommission date", "infocom.decommission_date", "date", score={"past": 1}, weight=40),
    F("last_inventory", "Last inventory", "last_inventory_update", "date", score={"older_than_days": 30}, weight=35),
    F("warranty_end", "Warranty expires", "infocom.warranty_end", "date", score={"past": 1}, weight=25),
]

# Snipe-IT GET /api/v1/hardware (AssetsTransformer); dates are {"date"|"datetime", "formatted"}.
ASSET_FIELDS["snipeit"] = [
    # status_meta = status_type (deployable | pending | undeployable | archived) or "deployed" when assigned
    F("status_type", "Status type", "status_label.status_meta", "enum", facet=True, weight=35,
      score={"archived": 1.0, "undeployable": 0.5, "deployed": 0.0, "deployable": 0.0, "pending": 0.0}),
    F("eol", "End of life", "asset_eol_date.date", "date", score={"past": 1}, weight=30),
    F("warranty_end", "Warranty expires", "warranty_expires.date", "date", score={"past": 1}, weight=20),
    F("next_audit", "Next audit due", "next_audit_date.date", "date", score={"past": 1}, weight=15),
]


# ─── External attack surface (EASM) ──────────────────────────────────────────────────────────────────────
# ─── EASM passive sources (easm_source): risk fields only ─────────────────────────────────────────
# Read from the per-name vendor record asset_discovery/services/external_collect.py folds for each source.
# No CVE lists / counts (the collector no longer reads them) and no asset-detail fields.

# CAIVA's own risky-internet-port policy (not a vendor enum): a port list scores its riskiest port.
_EASM_RISKY_PORTS = {
    "23": 1.0, "445": 1.0, "139": 1.0, "3389": 1.0, "5900": 1.0, "2375": 1.0, "10250": 1.0, "2379": 1.0,
    "1433": 1.0, "3306": 1.0, "5432": 1.0, "1521": 1.0, "27017": 1.0, "6379": 1.0, "9200": 1.0, "11211": 1.0,
    "5984": 1.0, "502": 1.0, "102": 1.0, "47808": 1.0, "20000": 1.0,   # ICS: Modbus, S7, BACnet, DNP3
    "135": 0.8, "5985": 0.8, "5986": 0.8, "21": 0.6, "69": 0.6, "161": 0.6, "1883": 0.6, "6443": 0.6, "22": 0.3,
}

# GET /shodan/host/search + /shodan/host/{ip} banners, folded per hostname
ASSET_FIELDS["shodan"] = [
    # tag values as datapedia.shodan.io lists them
    F("tags", "Shodan tags", "tags", "list", weight=40, score={
        "compromised": 1.0, "malware": 1.0, "c2": 1.0, "doublepulsar": 1.0, "ssh-bad-key": 0.8, "ics": 0.8,
        "eol-os": 0.6, "eol-product": 0.6, "database": 0.5, "scanner": 0.5, "open-dir": 0.4, "medical": 0.4,
        "self-signed": 0.3, "proxy": 0.3, "mcp": 0.3}),
    F("ports", "Open ports", "ports", "list", score=_EASM_RISKY_PORTS, weight=25),
    F("cert_expired", "TLS certificate expired", "ssl.cert.expired", "bool", facet=True, score=_YES, weight=20),
    # a version Shodan prefixes with "-" was refused: not named here, so it never scores
    F("ssl_versions", "TLS / SSL versions offered", "ssl_versions", "list", weight=15,
      score={"sslv2": 1.0, "sslv3": 1.0, "tlsv1": 0.5, "tlsv1.1": 0.5}),
]

# POST /v3/global/search/query: host_v1 + webproperty_v1 resources, folded per name
ASSET_FIELDS["censys"] = [
    F("compromises_count", "Compromise indicators", "compromises_count", "number", score={"lo": 0, "hi": 1}, weight=25),
    F("threat_count", "Threats on its services", "threat_count", "number", score={"lo": 0, "hi": 1}, weight=20),
    F("exposures_count", "Exposures", "exposures_count", "number", score={"lo": 0, "hi": 1}, weight=15),
    F("ports", "Open ports", "ports", "list", score=_EASM_RISKY_PORTS, weight=12),
    F("misconfigs_count", "Misconfigurations", "misconfigs_count", "number", score={"lo": 0, "hi": 3}, weight=8),
    # host.services.labels.value (LOGIN_PAGE / OPEN_DIRECTORY / REMOTE_ACCESS scored; DEFAULT_LANDING_PAGE, WAF not)
    F("service_labels", "Service labels", "service_labels", "list", weight=8,
      score={"open_directory": 0.5, "remote_access": 0.4, "login_page": 0.3}),
    F("cert_expiry", "TLS certificate expires", "cert_not_after", "date", score={"past": 1.0}, weight=8),
    F("web_cert_expiry", "Web certificate expires", "web_cert_not_after", "date", score={"past": 1.0}, weight=4),
]

# GET /domain/{d}/ssl: the name's current (newest) certificate. The only risk signal this API gives.
ASSET_FIELDS["securitytrails"] = [
    F("cert_not_after", "TLS certificate expires", "cert_not_after", "date", score={"past": 1.0}, weight=100),
]

# GET /api/v1/domain/{d}/details -> hosts[] (tags / categories / cert date format undocumented: not scored)
ASSET_FIELDS["fullhunt"] = [
    F("ports", "Open ports", "network_ports", "list", score=_EASM_RISKY_PORTS, weight=80),
    F("has_private_ip", "Resolves to a private IP", "has_private_ip", "bool", score=_YES, weight=20),
]

# GET /api/v3/domains/{d}/subdomains (+ the seed's own domain object) -> data[].attributes
ASSET_FIELDS["virustotal"] = [
    F("malicious", "Engines flagging it malicious", "last_analysis_stats.malicious", "number",
      score={"lo": 0, "hi": 1}, weight=45),
    F("suspicious", "Engines flagging it suspicious", "last_analysis_stats.suspicious", "number",
      score={"lo": 0, "hi": 3}, weight=20),
    F("cert_not_after", "HTTPS certificate expires", "last_https_certificate.validity.not_after", "date",
      score={"past": 1.0}, weight=20),
    F("reputation", "Community reputation", "reputation", "number", score={"lo": 0, "hi": -50}, weight=15),
    # show only: explains a malicious count
    F("categories", "Categories (by service)", "categories"),
]

# /indicators/{domain|hostname}/{x}/general (pulse_info) and /malware sections
# Owner to confirm: OTX does not document a pulse as a malicious verdict; low "hi" values limit busy names.
ASSET_FIELDS["otx"] = [
    F("pulse_count", "OTX pulses referencing it", "pulse_info.count", "number", score={"lo": 0, "hi": 3}, weight=70),
    F("malware_count", "Malware samples contacting it", "malware.count", "number", score={"lo": 0, "hi": 5}, weight=30),
    # show only: the pulse names say why it counts
    F("pulses", "Pulses", "pulse_info.pulses", "list"),
]

# GET /api/v1/search/all rows, folded per host (cert.is_valid needs the Business tier)
ASSET_FIELDS["fofa"] = [
    F("ports", "Open ports", "ports", "list", score=_EASM_RISKY_PORTS, weight=45),
    F("cert_not_after", "TLS certificate expires", "cert_not_after", "date", score={"past": 1.0}, weight=35),
    F("cert_is_valid", "TLS certificate valid (FOFA)", "cert_is_valid", "enum", facet=True,
      score={"false": 1.0, "true": 0.0}, weight=20),
]

# GET /api/responses/ documents folded per host + GET /api/host/{name}/ (IoCs)
ASSET_FIELDS["netlas"] = [
    F("ioc_count", "Third-party IoCs naming it", "ioc_count", "number", score={"lo": 0, "hi": 1}, weight=35),
    F("ports", "Open ports", "ports", "list", score=_EASM_RISKY_PORTS, weight=25),
    F("misconfiguration_count", "Misconfigurations (Netlas)", "misconfiguration_count", "number",
      score={"lo": 0, "hi": 3}, weight=20),
    F("cert_expiry", "TLS certificate expires", "cert_not_after", "date", score={"past": 1.0}, weight=20),
    # show only: what the IoC is
    F("ioc_tags", "IoC tags", "ioc_tags", "list"),
]

# GET /api/v1/result/{uuid}/ of the newest scan. verdicts.engines dropped: unused by urlscan since 20 Apr 2022.
ASSET_FIELDS["urlscan"] = [
    # documented range: -100 (legitimate) .. 100 (malicious)
    F("overall_score", "urlscan verdict score", "result_detail.verdicts.overall.score", "number",
      score={"lo": 0, "hi": 100}, weight=60),
    # only "phishing" is a documented category value
    F("verdict_categories", "Verdict categories", "result_detail.verdicts.overall.categories", "list",
      score={"phishing": 1.0}, weight=40),
]


# ─── Pen-test ────────────────────────────────────────────────────────────────────────────────────────────
# ─── Pentest / DAST / bug bounty ──────────────────────────────────────────────────────────────────
# The summary fields are written by sync_runner._exploit_summary from the findings still OPEN on the asset
# (a finding the tool no longer reports open stops counting), with CAIVA's normalised severity word
# (critical|high|medium|low|info, _adapter_kit.finding_severity), so the rules do not depend on vendor spelling.
# exploit_count is not a field: Risk Posture's category factor "confirmed_exploits" already counts it.
_PENTEST_HIGHEST = F("highest_severity", "Highest severity proven", "highest_severity", "enum", facet=True,
                     score={"critical": 1.0, "high": 0.7, "medium": 0.4, "low": 0.1, "info": 0.0})
_PENTEST_CRIT = F("critical_count", "Critical findings", "critical_count", "number", score={"lo": 0, "hi": 3})
_PENTEST_HIGH = F("high_count", "High findings", "high_count", "number", score={"lo": 0, "hi": 5})
_PENTEST_MED = F("medium_count", "Medium findings", "medium_count", "number", score={"lo": 0, "hi": 10})


def _pentest_summary(highest, crit, high, med):
    """The shared open-findings summary with this connector's shares (crit None = the tool has no critical)."""
    out = [replace(_PENTEST_HIGHEST, weight=highest)]
    if crit is not None:
        out.append(replace(_PENTEST_CRIT, weight=crit))
    return out + [replace(_PENTEST_HIGH, weight=high), replace(_PENTEST_MED, weight=med)]


_LATEST = "Latest finding: "

# GET /api/v1/vulnerabilities?q=status:open (100%-confidence rows); criticality is the target's business
# criticality (0 low / 10 normal / 20 high / 30 critical), the same on every finding of that website.
ASSET_FIELDS["acunetix"] = _pentest_summary(35, 25, 20, 10) + [
    F("finding_criticality", _LATEST + "Target criticality", "finding.criticality", "number", weight=10,
      score={"lo": 10, "hi": 30}),
]
# GET /submissions, state triaged / unresolved (P1 critical .. P5 info)
ASSET_FIELDS["bugcrowd"] = _pentest_summary(40, 30, 20, 10)
# GraphQL scans -> scan(id){issues}, certain confidence, high / medium (Burp has no critical)
ASSET_FIELDS["burp_enterprise"] = _pentest_summary(50, None, 35, 15)
# GET /findings, state need_fix / check_fix / wont_fix / carried_over
ASSET_FIELDS["cobalt"] = _pentest_summary(40, 30, 20, 10)
# Core Impact sets no severity; its successful exploit is already the "confirmed_exploits" category factor
ASSET_FIELDS["core_impact"] = []
# GET /v1/reports, state triaged / retesting (severity rating none .. critical)
ASSET_FIELDS["hackerone"] = _pentest_summary(40, 30, 20, 10)
# GET /api/1.0/issues/allissues, confirmed and still present; internet exposure is the website's, same on
# every finding
ASSET_FIELDS["invicti"] = _pentest_summary(35, 25, 15, 10) + [
    F("finding_internet_exposed", _LATEST + "Website internet-exposed", "finding.WebsiteIsInternetExposed", "bool",
      weight=15, score=_YES),
]
# Metasploit sets no severity; an open session is already the "confirmed_exploits" category factor
ASSET_FIELDS["metasploit"] = []
# GraphQL weaknesses_page, has_proof weaknesses of the newest op that covered the host
ASSET_FIELDS["nodezero"] = _pentest_summary(40, 30, 20, 10)


# ─── SIEM ────────────────────────────────────────────────────────────────────────────────────────────────
# ─── SIEM: open alerts / offenses / investigations are the SIEM type's own "alerts" check (telemetry.py);
# these fields add only what the vendor says about the host's own health. ───────────────────────────────

# GET /api/asset_model/assets (property.Weight). Criticality the bank set in QRadar; documented range 0-10.
ASSET_FIELDS["qradar"] = [
    F("weight", "QRadar asset weight (0-10)", "property.Weight", "number", score={"lo": 0, "hi": 10}, weight=100),
]

# GET /api/v1/hosts?include_hosts_metadata=true
ASSET_FIELDS["datadog_siem"] = [
    F("up", "Host reporting metrics", "up", "bool", facet=True, score=_NO, weight=100),
    F("muted", "Muted in Datadog", "is_muted", "bool", facet=True),  # its alerts are silenced
]

# GET /api/endpoint/metadata (Elastic Defend); host_status values = Kibana's documented hostStatuses (updating not scored)
ASSET_FIELDS["elastic_security"] = [
    F("host_status", "Endpoint host status", "host_status", "enum", facet=True, weight=45,
      score={"unenrolled": 1.0, "inactive": 1.0, "offline": 0.7, "unhealthy": 0.6, "healthy": 0.0}),
    F("policy_status", "Endpoint policy status", "metadata.Endpoint.policy.applied.status", "enum", facet=True,
      weight=40, score={"failure": 1.0, "warning": 0.4, "success": 0.0}),
    F("isolated", "Isolated", "metadata.Endpoint.state.isolation", "bool", facet=True, score=_YES, weight=15),
]

# Log Analytics Heartbeat (latest row per Computer) + ProtectionStatus + UpdateSummary.
# UpdateSummary (Update Management) was retired in 2024: on newer workspaces those fields stay "not measured".
ASSET_FIELDS["sentinel"] = [
    F("protection_status", "Antimalware protection", "protection.ProtectionStatus", "enum", facet=True,
      weight=25, score={"no real time protection": 1.0, "signatures out of date": 0.6,
                        "not reporting": 0.5, "real time protection": 0.0}),
    F("last_heartbeat", "Last heartbeat", "TimeGenerated", "date", score={"older_than_days": 7}, weight=20),
    F("critical_updates_missing", "Critical updates missing", "update_summary.CriticalUpdatesMissing", "number",
      score={"lo": 0, "hi": 3}, weight=15),
    F("security_updates_missing", "Security updates missing", "update_summary.SecurityUpdatesMissing", "number",
      score={"lo": 0, "hi": 10}, weight=15),
    F("oldest_missing_security_days", "Oldest missing security update (days)",
      "update_summary.OldestMissingSecurityUpdateInDays", "number", score={"lo": 30, "hi": 180}, weight=15),
    F("restart_pending", "Restart pending", "update_summary.RestartPending", "bool", score=_YES, weight=10),
    # values are not documented (only "No threats detected" in Microsoft's sample), so shown, not scored
    F("threat_status", "Threat status", "protection.ThreatStatus", "enum", facet=True),
]

# GET /api/v1/collectors?filter=installed
ASSET_FIELDS["sumo_logic"] = [
    F("alive", "Collector alive", "alive", "bool", facet=True, score=_NO, weight=100),
]

# GET /api/sidecars; collector_status = node_details.status.status as Graylog's word (graylog2-server Sidecar.Status)
ASSET_FIELDS["graylog"] = [
    F("active", "Sidecar active", "active", "bool", facet=True, score=_NO, weight=55),
    F("collector_status", "Collector status", "collector_status", "enum", facet=True, weight=45,
      score={"failing": 1.0, "stopped": 0.6, "running": 0.0}),
    F("status_message", "Status message", "node_details.status.message"),
]

# | metadata type=hosts (lastTime). The host list is all-time, so a retired host keeps scoring as silent.
ASSET_FIELDS["splunk"] = [
    F("last_event", "Latest event", "last_event", "date", score={"older_than_days": 7}, weight=100),
]

# POST /idr/v1/assets/_search returns only rrn + name; open investigations are the "alerts" check.
ASSET_FIELDS["rapid7_insightidr"] = []

# GET /agents + GET /sca/{agent_id} (the worst policy is "sca"; every policy is summed in sca_summary)
ASSET_FIELDS["wazuh"] = [
    F("agent_status", "Wazuh agent status", "status", "enum", facet=True, weight=35,
      score={"disconnected": 1.0, "never_connected": 0.8, "pending": 0.5, "active": 0.0}),
    F("sca_score", "CIS / SCA score (%) (worst policy)", "sca.score", "number", score={"lo": 100, "hi": 40},
      weight=35),
    F("sca_below_50", "SCA policies scoring under 50%", "sca_summary.below_50", "number", score={"lo": 0, "hi": 2},
      weight=10),
    F("sca_last_scan", "Last SCA scan", "sca.end_scan", "date", score={"older_than_days": 7}, weight=10),
    F("group_config_status", "Group config", "group_config_status", "enum", facet=True, weight=10,
      score={"not synced": 1.0, "synced": 0.0}),
    F("sca_policy", "SCA policy", "sca.name", "enum", facet=True),  # which benchmark the scored % belongs to
]
