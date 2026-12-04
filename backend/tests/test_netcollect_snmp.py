"""Branch collector SNMP polling: the device / credential endpoint (auth, tenant + site isolation), the agent's poll
loop with a fake SNMP client and its buffering, the bundled v3 client against the server's USM code, and the
end-to-end replay of an agent poll into samples and alarms."""
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

from grc.modules.netmon import alarms, poller
from grc.modules.netsvc import sites
from tests.pg_scratch import scratch_session
from tests.test_netmon import FakeSwitch
from tests.test_netsvc import _Agent, _setup

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent"))
from complyverse_agent import netcollect as nc, snmp as asnmp  # noqa: E402

T0 = datetime(2026, 12, 2, 10, 0)
CREDS = {  # by connection name; resolve_credentials_for_connection is faked
    "br-sw-01": {"snmp_version": "v2c", "snmp_community": "br-secret-community"},
    "br-fw-01": {"snmp_version": "v3", "snmp_user": "mon", "snmp_auth_proto": "SHA256", "snmp_auth_pass": "authpass123",
                 "snmp_priv_proto": "AES", "snmp_priv_pass": "privpass123"},
    "hq-sw-01": {"snmp_version": "v2c", "snmp_community": "hq-secret-community"},
    "other-sw": {"snmp_version": "v2c", "snmp_community": "t2-secret-community"},
}


def _world(db, monkeypatch):
    from grc.models import IntegrationConnection, NetSite
    from grc.modules.compliance_plugins.services import credentials
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    monkeypatch.setattr(credentials, "resolve_credentials_for_connection", lambda c: dict(CREDS[c.connection_name]))
    a = _setup(db)
    db.add_all([NetSite(tenant_id=1, name="Branch Lahore", collector_agent_id=50, subnets=["10.20.0.0/24"], asset_ids=[]),
                NetSite(tenant_id=1, name="HQ", collector_agent_id=52, subnets=[], asset_ids=[a["hq-sw-01"].id]),
                NetSite(tenant_id=2, name="T2 branch", collector_agent_id=60, subnets=["10.20.0.0/24"], asset_ids=[])])
    conns = {}
    for tid, name, ip in ((1, "br-sw-01", "10.20.0.2"), (1, "br-fw-01", "10.20.0.1"), (1, "hq-sw-01", "10.0.0.2"),
                          (2, "other-sw", "10.20.0.3")):
        conns[name] = IntegrationConnection(tenant_id=tid, connection_name=name, integration_type="snmp_v2c",
                                            category="network", console_url=ip, is_active=True)
    db.add_all(conns.values())
    db.commit()
    return a, conns


def test_collector_devices_isolation_and_auth(monkeypatch):
    from fastapi import HTTPException, Response
    from grc.modules.netsvc import router
    with scratch_session(full_schema=True) as db:
        _a, conns = _world(db, monkeypatch)
        out = sites.collector_devices(db, _Agent(50, 1), now=T0)
        by = {d["name"]: d for d in out["devices"]}
        assert set(by) == {"br-sw-01", "br-fw-01"}                       # only its own site, only its own tenant
        assert by["br-sw-01"]["snmp"] == {"version": "v2c", "community": "br-secret-community"}
        assert by["br-fw-01"]["snmp"]["auth_proto"] == "SHA256" and by["br-fw-01"]["snmp"]["priv_pass"] == "privpass123"
        plan = by["br-sw-01"]["plan"]
        assert set(poller.COLS.values()) <= set(plan["walk"]) and plan["topology"] and "9" in plan["by_enterprise"]
        text = json.dumps(out)
        assert "hq-secret" not in text and "t2-secret" not in text

        hq = json.dumps(sites.collector_devices(db, _Agent(52, 1), now=T0))     # another site's agent, same tenant
        assert "hq-secret-community" in hq and "br-secret" not in hq and "privpass" not in hq
        t2 = json.dumps(sites.collector_devices(db, _Agent(60, 2), now=T0))     # tenant 2's collector, same subnet
        assert "t2-secret-community" in t2 and "br-secret" not in t2 and "privpass" not in t2
        for agent in (_Agent(51, 1), _Agent(50, 2)):                             # no site / same id in another tenant
            with pytest.raises(PermissionError):
                sites.collector_devices(db, agent)

        for auth in (None, "Bearer wrong"):                                      # HTTP: an enrolled agent's api_token only
            with pytest.raises(HTTPException) as e:
                router.collector_devices(Response(), auth, db)
            assert e.value.status_code == 401

        # a guarded address (cloud metadata) is never handed out
        from grc.models import NetSite
        site = db.query(NetSite).filter(NetSite.collector_agent_id == 50).one()
        site.asset_ids = [_a["br-sw-01"].id]
        conns["br-sw-01"].console_url = "169.254.169.254"
        _a["br-sw-01"].ip_address = "169.254.169.254"
        db.commit()
        assert {d["name"] for d in sites.collector_devices(db, _Agent(50, 1), now=T0)["devices"]} == {"br-fw-01"}


class FakeClient(FakeSwitch):
    """The agent-side client: same answers as the server test switch, plus identity, a Cisco CPU column and raw walks."""
    made: list = []
    poll_no = 0

    def __init__(self, host, snmp, port, timeout):
        super().__init__()
        self.poll = FakeClient.poll_no
        FakeClient.made.append((host, snmp.get("community") or snmp.get("user")))

    def get(self, oid):
        return {"1.3.6.1.2.1.1.2.0": "1.3.6.1.4.1.9.1.516", "1.3.6.1.2.1.1.1.0": "Cisco IOS Software"}.get(oid) or super().get(oid)

    def walk(self, base):
        if base == "1.3.6.1.4.1.9.9.109.1.1.1.1.8":
            return {"1": 42}
        return super().walk(base)

    def walk_raw(self, base):
        return {"0": b"\x00\x11\x22\x33\x44\x55"} if base == "1.3.6.1.2.1.17.1.1" else {}


def _agent_env(monkeypatch, devices):
    monkeypatch.setattr(nc, "load_config", lambda: {"backend_url": "https://caiva.example"})
    monkeypatch.setattr(nc.vault, "get_api_token", lambda: "tok")
    monkeypatch.setattr(nc, "get", lambda url, token, timeout: {"devices": devices})


def test_agent_poll_loop_buffers_and_sends(monkeypatch):
    dev = {"connection_id": 7, "name": "br-sw-01", "host": "10.20.0.2", "snmp": {"version": "v2c", "community": "c"},
           "plan": {"get": ["1.3.6.1.6.3.10.2.1.3.0", "1.3.6.1.2.1.1.2.0"], "walk": list(poller.COLS.values()),
                    "raw": ["1.3.6.1.2.1.17.1.1"], "by_enterprise": {"9": ["1.3.6.1.4.1.9.9.109.1.1.1.1.8"]}, "topology": True}}
    _agent_env(monkeypatch, [dev, {"connection_id": 8, "host": "10.20.0.9", "snmp": {}, "plan": {"get": ["1.3.6.1.2.1.1.2.0"]}}])
    FakeClient.poll_no, FakeClient.made = 0, []

    class Dead:
        def __init__(self, *a):
            raise RuntimeError("SNMP: no response")

    c = nc.Collector()
    c.poll_all(lambda host, *a: FakeClient(host, *a) if host == "10.20.0.2" else Dead())
    ok, dead = list(c.polls)
    assert ok["connection_id"] == 7 and ok["walk"]["1.3.6.1.4.1.9.9.109.1.1.1.1.8"] == {"1": 42}     # vendor column by enterprise
    assert ok["raw"]["1.3.6.1.2.1.17.1.1"] == {"0": "ABEiM0RV"} and ok["topology"] is True
    assert dead == {"connection_id": 8, "ts": dead["ts"], "error": "SNMP: no response"}
    assert c.stats["polled"] == 1 and c.stats["poll_errors"] == 1

    def fail(url, body, token, timeout):
        raise nc.TransportError(0, "network down")
    def fail_get(url, token, timeout):
        raise nc.TransportError(0, "network down")
    monkeypatch.setattr(nc, "post", fail)
    monkeypatch.setattr(nc, "get", fail_get)
    c.poll_all(lambda *a: FakeClient(*a))                       # server away: the last device list is reused
    c.flush()
    assert len(c.polls) == 4                                    # nothing lost while the server is unreachable
    sent = []
    monkeypatch.setattr(nc, "post", lambda url, body, token, timeout: sent.append(body))
    c.flush()
    assert len(sent) == 1 and len(sent[0]["polls"]) == 4 and not c.polls


def test_agent_poll_replayed_end_to_end(monkeypatch):
    from grc.models import NetAlarm, NetDeviceState, NetIfSample, NetSite
    with scratch_session(full_schema=True) as db:
        _a, conns = _world(db, monkeypatch)
        devices = sites.collector_devices(db, _Agent(50, 1), now=T0)["devices"]
        _agent_env(monkeypatch, devices)
        FakeClient.made = []
        for n, now in ((0, T0), (1, T0 + timedelta(minutes=5))):
            FakeClient.poll_no = n
            c = nc.Collector()
            c.poll_all(FakeClient)
            sent = []
            monkeypatch.setattr(nc, "post", lambda url, body, token, timeout: sent.append(json.loads(json.dumps(body))))
            c.flush()
            for p in sent[0]["polls"]:
                p["ts"] = (now - datetime(1970, 1, 1)).total_seconds()
            stats = sites.ingest(db, _Agent(50, 1), sent[0], now=now)
            assert stats["polls"] == 2 and stats["dropped"] == 0
        assert ("10.20.0.1", "mon") in FakeClient.made and ("10.20.0.2", "br-secret-community") in FakeClient.made
        sw = conns["br-sw-01"]
        assert db.query(NetIfSample).filter(NetIfSample.connection_id == sw.id).count() == 4
        assert db.query(NetAlarm).filter(NetAlarm.kind == "link_down", NetAlarm.state == "open").count() == 2   # both devices
        st = db.query(NetDeviceState).filter(NetDeviceState.connection_id == sw.id).one()
        assert st.driver == "cisco_ios" and st.cpu_pct == 42.0 and st.stp == {} and st.topology_at is not None
        site = db.query(NetSite).filter(NetSite.collector_agent_id == 50).one()
        assert site.last_ingest["devices_polled"] == 2 and site.last_ingest["devices_failed"] == 0

        # a datagram-only batch keeps the poll summary; a poll for another site's device is dropped
        sites.ingest(db, _Agent(50, 1), {"datagrams": [], "polls": [{"connection_id": conns["hq-sw-01"].id, "error": "x"}]},
                     now=T0 + timedelta(minutes=6))
        assert db.query(NetAlarm).filter(NetAlarm.kind == "unreachable").count() == 0
        sites.ingest(db, _Agent(50, 1), {"datagrams": []}, now=T0 + timedelta(minutes=7))
        assert db.get(NetSite, site.id).last_ingest["devices_polled"] == 0      # last poll batch had only a foreign device


def test_agent_v3_client_matches_server_usm():
    """The bundled v3 client and the server's USM code agree on keys, MACs and AES (both directions)."""
    from grc.modules.asset_discovery.services.platform_collectors import snmp as ssnmp
    engine = bytes.fromhex("800000090300aabbccddeeff")
    for auth, priv in (("SHA", None), ("SHA256", "AES"), ("MD5", "AES")):
        cli = asnmp.Usm("mon", auth, "authpass123", priv, "privpass123")
        cli.set_engine(engine, 5, 1000)
        srv = ssnmp.UsmSession("mon", auth, "authpass123", priv, "privpass123")
        srv.set_engine(engine, 5, 1000)
        req = cli._encode(asnmp.pdu("1.3.6.1.2.1.1.5.0", asnmp.GET, 77), 4242)
        m = srv.decode(req)                                    # the server's verifier accepts the agent's request
        assert m and m["pdu_tag"] == asnmp.GET and m["msg_id"] == 4242
        resp_pdu = asnmp.tlv(0xA2, asnmp.tlv(0x02, asnmp.ber_int(77)) + asnmp.tlv(0x02, b"\x00") + asnmp.tlv(0x02, b"\x00")
                             + asnmp.tlv(0x30, asnmp.tlv(0x30, asnmp.tlv(0x06, asnmp.encode_oid("1.3.6.1.2.1.1.5.0"))
                                                         + asnmp.tlv(0x04, b"br-sw-01"))))
        back = cli._decode(srv.encode(resp_pdu, 4243), False)   # and the agent accepts the server-built reply
        assert back["tag"] == 0xA2 and asnmp.parse_pdu(back["pdu"])[2] == b"br-sw-01"
        tampered = bytearray(srv.encode(resp_pdu, 4244))
        tampered[-1] ^= 1
        assert cli._decode(bytes(tampered), False) is None
