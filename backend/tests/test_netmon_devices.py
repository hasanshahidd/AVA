"""Wider device coverage: vendor drivers, CPU / memory, VLANs, STP, routes, wireless, map evidence."""
from datetime import datetime, timedelta

from grc.modules.netmon import alarms, devstate as ds, drivers
from grc.modules.network_map import service as nmap
from tests.pg_scratch import scratch_session

MAC_A, MAC_B = bytes.fromhex("00aa00000001"), bytes.fromhex("00bb00000002")


class Fake:
    """SNMP fake: text columns via walk(), binary ones via walk_raw(), scalars via get()."""

    def __init__(self, cols=None, raw=None, scalars=None):
        self.cols, self.raw, self.scalars = cols or {}, raw or {}, scalars or {}

    def get(self, oid):
        return self.scalars.get(oid)

    def walk(self, base):
        return dict(self.cols.get(base, {}))

    def walk_raw(self, base):
        return dict(self.raw.get(base, {}))


def test_driver_selection():
    p = drivers.pick
    assert p("1.3.6.1.4.1.9.12.3.1.3.1062", "Cisco NX-OS(tm) n9000").key == "cisco_nxos"
    assert p("1.3.6.1.4.1.9.1.2066", "Cisco IOS Software [Cupertino], C9300").key == "cisco_ios"
    assert p("1.3.6.1.4.1.9.1.1").key == "cisco_ios"                         # Cisco OID, no text
    assert p("1.3.6.1.4.1.2636.1.1.1.2.29").key == "juniper"
    assert p("1.3.6.1.4.1.12356.101.1.1").key == "fortinet"
    assert p("1.3.6.1.4.1.25461.2.3.18").key == "paloalto"
    assert p("1.3.6.1.4.1.14988.1").key == "mikrotik"
    assert p("1.3.6.1.4.1.47196.4.1.1.1.200", "Aruba JL659A 6300M, ArubaOS-CX").key == "hpe_aruba"
    assert p("1.3.6.1.4.1.14823.1.1.32", "ArubaOS (MODEL: Aruba7010)").key == "aruba_controller"
    assert p("1.3.6.1.4.1.41112.1.6").key == "ubiquiti" and p("1.3.6.1.4.1.1916.2.1").key == "extreme"
    assert p("1.3.6.1.4.1.2011.2.23.1").key == "huawei"
    assert p("1.3.6.1.4.1.8072.3.2.10", "Linux nas 5.10").key == "generic"
    assert p(None, None, "Hewlett Packard Enterprise", "ArubaOS-CX 10.11").key == "hpe_aruba"   # inventory text only
    assert p(None, None, None, "Cisco IOS XE 17.9").key == "cisco_ios"
    assert p(None, None, "Dell", "Windows Server").key == "generic" and drivers.GENERIC.backup is None


def test_cpu_memory_per_driver():
    E = drivers.ENT
    cisco = Fake({E + "9.9.109.1.1.1.1.8": {"1": 40, "2": 60}, E + "9.9.109.1.1.1.1.12": {"1": 300}, E + "9.9.109.1.1.1.1.13": {"1": 700}})
    assert drivers.cpu_mem(cisco, drivers.BY_KEY["cisco_ios"]) == (50.0, 30.0)
    jn = Fake({E + "2636.3.1.13.1.8": {"1": 0, "2": 85, "3": 5}, E + "2636.3.1.13.1.11": {"1": 10, "2": 62}})
    assert drivers.cpu_mem(jn, drivers.BY_KEY["juniper"]) == (85.0, 62.0)               # busiest routing engine
    mt = Fake({drivers.HR_CPU: {"1": 20, "2": 30}, drivers.HR_STORAGE + ".2": {"65536": drivers.HR_RAM},
               drivers.HR_STORAGE + ".5": {"65536": 1000}, drivers.HR_STORAGE + ".6": {"65536": 250}})
    assert drivers.cpu_mem(mt, drivers.BY_KEY["mikrotik"]) == (25.0, 25.0)               # HOST-RESOURCES fallback
    assert drivers.cpu_mem(Fake(), drivers.GENERIC) == (None, None)


NAMES = {101: "Gi1/0/1", 102: "Gi1/0/2", 103: "Gi1/0/3"}
BP = {ds.BASE_PORT_IF: {"1": 101, "2": 102, "3": 103}}


def test_vlans_qbridge_and_cisco():
    q = Fake({**BP, ds.Q_VLAN_NAME: {"1": "default", "10": "users", "20": "voice"}, ds.Q_PVID: {"1": 10, "2": 1, "3": 20}},
             raw={ds.Q_VLAN_EGRESS: {"0.10": bytes([0b11000000]), "0.20": bytes([0b01000000])}})
    vlans, ports = ds.read_vlans(q, NAMES)
    assert [v["id"] for v in vlans] == [1, 10, 20] and vlans[1]["name"] == "users"
    assert ports == {"Gi1/0/1": [10], "Gi1/0/2": [1, 10, 20], "Gi1/0/3": [20]}
    c = Fake({ds.VTP_NAME: {"1.1": "default", "1.10": "users", "1.30": "", "1.1002": "fddi-default"},
              ds.VM_VLAN: {"101": 10}, ds.TRUNK_STATUS: {"102": 1, "103": 2}},
             raw={ds.TRUNK_VLANS: {"102": bytes([0x40, 0x20])}})                       # bits for VLAN 1 and 10
    vlans, ports = ds.read_vlans(c, NAMES)
    assert [v["id"] for v in vlans] == [1, 10, 30] and vlans[2]["name"] == "VLAN 30"
    assert ports == {"Gi1/0/1": [10], "Gi1/0/2": [1, 10]}
    assert ds.bitmap(bytes([0x80, 0x01])) == [1, 16] and ds.mac(b"\x80\x00" + MAC_A) == "00:aa:00:00:00:01"


def test_stp_routes_and_wireless_parsing():
    s = Fake({**BP, ds.STP_ROOT_PORT: {"0": 2}, ds.STP_PORT_STATE: {"1": 5, "2": 5, "3": 2}},
             raw={ds.BRIDGE_ADDR: {"0": MAC_B}, ds.STP_ROOT: {"0": b"\x80\x00" + MAC_A}, ds.STP_PORT_DBRIDGE: {"2": b"\x80\x00" + MAC_A}})
    stp = ds.read_stp(s, NAMES)
    assert stp == {"bridge": "00:bb:00:00:00:02", "root": "00:aa:00:00:00:01", "is_root": False, "root_port": "Gi1/0/2",
                   "upstream": "00:aa:00:00:00:01", "blocked": ["Gi1/0/3"]}
    assert ds.read_stp(Fake(), NAMES) == {}
    r = Fake({ds.CIDR_ROUTE_IF: {"0.0.0.0.0.0.0.0.0.10.0.0.1": 101, "10.1.0.0.255.255.0.0.0.0.0.0.0": 102}})
    assert ds.read_routes(r, NAMES) == [{"next_hop": "10.0.0.1", "if_name": "Gi1/0/1"}]
    inet = Fake({ds.INET_ROUTE_IF: {"1.4.0.0.0.0.0.2.0.0.1.4.10.0.0.254": 103}})
    assert ds.read_routes(inet, NAMES) == [{"next_hop": "10.0.0.254", "if_name": "Gi1/0/3"}]
    old = Fake({ds.ROUTE_NEXT_HOP: {"0.0.0.0": "192.168.1.1"}, ds.ROUTE_IF: {"0.0.0.0": 101}})
    assert ds.read_routes(old, NAMES)[0]["next_hop"] == "192.168.1.1"
    w = Fake({ds.BSN_AP + ".3": {"0.1.2.3.4.5": "ap-lobby", "0.1.2.3.4.6": "ap-floor2"}, ds.BSN_AP + ".6": {"0.1.2.3.4.5": 1, "0.1.2.3.4.6": 2},
              ds.BSN_AP_USERS: {"0.1.2.3.4.5.0": 7, "0.1.2.3.4.5.1": 3}})
    wl = ds.read_wireless(w)
    assert wl["role"] == "controller" and wl["clients"] == 10 and [a["up"] for a in wl["aps"]] == [True, False]
    assert ds.read_wireless(Fake({ds.UNIFI_VAP_STATIONS: {"1": 4, "2": 2}})) == {"role": "ap", "clients": 6, "aps": []}
    now = datetime(2026, 12, 2, 10)
    kept = ds.merge_aps([{"name": "ap-gone", "up": True, "clients": 3, "last_seen": (now - timedelta(hours=1)).isoformat()},
                         {"name": "ap-old", "up": True, "clients": 0, "last_seen": (now - timedelta(days=2)).isoformat()}], [], now)
    assert [(a["name"], a["up"], a["missing"]) for a in kept] == [("ap-gone", False, True)]


def test_state_edges_pure():
    states = {"a1": {"stp": {"bridge": "m1", "is_root": True}, "routes": []},
              "a2": {"stp": {"bridge": "m2", "upstream": "m1", "root_port": "Gi0/1", "is_root": False},
                     "routes": [{"next_hop": "10.0.0.1", "if_name": "Vl10"}, {"next_hop": "203.0.113.1", "if_name": "Gi0/2"}]}}
    assert nmap.state_edges(states, {"10.0.0.1": "a3"}) == [("a1", "a2", "stp", ["Gi0/1 - ?"]), ("a3", "a2", "route", ["Vl10 - ?"])]


def _asset(db, name, **kw):
    from grc.models import ITAsset
    a = ITAsset(tenant_id=1, name=name, asset_type="infrastructure", status="active", **kw)
    db.add(a)
    db.flush()
    return a


def test_update_alarms_and_map_layers(monkeypatch):
    from grc.models import IntegrationConnection, NetAlarm, NetDeviceState, Tenant
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    E = drivers.ENT
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        core = _asset(db, "core-sw-01", ip_address="10.0.0.2", platform_kind="network")
        acc = _asset(db, "access-sw-02", ip_address="10.0.0.3", platform_kind="network")
        rtr = _asset(db, "edge-rtr-01", ip_address="10.0.0.1")
        ap = _asset(db, "ap-floor2", ip_address="10.0.0.40")
        conn = IntegrationConnection(tenant_id=1, connection_name="access-sw-02", integration_type="snmp_v2c",
                                     category="network", console_url="10.0.0.3", is_active=True)
        db.add(conn)
        db.commit()
        cfg = alarms.settings(db, 1)
        assert cfg["cpu_pct"] == 90.0 and cfg["mem_pct"] == 90.0
        dev = Fake({**BP, E + "9.9.109.1.1.1.1.8": {"1": 97}, ds.STP_ROOT_PORT: {"0": 1}, ds.STP_PORT_STATE: {"3": 2},
                    ds.Q_VLAN_NAME: {"10": "users"}, ds.Q_PVID: {"1": 10, "2": 10},
                    ds.CIDR_ROUTE_IF: {"0.0.0.0.0.0.0.0.0.10.0.0.1": 102},
                    ds.BSN_AP + ".3": {"0.1.2.3.4.6": "AP-Floor2"}, ds.BSN_AP + ".6": {"0.1.2.3.4.6": 2}},
                   raw={ds.BRIDGE_ADDR: {"0": MAC_B}, ds.STP_ROOT: {"0": b"\x80\x00" + MAC_A}, ds.STP_PORT_DBRIDGE: {"1": b"\x80\x00" + MAC_A}},
                   scalars={ds.SYS_OID: "1.3.6.1.4.1.9.1.2066", ds.SYS_DESCR: "Cisco IOS Software, C9300"})
        t0 = datetime(2026, 12, 2, 10)
        r = ds.update(db, conn, acc, dev, cfg, NAMES, "access-sw-02", t0)
        assert r["driver"] == "cisco_ios" and r["cpu"] == 97.0
        assert db.query(NetAlarm).filter(NetAlarm.kind == "cpu").count() == 0        # one busy poll is not a problem
        ds.update(db, conn, acc, dev, cfg, NAMES, "access-sw-02", t0 + timedelta(minutes=5))
        db.commit()
        cpu = db.query(NetAlarm).filter(NetAlarm.kind == "cpu").one()
        assert cpu.state == "open" and cpu.asset_id == acc.id and "97%" in cpu.title
        apd = db.query(NetAlarm).filter(NetAlarm.kind == "ap_down").one()
        assert apd.asset_id == ap.id and "AP-Floor2" in apd.title                        # matched to the AP's own row
        dev.cols[E + "9.9.109.1.1.1.1.8"] = {"1": 20}
        dev.cols[ds.BSN_AP + ".6"] = {"0.1.2.3.4.6": 1}
        ds.update(db, conn, acc, dev, cfg, NAMES, "access-sw-02", t0 + timedelta(minutes=10))
        db.commit()
        assert cpu.state == "resolved" and apd.state == "resolved"

        # core switch is the STP root; the router owns the next hop
        db.add(NetDeviceState(tenant_id=1, connection_id=999, asset_id=core.id, driver="cisco_ios",
                              stp={"bridge": "00:aa:00:00:00:01", "root": "00:aa:00:00:00:01", "is_root": True},
                              vlans=[{"id": 10, "name": "users"}, {"id": 20, "name": "voice"}], port_vlans={"Gi1/0/48": [10, 20]},
                              routes=[], wireless={}))
        db.commit()
        net = nmap.build(db, [1])
        by_pair = {frozenset((e["source"], e["target"])): e for e in net["edges"]}
        stp = by_pair[frozenset((f"a{core.id}", f"a{acc.id}"))]
        assert stp["kind"] == "measured" and stp["method"] == "stp" and stp["ports"] == ["Gi1/0/1 - ?"]
        route = by_pair[frozenset((f"a{rtr.id}", f"a{acc.id}"))]
        assert route["method"] == "route" and route["ports"] == ["Gi1/0/2 - ?"]
        assert net["vlans"] == [{"id": 10, "name": "users", "switches": 2}, {"id": 20, "name": "voice", "switches": 1}]
        nodes = {n["id"]: n for n in net["nodes"]}
        assert nodes[f"a{acc.id}"]["vlans"] == [10] and nodes[f"a{acc.id}"]["vlan_ports"] == {"10": ["Gi1/0/1", "Gi1/0/2"]}
        assert nodes[f"a{acc.id}"]["cpu"] == 20.0 and nodes[f"a{acc.id}"]["stp"]["blocked"] == ["Gi1/0/3"]
        assert nodes[f"a{acc.id}"]["wireless"]["role"] == "controller"
        assert nodes[f"a{ap.id}"]["wireless"] == {"status": "up", "clients": 0, "controller": "access-sw-02"}
