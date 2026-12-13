"""Lansweeper adapter — configuration-item import (Lansweeper Data API).

GraphQL at `https://api.lansweeper.com/api/v2/graphql`, header
`Authorization: Token <personal access token>`. Assets are read with
`site(id) { assetResources(assetPagination: {limit, page, cursor}, fields: [...]) }`
→ `{total, pagination {next}, items}`; the first page is `FIRST`, then `NEXT`
with the returned cursor. Items come back as nested objects keyed by the
requested field paths (`assetBasicInfo.name` → `{"assetBasicInfo": {"name": ...}}`).
A request takes at most 30 paths, so the base paths are read first and every other
documented path follows in further requests of 29 + `key`, merged back by key; a refused
request is noted and its groups keep what the assets hold. softwares.* lands as the
host's program list, vulnerabilities.cve goes to the vulnerability register. Pull-only.

API reference: https://developer.lansweeper.com/docs/data-api/get-started/welcome
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from ._saas_http import base_url, check, http, probe

LABEL = "Lansweeper"
_DEFAULT_URL = "https://api.lansweeper.com/api/v2/graphql"
_PAGE = 500
_FIELDS = [
    "key", "assetBasicInfo.name", "assetBasicInfo.type", "assetBasicInfo.ipAddress",
    "assetBasicInfo.mac", "assetBasicInfo.fqdn", "assetCustom.serialNumber",
    "assetCustom.manufacturer", "assetCustom.model", "assetCustom.location",
    "assetCustom.stateName", "operatingSystem.caption",
    # kept on the asset (asset_fields.py): freshness, warranty, ownership
    "assetBasicInfo.firstSeen", "assetBasicInfo.lastSeen", "assetBasicInfo.domain",
    "assetCustom.purchaseDate", "assetCustom.warrantyDate", "assetCustom.department",
]
# Every documented asset path (developer.lansweeper.com/docs/data-api/reference/types), per group, minus what names a
# person or holds a secret (owner rule): assetBasicInfo.user* / userInfo.*, operatingSystem.annotatedUser /
# registeredUser / meid / serialNumber (the OS product key), assetCustom.contact, cloudAssetCustom.owner,
# softwares.currentUser, quickFixEngineerings.installedBy, users.* / userRelations.* / bitLockerRecoveryKeys.*;
# processes.* (volatile) and the hypervisor / MDM product arrays (citrix*, airWatch*, virtualMachine...) are not asked.
_PATHS = {
    "assetBasicInfo": ('assetUnique cloudCategory cloudEnvId cloudEnvName cloudOrgId cloudOrgName cloudProvider '
        'cloudRegion cloudResourceId description domain firstSeen fqdn ipAddress lastActiveScan '
        'lastChanged lastIpScan lastLsAgent lastLsFallBack lastLsPush lastPerformanceScan lastSccmScan '
        'lastScheduled lastSeen lastTried lastTriggered lastUpdated lastWorkGroupScan lsAgentVersion '
        'lsPushVersion mac name onPremId origin scanServer scannerType sccmServer subType type typeGroup '
        'typeKey upTime'),
    "assetCustom": ('barCode branchOffice building cloudProperties cloudRelations.assetKey cloudRelations.name '
        'cloudRelations.type comment department deviceVersion dnsName fields.fieldKey fields.locked '
        'fields.name fields.value firmwareVersion ftpHeader hardwareVersion httpServer httpTitle '
        'httpsServer lastChanged lastFullBackup lastFullImage lastPatched location manufacturer model '
        'modelNumber orderNumber purchaseDate serialNumber sku softwareVersion sshServer stateKey '
        'stateName warrantyDate'),
    "operatingSystem": ('annotatedAssetId annotatedLocation bootStatus buildNumber buildRevNumber buildType caption '
        'codeset countryCode currentTimezone dataExecutionPrevention32BitApplications '
        'dataExecutionPreventionAvailable dataExecutionPreventionDrivers '
        'dataExecutionPreventionSupportPolicy debug deviceId encryptionLevel foregroundApplicationBoost '
        'hostName installDate language lastChanged lastEnrollmentTime maxProcessMemorySize name notes '
        'numberOfLicensedUsers orgUnitPath organization osDiskSizeInMb osType otherTypeDescription '
        'productType secureVirtualMemory servicePack servicePackMajorVersion servicePackMinorVersion '
        'sizeStoredInPagingFiles status supportEndDate systemDevice systemDrive totalVirtualMemorySize '
        'totalVisibleMemorySize version willAutoRenew windowsDirectory x86x64Kernel'),
    "softwares": ('architecture category cpe edition error installDate installType language lastChanged '
        'marketVersion msi name operatingSystem publisher shortVersion status type unspsc version'),
    "warranties": ('details.endDate details.lastChanged details.serviceType details.startDate error forceUpdate '
        'lastWarrantySuccess lastWarrantyTry purchaseCountry shipDate'),
    "relations": ('childAssetKey comment endDate id isParent lastChanged name parentAssetKey startDate typeKey'),
    "networkAdapters": ('lastChanged macAddress manufacturer name netConnectionId netEnabled speed'),
    "processors": ('addressSizes addressWidth architecture availability bogoMips byteOrder caption currentClockSpeed '
        'currentSpeed dataWidth deviceId externalClock family id l1dCacheSize l1iCacheSize l2CacheSize '
        'l2CacheSpeed l3CacheSize lastChanged level manufacturer maxClockSpeed minimumClockSpeed model '
        'modelType name numberOfCores numberOfLogicalProcessors opModes processorId revision serialNumber '
        'socket status stepping threadsPerCore type upgradeMethod version virtualization voltage '
        'voltageCaps'),
    "memoryModules": ('configuredClockSpeed dataWidth formFactor interleaveDatadepth interleavePosition lastChanged '
        'locator manufacturer name partNumber positionInRow serialNumber set size sku speed status '
        'totalWidth type typeDetail voltage'),
    "bioses": ('address caption currentLanguage installableLanguage lastChanged manufacturer primaryBios '
        'releaseDate romSize runTimeSize serialNumber smbiosBiosVersion smbiosMajorVersion '
        'smbiosMinorVersion smbiosPresent version'),
    "computerSystems": ('adminPasswordStatus automaticResetBootOption automaticResetCapability bootOptionOnLimit '
        'bootOptionOnWatchDog bootRomSupported chassisBootupState currentTimeZone daylightInEffect '
        'domainRole enableDaylightSavingsTime frontPanelResetStatus infraredSupported '
        'keyboardPasswordStatus lastChanged manufacturer model networkServerModeEnabled partOfDomain '
        'pauseAfterReset powerOnPasswordStatus powerState powerSupplyState productName resetCapability '
        'resetCount resetLimit role serial sku systemType thermalState wakeupType'),
    "hardDisks": ('bytesPerSector firmwareRevision hctl hotplug interfaceType lastChanged majmin manufacturer model '
        'name partitions sectorsPerTrack serialNumber size status totalCylinders totalHeads totalSectors '
        'totalTracks tracksPerCylinder'),
    "logicalDisks": ('cachingType caption compressed creationMethod creationSourceType datastoreKey description '
        'diskType driveType fileSystem freeSpace isDiskEncryptionEnabled isWriteAcceleratorEnabled '
        'lastChanged mountedOn osType region size state storageAccountType tags timeCreated url '
        'volumeName volumeSerialNumber zone'),
    "antiviruses": ('enabled lastChanged name upToDate'),
    "quickFixEngineerings": ('description hotFixId installedOn lastChanged'),
    "tpms": ('family firmwareVersion isActivatedInitialValue isEnabledInitialValue isOwnedInitialValue '
        'lastChanged manufacturerCode manufacturerVersion manufacturerVersionInfo modelNumber '
        'physicalPresenceVersionInfo specLevel specVersion vendorSpecific'),
    "assetGroups": ('assetGroupKey dynamic name'),
    "vulnerabilities": ('cve'),
    "networks": ('appliedDnsServers attachTime broadCast configuration.fqdn configuration.hasAssignedLoadBalancer '
        'configuration.idleTimeoutInMinutes configuration.isPrimary configuration.leafDomainLabel '
        'configuration.name configuration.privateIpAddress configuration.privateIpAddressVersion '
        'configuration.privateIpAlLocationMethod configuration.publicIpAddress '
        'configuration.publicIpAddressVersion configuration.publicIpAlLocationMethod '
        'configuration.reverseFqdn configuration.state connection.key connection.lastSeen databasePath '
        'defaultGateway deleteOnTermination description dhcpEnabled dhcpServer dnsDomain '
        'dnsDomainSuffixSearchOrder dnsEnabledForWinsResolution dnsHostName dnsServerSearchOrder '
        'dnsServers domainDnsRegistrationEnabled fullDnsRegistrationEnabled gatewayCostMetric group '
        'iPv6Prefix internalDnsNameLabel internalDomainNameSuffix internalFqdn internalKey ipAddressV4 '
        'ipAddressV6 ipConnectionMetric ipEnabled ipFilterSecurityEnabled ipPortSecurityEnabled '
        'ipSecPermitIpProtocols ipSecPermitTcpPorts isAcceleratedNetworkingEnabled isIpForwardingEnabled '
        'isPrimaryNetworkInterface lastChanged linkEncap macAddress master mtu networkInterfaceId qDisc '
        'region requesterManaged scope serviceName serviceOrder sourceDestCheck speed state subnetMask '
        'tags type winsEnableLmHostsLookUp winsPrimaryserver winsSecondaryServer'),
    "cloudAssetCustom": ('acquisitionType costCenter industry invoiceNumber purchaseOrderDate vendorName'),
    "recognitionInfo": ('brand brandMetadata.warrantyUrl model modelMetadata.endOfLifeDate modelMetadata.endOfSupportDate '
        'modelMetadata.name modelMetadata.releaseDate osMetadata.build osMetadata.endOfLifeDate '
        'osMetadata.endOfSupportDate osMetadata.fullName osMetadata.name osMetadata.releaseDate '
        'osMetadata.version'),
}
_MAX_PATHS = 30   # the Data API takes at most 30 field paths per request: the rest go in further requests
_EXTRA_PATHS = [f"{g}.{leaf}" for g, leaves in _PATHS.items() for leaf in leaves.split()
                if f"{g}.{leaf}" not in _FIELDS]
# kept for the field-template test: every registered path is requested
_FULL_FIELDS = _FIELDS + _EXTRA_PATHS


def _chunks() -> List[List[str]]:
    """The extra paths in requests of at most _MAX_PATHS, each with `key` to join them back onto the asset."""
    n = _MAX_PATHS - 1
    return [["key"] + _EXTRA_PATHS[i:i + n] for i in range(0, len(_EXTRA_PATHS), n)]


def _assets_query(site_id: str, page: str, cursor: Optional[str], fields: List[str] = _FIELDS) -> str:
    # Literals inlined (JSON string escaping is valid GraphQL) so no schema
    # input-type names have to be declared for variables.
    cur = f", cursor: {json.dumps(cursor)}" if cursor else ""
    return (f"query {{ site(id: {json.dumps(site_id)}) {{ assetResources("
            f"assetPagination: {{limit: {_PAGE}, page: {page}{cur}}}, fields: {json.dumps(fields)}) "
            f"{{ total pagination {{ next }} items }} }} }}")


_SITES_QUERY = "query { authorizedSites { sites { id name } } }"


class LansweeperAdapter(CmdbAdapter):
    provider = "lansweeper"

    def _gql(self, query: str, variables: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError(f"{LABEL}: personal access token is missing")
        url = base_url(self.console_url or _DEFAULT_URL, LABEL)
        resp = http("POST", url, label=LABEL, verify=self.verify_ssl,
                    headers={"Authorization": f"Token {token}", "Content-Type": "application/json"},
                    json={"query": query, "variables": variables or {}})
        body = check(resp, LABEL, "query").json() or {}
        if body.get("errors"):
            msg = "; ".join(str(e.get("message")) for e in body["errors"] if isinstance(e, dict))
            raise RuntimeError(f"{LABEL}: GraphQL error: {msg[:200]}")
        return body.get("data") or {}

    def _site_id(self) -> str:
        site = (self.config.get("site_id") or "").strip()
        if not site:
            raise RuntimeError(f"{LABEL}: site id is not configured")
        return site

    def test_connection(self) -> ConnectionTestResult:
        def run():
            sites = ((self._gql(_SITES_QUERY).get("authorizedSites") or {}).get("sites")) or []
            site = self._site_id()
            if not any(s.get("id") == site for s in sites):
                raise RuntimeError(f"{LABEL}: token has no access to site '{site}'")
            return {"site_id": site, "sites_visible": len(sites)}
        return probe(LABEL, run, "Connected to Lansweeper: site is accessible.")

    def _read(self, fields: List[str], limit: int) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        page, cursor = "FIRST", None
        while len(items) < limit:
            res = (self._gql(_assets_query(self._site_id(), page, cursor, fields)).get("site") or {}) \
                .get("assetResources") or {}
            got = res.get("items") or []
            items.extend(i for i in got if isinstance(i, dict))
            cursor = (res.get("pagination") or {}).get("next")
            if not got or not cursor:
                break
            page = "NEXT"
        return items[:limit]

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        items = self._read(_FIELDS, limit)      # the base paths: must succeed
        by_key = {str(i.get("key")): i for i in items if i.get("key")}
        missing: set = set()
        for n, fields in enumerate(_chunks(), 1):
            what = f"asset details part {n} ({fields[1].split('.')[0]}..{fields[-1].split('.')[0]})"
            got = kit.extra_read(self, what, lambda: self._read(fields, limit), limit=limit + 1)
            if got is None:
                missing.update(f.split(".")[0] for f in fields[1:])
                continue
            kit.unmatched(self, what, sum(1 for i in got if str(i.get("key")) not in by_key))
            for i in got:
                if str(i.get("key")) in by_key:
                    _merge(by_key[str(i.get("key"))], i)
        return [_to_ci(i, missing) for i in items]


def _merge(into: Dict[str, Any], more: Dict[str, Any]) -> None:
    """Deep-merge one request's answer for an asset into what the earlier requests gave.
    shortcut: arrays split over two requests are joined element by element (the API returns an asset's array in
    the same order whatever paths are asked); key the elements if a site ever shows otherwise."""
    for k, v in more.items():
        cur = into.get(k)
        if isinstance(cur, dict) and isinstance(v, dict):
            _merge(cur, v)
        elif isinstance(cur, list) and isinstance(v, list):
            for idx, e in enumerate(v):
                if idx < len(cur) and isinstance(cur[idx], dict) and isinstance(e, dict):
                    _merge(cur[idx], e)
                elif idx >= len(cur):
                    cur.append(e)
        elif cur in (None, "", [], {}):
            into[k] = v


def _to_ci(item: Dict[str, Any], missing: Optional[set] = None) -> ConfigurationItem:
    missing = missing or set()
    def g(path: str) -> Optional[str]:
        cur: Any = item
        for part in path.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        return (str(cur).strip() or None) if cur not in (None, "") else None
    name = g("assetBasicInfo.name") or g("assetCustom.serialNumber") or ""
    return ConfigurationItem(
        source_id=g("key") or name, name=name, ci_type=g("assetBasicInfo.type"),
        host_name=g("assetBasicInfo.name"), fqdn=g("assetBasicInfo.fqdn"),
        ip_address=g("assetBasicInfo.ipAddress"), mac_address=g("assetBasicInfo.mac"),
        serial_number=g("assetCustom.serialNumber"), manufacturer=g("assetCustom.manufacturer"),
        model=g("assetCustom.model"), os_name=g("operatingSystem.caption"),
        location=g("assetCustom.location"), status=g("assetCustom.stateName"), raw={**item, **_derived(item)},
        # softwares / vulnerabilities not read (a refused request) = None: the asset keeps what it holds
        software=None if "softwares" in missing else kit.programs(
            [s for s in item.get("softwares") or [] if isinstance(s, dict)],
            lambda s: kit.program(s.get("name"), s.get("version"), s.get("publisher"), "lansweeper")),
        vulnerabilities=None if "vulnerabilities" in missing else [
            {"cve": str(v["cve"]).strip().upper()} for v in item.get("vulnerabilities") or []
            if isinstance(v, dict) and str(v.get("cve") or "").upper().startswith("CVE-")],
    )


def _derived(item: Dict[str, Any]) -> Dict[str, Any]:
    """Summaries the asset page and the score rules read: latest warranty end, counts."""
    ends = sorted(str(d.get("endDate"))[:10] for w in item.get("warranties") or [] if isinstance(w, dict)
                  for d in w.get("details") or [] if isinstance(d, dict) and d.get("endDate"))
    out: Dict[str, Any] = {"warranty_end": ends[-1]} if ends else {}
    for k in ("softwares", "vulnerabilities", "quickFixEngineerings", "relations"):
        if isinstance(item.get(k), list):
            out[f"{k}_count"] = len(item[k])
    return out


META = ProviderMeta(
    provider="lansweeper",
    label="Lansweeper",
    category="cmdb",
    description="Import discovered assets from a Lansweeper site (Data API) with IP, MAC, FQDN, serial, model and OS.",
    auth_method="token",
    fields=[
        ProviderField(key="api_token", label="Personal access token", kind="password", required=True,
                      help_text="Lansweeper Data API personal access token with read access to the site."),
        ProviderField(key="site_id", label="Site id", kind="text", required=True, is_credential=False,
                      help_text="Lansweeper site id to import assets from."),
        ProviderField(key="console_url", label="GraphQL endpoint", kind="url", required=False,
                      placeholder=_DEFAULT_URL, is_credential=False,
                      help_text="Only change for a regional or proxied endpoint."),
    ],
    adapter_cls=LansweeperAdapter,
    docs_url="https://developer.lansweeper.com/docs/data-api/get-started/welcome",
)
