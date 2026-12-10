"""r7 #6 leftover: the unauthenticated bind shell on port 1524 (ingreslock) is now
ARMED and proven by a bounded raw-socket prover — open the port, send the single
harmless command `id`, and count it proven ONLY if the reply contains `uid=`.

Fake-socket tests: uid=0 -> proven; other reply / timeout / refused -> not proven;
and the prover NEVER sends anything but `id`."""
import socket

import pytest

import grc.modules.pentest.service as svc


class _FakeSock:
    def __init__(self, reply: bytes):
        self._reply = reply
        self.sent = b""
        self.closed = False

    def settimeout(self, t): pass
    def sendall(self, data): self.sent += data
    def recv(self, n):
        if isinstance(self._reply, list):          # a real shell answers in pieces
            return self._reply.pop(0) if self._reply else b""
        return self._reply
    def close(self): self.closed = True


def _finding():
    return {"id": 2409, "title": "Open port 1524/tcp — ingreslock", "port": 1524}


class _Asset:
    tenant_id = 1
    ip_address = "10.99.0.10"
    host_name = "msf2"
    name = "msf2"


@pytest.fixture()
def wired(monkeypatch):
    monkeypatch.setattr(svc, "_exploit_scope_allows", lambda asset, host: True)
    monkeypatch.setattr(svc, "_resolve_reachable_target", lambda db, asset: "10.99.0.10")


def test_detects_only_bind_shell_findings():
    assert svc._is_bind_shell_finding(_finding()) is True
    assert svc._is_bind_shell_finding({"title": "Open port 1524/tcp — ingreslock?"}) is True
    assert svc._is_bind_shell_finding({"title": "Open port 22/tcp — ssh OpenSSH 8.2"}) is False
    assert svc._is_bind_shell_finding({"title": "Weak SSH cipher"}) is False


def test_uid_reply_is_proven_and_only_id_is_sent(wired, monkeypatch):
    fake = _FakeSock(b"uid=0(root) gid=0(root) groups=0(root)\n")
    monkeypatch.setattr(socket, "create_connection", lambda addr, timeout=0: fake)
    r = svc._detonate_bind_shell(None, _Asset(), _finding(), [])
    assert r["status"] == "executed"
    assert r["access_proven"] is True and r["confirmed"] is True
    assert fake.sent == b"id\n"          # the ONLY bytes ever sent
    assert fake.closed is True


def test_non_shell_reply_is_not_proven(wired, monkeypatch):
    fake = _FakeSock(b"220 some banner\r\n")
    monkeypatch.setattr(socket, "create_connection", lambda addr, timeout=0: fake)
    r = svc._detonate_bind_shell(None, _Asset(), _finding(), [])
    assert r["status"] == "not-exploitable"
    assert r["access_proven"] is False
    assert fake.sent == b"id\n"


def test_connection_refused_or_timeout_is_not_proven(wired, monkeypatch):
    def _boom(addr, timeout=0):
        raise socket.timeout("timed out")
    monkeypatch.setattr(socket, "create_connection", _boom)
    r = svc._detonate_bind_shell(None, _Asset(), _finding(), [])
    assert r["status"] == "not-exploitable"
    assert r["access_proven"] is False


def test_out_of_scope_blocks_before_any_connection(monkeypatch):
    monkeypatch.setattr(svc, "_exploit_scope_allows", lambda asset, host: False)
    monkeypatch.setattr(svc, "_resolve_reachable_target", lambda db, asset: "10.99.0.10")

    def _must_not_connect(addr, timeout=0):
        raise AssertionError("prover connected to an out-of-scope target")
    monkeypatch.setattr(socket, "create_connection", _must_not_connect)
    r = svc._detonate_bind_shell(None, _Asset(), _finding(), [])
    assert r["status"] == "blocked-out-of-scope"
    assert r["access_proven"] is False


def test_non_bind_finding_returns_none(wired):
    assert svc._detonate_bind_shell(None, _Asset(), {"title": "Open port 22/tcp — ssh"}, []) is None

def test_uid_arriving_after_the_prompt_is_still_proven(wired, monkeypatch):
    # exactly what Metasploitable ingreslock sends: prompt + echo first, the id output in a later read
    nl = bytes([10])
    fake = _FakeSock([b"root@msf2:/# id" + nl, b"uid=0(root) gid=0(root) groups=0(root)" + nl, b"root@msf2:/# "])
    monkeypatch.setattr(socket, "create_connection", lambda addr, timeout=0: fake)
    r = svc._detonate_bind_shell(None, _Asset(), _finding(), [])
    assert r["status"] == "executed" and r["access_proven"] is True
    assert fake.sent == b"id" + nl
