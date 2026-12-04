"""Network config backup: secret masking, volatile-line normalisation + dedupe, diff, change approval, compliance."""
from datetime import datetime, timedelta

from grc.modules.netcfg import rules, service
from grc.modules.netmon import alarms, drivers
from tests.pg_scratch import scratch_session

IOS = """Building configuration...

Current configuration : 2345 bytes
!
! Last configuration change at 10:01:02 UTC Mon Nov 30 2026 by admin
! NVRAM config last updated at 10:01:05 UTC Mon Nov 30 2026 by admin
!
version 17.9
service password-encryption
hostname core-sw-01
!
enable secret 9 $9$abcdefSECRETHASH
username admin privilege 15 secret 9 $9$userHASH
username ops password 7 0822455D0A16
aaa new-model
tacacs server T1
 key 7 104D000A0618
ip ssh version 2
no ip http server
ntp clock-period 17179869
ntp server 10.0.0.5
ntp authentication-key 1 md5 NTPSECRET 7
logging host 10.0.0.50
snmp-server community public RO
snmp-server community Xy9TopSecret RW
snmp-server user mon grp v3 auth sha AUTHPASS1 priv aes 128 PRIVPASS1
crypto isakmp key PSKSECRET address 203.0.113.1
interface GigabitEthernet1/0/1
 description uplink to core
 switchport mode trunk
interface GigabitEthernet1/0/2
 switchport access vlan 10
interface GigabitEthernet1/0/3
 shutdown
banner login ^C Authorised use only ^C
line vty 0 4
 transport input ssh
end
"""
SECRETS = ("SECRETHASH", "userHASH", "0822455D0A16", "104D000A0618", "NTPSECRET", "Xy9TopSecret", "AUTHPASS1",
           "PRIVPASS1", "PSKSECRET")


def test_mask_secrets_every_vendor():
    m = service.mask(IOS)
    assert not any(s in m for s in SECRETS), [s for s in SECRETS if s in m]
    assert "snmp-server community <masked:well-known> RO" in m and "snmp-server community <masked> RW" in m
    assert "service password-encryption" in m and "enable secret 9 <masked>" in m and "hostname core-sw-01" in m
    junos = ('set system root-authentication encrypted-password "$6$rootHASH"\n'
             'set snmp community private authorization read-write\n'
             'set system radius-server 10.0.0.9 secret "$9$radSECRET"\n'
             'set security ike policy p pre-shared-key ascii-text "$9$ikeSECRET"\n')
    j = service.mask(junos)
    assert not any(s in j for s in ("rootHASH", "radSECRET", "ikeSECRET")) and "community <masked:well-known>" in j
    forti = ("config system admin\n    edit \"admin\"\n        set password ENC SH2fortiHASH\n    next\nend\n"
             "config system snmp community\n    edit 1\n        set name \"Corp0ratE\"\n    next\nend\n"
             "config vpn ipsec phase1-interface\n    edit \"vpn\"\n        set psksecret ENC pskHASH\n    next\nend\n"
             "set private-key \"-----BEGIN ENCRYPTED PRIVATE KEY-----\nMIIBKEYDATA\n-----END ENCRYPTED PRIVATE KEY-----\"\n")
    f = service.mask(forti)
    assert not any(s in f for s in ("fortiHASH", "Corp0ratE", "pskHASH", "MIIBKEYDATA"))
    mt = service.mask("/snmp community\nset [ find default=yes ] name=public\n/ppp secret\nadd name=u password=pppPASS\n")
    assert "pppPASS" not in mt and "name=<masked:well-known>" in mt
    hw = service.mask("snmp-agent community read cipher %^%#huaweiSECRET%^%#\nlocal-user admin password irreversible-cipher $1a$hw$\n")
    assert "huaweiSECRET" not in hw and "$1a$hw$" not in hw
    assert service.mask(m) == m                                           # idempotent


def test_normalise_dedupe_and_diff():
    a = service.normalise(service.mask(IOS))
    assert "Last configuration change" not in a and "ntp clock-period" not in a and "Building configuration" not in a
    later = IOS.replace("10:01:02 UTC Mon Nov 30", "08:00:00 UTC Tue Dec 01").replace("17179869", "17179001").replace("\n", "\r\n")
    assert service.digest(service.normalise(service.mask(later))) == service.digest(a)     # only volatile lines moved
    b = service.normalise(service.mask(IOS.replace("logging host 10.0.0.50", "logging host 10.0.0.51")))
    assert service.digest(b) != service.digest(a)
    d = service.diff(a, b)
    assert d["added"] == 1 and d["removed"] == 1 and "+logging host 10.0.0.51" in d["diff"]
    chg = [r for r in d["rows"] if r["t"] != "same"]
    assert chg == [{"t": "chg", "a_no": chg[0]["a_no"], "a": "logging host 10.0.0.50", "b_no": chg[0]["b_no"], "b": "logging host 10.0.0.51"}]
    assert sum(1 for r in service.diff("x\n", "x\ny\n")["rows"] if r["t"] == "add") == 1


def test_compliance_rules_per_vendor():
    res = {r["rule"]: r["status"] for r in rules.evaluate(service.normalise(service.mask(IOS)), "cisco_ios")}
    assert res["snmp_default_community"] == "fail"                       # 'public' seen through the mask marker
    assert res["no_telnet"] == res["ssh_v2"] == res["aaa_new_model"] == res["http_server"] == res["enable_secret"] == "pass"
    assert res["password_encryption"] == res["ntp"] == res["logging_host"] == res["banner"] == "pass"
    assert res["unused_ports_shutdown"] == "fail"                         # Gi1/0/2: no description, not shut
    bad = rules.evaluate("line vty 0 4\n transport input telnet ssh\nip http server\nenable password cisco\n", "cisco_ios")
    st = {r["rule"]: r for r in bad}
    assert st["no_telnet"]["status"] == st["http_server"]["status"] == st["enable_secret"]["status"] == "fail"
    assert rules.score(bad) < 20
    jn = {r["rule"]: r["status"] for r in rules.evaluate("set system services telnet\nset system ntp server 10.0.0.5\n", "juniper")}
    assert jn["jn_no_telnet"] == "fail" and jn["jn_ntp"] == "pass" and "ssh_v2" not in jn
    fg = {r["rule"]: r["status"] for r in rules.evaluate(
        "config system interface\n edit port1\n  set allowaccess ping https ssh\n next\nend\n"
        "config log syslogd setting\n    set status enable\nend\nset strong-crypto enable\n", "fortinet")}
    assert fg["fg_no_telnet"] == fg["fg_no_http"] == fg["fg_syslog"] == fg["fg_strong_crypto"] == "pass" and fg["fg_ntp"] == "fail"
    assert {r.key for r in rules.for_driver("generic")} == {"snmp_default_community"}
    assert all(r.why and r.fix for r in rules.RULES)


def _asset(db, name, **kw):
    from grc.models import ITAsset
    a = ITAsset(tenant_id=1, name=name, asset_type="infrastructure", status="active", **kw)
    db.add(a)
    db.flush()
    return a


def test_backup_versions_change_approval_and_findings(monkeypatch):
    from grc.models import (HDConfigurationItem, HDTicket, NetAlarm, NetConfigDevice, NetConfigVersion, Tenant,
                            Vulnerability)
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        sw = _asset(db, "core-sw-01", ip_address="10.0.0.2", vendor="Cisco", platform_kind="network")
        assert [a.id for a in service.network_assets(db, 1)] == [sw.id]
        assert service.driver_for(db, 1, sw).key == "cisco_ios"
        t0 = datetime(2026, 12, 1, 2, 0)
        cfg = IOS
        r = service.backup_asset(db, 1, sw, None, runner=lambda cmd: cfg, now=t0)
        assert r["ok"] and r["changed"] is False and db.query(NetConfigVersion).count() == 1
        v1 = db.query(NetConfigVersion).one()
        assert v1.change == "baseline" and not any(s in v1.content for s in SECRETS)
        vulns = {v.vuln_id: v for v in db.query(Vulnerability).filter(Vulnerability.source == "netcfg")}
        assert f"NCF-{sw.id}-snmp_default_community" in vulns and vulns[f"NCF-{sw.id}-snmp_default_community"].status == "open"

        # same config (only a timestamp moved): no new version
        r = service.backup_asset(db, 1, sw, None, runner=lambda cmd: cfg.replace("10:01:02", "11:00:00"), now=t0 + timedelta(days=1))
        assert r["changed"] is False and db.query(NetConfigVersion).count() == 1

        # changed without a change ticket -> unapproved + alarm; the community fix resolves the finding
        cfg = IOS.replace("snmp-server community public RO\n", "")
        r = service.backup_asset(db, 1, sw, None, runner=lambda cmd: cfg, now=t0 + timedelta(days=2))
        assert r["changed"] and r["change"] == "unapproved"
        al = db.query(NetAlarm).filter(NetAlarm.kind == "config_change").one()
        assert al.title == "Unapproved config change on core-sw-01" and al.severity == "major" and al.asset_id == sw.id
        assert db.get(Vulnerability, vulns[f"NCF-{sw.id}-snmp_default_community"].id).status == "resolved"

        # approved change on the device's CI covering the window -> approved, no new alarm occurrence
        ci = HDConfigurationItem(tenant_id=1, code="CI-1", name="core-sw-01", ava_asset_id=sw.id)
        db.add(ci)
        db.flush()
        db.add(HDTicket(tenant_id=1, subject="Add NTP server", process="change", ci_id=ci.id, approval_state="approved",
                        planned_start=t0 + timedelta(days=2, hours=12), planned_end=t0 + timedelta(days=2, hours=14)))
        db.commit()
        cfg = cfg.replace("ntp server 10.0.0.5", "ntp server 10.0.0.5\nntp server 10.0.0.6")
        r = service.backup_asset(db, 1, sw, None, runner=lambda cmd: cfg, now=t0 + timedelta(days=3))
        assert r["change"] == "approved" and db.query(NetConfigVersion).filter(NetConfigVersion.ticket.isnot(None)).count() == 1
        assert al.count == 1

        # a draft change only -> pending approval; an unrelated device's ticket does not count
        db.query(HDTicket).update({"approval_state": "pending_approval", "planned_end": t0 + timedelta(days=3, hours=1)})
        db.commit()
        cfg = cfg.replace("logging host 10.0.0.50", "logging host 10.0.0.51")
        r = service.backup_asset(db, 1, sw, None, runner=lambda cmd: cfg, now=t0 + timedelta(days=3, hours=1))
        assert r["change"] == "pending_approval"
        assert service.change_ticket(db, 1, sw.id + 999, t0, t0 + timedelta(days=4)) == ("unapproved", None)

        # device-side failures are recorded, not raised
        r = service.backup_asset(db, 1, sw, None, runner=lambda cmd: "% Invalid input detected at '^' marker.\n" * 3)
        assert not r["ok"] and "rejected" in r["error"]
        assert "no SSH login" in service.backup_asset(db, 1, sw, None)["error"]
        assert db.query(NetConfigDevice).one().last_error


def test_driver_backup_commands():
    assert drivers.pick("1.3.6.1.4.1.2636.1.1.1.2.21").backup == "show configuration | display set"
    assert drivers.pick(None, None, "Fortinet", "FortiOS 7.2").backup == "show full-configuration"
    assert drivers.pick(None, None, None, "RouterOS 7.12", "edge-rtr").key == "mikrotik"
