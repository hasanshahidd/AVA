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
    "lastSeen": "2023-08-15T14:04:00.444Z", "managedBy": "CISCO", "devicePlatform": "cisco"}]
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
    assert (known.ip_address, known.primary_mac, known.model) == ("10.20.0.31", "11:22:33:44:AA:FF", "Cisco Webex DX80")

    by = _factors(known)
    # measured (not stale) although lastSeen is old: the status is what Control Hub reports now
    assert by["webex__connection_status"]["state"] == "measured"
    assert by["webex__connection_status"]["score"] == 0.5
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
    assert [d.device_id for d in devs] == ["DEV-2"] and len(m.calls) == 1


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


def _zoom_mock(monkeypatch, *, rooms_status=200):
    m = VendorMock("api.zoom.us", "zoom.us")
    m.route("GET", "/v2/users/sec@bank.example", auth=bearer("tok"), reply={"id": "U1", "account_id": "acc"})

    def rooms(r):
        if rooms_status != 200:
            return rooms_status, {"code": 4711, "message": "Invalid access token, does not contain scopes:[room:read:admin]"}
        if r.query.get("next_page_token") == "pg2":
            return {"page_size": 30, "next_page_token": "", "rooms": [{"id": "R2", "room_id": "R2", "name": "Huddle", "status": "Available"}]}
        return {"page_size": 30, "next_page_token": "pg2",
                "rooms": [{"id": "R1", "room_id": "R1", "name": "Board Room", "status": "Offline", "location_id": "L1"}]}
    m.route("GET", "/v2/rooms", auth=bearer("tok"), query={"next_page_token"}, reply=rooms)
    m.route("GET", r"/v2/rooms/(R1|R2)/devices", auth=bearer("tok"), query=set(),
            reply=lambda r: {"devices": ROOM_DEVICES[r.match.group(1)]})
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
                           "app_version": "5.9.1 (2581)", "device_system": "Win10 Build 19043.1266",
                           "firmware": "1.1.1", "manufacturer": "Poly", "model": "Studio X50",
                           "mac_addresses": ["01-23-45-67-89-AB"]}
    assert (pc.host_name, pc.ip_address, pc.primary_mac) == ("ZR-BOARD", "10.30.0.12", "01-23-45-67-89-AB")
    assert (pc.manufacturer, pc.model) == ("Poly", "Studio X50")
    assert _factors(pc)["zoom__status"]["score"] == 1.0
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


def test_office365_intune_permission_missing_keeps_collab_sync_ok(monkeypatch, db):
    m = _o365_mock(monkeypatch, devices_status=403)
    try:
        res = sync_runner._dispatch_sync(_o365(), _conn("office365"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert "403" in res.details["devices_error"]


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
                                   "office365__encrypted", "office365__jailbroken", "office365__threat_state"}
    assert cat["factors"]["webex__connection_status"]["weight"] == 15.0
