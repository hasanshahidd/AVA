"""More vendor drivers: selection from sysObjectID / sysDescr for every vendor, data-only driver table invariants,
UPS on-battery alarms, printer toner / paper alarms and the new vendors' config compliance rules."""
from datetime import datetime

import pytest

from grc.modules.netcfg import rules
from grc.modules.netmon import alarms, devstate as ds, drivers
from tests.pg_scratch import scratch_session

E = drivers.ENT
CASES = [   # (sysObjectID, sysDescr, inventory vendor / os) -> driver key
    (E + "9.1.2133", "Cisco Adaptive Security Appliance Version 9.16(4)", None, "cisco_asa"),
    (E + "9.1.2638", "Cisco Firepower Threat Defense, Version 7.2.5", None, "cisco_asa"),
    (E + "14179.1.1.4.3", "Cisco Controller", None, "cisco_wlc"),
    (E + "9.6.1.95.10.1", "SG350-28 28-Port Gigabit Managed Switch", None, "cisco_sb"),
    (E + "9.1.1208", "Cisco IOS Software, C2960X Software", None, "cisco_ios"),
    (E + "9.12.3.1.3.1812", "Cisco NX-OS(tm) n9000", None, "cisco_nxos"),
    (E + "29671.2.105", "Meraki MS225-48LP Cloud Managed Switch", None, "meraki"),
    (E + "2636.1.1.1.2.105", "Juniper Networks, Inc. srx345 internet router, kernel JUNOS 21.4", None, "juniper_srx"),
    (E + "2636.1.1.1.2.132", "Juniper Networks, Inc. ex4300-48t Ethernet Switch, kernel JUNOS 20.4", None, "juniper"),
    (E + "30065.1.3011.7280", "Arista Networks EOS version 4.28.3M running on an Arista DCS-7280SR", None, "arista"),
    (E + "674.11000.5000.100.2.1.12", "Dell EMC Networking OS10 Enterprise", None, "dell_os10"),
    (E + "1991.1.3.62.2.3", "Ruckus Wireless, Inc. ICX7150-48P Switch, IronWare Version 08.0.95", None, "ruckus_icx"),
    (E + "25053.3.1.11.1", "SmartZone 100 controller", None, "ruckus_sz"),
    (E + "4526.100.4.47", "GS752TPv2 ProSAFE 52-Port", None, "netgear"),
    (E + "11863.5.42", "JetStream 24-Port Gigabit L2+ Managed Switch with 4 SFP Slots", None, "tplink"),
    (E + "171.10.153.1.1", "DGS-1510-28X Gigabit Ethernet SmartPro Switch", None, "dlink"),
    (E + "890.1.15", "Zyxel XGS2220-30", None, "zyxel"),
    (E + "8741.1", "SonicWALL TZ 370 (SonicOS 7.0.1)", None, "sonicwall"),
    (E + "2620.1.6.123.1.66", "Linux gw-01 3.10.0-957.21.3cpx86_64", "Check Point", "checkpoint"),
    (E + "3097.1.5.10", "WatchGuard Fireware v12.9", None, "watchguard"),
    (E + "2604.5", "Sophos Firewall SFOS 19.5", None, "sophos"),
    (E + "20632.2", "Barracuda CloudGen Firewall", None, "barracuda"),
    (E + "3375.2.1.3.4.43", "Linux 3.10.0 : BIG-IP software release 16.1.3", None, "f5"),
    (E + "5951.1", "NetScaler NS13.1: Build 49.13.nc", None, "citrix_adc"),
    (E + "207.1.4.180", "Allied Telesis router/switch, AW+ v5.5.2", None, "allied"),
    (E + "6486.801.1.1.2.1.10.1.1", "Alcatel-Lucent Enterprise OS6860E-24 8.9.94.R01", None, "alcatel"),
    (E + "40310", "Cumulus Linux 5.4.0", None, "cumulus"),
    (E + "8072.3.2.10", "VyOS 1.4-rolling-202301", None, "vyos"),
    (E + "12325.1.1.2.1.1", "pfSense fw.example 2.7.0-RELEASE FreeBSD 14.0", None, "pfsense"),
    (E + "8072.3.2.8", "OPNsense 23.7 FreeBSD 13.2", None, "pfsense"),
    (E + "6574.1", "Linux DiskStation 4.4.302+", "Synology", "synology"),
    (E + "24681.1", "Linux TS-453D 5.10.60-qnap", None, "qnap"),
    (E + "318.1.3.27", "APC Web/SNMP Management Card (MB:v4.1.0 PF:v6.9.6 AOS) Smart-UPS 1500", None, "apc_ups"),
    (E + "534.1", "Eaton 9PX UPS", None, "ups"),
    (E + "11.2.3.9.1", "HP ETHERNET MULTI-ENVIRONMENT,ROM none,JETDIRECT,JD153,LaserJet M507", None, "printer"),
    (E + "1602.4.7", "Canon iR-ADV C5535 /P", None, "printer"),
    (E + "11.2.3.7.11.181", "HPE OfficeConnect Switch 1820 48G", None, "hpe_aruba"),
]


@pytest.mark.parametrize("oid,descr,vendor,key", CASES)
def test_driver_selection(oid, descr, vendor, key):
    assert drivers.pick(oid, descr, vendor).key == key


def test_driver_table():
    keys = [d.key for d in drivers.DRIVERS]
    assert len(keys) == len(set(keys)) and len(keys) >= 30
    for d in drivers.DRIVERS:
        assert d.backup is None or not any(w in d.backup.lower() for w in ("delete", "set ", "write", "copy", "reload", "erase", "conf t"))
        for c in drivers.columns(d):
            assert c.replace(".", "").isdigit()
    assert drivers.pick(None, None, "Fortinet").key == "fortinet"                 # old vendors still match
    assert drivers.pick(None, "Linux server 6.1").key == "generic"
    by_ent = drivers.columns_by_enterprise()
    assert drivers.UPS_APC["output"] in by_ent["318"] and drivers.PRT_SUPPLY_LEVEL in by_ent["1602"]


class Fake:
    def __init__(self, tables):
        self.t = tables

    def get(self, oid):
        return self.t.get(oid)

    def walk(self, base):
        return self.t.get(base, {})


def _setup(db, name):
    from grc.models import IntegrationConnection, ITAsset, Tenant
    db.add(Tenant(id=1, name="t1", slug="t1"))
    db.flush()
    a = ITAsset(tenant_id=1, name=name, asset_type="infrastructure", status="active", ip_address="10.0.0.40")
    db.add(a)
    c = IntegrationConnection(tenant_id=1, connection_name=name, integration_type="snmp_v2c", category="network",
                              console_url="10.0.0.40", is_active=True)
    db.add(c)
    db.commit()
    return a, c


def test_ups_on_battery_alarm(monkeypatch):
    from grc.models import NetAlarm
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    U = drivers.UPS_APC
    base = {ds.SYS_OID: E + "318.1.3.27", ds.SYS_DESCR: "APC Smart-UPS 1500"}
    with scratch_session(full_schema=True) as db:
        a, c = _setup(db, "ups-01")
        cfg = alarms.settings(db, 1)
        t0 = datetime(2026, 12, 2, 10)
        on_battery = Fake({**base, U["output"]: {"0": 3}, U["battery"]: {"0": 2}, U["charge"]: {"0": 87}, U["runtime"]: {"0": 180000}})
        r = ds.update(db, c, a, on_battery, cfg, {}, "ups-01", t0)
        assert r["driver"] == "apc_ups"
        al = db.query(NetAlarm).filter(NetAlarm.kind == "ups").one()
        assert al.severity == "major" and al.state == "open" and "on battery" in al.title and "87%" in al.title and "30 min" in al.title
        low = Fake({**base, U["output"]: {"0": 3}, U["battery"]: {"0": 3}, U["charge"]: {"0": 9}})
        ds.update(db, c, a, low, cfg, {}, "ups-01", t0)
        assert db.query(NetAlarm).filter(NetAlarm.kind == "ups").one().severity == "critical"
        ds.update(db, c, a, Fake({**base, U["output"]: {"0": 2}, U["battery"]: {"0": 2}}), cfg, {}, "ups-01", t0)
        assert db.query(NetAlarm).filter(NetAlarm.kind == "ups").one().state == "resolved"
        # standard UPS-MIB (Eaton): output source 5 = battery
        S = drivers.UPS_STD
        eaton = Fake({ds.SYS_OID: E + "534.1", ds.SYS_DESCR: "Eaton 9PX", S["output"]: {"0": 5}, S["battery"]: {"0": 2},
                      S["charge"]: {"0": 60}, S["minutes"]: {"0": 12}})
        assert ds.read_ups(eaton) == {"on_battery": True, "low": False, "charge": 60, "minutes": 12}


def test_printer_toner_and_paper_alarms(monkeypatch):
    from grc.models import NetAlarm
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    P = drivers
    with scratch_session(full_schema=True) as db:
        a, c = _setup(db, "printer-2f")
        cfg = alarms.settings(db, 1)
        t0 = datetime(2026, 12, 2, 10)
        base = {ds.SYS_OID: E + "11.2.3.9.1", ds.SYS_DESCR: "HP LaserJet M507"}
        dev = Fake({**base, P.PRT_SUPPLY_DESCR: {"1.1": "Black Cartridge HP 89A", "1.2": "Fuser kit"},
                    P.PRT_SUPPLY_MAX: {"1.1": 100, "1.2": 100}, P.PRT_SUPPLY_LEVEL: {"1.1": 7, "1.2": -3},
                    P.PRT_INPUT_DESCR: {"1.2": "Tray 2"}, P.PRT_INPUT_LEVEL: {"1.2": 0}})
        assert ds.update(db, c, a, dev, cfg, {}, "printer-2f", t0)["driver"] == "printer"
        rows = {x.title: x for x in db.query(NetAlarm).filter(NetAlarm.kind == "supplies").all()}
        assert set(rows) == {"Toner low on printer-2f: Black Cartridge HP 89A at 7%", "Paper empty on printer-2f: Tray 2"}
        assert all(x.severity == "info" for x in rows.values())
        refilled = Fake({**base, P.PRT_SUPPLY_DESCR: {"1.1": "Black Cartridge HP 89A"}, P.PRT_SUPPLY_MAX: {"1.1": 100},
                         P.PRT_SUPPLY_LEVEL: {"1.1": 100}, P.PRT_INPUT_DESCR: {"1.2": "Tray 2"}, P.PRT_INPUT_LEVEL: {"1.2": -3}})
        ds.update(db, c, a, refilled, cfg, {}, "printer-2f", t0)
        assert {x.state for x in db.query(NetAlarm).filter(NetAlarm.kind == "supplies").all()} == {"resolved"}


def test_new_vendor_compliance_rules():
    eos = "ntp server 10.0.0.1\nlogging host 10.0.0.5\nmanagement telnet\n   no shutdown\n"
    res = {r["rule"]: r["status"] for r in rules.evaluate(eos, "arista")}
    assert res == {"snmp_default_community": "pass", "ntp": "pass", "logging_host": "pass", "ar_no_telnet": "fail"}
    icx = "logging host 10.0.0.5\nsnmp-server community <masked:well-known> ro\n"
    res = {r["rule"]: r["status"] for r in rules.evaluate(icx, "ruckus_icx")}
    assert res["icx_no_telnet"] == "fail" and res["snmp_default_community"] == "fail" and res["ntp"] == "fail"
    for drv in ("cisco_asa", "arista", "dell_os10", "ruckus_icx", "allied", "netgear", "tplink", "dlink", "zyxel",
                "sonicwall", "checkpoint", "f5", "citrix_adc", "alcatel", "vyos", "juniper_srx", "cisco_sb", "cisco_wlc"):
        keys = {r.key for r in rules.for_driver(drv)}
        assert "snmp_default_community" in keys and len(keys) >= 3, drv
    asa = "telnet 0.0.0.0 0.0.0.0 inside\nssh version 2\nlogging host inside 10.0.0.5\nntp server 10.0.0.1\n"
    r = {x["rule"]: x["status"] for x in rules.evaluate(asa, "cisco_asa")}
    assert r["asa_no_telnet"] == "fail" and r["asa_ssh_v2"] == "pass" and r["asa_logging"] == "pass" and r["ntp"] == "pass"
    vy = "set service ssh port '22'\nset system ntp server 10.0.0.1\n"
    r = {x["rule"]: x["status"] for x in rules.evaluate(vy, "vyos")}
    assert r["ub_no_telnet"] == "pass" and r["ub_syslog"] == "fail"
