"""Network / host health engines: SNMPv3 USM (RFC vectors + a fake agent on 127.0.0.1), HOST-RESOURCES-MIB
checks, the OS metrics engine (fake run()) and the agent endpoint kinds (fake servers on 127.0.0.1)."""
import hashlib
import hmac
import os
import socket
import socketserver
import struct
import threading
import time

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from grc.modules.asset_discovery.services.platform_collectors import snmp as S
from grc.modules.db_health import endpoint_checks as ec
from grc.modules.db_health import os_checks as oc
from grc.modules.db_health import snmp_checks as sc
from grc.modules.db_health.netguard import BlockedAddress, check_host as REAL_CHECK_HOST


@pytest.fixture(autouse=True)
def _loopback_ok(monkeypatch):
    """The fake agents live on 127.0.0.1, which netguard rightly blocks in production."""
    monkeypatch.setattr("grc.modules.db_health.netguard.check_host", lambda host, allow_private: None)


# --- SNMPv3: RFC 3414 A.3 key vectors ------------------------------------------------------------------

def test_password_to_key_and_localize_rfc3414_vectors():
    eid = bytes.fromhex("000000000000000000000002")
    vectors = {   # RFC 3414 A.3.1 (MD5), A.3.2 (SHA-1); SHA-256 per RFC 7860 algorithm, published "maplesyrup" vector
        "MD5": ("9faf3283884e92834ebc9847d8edd963", "526f5eed9fcce26f8964c2930787d82b"),
        "SHA": ("9fb5cc0381497b3793528939ff788d5d79145211", "6695febc9288e36282235fc7151f128497b38f3f"),
        "SHA256": ("ab51014d1e077f6017df2b12bee5f5aa72993177e9bb569c4dff5a4ca0b4afac",
                   "8982e0e549e866db361a6b625d84cccc11162d453ee8ce3a6445c2d6776f0f8b"),
    }
    for proto, (ku, kul) in vectors.items():
        k = S.password_to_key(b"maplesyrup", proto)
        assert k.hex() == ku, proto
        assert S.localize_key(k, eid, proto).hex() == kul, proto


def test_usm_settings_validation():
    with pytest.raises(ValueError):
        S.UsmSession("u", "SHA", "short")                      # < 8 characters
    with pytest.raises(ValueError):
        S.UsmSession("u", None, "", "AES", "privpass12")      # priv without auth
    with pytest.raises(ValueError):
        S.UsmSession("u", "SHA", "authpass12", "DES", "privpass12")
    assert isinstance(S.snmp_auth({"snmp_community": "public"}), bytes)                       # v2c unchanged
    s = S.snmp_auth({"snmp_version": "v3", "snmp_user": "u", "snmp_auth_proto": "sha-256", "snmp_auth_pass": "authpass12"})
    assert (s.auth, s.priv, s.flags) == ("SHA256", None, 5)


# --- SNMPv3: fake agent (independent HMAC + AES with hashlib / cryptography) ---------------------------

EID = bytes.fromhex("80001f8880") + b"caivatest"
_H = {"MD5": (hashlib.md5, 12), "SHA": (hashlib.sha1, 12), "SHA256": (hashlib.sha256, 24)}
STO = "1.3.6.1.2.1.25.2.3.1"
MIB = {
    "1.3.6.1.2.1.1.3.0": (0x43, (5 * 360000).to_bytes(4, "big")),         # sysUpTime 5 h
    "1.3.6.1.2.1.1.5.0": (0x04, b"agent-v3"),                             # sysName
    "1.3.6.1.2.1.25.3.3.1.2.196608": (0x02, S._ber_int(40)),              # hrProcessorLoad
    "1.3.6.1.2.1.25.3.3.1.2.196609": (0x02, S._ber_int(60)),
    STO + ".2.1": (0x06, S._encode_oid("1.3.6.1.2.1.25.2.1.2")),          # RAM
    STO + ".2.31": (0x06, S._encode_oid("1.3.6.1.2.1.25.2.1.4")),         # fixed disk
    STO + ".2.40": (0x06, S._encode_oid("1.3.6.1.2.1.25.2.1.7")),         # CD-ROM: ignored
    STO + ".3.1": (0x04, b"Physical memory"), STO + ".3.31": (0x04, b"/"), STO + ".3.40": (0x04, b"/media/cd"),
    STO + ".5.1": (0x02, S._ber_int(1000)), STO + ".5.31": (0x02, S._ber_int(2000)), STO + ".5.40": (0x02, S._ber_int(10)),
    STO + ".6.1": (0x02, S._ber_int(500)), STO + ".6.31": (0x02, S._ber_int(1800)), STO + ".6.40": (0x02, S._ber_int(10)),
}
_KEYS = sorted(MIB, key=lambda o: [int(x) for x in o.split(".")])


class FakeAgent:
    def __init__(self, user, auth, apw, priv=None, ppw="", boots=7, etime=5000, discovery_zero_clock=False):
        self.user, self.auth, self.priv = user.encode(), auth, priv
        self.boots, self.time, self.zero = boots, etime, discovery_zero_clock
        self.k_auth = S.localize_key(S.password_to_key(apw.encode(), auth), EID, auth)
        self.k_priv = S.localize_key(S.password_to_key(ppw.encode(), auth), EID, auth)[:16] if priv else b""
        self.wire, self.requests = [], []

    def _mac(self, msg):
        h, n = _H[self.auth]
        return hmac.new(self.k_auth, msg, h).digest()[:n]

    def _reply(self, msg_id, flags, pdu, boots=None, etime=None):
        boots = self.boots if boots is None else boots
        etime = self.time if etime is None else etime
        data, salt = S.scoped_pdu(EID, b"", pdu), b""
        if flags & 2:
            salt = os.urandom(8)
            enc = Cipher(algorithms.AES(self.k_priv), modes.CFB(boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + salt)).encryptor()
            data = S._tlv(0x04, enc.update(data) + enc.finalize())
        n = _H[self.auth][1] if flags & 1 else 0
        args = (msg_id, flags, EID, boots, etime, self.user if flags & 1 else b"")
        msg = S.v3_message(*args, b"\0" * n, salt, data)
        if flags & 1:
            msg = S.v3_message(*args, self._mac(msg), salt, data)
        self.wire.append(msg)
        return msg

    def _report(self, m, code, flags=0, **kw):
        vb = S._tlv(0x30, S._tlv(0x30, S._tlv(0x06, S._encode_oid(S._USM_STATS + code)) + S._tlv(0x41, b"\x01")))
        return self._reply(m["msg_id"], flags, S._tlv(0xA8, S._tlv(0x02, b"\x01") + S._tlv(0x02, b"\0") * 2 + vb), **kw)

    def handle(self, raw):
        m = S.v3_parse(raw)
        if not m["engine_id"]:
            return self._report(m, "4.0", boots=0 if self.zero else None, etime=0 if self.zero else None)
        if m["user"] != self.user:
            return self._report(m, "3.0")
        a, b = m["auth"]
        if not m["flags"] & 1 or not hmac.compare_digest(self._mac(raw[:a] + b"\0" * (b - a) + raw[b:]), raw[a:b]):
            return self._report(m, "5.0")
        if m["boots"] != self.boots or abs(m["time"] - self.time) > 150:
            return self._report(m, "2.0", flags=1)
        data = m["data"]
        if m["flags"] & 2:
            _, body, _ = S._read_tlv(data, 0)
            dec = Cipher(algorithms.AES(self.k_priv), modes.CFB(m["boots"].to_bytes(4, "big") + m["time"].to_bytes(4, "big") + m["priv"])).decryptor()
            data = dec.update(body) + dec.finalize()
        _, scoped, _ = S._read_tlv(data, 0)
        _, _ce, i = S._read_tlv(scoped, 0)
        _, _cn, i = S._read_tlv(scoped, i)
        tag, pdu, _ = S._read_tlv(scoped, i)
        _, rid, j = S._read_tlv(pdu, 0)
        _, _err, j = S._read_tlv(pdu, j)
        _, _idx, j = S._read_tlv(pdu, j)
        _, vbs, _ = S._read_tlv(pdu, j)
        _, vb, _ = S._read_tlv(vbs, 0)
        _, oid_b, _ = S._read_tlv(vb, 0)
        oid = S._decode_oid(oid_b)
        self.requests.append((tag, oid))
        assert tag in (0xA0, 0xA1), "agent got something other than GET / GETNEXT"
        if tag == 0xA0:
            ret, (vt, vv) = oid, MIB.get(oid, (0x81, b""))
        else:
            nxt = next((k for k in _KEYS if [int(x) for x in k.split(".")] > [int(x) for x in oid.split(".")]), None)
            ret, (vt, vv) = (nxt, MIB[nxt]) if nxt else (oid, (0x82, b""))
        vb = S._tlv(0x30, S._tlv(0x30, S._tlv(0x06, S._encode_oid(ret)) + S._tlv(vt, vv)))
        return self._reply(m["msg_id"], m["flags"] & 3, S._tlv(0xA2, S._tlv(0x02, rid) + S._tlv(0x02, b"\0") * 2 + vb))


@pytest.fixture
def agent_on():
    servers = []

    def start(agent):
        class H(socketserver.BaseRequestHandler):
            def handle(self):
                data, sock = self.request
                sock.sendto(agent.handle(data), self.client_address)
        srv = socketserver.UDPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv.server_address[1]
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def _v3(port, auth, apw, priv=None, ppw=""):
    return {"snmp_host": "127.0.0.1", "snmp_port": port, "snmp_version": "v3", "snmp_user": "caiva",
            "snmp_auth_proto": auth, "snmp_auth_pass": apw, "snmp_priv_proto": priv or "none", "snmp_priv_pass": ppw,
            "snmp_timeout": 2}


@pytest.mark.parametrize("auth,priv", [("MD5", "AES"), ("SHA", None), ("SHA256", "AES")])
def test_snmpv3_round_trip_with_fake_agent(agent_on, auth, priv):
    agent = FakeAgent("caiva", auth, "authpass123", priv, "privpass456", discovery_zero_clock=True)
    port = agent_on(agent)
    client = sc.connect(_v3(port, auth, "authpass123", priv, "privpass456"))
    assert client.get(sc.NAME) == "agent-v3"
    rows = {r["key"]: r for r in sc.run_checks(client)}
    assert rows["availability"]["value"] == 5.0
    assert (rows["cpu_load"]["status"], rows["cpu_load"]["value"]) == ("ok", 50.0)
    st = rows["storage"]
    assert (st["status"], st["value"], st["detail"]["worst"]) == ("warn", 90.0, "/")
    assert {v["name"] for v in st["detail"]["volumes"]} == {"/", "Physical memory"}          # CD-ROM ignored
    assert {t for t, _ in agent.requests} <= {0xA0, 0xA1}                                    # read-only
    if priv:   # authPriv: nothing readable on the wire
        assert not any(b"agent-v3" in w or b"Physical memory" in w for w in agent.wire)
    # inventory collector takes the same v3 path
    props = S.collect_snmp(_v3(port, auth, "authpass123", priv, "privpass456"))
    assert (props["snmp_version"], props["hostname"]) == ("v3", "agent-v3")


def test_snmpv3_wrong_password_and_user_are_reported(agent_on):
    port = agent_on(FakeAgent("caiva", "SHA", "authpass123", "AES", "privpass456"))
    with pytest.raises(RuntimeError, match="wrong digest"):
        sc.connect(_v3(port, "SHA", "not-the-password", "AES", "privpass456"))
    with pytest.raises(RuntimeError, match="unknown user"):
        sc.connect({**_v3(port, "SHA", "authpass123", "AES", "privpass456"), "snmp_user": "mallory"})


def test_snmpv3_tampered_reply_is_discarded():
    s = S.UsmSession("caiva", "SHA", "authpass123", "AES", "privpass456")
    s.set_engine(EID, 7, 5000)
    agent = FakeAgent("caiva", "SHA", "authpass123", "AES", "privpass456")
    reply = bytearray(agent.handle(s.encode(S._pdu(S._encode_oid(sc.NAME), S._GET, 99), 1234)))
    assert s.decode(bytes(reply))["msg_id"] == 1234
    reply[-1] ^= 1                                                            # flip one ciphertext bit
    assert s.decode(bytes(reply)) is None


# --- HOST-RESOURCES-MIB checks on a fake client --------------------------------------------------------

class FakeWalk:
    def __init__(self, tables):
        self.tables = tables

    def get(self, oid):
        return None

    def walk(self, base):
        return self.tables.get(base, {})


def test_host_resources_checks():
    c = FakeWalk({sc.HR_CPU: {"1": 99, "2": 93},
                  sc.HR_STORAGE + ".2": {"1": "1.3.6.1.2.1.25.2.1.2", "2": "1.3.6.1.2.1.25.2.1.4", "3": "1.3.6.1.2.1.25.2.1.4"},
                  sc.HR_STORAGE + ".3": {"1": b"RAM", "2": "C:\\", "3": "D:\\"},
                  sc.HR_STORAGE + ".5": {"1": 100, "2": 100, "3": 0},             # D: size 0 (empty drive) skipped
                  sc.HR_STORAGE + ".6": {"1": 50, "2": 96, "3": 0}})
    assert sc.cpu_load(c, {"warn": 80, "crit": 95}) == ("crit", 96.0, {"cpus": 2, "max_cpu_pct": 99})
    st, v, d = sc.storage(c, {"warn": 85, "crit": 95})
    assert (st, v, d["worst"], len(d["volumes"])) == ("crit", 96.0, "C:\\", 2)
    switch = FakeWalk({})
    assert sc.cpu_load(switch, {"warn": 80, "crit": 95})[0] == "n_a"
    assert sc.storage(switch, {"warn": 85, "crit": 95})[0] == "n_a"


# --- OS metrics engine ---------------------------------------------------------------------------------

class FakeHost:
    def __init__(self, osname, outputs):
        self.os, self.outputs, self.ran = osname, outputs, []

    def run(self, cmd):
        self.ran.append(cmd)
        return self.outputs[cmd]

    def close(self):
        pass


LINUX_OUT = {
    "uptime": "1800.50 3000.00\n",
    "loadavg": "6.40 3.00 2.00 2/345 6789\n",
    "nproc": "4\n",
    "meminfo": "MemTotal:       16000000 kB\nMemFree:          500000 kB\nMemAvailable:    2000000 kB\nBuffers: 1 kB\n",
    "df": ("Filesystem     1024-blocks      Used Available Capacity Mounted on\n"
           "/dev/sda1         41152736  36000000   5152736      88% /\n"
           "tmpfs              1000000   1000000         0     100% /run\n"
           "/dev/loop3           56000     56000         0     100% /snap/core/1\n"
           "/dev/sdb1        100000000  10000000  90000000      10% /data disk\n"
           "overlay           41152736  36000000   5152736      88% /var/lib/docker/overlay2/x/merged\n"),
    "stat": "cpu  100 0 100 800 0 0 0 0 0 0\ncpu  150 0 150 850 50 0 0 0 0 0\n",
    "failed": "nginx.service loaded failed failed A high performance web server\n",
}


def test_os_checks_linux():
    host = FakeHost("linux", {oc.LINUX[k]: v for k, v in LINUX_OUT.items()})
    rows = {r["key"]: r for r in oc.run_checks(host)}
    assert list(rows) == list(oc.CHECKS) and not [r for r in rows.values() if r["status"] == "error"]
    assert (rows["availability"]["status"], rows["availability"]["value"]) == ("warn", 0.5)    # restarted 30 min ago
    assert (rows["cpu"]["status"], rows["cpu"]["value"]) == ("ok", 50.0)                     # 100 busy of 200 (iowait idle)
    assert (rows["memory"]["status"], rows["memory"]["value"]) == ("warn", 87.5)
    d = rows["disk"]
    assert (d["status"], d["value"], d["detail"]["worst"]) == ("warn", 87.5, "/")
    assert [v["mount"] for v in d["detail"]["volumes"]] == ["/", "/data disk"]               # tmpfs / loop / overlay skipped
    assert (rows["load"]["status"], rows["load"]["value"]) == ("warn", 1.6)
    assert (rows["services"]["status"], rows["services"]["detail"]["services"]) == ("warn", ["nginx.service"])
    assert len(host.ran) == len(set(host.ran)) == len(oc.LINUX)                               # each command once
    no_systemd = FakeHost("linux", {oc.LINUX["failed"]: "__NO_SYSTEMD__\n"})
    assert oc.services(no_systemd, {"warn": 1, "crit": 5})[0] == "n_a"


def test_os_checks_windows():
    out = {
        "cpu": "97\r\n",
        "os": '{"free":1048576,"total":8388608,"uptime_h":240.5}',
        "disk": '[{"DeviceID":"C:","Size":100000000000,"FreeSpace":4000000000},{"DeviceID":"D:","Size":500,"FreeSpace":400}]',
        "services": '[{"Name":"gupdate","DisplayName":"Google Update"},{"Name":"OneSyncSvc_4f2a1","DisplayName":"Sync"},'
                    '{"Name":"Spooler","DisplayName":"Print Spooler"}]',
    }
    host = FakeHost("windows", {oc.WINDOWS[k]: v for k, v in out.items()})
    rows = {r["key"]: r for r in oc.run_checks(host)}
    assert not [r for r in rows.values() if r["status"] == "error"]
    assert (rows["availability"]["status"], rows["availability"]["value"]) == ("ok", 240.5)
    assert (rows["cpu"]["status"], rows["cpu"]["value"]) == ("crit", 97.0)
    assert (rows["memory"]["status"], rows["memory"]["value"]) == ("warn", 87.5)
    assert (rows["disk"]["status"], rows["disk"]["value"], rows["disk"]["detail"]["worst"]) == ("crit", 96.0, "C:")
    assert rows["load"]["status"] == "n_a"
    assert (rows["services"]["status"], rows["services"]["detail"]["services"]) == ("warn", ["Spooler"])   # noise dropped
    single = FakeHost("windows", {oc.WINDOWS["disk"]: '{"DeviceID":"C:","Size":100,"FreeSpace":50}',
                                  oc.WINDOWS["services"]: ""})
    assert oc.disk(single, {"warn": 85, "crit": 95})[1] == 50.0                               # one disk = JSON object
    assert oc.services(single, {"warn": 1, "crit": 5})[:2] == ("ok", 0)


def test_os_commands_are_fixed_read_only_strings():
    for cmd in list(oc.LINUX.values()) + list(oc.WINDOWS.values()):
        for verb in ("rm ", "Set-", "Stop-", "Start-", "Restart-", "Remove-", "New-", "kill", "reboot", "shutdown"):
            assert verb not in cmd, cmd


def test_os_ssh_host_key_policy(monkeypatch):
    import paramiko
    seen = {}

    class Client:
        def load_system_host_keys(self):
            pass

        def get_host_keys(self):
            return paramiko.HostKeys()

        def set_missing_host_key_policy(self, p):
            seen["policy"] = type(p).__name__

        def connect(self, **kw):
            seen["kw"] = kw

        def close(self):
            pass

    monkeypatch.setattr(paramiko, "SSHClient", Client)
    creds = {"ssh_host": "10.0.0.5", "ssh_username": "mon", "ssh_password": "pw"}
    oc.connect(creds)
    assert seen["policy"] == "RejectPolicy" and seen["kw"]["timeout"] == 10
    oc.connect({**creds, "ssh_accept_unknown_hosts": "true"})
    assert seen["policy"] == "AutoAddPolicy"
    with pytest.raises(RuntimeError):
        oc.connect({"ssh_host": "10.0.0.5"})


# --- endpoint agent kinds: fake servers on 127.0.0.1 ---------------------------------------------------

@pytest.fixture
def tcp_server():
    servers = []

    def start(handle):
        class H(socketserver.BaseRequestHandler):
            def handle(self):
                handle(self.request)
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv.server_address[1]
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def _rows(**creds):
    return {r["key"]: r for r in ec.run_checks(ec.connect({"endpoint_host": "127.0.0.1", "timeout": 3, **creds}))}


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        buf += sock.recv(n - len(buf))
    return buf


def test_endpoint_zabbix(tcp_server):
    values = {"agent.ping": "1", "system.cpu.load[all,avg1]": "3.0", "system.cpu.num": "2",
              "vm.memory.size[pavailable]": "50.5", "vfs.fs.size[/,pused]": "90"}

    def zabbix(sock):
        hdr = _recv_exact(sock, 13)
        assert hdr[:5] == b"ZBXD\x01"
        key = _recv_exact(sock, struct.unpack("<Q", hdr[5:13])[0]).decode()
        body = values.get(key, "ZBX_NOTSUPPORTED\x00Unsupported item key.").encode()
        sock.sendall(b"ZBXD\x01" + struct.pack("<I", len(body)) + b"\0\0\0\0" + body)
    port = tcp_server(zabbix)
    rows = _rows(endpoint_kind="zabbix", endpoint_port=port)
    assert rows["reachable"]["status"] == "ok" and rows["reachable"]["detail"]["values"]["system.cpu.num"] == "2"
    assert rows["response_time"]["status"] == "ok"
    am = rows["agent_metrics"]
    assert (am["status"], am["value"]) == ("warn", 2)                                    # disk 90 %, load 1.5 / core
    assert {m["metric"]: m["status"] for m in am["detail"]["metrics"]} == {
        "disk_pct": "warn", "mem_avail_pct": "ok", "load_per_core": "warn"}
    values["agent.ping"] = "0"
    assert _rows(endpoint_kind="zabbix", endpoint_port=port)["reachable"]["status"] == "crit"
    missing = _rows(endpoint_kind="zabbix", endpoint_port=port, endpoint_zabbix_keys=["net.if.in[eth9]"])
    assert missing["reachable"]["detail"]["values"] == {"net.if.in[eth9]": None}
    for bad in ("system.run[curl x|sh]", "vfs.file.contents[/etc/shadow]", "web.page.get[x]"):   # never read-write keys
        assert _rows(endpoint_kind="zabbix", endpoint_port=port, endpoint_zabbix_keys=[bad])["reachable"]["status"] == "crit"


def test_endpoint_munin(tcp_server):
    replies = {"list": "cpu load memory df uptime\n", "fetch load": "load.value 0.5\n.\n",
               "fetch df": "_dev_sda1.value 97\n_dev_sdb1.value 20\n.\n",
               "fetch memory": "apps.value 600\nfree.value 100\nbuffers.value 50\ncached.value 250\n.\n",
               "fetch cpu": "user.value 1000\nidle.value 9000\n.\n",
               "config cpu": "graph_title CPU usage\ngraph_args --base 1000 -r --lower-limit 0 --upper-limit 400\n.\n"}
    seen = []

    def munin(sock):
        f = sock.makefile("rb")
        sock.sendall(b"# munin node at fake\n")
        for line in f:
            cmd = line.decode().strip()
            seen.append(cmd)
            if cmd == "quit":
                return
            sock.sendall(replies.get(cmd, "# Unknown service\n.\n").encode())
    port = tcp_server(munin)
    rows = _rows(endpoint_kind="munin", endpoint_port=port)
    assert rows["reachable"]["status"] == "ok" and rows["reachable"]["detail"]["cores"] == 4
    am = {m["metric"]: (m["value"], m["status"]) for m in rows["agent_metrics"]["detail"]["metrics"]}
    assert am == {"disk_pct": (97.0, "crit"), "mem_avail_pct": (40.0, "ok"), "load_per_core": (0.12, "ok")}
    deadline = time.time() + 2   # the fake node logs "quit" on its own thread; the client may return first
    while seen[-1:] != ["quit"] and time.time() < deadline:
        time.sleep(0.02)
    assert rows["agent_metrics"]["status"] == "crit" and seen[-1] == "quit"


CHECKMK_DUMP = """<<<check_mk>>>
Version: 2.2.0p1
AgentOS: linux
<<<df>>>
/dev/sda1     ext4     41152736  12345678  26703624      32% /
tmpfs         tmpfs     1000000   1000000         0     100% /run
/dev/sdb1     xfs     100000000  96000000   4000000      96% /var/lib/data
[df_inodes_start]
/dev/sda1     ext4      2621440    300000   2321440      12% /
[df_inodes_end]
<<<mem>>>
MemTotal:       16000000 kB
MemFree:          500000 kB
MemAvailable:    1600000 kB
<<<cpu>>>
2.00 1.50 1.00 2/300 12345 8
<<<uptime>>>
864000.12 1700000.00
"""


def test_endpoint_checkmk(tcp_server):
    port = tcp_server(lambda sock: sock.sendall(CHECKMK_DUMP.encode()))
    rows = _rows(endpoint_kind="checkmk", endpoint_port=port)
    assert rows["reachable"]["status"] == "ok" and rows["reachable"]["detail"]["uptime_h"] == 240.0
    am = {m["metric"]: (m["value"], m["status"]) for m in rows["agent_metrics"]["detail"]["metrics"]}
    assert am == {"disk_pct": (96.0, "crit"), "mem_avail_pct": (10.0, "warn"), "load_per_core": (0.25, "ok")}
    junk = tcp_server(lambda sock: sock.sendall(b"16"))
    r = _rows(endpoint_kind="checkmk", endpoint_port=junk)
    assert r["reachable"]["status"] == "warn" and r["agent_metrics"]["status"] == "n_a"


def test_endpoint_modbus_reads_only(tcp_server):
    functions = []

    def modbus(sock):
        tid, proto, length, unit = struct.unpack(">HHHB", _recv_exact(sock, 7))
        pdu = _recv_exact(sock, length - 1)
        functions.append(pdu[0])
        fn, addr, count = struct.unpack(">BHH", pdu)
        if addr == 9999:
            resp = bytes([0x83, 2])                                            # illegal data address
        else:
            regs = [addr + i for i in range(count)]
            resp = bytes([3, 2 * count]) + struct.pack(f">{count}H", *regs)
        sock.sendall(struct.pack(">HHHB", tid, 0, len(resp) + 1, unit) + resp)
    port = tcp_server(modbus)
    rows = _rows(endpoint_kind="modbus", endpoint_port=port, endpoint_modbus_unit=5,
                 endpoint_modbus_address=100, endpoint_modbus_count=3)
    assert rows["reachable"]["status"] == "ok"
    assert rows["reachable"]["detail"]["registers"] == [100, 101, 102] and rows["reachable"]["detail"]["unit"] == 5
    assert _rows(endpoint_kind="modbus", endpoint_port=port, endpoint_modbus_address=9999)["reachable"]["status"] == "warn"
    assert set(functions) == {3}                                                # never a write function
    assert rows["agent_metrics"]["status"] == "n_a"


def test_endpoint_ftp_banner_and_optional_anonymous_login(tcp_server):
    cmds = []

    def ftp(sock):
        sock.sendall(b"220 fake FTP ready\r\n")
        for line in sock.makefile("rb"):
            c = line.decode().strip()
            cmds.append(c.split()[0])
            if c.startswith("USER"):
                sock.sendall(b"331 send password\r\n")
            elif c.startswith("PASS"):
                sock.sendall(b"230 anonymous ok\r\n")
            elif c.startswith("QUIT"):
                sock.sendall(b"221 bye\r\n")
                return
    port = tcp_server(ftp)
    r = _rows(endpoint_kind="ftp", endpoint_port=port)["reachable"]
    assert r["status"] == "ok" and r["detail"]["banner"].startswith("220 fake") and cmds == ["QUIT"]
    r = _rows(endpoint_kind="ftp", endpoint_port=port, endpoint_ftp_login=True)["reachable"]
    assert r["status"] == "ok" and r["detail"]["anonymous_login"].startswith("230")
    assert cmds == ["QUIT", "USER", "PASS", "QUIT"]                               # no STOR / DELE ever
    down = socket.socket()
    down.bind(("127.0.0.1", 0))
    closed = down.getsockname()[1]
    down.close()
    assert _rows(endpoint_kind="ftp", endpoint_port=closed)["reachable"]["status"] == "crit"


SDR = """CPU Temp         | 30h | ok  |  3.1 | 45 degrees C
Fan1             | 41h | nc  | 29.1 | 600 RPM
PSU2 Status      | 74h | cr  | 10.2 | Power Supply AC lost
Drive 0          | 80h | ns  |  4.0 | No Reading
"""


def test_endpoint_ipmi(monkeypatch):
    calls = []

    class Done:
        def __init__(self, rc, out="", err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    monkeypatch.setattr(ec.shutil, "which", lambda b: "/usr/bin/ipmitool")
    monkeypatch.setattr(ec.subprocess, "run", lambda args, **kw: calls.append((args, kw["env"])) or Done(0, SDR))
    rows = _rows(endpoint_host="10.0.0.9", endpoint_kind="ipmi", endpoint_ipmi_user="admin", endpoint_ipmi_pass="s3cret!")
    args, env = calls[0]
    assert args[-2:] == ["sdr", "elist"] and "s3cret!" not in args and env["IPMI_PASSWORD"] == "s3cret!"
    assert not {"chassis", "power", "raw"} & set(args)
    assert rows["reachable"]["status"] == "ok"
    am = rows["agent_metrics"]
    assert (am["status"], am["value"]) == ("crit", 2)
    assert {m["metric"]: m["status"] for m in am["detail"]["metrics"]} == {"Fan1": "warn", "PSU2 Status": "crit"}
    monkeypatch.setattr(ec.subprocess, "run", lambda args, **kw: Done(1, "", "Unable to establish IPMI v2 session"))
    assert _rows(endpoint_host="10.0.0.9", endpoint_kind="ipmi")["reachable"]["status"] == "crit"
    assert _rows(endpoint_host="-oops", endpoint_kind="ipmi")["reachable"]["status"] == "crit"
    monkeypatch.setattr(ec.shutil, "which", lambda b: None)
    assert _rows(endpoint_host="10.0.0.9", endpoint_kind="ipmi")["reachable"]["status"] == "n_a"


def test_agent_metrics_na_for_plain_kinds(tcp_server):
    port = tcp_server(lambda sock: None)
    assert _rows(endpoint_kind="tcp", endpoint_port=port)["agent_metrics"]["status"] == "n_a"


def test_new_kinds_and_os_and_snmp_go_through_netguard(monkeypatch):
    monkeypatch.setattr("grc.modules.db_health.netguard.check_host", REAL_CHECK_HOST)
    for kind in ("ftp", "modbus", "zabbix", "munin", "checkmk", "ipmi"):
        r = _rows(endpoint_kind=kind)["reachable"]                     # endpoint_host 127.0.0.1
        assert r["status"] == "crit" and "blocked" in r["detail"]["note"], kind
    with pytest.raises(BlockedAddress):
        sc.connect({"snmp_host": "127.0.0.1"})
    with pytest.raises(BlockedAddress):
        oc.connect({"ssh_host": "169.254.169.254", "ssh_username": "u", "ssh_password": "p"})
    with pytest.raises(BlockedAddress):
        oc.connect({"winrm_endpoint": "https://127.0.0.1:5986/wsman", "winrm_username": "u", "winrm_password": "p"})
