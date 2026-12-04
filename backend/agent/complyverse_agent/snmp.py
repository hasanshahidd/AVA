"""Minimal read-only SNMP client for the branch collector (GET / GETNEXT only, never SET).

SNMPv2c, or SNMPv3 USM (MD5 / SHA / SHA-256 auth, AES-128 privacy). A trimmed copy of the server's
grc/modules/asset_discovery/services/platform_collectors/snmp.py: the agent ships without the `grc` package.
Keep the two in step when the wire format changes. AES uses `cryptography`, which the agent already installs.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import random
import socket
import time
from typing import Any, Dict, Optional, Tuple

GET, GETNEXT, REPORT = 0xA0, 0xA1, 0xA8
NOSUCH = (0x80, 0x81, 0x82)
AUTH = {"MD5": (hashlib.md5, 12), "SHA": (hashlib.sha1, 12), "SHA256": (hashlib.sha256, 24)}
WALK_CAP = 4096
_USM_STATS = "1.3.6.1.6.3.15.1.1."
_USM_ERR = {"1.0": "unsupported security level", "3.0": "unknown user name", "4.0": "unknown engine ID",
            "5.0": "wrong digest (check the auth protocol / password)", "6.0": "decryption error (check the privacy password)"}


# ─── BER ─────────────────────────────────────────────────────────────────────

def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _len(len(value)) + value


def ber_int(n: int) -> bytes:
    out = n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=True)
    return out


def read_tlv(data: bytes, i: int) -> Tuple[int, bytes, int]:
    tag, n = data[i], data[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(data[i:i + k], "big")
        i += k
    if i + n > len(data):
        raise ValueError("truncated BER")
    return tag, data[i:i + n], i + n


def _hdr(data: bytes, i: int) -> Tuple[int, int, int]:
    tag, v, end = read_tlv(data, i)
    return tag, end - len(v), end


def encode_oid(oid: str) -> bytes:
    p = [int(x) for x in oid.strip(".").split(".")]
    out = bytearray()
    for arc in [40 * p[0] + p[1], *p[2:]]:
        chunk = [arc & 0x7F]
        arc >>= 7
        while arc:
            chunk.append((arc & 0x7F) | 0x80)
            arc >>= 7
        out += bytes(reversed(chunk))
    return bytes(out)


def decode_oid(data: bytes) -> str:
    if not data:
        return ""
    fb = data[0]
    vals = [0, fb] if fb < 40 else ([1, fb - 40] if fb < 80 else [2, fb - 80])
    n = 0
    for b in data[1:]:
        n = (n << 7) | (b & 0x7F)
        if not b & 0x80:
            vals.append(n)
            n = 0
    return ".".join(map(str, vals))


def decode_value(tag: int, val: bytes) -> Any:
    """Same decoding as the server's collector, so a replayed walk reads exactly like a live one."""
    if tag in NOSUCH or tag == 0x05:
        return None
    if tag == 0x02:
        return int.from_bytes(val, "big", signed=True) if val else 0
    if tag in (0x41, 0x42, 0x43, 0x46):
        return int.from_bytes(val, "big") if val else 0
    if tag == 0x40 and len(val) == 4:
        return ".".join(str(b) for b in val)
    if tag == 0x06:
        return decode_oid(val)
    return val.decode("utf-8", "replace").strip() or None


def pdu(oid: Optional[str], tag: int, req_id: int) -> bytes:
    vbs = tlv(0x30, tlv(0x06, encode_oid(oid)) + tlv(0x05, b"")) if oid else b""
    return tlv(tag, tlv(0x02, ber_int(req_id)) + tlv(0x02, b"\x00") + tlv(0x02, b"\x00") + tlv(0x30, vbs))


def parse_pdu(body: bytes) -> Optional[Tuple[str, int, bytes]]:
    _, _rid, j = read_tlv(body, 0)
    _, err, j = read_tlv(body, j)
    _, _ei, j = read_tlv(body, j)
    _, vbs, _ = read_tlv(body, j)
    if err and err[0] != 0:
        return None
    _, vb, _ = read_tlv(vbs, 0)
    _, oid, k = read_tlv(vb, 0)
    vtag, val, _ = read_tlv(vb, k)
    return decode_oid(oid), vtag, val


def _udp(host: str, port: int, pkt: bytes, timeout: float, attempts: int = 2) -> Optional[bytes]:
    for _ in range(attempts):
        s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.settimeout(timeout)
            s.sendto(pkt, (host, port))
            return s.recvfrom(65535)[0]
        except socket.timeout:
            continue
        except OSError:
            return None
        finally:
            s.close()
    return None


# ─── SNMPv3 USM (RFC 3414, RFC 3826 AES, RFC 7860 SHA-256) ───────────────────

def password_to_key(password: bytes, proto: str) -> bytes:
    return AUTH[proto][0]((password * (1048576 // len(password) + 1))[:1048576]).digest()


def localize_key(ku: bytes, engine_id: bytes, proto: str) -> bytes:
    return AUTH[proto][0](ku + engine_id + ku).digest()


def aes_cfb(key: bytes, iv: bytes, data: bytes, encrypt: bool) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    c = Cipher(algorithms.AES(key[:16]), modes.CFB(iv))
    op = c.encryptor() if encrypt else c.decryptor()
    return op.update(data) + op.finalize()


def v3_message(msg_id: int, flags: int, engine_id: bytes, boots: int, etime: int, user: bytes,
               auth_param: bytes, priv_param: bytes, msg_data: bytes) -> bytes:
    usm = tlv(0x30, tlv(0x04, engine_id) + tlv(0x02, ber_int(boots)) + tlv(0x02, ber_int(etime))
              + tlv(0x04, user) + tlv(0x04, auth_param) + tlv(0x04, priv_param))
    head = tlv(0x30, tlv(0x02, ber_int(msg_id)) + tlv(0x02, ber_int(65507)) + tlv(0x04, bytes([flags])) + tlv(0x02, b"\x03"))
    return tlv(0x30, tlv(0x02, b"\x03") + head + tlv(0x04, usm) + msg_data)


def _norm(v: Any, allowed: Dict[str, str]) -> Optional[str]:
    p = str(v or "").upper().replace("-", "").replace("_", "")
    if p in ("", "NONE"):
        return None
    if p not in allowed:
        raise ValueError(f"unsupported SNMPv3 protocol {v!r}")
    return allowed[p]


class Usm:
    """One SNMPv3 user towards one device (non-authoritative side: discovers the device's engine)."""

    def __init__(self, user: str, auth_proto: Any, auth_pass: str, priv_proto: Any, priv_pass: str, context: str = ""):
        if not user:
            raise ValueError("SNMPv3 needs a user name")
        self.user, self.context = user.encode(), (context or "").encode()
        self.auth = _norm(auth_proto or "SHA", {"MD5": "MD5", "SHA": "SHA", "SHA1": "SHA", "SHA256": "SHA256", "SHA2": "SHA256"}) if auth_pass else None
        self.priv = _norm(priv_proto, {"AES": "AES", "AES128": "AES"})
        if self.priv and not self.auth:
            raise ValueError("SNMPv3 privacy requires authentication")
        self._ku_a = password_to_key(auth_pass.encode(), self.auth) if self.auth else b""
        self._ku_p = password_to_key(priv_pass.encode(), self.auth) if self.priv else b""
        self.engine, self.boots, self.time, self._t0, self.k_auth, self.k_priv = b"", 0, 0, 0.0, b"", b""

    def set_engine(self, engine: bytes, boots: int, etime: int) -> None:
        if engine != self.engine:
            self.engine = engine
            self.k_auth = localize_key(self._ku_a, engine, self.auth) if self.auth else b""
            self.k_priv = localize_key(self._ku_p, engine, self.auth) if self.priv else b""
        self.boots, self.time, self._t0 = boots, etime, time.monotonic()

    def _encode(self, body: bytes, msg_id: int, discovery: bool = False) -> bytes:
        if discovery:
            return v3_message(msg_id, 4, b"", 0, 0, b"", b"", b"", tlv(0x30, tlv(0x04, b"") + tlv(0x04, b"") + body))
        boots, etime = self.boots, self.time + int(time.monotonic() - self._t0)
        data, salt = tlv(0x30, tlv(0x04, self.engine) + tlv(0x04, self.context) + body), b""
        if self.priv:
            salt = os.urandom(8)
            data = tlv(0x04, aes_cfb(self.k_priv, boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + salt, data, True))
        flags = (1 if self.auth else 0) | (2 if self.priv else 0) | 4
        n = AUTH[self.auth][1] if self.auth else 0
        args = (msg_id, flags, self.engine, boots, etime, self.user)
        msg = v3_message(*args, b"\x00" * n, salt, data)
        if self.auth:
            msg = v3_message(*args, hmac.new(self.k_auth, msg, AUTH[self.auth][0]).digest()[:n], salt, data)
        return msg

    def _decode(self, raw: bytes, discovery: bool) -> Optional[Dict[str, Any]]:
        _, i, end = _hdr(raw, 0)
        _, a, i = _hdr(raw, i)
        if raw[a:i] != b"\x03":
            return None
        _, g, i = _hdr(raw, i)
        _, a, b = _hdr(raw, g)
        msg_id = int.from_bytes(raw[a:b], "big")
        _, a, b = _hdr(raw, b)
        _, a, b = _hdr(raw, b)
        flags = raw[a] if b > a else 0
        _, sp, i = _hdr(raw, i)
        _, j, _ = _hdr(raw, sp)
        f = []
        for _ in range(6):
            _, a, j = _hdr(raw, j)
            f.append((a, j))
        val = lambda k: raw[f[k][0]:f[k][1]]   # noqa: E731
        engine, boots, etime = val(0), int.from_bytes(val(1), "big"), int.from_bytes(val(2), "big")
        authed = bool(flags & 1)
        if authed and not discovery:
            a, b = f[4]
            h, n = AUTH[self.auth] if self.auth else (None, 0)
            if not self.auth or engine != self.engine or b - a != n or not hmac.compare_digest(
                    hmac.new(self.k_auth, raw[:a] + b"\x00" * n + raw[b:], h).digest()[:n], raw[a:b]):
                return None
        data = raw[i:end]
        if flags & 2:
            if discovery or not self.priv or not authed:
                return None
            _, a, b = _hdr(data, 0)
            data = aes_cfb(self.k_priv, boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + val(5), data[a:b], False)
        _, a, _ = _hdr(data, 0)
        _, _ce, k = read_tlv(data, a)
        _, _cn, k = read_tlv(data, k)
        ptag, body, _ = read_tlv(data, k)
        if not discovery and ptag != REPORT and ((self.auth and not authed) or (self.priv and not flags & 2)):
            return None      # never accept a reply less protected than the request
        return {"msg_id": msg_id, "engine": engine, "boots": boots, "time": etime, "authed": authed, "tag": ptag, "pdu": body}

    def _send(self, host: str, port: int, oid: Optional[str], tag: int, timeout: float, discovery: bool = False):
        msg_id, req_id = random.randint(1, 2 ** 31 - 1), random.randint(1, 2 ** 31 - 1)
        raw = _udp(host, port, self._encode(pdu(oid, tag, req_id), msg_id, discovery), timeout)
        if raw is None:
            return None
        try:
            m = self._decode(raw, discovery)
        except (ValueError, IndexError):
            return None
        if not m or m["msg_id"] != msg_id:
            return None
        if not discovery and m["authed"]:
            self.set_engine(m["engine"], m["boots"], m["time"])
        return m

    def request(self, host: str, port: int, oid: str, timeout: float, tag: int) -> Optional[Tuple[str, int, bytes]]:
        if not self.engine:
            m = self._send(host, port, None, GET, timeout, discovery=True)
            if not m or not m["engine"]:
                return None
            self.set_engine(m["engine"], m["boots"], m["time"])
        for _ in range(2):
            m = self._send(host, port, oid, tag, timeout)
            if m is None:
                return None
            try:
                r = parse_pdu(m["pdu"])
            except (ValueError, IndexError):
                return None
            if m["tag"] != REPORT:
                return r
            code = r[0][len(_USM_STATS):] if r and r[0].startswith(_USM_STATS) else ""
            if code == "2.0" and m["authed"]:
                continue                      # notInTimeWindow: clock resynced from the authenticated report
            raise RuntimeError(f"SNMPv3: {_USM_ERR.get(code, 'agent refused the request')}")
        return None


# ─── the client ──────────────────────────────────────────────────────────────

class Client:
    """get(oid) / walk(column) / walk_raw(column) against one device, from the server-sent login."""

    def __init__(self, host: str, snmp: Dict[str, Any], port: int = 161, timeout: float = 2.0):
        self.host, self.port, self.timeout = host, int(port or 161), float(timeout or 2.0)
        if str(snmp.get("version") or "v2c").lower() in ("v3", "3"):
            self.sec: Any = Usm(snmp.get("user") or "", snmp.get("auth_proto"), snmp.get("auth_pass") or "",
                                snmp.get("priv_proto"), snmp.get("priv_pass") or "", snmp.get("context") or "")
        else:
            self.sec = str(snmp.get("community") or "public").encode()

    def _req(self, oid: str, tag: int) -> Optional[Tuple[str, int, bytes]]:
        if isinstance(self.sec, Usm):
            return self.sec.request(self.host, self.port, oid, self.timeout, tag)
        req_id = random.randint(1, 2 ** 31 - 1)
        raw = _udp(self.host, self.port, tlv(0x30, tlv(0x02, b"\x01") + tlv(0x04, self.sec) + pdu(oid, tag, req_id)), self.timeout)
        if raw is None:
            return None
        try:
            _, seq, _ = read_tlv(raw, 0)
            _, _v, i = read_tlv(seq, 0)
            _, _c, i = read_tlv(seq, i)
            _, body, _ = read_tlv(seq, i)
            return parse_pdu(body)
        except (ValueError, IndexError):
            return None

    def get(self, oid: str) -> Any:
        r = self._req(oid, GET)
        return None if r is None or r[1] in NOSUCH else decode_value(r[1], r[2])

    def _walk(self, base: str, raw: bool) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        cur, prefix = base, base + "."
        for _ in range(WALK_CAP):
            r = self._req(cur, GETNEXT)
            if r is None or not r[0].startswith(prefix) or r[1] in NOSUCH:
                break
            out[r[0][len(prefix):]] = bytes(r[2]) if raw else decode_value(r[1], r[2])
            cur = r[0]
        return out

    def walk(self, base: str) -> Dict[str, Any]:
        return self._walk(base, False)

    def walk_raw(self, base: str) -> Dict[str, bytes]:
        return self._walk(base, True)
