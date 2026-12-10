"""What each connector writes onto the asset it reports, and how it counts in Risk Posture.

One entry per provider: the vendor fields kept at
platform_properties.connector_<provider>.data, read from the vendor's own record
(EndpointDevice.raw / ConfigurationItem.raw) by dotted path. Never the whole record.

    facet=True    -> an inventory filter and count ("assets by Defender exposure level")
    column="..."  -> fills that ITAsset column when it is empty (agent / manual values win)
    score={...}   -> a Risk Posture factor in the provider's category, switched on with the
                     default `weight` (0-100). Admins re-weight or switch it off per tenant.
                     Values the score does not name are shown, not scored, so a vendor that
                     spells a value differently never adds risk by mistake.

Vendor keys follow each vendor's API reference. Ones the adapters do not read yet
are only kept when the vendor actually sends them: a missing key leaves the field
empty and the factor "not measured" (never "safe").

Personal data (logged-in user names, e-mails) is deliberately not kept.
"""
from __future__ import annotations

from typing import Dict, List

from .registry import AssetField as F

_SEV4 = {"high": 1.0, "medium": 0.5, "low": 0.2, "informational": 0.0, "none": 0.0}
_YES = {"true": 1.0, "false": 0.0}
_NO = {"false": 1.0, "true": 0.0}

ASSET_FIELDS: Dict[str, List[F]] = {
    # ─── EDR ──────────────────────────────────────────────────────────
    "defender": [
        F("risk_score", "Defender risk score", "riskScore", "enum", facet=True, score=_SEV4, weight=30),
        F("exposure_level", "Exposure level", "exposureLevel", "enum", facet=True, score=_SEV4, weight=25),
        F("av_status", "Defender Antivirus status", "defenderAvStatus", "enum", facet=True, weight=25,
          score={"disabled": 1.0, "notreporting": 0.6, "notupdated": 0.5, "updated": 0.0}),
        F("onboarding", "Onboarding status", "onboardingStatus", "enum", facet=True, weight=15,
          score={"canbeonboarded": 0.8, "unsupported": 0.5, "insufficientinfo": 0.3, "onboarded": 0.0}),
        F("health", "Sensor health", "healthStatus", "enum", facet=True),
        F("device_value", "Device value", "deviceValue", "enum", facet=True),
        F("os_version", "OS version", "osVersion", column="os_version"),
        F("os_build", "OS build", "osBuild"),
        F("os_architecture", "Architecture", "osArchitecture"),
        F("agent_version", "Sensor version", "version"),
        F("device_group", "Device group", "rbacGroupName", "enum", facet=True),
        F("tags", "Tags", "machineTags", "list"),
        F("aad_joined", "Entra ID joined", "isAadJoined", "bool", facet=True),
        F("aad_device_id", "Entra device ID", "aadDeviceId"),
        F("managed_by", "Managed by", "managedBy", "enum", facet=True),
        F("first_seen", "First seen", "firstSeen", "date"),
    ],
    "crowdstrike": [
        F("rfm", "Reduced functionality mode", "reduced_functionality_mode", "enum", facet=True, weight=25,
          score={"yes": 1.0, "no": 0.0}),
        F("prevention_applied", "Prevention policy applied", "device_policies.prevention.applied", "bool",
          facet=True, score=_NO, weight=25),
        F("prevention_policy", "Prevention policy", "device_policies.prevention.policy_id"),
        F("sensor_update_applied", "Sensor update policy applied", "device_policies.sensor_update.applied", "bool",
          score={"false": 0.5, "true": 0.0}, weight=10),
        F("containment", "Containment", "status", "enum", facet=True),
        F("provision_status", "Provisioning", "provision_status", "enum", facet=True),
        F("product_type", "Device type", "product_type_desc", "enum", facet=True),
        F("agent_version", "Sensor version", "agent_version"),
        F("os_build", "OS build", "os_build"),
        F("kernel_version", "Kernel", "kernel_version"),
        F("manufacturer", "Manufacturer", "system_manufacturer", column="manufacturer"),
        F("model", "Model", "system_product_name", column="model"),
        F("chassis", "Chassis", "chassis_type_desc", "enum", facet=True),
        F("domain", "Domain", "machine_domain", "enum", facet=True),
        F("ou", "Organisational unit", "ou", "list"),
        F("site", "Site", "site_name", "enum", facet=True),
        F("tags", "Tags", "tags", "list"),
        F("first_seen", "First seen", "first_seen", "date"),
    ],
    "sentinelone": [
        F("infected", "Infected", "infected", "bool", facet=True, score=_YES, weight=40),
        F("active_threats", "Active threats", "activeThreats", "number", score={"lo": 0, "hi": 5}, weight=30),
        F("mitigation_mode", "Mitigation mode", "mitigationMode", "enum", facet=True, weight=20,
          score={"detect": 0.6, "protect": 0.0}),
        F("up_to_date", "Agent up to date", "isUpToDate", "bool", facet=True, score={"false": 0.5, "true": 0.0}, weight=15),
        F("firewall_enabled", "Firewall enabled", "firewallEnabled", "bool", score={"false": 0.5, "true": 0.0}, weight=10),
        F("operational_state", "Operational state", "operationalState", "enum", facet=True),
        F("agent_version", "Agent version", "agentVersion"),
        F("machine_type", "Machine type", "machineType", "enum", facet=True),
        F("model", "Model", "modelName", column="model"),
        F("domain", "Domain", "domain", "enum", facet=True),
        F("site", "Site", "siteName", "enum", facet=True),
        F("group", "Group", "groupName", "enum", facet=True),
        F("last_scan", "Last full scan", "lastSuccessfulScanDate", "date"),
        F("apps_vulnerability", "Application vulnerability status", "appsVulnerabilityStatus", "enum", facet=True),
    ],
    "sophos_central": [
        F("tamper_protection", "Tamper protection", "tamperProtectionEnabled", "bool", facet=True, score=_NO, weight=25),
        F("threat_status", "Threat health", "health.threats.status", "enum", facet=True, weight=35,
          score={"bad": 1.0, "suspicious": 0.5, "good": 0.0}),
        F("services_status", "Services health", "health.services.status", "enum", weight=15,
          score={"bad": 0.6, "suspicious": 0.3, "good": 0.0}),
        F("type", "Endpoint type", "type", "enum", facet=True),
        F("group", "Group", "group.name", "enum", facet=True),
        F("os_build", "OS build", "os.build"),
        F("lockdown", "Lockdown", "lockdown.status", "enum"),
        F("products", "Assigned products", "assignedProducts", "list"),
    ],
    "cortex_xdr": [
        F("operational_status", "Protection status", "operational_status", "enum", facet=True, weight=30,
          score={"unprotected": 1.0, "partially_protected": 0.5, "protected": 0.0}),
        F("endpoint_type", "Endpoint type", "endpoint_type", "enum", facet=True),
        F("agent_version", "Agent version", "endpoint_version"),
        F("prevention_policy", "Prevention policy", "assigned_prevention_policy", "enum", facet=True),
        F("group", "Group", "group_name", "enum", facet=True),
        F("domain", "Domain", "domain", "enum", facet=True),
        F("content_version", "Content version", "content_version"),
        F("first_seen", "First seen", "first_seen", "date"),
    ],
    "carbon_black": [
        F("vulnerability_severity", "Vulnerability severity", "vulnerability_severity", "enum", facet=True, weight=25,
          score={"critical": 1.0, "important": 0.7, "moderate": 0.4, "low": 0.1}),
        F("vulnerability_score", "Vulnerability score", "vulnerability_score", "number"),
        F("passive_mode", "Passive mode", "passive_mode", "bool", facet=True, score=_YES, weight=20),
        F("sensor_out_of_date", "Sensor out of date", "sensor_out_of_date", "bool", facet=True,
          score={"true": 0.5, "false": 0.0}, weight=15),
        F("policy", "Policy", "policy_name", "enum", facet=True),
        F("target_priority", "Target priority", "target_priority", "enum", facet=True),
        F("sensor_version", "Sensor version", "sensor_version"),
        F("deployment_type", "Deployment type", "deployment_type", "enum", facet=True),
        F("virtual_machine", "Virtual machine", "virtual_machine", "bool"),
    ],
    "trend_vision_one": [
        F("edr_sensor_status", "EDR sensor status", "edrSensor.status", "enum", facet=True, weight=20,
          score={"disabled": 0.7, "enabled": 0.0}),
        F("component_update", "Component update status", "eppAgent.componentUpdateStatus", "enum", weight=15,
          score={"outdated": 0.5}),
        F("type", "Endpoint type", "type", "enum", facet=True),
        F("os_version", "OS version", "osVersion", column="os_version"),
        F("os_platform", "OS platform", "osPlatform", "enum", facet=True),
        F("security_policy", "Security policy", "securityPolicy", "enum", facet=True),
        F("agent_version", "Agent version", "eppAgent.version"),
        F("endpoint_group", "Endpoint group", "eppAgent.endpointGroup", "enum", facet=True),
    ],
    "cybereason": [
        F("prevention_status", "Prevention", "preventionStatus", "enum", facet=True, weight=20,
          score={"disabled": 0.7, "enabled": 0.0}),
        F("am_status", "Anti-malware", "amStatus", "enum", facet=True, weight=20, score={"disabled": 0.7}),
        F("agent_version", "Sensor version", "version"),
        F("policy", "Policy", "policyName", "enum", facet=True),
        F("group", "Group", "groupName", "enum", facet=True),
        F("site", "Site", "siteName", "enum", facet=True),
        F("model", "Model", "deviceModel", column="model"),
        F("serial", "Serial number", "serialNumber", column="serial_number"),
    ],
    "bitdefender_gravityzone": [
        F("malware_infected", "Malware detected", "malwareStatus.infected", "bool", facet=True, score=_YES, weight=40),
        F("risk_score", "Risk score", "riskScore.value", "number", score={"lo": 0, "hi": 100}, weight=25),
        F("signature_outdated", "Signatures outdated", "agent.signatureOutdated", "bool", score={"true": 0.5, "false": 0.0}, weight=15),
        F("product_outdated", "Product outdated", "agent.productOutdated", "bool", score={"true": 0.4, "false": 0.0}, weight=10),
        F("policy", "Policy", "policy.name", "enum", facet=True),
        F("policy_applied", "Policy applied", "policy.applied", "bool", score={"false": 0.5, "true": 0.0}, weight=10),
        F("agent_version", "Agent version", "agent.productVersion"),
        F("machine_type", "Machine type", "machineType", "enum", facet=True),
        F("last_scan", "Last scan", "lastSuccessfulScan.date", "date"),
    ],

    # ─── CMDB ─────────────────────────────────────────────────────────
    # The CI's class / status / owner / criticality / environment / location are always kept.
    # These are the extra vendor fields.
    "servicenow_cmdb": [
        F("install_status", "Install status", "install_status", "enum", facet=True),
        F("warranty_end", "Warranty expires", "warranty_expiration", "date", score={"past": 0.5}, weight=10),
        F("support_group", "Support group", "support_group", "enum", facet=True),
        F("assignment_group", "Assignment group", "assignment_group", "enum", facet=True),
        F("department", "Department", "department", "enum", facet=True),
        F("virtual", "Virtual", "virtual", "bool", facet=True),
        F("last_discovered", "Last discovered", "last_discovered", "date"),
    ],
    "broadcom_cmdb": [
        F("family", "Family", "family", "enum", facet=True),
    ],
    "bmc_helix_cmdb": [
        F("company", "Company", "Company", "enum", facet=True),
        F("category", "Category", "Category", "enum", facet=True),
        F("primary_capability", "Primary capability", "PrimaryCapability", "enum", facet=True),
        F("virtual", "Virtual", "isVirtual", "enum", facet=True),
        F("supported", "Supported", "Supported", "enum", facet=True, score={"no": 0.6, "yes": 0.0}, weight=10),
        F("priority", "Priority", "Priority", "enum", facet=True),
        F("last_scan", "Last scan", "LastScanDate", "date"),
    ],
    "lansweeper": [  # the GraphQL `fields` list asks for exactly these (providers/lansweeper.py)
        F("warranty_end", "Warranty expires", "assetCustom.warrantyDate", "date", score={"past": 0.5}, weight=10),
        F("purchased", "Purchased", "assetCustom.purchaseDate", "date"),
        F("department", "Department", "assetCustom.department", "enum", facet=True),
        F("domain", "Domain", "assetBasicInfo.domain", "enum", facet=True),
        F("first_seen", "First seen", "assetBasicInfo.firstSeen", "date"),
        F("last_seen", "Last seen by Lansweeper", "assetBasicInfo.lastSeen", "date"),
    ],
    "itop": [  # requested by name in output_fields (providers/itop.py), inside obj["fields"]
        F("warranty_end", "Warranty expires", "fields.end_of_warranty", "date", score={"past": 0.5}, weight=10),
        F("purchased", "Purchased", "fields.purchase_date", "date"),
        F("in_production_since", "In production since", "fields.move2production", "date"),
        F("asset_number", "Asset number", "fields.asset_number"),
        F("business_criticity", "Business criticality", "fields.business_criticity", "enum", facet=True),
        F("cpu", "CPU", "fields.cpu"),
        F("ram", "RAM", "fields.ram"),
    ],
    "device42": [
        F("asset_no", "Asset number", "asset_no"),
        F("virtual_subtype", "Virtualisation", "virtual_subtype", "enum", facet=True),
        F("cpu_count", "CPUs", "cpucount", "number"),
        F("ram", "RAM", "ram", "number"),
        F("os_architecture", "Architecture", "osarch"),
        F("tags", "Tags", "tags", "list"),
        F("last_updated", "Last updated", "last_updated", "date"),
    ],
    "freshservice_assets": [
        F("end_of_life", "End of life", "end_of_life", "date", score={"past": 0.7}, weight=15),
        F("usage_type", "Usage", "usage_type", "enum", facet=True),
        F("asset_tag", "Asset tag", "asset_tag"),
    ],
    "glpi": [
        F("inventory_number", "Inventory number", "otherserial"),
        F("dynamic", "Inventoried automatically", "is_dynamic", "bool", facet=True),
        F("last_inventory", "Last inventory", "last_inventory_update", "date"),
        F("last_boot", "Last boot", "last_boot", "date"),
        F("entity", "Entity", "entities_id", "enum", facet=True),
    ],
    "snipeit": [
        F("warranty_end", "Warranty expires", "warranty_expires.date", "date", score={"past": 0.5}, weight=10),
        F("eol", "End of life", "asset_eol_date.date", "date", score={"past": 0.7}, weight=15),
        F("next_audit", "Next audit due", "next_audit_date.date", "date", score={"past": 0.3}, weight=5),
        F("company", "Company", "company.name", "enum", facet=True),
        F("supplier", "Supplier", "supplier.name", "enum", facet=True),
        F("purchase_date", "Purchased", "purchase_date.date", "date"),
        F("asset_tag", "Asset tag", "asset_tag"),
    ],
    # ─── SIEM / identity / MDM device lists ──────────────────────────
    "wazuh": [  # GET /agents + GET /sca/{agent_id} (worst policy)
        F("agent_status", "Wazuh agent status", "status", "enum", facet=True, weight=30,
          score={"disconnected": 1.0, "never_connected": 0.8, "pending": 0.5, "active": 0.0}),
        F("sca_score", "CIS / SCA score (%)", "sca.score", "number", weight=40, score={"lo": 100, "hi": 40}),
        F("sca_policy", "SCA policy", "sca.name", "enum", facet=True),
        F("sca_failed", "SCA checks failed", "sca.fail", "number"),
        F("os_version", "OS version", "os.version", column="os_version"),
        F("platform", "Platform", "os.platform", "enum", facet=True),
        F("agent_version", "Agent version", "version"),
        F("groups", "Groups", "group", "list"),
        F("node", "Manager node", "node_name", "enum", facet=True),
        F("registered", "Registered", "dateAdd", "date"),
    ],
    "entra": [  # Intune GET /deviceManagement/managedDevices
        F("compliance", "Intune compliance", "complianceState", "enum", facet=True, weight=40,
          score={"noncompliant": 1.0, "conflict": 0.6, "error": 0.5, "ingraceperiod": 0.4, "compliant": 0.0}),
        F("encrypted", "Disk encrypted", "isEncrypted", "bool", facet=True, score=_NO, weight=30),
        F("jailbroken", "Jailbroken / rooted", "jailBroken", "enum", facet=True, weight=30,
          score={"true": 1.0, "false": 0.0}),
        F("threat_state", "Mobile threat state", "partnerReportedThreatState", "enum", facet=True, weight=25,
          score={"compromised": 1.0, "highseverity": 1.0, "mediumseverity": 0.5, "misconfigured": 0.4,
                 "unresponsive": 0.3, "lowseverity": 0.2, "secured": 0.0}),
        F("ownership", "Ownership", "managedDeviceOwnerType", "enum", facet=True),
        F("management_agent", "Managed by", "managementAgent", "enum", facet=True),
        F("enrollment", "Enrollment type", "deviceEnrollmentType", "enum", facet=True),
        F("os_version", "OS version", "osVersion", column="os_version"),
        F("manufacturer", "Manufacturer", "manufacturer", column="manufacturer"),
        F("model", "Model", "model", column="model"),
        F("supervised", "Supervised", "isSupervised", "bool"),
        F("aad_device_id", "Entra device ID", "azureADDeviceId"),
        F("last_sync", "Last Intune check-in", "lastSyncDateTime", "date"),
    ],
    "jumpcloud": [  # GET /api/systems
        F("disk_encryption", "Disk encryption on", "fde.active", "bool", facet=True, score=_NO, weight=30),
        F("agent_active", "Agent connected", "active", "bool", facet=True),
        F("mfa", "Login MFA allowed", "allowMultiFactorAuthentication", "bool", facet=True),
        F("os", "OS", "os", "enum", facet=True),
        F("os_version", "OS version", "version", column="os_version"),
        F("arch", "Architecture", "arch"),
        F("agent_version", "Agent version", "agentVersion"),
        F("last_contact", "Last contact", "lastContact", "date"),
    ],
    "okta": [  # GET /api/v1/devices
        F("status", "Okta device status", "status", "enum", facet=True),
        F("platform", "Platform", "profile.platform", "enum", facet=True),
        F("disk_encryption", "Disk encryption", "profile.diskEncryptionType", "enum", facet=True, weight=30,
          score={"none": 1.0, "user": 0.3, "system_volume": 0.2, "full": 0.0, "all_internal_volumes": 0.0}),
        F("secure_hardware", "Secure hardware (TPM / Secure Enclave)", "profile.secureHardwarePresent", "bool",
          facet=True, score=_NO, weight=10),
        F("registered", "Registered with Okta Verify", "profile.registered", "bool", facet=True),
        F("os_version", "OS version", "profile.osVersion", column="os_version"),
        F("manufacturer", "Manufacturer", "profile.manufacturer", column="manufacturer"),
        F("model", "Model", "profile.model", column="model"),
    ],
}

# ─── Collaboration room / desk devices (collab connectors; a missing device scope never fails the sync) ───
ASSET_FIELDS["webex"] = [  # Control Hub GET /v1/devices
    F("connection_status", "Webex connection status", "connectionStatus", "enum", facet=True, weight=15,
      score={"disconnected": 1.0, "offline_expired": 1.0, "connected_with_issues": 0.5, "connected": 0.0}),
    F("product", "Product", "product", "enum", facet=True, column="model"),
    F("type", "Product type", "type", "enum", facet=True),
    F("software", "Software", "software"),
    F("upgrade_channel", "Upgrade channel", "upgradeChannel", "enum", facet=True),
    F("error_codes", "Error codes", "errorCodes", "list"),
    F("managed_by", "Managed by", "managedBy", "enum", facet=True),
    F("device_platform", "Device platform", "devicePlatform", "enum", facet=True),
    F("active_interface", "Network interface", "activeInterface", "enum", facet=True),
    F("planned_maintenance", "Maintenance mode", "plannedMaintenance", "enum", facet=True),
    F("capabilities", "Capabilities", "capabilities", "list"),
    F("workspace_id", "Workspace ID", "workspaceId"),
    F("location_id", "Location ID", "locationId"),
    F("tags", "Tags", "tags", "list"),
    F("registered", "Registered", "created", "date"),
    F("first_seen", "First seen", "firstSeen", "date"),
    F("last_seen", "Last status post", "lastSeen", "date"),
]
ASSET_FIELDS["zoom"] = [  # Zoom Rooms GET /v2/rooms/{roomId}/devices
    F("status", "Zoom Rooms device status", "status", "enum", facet=True, weight=15,
      score={"offline": 1.0, "online": 0.0}),
    F("device_type", "Device type", "device_type", "enum", facet=True),
    F("room", "Zoom Room", "room_name", "enum", facet=True),
    F("app_version", "Zoom Rooms app version", "app_version"),
    F("device_system", "Operating system", "device_system"),
    F("firmware", "Firmware", "device_firmware"),
    F("manufacturer", "Manufacturer", "device_manufacturer", column="manufacturer"),
    F("model", "Model", "device_model", column="model"),
    F("mac_addresses", "MAC addresses", "device_mac_addresses", "list"),
]
# Intune managed devices read through the Office 365 app registration: the same Graph record as Entra.
# The extra Intune fields below are documented on managedDevice (Graph v1.0); phone number, IMEI / MEID /
# ICCID and the user's name / UPN / e-mail are left out as personal data.
ASSET_FIELDS["office365"] = ASSET_FIELDS["entra"] + [
    F("management_state", "Management state", "managementState", "enum", facet=True),
    F("registration_state", "Registration state", "deviceRegistrationState", "enum", facet=True),
    F("category", "Device category", "deviceCategoryDisplayName", "enum", facet=True),
    F("exchange_access", "Exchange access state", "exchangeAccessState", "enum", facet=True),
    F("aad_registered", "Entra registered", "azureADRegistered", "bool", facet=True),
    F("managed_device_name", "Managed device name", "managedDeviceName"),
    F("wifi_mac", "Wi-Fi MAC", "wiFiMacAddress"),
    F("ethernet_mac", "Ethernet MAC", "ethernetMacAddress"),
    F("android_patch_level", "Android security patch level", "androidSecurityPatchLevel"),
    F("storage_total", "Storage (bytes)", "totalStorageSpaceInBytes", "number"),
    F("storage_free", "Free storage (bytes)", "freeStorageSpaceInBytes", "number"),
    F("memory", "Memory (bytes)", "physicalMemoryInBytes", "number"),
    F("enrolled", "Enrolled", "enrolledDateTime", "date"),
    F("compliance_grace_end", "Compliance grace period ends", "complianceGracePeriodExpirationDateTime", "date"),
    F("mgmt_cert_expiry", "Management certificate expires", "managementCertificateExpirationDate", "date"),
]

# QRadar asset model (GET /api/asset_model/assets), flattened by providers/qradar.py. Not scored: the
# vulnerability count is QRadar's own scanner view, already the vuln dimension.
ASSET_FIELDS["qradar"] = [
    F("vulnerability_count", "QRadar vulnerabilities", "vulnerability_count", "number"),
    F("risk_score_sum", "QRadar risk score (sum)", "risk_score_sum", "number"),
    F("asset_type", "QRadar asset type", "asset_type", "enum", facet=True),
    F("unified_name", "QRadar name", "unified_name"),
]

# ─── Pentest / DAST / bug bounty: confirmed exploits, summed per asset by the sync runner ─────────
# Not scored here: Risk Posture already counts confirmed exploits from the sync history ("pentest" category).
_PENTEST = [
    F("exploit_count", "Confirmed exploits", "exploit_count", "number"),
    F("last_exploited", "Last confirmed", "last_exploited", "date"),
    F("cves", "CVEs exploited", "cves", "list"),
    F("exploits", "Exploits / findings", "exploits", "list"),
]
for _p in ("metasploit", "core_impact", "nodezero", "acunetix", "burp_enterprise", "invicti",
           "bugcrowd", "hackerone", "cobalt"):
    ASSET_FIELDS[_p] = list(_PENTEST)
