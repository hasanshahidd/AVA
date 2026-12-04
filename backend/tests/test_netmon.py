"""Network monitoring: trap / syslog parsing, counter maths, alarm lifecycle, maintenance, root cause, polling."""
from datetime import datetime, timedelta

from grc.modules.asset_discovery.services.fingerprint import _ber_int, _tlv
from grc.modules.asset_discovery.services.platform_collectors.snmp import _encode_oid
from grc.modules.netmon import alarms, parse, poller
from tests.pg_scratch import scratch_session


# ─── parsing ─────────────────────────────────────────────────────────────────

def _vb(oid: str, tag: int, val: bytes) -> bytes:
    return _tlv(0x30, _tlv(0x06, _encode_oid(oid)) + _tlv(tag, val))


def _v2c_trap(community: bytes, trap_oid: str, extra: bytes = b"") -> bytes:
    vbs = _vb("1.3.6.1.2.1.1.3.0", 0x43, _ber_int(12345)) + _vb(parse.SNMP_TRAP_OID, 0x06, _encode_oid(trap_oid)) + extra
    pdu = _tlv(0xA7, _tlv(0x02, _ber_int(7)) + _tlv(0x02, b"\x00") + _tlv(0x02, b"\x00") + _tlv(0x30, vbs))
    return _tlv(0x30, _tlv(0x02, b"\x01") + _tlv(0x04, community) + pdu)


def test_parse_traps():
    t = parse.parse_trap(_v2c_trap(b"s3cret", "1.3.6.1.6.3.1.1.5.3",
                                   _vb("1.3.6.1.2.1.2.2.1.1.10103", 0x02, _ber_int(10103)) +
                                   _vb("1.3.6.1.2.1.31.1.1.1.1.10103", 0x04, b"Gi1/0/3")))
    assert t["name"] == "linkDown" and t["community"] == "s3cret" and t["version"] == "v2c"
    assert t["if_index"] == 10103 and t["if_name"] == "Gi1/0/3"
    # v1 trap: enterprise, agent-addr, generic 4 (authenticationFailure), specific, timestamp
    pdu = _tlv(0xA4, _tlv(0x06, _encode_oid("1.3.6.1.4.1.9")) + _tlv(0x40, bytes([10, 0, 0, 1])) + _tlv(0x02, b"\x04")
               + _tlv(0x02, b"\x00") + _tlv(0x43, b"\x01") + _tlv(0x30, b""))
    v1 = parse.parse_trap(_tlv(0x30, _tlv(0x02, b"\x00") + _tlv(0x04, b"public") + pdu))
    assert v1["name"] == "authenticationFailure" and v1["agent_addr"] == "10.0.0.1"
    # enterprise-specific v1 trap -> RFC 3584 OID
    pdu = _tlv(0xA4, _tlv(0x06, _encode_oid("1.3.6.1.4.1.9.9")) + _tlv(0x40, bytes([10, 0, 0, 1])) + _tlv(0x02, b"\x06")
               + _tlv(0x02, b"\x2a") + _tlv(0x43, b"\x01") + _tlv(0x30, b""))
    assert parse.parse_trap(_tlv(0x30, _tlv(0x02, b"\x00") + _tlv(0x04, b"public") + pdu))["trap_oid"] == "1.3.6.1.4.1.9.9.0.42"
    assert parse.parse_trap(b"\x30\x03\x02\x01\x03") is None           # v3: not handled
    assert parse.parse_trap(b"garbage") is None and parse.parse_trap(b"") is None


def test_parse_syslog():
    m = parse.parse_syslog(b"<187>Nov 30 10:01:02 core-sw-01 %LINK-3-UPDOWN: Interface GigabitEthernet1/0/3, changed state to down")
    assert m["severity"] == 3 and m["tag"] == "LINK-3-UPDOWN" and m["link"] == {"if_name": "GigabitEthernet1/0/3", "up": False}
    assert "link" not in parse.parse_syslog(b"<189>%LINEPROTO-5-UPDOWN: Line protocol on Interface Gi1/0/3, changed state to down")
    m = parse.parse_syslog(b"<10>1 2026-12-02T10:00:00Z fw-01 kernel - - - Power supply 2 failed")
    assert m["severity"] == 2 and m["host"] == "fw-01" and m["tag"] == "kernel" and m["message"] == "Power supply 2 failed"
    assert parse.parse_syslog(b"no priority") is None and parse.parse_syslog(b"<999>x") is None
    assert alarms.if_key("GigabitEthernet1/0/3") == alarms.if_key("Gi1/0/3") == "gi1/0/3"


# ─── counter maths ───────────────────────────────────────────────────────────

def test_rates_wrap_reset_and_reboot():
    prev = {"uptime": 100, "in_octets": 1_000, "out_octets": 0, "in_pkts": 100, "out_pkts": 100, "in_errors": 0, "out_errors": 0}
    cur = {"uptime": 400, "hc": True, "speed_bps": 1_000_000, "in_octets": 1_000 + 18_750_000,
           "out_octets": 0, "in_pkts": 1_100, "out_pkts": 100, "in_errors": 10, "out_errors": 0}
    r = poller.rates(prev, cur, 300)
    assert round(r["in_bps"]) == 500_000 and r["in_util"] == 50.0 and r["out_util"] == 0.0
    assert r["err_pct"] == round(10 * 100 / 1010, 3)
    # 32-bit counter wrapped: still a positive delta
    w = poller.rates({"in_octets": 2 ** 32 - 1000, "out_octets": 0}, {"hc": False, "in_octets": 1000, "out_octets": 0, "speed_bps": 0}, 10)
    assert w["in_bps"] == 2000 * 8 / 10 and w["in_util"] is None
    # 64-bit going backwards = reset; reboot = no rates; first sample = no rates
    assert poller.rates({"in_octets": 50, "out_octets": 50}, {"hc": True, "in_octets": 10, "out_octets": 60}, 10)["in_bps"] is None
    assert poller.rates({"uptime": 500, "in_octets": 1}, {"uptime": 5, "hc": True, "in_octets": 9}, 10)["in_bps"] is None
    assert poller.rates(None, cur, 300)["in_bps"] is None


# ─── alarms, maintenance, root cause, poll ───────────────────────────────────

def _asset(db, name, **kw):
    from grc.models import ITAsset
    a = ITAsset(tenant_id=1, name=name, asset_type="infrastructure", status="active", **kw)
    db.add(a)
    db.flush()
    return a


def test_alarm_lifecycle_flapping_maintenance_and_root_cause(monkeypatch):
    from grc.models import NetAlarm, NetMaintenance, Tenant
    sent = []
    monkeypatch.setattr(alarms, "_deliver", lambda db, tid, cfg, msg, what: sent.append((what, msg["subject"])))
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        alarms.save_settings(db, 1, {"notify": {"webhook": "https://hooks.example/x", "min_severity": "major"}}, "admin")
        t0 = datetime(2026, 12, 2, 10, 0)
        a = alarms.raise_alarm(db, 1, "link:1:gi1/0/3", kind="link_down", source="poll", severity="major", title="Link down", now=t0)
        b = alarms.raise_alarm(db, 1, "link:1:gi1/0/3", kind="link_down", source="trap", severity="major", title="Link down", now=t0)
        assert a.id == b.id and b.count == 2 and len(sent) == 1                 # deduped, notified once
        alarms.raise_alarm(db, 1, "err:1:gi1/0/4", kind="errors", source="poll", severity="minor", title="Errors", now=t0)
        assert len(sent) == 1                                                    # below the severity bar
        alarms.clear_alarm(db, 1, "link:1:gi1/0/3", now=t0 + timedelta(minutes=2))
        assert a.state == "resolved" and a.resolved_by == "auto" and sent[-1][0] == "resolved"
        c = alarms.raise_alarm(db, 1, "link:1:gi1/0/3", kind="link_down", source="poll", severity="major", title="Link down",
                               now=t0 + timedelta(minutes=5))
        assert c.id == a.id and c.state == "open" and c.detail.get("flapping") and c.count == 3   # flapping reopens
        alarms.acknowledge(db, c, "ops")
        assert c.state == "acknowledged"
        alarms.resolve(db, c, "ops", "replaced the cable")
        assert c.state == "resolved" and c.comments[-1]["text"] == "replaced the cable"

        # maintenance: recorded, not notified
        sw = _asset(db, "dist-sw-01", ip_address="10.0.0.2")
        now = datetime.utcnow()
        db.add(NetMaintenance(tenant_id=1, name="firmware", asset_ids=[sw.id], starts_at=now - timedelta(hours=1),
                              ends_at=now + timedelta(hours=1)))
        db.flush()
        n = len(sent)
        m = alarms.raise_alarm(db, 1, f"down:a{sw.id}", kind="unreachable", source="poll", severity="critical",
                               title="dist-sw-01 down", asset_id=sw.id)
        assert m.in_maintenance and len(sent) == n
        db.query(NetMaintenance).delete()
        m.state, m.resolved_at = "resolved", datetime.utcnow() - timedelta(hours=2)
        db.flush()

        # root cause: the access switch behind a dead distribution switch is a symptom
        acc = _asset(db, "access-sw-03", ip_address="10.0.0.3")
        net = {"nodes": [{"id": "internet", "kind": "internet"}, {"id": f"a{sw.id}", "kind": "switch"},
                         {"id": f"a{acc.id}", "kind": "switch"}],
               "edges": [{"source": "internet", "target": f"a{sw.id}", "ports": []},
                         {"source": f"a{sw.id}", "target": f"a{acc.id}", "ports": ["Gi1/0/48 - Gi0/1"]}]}
        assert alarms.upstream_parents(net) == {f"a{sw.id}": "internet", f"a{acc.id}": f"a{sw.id}"}
        root = alarms.raise_alarm(db, 1, f"down:a{sw.id}", kind="unreachable", source="poll", severity="critical",
                                  title="dist down", asset_id=sw.id, notify=False)
        kid = alarms.raise_alarm(db, 1, f"down:a{acc.id}", kind="unreachable", source="poll", severity="critical",
                                 title="access down", asset_id=acc.id, notify=False)
        n = len(sent)
        assert alarms.correlate(db, 1, net) == 1 and kid.root_cause_id == root.id
        alarms.notify_pending(db, 1)
        assert len(sent) == n + 1 and "dist down" in sent[-1][1]                # only the root cause notifies
        alarms.clear_alarm(db, 1, f"down:a{sw.id}")
        assert kid.root_cause_id is None                                          # re-judged on its own next poll
        # uplink port down on the upstream switch is also a root cause
        kid.root_cause_id = None
        link = alarms.raise_alarm(db, 1, f"link:{sw.id}:gi1/0/48", kind="link_down", source="trap", severity="major",
                                  title="uplink down", asset_id=sw.id, if_name="Gi1/0/48")
        alarms.correlate(db, 1, net)
        assert kid.root_cause_id == link.id
        assert db.query(NetAlarm).filter(NetAlarm.tenant_id == 1).count() >= 4


class FakeSwitch:
    """Two ports; counters advance between polls; port 2 goes down on the second poll."""

    def __init__(self):
        self.poll = 0

    def get(self, oid):
        return {"1.3.6.1.6.3.10.2.1.3.0": 1000 + self.poll * 300}.get(oid)

    def walk(self, base):
        p = self.poll
        X, I = poller.IFX, poller.IF
        data = {
            I + ".2": {"1": "GigabitEthernet1/0/1", "2": "GigabitEthernet1/0/2"},
            X + ".1": {"1": "Gi1/0/1", "2": "Gi1/0/2"}, X + ".18": {"1": "uplink to core"},
            I + ".7": {"1": 1, "2": 1}, I + ".8": {"1": 1, "2": 1 if p == 0 else 2},
            X + ".15": {"1": 1, "2": 1000},                       # Mbps
            X + ".6": {"1": 37_500_000 * p, "2": 0}, X + ".10": {"1": 0, "2": 0},   # port 1: 1 Mbit/s for 300 s = 100%
            X + ".7": {"1": 1000 * p, "2": 0}, X + ".11": {"1": 1000 * p, "2": 0},
            I + ".14": {"1": 0, "2": 0}, I + ".20": {"1": 0, "2": 0},
        }
        return data.get(base, {})


def test_poll_samples_alarms_and_recovery(monkeypatch):
    from grc.models import IntegrationConnection, NetAlarm, NetIfSample, Tenant
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        sw = _asset(db, "access-sw-01", ip_address="10.0.0.9")
        conn = IntegrationConnection(tenant_id=1, connection_name="access-sw-01", integration_type="snmp_v2c",
                                     category="network", console_url="10.0.0.9", is_active=True)
        db.add(conn)
        db.commit()
        cfg = {**alarms.settings(db, 1), "util_samples": 1}
        fake = FakeSwitch()
        t0 = datetime(2026, 12, 2, 10, 0)
        r = poller.poll_connection(db, conn, cfg, now=t0, client=fake)
        assert r["ok"] and r["interfaces"] == 2 and r["alarms"] == 0
        fake.poll = 1
        r = poller.poll_connection(db, conn, cfg, now=t0 + timedelta(minutes=5), client=fake)
        s = {x.if_name: x for x in db.query(NetIfSample).filter(NetIfSample.ts == t0 + timedelta(minutes=5)).all()}
        assert s["Gi1/0/1"].in_util == 100.0 and s["Gi1/0/1"].in_bps == 1_000_000 and s["Gi1/0/1"].if_alias == "uplink to core"
        kinds = {a.kind: a for a in db.query(NetAlarm).all()}
        assert {"utilization", "link_down"} <= set(kinds) and kinds["link_down"].if_name == "Gi1/0/2"
        assert kinds["link_down"].key == f"link:{sw.id}:gi1/0/2" and kinds["utilization"].severity == "major"

        class Dead:
            def get(self, oid):
                raise RuntimeError("SNMP: no response")
        r = poller.poll_connection(db, conn, cfg, now=t0 + timedelta(minutes=10), client=Dead())
        down = db.query(NetAlarm).filter(NetAlarm.kind == "unreachable").one()
        assert not r["ok"] and down.state == "open" and down.asset_id == sw.id
        fake.poll = 2
        poller.poll_connection(db, conn, cfg, now=t0 + timedelta(minutes=15), client=fake)
        assert down.state == "resolved" and down.resolved_by == "auto"


def test_receiver_routes_and_applies(monkeypatch):
    from grc.models import NetAlarm, NetEvent, Tenant
    from grc.modules.netmon import receiver
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    d = {"10.0.0.9": [receiver.Target("acme", 1, 5, "sw")], "10.1.1.1": [receiver.Target("acme", 1, 6, "a"), receiver.Target("beta", 1, 9, "b")]}
    assert receiver.route(d, "10.0.0.9").asset_id == 5
    assert receiver.route(d, "10.1.1.1") is None and receiver.route(d, "10.1.1.1", pinned="beta").asset_id == 9
    assert receiver.route(d, "192.0.2.1") is None
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        sw = _asset(db, "core-sw-01", ip_address="10.0.0.1")
        t = receiver.Target("t1", 1, sw.id, sw.name)
        trap = parse.parse_trap(_v2c_trap(b"public", "1.3.6.1.6.3.1.1.5.3", _vb("1.3.6.1.2.1.31.1.1.1.1.3", 0x04, b"Gi1/0/3")))
        receiver.apply_trap(db, t, "10.0.0.1", trap)
        line = parse.parse_syslog(b"<187>%LINK-3-UPDOWN: Interface GigabitEthernet1/0/3, changed state to down")
        receiver.apply_syslog(db, t, "10.0.0.1", line)
        db.commit()
        link = db.query(NetAlarm).filter(NetAlarm.kind == "link_down").all()
        assert len(link) == 1 and link[0].count == 2                     # trap + syslog = one alarm
        receiver.apply_syslog(db, t, "10.0.0.1", parse.parse_syslog(
            b"<189>%LINK-3-UPDOWN: Interface GigabitEthernet1/0/3, changed state to up"))
        receiver.apply_syslog(db, t, "10.0.0.1", parse.parse_syslog(b"<9>fw: power supply failed"))
        db.commit()
        assert link[0].state == "resolved"
        assert db.query(NetAlarm).filter(NetAlarm.kind == "syslog", NetAlarm.severity == "critical").count() == 1
        assert db.query(NetEvent).count() == 4
