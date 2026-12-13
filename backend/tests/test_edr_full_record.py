"""EDR connectors keep the vendor's whole device record: for each of the 9 EDRs a record in the
vendor's documented shape goes through the adapter's own device mapper, and then
  * every registered asset field (asset_fields.py) resolves from it (template paths match the shape),
  * all_fields (flatten_record) keeps fields the template does not name,
  * personal data (logged-on users, people, e-mails) and sensor secrets never reach the asset.
No network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-edr-full-record")

import pytest

from grc.modules.connectors.providers import (bitdefender_gravityzone, carbon_black, cortex_xdr, crowdstrike,
                                               cybereason, defender, sentinelone, sophos_central, trend_vision_one)
from grc.modules.connectors.registry import PROVIDER_REGISTRY
from grc.services.connector_asset import flatten_record, pick_fields

T = "2026-12-01T10:00:00Z"

DEFENDER = {  # GET /api/machines
    "id": "m1", "computerDnsName": "ws1.bank.local", "firstSeen": T, "lastSeen": T, "osPlatform": "Windows11",
    "osVersion": "10.0", "osProcessor": "x64", "version": "22H2", "agentVersion": "10.8845.22631.1", "lastIpAddress": "10.0.0.1",
    "lastExternalIpAddress": "203.0.113.1", "osBuild": 22631, "osArchitecture": "64-bit", "healthStatus": "Active",
    "rbacGroupId": 7, "rbacGroupName": "Finance", "riskScore": "High", "exposureLevel": "Medium",
    "isAadJoined": True, "aadDeviceId": "aad-1", "machineTags": ["pci"], "defenderAvStatus": "Updated",
    "onboardingStatus": "Onboarded", "managedBy": "Intune", "managedByStatus": "Success", "deviceValue": "High",
    "isExcluded": False, "exclusionReason": "NotExcluded",
    "ipAddresses": [{"ipAddress": "10.0.0.1", "macAddress": "00155D000001", "type": "Ethernet",
                     "operationalStatus": "Up"}],
    "vmMetadata": {"vmId": "vm-1", "cloudResourceId": "/subscriptions/s/vm", "subscriptionId": "s",
                   "hypervisorId": "hv"},
    "loggedOnUsers": [{"accountName": "bob"}],
}
CROWDSTRIKE = {  # POST /devices/entities/devices/v2
    "device_id": "d1", "cid": "c1", "hostname": "ws2", "first_seen": T, "last_seen": T, "modified_timestamp": T,
    "last_reboot": T, "agent_version": "7.10", "platform_name": "Windows", "os_version": "Windows 11",
    "os_product_name": "Windows 11 Enterprise", "os_build": "22631", "major_version": "10", "minor_version": "0",
    "service_pack_major": "0", "kernel_version": "10.0.22631", "bios_manufacturer": "Dell Inc.",
    "bios_version": "1.2.3", "cpu_vendor": "0", "system_manufacturer": "Dell Inc.", "system_product_name": "Latitude",
    "chassis_type_desc": "Laptop", "product_type_desc": "Workstation", "provision_status": "Provisioned",
    "reduced_functionality_mode": "no", "status": "normal", "local_ip": "10.0.0.2", "external_ip": "203.0.113.2",
    "connection_ip": "10.0.0.2", "default_gateway_ip": "10.0.0.254", "mac_address": "00-50-56-00-00-02",
    "machine_domain": "bank.local", "ou": ["Workstations"], "site_name": "HQ", "zone_group": "eu-west-1a",
    "tags": ["FalconGroupingTags/pci"], "groups": ["g1"], "deployment_type": "Standard",
    "linux_sensor_mode": "Kernel Mode", "filesystem_containment_status": "normal",
    "device_policies": {"prevention": {"policy_id": "p1", "applied": True},
                        "sensor_update": {"policy_id": "su1", "applied": True},
                        "firewall": {"policy_id": "fw1", "applied": False},
                        "device_control": {"policy_id": "dc1", "applied": True}},
    "last_login_user": "bob", "last_login_user_sid": "S-1-5-21", "last_login_uid": "501",
    "criticality": "High", "rtr_state": "enabled", "host_hidden_status": "visible",
    "detection_suppression_status": "none", "build_number": "17706", "config_id_build": "17706",
    "release_group": "ga", "product_type": "1", "chassis_type": "9", "pointer_size": "8",
    "connection_mac_address": "00-50-56-00-00-02", "service_provider": "AWS_EC2_V2",
    "service_provider_account_id": "1234", "instance_id": "i-2", "k8s_cluster_id": "k1", "pod_name": "pod-1",
    "agent_load_flags": "0", "agent_local_time": T, "first_login_timestamp": T, "last_login_timestamp": T,
    "migration_completed_time": T, "managed_apps": {"aws_verified_access": {"version": "1"}},
    "policies": [{"policy_type": "prevention", "policy_id": "p1", "applied": True}], "serial_number": "SN2",
}
CS_STATE = {"id": "d1", "cid": "c1", "state": "online", "last_seen": T}  # GET /devices/entities/online-state/v1
CS_VULN = {  # GET /spotlight/combined/vulnerabilities/v1 (facet cve, remediation)
    "id": "v1", "aid": "d1", "cid": "c1", "status": "open", "created_timestamp": T,
    "apps": [{"product_name_version": "Chrome 120", "vendor_normalized": "Google", "product_name_normalized": "Chrome"}],
    "cve": {"id": "CVE-2026-0001", "base_score": 9.8, "severity": "CRITICAL", "exprt_rating": "CRITICAL",
            "cisa_info": {"is_cisa_kev": True, "due_date": T}},
    "remediation": {"entities": [{"id": "r1", "action": "Update Google Chrome to 121"}]},
}
CS_APP = {  # GET /discover/combined/applications/v1
    "id": "app1", "name": "Chrome", "vendor": "Google", "version": "120", "category": "Browser",
    "installation_timestamp": T, "last_used_timestamp": T, "is_suspicious": False, "is_malicious": False,
    "host": {"aid": "d1"}, "last_used_user_name": "bob",
}
SENTINELONE = {  # GET /web/api/v2.1/agents
    "id": "a1", "uuid": "u1", "computerName": "ws3", "infected": False, "activeThreats": 0,
    "mitigationMode": "protect", "mitigationModeSuspicious": "detect", "isUpToDate": True, "firewallEnabled": True,
    "operationalState": "na", "agentVersion": "23.4", "machineType": "laptop", "modelName": "XPS",
    "domain": "BANK", "siteName": "HQ", "groupName": "Default", "lastSuccessfulScanDate": T,
    "appsVulnerabilityStatus": "patch_required", "networkStatus": "connected", "osType": "windows",
    "osName": "Windows 11", "osRevision": "22631", "osArch": "64 bit", "cpuCount": 1, "coreCount": 8,
    "totalMemory": 16384, "lastIpToMgmt": "10.0.0.3", "externalIp": "203.0.113.3",
    "networkInterfaces": [{"name": "eth0", "inet": ["10.0.0.3"], "physical": "00:50:56:00:00:03"}],
    "scanStatus": "finished", "encryptedApplications": True, "threatRebootRequired": False,
    "userActionsNeeded": ["reboot_needed"], "missingPermissions": ["full_disk_access"], "rangerStatus": "Enabled",
    "isDecommissioned": False, "allowRemoteShell": False, "installerType": ".msi", "registeredAt": T,
    "lastActiveDate": T, "isActive": True,
    "lastLoggedInUserName": "bob", "osUsername": "bob",
    "activeDirectory": {"computerDistinguishedName": "CN=ws3", "lastUserDistinguishedName": "CN=Bob",
                        "userPrincipalName": "bob@bank", "computerMemberOf": ["Workstations"], "lastUserMemberOf": ["Traders"],
                        "mail": "bob@bank"},
    "detectionState": "full_mode", "operationalStateExpiration": T, "firstFullModeTime": T,
    "isUninstalled": False, "isPendingUninstall": False, "scanStartedAt": T, "scanFinishedAt": T,
    "scanAbortedAt": T, "fullDiskScanLastUpdatedAt": T, "networkQuarantineEnabled": False, "locationEnabled": True,
    "locationType": "fallback", "consoleMigrationStatus": "N/A", "inRemoteShellSession": False,
    "remoteProfilingState": "disabled", "rangerVersion": "23.4", "activeProtection": ["self"], "osStartTime": T,
    "storageType": "S3", "storageName": "bucket", "serialNumber": "SN3", "machineSid": "S-1-5-21-1",
    "externalId": "ext-3", "groupIp": "10.0.0.x", "accountName": "Bank", "cloudProviders": {"aws": {}},
    "hasContainerizedWorkload": False, "updatedAt": T, "policyUpdatedAt": T, "licenseKey": "secret-license",
    "tags": {"sentinelone": [{"key": "pci", "value": "yes", "assignedBy": "bob", "assignedById": "u9"}]},
}
S1_APP = {"id": "ia1", "type": "app", "name": "7-Zip", "version": "23.01", "publisher": "Igor Pavlov",
          "installedAt": T, "riskLevel": "high", "agentId": "a1"}            # GET /installed-applications
S1_KB = {"id": "ia2", "type": "kb", "name": "KB5034441", "installedAt": T, "agentId": "a1"}
S1_RISK = {"id": "r1", "cveId": "CVE-2026-0002", "severity": "CRITICAL", "baseScore": "9.1",   # application risks
           "applicationName": "7-Zip", "applicationVendor": "Igor Pavlov", "applicationVersion": "23.01",
           "endpointId": "a1", "endpointName": "ws3", "detectionDate": T, "mitigationStatus": "not mitigated"}
CARBON_BLACK = {  # POST /appservices/v6/orgs/{org}/devices/_search
    "id": 11, "name": "ws4", "os": "WINDOWS", "os_version": "Windows 11 x64", "sensor_version": "4.0",
    "status": "REGISTERED", "sensor_states": ["ACTIVE"], "sensor_pending_update": False, "quarantined": False,
    "passive_mode": False, "sensor_out_of_date": True, "policy_name": "Standard", "policy_override": False,
    "target_priority": "HIGH", "deployment_type": "ENDPOINT", "virtual_machine": False,
    "vulnerability_severity": "IMPORTANT", "vulnerability_score": 7.5, "windows_platform": "CLIENT_X64",
    "linux_kernel_version": "n/a", "last_internal_ip_address": "10.0.0.4", "last_external_ip_address": "203.0.113.4",
    "mac_address": "005056000004", "last_location": "ONSITE", "last_contact_time": T, "registered_time": T,
    "av_status": ["AV_ACTIVE"], "av_engine": "4.15", "av_pack_version": "8.18", "av_last_scan_time": T,
    "scan_status": "COMPLETED", "host_based_firewall_status": "ENABLED", "compliance_status": "COMPLIANT",
    "virtualization_provider": "VMW_ESX", "ad_domain": "bank.local", "ad_org_unit": "OU=Workstations",
    "cloud_provider_resource_id": "i-1", "asset_group": [{"id": "ag1", "name": "PCI"}],
    "login_user_name": "bob", "email": "bob@bank", "first_name": "Bob", "middle_name": "J", "last_name": "B",
    "device_owner_id": 5, "uninstall_code": "ASKD324A", "activation_code": "ACT-1",
    "activation_code_expiry_time": T, "organization_name": "bank",
    "ad_group_id": 4, "av_ave_version": "8.3", "av_master": False, "av_product_version": "4.15",
    "av_update_servers": ["http://updates.cdc.carbonblack.io/update2"], "av_vdf_version": "8.18",
    "host_based_firewall_reasons": ["POLICY_DISABLED"], "sensor_kit_type": "WINDOWS", "policy_id": 6,
    "current_sensor_policy_name": "Standard", "deregistered_time": T, "golden_device": False,
    "vdi_provider": "NONE", "esx_host_name": "esx1", "vcenter_name": "vc1", "vm_uuid": "uuid-4",
    "cloud_provider_account_id": "acc", "cloud_provider_tags": ["env=prod"], "infrastructure_provider": "VMW",
    "device_meta_data_item_list": [{"key_name": "OS_MAJOR_VERSION", "key_value": "Windows 11"}],
}
CB_SUMMARY = {"device_id": 11, "vuln_count": 1, "severity": "CRITICAL", "highest_risk_score": 9.4,   # summary/_search
              "last_sync_ts": T, "sync_status": "COMPLETED", "sync_type": "SCHEDULED"}
CB_PRODUCT = {"os_product_id": "1", "product_info": {"vendor": "Microsoft", "product": "Edge", "version": "120"},
              "vuln_info": {"cve_id": "CVE-2026-0003", "cvss_v3_score": 9.6, "severity": "CRITICAL",
                            "fixed_by": "121", "easily_exploitable": True, "created_at": T}}
CYBEREASON = {  # POST /rest/sensors/query
    "sensorId": "s1", "pylumId": "p1", "guid": "g", "fqdn": "ws5.bank.local", "machineName": "ws5",
    "internalIpAddress": "10.0.0.5", "externalIpAddress": "203.0.113.5", "siteName": "HQ", "groupName": "Desks",
    "policyName": "Default", "preventionStatus": "ENABLED", "amStatus": "AM_ENABLED", "version": "22.1",
    "deviceModel": "Latitude", "serialNumber": "SN5", "status": "Online", "serviceStatus": "Up", "isolated": False,
    "outdated": True, "disconnected": False, "osType": "WINDOWS", "osVersionType": "Windows_11",
    "antiMalwareStatus": "AM_ENABLED", "ransomwareStatus": "DISABLED", "antiExploitStatus": "AE_ENABLED",
    "powerShellStatus": "PS_DISABLED", "fwStatus": "DISABLED", "usbStatus": "DISABLED",
    "remoteShellStatus": "AC_DISABLED", "documentProtectionStatus": "DS_UNKNOWN", "collectionStatus": "ENABLED",
    "staticAnalysisDetectMode": "DISABLED", "staticAnalysisPreventMode": "DISABLED", "fullScanStatus": "UNKNOWN",
    "compliance": False, "organization": "bank", "serverName": "det-1", "lastUpgradeResult": "None",
    "exitReason": "STOP_REQUEST_FROM_PYLUM", "firstSeenTime": 1764583200000,
    "lastPylumUpdateTimestampMs": 1764583200000, "avDbLastUpdateTime": 1764583200000,
    "upTime": 303179, "pendingActions": ["UPGRADE"],
    "avDbVersion": "1.2", "quickScanStatus": "UNKNOWN", "lastFullScheduleScanSuccessTime": 1764583200000,
    "lastQuickScheduleScanSuccessTime": 1764583200000, "preventionError": "NONE", "documentProtectionMode": "DM_SILENT",
    "amModeOrigin": "AM_POLICY", "collectionComponents": ["DPI"], "organizationalUnit": "Desks", "siteId": 2,
    "serverIp": "10.9.9.9", "consoleVersion": "23.1", "proxyAddress": "proxy.bank.local:8080", "sensorLastUpdate": 1764583200000,
    "disconnectionTime": 0, "cpuUsage": 1.5, "memoryUsage": 1024, "criticalAsset": False, "deviceType": "laptop",
    "location": "HQ", "customTags": "pci", "actionsInProgress": 0, "policyId": "pol1", "groupId": "grp1",
    "archiveTimeMs": 0,
}
CORTEX = {  # POST /public_api/v1/endpoints/get_endpoint
    "endpoint_id": "e1", "endpoint_name": "ws6", "endpoint_type": "AGENT_TYPE_WORKSTATION",
    "endpoint_status": "CONNECTED", "os_type": "AGENT_OS_WINDOWS", "os_version": "10.0.22631",
    "operating_system": "Windows 11", "ip": ["10.0.0.6"], "ipv6": ["fe80::1"], "public_ip": "203.0.113.6",
    "mac_address": ["00-50-56-00-00-06"], "alias": "trader", "domain": "bank.local", "first_seen": 1764583200000,
    "last_seen": 1764583200000, "install_date": 1764583200000, "endpoint_version": "8.2",
    "content_version": "1100-1", "content_status": "UP_TO_DATE", "last_content_update_time": 1764583200000,
    "installation_package": "win-prod", "is_isolated": "AGENT_UNISOLATED", "isolated_date": None,
    "group_name": ["Desks"], "operational_status": "PROTECTED", "operational_status_description": "Exploit protection disabled",
    "scan_status": "SCAN_STATUS_SUCCESS", "assigned_prevention_policy": "Default",
    "assigned_extensions_policy": "Default", "cloud_provider": "AWS", "cloud_region": "eu-west-1",
    "cloud_instance_id": "i-6", "users": ["bank\\bob"],
    "endpointTags": ["pci"], "content_release_timestamp": 1764583200000, "active_directory": ["OU=Desks"],
}
CORTEX["isolated_date"] = 1764583200000
SOPHOS = {  # GET /endpoint/v1/endpoints?view=full
    "id": "so1", "type": "computer", "hostname": "ws7", "tenant": {"id": "t1"}, "serialNumber": "SN7",
    "health": {"overall": "good", "threats": {"status": "good"},
               "services": {"status": "good", "serviceDetails": [{"name": "HitmanPro.Alert", "status": "running"}]}},
    "os": {"isServer": False, "platform": "windows", "name": "Windows 11", "majorVersion": 10, "minorVersion": 0,
           "build": 22631},
    "ipv4Addresses": ["10.0.0.7"], "ipv6Addresses": ["fe80::7"], "macAddresses": ["00:50:56:00:00:07"],
    "group": {"id": "g1", "name": "Desks"}, "tamperProtectionEnabled": True, "tamperProtectionSupported": True,
    "assignedProducts": [{"code": "endpointProtection", "version": "2024.2", "status": "installed"}],
    "lastSeenAt": T, "lastOsUpdateAt": T, "lastAgentUpdateAt": T, "online": True, "cloned": False,
    "encryption": {"overallStatus": "encrypted", "volumes": [{"volumeId": "C", "status": "encrypted"}]},
    "lockdown": {"status": "notInstalled", "updateStatus": "notInstalled"},
    "isolation": {"status": "notIsolated", "adminIsolated": False, "selfIsolated": False},
    "cloud": {"provider": "aws", "instanceId": "i-7"}, "tags": ["pci"],
    "associatedPerson": {"id": "ap1", "name": "BANK\\bob", "viaLogin": "BANK\\bob"},
    "groupHierarchy": ["Servers", "Desks"], "maintenanceMode": {"actualState": "off", "expiresAt": T},
    "packages": {"protection": {"name": "Recommended", "status": "assigned"}, "ztna": {"status": "notAssigned"},
                 "encryption": {"status": "assigned"}},
}
TREND_LIST = {  # GET /v3.0/endpointSecurity/endpoints
    "agentGuid": "g8", "endpointName": "ws8", "displayName": "Trader 8", "type": "desktop",
    "osName": "Windows", "osVersion": "10.0.22631", "osPlatform": "windows", "osArchitecture": "x86_64",
    "osKernelVersion": "10.0", "cpuArchitecture": "x86_64", "serialNumber": "SN8", "lastUsedIp": "10.0.0.8",
    "ipAddresses": ["10.0.0.8"], "isolationStatus": "normal", "securityPolicy": "Bank baseline",
    "securityPolicyOverriddenStatus": "notOverridden", "agentUpdateStatus": "onLatest",
    "agentUpdatePolicy": "n-1", "versionControlPolicy": "Default", "serviceGatewayOrProxy": "sg-1",
    "creditAllocatedLicenses": ["advancedEndpointSecurity"], "lastLoggedOnUser": "BANK\\bob",
    "eppAgent": {"status": "on", "version": "14.0", "policyName": "Server", "componentUpdateStatus": "onLatest",
                 "componentVersion": "latest", "endpointGroup": "Desks", "lastConnectedDateTime": T,
                 "lastScannedDateTime": T, "protectionManager": "Standard Endpoint Protection Manager",
                 "productNames": ["Standard Endpoint Protection"], "componentUpdatePolicy": "n",
                 "kernelSupportPackageVersion": "1.0", "installedComponentIds": ["c1"], "patterns": [{"id": "p"}],
                 "engines": [{"id": "e"}], "features": [{"id": "f"}], "tags": ["pci"],
                 "domainHierarchy": "Desks/Floor1", "dsaComponentUpdateStatus": "onLatest",
                 "dsaAgentUpdateStatus": "onLatest", "dockerEngineVersion": "24",
                 "virtualMachineDetails": {"cloudProvider": "aws", "cloudInstanceId": "i-8"}},
    "edrSensor": {"status": "enabled", "connectivity": "connected", "version": "1.2", "lastConnectedDateTime": T,
                  "componentUpdateStatus": "onLatest", "advancedRiskTelemetryStatus": "enabled",
                  "endpointGroup": "Desks", "productNames": ["XDR"], "componentUpdatePolicy": "n",
                  "kernelSupportPackageVersion": "1.0",
                  "edrSettings": {"monitoringLevel": "extended", "deepfakeDetector": {"status": "enabled"}}},
}
TREND_DETAIL = {  # GET /v3.0/endpointSecurity/endpoints/{agentGuid}
    "agentGuid": "g8", "description": "Dealing room", "recommendedActions": ["sensorUpdateRequired"],
    "os": {"name": "Windows", "version": "10.0.22631", "kernelVersion": "10.0", "linuxDistribution": "n/a"},
    "interfaces": [{"macAddress": "00:50:56:00:00:08", "ipAddresses": ["10.0.0.8"]}],
}
GZ_ITEM = {  # getNetworkInventoryItems item
    "id": "ep9", "name": "ws9", "type": 5, "companyId": "co1",
    "details": {"fqdn": "ws9.bank.local", "ip": "10.0.0.9", "macs": ["005056000009"], "isManaged": True,
                "machineType": 1, "operatingSystemVersion": "Windows 11 Pro"},
}
GZ_DETAIL = {  # getManagedEndpointDetails, options.includeScanLogs
    "id": "ep9", "name": "ws9", "companyId": "co1", "operatingSystem": "Windows 11 Pro", "state": 1,
    "ip": "10.0.0.9", "publicIp": "203.0.113.9", "macs": ["005056000009"], "firstSeen": T, "lastSeen": T,
    "isIsolated": False, "machineType": 1,
    "agent": {"engineVersion": "7.9", "primaryEngine": 3, "fallbackEngine": 0, "lastUpdate": T, "licensed": 1,
              "productOutdated": False, "productUpdateDisabled": False, "productVersion": "7.9.1",
              "signatureOutdated": False, "signatureUpdateDisabled": False, "type": 3},
    "group": {"id": "g1", "name": "Desks"}, "malwareStatus": {"detection": False, "infected": False},
    "policy": {"id": "p1", "name": "Bank baseline", "applied": True},
    "label": "dealing", "managedWithBest": True, "securityServer": False,
    "riskScore": {"value": "81%", "impact": "High", "misconfigurations": "40%", "appVulnerabilities": "30%",
                  "humanRisks": "11%"},
    "lastSuccessfulScan": {"name": "Quick Scan", "date": T},
    "lastLoggedUsers": ["BANK\\bob"],
    "moveState": 0, "isContainerHost": False, "managedExchangeServer": False, "managedRelay": False,
    "modules": {"antimalware": True, "firewall": True, "advancedThreatControl": True, "edrSensor": True,
                "encryption": False, "patchManagement": True, "contentControl": True, "deviceControl": True,
                "powerUser": False, "hyperDetect": True, "relay": False, "sandboxAnalyzer": True, "exchange": False,
                "advancedAntiExploit": True, "containerProtection": False, "networkAttackDefense": True,
                "integrityMonitoring": False},
}
TREND_CVE = {"id": "CVE-2026-0004", "cvssScore": 8.8, "eventRiskLevel": "high", "globalExploitActivityLevel": "high",
             "mitigationStatus": "notMitigated", "exploitAttemptCount": 2, "affectedComponents": ["openssl"],
             "publishedDateTime": T,                                        # asrm/vulnerableDevices cveRecords[]
             "mitigationOption": {"windowsRemediations": {"minimalKbs": [{"kbId": "KB5034441"}]}}}
TREND_APP = {"id": "ws8", "installedDateTime": T, "installedFilePath": "C:/Program Files/7-Zip",
             "_app": {"id": "la1", "name": "7-Zip", "version": "23.01", "vendor": "Igor Pavlov"}}
GZ_INSTALLED = {"endpointId": "ep9", "name": "2024-01 Cumulative Update", "kbNumber": "KB5034441", "operatingSystem": 1}
GZ_MISSING = {"endpointId": "ep9", "name": "2024-02 Cumulative Update", "kbNumber": "KB5034763", "type": 0,
              "cves": ["CVE-2026-0005"], "vendorNames": ["Microsoft"], "releaseDate": T, "_severity": "critical"}

DEFENDER_EXTRA = {  # the extra per-device exports (JSON examples spell fields camelCase)
    "hardware and firmware": {"m1": [
        {"deviceId": "m1", "componentType": "Hardware", "manufacturer": "Dell Inc.", "componentName": "Latitude 7440"},
        {"deviceId": "m1", "componentType": "Bios", "manufacturer": "Dell Inc.", "componentVersion": "1.2.3"}]},
    "browser extensions": {"m1": [{"deviceId": "m1", "extensionName": "Grammarly", "extensionRisk": "High"}]},
    "secure configuration": {"m1": [
        {"deviceId": "m1", "configurationName": "Enable Firewall", "isApplicable": True, "isCompliant": False,
         "configurationImpact": 9.0}]},
    "certificates": {"m1": [{"deviceId": "m1", "expirationDate": "2020-01-01T00:00:00Z"}]},
}


def _with(device, attach, *args):
    attach(device, *args)
    return device


CASES = {
    "defender": lambda: defender._machine_to_device(  # with the antivirus-health and vulnerability exports
        DEFENDER, False, {"m1": [{"machineId": "m1", "avMode": "0", **{k: "x" for k in (
            "avIsSignatureUpToDate", "avIsEngineUpToDate", "avIsPlatformUpToDate", "avSignatureVersion",
            "avEngineVersion", "avPlatformVersion", "quickScanResult", "fullScanResult")},
            "avSignaturePublishTime": T, "quickScanTime": T, "fullScanTime": T}]},
        {"m1": [{"softwareName": "chrome", "endOfSupportStatus": "EOS Version"}]},
        {"m1": [{"cveId": "CVE-2026-1", "vulnerabilitySeverityLevel": "Critical"}]}, True, DEFENDER_EXTRA),
    "crowdstrike": lambda: _with(crowdstrike._host_to_device(CROWDSTRIKE), crowdstrike._attach,
                                 CS_STATE, [crowdstrike._spotlight_row(CS_VULN)],  # pages are converted as read
                                 [crowdstrike._discover_row(CS_APP)], True),
    "sentinelone": lambda: _with(sentinelone._agent_to_device(SENTINELONE), sentinelone._attach,
                                 [S1_APP, S1_KB], [S1_RISK], True),
    "carbon_black": lambda: _with(carbon_black._device(CARBON_BLACK), carbon_black._attach_va,
                                  CB_SUMMARY, [CB_PRODUCT], True),
    "cybereason": lambda: cybereason._sensor_to_device(CYBEREASON),
    "cortex_xdr": lambda: _with(cortex_xdr._endpoint_to_device(CORTEX), cortex_xdr._attach,  # Host Insights (XQL)
                                {"agent_id": "e1", "_time": 1764583200000,
                                 "applications": [{"application_name": "7-Zip", "vendor": "Igor Pavlov",
                                                   "version": "23.01"}]},
                                [{"endpoint_id": "e1", "cves": ["CVE-2026-0008"], "severity": "HIGH",
                                  "severity_score": 8.1}],
                                {"CVE-2026-0008": {"cve_id": "CVE-2026-0008", "severity": "HIGH",
                                                   "severity_score": 8.1, "affected_products": ["7-Zip"]}}),
    "sophos_central": lambda: sophos_central._endpoint_to_device(SOPHOS),
    "trend_vision_one": lambda: _with(trend_vision_one._endpoint_to_device(trend_vision_one._merge(TREND_DETAIL, TREND_LIST)),
                                      trend_vision_one._attach, [TREND_CVE], {"riskScore": 72}, [TREND_APP]),
    "bitdefender_gravityzone": lambda: _with(bitdefender_gravityzone._device(GZ_ITEM, GZ_DETAIL),
                                             bitdefender_gravityzone._attach_patches, [GZ_INSTALLED], [GZ_MISSING], True),
}
# a vendor field the template does not name: it must still reach all_fields
EXTRA = {"defender": "ipAddresses.0.operationalStatus", "crowdstrike": "cid", "sentinelone": "uuid",
         "carbon_black": "organization_name", "cybereason": "upTime", "cortex_xdr": "endpoint_name",
         "sophos_central": "health.services.serviceDetails.0.name", "trend_vision_one": "os.kernelVersion",
         "bitdefender_gravityzone": "agent.fallbackEngine"}
PERSONAL_OR_SECRET = ("username", "loggedon", "loggeduser", "login_user", "login_uid", "userprincipal",
                      "userdistinguished", "users", "person", "email", "first_name", "middle_name", "last_name",
                      "owner", "uninstall_code", "activation_code")


@pytest.mark.parametrize("provider", sorted(CASES))
def test_whole_record_reaches_the_asset(provider):
    device = CASES[provider]()
    fields = PROVIDER_REGISTRY[provider].asset_fields
    data = pick_fields(fields, device.raw)
    assert sorted(f.key for f in fields if f.key not in data) == []          # every template path matches the shape
    allf = flatten_record(device.raw)
    assert EXTRA[provider] in allf                                            # unnamed vendor fields kept too
    leaks = [k for k in allf if any(w in k.lower() for w in PERSONAL_OR_SECRET)]
    assert leaks == []


def test_adapters_read_the_newer_vendor_fields():
    assert cybereason._sensor_to_device(CYBEREASON).last_seen is not None    # lastPylumUpdateTimestampMs
    assert sophos_central._endpoint_to_device(SOPHOS).serial_number == "SN7"
    t = trend_vision_one._endpoint_to_device(trend_vision_one._merge(TREND_DETAIL, TREND_LIST))
    assert t.mac_address == "00:50:56:00:00:08" and t.raw["eppAgent"]["policyName"] == "Server"
    gz = bitdefender_gravityzone._device(GZ_ITEM, GZ_DETAIL)
    assert gz.isolated is False and gz.raw["details"]["fqdn"] == "ws9.bank.local"


def test_percentage_risk_score_is_scored():
    from grc.services.connector_asset import score_value
    f = next(f for f in PROVIDER_REGISTRY["bitdefender_gravityzone"].asset_fields if f.key == "risk_score")
    assert score_value(f, "81%") == pytest.approx(0.81) and score_value(f, 40) == pytest.approx(0.4)


def test_edr_protection_counts_only_installed_recent_sensors():
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from grc.services.connector_asset import edr_protection
    now = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
    sec = lambda **kw: {"category": "edr", "label": "Defender", **kw}
    asset = lambda pp: SimpleNamespace(platform_properties=pp)
    recent = (now - timedelta(days=1)).isoformat()
    old = (now - timedelta(days=30)).isoformat()
    assert edr_protection(asset({"connector_defender": sec(last_seen=recent, data={"onboarding": "Onboarded"})}), now) == ["Defender"]
    # discovered by Defender but never onboarded: not protected
    assert edr_protection(asset({"connector_defender": sec(last_seen=recent, data={"onboarding": "CanBeOnboarded"})}), now) == []
    # sensor stopped reporting a month ago: not protected
    assert edr_protection(asset({"connector_defender": sec(last_seen=old, data={})}), now) == []
    # vendors without an onboarding field count when recent; non-EDR sections never count
    assert edr_protection(asset({"connector_crowdstrike": sec(label="CrowdStrike", last_seen=recent[:19], data={}),
                                 "connector_servicenow_cmdb": {"category": "cmdb", "last_seen": recent}}), now) == ["CrowdStrike"]
    assert edr_protection(asset(None), now) == []
