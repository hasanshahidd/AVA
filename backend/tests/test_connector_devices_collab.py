"""Collaboration room / desk devices -> assets -> Risk Posture factors.

Webex Control Hub devices, Zoom Rooms devices and Intune devices read through the Office 365 app,
each over real HTTP against a strict vendor mock (tests/vendor_mock.py) shaped like the vendor's API
reference, written by the real sync runner (collab branch) and scored by the real Risk Posture telemetry.
A missing device scope (403) must leave the collab sync successful.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-devices-collab")

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers.office365 import Office365Adapter
from grc.modules.connectors.providers.webex import WebexAdapter
from grc.modules.connectors.providers.zoom import ZoomAdapter
from grc.modules.connectors.registry import get_provider_meta
from grc.modules.risk_posture import telemetry as tel
from grc.services.connector_asset import score_value

from tests.vendor_mock import VendorMock, bearer

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
TOKENS = {"access_token": "tok", "expires_at": 9999999999}


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _conn(provider):
    return SimpleNamespace(id=7, tenant_id=1, category="collab", integration_type=provider,
                           provider_config={}, last_sync_at=None)


def _factors(asset):
    cat = tel.catalog()
    t = tel.asset_telemetry(asset, {"now": datetime.utcnow(), "by_asset": {}}, tel.default_config(cat), cat=cat)
    return {f["factor"]: f for f in t["factors"]}


def _field(provider, key):
    return next(f for f in get_provider_meta(provider).asset_fields if f.key == key)


# ─── Webex ────────────────────────────────────────────────────────────

WEBEX_P1 = [{
    "id": "DEV-1", "displayName": "SFO12-3-PanHandle", "workspaceId": "WS-1", "personId": "PERSON-SECRET",
    "orgId": "ORG-1", "capabilities": ["xapi"], "permissions": ["xapi:readonly"],
    "connectionStatus": "connected_with_issues", "product": "Cisco Webex DX80", "type": "roomdesk",
    "tags": ["First Tag"], "ip": "10.20.0.31", "activeInterface": "wired", "mac": "11:22:33:44:AA:FF",
    "primarySipUrl": "sample_device@sample_workspacename.orgname.org",
    "sipUrls": ["sample_device@sample_workspacename.orgname.org"], "serial": "FOC1923NVVN",
    "software": "RoomOS 2018-06-01 608dcdbb6e1", "upgradeChannel": "beta", "created": "2016-04-21T17:00:00.000Z",
    "errorCodes": ["sipprofileregistration"], "firstSeen": "2021-02-24T09:08:38.822Z",
    "lastSeen": "2023-08-15T14:04:00.444Z", "managedBy": "CISCO", "devicePlatform": "cisco",
    "placeId": "PLACE-1", "locationId": "LOC-1", "workspaceLocationId": "WSLOC-1", "plannedMaintenance": "off",
    "callingDeviceId": "CALL-1", "webexDeviceId": "WXD-1", "deviceId": "XAPI-1"}]
# GET /v1/workspaces item (Workspace schema); calendar / calling identities and notes are not kept
WEBEX_WS = {"id": "WS-1", "orgId": "ORG-1", "locationId": "LOC-1", "workspaceLocationId": "WSLOC-1", "floorId": "FL-3",
            "displayName": "SFO-12 Board", "capacity": 12, "type": "meetingRoom", "sipAddress": "board@bank.webex.com",
            "created": "2016-04-21T17:00:00.000Z", "calling": {"type": "hybridCalling",
                                                              "hybridCalling": {"emailAddress": "board-room@bank.example"}},
            "calendar": {"type": "microsoft", "emailAddress": "board-room@bank.example"}, "notes": "Key with Jane",
            "hotdeskingStatus": "off", "supportedDevices": "collaborationDevices",
            "deviceHostedMeetings": {"enabled": True, "siteUrl": "bank.webex.com"},
            "enhancedAI": {"enabled": False}, "devicePlatform": "cisco",
            "health": {"level": "warning", "issues": [{"id": "I1", "createdAt": "2026-12-01T00:00:00Z",
                                                       "title": "Device offline", "level": "warning"}]},
            "plannedMaintenance": {"mode": "off"}}
WEBEX_P2 = [{"id": "DEV-2", "displayName": "Board-55", "connectionStatus": "offline_expired", "product": "Cisco Board 55",
             "type": "roomdesk", "serial": "FOC2222", "created": "2020-01-01T00:00:00.000Z"}]


def _webex_mock(monkeypatch, *, devices_status=200):
    m = VendorMock("webexapis.com")
    m.route("GET", "/v1/people/me", auth=bearer("wx-tok"), reply={"id": "P1", "displayName": "CAIVA", "orgId": "ORG-1"})

    def devices(r):
        if devices_status != 200:
            return devices_status, {"message": "The requested resource could not be found.", "trackingId": "T1"}
        if r.query.get("start") == "100":
            return {"items": WEBEX_P2}
        return 200, {"items": WEBEX_P1}, {"Link": '<https://webexapis.com/v1/devices?max=100&start=100>; rel="next"'}
    m.route("GET", "/v1/devices", auth=bearer("wx-tok"), query={"start"}, required={"max"}, reply=devices)
    m.route("GET", "/v1/workspaces", auth=bearer("wx-tok"), required={"max"}, reply={"items": [WEBEX_WS]})
    m.start(monkeypatch)
    return m


def _webex():
    return WebexAdapter(console_url=None, credentials={"access_token": "wx-tok"}, config={})


def test_webex_devices_land_on_assets_and_score(monkeypatch, db):
    known = ITAsset(tenant_id=1, name="old-dx80", asset_type="infrastructure", serial_number="FOC1923NVVN")
    db.add(known)
    db.commit()
    m = _webex_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_webex(), _conn("webex"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    assert res.details["assets"] == {"devices": 2, "created": 1, "updated": 1}
    assert [r.query.get("max") for r in m.requests_to("/v1/devices")] == ["100", "100"]

    db.refresh(known)
    sec = known.platform_properties["connector_webex"]
    assert sec["category"] == "collab" and sec["record_id"] == "DEV-1"
    data = sec["data"]
    assert data["connection_status"] == "connected_with_issues" and data["upgrade_channel"] == "beta"
    assert data["error_codes"] == ["sipprofileregistration"] and data["workspace_id"] == "WS-1"
    assert data["last_seen"] == "2023-08-15T14:04:00.444Z" and data["active_interface"] == "wired"
    assert "PERSON-SECRET" not in str(sec) and "sample_device@" not in str(sec)    # no personal data kept
    assert data["workspace_name"] == "SFO-12 Board" and data["workspace_health"] == "warning"
    assert data["calling_device_id"] == "CALL-1" and data["workspace_capacity"] == 12
    assert "board-room@" not in str(sec) and "Jane" not in str(sec) and "board@bank" not in str(sec)
    assert (known.ip_address, known.primary_mac, known.model) == ("10.20.0.31", "11:22:33:44:aa:ff", "Cisco Webex DX80")

    by = _factors(known)
    # measured (not stale) although lastSeen is old: the status is what Control Hub reports now
    assert by["webex__connection_status"]["state"] == "measured"
    assert by["webex__connection_status"]["score"] == 0.5
    assert by["webex__workspace_health"]["score"] == 0.5 and by["webex__workspace_health"]["label"].startswith("Cisco Webex")
    board = db.query(ITAsset).filter(ITAsset.serial_number == "FOC2222").one()
    assert board.origin_source == "connector" and board.last_seen_source == "collab:webex"
    assert _factors(board)["webex__connection_status"]["score"] == 1.0


def test_webex_device_scope_missing_keeps_collab_sync_ok(monkeypatch, db):
    m = _webex_mock(monkeypatch, devices_status=403)
    try:
        res = sync_runner._dispatch_sync(_webex(), _conn("webex"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert "403" in res.details["devices_error"]
    assert db.query(ITAsset).count() == 0


def test_webex_next_link_off_the_api_is_not_followed(monkeypatch):
    m = VendorMock("webexapis.com", "evil.example.com")
    m.route("GET", "/v1/devices", auth=bearer("wx-tok"), required={"max"},
            reply=lambda r: (200, {"items": WEBEX_P2}, {"Link": '<https://evil.example.com/v1/devices?max=100>; rel="next"'}))
    m.start(monkeypatch)
    try:
        devs = _webex().fetch_devices()
    finally:
        m.stop()
    assert [d.device_id for d in devs] == ["DEV-2"] and len(m.requests_to("/v1/devices")) == 1
    assert all(c.host == "webexapis.com" for c in m.calls)


def test_webex_scores_only_documented_status_values():
    f = _field("webex", "connection_status")
    assert score_value(f, "disconnected") == 1.0 and score_value(f, "connected") == 0.0
    assert score_value(f, "offline_deep_sleep") is None and score_value(f, "unknown") is None


# ─── Zoom Rooms ───────────────────────────────────────────────────────

ROOM_DEVICES = {
    "R1": [{"app_version": "5.9.1 (2581)", "device_system": "Win10 Build 19043.1266", "device_type": "Zoom Rooms Computer",
            "id": "{0.0.1.00000000}.{eff76542-ac52-4c78-bd90-67f968bab16f}", "room_name": "Board Room", "status": "Offline",
            "device_mac_addresses": ["01-23-45-67-89-AB"], "device_hostname": "ZR-BOARD", "device_manufacturer": "Poly",
            "device_model": "Studio X50", "device_firmware": "1.1.1", "ip_address": "10.30.0.12", "serial_number": "6NRN2A0"},
           {"app_version": "5.9.1 (2581)", "device_system": "iPadOS 17.5", "device_type": "Controller",
            "id": "CTRL-1", "room_name": "Board Room", "status": "Online", "device_hostname": "ZR-BOARD-CTRL"}],
    "R2": [],
}


# GET /v2/rooms/{roomId} and /v2/rooms/{roomId}/settings (Zoom Rooms API reference)
ZOOM_ROOM_PROFILE = {"basic": {"name": "Board Room", "display_name": "Board", "activation_code": "1315-2376-2198-7926",
                               "support_email": "it-desk@bank.example", "support_phone": "+92 300 0000000",
                               "room_passcode": "ROOM-PASS-9", "required_code_to_ext": True, "capacity": 14,
                               "calendar_resource_id": "CAL-1", "hide_room_in_contacts": False,
                               "zoom_room_type": "ZoomRoom", "location_id": "L1", "tag_ids": ["TAG-1"]},
                     "device": {"device_profile_id": "DP-1"},
                     "setup": {"under_construction": False, "pro_device": True,
                               "checkin_and_checkout": {"enable": True}}}
ZOOM_ROOM_SETTINGS = {
    "meeting": {"meeting_security": {"waiting_room": False, "meeting_password": True, "encryption_type": "enhanced_encryption",
                                     "end_to_end_encrypted_meetings": False, "auto_security": True,
                                     "require_password_for_scheduled_meeting": True},
                "zoom_rooms": {"remote_support": True, "weekly_system_restart": True}},
    "alert": {"client_alert": {"detect_camera_error_alert": True}, "notification": {"zoom_room_offline": True}}}


def _zoom_mock(monkeypatch, *, rooms_status=200):
    m = VendorMock("api.zoom.us", "zoom.us")
    m.route("GET", "/v2/users/sec@bank.example", auth=bearer("tok"), reply={"id": "U1", "account_id": "acc"})

    def rooms(r):
        if rooms_status != 200:
            return rooms_status, {"code": 4711, "message": "Invalid access token, does not contain scopes:[room:read:admin]"}
        if r.query.get("next_page_token") == "pg2":
            return {"page_size": 30, "next_page_token": "", "rooms": [{"id": "R2", "room_id": "R2", "name": "Huddle", "status": "Available"}]}
        return {"page_size": 30, "next_page_token": "pg2",
                "rooms": [{"id": "R1", "room_id": "R1", "name": "Board Room", "status": "Offline", "location_id": "L1",
                           "tag_ids": ["TAG-1"], "activation_code": "1315-2376-2198-7926"}]}
    m.route("GET", "/v2/rooms", auth=bearer("tok"), query={"next_page_token"}, reply=rooms)
    m.route("GET", r"/v2/rooms/(R1|R2)/devices", auth=bearer("tok"), query=set(),
            reply=lambda r: {"devices": ROOM_DEVICES[r.match.group(1)]})
    m.route("GET", "/v2/rooms/R1", auth=bearer("tok"), query=set(), reply=ZOOM_ROOM_PROFILE)
    m.route("GET", "/v2/rooms/R1/settings", auth=bearer("tok"), required={"setting_type"},
            reply=lambda r: ZOOM_ROOM_SETTINGS[r.query["setting_type"]])
    m.start(monkeypatch)
    return m


def _zoom():
    return ZoomAdapter(console_url=None, credentials={"client_id": "c", "client_secret": "s"},
                       config={"zoom_account_id": "acc", "organiser_email": "sec@bank.example"}, oauth_tokens=dict(TOKENS))


def test_zoom_room_devices_land_on_assets_and_score(monkeypatch, db):
    m = _zoom_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_zoom(), _conn("zoom"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    assert res.details["assets"] == {"devices": 2, "created": 2, "updated": 0}
    pc = db.query(ITAsset).filter(ITAsset.serial_number == "6NRN2A0").one()
    sec = pc.platform_properties["connector_zoom"]
    assert sec["data"] == {"status": "Offline", "device_type": "Zoom Rooms Computer", "room": "Board Room",
                           "hostname": "ZR-BOARD", "ip_address": "10.30.0.12", "serial_number": "6NRN2A0",
                           "device_id": "{0.0.1.00000000}.{eff76542-ac52-4c78-bd90-67f968bab16f}",
                           "room_status": "Offline", "room_id": "R1", "location_id": "L1", "room_tags": ["TAG-1"],
                           "app_version": "5.9.1 (2581)", "device_system": "Win10 Build 19043.1266",
                           "firmware": "1.1.1", "manufacturer": "Poly", "model": "Studio X50",
                           "mac_addresses": ["01-23-45-67-89-AB"], "room_type": "ZoomRoom", "room_capacity": 14,
                           "room_calendar_id": "CAL-1", "room_hidden": False, "room_under_construction": False,
                           "room_pro_device": True, "room_checkin": True, "waiting_room": False,
                           "meeting_passcode": True, "scheduled_meeting_passcode": True,
                           "encryption_type": "enhanced_encryption", "e2e_meetings": False, "auto_security": True,
                           "remote_support": True, "weekly_restart": True, "offline_alert": True}
    assert (pc.host_name, pc.ip_address, pc.primary_mac) == ("ZR-BOARD", "10.30.0.12", "01:23:45:67:89:ab")
    assert (pc.manufacturer, pc.model) == ("Poly", "Studio X50")
    assert "1315-2376" not in str(pc.platform_properties)                   # Zoom Room activation code dropped
    assert "ROOM-PASS-9" not in str(pc.platform_properties) and "it-desk@" not in str(pc.platform_properties)
    assert _factors(pc)["zoom__status"]["score"] == 1.0
    assert _factors(pc)["zoom__waiting_room"]["score"] == 1.0 and _factors(pc)["zoom__meeting_passcode"]["score"] == 0.0
    ctrl = db.query(ITAsset).filter(ITAsset.host_name == "ZR-BOARD-CTRL").one()
    assert _factors(ctrl)["zoom__status"]["score"] == 0.0


def test_zoom_rooms_scope_missing_keeps_collab_sync_ok(monkeypatch, db):
    m = _zoom_mock(monkeypatch, rooms_status=403)
    try:
        res = sync_runner._dispatch_sync(_zoom(), _conn("zoom"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert "403" in res.details["devices_error"]
    assert db.query(ITAsset).count() == 0


def test_zoom_scores_only_documented_status_values():
    f = _field("zoom", "status")
    assert score_value(f, "Offline") == 1.0 and score_value(f, "Online") == 0.0 and score_value(f, "Busy") is None


# ─── Office 365 (Intune managed devices through the same Graph app) ─────

def _o365_mock(monkeypatch, *, devices_status=200):
    m = VendorMock("graph.microsoft.com")
    m.route("GET", "/v1.0/users/sec@bank.example/calendar", auth=bearer("tok"), reply={"id": "C1", "name": "Calendar"})

    def devices(r):
        if devices_status != 200:
            return devices_status, {"error": {"code": "Forbidden", "message": "Application is not authorized"}}
        return {"value": [{
            "id": "md-1", "deviceName": "LAPTOP-OPS7", "operatingSystem": "Windows", "osVersion": "10.0.22631.4317",
            "complianceState": "noncompliant", "isEncrypted": False, "jailBroken": "False", "serialNumber": "SN-O365",
            "wiFiMacAddress": "001122334455", "managementAgent": "mdm", "lastSyncDateTime": NOW,
            "userPrincipalName": "jane@bank.example", "emailAddress": "jane@bank.example", "userDisplayName": "Jane Doe"}]}
    m.route("GET", "/v1.0/deviceManagement/managedDevices", auth=bearer("tok"), query={"$skiptoken"},
            required={"$top"}, reply=devices)

    def batch(r):  # POST /$batch: one GET /deviceManagement/managedDevices/{id}?$select=... per device
        return {"responses": [{"id": q["id"], "status": 200, "body": {
            "id": "md-1", "ethernetMacAddress": "AABBCCDDEEFF", "physicalMemoryInBytes": 17179869184}}
            for q in r.json["requests"]]}
    m.route("POST", "/v1.0/\\$batch", auth=bearer("tok"), json={"requests"}, reply=batch)
    m.start(monkeypatch)
    return m


def _o365():
    return Office365Adapter(console_url=None, credentials={"client_id": "c", "client_secret": "s"},
                            config={"ms_tenant_id": "t", "organiser_upn": "sec@bank.example"}, oauth_tokens=dict(TOKENS))


def test_office365_intune_devices_land_on_assets_and_score(monkeypatch, db):
    m = _o365_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_o365(), _conn("office365"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    a = db.query(ITAsset).filter(ITAsset.serial_number == "SN-O365").one()
    sec = a.platform_properties["connector_office365"]
    assert sec["data"]["compliance"] == "noncompliant" and sec["data"]["encrypted"] is False
    assert "jane" not in str(sec).lower()                                   # no UPN / e-mail / user name
    by = _factors(a)
    assert by["office365__compliance"]["score"] == 1.0 and by["office365__encrypted"]["score"] == 1.0
    assert by["office365__jailbroken"]["score"] == 0.0
    # per-device GET (batched): the fields the list leaves empty, and nothing personal asked for
    assert sec["data"]["ethernet_mac"] == "AABBCCDDEEFF" and sec["data"]["memory"] == 17179869184
    asked = [q["url"] for c in m.requests_to(r"/v1\.0/\$batch", "POST") for q in c.json["requests"]]
    assert asked == ["/deviceManagement/managedDevices/md-1?$select=id,ethernetMacAddress,physicalMemoryInBytes"]
    assert res.details["extra_reads"]["Intune device details"] == "1 of 1 read"


def test_office365_intune_permission_missing_keeps_collab_sync_ok(monkeypatch, db):
    m = _o365_mock(monkeypatch, devices_status=403)
    try:
        res = sync_runner._dispatch_sync(_o365(), _conn("office365"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert "403" in res.details["devices_error"]


# ─── Self-hosted chat servers: Mattermost, Rocket.Chat, Zulip ──────────

# GET /api/v4/cluster/status ClusterInfo items; /system/ping SystemStatusResponse (admin: + root_status);
# /config/client and /license/client format=old (server/config/client.go GenerateClientConfig / GetClientLicense)
MM_NODES = [{"id": "node-a", "version": "10.5.2", "schema_version": "136", "config_hash": "c0ffee",
             "ipaddress": "10.40.0.11", "hostname": "mm-app-1"},
            {"id": "node-b", "version": "10.5.2", "schema_version": "136", "config_hash": "c0ffee",
             "ipaddress": "10.40.0.12", "hostname": "mm-app-2"}]
MM_PING = {"status": "OK", "database_status": "OK", "filestore_status": "UNHEALTHY", "root_status": True,
           "ActiveSearchBackend": "database", "AndroidLatestVersion": "2.25.0", "AndroidMinVersion": "2.17.0",
           "DesktopLatestVersion": "5.11.0", "DesktopMinVersion": "5.6.0", "IosLatestVersion": "2.25.0",
           "IosMinVersion": "2.17.0"}
MM_CONFIG = {"Version": "10.5.2", "BuildNumber": "13474920", "BuildDate": "Wed Mar 05 2025", "BuildHash": "a1b2c3",
             "BuildHashEnterprise": "d4e5f6", "BuildEnterpriseReady": "true", "IsFipsEnabled": "false",
             "SiteURL": "https://mm.bank.example", "SiteName": "Bank Chat", "EnableOpenServer": "true",
             "EnableMultifactorAuthentication": "true", "EnforceMultifactorAuthentication": "false",
             "EnableGuestAccounts": "false", "EnableUserAccessTokens": "true", "EnablePublicLink": "false",
             "ExperimentalEnableAuthenticationTransfer": "true", "EnableIncomingWebhooks": "true",
             "EnableOutgoingWebhooks": "false", "EnableLdap": "true", "EnableSaml": "false", "EnableCompliance": "false",
             "EnableCluster": "true", "DataRetentionEnableMessageDeletion": "false", "MobileJailbreakProtection": "true",
             "DiagnosticsEnabled": "false", "PasswordMinimumLength": "10", "EnableCustomEmoji": "true",
             "ServiceEnvironment": "production", "SQLDriverName": "postgres", "InstallationDate": "1700000000000",
             "SchemaVersion": "136", "PasswordRequireLowercase": "true", "PasswordRequireUppercase": "true",
             "PasswordRequireNumber": "true", "PasswordRequireSymbol": "false", "EnableUserCreation": "true",
             "EnableSignUpWithEmail": "true", "EnableSignInWithEmail": "true", "EnableSignInWithUsername": "true",
             "RequireEmailVerification": "false", "GuestAccountsEnforceMultifactorAuthentication": "false",
             "EnableOAuthServiceProvider": "false", "EnableCommands": "true", "EnableBotAccountCreation": "true",
             "MaximumPersonalAccessTokenLifetimeDays": "90", "RestrictDirectMessage": "any",
             "EnableMobileFileDownload": "true", "MobilePreventScreenCapture": "false", "EnableComplianceExport": "false",
             "DataRetentionMessageRetentionHours": "8760", "DataRetentionEnableFileDeletion": "false",
             "EnableMetrics": "true", "ExperimentalEnableWatermark": "false", "GoogleDeveloperKey": "GOOGLE-KEY-SECRET"}
MM_LICENSE = {"IsLicensed": "true", "Id": "lic-1", "SkuName": "Enterprise", "SkuShortName": "enterprise",
              "Users": "500", "Cluster": "true", "IsTrial": "false", "ExpiresAt": "1798761600000",
              "Name": "Jane Admin", "Email": "jane@bank.example", "Company": "Bank", "StartsAt": "1700000000000",
              "IssuedAt": "1700000000000", "IsGovSku": "false", "IsNonProduction": "false"}
# GET /api/v4/analytics/old rows (name=standard, name=extra_counts)
MM_ANALYTICS = {"standard": [{"name": n, "value": v} for n, v in (
    ("channel_open_count", 40), ("channel_private_count", 12), ("post_count", 9000), ("unique_user_count", 450),
    ("team_count", 6), ("total_websocket_connections", 120), ("total_master_db_connections", 30),
    ("total_read_db_connections", 0), ("daily_active_users", 300), ("monthly_active_users", 420),
    ("inactive_user_count", 30), ("single_channel_guest_count", 2))],
    "extra_counts": [{"name": n, "value": v} for n, v in (
        ("incoming_webhook_count", 3), ("outgoing_webhook_count", 1), ("command_count", 2), ("session_count", 800),
        ("total_file_count", 5000), ("total_file_size", 123456789))]}
MM_AUDITS = [{"id": "au1", "create_at": 1765600000000, "user_id": "U1", "action": "/api/v4/users/login",
              "extra_info": "success", "ip_address": "10.40.0.50", "session_id": "SESSION-SECRET"}]

# GET /api/v4/system/support_packet: a ZIP; in a cluster each node's files sit in a folder named for its host.
# diagnostics.yaml follows model.SupportPacketDiagnostics (server/public/model/support_packet.go).
MM_DIAGNOSTICS = """version: "2.0"
license:
  company: Bank
  users: 500
  sku_short_name: enterprise
  is_trial: false
  expires_at: 2027-06-30T00:00:00Z
server:
  os: linux
  architecture: amd64
  os_release:
    id: ubuntu
    version_id: "22.04"
    platform_id: ""
    pretty_name: Ubuntu 22.04.5 LTS
  kernel_release: 5.15.0-125-generic
  running_in_container: false
  hostname: {host}
  installation_type: deb_package
  cpu_cores: 8
  total_memory_mb: 32096
  available_memory_mb: 20480
  swap_total_mb: 4096
  load_average_1m: 0.42
  started_at: 2026-12-01T08:00:00Z
  host_started_at: 2026-11-20T06:00:00Z
  open_file_descriptors: 812
  max_file_descriptors: 65536
  running_as_root: true
  version: 10.5.2
  build_hash: a1b2c3
  go_version: go1.23.6
config:
  store_type: database
  audit_logging_configured: false
database:
  type: postgres
  version: "16.4"
  schema_version: "136"
  master_connections: 20
  replicas_online: 1
  deadlocks: 0
file_store:
  file_status: OK
  file_driver: amazons3
  filesystem_type: ext4
  total_mb: 512000
  available_mb: 401000
cluster:
  id: c1
  number_of_nodes: 2
  number_of_connected_nodes: 2
  is_leader: {leader}
notifications:
  email:
    status: OK
    error: ""
  push:
    status: OK
    error: ""
ldap:
  status: OK
  server_name: Microsoft Active Directory
  server_version: "10.0"
saml:
  provider_type: adfs
  status: OK
  idp_certificate:
    common_name: adfs.bank.example
    issuer: Bank Issuing CA
    not_after: 2028-03-01T00:00:00Z
tls:
  certificate:
    common_name: mm.bank.example
    issuer: Bank Issuing CA
    not_after: 2025-01-01T00:00:00Z
elastic:
  status: OK
  backend: elasticsearch
  server_version: 8.15.0
"""


def _mm_packet():
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for host, leader in (("mm-app-1", "true"), ("mm-app-2", "false")):
            zf.writestr(f"{host}/diagnostics.yaml", MM_DIAGNOSTICS.format(host=host, leader=leader))
            zf.writestr(f"{host}/mattermost.log", "jane@bank.example logged in\n")  # never unpacked
        zf.writestr("stats.yaml", "registered_users: 412\n")
    return buf.getvalue()


def _mm_mock(monkeypatch, *, cluster_status=200, nodes=MM_NODES):
    m = VendorMock("mm.bank.example")
    m.route("GET", "/api/v4/users/me", auth=bearer("mm-tok"), reply=lambda r: (200, {"id": "U1"}, {"X-Version-Id": "10.5"}))
    m.route("GET", "/api/v4/system/ping", auth=bearer("mm-tok"), required={"get_server_status", "use_rest_semantics"},
            reply=MM_PING)
    m.route("GET", "/api/v4/config/client", auth=bearer("mm-tok"), required={"format"}, reply=MM_CONFIG)
    m.route("GET", "/api/v4/license/client", auth=bearer("mm-tok"), required={"format"}, reply=MM_LICENSE)
    m.route("GET", "/api/v4/cluster/status", auth=bearer("mm-tok"), query=set(),
            reply=lambda r: (cluster_status, nodes if cluster_status == 200 else {"id": "api.context.permissions.app_error"}))
    m.route("GET", "/api/v4/analytics/old", auth=bearer("mm-tok"), required={"name"},
            reply=lambda r: (cluster_status, MM_ANALYTICS[r.query["name"]] if cluster_status == 200 else {"id": "x"}))
    m.route("GET", "/api/v4/audits", auth=bearer("mm-tok"), required={"page", "per_page"},
            reply=lambda r: (cluster_status, (MM_AUDITS if r.query["page"] == "0" else []) if cluster_status == 200 else {}))
    m.route("GET", "/api/v4/system/support_packet", auth=bearer("mm-tok"), required={"basic_server_logs"},
            reply=lambda r: (200, _mm_packet(), {"Content-Type": "application/zip"}) if cluster_status == 200
            else (403, {"id": "api.context.permissions.app_error"}))
    m.start(monkeypatch)
    return m


def _mm(url="https://mm.bank.example"):
    from grc.modules.connectors.providers.mattermost import MattermostAdapter
    return MattermostAdapter(console_url=url, credentials={"access_token": "mm-tok"}, config={})


def test_mattermost_cluster_nodes_land_on_assets_and_score(monkeypatch, db):
    m = _mm_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_mm(), _conn("mattermost"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    assert res.details["assets"] == {"devices": 2, "created": 2, "updated": 0}
    a = db.query(ITAsset).filter(ITAsset.host_name == "mm-app-1").one()
    assert a.ip_address == "10.40.0.11" and a.last_seen_source == "collab:mattermost"
    sec = a.platform_properties["connector_mattermost"]
    assert sec["record_id"] == "node-a" and sec["data"]["version"] == "10.5.2" and sec["data"]["license_sku"] == "enterprise"
    assert "Jane" not in str(sec) and "jane@" not in str(sec)              # licence contact is personal
    assert "GOOGLE-KEY-SECRET" not in str(sec)                              # API keys handed to clients
    assert sec["data"]["users_monthly_active"] == 420 and sec["data"]["file_bytes"] == 123456789
    assert res.details["reports"]["audits"]["count"] == 1 and "SESSION-SECRET" not in str(res.details)
    assert res.details["extra_reads"]["audits"] == "1 rows"
    # support packet: the node's own diagnostics.yaml, read in memory; logs never unpacked
    sp = sec["data"]
    assert a.os_version and "ubuntu" in a.os_version.lower()
    assert (sp["os_id"], sp["kernel"], sp["db_type"], sp["db_version"]) == ("ubuntu", "5.15.0-125-generic", "postgres", "16.4")
    assert sp["cluster_leader"] is True and sp["memory_mb"] == 32096 and sp["config_store"] == "database"
    assert sp["ldap_server"] == "Microsoft Active Directory" and sp["tls_cert_expires"].startswith("2025-01-01")
    assert sec["all_fields"]["support_packet.server.hostname"] == "mm-app-1"
    assert db.query(ITAsset).filter(ITAsset.host_name == "mm-app-2").one().platform_properties[
        "connector_mattermost"]["data"]["cluster_leader"] is False
    assert res.details["extra_reads"]["support packet"] == "read"
    by = _factors(a)
    assert by["mattermost__server_status"]["score"] == 0.0 and by["mattermost__filestore_status"]["score"] == 1.0
    assert by["mattermost__runs_as_root"]["score"] == 1.0 and by["mattermost__enforce_mfa"]["score"] == 0.5
    assert by["mattermost__open_server"]["score"] == 0.5 and by["mattermost__public_links"]["score"] == 0.0
    assert by["mattermost__audit_logging"]["score"] == 1.0 and by["mattermost__tls_cert_expires"]["score"] == 1.0


def test_mattermost_plain_bot_token_lands_the_server_url(monkeypatch, db):
    m = _mm_mock(monkeypatch, cluster_status=403)
    try:
        res = sync_runner._dispatch_sync(_mm(), _conn("mattermost"), db)
    finally:
        m.stop()
    assert res.success and not res.errors and "devices_error" not in res.details
    assert res.details["extra_reads"]["audits"].startswith("not read: ")      # no read_audits: a note, not a failure
    assert res.details["extra_reads"]["support packet"].startswith("not read: ")  # no console permission / licence
    assert "reports" not in res.details
    a = db.query(ITAsset).one()
    assert a.host_name == "mm.bank.example" and a.platform_properties["connector_mattermost"]["record_id"] == "mm.bank.example"


def test_mattermost_device_failure_keeps_messaging_sync_ok(monkeypatch, db):
    m = VendorMock("mm.bank.example")
    m.route("GET", "/api/v4/users/me", auth=bearer("mm-tok"), reply={"id": "U1"})
    m.start(monkeypatch)                                                  # no server routes: 404s
    try:
        res = sync_runner._dispatch_sync(_mm(), _conn("mattermost"), db)
    finally:
        m.stop()
    assert res.success and not res.errors and "404" in res.details["devices_error"]
    assert db.query(ITAsset).count() == 0


def test_vendor_cloud_chat_servers_are_not_assets(monkeypatch):
    from grc.modules.connectors.providers.rocketchat import RocketChatAdapter
    from grc.modules.connectors.providers.zulip import ZulipAdapter
    m = VendorMock("bank.cloud.mattermost.com", "bank.rocket.chat", "bank.zulipchat.com")
    m.start(monkeypatch)
    try:
        assert _mm("https://bank.cloud.mattermost.com").fetch_devices() == []
        assert RocketChatAdapter(console_url="https://bank.rocket.chat", credentials={"auth_token": "t", "user_id": "u"},
                                 config={}).fetch_devices() == []
        assert ZulipAdapter(console_url="https://bank.zulipchat.com", credentials={"bot_email": "b", "api_key": "k"},
                            config={}).fetch_devices() == []
    finally:
        m.stop()
    assert m.calls == []


# GET /api/v1/statistics (developer.rocket.chat/apidocs/get-statistics example)
RC_STATS = {"_id": "6a708537c8fc3c65b1808baf", "uniqueId": "2d3ad4fb-d515-4f09-8f02-0f186c8cc929",
            "installedAt": "2026-08-03T12:10:10.817Z", "version": "8.7.0", "tag": None, "branch": None,
            "os": {"type": "Linux", "platform": "linux", "arch": "x64", "release": "6.17.0-1017-aws", "uptime": 2119.94,
                   "loadavg": [6.92, 5.81, 3.52], "totalmem": 8220839936, "freemem": 3768729600,
                   "cpus": [{"model": "AMD EPYC 7571", "speed": 0,
                             "times": {"user": 404110, "nice": 0, "sys": 206780, "idle": 1425940, "irq": 0}}]},
            "process": {"nodeVersion": "v22.22.3", "pid": 1, "uptime": 74.175831587},
            "deploy": {"method": "docker", "platform": "helm-chart"}, "fips": True, "instanceCount": 2,
            "msEnabled": True, "oplogEnabled": False, "mongoVersion": "8.0.0", "mongoStorageEngine": "wiredTiger",
            "migration": {"_id": "control", "_updatedAt": "2026-08-03T12:10:13.492Z", "locked": False, "version": 335},
            "totalUsers": 412, "createdAt": "2026-08-03T12:10:31.265Z", "_updatedAt": "2026-08-03T12:10:31.426Z",
            "statsToken": "STATS-SECRET", "success": True, "tag": "8.7.0", "branch": "master", "enterpriseReady": True,
            "deploymentFingerprintVerified": True, "activeUsers": 380, "nonActiveUsers": 32, "activeGuests": 4,
            "appUsers": 2, "onlineUsers": 120, "totalUserTOTP": 210, "totalUserEmail2fa": 35, "totalRooms": 90, "totalChannels": 50,
            "totalPrivateGroups": 30, "totalMessages": 150000, "totalE2ERooms": 5, "uploadsTotal": 800,
            "uploadsTotalSize": 987654321, "fileStoreType": "GridFS", "lastLogin": "2026-12-13T08:00:00.000Z",
            "lastMessageSentAt": "2026-12-13T08:05:00.000Z",
            "integrations": {"totalIntegrations": 6, "totalIncoming": 4, "totalIncomingActive": 4, "totalOutgoing": 2,
                             "totalOutgoingActive": 1, "totalWithScriptEnabled": 3},
            "apps": {"engineVersion": "1.48.0", "totalInstalled": 7, "totalActive": 6, "totalFailed": 1}}
# GET /api/info (with view-statistics) and GET /api/v1/instances.get
RC_INFO = {"success": True, "version": "8.7.0", "cloudWorkspaceId": "CW-1", "supportedVersions": {"signed": "JWT"},
           "info": {"version": "8.7.0", "build": {"date": "2026-08-01T10:00:00.000Z", "nodeVersion": "v22.22.3"},
                    "commit": {"hash": "abc123", "author": "Dev Person", "tag": "8.7.0"}}}
RC_INSTANCES = {"success": True, "instances": [{"address": "10.50.0.5", "broadcastAuth": True,
                                                "currentStatus": {"connected": True},
                                                "instanceRecord": {"_id": "I1", "name": "rocket.chat",
                                                                   "extraInformation": {"host": "10.50.0.5", "port": "3000"}}}]}


def test_rocketchat_server_lands_on_an_asset(monkeypatch, db):
    from grc.modules.connectors.providers.rocketchat import RocketChatAdapter
    m = VendorMock("chat.bank.example")
    m.route("GET", "/api/v1/me", reply={"_id": "UID1", "username": "caiva"})
    m.route("GET", "/api/v1/statistics", auth=lambda r: r.headers.get("x-auth-token") == "rc-tok", query=set(),
            reply=RC_STATS)
    m.route("GET", "/api/info", reply=RC_INFO)
    m.route("GET", "/api/v1/instances.get", auth=lambda r: r.headers.get("x-auth-token") == "rc-tok", reply=RC_INSTANCES)
    m.start(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(RocketChatAdapter(console_url="https://chat.bank.example",
                                                           credentials={"auth_token": "rc-tok", "user_id": "UID1"},
                                                           config={}), _conn("rocketchat"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    a = db.query(ITAsset).one()
    assert (a.host_name, a.os_version) == ("chat.bank.example", "Linux 6.17.0-1017-aws")
    sec = a.platform_properties["connector_rocketchat"]
    assert sec["data"]["mongo_version"] == "8.0.0" and sec["data"]["deploy_method"] == "docker"
    assert "STATS-SECRET" not in str(sec) and "Dev Person" not in str(sec)
    assert sec["data"]["users_total"] == 412 and sec["data"]["users_email_2fa"] == 35 and sec["data"]["commit_hash"] == "abc123"
    assert sec["all_fields"]["instances.0.instanceRecord.extraInformation.host"] == "10.50.0.5"


# GET /api/v1/server_settings (zulip.com/api/get-server-settings)
ZULIP_SETTINGS = {"authentication_methods": {"password": True, "dev": False, "email": True, "ldap": True,
                                             "remoteuser": False, "github": False, "azuread": True, "gitlab": False,
                                             "apple": False, "google": False, "saml": True, "openid connect": False},
                  "external_authentication_methods": [{"name": "saml:bank", "display_name": "Bank SSO",
                                                       "display_icon": None, "login_url": "/accounts/login/social/saml/bank",
                                                       "signup_url": "/accounts/register/social/saml/bank"}],
                  "zulip_feature_level": 300, "zulip_version": "9.4", "zulip_merge_base": "9.4",
                  "push_notifications_enabled": True, "is_incompatible": False, "email_auth_enabled": True,
                  "require_email_format_usernames": True, "realm_url": "https://chat.bank.example",
                  "realm_name": "Bank", "realm_icon": "/user_avatars/2/realm/icon.png",
                  "realm_description": "<p>Bank chat</p>", "realm_web_public_access_enabled": True,
                  "result": "success", "msg": ""}
# POST /api/v1/register, fetch_event_types=["realm"] (realm_* keys; queue / event ids dropped)
ZULIP_REALM = {"result": "success", "msg": "", "queue_id": "Q-1", "last_event_id": -1, "zulip_version": "9.4",
               "realm_invite_required": False, "realm_password_auth_enabled": True, "realm_enable_spectator_access": True,
               "realm_require_unique_names": False, "realm_disallow_disposable_email_addresses": True,
               "realm_emails_restricted_to_domains": False, "realm_require_e2ee_push_notifications": False,
               "realm_waiting_period_threshold": 0, "realm_message_retention_days": -1, "realm_upload_quota_mib": 5120,
               "realm_allow_message_editing": True, "realm_message_content_allowed_in_email_notifications": True,
               "realm_plan_type": 1, "realm_org_type": 10, "realm_date_created": 1700000000, "realm_video_chat_provider": 1}


def test_zulip_server_lands_on_an_asset_and_scores(monkeypatch, db):
    from grc.modules.connectors.providers.zulip import ZulipAdapter
    m = VendorMock("chat.bank.example")
    m.route("GET", "/api/v1/users/me", reply={"result": "success", "msg": "", "user_id": 5})
    m.route("GET", "/api/v1/server_settings", query=set(), reply=ZULIP_SETTINGS)
    m.route("POST", "/api/v1/register", form={"fetch_event_types": '["realm"]'}, reply=ZULIP_REALM)
    m.start(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(ZulipAdapter(console_url="https://chat.bank.example",
                                                      credentials={"bot_email": "bot@bank.example", "api_key": "k"},
                                                      config={}), _conn("zulip"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    a = db.query(ITAsset).one()
    data = a.platform_properties["connector_zulip"]["data"]
    assert a.host_name == "chat.bank.example" and data["version"] == "9.4" and data["auth_saml"] is True
    assert _factors(a)["zulip__web_public"]["score"] == 0.5
    assert _factors(a)["zulip__invite_required"]["score"] == 1.0 and _factors(a)["zulip__auth_dev"]["score"] == 0.0
    assert data["message_retention_days"] == -1 and "Q-1" not in str(a.platform_properties)


def _raws(monkeypatch):
    """Each provider's adapter record, built by the adapter itself from the fixtures above."""
    from grc.modules.connectors.providers.rocketchat import RocketChatAdapter
    from grc.modules.connectors.providers.zulip import ZulipAdapter
    out = {}
    for name, make, mock in (
            ("webex", _webex, lambda: _webex_mock(monkeypatch)),
            ("zoom", _zoom, lambda: _zoom_mock(monkeypatch)),
            ("mattermost", _mm, lambda: _mm_mock(monkeypatch))):
        m = mock()
        try:
            out[name] = make().fetch_devices()[0].raw
        finally:
            m.stop()
    m = VendorMock("chat.bank.example")
    m.route("GET", "/api/v1/statistics", reply=RC_STATS)
    m.route("GET", "/api/info", reply=RC_INFO)
    m.route("GET", "/api/v1/server_settings", reply=ZULIP_SETTINGS)
    m.route("POST", "/api/v1/register", reply=ZULIP_REALM)
    m.start(monkeypatch)
    try:
        out["rocketchat"] = RocketChatAdapter(console_url="https://chat.bank.example",
                                              credentials={"auth_token": "t", "user_id": "u"}, config={}).fetch_devices()[0].raw
        out["zulip"] = ZulipAdapter(console_url="https://chat.bank.example",
                                    credentials={"bot_email": "b", "api_key": "k"}, config={}).fetch_devices()[0].raw
    finally:
        m.stop()
    return out


def test_whole_collab_record_reaches_the_asset(monkeypatch):
    from grc.services.connector_asset import flatten_record, pick_fields
    for provider, raw in _raws(monkeypatch).items():
        fields = get_provider_meta(provider).asset_fields
        data = pick_fields(fields, raw)
        assert sorted(f.key for f in fields if f.key not in data) == [], provider   # every template path matches
        leaks = [k for k in flatten_record(raw) if any(w in k.lower() for w in ("email", "personid", "sipurl",
                                                                                "activation_code", "token", "passcode",
                                                                                "author", "session_id"))
                 and k.lower() != "totaluseremail2fa"]                           # a count, not an address
        assert leaks == [], provider


def test_collab_score_rules_are_well_formed():
    for provider in ("webex", "zoom", "mattermost", "rocketchat", "zulip", "slack", "msteams", "smtp_email", "office365"):
        for f in get_provider_meta(provider).asset_fields:
            if f.column:
                assert hasattr(ITAsset, f.column), (provider, f.key)
            if f.score:
                assert f.type in {"enum", "bool", "date"} and 0 < f.weight <= 100, (provider, f.key)
                assert f.type != "date" or set(f.score) == {"past"}, (provider, f.key)
                assert all(k == k.lower() and 0 <= v <= 1 for k, v in f.score.items()), (provider, f.key)
    assert score_value(_field("mattermost", "runs_as_root"), True) == 1.0
    assert score_value(_field("mattermost", "server_status"), "UNHEALTHY") == 1.0
    assert score_value(_field("mattermost", "enforce_mfa"), "true") == 0.0


# ─── collab without a device list, and the Risk Posture catalog ────────

def test_collab_adapter_without_devices_is_untouched():
    class Probe:
        def run_sync(self):
            from grc.modules.connectors.base import SyncResult
            return SyncResult(success=True, details={"probe": {}})
    res = sync_runner._dispatch_sync(Probe(), _conn("slack"), None)
    assert res.success and res.details == {"probe": {}}


def test_collab_category_carries_only_scored_device_fields():
    cat = tel.catalog()["collab"]
    assert set(cat["factors"]) == {"webex__connection_status", "zoom__status", "office365__compliance",
                                   "office365__encrypted", "office365__jailbroken", "office365__threat_state",
                                   "mattermost__server_status", "mattermost__database_status",
                                   "mattermost__filestore_status", "mattermost__runs_as_root",
                                   "mattermost__enforce_mfa", "mattermost__open_server", "mattermost__public_links",
                                   "mattermost__audit_logging", "mattermost__saml_idp_cert_expires",
                                   "mattermost__tls_cert_expires",
                                   "zulip__web_public",
                                   # vendor fields that clearly mean risk (the rest of each template is display only)
                                   "webex__workspace_health", "zoom__waiting_room", "zoom__meeting_passcode",
                                   "mattermost__license_expires", "zulip__auth_dev", "zulip__invite_required",
                                   "msteams__health_status", "msteams__os_freshness", "smtp_email__encrypted",
                                   "smtp_email__tls_version", "smtp_email__cert_expires"}
    for k in cat["factors"]:  # every factor names its connector and field (Risk Posture shows where a score came from)
        f = cat["factors"][k]
        assert f["label"].split(": ", 1)[0] == get_provider_meta(f["provider"]).label
        assert f["source"].endswith(f".connector_{f['provider']}.data.{k.split('__', 1)[1]}")
    assert cat["factors"]["webex__connection_status"]["weight"] == 15.0
