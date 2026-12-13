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

# GET /api/v1/devices (Device object, Okta Management API)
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


CASES = {
    "okta": lambda: okta._device(OKTA_DEVICE),
    "okta_directory": lambda: okta._device(OKTA_DEVICE),
    "jumpcloud": lambda: jumpcloud._system_to_device(JC_SYSTEM),
    "jumpcloud_directory": lambda: jumpcloud._system_to_device(JC_SYSTEM),
    "freeipa_directory": _ipa_device,
}


@pytest.mark.parametrize("provider", sorted(CASES))
def test_whole_record_reaches_the_asset(provider):
    raw = CASES[provider]().raw
    fields = PROVIDER_REGISTRY[provider].asset_fields
    data = pick_fields(fields, raw)
    assert sorted(f.key for f in fields if f.key not in data) == []          # every template path matches the shape
    leaks = [k for k in flatten_record(raw) if any(w in k.lower() for w in PERSONAL)]
    assert leaks == []


def _score(provider, key, value):
    return score_value(next(f for f in PROVIDER_REGISTRY[provider].asset_fields if f.key == key), value)


def test_identity_risk_rules():
    assert _score("okta", "managed", False) == 1.0 and _score("okta", "managed", True) == 0.0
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
    assert _score("servicenow", "oldest_open_days", 180) == 1.0 and _score("servicenow", "oldest_open_days", 10) == 0.0


def test_ticket_fields_keep_the_record_minus_people_and_free_text():
    raw = {"number": "INC1", "u_impact": "Payments", "sla_due": "2026-12-01", "caller_id": "Ann Lee",
           "description": "Ann's laptop", "work_notes": "x", "customfield_10010": {"ongoingCycle": {"breached": True}},
           "Approvers (customfield_10003)": [{"accountId": "a1", "displayName": "Bob"}],
           "request": "free text", "details": "<p>html</p>", "assigned_to": "Bob", "short_description": "Disk"}
    f = sync_runner._ticket_fields(raw)
    assert f == {"number": "INC1", "u_impact": "Payments", "sla_due": "2026-12-01",
                 "customfield_10010.ongoingCycle.breached": True}
