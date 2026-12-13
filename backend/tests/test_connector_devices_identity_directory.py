"""Identity / directory device lists -> assets -> Risk Posture factors.

Google Workspace ChromeOS + mobile devices (Directory API), Duo endpoints (Admin API) and FreeIPA hosts
(host_find), each over real HTTP against a strict vendor mock (tests/vendor_mock.py), written by the real
sync runner (identity: run_sync -> _write_devices; directory: _sync_directory, people then devices) and
scored by the real Risk Posture telemetry.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-devices-identity-directory")

import base64
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import jwt
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, GRCUser, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.asset_fields import ASSET_FIELDS
from grc.modules.connectors.providers.directories import EntraDirectoryAdapter, GoogleDirectoryAdapter
from grc.modules.connectors.providers.duo import DuoAdapter, duo_signature
from grc.modules.connectors.providers.freeipa import FreeIpaDirectoryAdapter
from grc.modules.connectors.providers.google_workspace import (
    CHROMEOS_SCOPE, DIRECTORY_SCOPE, MOBILE_SCOPE, REPORTS_SCOPE, GoogleWorkspaceAdapter)
from grc.modules.risk_posture import telemetry as tel

from tests.test_connectors_identity import DUO, GOOGLE, _mk
from tests.vendor_mock import VendorMock, bearer, header

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def test_skipped_providers_have_no_device_template():
    for p in ("auth0", "keycloak", "onelogin", "pingone",
              "auth0_directory", "keycloak_directory", "onelogin_directory", "pingone_directory"):
        assert p not in ASSET_FIELDS
    for p in ("google_workspace", "google_directory", "duo", "duo_directory", "freeipa_directory",
              "entra_directory", "okta_directory", "jumpcloud_directory"):
        assert ASSET_FIELDS[p]


def test_templates_have_unique_keys_and_keep_the_earlier_scores():
    for p in ("google_workspace", "duo", "freeipa_directory", "entra", "okta", "jumpcloud"):
        keys = [f.key for f in ASSET_FIELDS[p]]
        assert len(keys) == len(set(keys)), p
    weights = {(p, f.key): f.weight for p in ("entra", "okta", "jumpcloud") for f in ASSET_FIELDS[p] if f.score}
    assert {
        ("entra", "compliance"): 40, ("entra", "encrypted"): 30, ("entra", "jailbroken"): 30,
        ("entra", "threat_state"): 25, ("okta", "disk_encryption"): 30, ("okta", "secure_hardware"): 10,
        ("jumpcloud", "disk_encryption"): 30}.items() <= weights.items()
    for twin, ident in (("entra_directory", "entra"), ("okta_directory", "okta"), ("jumpcloud_directory", "jumpcloud"),
                        ("google_directory", "google_workspace"), ("duo_directory", "duo")):
        assert [(f.key, f.path) for f in ASSET_FIELDS[twin]] == [(f.key, f.path) for f in ASSET_FIELDS[ident]]
        assert not any(f.score for f in ASSET_FIELDS[twin])
    # a server's "e-mail sign-in on" switch, a count of users with e-mail 2FA, a workspace's allowed sign-up
    # domain and a server's e-mail notification health are not personal data
    assert not any(("activationLock" in f.path or "email" in f.path.lower())
                   and f.type not in ("bool", "number")
                   and f.path not in ("team.email_domain", "support_packet.notifications.email.status")
                   for p in ASSET_FIELDS for f in ASSET_FIELDS[p])


# ─── Google Workspace: ChromeOS + mobile devices ──────────────────────

CHROME_P1 = [  # autoUpdateExpiration only (deprecated epoch-ms form): 2019-07-01 = updates ended
    {"deviceId": "c1", "serialNumber": "5CD123", "model": "HP Chromebook 14", "osVersion": "120.0.6099.235",
     "status": "ACTIVE", "lastSync": NOW, "orgUnitPath": "/Branches/Karachi", "macAddress": "a0b1c2d3e4f5",
     "autoUpdateExpiration": "1561964400000", "bootMode": "Verified", "chromeOsType": "CHROME_OS",
     "annotatedAssetId": "LT-0042", "annotatedLocation": "Floor 3", "annotatedUser": "ana@bank.com",
     "recentUsers": [{"type": "USER_TYPE_MANAGED", "email": "ana@bank.com"}], "kind": "admin#directory#chromeosdevice",
     "cpuInfo": [{"model": "Intel(R) Core(TM) i5-1235U", "architecture": "x86_64"}], "systemRamTotal": "8201338880",
     "tpmVersionInfo": {"family": "322e3000", "firmwareVersion": "2.3.3"}, "osVersionCompliance": "NOT_COMPLIANT",
     "lastKnownNetwork": [{"ipAddress": "10.20.4.17", "wanIpAddress": "203.0.113.40"}]},
]
CHROME_P2 = [
    {"deviceId": "c2", "serialNumber": "5CD999", "model": "Acer Chromebook Spin", "osVersion": "124.0.6367.111",
     "status": "ACTIVE", "lastSync": NOW, "orgUnitPath": "/HQ", "ethernetMacAddress": "a0b1c2d3e4ff",
     "autoUpdateThrough": "2099-06-30T00:00:00Z", "bootMode": "Dev", "chromeOsType": "CHROME_OS"},
]
MOBILE = [
    {"resourceId": "m1", "deviceId": "and-1", "serialNumber": "R58N12", "model": "Pixel 8", "os": "Android 14",
     "type": "ANDROID", "status": "APPROVED", "lastSync": NOW, "wifiMacAddress": "aa:bb:cc:dd:ee:01",
     "manufacturer": "Google", "deviceCompromisedStatus": "Compromise detected", "encryptionStatus": "Not encrypted",
     "devicePasswordStatus": "On", "email": ["jo@bank.com"], "name": ["Jo Khan"], "unknownSourcesStatus": True,
     "adbStatus": False, "developerOptionsStatus": True, "securityPatchLevel": "1717200000000", "brand": "google",
     "kind": "admin#directory#mobiledevice"},
]


def _google_mock(monkeypatch, *, refused=(), users=None):
    """Token per delegated scope (one JWT = one scope); a scope in `refused` is not delegated."""
    tokens = {REPORTS_SCOPE: "tr", CHROMEOS_SCOPE: "tc", MOBILE_SCOPE: "tm", DIRECTORY_SCOPE: "td"}
    m = VendorMock("oauth2.googleapis.com", "admin.googleapis.com")

    def token(r):
        scope = jwt.decode(r.form["assertion"], options={"verify_signature": False})["scope"]
        if scope in refused or scope not in tokens:
            return 401, {"error": "unauthorized_client", "error_description": "Client is unauthorized"}
        return {"access_token": tokens[scope], "expires_in": 3599, "token_type": "Bearer"}
    m.route("POST", "/token", form={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": None},
            reply=token)
    m.route("GET", "/admin/reports/v1/activity/users/all/applications/login", auth=bearer("tr"),
            query={"maxResults", "startTime", "pageToken"}, reply={"kind": "admin#reports#activities", "items": []})

    def device_list(key, first, second=None):
        def reply(r):
            if r.query.get("projection") != "FULL":  # the full record, never a trimmed one
                return 400, {"error": {"code": 400, "message": "expected projection=FULL"}}
            if r.query.get("pageToken") == "p2":
                return {"kind": "admin#directory#chromeosdevices", key: second}
            return {key: first, **({"nextPageToken": "p2"} if second else {})}
        return reply
    m.route("GET", "/admin/directory/v1/customer/my_customer/devices/chromeos", auth=bearer("tc"),
            query={"maxResults", "projection", "pageToken"}, required={"maxResults"},
            reply=device_list("chromeosdevices", CHROME_P1, CHROME_P2))
    m.route("GET", "/admin/directory/v1/customer/my_customer/devices/mobile", auth=bearer("tm"),
            query={"maxResults", "projection", "pageToken"}, required={"maxResults"},
            reply=device_list("mobiledevices", MOBILE))
    if users is not None:
        m.route("GET", "/admin/directory/v1/users", auth=bearer("td"),
                query={"customer", "maxResults", "pageToken"}, reply={"users": users})
    m.start(monkeypatch)
    return m


def test_google_devices_land_on_assets_and_score(monkeypatch, db):
    known = ITAsset(tenant_id=1, name="lt-0042", asset_type="workstation", serial_number="5CD123",
                    os_version="ChromeOS (agent)")
    db.add(known)
    db.commit()
    m = _google_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_mk(GoogleWorkspaceAdapter, **GOOGLE), _conn("google_workspace", "identity"), db)
    finally:
        m.stop()
    assert res.success and not res.errors and "devices_error" not in res.details
    assert res.details["assets"] == {"devices": 3, "created": 2, "updated": 1}
    assert [c.query["maxResults"] for c in m.requests_to(r".*/devices/(chromeos|mobile)")] == ["300", "300", "100"]

    db.refresh(known)
    sec = known.platform_properties["connector_google_workspace"]
    assert sec["category"] == "identity" and sec["record_id"] == "c1"
    assert sec["data"]["auto_update_end"].startswith("2019-07-01") and sec["data"]["org_unit"] == "/Branches/Karachi"
    assert (sec["data"]["cpu"], sec["data"]["tpm_firmware"], sec["data"]["lan_ip"]) == (
        "Intel(R) Core(TM) i5-1235U", "2.3.3", "10.20.4.17")
    assert "bank.com" not in str(sec["data"])                       # owner e-mails never kept as fields
    assert known.os_version == "ChromeOS (agent)" and known.primary_mac == "a0:b1:c2:d3:e4:f5"
    by = _factors(known)
    assert by["google_workspace__auto_update_end"]["score"] == 0.8 and by["google_workspace__boot_mode"]["score"] == 0.0
    assert by["google_workspace__os_compliance"]["score"] == 0.6

    dev = db.query(ITAsset).filter(ITAsset.serial_number == "5CD999").one()
    assert dev.origin_source == "connector" and dev.last_seen_source == "identity:google_workspace"
    assert dev.model == "Acer Chromebook Spin" and dev.os_version == "ChromeOS 124.0.6367.111"
    db_ = _factors(dev)
    assert db_["google_workspace__boot_mode"]["score"] == 1.0 and db_["google_workspace__auto_update_end"]["score"] == 0.0

    phone = db.query(ITAsset).filter(ITAsset.serial_number == "R58N12").one()
    pdata = phone.platform_properties["connector_google_workspace"]["data"]
    assert pdata["mobile_type"] == "ANDROID" and pdata["password"] == "On"
    assert "bank.com" not in str(pdata) and "Jo Khan" not in str(pdata)
    pb = _factors(phone)
    assert pb["google_workspace__compromised"]["score"] == 1.0 and pb["google_workspace__encryption"]["score"] == 1.0
    assert pb["google_workspace__unknown_sources"]["score"] == 1.0 and pb["google_workspace__adb"]["score"] == 0.0
    assert phone.manufacturer == "Google" and phone.primary_mac == "aa:bb:cc:dd:ee:01"


def test_google_one_scope_not_delegated_keeps_the_other(monkeypatch, db):
    m = _google_mock(monkeypatch, refused={MOBILE_SCOPE})
    try:
        res = sync_runner._dispatch_sync(_mk(GoogleWorkspaceAdapter, **GOOGLE), _conn("google_workspace", "identity"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert res.details["assets"]["devices"] == 2 and not m.requests_to(r".*/devices/mobile")


def test_google_no_device_scope_does_not_fail_the_signin_sync(monkeypatch, db):
    m = _google_mock(monkeypatch, refused={MOBILE_SCOPE, CHROMEOS_SCOPE})
    try:
        res = sync_runner._dispatch_sync(_mk(GoogleWorkspaceAdapter, **GOOGLE), _conn("google_workspace", "identity"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert "401" in res.details["devices_error"]
    assert db.query(ITAsset).count() == 0


def test_google_directory_imports_people_then_devices(monkeypatch, db):
    users = [{"id": "u1", "primaryEmail": "ana@bank.com", "name": {"fullName": "Ana Diaz"}, "suspended": False}]
    m = _google_mock(monkeypatch, users=users, refused={MOBILE_SCOPE})
    try:
        res = sync_runner._dispatch_sync(_mk(GoogleDirectoryAdapter, **GOOGLE), _conn("google_directory", "directory"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert res.details["directory"]["created"] == 1 and db.query(GRCUser).one().email == "ana@bank.com"
    assert res.details["assets"] == {"devices": 2, "created": 2, "updated": 0}
    dev = db.query(ITAsset).filter(ITAsset.serial_number == "5CD999").one()
    assert dev.last_seen_source == "directory:google_directory"
    # the directory twin shows the vendor's fields but does not score them: the identity connector's copy does,
    # so one fact never counts twice when both are connected
    assert dev.platform_properties["connector_google_directory"]["data"]["boot_mode"]
    assert "google_directory__boot_mode" not in _factors(dev)


# ─── Microsoft Entra directory: the inherited Intune list is optional ──

def test_entra_directory_without_intune_permission_still_imports_people(monkeypatch, db):
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com")
    m.route("POST", "/ten-1/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "client_id": None, "client_secret": None,
                  "scope": "https://graph.microsoft.com/.default"},
            reply={"token_type": "Bearer", "expires_in": 3599, "access_token": "g1"})
    m.route("GET", "/v1.0/users", auth=bearer("g1"), query={"$top", "$select"},
            reply={"value": [{"id": "e1", "displayName": "Bo", "mail": "bo@bank.com", "userPrincipalName": "bo@bank.com",
                              "accountEnabled": True}]})
    m.route("GET", "/v1.0/deviceManagement/managedDevices", auth=bearer("g1"), query={"$top", "$skiptoken"},
            reply=(403, {"error": {"code": "Forbidden", "message": "Missing role"}}))
    m.start(monkeypatch)
    try:
        adapter = EntraDirectoryAdapter(console_url=None,
                                        credentials={"tenant_id": "ten-1", "client_id": "app", "client_secret": "s"})
        res = sync_runner._dispatch_sync(adapter, _conn("entra_directory", "directory"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert res.details["directory"]["created"] == 1 and "403" in res.details["devices_error"]
    assert db.query(ITAsset).count() == 0


# ─── Cisco Duo endpoints ──────────────────────────────────────────────

def _duo_signed(ikey, skey):
    def check(r):
        auth = r.headers.get("authorization", "")
        if not auth.startswith("Basic "):
            return False
        user, _, sig = base64.b64decode(auth[6:]).decode().partition(":")
        return user == ikey and sig == duo_signature(skey, r.headers.get("date", ""), r.method, r.host, r.path, r.query)
    return check


ENDPOINTS = [  # shaped like the Admin API reference's example (a Duo Desktop Mac, a 2FA phone)
    {"browsers": [{"browser_family": "Chrome", "browser_version": "126.0", "flash_version": "uninstalled",
                   "java_version": "uninstalled", "last_used": int(time.time())}],
     "computer_sid": "", "cpu_id": "", "device_id": "", "device_identifier": "C02ABC123",
     "device_identifier_type": "hardware_serial", "device_name": "mac-fin-07", "device_udid": "",
     "device_username": "jdoe", "device_username_type": "os_username", "disk_encryption_status": "Off",
     "domain_sid": "", "email": "jdoe@bank.example", "epkey": "EP18JX1A10AB102M2T2X", "firewall_status": "On",
     "hardware_uuid": "11111111-2222-3333-4444-555555555555", "health_app_client_version": "2.30.0",
     "health_data_last_collected": int(time.time()), "last_updated": int(time.time()), "machine_guid": "",
     "model": "", "os_build": "23F79", "os_family": "Mac OS X", "os_version": "14.5",
     "os_software_status": "end-of-life", "password_status": "Set",
     "security_agents": [{"security_agent": "CrowdStrike", "version": "7.10"}], "trusted_endpoint": "yes",
     "type": "", "username": "jdoe"},
    {"browsers": [], "computer_sid": "", "cpu_id": "", "device_id": "", "device_identifier": "",
     "device_identifier_type": "", "device_name": "", "device_udid": "", "device_username": "",
     "device_username_type": "", "disk_encryption_status": "Unknown", "domain_sid": "", "email": "jdoe@bank.example",
     "epkey": "EP65MWZWXA10AB1027TQ", "firewall_status": "Unknown", "hardware_uuid": "",
     "health_app_client_version": "", "health_data_last_collected": "", "last_updated": int(time.time()),
     "machine_guid": "", "model": "iPhone 15", "os_build": "", "os_family": "iOS", "os_version": "17.5",
     "os_software_status": "unknown", "password_status": "Unknown", "security_agents": [],
     "trusted_endpoint": "unknown", "type": "", "username": "jdoe"},
]


def _duo_mock(monkeypatch, *, endpoints_status=200):
    m = VendorMock("api-abc123.duosecurity.com")
    signed = _duo_signed(DUO["creds"]["integration_key"], DUO["creds"]["secret_key"])
    m.route("GET", "/admin/v2/logs/authentication", auth=signed, query={"mintime", "maxtime", "limit", "next_offset"},
            reply={"stat": "OK", "response": {"authlogs": [], "metadata": {}}})

    def endpoints(r):
        if endpoints_status != 200:
            return endpoints_status, {"stat": "FAIL", "code": 40301, "message": "Access forbidden"}
        if int(r.query["limit"]) > 500:
            return 400, {"stat": "FAIL", "code": 40002, "message": "Invalid request parameters"}
        off = int(r.query.get("offset") or 0)
        meta = {"total_objects": 2, **({"next_offset": 1} if off == 0 else {"prev_offset": 0})}
        return {"stat": "OK", "response": ENDPOINTS[off:off + 1], "metadata": meta}
    m.route("GET", "/admin/v1/endpoints", auth=signed, query={"limit", "offset"}, reply=endpoints)
    m.start(monkeypatch)
    return m


def test_duo_endpoints_land_on_assets_and_score(monkeypatch, db):
    m = _duo_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(_mk(DuoAdapter, **DUO), _conn("duo", "identity"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    # the 2FA phone carries no host name or serial: nothing identifies an asset, so none is created
    assert res.details["assets"] == {"devices": 2, "created": 1, "updated": 0}
    a = db.query(ITAsset).one()
    assert (a.host_name, a.serial_number, a.os_version) == ("mac-fin-07", "C02ABC123", "Mac OS X 14.5")
    sec = a.platform_properties["connector_duo"]
    assert sec["record_id"] == "EP18JX1A10AB102M2T2X" and sec["data"]["trusted_endpoint"] == "yes"
    assert "jdoe" not in str(sec)                                     # no user name / e-mail kept
    by = _factors(a)
    assert by["duo__disk_encryption"]["score"] == 1.0 and by["duo__firewall"]["score"] == 0.0
    assert by["duo__os_support"]["score"] == 1.0


def test_duo_without_resource_read_keeps_the_log_sync(monkeypatch, db):
    m = _duo_mock(monkeypatch, endpoints_status=403)
    try:
        res = sync_runner._dispatch_sync(_mk(DuoAdapter, **DUO), _conn("duo", "identity"), db)
    finally:
        m.stop()
    assert res.success and not res.errors and "403" in res.details["devices_error"]


# ─── FreeIPA: users, then the host registry, through _sync_directory ──

HOSTS = [  # host_find all=True: every LDAP attribute a list, flags plain
    {"dn": "fqdn=db01.ipa.bank.local,cn=computers,cn=accounts,dc=ipa,dc=bank,dc=local",
     "fqdn": ["db01.ipa.bank.local"], "ipauniqueid": ["h-1"], "nsosversion": ["RHEL 9.4"],
     "nshardwareplatform": ["x86_64"], "nshostlocation": ["DC-1 rack 4"], "l": ["Karachi"],
     "macaddress": ["00:15:5D:01:02:03"], "description": ["Core banking DB"], "userclass": ["db", "pci"],
     "managedby_host": ["db01.ipa.bank.local"], "ipakrbokasdelegate": True, "ipakrboktoauthasdelegate": False,
     "ipakrbrequirespreauth": True, "memberof_hostgroup": ["db-servers"],
     "krbprincipalname": ["host/db01.ipa.bank.local@IPA.BANK.LOCAL"], "objectclass": ["ipahost", "top"]},
    {"dn": "fqdn=new01.ipa.bank.local,cn=computers,cn=accounts,dc=ipa,dc=bank,dc=local",
     "fqdn": ["new01.ipa.bank.local"], "ipauniqueid": ["h-2"], "managedby_host": ["new01.ipa.bank.local"]},
]
# host_find never computes enrolment; host_show does (ipaserver/plugins/host.py)
ENROLMENT = {"db01.ipa.bank.local": (True, False), "new01.ipa.bank.local": (False, True)}


def _ipa_mock(monkeypatch):
    m = VendorMock("ipa.bank.com")
    m.route("POST", "/ipa/session/login_password", form={"user": "svc", "password": "pw"},
            reply=lambda r: (200, b"", {"Set-Cookie": "ipa_session=MagBearerToken=s1; Path=/ipa; HttpOnly"}))

    def rpc(r):
        method, (args, opts) = r.json["method"], r.json["params"]
        if method == "user_find":
            return {"error": None, "result": {"result": [{"uid": ["ana"]}], "count": 1, "truncated": False}}
        if method == "batch" and args and args[0]["method"] == "host_show":
            return {"error": None, "result": {"count": len(args), "results": [
                {"result": {"fqdn": c["params"][0], "has_keytab": ENROLMENT[c["params"][0][0]][0],
                            "has_password": ENROLMENT[c["params"][0][0]][1]}, "error": None} for c in args]}}
        if method == "batch":
            return {"error": None, "result": {"count": 1, "results": [
                {"result": {"uid": ["ana"], "cn": ["Ana Diaz"], "mail": ["ana@bank.com"], "ipauniqueid": ["u-1"],
                            "nsaccountlock": False}, "error": None}]}}
        if method == "host_find" and opts.get("all") is True:
            return {"error": None, "result": {"result": HOSTS, "count": 2, "truncated": False,
                                              "summary": "2 hosts matched"}}
        return {"error": {"code": 3005, "name": "CommandError", "message": f"unknown command '{method}'"}, "result": None}
    m.route("POST", "/ipa/session/json", auth=header("cookie", "ipa_session=MagBearerToken=s1"),
            json={"method", "params", "id"}, reply=rpc)
    m.start(monkeypatch)
    return m


def test_freeipa_directory_imports_people_then_hosts(monkeypatch, db):
    known = ITAsset(tenant_id=1, name="db01", asset_type="server", primary_mac="00-15-5d-01-02-03")
    db.add(known)
    db.commit()
    m = _ipa_mock(monkeypatch)
    try:
        adapter = FreeIpaDirectoryAdapter(console_url="https://ipa.bank.com",
                                          credentials={"username": "svc", "password": "pw"}, config={})
        res = sync_runner._dispatch_sync(adapter, _conn("freeipa_directory", "directory"), db)
    finally:
        m.stop()
    assert res.success and not res.errors
    assert res.details["directory"]["created"] == 1 and db.query(GRCUser).one().email == "ana@bank.com"
    assert res.details["assets"] == {"devices": 2, "created": 1, "updated": 1}

    db.refresh(known)
    data = known.platform_properties["connector_freeipa_directory"]["data"]
    assert data == {"os": "RHEL 9.4", "platform": "x86_64", "location": "DC-1 rack 4", "locality": "Karachi",
                    "host_class": ["db", "pci"], "enrolled": True, "otp_pending": False,
                    "managed_by": "db01.ipa.bank.local", "description": "Core banking DB",
                    "principal": "host/db01.ipa.bank.local@IPA.BANK.LOCAL", "mac_addresses": "00:15:5D:01:02:03",
                    "host_name": "db01.ipa.bank.local", "host_id": "h-1", "unconstrained_delegation": True,
                    "protocol_transition": False, "preauth_required": True, "host_groups": "db-servers"}
    assert _factors(known)["freeipa_directory__unconstrained_delegation"]["score"] == 1.0
    assert known.os_version == "RHEL 9.4" and known.host_name == "db01.ipa.bank.local"
    new = db.query(ITAsset).filter(ITAsset.host_name == "new01.ipa.bank.local").one()
    assert new.last_seen_source == "directory:freeipa_directory"
    assert new.platform_properties["connector_freeipa_directory"]["data"] == {
        "enrolled": False, "otp_pending": True, "managed_by": "new01.ipa.bank.local",
        "host_name": "new01.ipa.bank.local", "host_id": "h-2"}
    assert _factors(new)["freeipa_directory__enrolled"]["score"] == 1.0
