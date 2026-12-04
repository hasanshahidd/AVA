"""SNMPv3 traps and informs in the receiver: hand-built USM packets (authNoPriv, authPriv) verified and decrypted with
the device's login, rejected on bad auth / unknown user / time window / wrong privacy password, engine discovery and
v3 / v2c INFORM acknowledgements."""
from grc.modules.asset_discovery.services.fingerprint import _ber_int, _tlv
from grc.modules.asset_discovery.services.platform_collectors import snmp as S
from grc.modules.netmon import parse, receiver
from grc.modules.netmon.snmpv3 import V3, users_from_creds
from tests.test_netmon import _v2c_trap, _vb

DEV_ENGINE = bytes.fromhex("80000009030011223344aa")
LINK_DOWN = "1.3.6.1.6.3.1.1.5.3"


def _pdu(tag: int, req_id: int = 99) -> bytes:
    vbs = (_vb("1.3.6.1.2.1.1.3.0", 0x43, _ber_int(12345)) + _vb(parse.SNMP_TRAP_OID, 0x06, S._encode_oid(LINK_DOWN))
           + _vb("1.3.6.1.2.1.2.2.1.1.2", 0x02, _ber_int(2)) + _vb("1.3.6.1.2.1.31.1.1.1.1.2", 0x04, b"Gi1/0/2"))
    return _tlv(tag, _tlv(0x02, _ber_int(req_id)) + _tlv(0x02, b"\x00") + _tlv(0x02, b"\x00") + _tlv(0x30, vbs))


def _sender(user, auth, priv=None, engine=DEV_ENGINE, boots=3, etime=5000, auth_pass="authpass123", priv_pass="privpass123"):
    s = S.UsmSession(user, auth, auth_pass, priv, priv_pass)
    s.set_engine(engine, boots, etime)
    return s


def _target():
    t = receiver.Target("t1", 1, 5, "fw-01")
    t.v3_users = [users_from_creds({"snmp_version": "v3", "snmp_user": "trapper", "snmp_auth_proto": "SHA256",
                                    "snmp_auth_pass": "authpass123", "snmp_priv_proto": "AES", "snmp_priv_pass": "privpass123"}),
                  users_from_creds({"snmp_version": "v3", "snmp_user": "plain", "snmp_auth_proto": "SHA",
                                    "snmp_auth_pass": "authpass123"})]
    assert users_from_creds({"snmp_version": "v2c", "snmp_community": "x"}) is None
    return t


def test_v3_traps_auth_priv_and_rejections():
    v3, t = V3(engine_id=b"\x80\x00\x00\x00\x04caiva-test", boots=7), _target()
    # authPriv (SHA-256 + AES-128)
    got, outcome, reply = receiver.decode_trap(_sender("trapper", "SHA256", "AES").encode(_pdu(0xA7), 1), t, v3)
    assert outcome == "ok" and reply is None
    assert got["version"] == "v3" and got["name"] == "linkDown" and got["if_index"] == 2 and got["if_name"] == "Gi1/0/2"
    # authNoPriv (SHA-1)
    got, outcome, _ = receiver.decode_trap(_sender("plain", "SHA").encode(_pdu(0xA7), 2), t, v3)
    assert outcome == "ok" and got["name"] == "linkDown"

    def out(pkt):
        return receiver.decode_trap(pkt, t, v3)[1]
    assert out(_sender("nobody", "SHA256", "AES").encode(_pdu(0xA7), 3)) == "v3_unknown_user"
    assert out(_sender("trapper", "SHA256", "AES", auth_pass="wrongpass1").encode(_pdu(0xA7), 4)) == "v3_bad_auth"
    assert out(_sender("trapper", "SHA256").encode(_pdu(0xA7), 5)) == "v3_bad_auth"            # downgraded to authNoPriv
    assert out(_sender("trapper", "SHA256", "AES", priv_pass="wrongpriv1").encode(_pdu(0xA7), 6)) == "v3_decrypt"
    tampered = bytearray(_sender("plain", "SHA").encode(_pdu(0xA7), 7))
    tampered[-3] ^= 0x01
    assert out(bytes(tampered)) == "v3_bad_auth"
    # time window: the device's clock was learnt at boots 3 / time 5000; a replay from long ago is refused
    assert out(_sender("trapper", "SHA256", "AES", etime=4000).encode(_pdu(0xA7), 8)) == "v3_time_window"
    assert out(_sender("trapper", "SHA256", "AES", boots=2, etime=5000).encode(_pdu(0xA7), 9)) == "v3_time_window"
    assert out(_sender("trapper", "SHA256", "AES", boots=4, etime=10).encode(_pdu(0xA7), 10)) == "ok"   # device rebooted
    assert out(b"\x30\x03\x02\x01\x03") == "bad"
    assert receiver.decode_trap(b"x", None, v3)[1] == "unknown_sender"


def test_v3_inform_discovery_ack_and_resync():
    v3, t = V3(engine_id=b"\x80\x00\x00\x00\x04caiva-test", boots=7), _target()
    # 1. the device discovers our engine ID: unauthenticated, empty engine and user -> Report usmStatsUnknownEngineIDs
    disc = S.v3_message(11, 4, b"", 0, 0, b"", b"", b"", S.scoped_pdu(b"", b"", S._pdu(None, S._GET, 12)))
    got, outcome, reply = receiver.decode_trap(disc, t, v3)
    assert got is None and outcome == "discovery"
    rep = S.v3_parse(reply)
    assert rep["engine_id"] == v3.engine and rep["boots"] == 7 and rep["msg_id"] == 11
    # 2. the inform, localized with our engine ID -> processed and acknowledged with a Response (same request-id)
    sender = _sender("trapper", "SHA256", "AES", engine=v3.engine, boots=rep["boots"], etime=rep["time"])
    got, outcome, reply = receiver.decode_trap(sender.encode(_pdu(0xA6, req_id=4242), 21), t, v3)
    assert outcome == "ok" and got["inform"] and got["name"] == "linkDown"
    ack = sender.decode(reply)
    assert ack["pdu_tag"] == 0xA2 and ack["msg_id"] == 21 and ack["flags"] & 3 == 3       # authPriv like the inform
    assert int.from_bytes(S._read_tlv(ack["pdu"], 0)[1], "big") == 4242
    # 3. a stale clock gets an authenticated notInTimeWindow report so the device can resync
    late = _sender("trapper", "SHA256", "AES", engine=v3.engine, boots=7, etime=99999)
    got, outcome, reply = receiver.decode_trap(late.encode(_pdu(0xA6), 22), t, v3)
    assert got is None and outcome == "v3_time_window"
    r = late.decode(reply)
    assert r["pdu_tag"] == 0xA8 and S._parse_pdu(r["pdu"])[0] == "1.3.6.1.6.3.15.1.1.2.0"


def test_v2c_inform_ack_and_receiver_reply(monkeypatch):
    v3 = V3(engine_id=b"\x80\x00\x00\x00\x04caiva-test", boots=7)
    t = receiver.Target("t1", 1, 5, "sw")
    t.communities = ["s3cret"]
    inform = _v2c_trap(b"s3cret", LINK_DOWN).replace(b"\xa7", b"\xa6", 1)
    got, outcome, reply = receiver.decode_trap(inform, t, v3)
    assert outcome == "ok" and got["inform"] and got["version"] == "v2c"
    _, msg, _ = S._read_tlv(reply, 0)
    _, ver, i = S._read_tlv(msg, 0)
    _, comm, i = S._read_tlv(msg, i)
    ptag, pdu, _ = S._read_tlv(msg, i)
    assert ver == b"\x01" and comm == b"s3cret" and ptag == 0xA2 and S._read_tlv(pdu, 0)[1] == b"\x07"
    assert receiver.decode_trap(_v2c_trap(b"s3cret", LINK_DOWN), t, v3)[2] is None          # a plain trap gets no reply
    assert receiver.decode_trap(_v2c_trap(b"wrong", LINK_DOWN).replace(b"\xa7", b"\xa6", 1), t, v3)[1:] == ("bad_community", None)

    # the receiver process sends the ack back to the sender's address and port, and stores the trap
    rx = receiver.Receiver()
    rx.directory = {"10.0.0.9": [t]}
    sent, stored = [], []
    rx.send = lambda data, addr: sent.append(addr)

    class _Db:
        def commit(self): stored.append(1)
        def rollback(self): pass
        def close(self): pass
    rx.open_session = lambda slug: _Db()
    monkeypatch.setattr(receiver, "apply_trap", lambda db, t, ip, parsed: None)
    rx.handle("trap", inform, "10.0.0.9", 50162)
    assert sent == [("10.0.0.9", 50162)] and stored == [1] and rx.stats["acked"] == 1
    rx.handle("trap", _v2c_trap(b"wrong", LINK_DOWN), "10.0.0.9", 50162)
    assert rx.stats["bad_community"] == 1 and len(sent) == 1


def test_v3_trap_forwarded_by_branch_collector(monkeypatch):
    import base64
    from grc.models import IntegrationConnection, NetAlarm, NetSite
    from grc.modules.compliance_plugins.services import credentials
    from grc.modules.netmon import alarms
    from grc.modules.netsvc import sites
    from tests.pg_scratch import scratch_session
    from tests.test_netsvc import _Agent, _setup
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    monkeypatch.setattr(credentials, "resolve_credentials_for_connection", lambda c: {
        "snmp_version": "v3", "snmp_user": "trapper", "snmp_auth_proto": "SHA256", "snmp_auth_pass": "authpass123",
        "snmp_priv_proto": "AES", "snmp_priv_pass": "privpass123"})
    with scratch_session(full_schema=True) as db:
        a = _setup(db)
        db.add(NetSite(tenant_id=1, name="Branch", collector_agent_id=50, subnets=["10.20.0.0/24"], asset_ids=[]))
        db.add(IntegrationConnection(tenant_id=1, connection_name="br-fw-01", integration_type="snmp_v2c", category="network",
                                     console_url="10.20.0.1", is_active=True))
        db.commit()
        good = _sender("trapper", "SHA256", "AES", engine=bytes.fromhex("8000000903aabbccddee01")).encode(_pdu(0xA7), 1)
        bad = _sender("trapper", "SHA256", "AES", auth_pass="wrongpass1").encode(_pdu(0xA7), 2)
        stats = sites.ingest(db, _Agent(50, 1), {"datagrams": [
            {"kind": "trap", "ip": "10.20.0.1", "data": base64.b64encode(p).decode()} for p in (good, bad)]})
        assert stats["traps"] == 1 and stats["bad"] == 1
        assert db.query(NetAlarm).filter(NetAlarm.kind == "link_down").one().asset_id == a["br-fw-01"].id
