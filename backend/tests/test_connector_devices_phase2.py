"""SIEM / identity / MDM device lists -> assets -> Risk Posture factors (phase 2).

Wazuh agents (+ SCA score), Intune managed devices (via the Entra connector), JumpCloud systems and
Okta devices, each over real HTTP against a strict vendor mock (tests/vendor_mock.py), written by
the real sync runner and scored by the real Risk Posture telemetry.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-devices-phase2")

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.base import SyncResult
from grc.modules.connectors.providers.entra import EntraAdapter
from grc.modules.connectors.providers.jumpcloud import JumpCloudAdapter
from grc.modules.connectors.providers.okta import OktaAdapter
from grc.modules.connectors.providers.wazuh import WazuhAdapter
from grc.modules.risk_posture import telemetry as tel
from grc.services.connector_asset import reported_by

from tests.vendor_mock import VendorMock, basic, bearer, header

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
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


# ─── Entra / Intune ───────────────────────────────────────────────────

INTUNE_P1 = [
    {"id": "d1", "deviceName": "LAPTOP-FIN01", "operatingSystem": "Windows", "osVersion": "10.0.22631.4317",
     "complianceState": "noncompliant", "isEncrypted": False, "jailBroken": "Unknown", "serialNumber": "SN-111",
     "ethernetMacAddress": "", "wiFiMacAddress": "A1B2C3D4E5F6", "manufacturer": "Dell Inc.", "model": "Latitude 7440",
     "managedDeviceOwnerType": "company", "managementAgent": "mdm", "lastSyncDateTime": NOW,
     "partnerReportedThreatState": "unknown", "userPrincipalName": "jane@bank.example"},
]
INTUNE_P2 = [
    {"id": "d2", "deviceName": "iPhone-CEO", "operatingSystem": "iOS", "osVersion": "17.5", "complianceState": "compliant",
     "isEncrypted": True, "jailBroken": "False", "serialNumber": "SN-222", "lastSyncDateTime": NOW,
     "partnerReportedThreatState": "secured"},
]


def _entra_mock(monkeypatch, *, devices_status=200):
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com")
    m.route("POST", "/ten-1/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "client_id": None, "client_secret": None,
                  "scope": "https://graph.microsoft.com/.default"},
            reply={"token_type": "Bearer", "expires_in": 3599, "access_token": "g1"})
    m.route("GET", "/v1.0/auditLogs/signIns", auth=bearer("g1"), query={"$top", "$orderby", "$filter"},
            reply={"value": []})

    def devices(r):
        if devices_status != 200:
            return devices_status, {"error": {"code": "Forbidden", "message": "Missing role"}}
        if r.query.get("$skiptoken") == "p2":
            return {"value": INTUNE_P2}
        return {"value": INTUNE_P1,
                "@odata.nextLink": "https://graph.microsoft.com/v1.0/deviceManagement/managedDevices?$top=1000&$skiptoken=p2"}
    m.route("GET", "/v1.0/deviceManagement/managedDevices", auth=bearer("g1"), query={"$top", "$skiptoken"},
            reply=devices)
    m.start(monkeypatch)
    return m


def _entra():
    return EntraAdapter(console_url=None, credentials={"tenant_id": "ten-1", "client_id": "app", "client_secret": "s"})


def test_intune_devices_land_on_assets_and_score(monkeypatch, db):
    m = _entra_mock(monkeypatch)
    known = ITAsset(tenant_id=1, name="fin01", asset_type="workstation", serial_number="SN-111",
                    os_version="Windows 11 (agent)")
    db.add(known)
    db.commit()
    try:
        res = sync_runner._dispatch_sync(_entra(), _conn("entra", "identity"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    assert res.details["assets"] == {"devices": 2, "created": 1, "updated": 1}

    db.refresh(known)
    sec = known.platform_properties["connector_entra"]
    assert sec["category"] == "identity" and sec["record_id"] == "d1"
    assert sec["data"]["compliance"] == "noncompliant" and sec["data"]["encrypted"] is False
    assert "userPrincipalName" not in str(sec)                     # no personal data kept
    assert known.os_version == "Windows 11 (agent)"               # agent value wins
    # maker / model are no longer column fields (asset details come from CAIVA's own scans)
    assert (known.manufacturer, known.model, known.primary_mac) == (None, None, "a1:b2:c3:d4:e5:f6")
    assert reported_by(known)[0]["provider"] == "entra"

    by = _factors(known)
    assert by["entra__compliance"]["score"] == 1.0 and by["entra__encrypted"]["score"] == 1.0
    assert by["entra__jailbroken"]["state"] != "measured"            # "Unknown" is shown, never scored
    phone = db.query(ITAsset).filter(ITAsset.serial_number == "SN-222").one()
    assert phone.origin_source == "connector" and phone.last_seen_source == "identity:entra"
    pb = _factors(phone)
    assert pb["entra__compliance"]["score"] == 0.0 and pb["entra__threat_state"]["score"] == 0.0


def test_intune_permission_missing_does_not_fail_the_signin_sync(monkeypatch, db):
    m = _entra_mock(monkeypatch, devices_status=403)
    try:
        res = sync_runner._dispatch_sync(_entra(), _conn("entra", "identity"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert "403" in res.details["devices_error"]
    assert db.query(ITAsset).count() == 0


# ─── Wazuh ────────────────────────────────────────────────────────────

AGENTS = [
    {"id": "000", "name": "wazuh-manager", "ip": "127.0.0.1", "status": "active", "lastKeepAlive": "9999-12-31T23:59:59Z"},
    {"id": "001", "name": "web01", "ip": "10.1.0.5", "status": "disconnected", "lastKeepAlive": NOW, "version": "Wazuh v4.9.0",
     "os": {"name": "Ubuntu", "version": "22.04.4 LTS", "platform": "ubuntu"}, "group": ["linux", "dmz"],
     "node_name": "node01", "dateAdd": "2024-01-02T03:04:05Z"},
    {"id": "002", "name": "db01", "ip": "any", "status": "active", "lastKeepAlive": NOW,
     "os": {"name": "Microsoft Windows Server 2022", "version": "10.0.20348", "platform": "windows"}},
]


def test_wazuh_agents_with_sca_score(monkeypatch, db):
    m = VendorMock("wazuh.example.com", "idx.example.com")
    m.route("POST", "/security/user/authenticate", auth=basic("wazuh-wui", "pw"), reply={"data": {"token": "jw"}})
    m.route("GET", "/agents", auth=bearer("jw"), query={"limit", "offset"},
            reply=lambda r: {"data": {"affected_items": AGENTS if r.query["offset"] == "0" else [],
                                      "total_affected_items": 3}})
    m.route("GET", "/sca/001", auth=bearer("jw"), reply={"data": {"affected_items": [
        {"policy_id": "cis_ubuntu22-04", "name": "CIS Ubuntu 22.04", "score": 55, "pass": 110, "fail": 90},
        {"policy_id": "sca_unix_audit", "name": "Unix audit", "score": 92, "pass": 46, "fail": 4}]}})
    m.route("GET", "/sca/002", auth=bearer("jw"), reply={"data": {"affected_items": []}})
    m.route("POST", "/wazuh-alerts-\\*/_search", auth=basic("admin", "ipw"), json={"query"},
            reply={"hits": {"hits": []}})
    m.start(monkeypatch)
    try:
        ad = WazuhAdapter(console_url="https://wazuh.example.com:55000",
                          credentials={"username": "wazuh-wui", "password": "pw", "indexer_password": "ipw"},
                          config={"indexer_url": "https://idx.example.com:9200"})
        res = sync_runner._dispatch_sync(ad, _conn("wazuh", "siem"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    assert res.details["assets"]["devices"] == 2                     # the manager (000) is not an endpoint
    web = db.query(ITAsset).filter(ITAsset.host_name == "web01").one()
    sec = web.platform_properties["connector_wazuh"]
    assert sec["agent_status"] == "offline" and sec["data"]["sca_policy"] == "CIS Ubuntu 22.04"   # worst policy
    assert web.ip_address == "10.1.0.5" and web.os_version == "Ubuntu 22.04.4 LTS"
    by = _factors(web)
    assert by["wazuh__agent_status"]["score"] == 1.0
    assert by["wazuh__sca_score"]["score"] == pytest.approx(0.75)    # 100% = 0 ... 40% = full
    db01 = db.query(ITAsset).filter(ITAsset.host_name == "db01").one()
    assert db01.ip_address is None                                   # "any" is not an address
    assert _factors(db01)["wazuh__sca_score"]["state"] != "measured"  # no SCA result = not measured


# ─── JumpCloud ────────────────────────────────────────────────────────

def test_jumpcloud_systems(monkeypatch, db):
    systems = [{"_id": "s1", "hostname": "mac-dev7", "displayName": "Dev 7", "os": "Mac OS X", "version": "14.5",
                "serialNumber": "C02XYZ", "active": False, "lastContact": NOW, "remoteIP": "203.0.113.9",
                "fde": {"active": False, "keyPresent": False}, "allowMultiFactorAuthentication": True,
                "networkInterfaces": [{"address": "127.0.0.1", "family": "IPv4", "internal": True, "name": "lo0"},
                                      {"address": "fe80::1", "family": "IPv6", "internal": False, "name": "en0"},
                                      {"address": "192.168.4.21", "family": "IPv4", "internal": False, "name": "en0"}]}]
    m = VendorMock("console.jumpcloud.com")
    m.route("GET", "/api/systems", auth=header("x-api-key", "k1"), query={"limit", "skip"},
            reply=lambda r: {"totalCount": 1, "results": systems if r.query["skip"] == "0" else []})
    m.start(monkeypatch)
    try:
        devices = JumpCloudAdapter(console_url=None, credentials={"api_key": "k1"}).fetch_devices()
    finally:
        m.stop()
    assert [(d.host_name, d.ip_address, d.serial_number, d.agent_status) for d in devices] == [
        ("mac-dev7", "192.168.4.21", "C02XYZ", "online")]           # local IPv4, never the shared remoteIP
    res = SyncResult(success=True)
    sync_runner._write_devices(devices, _conn("jumpcloud", "identity"), db, res)
    a = db.query(ITAsset).one()
    assert _factors(a)["jumpcloud__disk_encryption"]["score"] == 1.0


# ─── Okta ─────────────────────────────────────────────────────────────

def test_okta_devices_paged_and_matched_by_serial(monkeypatch, db):
    known = ITAsset(tenant_id=1, name="old-name", asset_type="workstation", serial_number="FVFG1234")
    db.add(known)
    db.commit()
    page1 = [{"id": "g1", "status": "ACTIVE", "lastUpdated": NOW,
              "profile": {"displayName": "Jane's MacBook", "platform": "MACOS", "osVersion": "14.5",
                          "serialNumber": "FVFG1234", "diskEncryptionType": "NONE", "secureHardwarePresent": True,
                          "registered": True, "manufacturer": "Apple", "model": "MacBookPro18,1"},
              "_embedded": {"users": [{"managementStatus": "NOT_MANAGED", "screenLockType": "BIOMETRIC",
                                       "user": {"id": "u1", "profile": {"login": "jane@bank.com"}}}]}}]
    page2 = [{"id": "g2", "status": "ACTIVE", "lastUpdated": NOW,
              "profile": {"displayName": "Pixel 8", "platform": "ANDROID", "osVersion": "14",
                          "diskEncryptionType": "FULL", "secureHardwarePresent": True}}]

    def devices(r):
        assert r.query.get("expand") == "user"  # the MDM status is only on the embedded users
        if r.query.get("after") == "c2":
            return page2
        return 200, page1, {"Link": '<https://acme.okta.com/api/v1/devices?limit=20&expand=user&after=c2>; rel="next"'}
    m = VendorMock("acme.okta.com")
    m.route("GET", "/api/v1/devices", auth=header("authorization", "SSWS t1"), query={"limit", "after", "expand"}, reply=devices)
    m.start(monkeypatch)
    try:
        devs = OktaAdapter(console_url="https://acme.okta.com", credentials={"api_token": "t1"}).fetch_devices()
    finally:
        m.stop()
    assert [d.device_id for d in devs] == ["g1", "g2"]
    res = SyncResult(success=True)
    sync_runner._write_devices(devs, _conn("okta", "identity"), db, res)
    assert res.details["assets"] == {"devices": 2, "created": 1, "updated": 1}
    db.refresh(known)
    assert known.platform_properties["connector_okta"]["data"]["disk_encryption"] == "NONE"
    assert _factors(known)["okta__disk_encryption"]["score"] == 1.0
    assert known.platform_properties["connector_okta"]["data"]["managed"] == "NOT_MANAGED"
    assert _factors(known)["okta__managed"]["score"] == 1.0
    assert "jane@bank.com" not in str(known.platform_properties)  # the embedded user is a person: not kept
