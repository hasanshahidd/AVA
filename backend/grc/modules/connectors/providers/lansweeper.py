"""Lansweeper adapter — configuration-item import (Lansweeper Data API).

GraphQL at `https://api.lansweeper.com/api/v2/graphql`, header
`Authorization: Token <personal access token>`. Assets are read with
`site(id) { assetResources(assetPagination: {limit, page, cursor}, fields: [...]) }`
→ `{total, pagination {next}, items}`; the first page is `FIRST`, then `NEXT`
with the returned cursor. Items come back as nested objects keyed by the
requested field paths (`assetBasicInfo.name` → `{"assetBasicInfo": {"name": ...}}`).
A request takes at most 30 paths, so the base paths are read first and every other
documented path follows in further requests of 29 + `key`, merged back by key; a refused
request is noted and its groups keep what the assets hold (about 57 requests per page). softwares.* lands as the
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
# Every documented asset path (developer.lansweeper.com/docs/data-api/reference/types, all 112 groups, product-
# specific ones included: Citrix, AirWatch, SCCM, Intune, VM guests...), minus what names a person or holds a
# secret (owner rule): users.* / userRelations.* / userInGroups.* / bitLockerRecoveryKeys.*, assetBasicInfo.user* /
# userInfo.*, airWatchDevice / mobileDeviceManagement user name / e-mail / phone, IMEI / MEID / UDID,
# operatingSystem.annotatedUser / registeredUser / serialNumber and sccmAsset.osSerialNumber (the OS product id),
# serialNumbers.productKey, ipLocation share user / password, environments.userName / variableValue (may hold
# secrets), mappedDrives.userName, assetCustom.contact, cloudAssetCustom.owner, activeDirectoryInfo.managerId,
# softwares.currentUser, quickFixEngineerings.installedBy. processes.* is read as the scan's snapshot.
_PATHS = {
    "activeDirectoryGroups": 'description name type',
    "activeDirectoryInfo": 'comment company description isEnabled location ou',
    "aiDetections": 'category detectedAt source trigger',
    "airWatchApplications": 'applicationIdentifier buildVersion isManaged lastChanged name size status type version',
    "airWatchDevice": ('assetNumber availablePhysicalMemory batteryLevel complianceStatus compromisedStatus '
        'deviceFriendlyName deviceId enrollmentStatus isActivationLockEnabled isCloudBackupEnabled '
        'isDeviceDNDEnabled isDeviceLocatorEnabled isNetworkTethered isRoaming isSupervised '
        'lastChanged lastComplianceCheckOn lastCompromisedCheckOn lastEnrolledOn locationGroupName '
        'mobileCountryCode model osVersion ownership platform processorArchitecture serialNumber '
        'simMobileCountryCode systemIntegrityProtectionEnabled totalPhysicalMemory uuid virtualMemory'),
    "airWatchOrganizationGroup": ('admins country createdOn devices lastChanged lgLevel locale locationGroupType name '
        'organizationGroupId uuid'),
    "antiviruses": 'enabled lastChanged name upToDate',
    "assetBasicInfo": ('assetUnique cloudCategory cloudEnvId cloudEnvName cloudOrgId cloudOrgName cloudProvider '
        'cloudRegion cloudResourceId description domain firstSeen fqdn ipAddress lastActiveScan '
        'lastChanged lastIpScan lastLsAgent lastLsFallBack lastLsPush lastPerformanceScan '
        'lastSccmScan lastScheduled lastSeen lastTried lastTriggered lastUpdated lastWorkGroupScan '
        'lsAgentVersion lsPushVersion mac name onPremId origin scanServer scannerType sccmServer '
        'subType type typeGroup typeKey upTime'),
    "assetCustom": ('barCode branchOffice building cloudProperties cloudRelations.assetKey cloudRelations.name '
        'cloudRelations.type comment department deviceVersion dnsName fields.fieldKey fields.locked '
        'fields.name fields.value firmwareVersion ftpHeader hardwareVersion httpServer httpTitle '
        'httpsServer lastChanged lastFullBackup lastFullImage lastPatched location manufacturer model '
        'modelNumber orderNumber purchaseDate serialNumber sku softwareVersion sshServer stateKey '
        'stateName warrantyDate'),
    "assetGroups": 'assetGroupKey dynamic name',
    "autoruns": 'command commandName lastChanged location',
    "baseboards": 'hostingBoard lastChanged locationInChassis manufacturer product serialNumber type version',
    "batteries": ('availability capacityMultiplier chemistry designCapacity designVoltage deviceId lastChanged '
        'location manufactureDate manufacturer maxBatteryError name portable powerManagementSupported '
        'smartBatteryVersion status'),
    "bioses": ('address caption currentLanguage installableLanguage lastChanged manufacturer primaryBios '
        'releaseDate romSize runTimeSize serialNumber smbiosBiosVersion smbiosMajorVersion '
        'smbiosMinorVersion smbiosPresent version'),
    "bootConfigurations": ('bootDirectory bootMode bootRomVersion bootVolume caption configurationPath hash lastChanged '
        'scratchDirectory tempDirectory'),
    "buses": 'deviceId lastChanged number type',
    "cdromDrives": ('burnSupport burnUnderrunProtection cache caption cdWrite drive dvdWrite firmware '
        'interConnect lastChanged manufacturer media mount path readDvd writeStrategies'),
    "certificates": ('archived dnsNameList expirationDate friendlyName hasPrivateKey intendedPurposes issueBy '
        'issueTo issuer serialNumber signatureAlgorithm startDate store subjectAlternativeName '
        'subjectName template thumbprint version'),
    "citrixGuestInfo": ('extraInfo.key extraInfo.type extraInfo.value lastChanged live memorySize name numberOfCores '
        'state virtualBlockDevices.bootable virtualBlockDevices.currentlyAttached '
        'virtualBlockDevices.device virtualBlockDevices.empty virtualBlockDevices.mode '
        'virtualBlockDevices.qosAlgorithmParameters virtualBlockDevices.qosAlgorithmType '
        'virtualBlockDevices.qosSupportedAlgorithms virtualBlockDevices.runtimeProperties '
        'virtualBlockDevices.statusCode virtualBlockDevices.statusDetails '
        'virtualBlockDevices.storageLock virtualBlockDevices.type virtualBlockDevices.unpluggable '
        'virtualBlockDevices.userDevice virtualBlockDevices.virtualDiskImages.allowCaching '
        'virtualBlockDevices.virtualDiskImages.description '
        'virtualBlockDevices.virtualDiskImages.isASnapshot '
        'virtualBlockDevices.virtualDiskImages.location virtualBlockDevices.virtualDiskImages.managed '
        'virtualBlockDevices.virtualDiskImages.metaDataLatest '
        'virtualBlockDevices.virtualDiskImages.missing virtualBlockDevices.virtualDiskImages.name '
        'virtualBlockDevices.virtualDiskImages.onBoot virtualBlockDevices.virtualDiskImages.readOnly '
        'virtualBlockDevices.virtualDiskImages.shareable '
        'virtualBlockDevices.virtualDiskImages.storageLock virtualBlockDevices.virtualDiskImages.tags '
        'virtualBlockDevices.virtualDiskImages.type virtualBlockDevices.virtualDiskImages.used '
        'virtualBlockDevices.virtualDiskImages.virtualSize virtualInterfaces.currentlyAttached '
        'virtualInterfaces.defaultGateway virtualInterfaces.device virtualInterfaces.macAddress '
        'virtualInterfaces.macAutoGenerated virtualInterfaces.mtu virtualInterfaces.qosAlgorithmType '
        'virtualInterfaces.qosAlgorithms virtualInterfaces.statusCode virtualInterfaces.statusDetails '
        'xenServerAssetKey'),
    "citrixPoolInfo": ('appliances.description appliances.name highAvailability highAvailabilityAllowOvercommit '
        'highAvailabilityOvercommitted livePatching networks.bridge networks.description networks.mtu '
        'networks.serviceName networks.tags otherConfigurations.isCustomField otherConfigurations.key '
        'otherConfigurations.value patches.afterApplyGuidance patches.applied patches.description '
        'patches.name patches.size patches.version policyNoVendorDevice redoLog restrictions.key '
        'restrictions.value storages.clustered storages.contentType storages.description '
        'storages.isToolsStorage storages.localCache storages.name storages.size storages.tags '
        'storages.type storages.used storages.virtualAllocation tags workloadBalancing '
        'workloadBalancingVerifyCert'),
    "citrixXenServerInfo": ('citrixPoolAssetKey crashDumps.size crashDumps.timestamp description edition enabled hostName '
        'ipAddress isMaster memoryFree memoryOverhead memorySize name patches.appliedAt '
        'patches.description patches.name patches.size patches.version pcis.deviceId pcis.lastChanged '
        'pcis.manufacturer pcis.name pcis.subSystemManufacturer pcis.subSystemName pcis.type '
        'physicalCpus.family physicalCpus.manufacturer physicalCpus.model physicalCpus.modelName '
        'physicalCpus.numberOfCpus physicalCpus.speed physicalCpus.stepping '
        'physicalInterfaces.currentlyAttached physicalInterfaces.defaultGateway '
        'physicalInterfaces.deviceName physicalInterfaces.disallowUnplug physicalInterfaces.ipAddress '
        'physicalInterfaces.lastChanged physicalInterfaces.macAddress physicalInterfaces.mtu '
        'physicalInterfaces.speed physicalInterfaces.subnetMask physicalInterfaces.vendor '
        'schedulerPolicy sslLegacy storages.clustered storages.contentType storages.description '
        'storages.isToolsStorage storages.localCache storages.name '
        'storages.physicalBlockDevices.currentlyAttached storages.physicalBlockDevices.location '
        'storages.physicalBlockDevices.type storages.physicalBlockDevices.version storages.size '
        'storages.tags storages.type storages.used storages.virtualAllocation'),
    "cloudAssetCustom": 'acquisitionType costCenter industry invoiceNumber purchaseOrderDate vendorName',
    "codecs": 'description fileName group manufacturer version',
    "components": 'caption categoryId',
    "computerSystems": ('adminPasswordStatus automaticResetBootOption automaticResetCapability bootOptionOnLimit '
        'bootOptionOnWatchDog bootRomSupported chassisBootupState currentTimeZone daylightInEffect '
        'domainRole enableDaylightSavingsTime frontPanelResetStatus infraredSupported '
        'keyboardPasswordStatus lastChanged manufacturer model networkServerModeEnabled partOfDomain '
        'pauseAfterReset powerOnPasswordStatus powerState powerSupplyState productName '
        'resetCapability resetCount resetLimit role serial sku systemType thermalState wakeupType'),
    "datastoreClusters": ('capacity datastoreClusterConfigurations.enabled datastoreClusterConfigurations.name '
        'datastoreClusterKey datastoreClusterOverrides.behaviour datastoreClusterOverrides.enabled '
        'datastoreClusterOverrides.intraVmAffinity datastoreClusterOverrides.intraVmAntiAffinity '
        'defaultIntraVmAffinity defaultVmBehaviour drsEnabled freeSpace internalKey '
        'ioLatencyThreshold ioLoadBalanceEnabled ioLoadImbalanceThreshold loadBalanceInterval '
        'minSpaceUtilizationDifference name spaceUtilizationThreshold'),
    "datastores": ('accessible datastoreClusterKey datastoreKey internalKey maintenanceMode maxFileSize '
        'maxMemoryFileSize maxPhysicalRdmFileSize maxVirtualDiskCapacity maxVirtualRdmFileSize '
        'multipleHostAccess type uncommitted'),
    "desktops": ('borderWidth dragFullWindows iconSpacing iconTitleFaceName iconTitleSize iconTitleWrap name '
        'pattern screenSaverActive wallpaper wallpaperStretched wallpaperTiled'),
    "deviceActionResults": 'actionName actionState lastUpdatedDateTime',
    "deviceApplications": 'deviceCount displayName intuneId sizeInByte version',
    "diskPartitions": ('available blockSize bootPartition bootable diskIndex fileSystem index lastChanged mountedOn '
        'numberOfBlocks primaryPartition size startingOffset type used'),
    "displayConfigurations": ('bitsPerPel displayFlags displayFrequency driverVersion logPixels name pelsHeight pelsWidth '
        'specificationVersion'),
    "displayControllerConfigurations": ('bitsPerPixel caption colorPlanes deviceEntriesInAColorTable deviceSpecificPens '
        'horizontalResolution refreshRate verticalResolution videoMode'),
    "environments": 'name',
    "errors": 'lastChanged text type',
    "esxiClusters": ('effectiveCpu effectiveMemory name numCpuCores numCpuThreads numEffectiveHosts numHosts '
        'totalCpu totalMemory'),
    "features": 'addedDate caption lastChanged name',
    "fileProperties": 'companyName creationDate found lastAccessed lastChanged lastModified pathfull size version',
    "graphicsCards": ('adapterCompatibility adapterRam availability caption currentBitsPerPixel '
        'currentHorizontalResolution currentNumberOfColors currentRefreshRate currentScanMode '
        'currentVerticalResolution deviceId deviceSpecificPens driverVersion lastChanged manufacturer '
        'maxRefreshRate minRefreshRate monochrome numberOfColorPlanes subSystemManufacturer '
        'subSystemName type videoArchitecture videoMemoryType videoModeDescription'),
    "hardDisks": ('bytesPerSector firmwareRevision hctl hotplug interfaceType lastChanged majmin manufacturer '
        'model name partitions sectorsPerTrack serialNumber size status totalCylinders totalHeads '
        'totalSectors totalTracks tracksPerCylinder'),
    "hyperVGuests": ('enabledState guestAssetKey healthState hostAssetKey lastChanged memorySize name '
        'networks.lastChanged networks.macAddress'),
    "ideControllers": 'caption lastChanged manufacturer protocolSupported',
    "infraredDevices": 'availability caption errorCode manufacturer protocolSupported userConfig',
    "ipLocation": 'endIp ipLocation packageShare realEnd realStart shareKeyHash startIp',
    "keyboards": ('caption configManagerErrorCode configManagerUserConfig description lastChanged layout '
        'numberOfFunctionKeys'),
    "logicalDisks": ('cachingType caption compressed creationMethod creationSourceType datastoreKey description '
        'diskType driveType fileSystem freeSpace isDiskEncryptionEnabled isWriteAcceleratorEnabled '
        'lastChanged mountedOn osType region size state storageAccountType tags timeCreated url '
        'volumeName volumeSerialNumber zone'),
    "mappedDrives": 'autoMounted driveLetter lastChanged mountedFrom name remotePath type',
    "memoryArrays": ('correctionError currentInterleave lastChanged location maxMemoryModuleSize numberOfSlots '
        'supportedInterleave supportedTypes tag totalSize use'),
    "memoryModules": ('configuredClockSpeed dataWidth formFactor interleaveDatadepth interleavePosition lastChanged '
        'locator manufacturer name partNumber positionInRow serialNumber set size sku speed status '
        'totalWidth type typeDetail voltage'),
    "mobileDeviceManagement": ('azureADDeviceId container.appId container.intuneAccount deviceCategoryDisplayName '
        'deviceEnrollmentType deviceName deviceRegistrationState easActivationDateTime easDeviceId '
        'freeStorageSpaceInBytes intuneId isAzureADRegistered isEasActivated isEncrypted isSupervised '
        'lastSyncDateTime managedDeviceOwnerType manufacturer model operatingSystem osVersion '
        'safeMode serialNumber subscriberCarrier totalStorageSpaceInBytes virtualSecureMode '
        'wiFiMacAddress windowsPE'),
    "modems": ('attachedTo caption countryselected externalModem lastChanged maxBaudRateToPhone '
        'maxBaudRateToSerialPort providerName'),
    "monitorData": ('acFreq acVoltage aspectRatio averageWattUsage creationDate current diagonal '
        'displayPortVersion displayTech energyClass hasCamera hasSpeakers hasUsbHub hdType '
        'hdmiVersion height manufacturer maxResolution maxWattUsage model numberOfDisplayPorts '
        'numberOfDvi numberOfHdmi numberOfUsbUpstream numberOfVga panel refreshRate responseTime '
        'sdrPer1000U size standbyWattUsage usbTypeADownstream usbUpstream wattPowerSave '
        'wattUsageWhenOff width'),
    "monitors": ('builtIn coreImage depth deviceId deviceType displayType lastChanged main manufactureDate '
        'manufacturer mirror model name online pixelsPerXLogicalInch pixelsPerYLogicalInch '
        'pnpDeviceId quartzExtreme resolution serialNumber'),
    "networkAdapters": 'lastChanged macAddress manufacturer name netConnectionId netEnabled speed',
    "networkClients": 'caption manufacturer name',
    "networks": ('appliedDnsServers attachTime broadCast configuration.fqdn '
        'configuration.hasAssignedLoadBalancer configuration.idleTimeoutInMinutes '
        'configuration.isPrimary configuration.leafDomainLabel configuration.name '
        'configuration.privateIpAddress configuration.privateIpAddressVersion '
        'configuration.privateIpAlLocationMethod configuration.publicIpAddress '
        'configuration.publicIpAddressVersion configuration.publicIpAlLocationMethod '
        'configuration.reverseFqdn configuration.state connection.key connection.lastSeen '
        'databasePath defaultGateway deleteOnTermination description dhcpEnabled dhcpServer dnsDomain '
        'dnsDomainSuffixSearchOrder dnsEnabledForWinsResolution dnsHostName dnsServerSearchOrder '
        'dnsServers domainDnsRegistrationEnabled fullDnsRegistrationEnabled gatewayCostMetric group '
        'iPv6Prefix internalDnsNameLabel internalDomainNameSuffix internalFqdn internalKey '
        'ipAddressV4 ipAddressV6 ipConnectionMetric ipEnabled ipFilterSecurityEnabled '
        'ipPortSecurityEnabled ipSecPermitIpProtocols ipSecPermitTcpPorts '
        'isAcceleratedNetworkingEnabled isIpForwardingEnabled isPrimaryNetworkInterface lastChanged '
        'linkEncap macAddress master mtu networkInterfaceId qDisc region requesterManaged scope '
        'serviceName serviceOrder sourceDestCheck speed state subnetMask tags type '
        'winsEnableLmHostsLookUp winsPrimaryserver winsSecondaryServer'),
    "oidData": 'description oid value',
    "onBoardDevices": 'description deviceType enabled lastChanged tag',
    "operatingSystem": ('activeTimeRanges.activeTime activeTimeRanges.date annotatedAssetId annotatedLocation '
        'bootStatus buildNumber buildRevNumber buildType caption codeset countryCode currentTimezone '
        'dataExecutionPrevention32BitApplications dataExecutionPreventionAvailable '
        'dataExecutionPreventionDrivers dataExecutionPreventionSupportPolicy debug deviceId '
        'encryptionLevel foregroundApplicationBoost hostName installDate language lastChanged '
        'lastEnrollmentTime maxProcessMemorySize name notes numberOfLicensedUsers orgUnitPath '
        'organization osDiskSizeInMb osType otherTypeDescription productType secureVirtualMemory '
        'servicePack servicePackMajorVersion servicePackMinorVersion sizeStoredInPagingFiles status '
        'supportEndDate systemDevice systemDrive totalVirtualMemorySize totalVisibleMemorySize '
        'version willAutoRenew windowsDirectory x86x64Kernel'),
    "operatingSystemRecoveryConfigurations": ('autoReboot debugFilepath debugInfoType kernelDumpOnly lastChanged miniDumpDirectory '
        'overwriteExistingDebugFile sendAdminAlert writeDebugInfo writeToSystemlog'),
    "otData": ('busConfig.isMainModule busConfig.name busConfig.number busConfig.parent busConfig.size '
        'busConfig.slotNumber busConfig.slotWidth busConfig.startIndex busConfig.type '
        'extendedInfo.name extendedInfo.value firmwareHistory.firmware firmwareHistory.from '
        'firmwareHistory.to firmwareVersion isMainModule isNetworkNode moduleType partNumber '
        'routePath'),
    "pageFiles": 'caption initialSize maximumSize path size',
    "pcmciaControllers": 'caption errorCode lastChanged manufacturer protocolSupported userConfig',
    "performanceInformation": 'gamingGraphicsScore graphicsScore memoryScore primaryHardDiskScore processorScore',
    "pnpSignedDrivers": ('description deviceClass deviceId deviceName driverProviderName driverVersion friendlyName '
        'hardwareId pdo'),
    "pointingDevices": 'caption deviceInterface lastChanged manufacturer numberOfButtons pointingType',
    "portConnectors": ('availability caption configManagerErrorCode configManagerUserConfig connectorType deviceId '
        'externalReferenceDesignator internalReferenceDesignator isBinary lastChanged maxBaudRate '
        'maxSpeed maximumInputBufferSize maximumOutputBufferSize osAutoDiscovered portConnectorType '
        'powerManagementSupported protocolSupported providerType type'),
    "printerDrivers": 'driverPath driverVersion hardwareId name printProcessor provider version',
    "printerInfo": 'status totalColorPages totalMonoPages totalPages',
    "printers": ('caption enableBidi horizontalResolution lastChanged local location network portName '
        'shareName status verticalResolution'),
    "processes": 'caption commandLine executablePath priority threadCount',
    "processors": ('addressSizes addressWidth architecture availability bogoMips byteOrder caption '
        'currentClockSpeed currentSpeed dataWidth deviceId externalClock family id l1dCacheSize '
        'l1iCacheSize l2CacheSize l2CacheSpeed l3CacheSize lastChanged level manufacturer '
        'maxClockSpeed minimumClockSpeed model modelType name numberOfCores numberOfLogicalProcessors '
        'opModes processorId revision serialNumber socket status stepping threadsPerCore type '
        'upgradeMethod version virtualization voltage voltageCaps'),
    "quickFixEngineerings": 'description hotFixId installedOn lastChanged',
    "recognitionInfo": ('brand brandMetadata.warrantyUrl model modelMetadata.endOfLifeDate '
        'modelMetadata.endOfSupportDate modelMetadata.name modelMetadata.releaseDate osMetadata.build '
        'osMetadata.endOfLifeDate osMetadata.endOfSupportDate osMetadata.fullName osMetadata.name '
        'osMetadata.releaseDate osMetadata.version'),
    "reconciliationSources": 'sourceId sourceTag',
    "reconciliations": 'confidence entityId fields.key fields.value lastUpdate rule sourceId sourceName sourceType',
    "registries": 'lastChanged registryPath value valueName',
    "relations": 'childAssetKey comment endDate id isParent lastChanged name parentAssetKey startDate typeKey',
    "resourceGroup": ('assetKey key lastChanged name networkSecurityGroups.lastChanged networkSecurityGroups.name '
        'networkSecurityGroups.region networkSecurityGroups.securityRules.access '
        'networkSecurityGroups.securityRules.description '
        'networkSecurityGroups.securityRules.destinationAddressPrefix '
        'networkSecurityGroups.securityRules.destinationPortRange '
        'networkSecurityGroups.securityRules.direction networkSecurityGroups.securityRules.name '
        'networkSecurityGroups.securityRules.priority networkSecurityGroups.securityRules.protocol '
        'networkSecurityGroups.securityRules.ruleType '
        'networkSecurityGroups.securityRules.sourceAddressPrefix '
        'networkSecurityGroups.securityRules.sourcePortRange '
        'networkSecurityGroups.securityRules.state networkSecurityGroups.state '
        'networkSecurityGroups.tags region state subscriptionId tags'),
    "sccmAsset": ('biosSerialNumber cpuManufacturer csdVersion fullDomainName lastScanDate normSpeed '
        'numberOfCores numberOfProcessors operatingSystemNameandVersion osCaption osManufacturer '
        'osName osVersion pcManufacturer pcModel resourceDomainORWorkgroup resourceId '
        'sccmNetworkAdapters.index sccmNetworkAdapters.ipAddress sccmNetworkAdapters.ipSubnet '
        'sccmNetworkAdapters.macAddress sccmNetworkAdapters.serviceName sccmSite.buildNumber '
        'sccmSite.code sccmSite.name sccmSite.serverAssetKey sccmSite.status sccmSite.version '
        'totalPhysicalMemory'),
    "sccmServerInfo": 'domain serverName',
    "scsiControllers": 'availability caption lastChanged manufacturer protocolSupported',
    "securityGroups": ('description groupId lastChanged name ownerId permissions.fromPort permissions.ipProtocol '
        'permissions.ipRanges.cidrIp permissions.ipRanges.description '
        'permissions.ipRanges.lastChanged permissions.isInbound permissions.lastChanged '
        'permissions.toPort'),
    "serialNumbers": 'lastChanged product productIdentity',
    "services": 'caption lastChanged pathName startMode startName state',
    "shares": ('caption hash lastChanged name path sharePermissions.denyAccess sharePermissions.fullAccess '
        'sharePermissions.lastChanged sharePermissions.readAccess sharePermissions.trustee '
        'sharePermissions.writeAccess type'),
    "snmpInfos": ('defaultGateway interfaceAdminStatus interfaceAlias interfaceDescription interfaceIndex '
        'interfaceIpAddress interfaceMacAddress interfaceMask interfaceMtu interfaceName '
        'interfaceOperStatus interfaceSpeed interfaceType lastChanged portName upLink vLan'),
    "softwares": ('architecture category cpe edition error installDate installType language lastChanged '
        'marketVersion msi name operatingSystem publisher shortVersion status type unspsc version'),
    "soundDevices": 'caption lastChanged manufacturer',
    "sqlServers": ('authentication cluster.name dataPath databases.dataFilesSizeKb databases.lastChanged '
        'databases.logFilesSizeKb databases.logFilesUsedSizeKb databases.name displayVersion '
        'fileVersion installPath instanceId instanceName isClustered isWow64 language lastChanged '
        'serviceName services.name services.startupType services.state skuName spLevel version'),
    "systemDrivers": 'caption name pathName serviceType startMode state',
    "systemEnclosures": ('chassisName lastChanged lockPresent machineModel machineName manufacturer platformUUID '
        'securityStatus serialNumber smbiosAssetTag smcVersionSystem version'),
    "systemProducts": 'uuid version',
    "tapeDrives": ('availability caption compression defaultBlockSize lastChanged manufacturer maxBlockSize '
        'maxMediaSize maxPartitionCount mediaType minBlockSize needsCleaning numberOfMediaSupported '
        'padding'),
    "tonerInformation": 'lastChanged tonerColorName tonerColorNr tonerMaximum tonerName tonerNr tonerRemaining',
    "tpms": ('family firmwareVersion isActivatedInitialValue isEnabledInitialValue isOwnedInitialValue '
        'lastChanged manufacturerCode manufacturerVersion manufacturerVersionInfo modelNumber '
        'physicalPresenceVersionInfo specLevel specVersion vendorSpecific'),
    "ups": ('agentSoftwareVersion alarmsPresent attachedDevices batteryCurrent batteryStatus '
        'batteryTemperature batteryVoltage estimatedChargeRemaining estimatedMinutesRemaining '
        'lastChanged manufacturer model name secondsOnBattery upsSoftwareVersion'),
    "usbControllers": 'caption lastChanged manufacturer supportedProtocol',
    "usbDevices": ('caption description deviceId lastChanged manufacturer name pnpClass pnpDeviceId present '
        'service status'),
    "vCenter": 'dataCenter.dataCenterKey dataCenter.internalKey dataCenter.name vCenterKey',
    "virtualMachine": ('adminDisabled ami.architecture ami.creationDate ami.description ami.enaSupport '
        'ami.hypervisor ami.imageId ami.imageLocation ami.imageOwnerAlias ami.imageType '
        'ami.lastChanged ami.name ami.ownerId ami.platform ami.public ami.rootDeviceName '
        'ami.rootDeviceType ami.sriovNetSupport ami.state ami.stateReason ami.virtualizationType '
        'architecture assetKey availabilityZone biosDate biosVersion bootDiagnosticsStorageUri '
        'bootTime connectionState coreCount cpuCredits cpuMhz cpuModel cpuPackagesDescriptions '
        'dataCenterKey defaultGateway dhcp diskImageOffer diskImagePublisher diskImageSku '
        'diskImageVersion dnsAddresses domainName elasticGpu.health elasticGpu.state elasticGpu.type '
        'enaSupport environment esxiKey groupName guestFullName guestSnapshots.createTime '
        'guestSnapshots.internalKey guestSnapshots.name host.autoPlacement host.availabilityZone '
        'host.availableCapacity host.availableVCpus host.cores host.hostId host.instanceType '
        'host.lastChanged host.releaseTime host.sockets host.state host.totalCapacity host.totalVCpus '
        'hostMaxVirtualDiskCapacity hostName hyperVisor imageId instanceId instanceProfileArn '
        'instanceType internalKey ipAddress ipv4Address isBootDiagnosticsEnabled isManagedDiskEnabled '
        'isManagedServiceIdentityEnabled isRunning kernel keyPairName lastChanged launchTime '
        'licenseType lifeCycle managedServiceIdentityType managementServerIp maxDataDiskCount '
        'memorySize model name numCpuCores numCpuPkgs numCpuThreads numEthernetCards numHbas numNics '
        'numberOfCores numberOfDisks platform port powerState privateDNSName privateIPAddress '
        'productCode.id productCode.type publicDnsName publicIpAddress ramdiskId region '
        'resourceDiskSizeInMb resourceGroupKey rootDeviceName rootDeviceType serial size '
        'sourceDestCheck sriovNetSupport sslThumbprint state stateReason stateTransitionReason '
        'subnetKey tags.key tags.value threadsPercore toolsRunningStatus toolsVersion '
        'toolsVersionStatus upTime vendor version virtualMachineExtensions.name '
        'virtualMachineExtensions.type virtualMachineExtensions.typeHandlerVersion virtualNetworkKey '
        'virtualizationType vmwareServerId'),
    "virtualNetworks": ('awsContainerId instanceTenancy internalKey ipAddressV4 ipAddressV6 isDdosProtectionEnabled '
        'isDefault isVmProtectionEnabled lastChanged macAddress mtu name region serviceName speed '
        'state subnetMask subnets.addressPrefix subnets.availabilityZone '
        'subnets.availableIpAddressCount subnets.cidrBlock subnets.configuration.fqdn '
        'subnets.configuration.hasAssignedLoadBalancer subnets.configuration.idleTimeoutInMinutes '
        'subnets.configuration.isPrimary subnets.configuration.leafDomainLabel '
        'subnets.configuration.name subnets.configuration.privateIpAddress '
        'subnets.configuration.privateIpAddressVersion '
        'subnets.configuration.privateIpAlLocationMethod subnets.configuration.publicIpAddress '
        'subnets.configuration.publicIpAddressVersion subnets.configuration.publicIpAlLocationMethod '
        'subnets.configuration.state subnets.defaultForaz subnets.ipv6CidrBlocks.ipv6CidrBlock '
        'subnets.ipv6CidrBlocks.lastChanged subnets.ipv6CidrBlocks.state subnets.lastChanged '
        'subnets.mapPublicIpOnLaunch subnets.name subnets.region subnets.state subnets.subnetId tag '
        'type virtualNetworkKey vpcId'),
    "vmwareProductInfo": ('apiType apiVersion build fullName instanceUuid licenseProductName licenseProductVersion '
        'localeVersion localebuild name operatingSystemType productLineId vendor version'),
    "volumeGroups": ('format free logicalVolumes.blockDevice logicalVolumes.deviceMapperPath logicalVolumes.name '
        'logicalVolumes.relatedGroup logicalVolumes.size logicalVolumes.uuid name permissions '
        'physicalVolumes.free physicalVolumes.name physicalVolumes.relatedGroup physicalVolumes.size '
        'physicalVolumes.used physicalVolumes.uuid size status uuid'),
    "volumes": ('attachTime attachmentState automount blockSize compressed creationDate deleteOnTermination '
        'device driveLetter driveType encrypted errorMethodology fileSystem freeSpace indexingEnabled '
        'iops label lastChanged mountPoint name pageFilePresent protectionStatus size snapshotId '
        'state supportsDiskQuotas supportsFileBasedCompression type volumeId volumeType'),
    "vulnerabilities": 'cve',
    "warranties": ('details.endDate details.lastChanged details.serviceType details.startDate error forceUpdate '
        'lastWarrantySuccess lastWarrantyTry purchaseCountry shipDate'),
    "windowsClusterNode": ('lastChanged windowsCluster.fqdn windowsCluster.ipAddress windowsCluster.key '
        'windowsCluster.name'),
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

    def _read(self, fields: List[str], limit: int, on_page=None) -> List[Dict[str, Any]]:
        """Up to `limit` assets with `fields`; with `on_page`, each page goes to it as it arrives and is not kept
        (a count placeholder per item is returned, so the caller still sees how many were read)."""
        items: List[Any] = []
        page, cursor = "FIRST", None
        while len(items) < limit:
            res = (self._gql(_assets_query(self._site_id(), page, cursor, fields)).get("site") or {}) \
                .get("assetResources") or {}
            got = [i for i in res.get("items") or [] if isinstance(i, dict)][:limit - len(items)]
            if on_page:
                on_page(got)
                items.extend([None] * len(got))
            else:
                items.extend(got)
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
            unmatched = [0]

            def merge(page: List[Dict[str, Any]]) -> None:  # each page merged as it arrives, never a whole chunk held
                for i in page:
                    if str(i.get("key")) in by_key:
                        _merge(by_key[str(i.get("key"))], i)
                    else:
                        unmatched[0] += 1
            got = kit.extra_read(self, what, lambda: self._read(fields, limit, merge), limit=limit + 1)
            if got is None:
                missing.update(f.split(".")[0] for f in fields[1:])
                continue
            kit.unmatched(self, what, unmatched[0])
        cis = [_to_ci(i, missing) for i in items]
        for ci in cis:  # a part not read (refused, or failed part-way) keeps what the assets hold
            ci.partial = bool(missing)
        return cis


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
    for k in ("softwares", "vulnerabilities", "quickFixEngineerings", "relations", "processes"):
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
