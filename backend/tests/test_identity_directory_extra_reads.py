"""Identity / directory connectors read everything their vendor's API gives about a device, link it to the asset
that already exists, and count what they could not link (owner rule: "if a connector gives 10 and we get 9, that
is wrong"; linkage must be visible).

Real HTTP against the strict vendor mock (an unknown path answers 404, like a permission the app lacks), the real
sync runner and a real SQLAlchemy session. Vendor records follow each vendor's API reference:
- Entra: Intune managedDevices (+ single-GET properties and windowsProtectionState through $batch), detectedApps and
  their managedDevices, and the Entra /devices objects.
- JumpCloud: v1 /systems and the v2 System Insights tables (system_info, bitlocker_info, patches, programs, ...).
- Google: Cloud Identity devices (Endpoint Verification desktops) and Directory API mobile apps.
Event / user reads follow every page past the old per-adapter page caps.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-identity-directory-extra-reads")

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, GRCUser, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import auth0, keycloak, onelogin
from grc.modules.connectors.providers.directories import JumpCloudDirectoryAdapter, OneLoginDirectoryAdapter
from grc.modules.connectors.providers.entra import EntraAdapter
from grc.modules.connectors.providers.google_workspace import (
    CHROMEOS_SCOPE, ENDPOINT_SCOPE, MOBILE_SCOPE, REPORTS_SCOPE, GoogleWorkspaceAdapter)
from grc.modules.connectors.providers.jumpcloud import JumpCloudAdapter
from grc.modules.risk_posture import telemetry as tel

from tests.test_connectors_identity import ENTRA, GOOGLE, JC, _mk
from tests.vendor_mock import VendorMock, bearer

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
OLD = (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__, GRCUser.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _conn(provider, category):
    return SimpleNamespace(id=9, tenant_id=1, category=category, integration_type=provider,
                           provider_config={}, last_sync_at=None)


def _factors(asset):
    cat = tel.catalog()
    t = tel.asset_telemetry(asset, {"now": datetime.utcnow(), "by_asset": {}}, tel.default_config(cat), cat=cat)
    return {f["factor"]: f for f in t["factors"]}


# ─── Microsoft Entra ID: Intune + Entra devices ───────────────────────────────

MANAGED = [
    {"id": "md-1", "deviceName": "WS-0142", "operatingSystem": "Windows", "osVersion": "10.0.22631.4602",
     "serialNumber": "5CG1", "azureADDeviceId": "aad-1", "complianceState": "noncompliant", "isEncrypted": False,
     "lastSyncDateTime": NOW, "managedDeviceOwnerType": "company", "manufacturer": "HP", "model": "EliteBook 840",
     "ethernetMacAddress": None, "physicalMemoryInBytes": 0, "userPrincipalName": "ana@bank.com",
     "deviceHealthAttestationState": {"bitLockerStatus": "Off", "secureBoot": "enabled", "bootDebugging": "disabled",
                                      "testSigning": "disabled", "codeIntegrity": "enabled", "tpmVersion": "2.0"},
     "configurationManagerClientEnabledFeatures": {"inventory": True, "compliancePolicy": False}},
    {"id": "md-2", "deviceName": "iPhone-7", "operatingSystem": "iOS", "osVersion": "18.1", "serialNumber": "F2LX9",
     "complianceState": "compliant", "isEncrypted": True, "lastSyncDateTime": NOW, "model": "iPhone 15",
     "manufacturer": "Apple"},
]
PROTECTION = {"@odata.context": "x", "id": "md-1", "malwareProtectionEnabled": True, "realTimeProtectionEnabled": False,
              "tamperProtectionEnabled": True, "signatureUpdateOverdue": True, "deviceState": "rebootPending",
              "engineVersion": "1.1.24090.11", "signatureVersion": "1.419.1", "productStatus": "avSignaturesOutOfDate",
              "quickScanOverdue": False, "isVirtualMachine": False}
APPS = [{"id": "app-1", "displayName": "Google Chrome", "version": "120.0.1", "publisher": "Google LLC",
         "platform": "windows", "deviceCount": 2, "sizeInByte": 1},
        {"id": "app-2", "displayName": "7-Zip", "version": "23.01", "publisher": "Igor Pavlov", "platform": "windows",
         "deviceCount": 1, "sizeInByte": 1}]
ENTRA_DEVICES = [
    {"id": "obj-1", "deviceId": "aad-1", "displayName": "WS-0142", "isCompliant": False, "isManaged": True,
     "trustType": "AzureAd", "accountEnabled": True, "operatingSystem": "Windows", "approximateLastSignInDateTime": NOW},
    {"id": "obj-9", "deviceId": "aad-9", "displayName": "SRV-HYBRID-01", "isCompliant": None, "isManaged": False,
     "trustType": "ServerAd", "operatingSystem": "Windows Server", "operatingSystemVersion": "10.0.20348",
     "approximateLastSignInDateTime": OLD, "manufacturer": "Dell Inc.", "model": "PowerEdge R650",
     "registrationDateTime": OLD},
]


SIGNINS = [  # signIn resources (Graph v1.0): deviceDetail.displayName names the device used
    {"id": "s1", "createdDateTime": NOW, "userPrincipalName": "ana@bank.com", "ipAddress": "203.0.113.7",
     "status": {"errorCode": 0}, "deviceDetail": {"displayName": "WS-0142", "deviceId": "aad-1"}},
    {"id": "s2", "createdDateTime": NOW, "userPrincipalName": "ana@bank.com", "ipAddress": "203.0.113.7",
     "status": {"errorCode": 0}, "deviceDetail": {"displayName": "KIOSK-9"}},
    {"id": "s3", "createdDateTime": NOW, "userPrincipalName": "bo@bank.com", "ipAddress": "203.0.113.8",
     "status": {"errorCode": 0}, "deviceDetail": {}},
]


def _batch_reply(r):
    out = []
    for q in r.json["requests"]:
        url = q["url"]
        if url.startswith("/deviceManagement/managedDevices/md-1?$select="):
            body = {"id": "md-1", "ethernetMacAddress": "00155D010203", "physicalMemoryInBytes": 17179869184}
        elif url.startswith("/deviceManagement/managedDevices/md-2?$select="):
            body = {"id": "md-2", "ethernetMacAddress": None, "physicalMemoryInBytes": 0}
        elif url == "/deviceManagement/managedDevices/md-1/windowsProtectionState":
            body = PROTECTION
        elif url == "/deviceManagement/detectedApps/app-1/managedDevices?$select=id":
            body = {"value": [{"id": "md-1"}, {"id": "md-gone"}]}   # md-gone: not in the managed-device read
        elif url == "/deviceManagement/detectedApps/app-2/managedDevices?$select=id":
            body = {"value": [{"id": "md-1"}]}
        else:
            out.append({"id": q["id"], "status": 404, "body": {"error": {"code": "NotFound"}}})
            continue
        out.append({"id": q["id"], "status": 200, "body": body})
    return {"responses": out}


def _entra_mock(monkeypatch):
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com")
    m.route("POST", "/t1/oauth2/v2.0/token", reply={"token_type": "Bearer", "expires_in": 3599, "access_token": "g1"})
    g = bearer("g1")
    m.route("GET", "/v1.0/auditLogs/signIns", auth=g, query={"$top", "$orderby", "$filter"}, reply={"value": SIGNINS})
    m.route("GET", "/v1.0/deviceManagement/managedDevices", auth=g, query={"$top"}, reply={"value": MANAGED})
    m.route("GET", "/v1.0/deviceManagement/detectedApps", auth=g, reply={"value": APPS})
    m.route("GET", "/v1.0/devices", auth=g, query={"$top"}, reply={"value": ENTRA_DEVICES})
    m.route("POST", r"/v1\.0/\$batch", auth=g, json={"requests"}, reply=_batch_reply)
    m.start(monkeypatch)
    return m


def test_entra_reads_every_device_report_onto_the_matching_assets(monkeypatch, db):
    ws = ITAsset(tenant_id=1, name="ws-0142", asset_type="workstation", serial_number="5CG1",
                 os_version="Windows 11 Pro (agent)")
    srv = ITAsset(tenant_id=1, name="SRV-HYBRID-01", host_name="SRV-HYBRID-01", asset_type="server")
    db.add_all([ws, srv])
    db.commit()
    m = _entra_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_mk(EntraAdapter, **ENTRA), _conn("entra", "identity"), db)
    finally:
        m.stop()
    assert res.success and not res.errors and "devices_error" not in res.details
    # md-1 -> the existing serial match, aad-9 -> the existing host-name match, md-2 is new: no duplicate asset
    assert res.details["assets"] == {"devices": 3, "created": 1, "updated": 2, "software_lists": 1}
    assert db.query(ITAsset).count() == 3
    assert res.details["unmatched"] == {"Intune detected apps": 1,             # md-gone counted, not dropped
                                        "sign-in events naming a host not in inventory": 1}   # KIOSK-9
    # the sign-in naming WS-0142 links to that asset through Risk Posture's matcher (case-insensitive host name)
    assert tel.match_asset(db, 1, {"host": "WS-0142", "ip": "203.0.113.7"}).id == ws.id
    assert res.details["extra_reads"]["Windows protection state"] == "1 of 1 read"

    db.refresh(ws)
    sec = ws.platform_properties["connector_entra"]
    d = sec["data"]
    assert (d["entra_compliant"], d["trust_type"], d["av_realtime"], d["dha_bitlocker"]) == (False, "AzureAd", False, "Off")
    assert d["ram_bytes"] == 17179869184 and d["detected_apps"] == 2
    assert ws.primary_mac == "00:15:5d:01:02:03" and ws.os_version == "Windows 11 Pro (agent)"   # agent value kept
    assert "bank.com" not in str(sec)                                                          # UPN never kept
    assert {p["name"] for p in ws.detected_software_json} == {"Google Chrome", "7-Zip"}
    assert ws.platform_properties["defender"]["data"]["realtime_protection"] is False
    assert ws.platform_properties["defender"]["source"] == "connector"
    f = _factors(ws)
    assert f["entra__compliance"]["score"] == 1.0 and f["entra__encrypted"]["score"] == 1.0
    assert f["entra__av_signatures_overdue"]["score"] == 1.0 and f["entra__av_device_state"]["score"] == 0.4
    assert f["entra__dha_secure_boot"]["score"] == 0.0 and f["realtime_off"]["score"] == 1.0
    # one vendor fact scores once: Entra's isCompliant / BitLocker attestation / antivirus switches are shown only
    assert not {"entra__entra_compliant", "entra__dha_bitlocker", "entra__av_on", "entra__av_realtime",
                "entra__av_tamper", "entra__entra_rooted"} & set(f)
    # every built-in rule names the connector and its field (Risk Posture shows which field raised the score)
    assert f["entra__av_device_state"]["label"].startswith("Microsoft Entra ID: ")
    assert f["entra__av_device_state"]["source"].endswith("connector_entra.data.av_device_state")

    db.refresh(srv)
    s = srv.platform_properties["connector_entra"]["data"]
    assert (s["trust_type"], s["entra_managed"]) == ("ServerAd", False)
    assert srv.manufacturer == "Dell Inc." and srv.model == "PowerEdge R650"
    sf = _factors(srv)
    assert sf["entra__entra_managed"]["score"] == 1.0 and sf["entra__entra_last_signin"]["score"] == 1.0


def test_entra_antivirus_off_drops_only_the_block_intune_wrote(monkeypatch, db):
    from grc.services.connector_asset import land_host_reads
    mine = ITAsset(tenant_id=1, name="ws-0142", asset_type="workstation", serial_number="5CG1")
    agent = ITAsset(tenant_id=1, name="iphone-7", asset_type="workstation", serial_number="F2LX9")
    db.add_all([mine, agent])
    land_host_reads(mine, {"defender": {"antivirus_enabled": True}}, "entra")
    agent.platform_properties = {"defender": {"status": "discovered", "data": {"antivirus_enabled": True}}}
    db.commit()
    global PROTECTION
    on, PROTECTION = PROTECTION, {**PROTECTION, "malwareProtectionEnabled": None}   # Intune no longer says
    m = _entra_mock(monkeypatch)
    try:
        sync_runner._dispatch_sync(_mk(EntraAdapter, **ENTRA), _conn("entra", "identity"), db)
    finally:
        m.stop()
        PROTECTION = on
    db.refresh(mine)
    db.refresh(agent)
    assert "defender" not in mine.platform_properties                        # Intune's own block dropped
    assert agent.platform_properties["defender"]["data"] == {"antivirus_enabled": True}   # the agent's untouched
    other = ITAsset(tenant_id=1, name="x", platform_properties={})
    land_host_reads(other, {"defender": {"antivirus_enabled": True}}, "defender")
    land_host_reads(other, {"defender": None}, "entra")
    assert other.platform_properties["defender"]["provider"] == "defender"   # another connector's block stays


def test_entra_without_device_permissions_changes_nothing(monkeypatch, db):
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com")
    m.route("POST", "/t1/oauth2/v2.0/token", reply={"token_type": "Bearer", "expires_in": 3599, "access_token": "g1"})
    m.route("GET", "/v1.0/auditLogs/signIns", auth=bearer("g1"), reply={"value": []})
    m.start(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_mk(EntraAdapter, **ENTRA), _conn("entra", "identity"), db)
    finally:
        m.stop()
    assert res.success and "devices_error" in res.details and db.query(ITAsset).count() == 0


# ─── JumpCloud: systems + System Insights ─────────────────────────────────────

SYSTEMS = [{"_id": "sys-1", "hostname": "FIN-PC-07", "displayName": "FIN-PC-07", "os": "Windows", "version": "11",
            "osFamily": "windows", "serialNumber": "CZC7", "active": True, "lastContact": NOW, "fde": {"active": True},
            "networkInterfaces": []}]
INSIGHTS = {
    "system_info": [{"system_id": "sys-1", "collection_time": NOW, "hardware_vendor": "HP", "hardware_model": "ProDesk 600",
                     "hardware_serial": "CZC7", "cpu_brand": "Intel(R) Core(TM) i7", "physical_memory": "17179869184",
                     "uuid": "4C4C4544", "computer_name": "FIN-PC-07", "hostname": "FIN-PC-07"},
                    {"system_id": "sys-gone", "collection_time": NOW, "hardware_model": "x"}],  # not in /systems
    "bitlocker_info": [{"system_id": "sys-1", "drive_letter": "C:", "protection_status": 0, "conversion_status": 0,
                        "percentage_encrypted": 0, "encryption_method": "None", "device_id": "\\\\?\\Volume{1}"}],
    "patches": [{"system_id": "sys-1", "hotfix_id": "KB5034441", "description": "Security Update",
                 "installed_on": "1/10/2024"},
                {"system_id": "sys-1", "hotfix_id": "KB5048685", "description": "Update", "installed_on": "11/12/2024"}],
    "programs": [{"system_id": "sys-1", "name": "Mozilla Firefox", "version": "121.0", "publisher": "Mozilla"}],
    "windows_security_products": [{"system_id": "sys-1", "type": "Antivirus", "name": "Windows Defender",
                                   "state": "On", "signatures_up_to_date": 1}],
    "windows_security_center": [{"system_id": "sys-1", "firewall": "Poor", "antivirus": "Good", "autoupdate": "Good",
                                 "user_account_control": "Good"}],
    "interface_details": [{"system_id": "sys-1", "interface": "Ethernet", "mac": "AA:BB:CC:00:11:22",
                           "physical_adapter": 1, "enabled": 1}],
    "certificates": [  # not_valid_after: epoch seconds, as osquery writes it
        {"system_id": "sys-1", "common_name": "Old Root", "store_location": "LocalMachine", "not_valid_after": "1500000000",
         "self_signed": 1},
        {"system_id": "sys-1", "common_name": "Bank Web", "store_location": "LocalMachine", "not_valid_after": "4100000000"},
        {"system_id": "sys-1", "common_name": "Ana Personal", "store_location": "CurrentUser", "username": "ana",
         "sid": "S-1-5-21-1", "not_valid_after": "1500000000"}],   # a person's own store: not kept, not counted
    "services": [{"system_id": "sys-1", "name": "WinDefend", "status": "RUNNING", "start_type": "AUTO_START"},
                 {"system_id": "sys-1", "name": "Spooler", "status": "STOPPED", "start_type": "DEMAND_START"}],
    "chrome_extensions": [{"system_id": "sys-1", "name": "Docs Offline", "uid": "1001",
                           "path": "C:\\Users\\ana\\AppData\\Local\\Google\\Chrome\\ext"}],
    "crashes": [{"system_id": "sys-1", "identifier": "app", "stack_trace": "0x00 ...", "registers": "rax=1"}],
}
PERSONAL_TABLES = ("users", "logged_in_users", "shadow", "authorized_keys", "user_ssh_keys", "userassist",
                   "user_groups", "groups", "wifi_networks")


def _jc_mock(monkeypatch):
    m = VendorMock("console.jumpcloud.com", "api.jumpcloud.com")
    key = lambda r: r.headers.get("x-api-key") == JC["creds"]["api_key"]  # noqa: E731
    m.route("POST", "/insights/directory/v1/events", auth=key, reply=[])
    m.route("GET", "/api/systems", auth=key, query={"limit", "skip"}, reply={"totalCount": 1, "results": SYSTEMS})
    m.route("GET", "/api/systemusers", auth=key, query={"limit", "skip"}, reply={"results": []})

    def insights(r):
        table = r.match.group(1)
        if table not in INSIGHTS:
            return 404, {"message": "Not Found"}   # a table this tenant's key may not read
        return INSIGHTS[table] if r.query.get("skip") == "0" else []
    m.route("GET", r"/api/v2/systeminsights/(\w+)", auth=key, query={"limit", "skip"}, required={"limit"}, reply=insights)
    m.start(monkeypatch)
    return m


@pytest.mark.parametrize("cls,provider,category", [(JumpCloudAdapter, "jumpcloud", "identity"),
                                                    (JumpCloudDirectoryAdapter, "jumpcloud_directory", "directory")])
def test_jumpcloud_system_insights_land_where_the_agent_puts_them(monkeypatch, db, cls, provider, category):
    pc = ITAsset(tenant_id=1, name="fin-pc-07", asset_type="workstation", serial_number="CZC7")
    db.add(pc)
    db.commit()
    m = _jc_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_mk(cls, **JC), _conn(provider, category), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert db.query(ITAsset).count() == 1 and res.details["assets"]["updated"] == 1     # linked by serial
    assert res.details["unmatched"] == {"System Insights system_info": 1}               # sys-gone counted
    assert not any(m.requests_to(rf"/api/v2/systeminsights/{t}") for t in PERSONAL_TABLES)   # people's tables
    assert m.requests_to(r"/api/v2/systeminsights/(services|certificates|usb_devices|python_packages)")
    assert res.details["extra_reads"]["apps"].startswith("not read")                    # 404 noted, nothing changed
    db.refresh(pc)
    pp = pc.platform_properties
    d = pp[f"connector_{provider}"]["data"]
    assert (d["hw_model"], d["wsc_firewall"], d["patch_count"], d["volumes_unprotected"]) == ("ProDesk 600", "Poor", 2, 1)
    assert pc.model == "ProDesk 600" and pc.primary_mac == "aa:bb:cc:00:11:22"
    assert pp["bitlocker"]["data"] == [{"mount_point": "C:", "protection_status": "Off", "volume_status": "FullyDecrypted",
                                        "encryption_percentage": 0, "encryption_method": "None"}]
    wu = pp["windows_update"]["data"]
    assert wu["hotfix_count"] == 2 and wu["last_hotfix"] == "KB5048685" and wu["days_since_last_patch"] > 30
    assert pp["security_products"]["data"]["antivirus"] == [{"name": "Windows Defender", "enabled": True, "up_to_date": True}]
    assert [p["name"] for p in pc.detected_software_json] == ["Mozilla Firefox"]
    assert (d["certificates"], d["certificates_expired"], d["services"], d["services_running"], d["browser_extensions"]) \
        == (2, 1, 2, 1, 1)
    sec = pp[f"connector_{provider}"]
    assert "Ana Personal" not in str(sec) and "0x00" not in str(sec) and "S-1-5-21" not in str(sec)
    ext = next(v for k, v in sec["all_fields"].items() if k.endswith("chrome_extensions.0.path"))
    assert ext == "C:\\Users\\~\\AppData\\Local\\Google\\Chrome\\ext"   # the person's folder name removed
    assert not any(k.endswith(".uid") for k in sec["all_fields"])
    f = _factors(pc)
    assert f["av_off"]["score"] == 0.0   # the agent-shape antivirus block feeds the built-in antivirus factor
    scored = {k for k in f if k.startswith(f"{provider}__")}
    if provider == "jumpcloud":
        assert f["jumpcloud__wsc_firewall"]["score"] == 1.0 and f["jumpcloud__days_since_patch"]["score"] > 0.0
        assert f["jumpcloud__certificates_expired"]["score"] == 0.2
        # one fact scores once: fde.active scores disk encryption, security_products scores antivirus
        assert not {"jumpcloud__volumes_unprotected", "jumpcloud__wsc_antivirus"} & scored
    else:
        assert scored == set()   # the directory twin shows the same fields without scoring them again


# ─── Google Workspace: Endpoint Verification desktops + mobile apps ───────────

ENDPOINTS = [
    {"name": "devices/ev-1", "deviceType": "WINDOWS", "hostname": "HR-LT-11", "serialNumber": "PF3X",
     "osVersion": "Windows 10.0.22631", "lastSyncTime": NOW, "encryptionState": "NOT_ENCRYPTED",
     "compromisedState": "UNCOMPROMISED", "ownerType": "COMPANY", "wifiMacAddresses": ["a4:5e:60:01:02:03"],
     "otherAccounts": ["ana@bank.com"],
     "endpointVerificationSpecificAttributes": {
         "additionalSignals": {"av_installed": True, "av_enabled": False, "is_os_native_firewall_enabled": True,
                               "is_secure_boot_enabled": True, "hotfixes": ["KB5048685"]},
         "browserAttributes": [{"chromeBrowserInfo": {"browserVersion": "131.0", "safeBrowsingProtectionLevel": "DISABLED",
                                                      "browserManagementState": "BROWSER_MANAGED"}}]}},
    {"name": "devices/ev-2", "deviceType": "MAC_OS", "lastSyncTime": NOW},          # nothing to identify it by
    {"name": "devices/an-1", "deviceType": "ANDROID", "serialNumber": "R58N12"},    # the Directory API list has it
]
INVENTORY = [{"name": "devices/ev-1", "assetTag": "BANK-0042"}]
MOBILE = [{"resourceId": "m1", "serialNumber": "R58N12", "type": "ANDROID", "status": "APPROVED", "lastSync": NOW,
           "name": ["Jo Khan"], "email": ["jo@bank.com"], "otherAccountsInfo": ["jo.personal@gmail.com"],
           "applications": [{"packageName": "com.whatsapp", "displayName": "WhatsApp", "versionName": "2.24.1",
                             "versionCode": 1, "permission": ["CAMERA"]}]}]


def _google_mock(monkeypatch):
    tokens = {REPORTS_SCOPE: "tr", MOBILE_SCOPE: "tm", ENDPOINT_SCOPE: "te"}
    m = VendorMock("oauth2.googleapis.com", "admin.googleapis.com", "cloudidentity.googleapis.com")

    def token(r):
        scope = jwt.decode(r.form["assertion"], options={"verify_signature": False})["scope"]
        if scope not in tokens:   # ChromeOS scope not delegated here
            return 401, {"error": "unauthorized_client"}
        return {"access_token": tokens[scope], "expires_in": 3599}
    m.route("POST", "/token", reply=token)
    m.route("GET", "/admin/reports/v1/activity/users/all/applications/login", auth=bearer("tr"), reply={"items": []})
    m.route("GET", "/admin/directory/v1/customer/my_customer/devices/mobile", auth=bearer("tm"),
            query={"maxResults", "projection", "pageToken"}, reply={"mobiledevices": MOBILE})

    def devices(r):
        return {"devices": INVENTORY if r.query.get("view") == "COMPANY_INVENTORY" else ENDPOINTS}
    m.route("GET", "/v1/devices", auth=bearer("te"), query={"customer", "view", "pageSize", "pageToken"},
            required={"customer", "view"}, reply=devices)
    m.start(monkeypatch)
    return m


def test_google_endpoints_and_mobile_apps(monkeypatch, db):
    lt = ITAsset(tenant_id=1, name="HR-LT-11", host_name="HR-LT-11", asset_type="workstation")
    db.add(lt)
    db.commit()
    m = _google_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_mk(GoogleWorkspaceAdapter, **GOOGLE), _conn("google_workspace", "identity"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert res.details["extra_reads"]["chromeos devices"].startswith("not read")
    assert res.details["unmatched"] == {"devices without an identity": 1}             # ev-2: counted, not dropped
    assert res.details["assets"]["devices"] == 3 and db.query(ITAsset).count() == 2   # lt matched, phone created
    db.refresh(lt)
    d = lt.platform_properties["connector_google_workspace"]["data"]
    assert (d["encryption_state"], d["ev_av_enabled"], d["asset_tag"], d["safe_browsing"]) == (
        "NOT_ENCRYPTED", False, "BANK-0042", "DISABLED")
    assert lt.serial_number == "PF3X" and lt.primary_mac == "a4:5e:60:01:02:03"
    assert "bank.com" not in str(lt.platform_properties)
    assert lt.platform_properties["windows_update"]["data"]["installed_hotfixes"] == [
        {"id": "KB5048685", "type": "", "installed": ""}]
    f = _factors(lt)
    assert f["google_workspace__encryption_state"]["score"] == 1.0 and f["google_workspace__ev_av_enabled"]["score"] == 1.0
    assert f["google_workspace__safe_browsing"]["score"] == 1.0 and f["google_workspace__compromised_state"]["score"] == 0.0

    phone = db.query(ITAsset).filter(ITAsset.serial_number == "R58N12").one()
    sec = phone.platform_properties["connector_google_workspace"]
    assert sec["data"]["mobile_app_count"] == 1 and [p["name"] for p in phone.detected_software_json] == ["WhatsApp"]
    assert "Jo Khan" not in str(sec) and "gmail.com" not in str(sec) and "bank.com" not in str(sec)


# ─── No page caps: events and users follow every page to the central limit ────

def _paged_get(pages, key=None):
    """A fake `_get` serving `pages` one-row pages; the cursor / offset is the page number."""
    calls = []

    def get(path, params=None):
        calls.append(params or {})
        n = len(calls) - 1
        return SimpleNamespace(status_code=200, links={}, text="",
                               headers={"After-Cursor": str(n + 1)} if n + 1 < pages else {},
                               json=lambda n=n: key(n, n + 1 < pages))
    return get, calls


def test_onelogin_events_read_past_the_old_100_page_cap():
    a = _mk(onelogin.OneLoginAdapter, creds={"client_id": "c", "client_secret": "s"}, cfg={"subdomain": "bank"})
    a._get, calls = _paged_get(130, lambda n, more: {"data": [{"id": n, "created_at": NOW, "event_type_id": 5}],
                                                     "pagination": {"after_cursor": str(n + 1) if more else None}})
    assert len(a.fetch_events(limit=20_000)) == 130


def test_keycloak_events_read_past_the_old_50_page_cap():
    a = _mk(keycloak.KeycloakAdapter, url="https://sso.bank.local", creds={"client_id": "c", "client_secret": "s"},
            cfg={"realm": "bank"})
    rows = [{"id": str(i), "time": 1765000000000, "type": "LOGIN"} for i in range(100)]
    pages = iter([rows] * 60 + [rows[:3]])
    a._admin_get = lambda path, params=None: SimpleNamespace(
        status_code=200, json=lambda: next(pages) if path == "/events" else [])
    assert len(a.fetch_events(limit=20_000)) == 6003


def test_keycloak_reads_admin_events_and_flags_a_role_grant():
    a = _mk(keycloak.KeycloakAdapter, url="https://sso.bank.local", creds={"client_id": "c", "client_secret": "s"},
            cfg={"realm": "bank"})
    admin = [  # AdminEventRepresentation (Keycloak Admin REST API)
        {"id": "ae1", "time": 1765000000000, "realmId": "r1", "operationType": "CREATE",
         "resourceType": "REALM_ROLE_MAPPING", "resourcePath": "users/u9/role-mappings/realm",
         "authDetails": {"realmId": "master", "clientId": "admin-cli", "userId": "adm1", "ipAddress": "10.1.1.5"},
         "representation": '[{"name":"admin"}]'},
        {"time": 1765000001000, "operationType": "UPDATE", "resourceType": "USER", "resourcePath": "users/u9",
         "authDetails": {"userId": "adm1", "ipAddress": "10.1.1.5"}, "error": "unknown_error"}]
    seen = []

    def get(path, params=None):
        seen.append((path, dict(params)))
        return SimpleNamespace(status_code=200, json=lambda: admin if path == "/admin-events" else [])
    a._admin_get = get
    ev = a.fetch_events(limit=500)
    assert [p for p, _ in seen] == ["/events", "/admin-events"] and seen[1][1] == {"max": 100, "first": 0}
    grant, upd = ev
    assert (grant.rule_name, grant.severity, grant.privileged, grant.user, grant.affected_ip) == (
        "ADMIN_REALM_ROLE_MAPPING_CREATE", "medium", True, "adm1", "10.1.1.5")
    assert "representation" not in grant.raw and upd.severity == "low"
    assert a.read_notes == {"admin events": "2 read"}


def test_keycloak_admin_events_refused_keeps_the_login_events():
    a = _mk(keycloak.KeycloakAdapter, url="https://sso.bank.local", creds={"client_id": "c", "client_secret": "s"},
            cfg={"realm": "bank"})
    a._admin_get = lambda path, params=None: (
        SimpleNamespace(status_code=200, json=lambda: [{"id": "e1", "time": 1765000000000, "type": "LOGIN"}])
        if path == "/events" else SimpleNamespace(status_code=403, text="forbidden", json=lambda: {}, headers={}))
    ev = a.fetch_events(limit=500)
    assert len(ev) == 1 and a.read_notes["admin events"].startswith("not read")


def test_auth0_events_continue_by_checkpoint_past_the_1000_search_window():
    a = _mk(auth0.Auth0Adapter, url="https://bank.eu.auth0.com", creds={"client_id": "c", "client_secret": "s"})
    seen = []

    def get(path, params=None):
        seen.append(dict(params))
        n = len(seen) - 1
        rows = [] if n == 15 else [{"log_id": f"{n}-{i}", "date": NOW, "type": "s"} for i in range(100)]
        return SimpleNamespace(status_code=200, json=lambda: rows)
    a._get = get
    assert len(a.fetch_events(since=datetime.now(timezone.utc) - timedelta(days=1), limit=20_000)) == 1500
    assert seen[0]["sort"] == "date:1" and "q" in seen[0]
    assert seen[1] == {"from": "0-99", "take": 100} and seen[2] == {"from": "1-99", "take": 100}


def test_onelogin_directory_reads_past_the_old_200_page_cap():
    a = _mk(OneLoginDirectoryAdapter, creds={"client_id": "c", "client_secret": "s"}, cfg={"subdomain": "bank"})
    a._get, _ = _paged_get(250, lambda n, more: [{"id": n, "email": f"u{n}@bank.com", "status": 1}])
    users = a.fetch_users(limit=200_000)
    assert len(users) == 250 and not a.truncated
