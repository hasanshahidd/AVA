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

# ─── EASM passive sources: what each says about an internet-facing name ───────────────────────────
# Read from the per-name vendor record the collector keeps (asset_discovery/services/external_collect.py),
# written on the asset by the discovery resolver together with everything the vendor sent about the
# name (write_section raw=). Shodan, Censys and FOFA records are folded per name from their banners /
# host resource / rows under the vendor's own key names. SecurityTrails and FullHunt are not listed:
# the subdomain endpoints the collector calls return names only. Unix-epoch dates (VirusTotal) are
# left to the full record: a date field here must be ISO.
# Scored only on what the vendor documents as a risk: engines calling it malicious (VirusTotal), CVEs
# the vendor names on its services, an expired certificate. The EASM category is off by default in
# Risk Posture (risk_posture/telemetry.py), so these count once a tenant switches it on.
ASSET_FIELDS.update({
    "shodan": [  # GET /shodan/host/search matches, folded per hostname
        F("vuln_count", "Known CVEs (Shodan)", "vuln_count", "number", score={"lo": 0, "hi": 1}, weight=30),
        F("vulns", "CVEs", "vulns", "list"),
        F("cert_expired", "TLS certificate expired", "ssl.cert.expired", "bool", facet=True, score=_YES, weight=20),
        F("cert_expires", "TLS certificate expires", "ssl.cert.expires"),
        F("ports", "Open ports", "ports", "list"),
        F("services", "Services (port/transport product version)", "services", "list"),
        F("ip", "IP address", "ip_str"),
        F("org", "Organisation", "org", "enum", facet=True),
        F("isp", "ISP", "isp", "enum", facet=True),
        F("asn", "ASN", "asn", "enum", facet=True),
        F("os", "Operating system", "os", "enum", facet=True),
        F("country", "Country", "location.country_name", "enum", facet=True),
        F("country_code", "Country code", "location.country_code"),
        F("city", "City", "location.city"),
        F("hostnames", "Host names", "hostnames", "list"),
        F("domains", "Domains", "domains", "list"),
        F("cpes", "CPEs", "cpe23", "list"),
        F("tags", "Tags", "tags", "list"),
        F("cert_issuer", "TLS certificate issuer", "ssl.cert.issuer.O"),
        F("last_update", "Last seen by Shodan", "last_update", "date"),
    ],
    "censys": [  # POST /v3/global/search/query -> hits[].host_v1.resource
        F("vuln_count", "Known CVEs (Censys)", "vuln_count", "number", score={"lo": 0, "hi": 1}, weight=30),
        F("vulns", "CVEs", "vulns", "list"),
        F("cert_expiry", "TLS certificate expires", "cert_not_after", "date", score={"past": 1.0}, weight=20),
        F("ports", "Open ports", "ports", "list"),
        F("services", "Services (port/transport protocol product)", "services", "list"),
        F("ip", "IP address", "ip"),
        F("service_count", "Service count", "service_count", "number"),
        F("cpes", "Software CPEs", "cpes", "list"),
        F("service_labels", "Service labels", "service_labels", "list"),
        F("threats", "Threats on its services", "threats", "list"),
        F("os", "Operating system", "operating_system.product", "enum", facet=True),
        F("os_vendor", "OS vendor", "operating_system.vendor", "enum", facet=True),
        F("asn", "ASN", "autonomous_system.asn"),
        F("as_name", "Autonomous system", "autonomous_system.name", "enum", facet=True),
        F("as_description", "AS description", "autonomous_system.description"),
        F("bgp_prefix", "BGP prefix", "autonomous_system.bgp_prefix"),
        F("as_country", "AS country", "autonomous_system.country_code", "enum", facet=True),
        F("country", "Country", "location.country", "enum", facet=True),
        F("country_code", "Country code", "location.country_code"),
        F("continent", "Continent", "location.continent", "enum", facet=True),
        F("city", "City", "location.city"),
        F("timezone", "Time zone", "location.timezone"),
        F("labels", "Labels", "labels", "list"),
    ],
    "virustotal": [  # GET /api/v3/domains/{d}/subdomains -> data[].attributes
        F("malicious", "Engines flagging it malicious", "last_analysis_stats.malicious", "number",
          score={"lo": 0, "hi": 1}, weight=40),
        F("suspicious", "Engines flagging it suspicious", "last_analysis_stats.suspicious", "number"),
        F("harmless", "Engines calling it harmless", "last_analysis_stats.harmless", "number"),
        F("undetected", "Engines with no verdict", "last_analysis_stats.undetected", "number"),
        F("timeout", "Engines timed out", "last_analysis_stats.timeout", "number"),
        F("reputation", "Community reputation", "reputation", "number"),
        F("malicious_votes", "Community malicious votes", "total_votes.malicious", "number"),
        F("harmless_votes", "Community harmless votes", "total_votes.harmless", "number"),
        F("categories", "Categories (by service)", "categories"),
        F("registrar", "Registrar", "registrar", "enum", facet=True),
        F("tld", "TLD", "tld", "enum", facet=True),
        F("tags", "Tags", "tags", "list"),
        F("jarm", "JARM fingerprint", "jarm"),
        F("cert_issuer", "HTTPS certificate issuer", "last_https_certificate.issuer.O"),
        F("cert_subject", "HTTPS certificate subject", "last_https_certificate.subject.CN"),
        F("cert_not_before", "HTTPS certificate valid from", "last_https_certificate.validity.not_before", "date"),
        F("cert_not_after", "HTTPS certificate expires", "last_https_certificate.validity.not_after", "date"),
    ],
    "otx": [  # passive_dns[] per hostname; pulse_info from /indicators/domain/{seed}/general (seed only)
        # Not scored: OTX's API docs describe a pulse as a threat-intel collection that names the
        # indicator, not as a malicious verdict (a targeted or popular name is referenced too).
        F("pulse_count", "OTX pulses referencing it", "pulse_info.count", "number"),
        F("pulses", "Pulses", "pulse_info.pulses", "list"),
        F("validation", "OTX validation (allow-lists)", "validation", "list"),
        F("false_positive", "OTX false-positive reports", "false_positive", "list"),
        F("alexa", "Alexa", "alexa"),
        F("address", "Resolves to", "address"),
        F("record_type", "Record type", "record_type", "enum", facet=True),
        F("asn", "ASN", "asn", "enum", facet=True),
        F("country", "Country", "flag_title", "enum", facet=True),
        F("first_seen", "First seen (passive DNS)", "first", "date"),
        F("last_seen", "Last seen (passive DNS)", "last", "date"),
    ],
    "fofa": [  # GET /api/v1/search/all rows, folded per host
        F("ports", "Open ports", "ports", "list"),
        F("protocols", "Protocols", "protocols", "list"),
        F("ip", "IP address", "ip"),
        F("country", "Country", "country_name", "enum", facet=True),
        F("as_number", "ASN", "as_number"),
        F("as_organization", "AS organisation", "as_organization", "enum", facet=True),
        F("server", "Server header", "server", "enum", facet=True),
        F("title", "Page title", "title"),
        F("host", "FOFA host", "host"),
    ],
    "netlas": [  # GET /api/domains/ -> items[].data
        F("a", "A records", "a", "list"),
        F("aaaa", "AAAA records", "aaaa", "list"),
        F("cname", "CNAME", "cname", "list"),
        F("mx", "MX", "mx", "list"),
        F("ns", "NS", "ns", "list"),
        F("txt", "TXT records", "txt", "list"),
        F("domain", "Domain", "domain"),
        F("zone", "Zone", "zone", "enum", facet=True),
        F("level", "Domain level", "level", "number"),
        F("last_updated", "Last updated by Netlas", "@timestamp", "date"),
    ],
    "urlscan": [  # GET /api/v1/search -> results[] (newest scan of the name)
        # Not scored: urlscan documents verdicts.malicious as "a verdict exists", not "is malicious".
        F("verdict_malicious", "urlscan verdict present", "verdicts.malicious", "bool", facet=True),
        F("verdict_score", "urlscan verdict score (-100..100)", "verdicts.score", "number"),
        F("ip", "IP address", "page.ip"),
        F("country", "Country", "page.country", "enum", facet=True),
        F("server", "Server", "page.server", "enum", facet=True),
        F("asn", "ASN", "page.asn"),
        F("asn_name", "AS name", "page.asnname", "enum", facet=True),
        F("status", "HTTP status", "page.status", "enum", facet=True),
        F("title", "Page title", "page.title"),
        F("tls_issuer", "TLS issuer", "page.tlsIssuer", "enum", facet=True),
        F("tls_valid_days", "TLS validity (days)", "page.tlsValidDays", "number"),
        F("tls_age_days", "TLS certificate age (days)", "page.tlsAgeDays", "number"),
        F("umbrella_rank", "Umbrella rank", "page.umbrellaRank", "number"),
        F("mime_type", "MIME type", "page.mimeType", "enum", facet=True),
        F("redirected", "Redirected", "page.redirected", "enum", facet=True),
        F("ptr", "Reverse DNS", "page.ptr"),
        F("uniq_ips", "IPs contacted", "stats.uniqIPs", "number"),
        F("uniq_countries", "Countries contacted", "stats.uniqCountries", "number"),
        F("requests", "Requests made", "stats.requests", "number"),
        F("data_length", "Bytes loaded", "stats.dataLength", "number"),
        F("visibility", "Scan visibility", "task.visibility", "enum", facet=True),
        F("last_scan", "Last scanned", "task.time", "date"),
    ],
})
