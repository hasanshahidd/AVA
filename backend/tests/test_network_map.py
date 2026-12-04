"""Inventory network map: device kinds, subnets, link evidence, tenant isolation and edge cases."""
from grc.modules.network_map import service
from tests.pg_scratch import scratch_session


def test_classify_and_subnets():
    c = service.classify
    assert c("fw-01", "network_device", "network", None, None, None) == "firewall"      # name refines generic gear
    assert c("core-sw-01", "network_device", None, None, None, "Cisco") == "switch"
    assert c("HP LaserJet 400", None, None, None, None, None) == "printer"
    assert c("srv-db-01", None, "server", "linux", "Ubuntu 22.04", None) == "server"
    assert c("FIN-PC-12", None, None, "windows", "Microsoft Windows 11 Pro", None) == "workstation"
    assert c("DC01", None, None, "windows", "Windows Server 2022", None) == "server"
    assert c("mystery", None, None, None, None, None) == "device"
    ip = service._ip
    assert service.subnet_of(ip("10.1.2.3")) == "10.1.2.0/24"
    assert service.subnet_of(ip("8.8.8.8")) is None                  # public: no segment
    assert service.subnet_of(ip("127.0.0.1")) is None and service.subnet_of(ip("169.254.1.1")) is None
    assert service.subnet_of(ip("fd00::5")) == "fd00::/64" and service.subnet_of(ip("2001:db8::1")) is None
    assert service.subnet_of(ip("203.0.113.9")) is None and service.is_outside(ip("100.64.0.1"))
    assert ip("garbage") is None and ip("10.0.0.5/24") is not None


def _asset(db, n, **kw):
    from grc.models import ITAsset
    a = ITAsset(tenant_id=kw.pop("tenant_id", 1), name=n, asset_type=kw.pop("asset_type", "infrastructure"), status=kw.pop("status", "active"), **kw)
    db.add(a)
    db.flush()
    return a


def test_build_gateways_evidence_and_edge_cases():
    from grc.models import AssetRelationship, DbHealthRun, IntegrationConnection, Tenant
    with scratch_session(full_schema=True) as db:
        db.add_all([Tenant(id=1, name="t1", slug="t1"), Tenant(id=2, name="t2", slug="t2")])
        db.flush()
        fw = _asset(db, "fw-01", ip_address="10.0.1.1", known_ips=["10.0.2.1", "203.0.113.9"])   # gateway of two subnets
        core = _asset(db, "core-sw-01", ip_address="10.0.1.2", platform_kind="network")
        srv = _asset(db, "srv-app-01", ip_address="10.0.1.20", os_family="linux")
        db_ = _asset(db, "srv-db-01", ip_address="10.0.1.21", os_family="linux")
        pc = _asset(db, "pc-07", ip_address="10.0.2.50", os_family="windows", os_version="Windows 11 Pro")
        lone = _asset(db, "pc-ghost", ip_address="10.0.3.9", os_family="windows", os_version="Windows 11 Pro")   # no gateway known
        noip = _asset(db, "spare-laptop", os_family="windows", os_version="Windows 11 Pro")
        _asset(db, "old-srv", ip_address="10.0.1.30", lifecycle_state="decommissioned")          # retired: hidden
        _asset(db, "CRM app", ip_address="10.0.1.40", asset_type="application")                   # logical: hidden
        _asset(db, "pentest-target", ip_address="10.0.1.41", status="adhoc")                        # ad-hoc pentest target: hidden
        _asset(db, "other-tenant", ip_address="10.0.1.99", tenant_id=2)                           # isolation
        db.add(AssetRelationship(tenant_id=1, source_asset_id=srv.id, target_asset_id=db_.id, relationship_type="connects_to"))
        snmp = IntegrationConnection(tenant_id=1, connection_name="core", integration_type="snmp_v2c", category="network",
                                     console_url="10.0.1.2", is_active=True)
        db.add(snmp)
        db.flush()
        db.add(DbHealthRun(tenant_id=1, connection_id=snmp.id, asset_id=core.id, engine="snmp_v2c", status="warn", summary={}, results=[
            {"key": "availability", "label": "Device reachable", "unit": "hours up", "status": "ok", "value": 99, "detail": {"device": "core-sw-01"}},
            {"key": "interfaces_down", "label": "Enabled interfaces that are down", "unit": "interfaces", "status": "warn", "value": 1,
             "detail": {"interfaces": [{"name": "Gi0/20"}]}},
            {"key": "neighbors", "status": "ok", "detail": {"neighbors": [
                {"device": "fw-01", "local_port": "Gi0/1", "remote_port": "port2", "via": "LLDP"},
                {"device": "srv-app-01", "local_port": "Gi0/20", "remote_port": "eth0", "via": "LLDP"}]}}]))
        db.commit()

        m = service.build(db, [1])
        nodes = {n["id"]: n for n in m["nodes"]}
        edges = {frozenset((e["source"], e["target"])): e for e in m["edges"]}
        a = lambda x: f"a{x.id}"   # noqa: E731
        assert "other-tenant" not in {n.get("name") for n in m["nodes"]}
        assert not any(n.get("name") in ("old-srv", "CRM app", "pentest-target") for n in m["nodes"]) and m["stats"]["excluded"] == 3
        assert nodes[a(fw)]["kind"] == "firewall" and nodes[a(core)]["kind"] == "switch" and nodes[a(pc)]["kind"] == "workstation"
        # measured beats inferred, ports and link-down carried
        e = edges[frozenset((a(core), a(fw)))]
        assert e["kind"] == "measured" and e["ports"] == ["Gi0/1 - port2"]
        e = edges[frozenset((a(core), a(srv)))]
        assert e["kind"] == "measured" and e["status"] == "down"
        assert nodes[a(core)]["status"] == "warn" and "down" in nodes[a(core)]["issue"]
        # declared relationship kept
        assert edges[frozenset((a(srv), a(db_)))]["kind"] == "declared"
        # multi-homed firewall is the gateway of 10.0.2.0/24; pc hangs off it
        assert edges[frozenset((a(pc), a(fw)))]["kind"] == "inferred"
        # subnet with no gateway gets a synthetic anchor, placed behind the only perimeter device
        assert edges[frozenset((a(lone), "s:10.0.3.0/24"))]["method"] == "same subnet"
        assert edges[frozenset(("s:10.0.3.0/24", a(fw)))]["method"] == "only perimeter device"
        # the firewall has a public address -> it is the internet uplink
        assert edges[frozenset((a(fw), "internet"))]["kind"] == "inferred"
        # no address and no link: listed, not drawn
        assert [u["name"] for u in m["unplaced"]] == [noip.name] and a(noip) not in nodes
        assert m["stats"]["down"] == 1 and m["stats"]["links"]["measured"] == 2

        # no perimeter device at all (tenant 2): its subnet still hangs off the Internet, not an island
        t2 = service.build(db, [2])
        e2 = {frozenset((e["source"], e["target"])): e for e in t2["edges"]}
        assert e2[frozenset(("s:10.0.1.0/24", "internet"))]["method"] == "gateway not in inventory"

        empty = service.build(db, [3])
        assert empty["nodes"] == [] and empty["edges"] == [] and empty["stats"]["assets"] == 0


def test_size_cap_keeps_network_gear(monkeypatch):
    from grc.models import Tenant
    monkeypatch.setattr(service, "MAX_NODES", 6)
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        _asset(db, "core-sw", ip_address="10.9.0.1", platform_kind="network")
        for i in range(10):
            _asset(db, f"pc-{i}", ip_address=f"10.9.0.{10 + i}", os_family="windows", os_version="Windows 11")
        db.commit()
        m = service.build(db, [1])
        assert len(m["nodes"]) == 6 and m["stats"]["truncated"] == 6   # + the Internet node the switch subnet routes to
        assert any(n.get("name") == "core-sw" for n in m["nodes"])
        assert all(e["source"] in {n["id"] for n in m["nodes"]} for e in m["edges"])
