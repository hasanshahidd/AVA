"""Identity / directory / ticketing templates read the vendor's whole documented record: every template path
matches a realistic record (shaped as each vendor's API reference documents it, through the adapter's own
mapping), personal keys never reach the asset, and the risk rules score as intended."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-identity-ticketing-records")

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from grc.modules.connectors import sync_runner
from grc.modules.connectors.base import AssetTicket
from grc.modules.connectors.providers import jumpcloud, okta
from grc.modules.connectors.providers.freeipa import FreeIpaDirectoryAdapter
from grc.modules.connectors.providers.servicenow import ServiceNowAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY
from grc.services.connector_asset import flatten_record, pick_fields, score_value

NOW = datetime.now(timezone.utc)
PERSONAL = ("email", "mail", "upn", "username", "user_name", "imei", "meid", "udid", "phone", "users")

# GET /api/v1/devices?expand=user (Device object + _embedded.users, Okta Management API)
OKTA_DEVICE = {
    "id": "guo4a5u7JHHhjXrMK0g4", "status": "ACTIVE", "created": "2026-01-10T10:00:00.000Z",
    "lastUpdated": "2026-12-12T10:00:00.000Z", "resourceType": "UDDevice", "resourceId": "guo4a5u7JHHhjXrMK0g4",
    "resourceAlternateId": None, "resourceDisplayName": {"value": "WS-0142", "sensitive": False},
    "profile": {"displayName": "WS-0142", "platform": "WINDOWS", "manufacturer": "Dell Inc.", "model": "Latitude 7440",
                "osVersion": "10.0.22631.4602", "serialNumber": "7Q2KXY3", "registered": True,
                "secureHardwarePresent": True, "diskEncryptionType": "ALL_INTERNAL_VOLUMES", "integrityJailbreak": False,
                "sid": "S-1-5-21-1180699209-877415012-3182924384-1004", "tpmPublicKeyHash": "3hBK4kLgbn1QZx0c",
                "managed": False, "imei": "35-209900-176148-1", "udid": "00008030-001A"},
    "_links": {"self": {"href": "https://bank.okta.com/api/v1/devices/guo4a5u7JHHhjXrMK0g4"}},
    "_embedded": {"users": [{"managementStatus": "NOT_MANAGED", "screenLockType": "BIOMETRIC",
                             "user": {"id": "00u1", "profile": {"login": "ana@bank.com", "email": "ana@bank.com"}}}]},
}

# GET /api/systems (components.schemas.system, JumpCloud API v1)
JC_SYSTEM = {
    "_id": "63f1c0ffee", "active": False, "agentVersion": "1.150.0", "allowMultiFactorAuthentication": False,
    "allowPublicKeyAuthentication": True, "allowSshPasswordAuthentication": True, "allowSshRootLogin": False,
    "amazonInstanceID": "i-0abc123", "arch": "x86_64", "archFamily": "x86", "azureAdJoined": False,
    "created": "2025-03-01T09:00:00.000Z", "description": "Branch web server", "desktopCapable": False,
    "displayManager": "gdm", "displayName": "web-07", "domainInfo": {"domainName": "bank.local", "partOfDomain": True},
    "fde": {"active": False, "keyPresent": False}, "fileSystem": "ext4", "hasServiceAccount": False,
    "hostname": "web-07.bank.local", "hwVendor": "HPE", "isPolicyBound": True,
    "lastContact": (NOW - timedelta(days=45)).isoformat(),
    "mdm": {"vendor": "none", "userApproved": False, "dep": False, "enrollmentType": "unknown", "lostModeStatus": "0",
            "windows": {"upn": "ana@bank.com"}},
    "modifySSHDConfig": True, "networkInterfaces": [{"address": "10.4.0.7", "family": "IPv4", "internal": False}],
    "os": "Ubuntu", "osFamily": "linux",
    "osVersionDetail": {"osName": "Ubuntu", "distributionName": "Ubuntu", "releaseName": "Noble Numbat",
                        "version": "24.04.1 LTS", "major": "24", "minor": "04"},
    "policyStats": {"failed": 2, "pending": 1, "success": 9, "total": 12, "unsupportedOs": 0, "duplicate": 0},
    "provisionMetadata": {"provisioner": {"type": "administrator", "provisionerId": "p1"}},
    "remoteIP": "203.0.113.9", "secureLogin": {"supported": False, "enabled": False}, "serialNumber": "CZJ1234",
    "serviceAccountState": {"hasSecureToken": False}, "systemInsights": {"state": "enabled"}, "systemTimezone": 300,
    "tags": ["web", "pci"], "templateName": "linux-server", "version": "24.04",
    "userMetrics": [{"userName": "ana", "admin": True}], "usernameHashes": ["x"],
}

# host_find all=True entry (every LDAP attribute a list, virtual flags plain), then host_show's enrolment
IPA_HOST = {
    "dn": "fqdn=db01.ipa.bank.local,cn=computers,cn=accounts,dc=ipa,dc=bank,dc=local",
    "fqdn": ["db01.ipa.bank.local"], "ipauniqueid": ["h-1"], "nsosversion": ["RHEL 9.4"],
    "nshardwareplatform": ["x86_64"], "nshostlocation": ["DC-1 rack 4"], "l": ["Karachi"],
    "macaddress": ["00:15:5D:01:02:03"], "description": ["Core banking DB"], "userclass": ["db", "pci"],
    "managedby_host": ["db01.ipa.bank.local"], "krbprincipalname": ["host/db01.ipa.bank.local@IPA.BANK.LOCAL"],
    "krbcanonicalname": ["host/db01.ipa.bank.local@IPA.BANK.LOCAL"], "ipaclientversion": ["4.12.2"],
    "sshpubkeyfp": ["SHA256:abc (ssh-ed25519)"], "krbprincipalauthind": ["otp", "pkinit"], "ipaassignedidview": ["dmz"],
    "ipakrbokasdelegate": True, "ipakrboktoauthasdelegate": False, "ipakrbrequirespreauth": False,
    "subject": "CN=db01.ipa.bank.local,O=IPA.BANK.LOCAL", "issuer": "CN=Certificate Authority,O=IPA.BANK.LOCAL",
    "serial_number": "17", "serial_number_hex": "0x11", "valid_not_before": "20250101000000Z",
    "valid_not_after": "20251231000000Z", "sha256_fingerprint": "ab:cd:ef",
    "memberof_hostgroup": ["db-servers"], "memberofindirect_hostgroup": ["all-servers"], "memberof_netgroup": ["ng1"],
    "memberof_hbacrule": ["allow_dba"], "memberof_sudorule": ["dba_sudo"], "memberof_role": ["enrollment admin"],
    "krblastpwdchange": ["20250101000000Z"], "objectclass": ["ipahost", "top"],
}


def _ipa_device():
    a = FreeIpaDirectoryAdapter(console_url="https://ipa.bank.com", credentials={"username": "s", "password": "p"})

    def rpc(method, args, options):
        if method == "host_find":
            return {"result": [IPA_HOST], "count": 1, "truncated": False}
        return {"results": [{"result": {"fqdn": c["params"][0], "has_keytab": False, "has_password": True}}
                            for c in args]}
    a._rpc = rpc
    return a.fetch_devices()[0]


# GET /api/v2/systeminsights/<table> rows (components.schemas.system-insights-*, JumpCloud API v2): a Windows PC
# (sys-w) and a Mac (sys-m), so the Windows-only and macOS-only tables both have a row
def _si(**tables):
    return {t: {sid: [{"system_id": sid, "collection_time": "2026-12-12T10:00:00Z", **r} for r in rows]
                for sid, rows in by.items()} for t, by in tables.items()}


JC_TABLES = _si(
    system_info={"sys-w": [{"hardware_vendor": "HP", "hardware_model": "ProDesk 600", "hardware_version": "G6",
                            "hardware_serial": "CZC7", "cpu_brand": "Intel(R) Core(TM) i7", "cpu_physical_cores": 8,
                            "cpu_logical_cores": 16, "physical_memory": "17179869184", "uuid": "4C4C4544",
                            "computer_name": "FIN-PC-07", "hostname": "FIN-PC-07"}]},
    os_version={"sys-w": [{"name": "Microsoft Windows 11 Pro", "version": "10.0.22631", "build": "22631",
                           "platform": "windows", "codename": "", "install_date": "1700000000"}],
                "sys-m": [{"name": "macOS", "version": "14.6.1", "build": "23G93", "platform": "darwin",
                           "codename": "Sonoma"}]},
    uptime={"sys-w": [{"days": 3, "hours": 2, "minutes": 1, "seconds": 0, "total_seconds": 266460}]},
    secureboot={"sys-w": [{"secure_boot": 1, "setup_mode": 0}]},
    tpm_info={"sys-w": [{"activated": 1, "enabled": 1, "owned": 1, "manufacturer_name": "IFX", "spec_version": "2.0"}]},
    windows_security_center={"sys-w": [{"firewall": "Good", "antivirus": "Good", "autoupdate": "Poor",
                                        "antispyware": "Good", "internet_settings": "Good",
                                        "user_account_control": "Good", "windows_security_center_service": "Good"}]},
    windows_security_products={"sys-w": [{"type": "Antivirus", "name": "Windows Defender", "state": "On",
                                          "signatures_up_to_date": 1, "remediation_path": ""}]},
    chassis_info={"sys-w": [{"chassis_types": "Desktop", "lock": "False", "security_breach": "None",
                             "manufacturer": "HP", "serial": "CZC7"}]},
    bitlocker_info={"sys-w": [{"drive_letter": "C:", "protection_status": 1, "conversion_status": 1,
                               "percentage_encrypted": 100, "encryption_method": "XTS_AES_128"}]},
    patches={"sys-w": [{"hotfix_id": "KB5048685", "description": "Security Update", "installed_on": "11/12/2024",
                        "installed_by": "NT AUTHORITY\\SYSTEM", "csname": "FIN-PC-07"}]},
    alf={"sys-m": [{"global_state": 1, "stealth_enabled": 0, "logging_enabled": 1, "firewall_unload": 0}]},
    sip_config={"sys-m": [{"config_flag": "sip", "enabled": 1, "enabled_nvram": 1}]},
    disk_encryption={"sys-m": [{"name": "/dev/disk1s1", "encrypted": 1, "type": "APFS", "encryption_status": "encrypted",
                                "uid": "501", "user_uuid": "x"}]},
    services={"sys-w": [{"name": "WinDefend", "display_name": "Microsoft Defender Antivirus Service", "status": "RUNNING",
                         "start_type": "AUTO_START", "user_account": "LocalSystem", "pid": 3100}]},
    scheduled_tasks={"sys-w": [{"name": "GoogleUpdateTaskMachineCore", "enabled": 1, "state": "ready", "hidden": 0}]},
    startup_items={"sys-w": [{"name": "SecurityHealth", "path": "C:\\Windows\\System32\\SecurityHealthSystray.exe",
                              "source": "HKEY_LOCAL_MACHINE", "status": "enabled", "type": "Startup Item"}]},
    usb_devices={"sys-w": [{"vendor": "Logitech", "model": "USB Receiver", "removable": 0, "class": "3"}]},
    logical_drives={"sys-w": [{"device_id": "C:", "file_system": "NTFS", "free_space": "50000000000",
                               "size": "250000000000", "boot_partition": 1, "type": "Local Disk"}]},
    certificates={"sys-w": [{"common_name": "Old Root CA", "not_valid_after": "1500000000", "self_signed": 1, "ca": 1,
                             "store_location": "LocalMachine", "store": "Root"}]},
    python_packages={"sys-w": [{"name": "pip", "version": "24.0", "directory": "C:\\Python312\\Lib\\site-packages"}]},
    appcompat_shims={"sys-w": [{"executable": "setup.exe", "description": "compat", "type": "sdb"}]},
    shared_resources={"sys-w": [{"name": "ADMIN$", "type": "2147483648", "path": "C:\\Windows"}]},
    etc_hosts={"sys-w": [{"address": "127.0.0.1", "hostnames": "localhost"}]},
    azure_instance_metadata={"sys-w": [{"vm_id": "1a2b", "vm_size": "Standard_D2s_v5", "location": "westeurope"}]},
    kernel_info={"sys-w": [{"version": "10.0.22631.4602", "path": "C:\\Windows\\System32\\ntoskrnl.exe"}]},
    connectivity={"sys-w": [{"ipv4_internet": 1, "disconnected": 0}]},
    launchd={"sys-m": [{"label": "com.apple.backupd", "program": "/System/Library/backupd", "run_at_load": "1"}]},
    mounts={"sys-m": [{"device": "/dev/disk1s1", "path": "/", "type": "apfs"}]},
    crashes={"sys-m": [{"identifier": "com.apple.Safari", "type": "application", "datetime": "2026-12-01",
                        "path": "/Applications/Safari.app"}]},
    chrome_extensions={"sys-m": [{"name": "Google Docs Offline", "identifier": "ghbm", "version": "1.81"}]},
    shared_folders={"sys-m": [{"name": "Public", "path": "/Users/Shared/Public"}]},
    alf_exceptions={"sys-m": [{"path": "/Applications/Zoom.app", "state": 1}]},
    managed_policies={"sys-m": [{"domain": "com.apple.screensaver", "name": "askForPassword", "value": "1"}]},
    sharing_preferences={"sys-m": [{"remote_login": 1, "screen_sharing": 0, "file_sharing": 0, "remote_management": 0,
                                    "internet_sharing": 0}]},
    wifi_status={"sys-m": [{"security_type": "WPA2 Personal", "interface": "en0", "channel": 36}]},
    battery={"sys-m": [{"health": "Good", "condition": "Normal", "cycle_count": 212}]},
)
def _jc_devices():
    return [jumpcloud._system_to_device({**JC_SYSTEM, "_id": sid}, JC_TABLES) for sid in ("sys-w", "sys-m")]


CASES = {
    "okta": lambda: okta._device(OKTA_DEVICE),
    "okta_directory": lambda: okta._device(OKTA_DEVICE),
    "jumpcloud": _jc_devices,
    "jumpcloud_directory": _jc_devices,
    "freeipa_directory": _ipa_device,
}


@pytest.mark.parametrize("provider", sorted(CASES))
def test_whole_record_reaches_the_asset(provider):
    devices = CASES[provider]()
    fields = PROVIDER_REGISTRY[provider].asset_fields
    data, leaks = {}, []
    for d in devices if isinstance(devices, list) else [devices]:
        data.update(pick_fields(fields, d.raw))
        leaks += [k for k in flatten_record(d.raw) if any(w in k.lower() for w in PERSONAL)]
    assert sorted(f.key for f in fields if f.key not in data) == []          # every template path matches the shape
    assert leaks == []


def _score(provider, key, value):
    return score_value(next(f for f in PROVIDER_REGISTRY[provider].asset_fields if f.key == key), value)


def test_identity_risk_rules():
    assert _score("okta", "managed", "NOT_MANAGED") == 1.0 and _score("okta", "managed", "MANAGED") == 0.0
    assert okta._device(OKTA_DEVICE).raw["managementStatus"] == "NOT_MANAGED"   # lifted off the embedded users
    assert _score("jumpcloud", "last_contact", (NOW - timedelta(days=45)).isoformat()) == 1.0
    assert _score("jumpcloud", "last_contact", (NOW - timedelta(days=2)).isoformat()) == 0.0
    assert _score("jumpcloud", "ssh_root_login", True) == 1.0 and _score("jumpcloud", "policy_failed", 5) == 1.0
    assert _score("freeipa_directory", "unconstrained_delegation", True) == 1.0
    assert _score("freeipa_directory", "preauth_required", False) == 1.0
    assert _score("freeipa_directory", "enrolled", False) == 1.0 and _score("freeipa_directory", "otp_pending", True) == 1.0
    d = _ipa_device()
    assert (d.raw["has_keytab"], d.raw["has_password"]) == (False, True)     # read from host_show, not host_find


def test_freeipa_failed_enrolment_batch_keeps_the_hosts():
    a = FreeIpaDirectoryAdapter(console_url="https://ipa.bank.com", credentials={"username": "s", "password": "p"})

    def rpc(method, args, options):
        if method == "host_find":
            return {"result": [IPA_HOST], "count": 1}
        raise RuntimeError("FreeIPA batch failed")
    a._rpc = rpc
    d = a.fetch_devices()[0]
    assert d.host_name == "db01.ipa.bank.local" and "has_keytab" not in d.raw   # unmeasured, never "safe"


# ─── Ticketing: the per-asset summary record ──────────────────────────────────────

ADAPTER = SimpleNamespace(priority_defaults={"critical": "1", "high": "2", "medium": "3", "low": "4"},
                          asset_ticket_kinds=frozenset({"incident", "change"}))


def _t(n, prio, kind="incident", **kw):
    return AssetTicket(ticket_id=n, kind=kind, priority=prio, opened_at=datetime(2026, 11, 1, 8), **kw)


def test_ticket_summary_fills_every_ticketing_field():
    past, future = datetime.utcnow() - timedelta(days=1), datetime.utcnow() + timedelta(days=1)
    rows = [_t("INC1", "1", overdue=True), _t("INC2", "2", due_at=past), _t("INC3", "2", overdue=False, due_at=past),
            _t("INC4", "3", due_at=future), _t("CHG1", "4", kind="change")]
    s = sync_runner._ticket_summary(ADAPTER, rows, {})
    assert (s["open_incidents"], s["open_critical"], s["open_high"], s["overdue_tickets"], s["open_changes"]) == (4, 1, 2, 2, 1)
    assert [t.get("overdue") for t in s["tickets"]][:4] == [True, True, None, None]   # the tool's own flag wins
    fields = PROVIDER_REGISTRY["servicenow"].asset_fields
    assert sorted(f.key for f in fields if f.key not in pick_fields(fields, s)) == []


def test_ticket_summary_without_sla_data_leaves_it_unmeasured():
    s = sync_runner._ticket_summary(ADAPTER, [_t("INC1", "3")], {})
    assert "overdue_tickets" not in s and (s["open_critical"], s["open_high"]) == (0, 0)
    assert PROVIDER_REGISTRY["servicenow"].asset_fields == []   # ticketing keeps no asset fields (owner rule 22 Dec)


def test_ticket_fields_keep_the_record_minus_people_and_free_text():
    raw = {"number": "INC1", "u_impact": "Payments", "sla_due": "2026-12-01", "caller_id": "Ann Lee",
           "description": "Ann's laptop", "work_notes": "x", "customfield_10010": {"ongoingCycle": {"breached": True}},
           "Approvers (customfield_10003)": [{"accountId": "a1", "displayName": "Bob"}],
           "request": "free text", "details": "<p>html</p>", "assigned_to": "Bob", "short_description": "Disk"}
    f = sync_runner._ticket_fields(raw)
    assert f == {"number": "INC1", "u_impact": "Payments", "sla_due": "2026-12-01",
                 "customfield_10010.ongoingCycle.breached": True}
