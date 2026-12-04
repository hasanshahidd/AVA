"""Traffic analysis: NetFlow v5 / v9 / IPFIX / sFlow decoders, top-N aggregation, IP -> asset labels,
new-destination learning, the analysis summary and path trace."""
import socket
import struct
from datetime import datetime, timedelta

from grc.modules.netflow import decode as d
from grc.modules.netflow import path, store
from tests.pg_scratch import scratch_session


def ip4(s):
    return socket.inet_aton(s)


def ip6(s):
    return socket.inet_pton(socket.AF_INET6, s)


# ─── decoders ────────────────────────────────────────────────────────────────

def _v5_rec(src, dst, pkts, octs, sport, dport, proto=6, i_in=1, i_out=2):
    return struct.pack("!4s4s4sHHIIIIHHBBBBHHBBH", ip4(src), ip4(dst), ip4("0.0.0.0"), i_in, i_out, pkts, octs, 0, 0,
                       sport, dport, 0, 0, proto, 0, 0, 0, 0, 0, 0)


def test_netflow_v5_with_sampling():
    recs = _v5_rec("10.0.0.5", "8.8.8.8", 3, 300, 51000, 53, proto=17) + _v5_rec("10.0.0.6", "10.0.0.7", 1, 60, 22, 40000)
    pkt = struct.pack("!HHIIIIBBH", 5, 2, 0, 0, 0, 0, 0, 0, (1 << 14) | 10) + recs
    fmt, flows, skipped = d.decode(pkt, "10.0.0.1", {})
    assert fmt == "v5" and skipped == 0 and len(flows) == 2
    assert flows[0] == {"src": "10.0.0.5", "dst": "8.8.8.8", "proto": 17, "sport": 51000, "dport": 53,
                        "bytes": 3000, "packets": 30, "if_in": 1, "if_out": 2}
    assert store.app_port(17, 51000, 53) == 53 and store.app_port(6, 22, 40000) == 22 and store.app_port(1, 0, 0) == 0


def _set(sid, body):
    pad = b"\x00" * (-len(body) % 4)
    return struct.pack("!HH", sid, 4 + len(body) + len(pad)) + body + pad


V9_FIELDS = [(8, 4), (12, 4), (4, 1), (7, 2), (11, 2), (1, 4), (2, 4), (10, 2), (14, 2)]


def _v9(flowsets, source_id=7):
    return struct.pack("!HHIIII", 9, len(flowsets), 0, 0, 0, source_id) + b"".join(flowsets)


def _v9_data(src, dst, b, p):
    return ip4(src) + ip4(dst) + bytes([6]) + struct.pack("!HHIIHH", 50000, 443, b, p, 3, 4)


def test_netflow_v9_templates():
    tpl = _set(0, struct.pack("!HH", 256, len(V9_FIELDS)) + b"".join(struct.pack("!HH", *f) for f in V9_FIELDS))
    data = _set(256, _v9_data("10.1.1.1", "1.1.1.1", 1500, 3) + _v9_data("10.1.1.2", "1.0.0.1", 500, 1))
    cache = {}
    assert d.decode(_v9([data]), "10.0.0.1", cache) == ("v9", [], 1)       # data before its template: skipped
    fmt, flows, skipped = d.decode(_v9([tpl, data]), "10.0.0.1", cache)
    assert fmt == "v9" and skipped == 0 and len(flows) == 2                  # padding after the 2nd record ignored
    assert flows[0] == {"src": "10.1.1.1", "dst": "1.1.1.1", "proto": 6, "sport": 50000, "dport": 443, "bytes": 1500,
                        "packets": 3, "if_in": 3, "if_out": 4}
    assert len(d.decode(_v9([data]), "10.0.0.1", cache)[1]) == 2              # template cached per exporter + source id
    assert d.decode(_v9([data], source_id=8), "10.0.0.1", cache)[2] == 1
    assert d.decode(_v9([data]), "10.0.0.2", cache)[2] == 1


def test_ipfix_template_enterprise_and_variable_length():
    fields = [(27, 16), (28, 16), (4, 1), (7, 2), (11, 2), (85, 8), (86, 8), (0x8000 | 100, 4), (82, 65535)]
    tbody = struct.pack("!HH", 300, len(fields))
    for fid, ln in fields:
        tbody += struct.pack("!HH", fid, ln) + (struct.pack("!I", 9) if fid & 0x8000 else b"")
    rec = (ip6("2001:db8::5") + ip6("2606:4700::1") + bytes([17]) + struct.pack("!HHQQ", 40000, 443, 10_000, 8)
           + b"\xde\xad\xbe\xef" + bytes([5]) + b"Gi0/1")
    sets = _set(2, tbody) + _set(300, rec)
    msg = struct.pack("!HHIII", 10, 16 + len(sets), 0, 1, 42) + sets
    cache = {}
    fmt, flows, _ = d.decode(msg, "192.0.2.1", cache)
    assert fmt == "ipfix" and len(flows) == 1
    assert flows[0]["src"] == "2001:db8::5" and flows[0]["dst"] == "2606:4700::1" and flows[0]["bytes"] == 10_000
    assert flows[0]["packets"] == 8 and flows[0]["dport"] == 443 and ("192.0.2.1", 42, 300) in cache
    # template withdrawal
    d.decode(struct.pack("!HHIII", 10, 16 + 8, 0, 2, 42) + _set(2, struct.pack("!HH", 300, 0)), "192.0.2.1", cache)
    assert ("192.0.2.1", 42, 300) not in cache


def test_sflow_raw_header_ipv4_vlan_and_ipv6():
    tcp = struct.pack("!HH", 51515, 443) + b"\x00" * 16
    v4 = bytes([0x45, 0, 0, 40, 0, 0, 0, 0, 64, 6, 0, 0]) + ip4("10.2.0.9") + ip4("93.184.216.34") + tcp
    eth = b"\x00" * 12 + b"\x81\x00\x00\x0a" + b"\x08\x00" + v4
    v6 = bytes([0x60, 0, 0, 0, 0, 8, 17, 64]) + ip6("fd00::1") + ip6("fd00::2") + struct.pack("!HHHH", 5353, 53, 8, 0)

    def flow_sample(header, proto, rate):
        hdr = header + b"\x00" * (-len(header) % 4)
        raw = struct.pack("!IIII", proto, 1000, 0, len(header)) + hdr
        body = struct.pack("!8I", 1, 0, rate, 0, 0, 3, 5, 2) + struct.pack("!II", 1, len(raw)) + raw \
            + struct.pack("!II", 1001, 4) + b"\x00" * 4                 # an extended-switch record: ignored
        return struct.pack("!II", 1, len(body)) + body

    counters = struct.pack("!II", 2, 4) + b"\x00" * 4
    samples = [flow_sample(eth, 1, 100), counters, flow_sample(v6, 12, 10)]
    pkt = struct.pack("!II", 5, 1) + ip4("10.2.0.1") + struct.pack("!IIII", 0, 1, 0, len(samples)) + b"".join(samples)
    fmt, flows, _ = d.decode(pkt, "10.2.0.1", {})
    assert fmt == "sflow" and len(flows) == 2
    assert flows[0] == {"src": "10.2.0.9", "dst": "93.184.216.34", "proto": 6, "sport": 51515, "dport": 443,
                        "bytes": 100_000, "packets": 100, "if_in": 3, "if_out": 5}
    assert flows[1]["src"] == "fd00::1" and flows[1]["dport"] == 53 and flows[1]["bytes"] == 10_000


def test_garbage_is_rejected():
    import pytest
    for bad in (b"", b"\x00\x05\x00", b"\x00\x07" + b"\x00" * 30, struct.pack("!HH", 5, 10) + b"\x00" * 20):
        with pytest.raises(ValueError):
            d.decode(bad, "x", {})
    with pytest.raises(ValueError):
        d.decode(b"\x00\x00\x00\x05\x00\x00\x00\x01", "x", {})


# ─── aggregation ─────────────────────────────────────────────────────────────

def test_top_n_and_other_are_bounded(monkeypatch):
    acc = {}
    for i in range(300):
        store.add(acc, {"src": f"10.0.0.{i % 250}", "dst": f"10.9.{i // 250}.1", "proto": 6, "sport": 40000, "dport": 443,
                        "bytes": i + 1, "packets": 1}, 7, "10.0.0.1")
    store.add(acc, {"src": "10.0.0.1", "dst": "10.9.0.1", "proto": 6, "sport": 443, "dport": 41000, "bytes": 1000, "packets": 1}, 7, "10.0.0.1")
    rows = store.top_rows(acc, top_n=10)
    assert len(rows) == 11 and sum(r["bytes"] for r in rows) == sum(range(1, 301)) + 1000
    top = rows[0]
    assert top["src_ip"] == "10.0.0.1" and top["app_port"] == 443 and top["bytes"] == 1002 and top["flows"] == 2   # both directions of one service
    other = [r for r in rows if r["src_ip"] is None]
    assert len(other) == 1 and other[0]["flows"] == 290
    monkeypatch.setattr(store, "MAX_KEYS", 5)
    small = {}
    for i in range(20):
        store.add(small, {"src": f"10.0.0.{i}", "dst": "10.0.1.1", "proto": 17, "sport": 53, "dport": 3000, "bytes": 10, "packets": 1}, 1, None)
    assert len(small) == 6 and sum(v[0] for v in small.values()) == 200
    assert store.bucket_start(datetime(2026, 12, 2, 10, 7, 31)) == datetime(2026, 12, 2, 10, 5)


# ─── storage, labels, learning, summary ──────────────────────────────────────

def _asset(db, name, ip, **kw):
    from grc.models import ITAsset
    a = ITAsset(tenant_id=1, name=name, asset_type="infrastructure", status="active", ip_address=ip, **kw)
    db.add(a)
    db.flush()
    return a


def test_store_labels_learning_and_summary():
    from grc.models import NetEvent, NetFlowSeen, Tenant
    from grc.modules.netflow import analysis
    with scratch_session(full_schema=True) as db:
        db.add_all([Tenant(id=1, name="t1", slug="t1"), Tenant(id=2, name="t2", slug="t2")])
        db.flush()
        fw = _asset(db, "fw-01", "10.0.0.1")
        pc = _asset(db, "pc-01", "10.0.1.5", known_ips=["10.0.2.5"])
        srv = _asset(db, "srv-01", "10.0.1.9")
        names = store.ip_directory(db, [1])
        assert names["10.0.2.5"] == {"id": pc.id, "name": "pc-01"} and names["10.0.0.1"]["name"] == "fw-01"

        t0 = datetime(2026, 12, 1, 10, 0)

        def put(ts, flows, tid=1):
            acc = {}
            for f in flows:
                store.add(acc, {"proto": 6, "sport": 50000, "packets": 1, **f}, fw.id, "10.0.0.1")
            store.write(db, tid, ts, store.top_rows(acc), now=ts)
            db.commit()

        put(t0, [{"src": "10.0.1.5", "dst": "8.8.8.8", "dport": 443, "bytes": 5000},
                 {"src": "8.8.8.8", "dst": "10.0.2.5", "dport": 443, "bytes": 20000, "sport": 443},
                 {"src": "10.0.1.9", "dst": "10.0.1.5", "dport": 445, "bytes": 1000},
                 {"src": "10.0.1.9", "dst": "1.1.1.1", "dport": 53, "bytes": 100}])
        assert db.query(NetFlowSeen).count() == 2 and db.query(NetEvent).count() == 0      # first sight: learning
        put(t0 + timedelta(hours=1), [{"src": "10.0.1.5", "dst": "9.9.9.9", "dport": 443, "bytes": 10}])
        assert db.query(NetEvent).count() == 0                                             # pc-01 still learning
        put(t0 + timedelta(hours=25), [{"src": "10.0.1.5", "dst": "203.0.113.7", "dport": 22, "bytes": 10},
                                       {"src": "10.0.1.5", "dst": "8.8.8.8", "dport": 443, "bytes": 10}])
        ev = db.query(NetEvent).one()
        assert ev.kind == "flow" and ev.asset_id == pc.id and "203.0.113.7" in ev.message and "pc-01" in ev.message
        put(t0, [{"src": "10.0.1.5", "dst": "8.8.4.4", "dport": 443, "bytes": 999999}], tid=2)   # another tenant's flow

        s = analysis.summary(db, [1], hours=48, now=t0 + timedelta(hours=26))
        assert s["totals"]["bytes"] == 26130 and s["totals"]["internal"] == 1000
        assert s["totals"]["outbound"] == 5130 and s["totals"]["inbound"] == 20000
        assert s["by_source"][0]["ip"] == "8.8.8.8" and s["by_source"][0]["internet"]
        assert s["by_destination"][0]["asset"]["name"] == "pc-01"
        assert s["internet_talkers"][0]["asset"]["name"] == "pc-01" and sorted(s["internet_talkers"][0]["ips"]) == ["10.0.1.5", "10.0.2.5"]
        assert s["internet_talkers"][0]["bytes"] == 25030
        assert {a["name"] for a in s["by_application"]} >= {"HTTPS (TCP 443)", "SMB (TCP 445)"}
        assert s["by_device"][0]["name"] == "fw-01" and len(s["series"]) == 3
        only_srv = analysis.summary(db, [1], hours=48, asset_id=srv.id, now=t0 + timedelta(hours=26))
        assert only_srv["totals"]["bytes"] == 1100
        sub = analysis.summary(db, [1], hours=48, subnet="10.0.2.0/24", now=t0 + timedelta(hours=26))
        assert sub["totals"]["bytes"] == 20000
        import pytest
        with pytest.raises(ValueError):
            analysis.summary(db, [1], subnet="nope")
        with pytest.raises(ValueError):
            analysis.summary(db, [2], asset_id=pc.id)                                     # tenant 1's asset
        assert {r["dst_ip"] for r in analysis.new_destinations(db, [1], hours=24 * 30)} == {"8.8.8.8", "1.1.1.1", "9.9.9.9", "203.0.113.7"}


# ─── path trace ──────────────────────────────────────────────────────────────

def _net(down_core=False, with_detour=True):
    nodes = [{"id": "internet", "kind": "internet", "name": "Internet"},
             {"id": "a1", "asset_id": 1, "kind": "firewall", "name": "fw-01", "ips": ["10.0.0.1"], "ip": "10.0.0.1"},
             {"id": "a2", "asset_id": 2, "kind": "switch", "name": "core-sw", "ips": ["10.0.0.2"], "ip": "10.0.0.2"},
             {"id": "a3", "asset_id": 3, "kind": "switch", "name": "acc-sw-1", "ips": ["10.0.1.2"], "ip": "10.0.1.2"},
             {"id": "a4", "asset_id": 4, "kind": "switch", "name": "acc-sw-2", "ips": ["10.0.2.2"], "ip": "10.0.2.2"},
             {"id": "a5", "asset_id": 5, "kind": "workstation", "name": "pc-01", "ips": ["10.0.1.5"], "ip": "10.0.1.5"},
             {"id": "a6", "asset_id": 6, "kind": "server", "name": "mail-01", "ips": ["10.0.2.9"], "ip": "10.0.2.9"}]
    m = lambda s, t, ports=(), status="up": {"source": s, "target": t, "kind": "measured", "method": "lldp",  # noqa: E731
                                             "ports": list(ports), "status": status}
    edges = [m("a5", "a3", ["Gi0/5 - ?"]), m("a3", "a2", ["Gi1/0/48 - Gi0/1"]), m("a4", "a2", ["Gi1/0/47 - Gi0/1"],
             "down" if down_core else "up"), m("a6", "a4"),
             {"source": "a1", "target": "internet", "kind": "inferred", "method": "perimeter device", "ports": [], "status": "up"},
             {"source": "a2", "target": "a1", "kind": "declared", "method": "relationship", "ports": [], "status": "up"}]
    if with_detour:
        edges.append({"source": "a6", "target": "a1", "kind": "inferred", "method": "same subnet", "ports": [], "status": "up"})
    subnets = [{"cidr": "10.0.1.0/24", "anchor": "a3"}, {"cidr": "10.0.2.0/24", "anchor": "a4"}]
    return {"nodes": nodes, "edges": edges, "subnets": subnets}


def test_path_trace_measured_inferred_and_down():
    ports = {"a2|gi1/0/48": {"util": 40.0, "in_bps": 1e6, "out_bps": 2e6, "up": True, "if_name": "Gi1/0/48"}}
    alarms = {4: [{"id": 9, "severity": "major", "kind": "utilization", "title": "Busy", "if_name": "Gi0/2"}]}
    t = path.trace(_net(), "5", "mail-01", ports, alarms)
    assert t["found"] and [h["name"] for h in t["hops"]] == ["pc-01", "acc-sw-1", "core-sw", "acc-sw-2", "mail-01"]
    assert not t["inferred"] and not t["broken"]
    up = t["links"][1]
    assert up["from_port"] == "Gi0/1" and up["to_port"] == "Gi1/0/48" and up["load"]["util"] == 40.0
    assert t["hops"][2]["in_port"] == "Gi1/0/48" and t["hops"][3]["alarms"][0]["id"] == 9
    assert any("active alarms" in n for n in t["notes"])

    # the core link is down: the inferred detour through the firewall wins, and the trace says it is a guess
    t = path.trace(_net(down_core=True), "10.0.1.5", "a6")
    assert [h["id"] for h in t["hops"]] == ["a5", "a3", "a2", "a1", "a6"] and t["inferred"] and not t["broken"]
    assert any("not measured" in n for n in t["notes"])
    # no detour: the path goes through the down link and is reported broken
    t = path.trace(_net(down_core=True, with_detour=False), "a5", "a6")
    assert t["broken"] and any("broken" in n for n in t["notes"])
    # a link-down alarm on a hop's port marks the link down too
    t = path.trace(_net(), "a5", "a6", alarms={2: [{"id": 3, "kind": "link_down", "if_name": "GigabitEthernet1/0/47", "severity": "major", "title": "x"}]})
    assert t["broken"] and t["links"][2]["down"]


def test_path_trace_endpoints():
    net = _net()
    assert path.resolve(net, "10.0.2.77")[0] == "a4" and "not in the inventory" in path.resolve(net, "10.0.2.77")[1]
    assert path.resolve(net, "8.8.8.8")[0] == "internet"
    assert path.resolve(net, "172.31.0.1")[0] is None and path.resolve(net, "nobody")[0] is None
    t = path.trace(net, "a5", "8.8.8.8")
    assert t["found"] and t["hops"][-1]["id"] == "internet" and t["inferred"]
    lonely = {**net, "nodes": net["nodes"] + [{"id": "a9", "asset_id": 9, "kind": "server", "name": "island"}]}
    assert not path.trace(lonely, "a5", "a9")["found"]
    assert path.trace(net, "a5", "a5")["hops"][0]["id"] == "a5"


def test_modules_import():
    from grc.modules.netflow import receiver, router
    from grc.tasks import netflow as tasks
    assert {r.path for r in router.router.routes} >= {"/netflow/summary", "/netflow/trace"}
    assert receiver.FlowReceiver and tasks.netflow_purge_all.name == "netflow.purge_all"
