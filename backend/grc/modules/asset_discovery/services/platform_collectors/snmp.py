"""SNMPv2c / SNMPv3 (USM) deep-inventory collector — dependency-free (no pysnmp).

A discovered device that speaks SNMP (a router / switch / printer / UPS / NAS
that takes no host login) is inventoried here over read-only SNMPv2c. Same
contract as cisco.py:

  * Flat identity scalars at the top (hostname, vendor, model, os, uptime …)
    from the SNMPv2-MIB system group.
  * Deep sections wrapped by `collect_section` (interfaces = a GETNEXT walk of
    ifTable), so a denied/empty table degrades to a status section and never
    aborts the collect.
  * READ-ONLY. GET + GETNEXT only — never SET.
  * Raises RuntimeError on no-response so the connect records a clean failure.

The BER/DER + UDP primitives are REUSED from fingerprint.py (the discovery sweep
already hand-builds an SNMPv2c GET there) — ONE implementation, imported, not
copy-pasted. This module adds only what fingerprint lacks: arbitrary-OID encode/
decode, a generalized GET/GETNEXT PDU builder, typed value decoding, and the
ifTable walk.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import random
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import register, collect_section
# Reuse the sweep's hand-built SNMPv2c primitives — single implementation.
from ..fingerprint import (  # noqa: F401
    _ber_int, _tlv, _read_tlv, _udp_roundtrip, SNMP_PORT, _match_device,
)

_CAP = 256                 # per-table row cap (ifTable can be large)
_REQ_ID = 0x1A2B3C4D       # fixed request-id — fresh socket + immediate read per request

# SNMPv2-MIB system group (each .0 = the single scalar instance).
_SYS = {
    "descr":      "1.3.6.1.2.1.1.1.0",
    "object_id":  "1.3.6.1.2.1.1.2.0",
    "uptime":     "1.3.6.1.2.1.1.3.0",
    "contact":    "1.3.6.1.2.1.1.4.0",
    "name":       "1.3.6.1.2.1.1.5.0",
    "location":   "1.3.6.1.2.1.1.6.0",
    "if_number":  "1.3.6.1.2.1.2.1.0",
}
_IFTABLE = "1.3.6.1.2.1.2.2.1"      # ifTable entry; columns: ifDescr .2, ifType .3, ifOperStatus .8

# GET vs GETNEXT PDU tags.
_GET, _GETNEXT = 0xA0, 0xA1
# Varbind value exception tags (SNMPv2c) — "no value here".
_NOSUCH = (0x80, 0x81, 0x82)        # noSuchObject / noSuchInstance / endOfMibView

_IF_OPER = {1: "up", 2: "down", 3: "testing", 4: "unknown", 5: "dormant",
            6: "notPresent", 7: "lowerLayerDown"}
_IF_TYPE = {1: "other", 6: "ethernet", 24: "loopback", 53: "propVirtual",
            131: "tunnel", 135: "l2vlan", 136: "l3ipvlan", 161: "lag"}


# ── BER OID codec (the only piece fingerprint hardcodes; generalized here) ────
def _b128(n: int) -> bytes:
    """One OID sub-identifier, base-128 with high-bit continuation."""
    if n == 0:
        return b"\x00"
    out = bytearray([n & 0x7F])
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


def _encode_oid(oid: str) -> bytes:
    parts = [int(x) for x in oid.strip(".").split(".")]
    if len(parts) < 2:
        raise ValueError(f"bad OID {oid!r}")
    body = _b128(40 * parts[0] + parts[1])
    for arc in parts[2:]:
        body += _b128(arc)
    return body


def _decode_oid(data: bytes) -> str:
    if not data:
        return ""
    fb = data[0]
    vals: List[int] = [0, fb] if fb < 40 else ([1, fb - 40] if fb < 80 else [2, fb - 80])
    n = 0
    for b in data[1:]:
        n = (n << 7) | (b & 0x7F)
        if not (b & 0x80):
            vals.append(n)
            n = 0
    return ".".join(str(v) for v in vals)


def _decode_value(tag: int, val: bytes) -> Any:
    """Decode a varbind value by BER/SNMP tag to a Python scalar (or None)."""
    if tag in _NOSUCH or tag == 0x05:          # exception marker / NULL
        return None
    if tag == 0x02:                            # INTEGER (signed)
        return int.from_bytes(val, "big", signed=True) if val else 0
    if tag in (0x41, 0x42, 0x43, 0x46):        # Counter32 / Gauge32 / TimeTicks / Counter64
        return int.from_bytes(val, "big", signed=False) if val else 0
    if tag == 0x40 and len(val) == 4:          # IpAddress
        return ".".join(str(b) for b in val)
    if tag == 0x06:                            # OBJECT IDENTIFIER
        return _decode_oid(val)
    return val.decode("utf-8", "replace").strip() or None   # OCTET STRING / other


# ── one SNMPv2c request (GET or GETNEXT) over UDP ─────────────────────────────
def _pdu(oid: Optional[bytes], pdu_tag: int, req_id: int = _REQ_ID) -> bytes:
    """GET/GETNEXT PDU with one varbind (OID + NULL), or none when oid is None (v3 discovery)."""
    varbinds = _tlv(0x30, _tlv(0x06, oid) + _tlv(0x05, b"")) if oid is not None else b""
    return _tlv(pdu_tag,
                _tlv(0x02, _ber_int(req_id))
                + _tlv(0x02, b"\x00")                              # error-status
                + _tlv(0x02, b"\x00")                              # error-index
                + _tlv(0x30, varbinds))


def _build_pdu(oid: bytes, community: bytes, pdu_tag: int) -> bytes:
    """A single-varbind SNMPv2c request. Generalizes fingerprint._build_snmp_get
    (which hardcodes sysDescr + GET) to any OID and GET/GETNEXT."""
    version = _tlv(0x02, b"\x01")                                  # INTEGER 1 -> v2c
    return _tlv(0x30, version + _tlv(0x04, community) + _pdu(oid, pdu_tag))


def _parse_pdu(pdu: bytes) -> Optional[Tuple[str, int, bytes]]:
    """Response PDU body -> (oid, value_tag, value_bytes) of the first varbind; None on a PDU error."""
    j = 0
    _, _rid, j = _read_tlv(pdu, j)
    _, errst, j = _read_tlv(pdu, j)             # error-status
    _, _eidx, j = _read_tlv(pdu, j)
    _, vbs, j = _read_tlv(pdu, j)               # varbind list
    if errst and errst[0] != 0:                 # PDU-level error (e.g. authz / noSuchName)
        return None
    _, vb, _ = _read_tlv(vbs, 0)                # first varbind
    k = 0
    _, oid_ret, k = _read_tlv(vb, k)            # OID
    vtag, vval, k = _read_tlv(vb, k)            # value
    return _decode_oid(oid_ret), vtag, vval


def _request(host: str, port: int, community: "bytes | UsmSession", oid: str, timeout: float,
             pdu_tag: int) -> Optional[Tuple[str, int, bytes]]:
    """Send one GET/GETNEXT and return (returned_oid, value_tag, value_bytes),
    or None on no-reply / PDU error. v2c never raises. `community` may be a
    UsmSession (SNMPv3): then a definitive USM refusal (unknown user, wrong
    password) raises RuntimeError so the operator sees why."""
    if isinstance(community, UsmSession):
        return community.request(host, port, oid, timeout, pdu_tag)
    data = _udp_roundtrip(host, port, _build_pdu(_encode_oid(oid), community, pdu_tag), timeout)
    if data is None:
        return None
    try:
        _, seq, _ = _read_tlv(data, 0)          # outer SEQUENCE
        i = 0
        _, _v, i = _read_tlv(seq, i)            # version
        _, _c, i = _read_tlv(seq, i)            # community
        _, pdu, i = _read_tlv(seq, i)           # response PDU
        return _parse_pdu(pdu)
    except Exception:  # noqa: BLE001 — a malformed reply is a non-answer
        return None


# ── SNMPv3 USM (RFC 3412 message, RFC 3414 USM, RFC 3826 AES, RFC 7860 SHA-256) ──
# Read-only like v2c: the session only ever sends GET / GETNEXT (and an empty
# GET for engine-ID discovery). DES is not offered: it is broken and recent
# `cryptography` releases moved it to the "decrepit" module; use AES-128.
_AUTH = {"MD5": (hashlib.md5, 12), "SHA": (hashlib.sha1, 12), "SHA256": (hashlib.sha256, 24)}  # (hash, MAC bytes)
_REPORT = 0xA8
_USM_STATS = "1.3.6.1.6.3.15.1.1."
_USM_ERR = {"1.0": "unsupported security level", "2.0": "not in time window", "3.0": "unknown user name",
            "4.0": "unknown engine ID", "5.0": "wrong digest (check the auth protocol / password)",
            "6.0": "decryption error (check the privacy protocol / password)"}
_MAX_SIZE = 65507


def password_to_key(password: bytes, proto: str) -> bytes:
    """RFC 3414 A.2: hash 1 MiB of the repeated password (RFC 7860 for SHA-256)."""
    h = _AUTH[proto][0]
    return h((password * (1048576 // len(password) + 1))[:1048576]).digest()


def localize_key(ku: bytes, engine_id: bytes, proto: str) -> bytes:
    """RFC 3414 2.6: Kul = H(Ku || engineID || Ku)."""
    return _AUTH[proto][0](ku + engine_id + ku).digest()


def _aes_cfb(key: bytes, iv: bytes, data: bytes, encrypt: bool) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    c = Cipher(algorithms.AES(key[:16]), modes.CFB(iv))
    op = c.encryptor() if encrypt else c.decryptor()
    return op.update(data) + op.finalize()


def _hdr(data: bytes, i: int) -> Tuple[int, int, int]:
    """TLV at absolute offset i -> (tag, value_start, value_end). Offsets let us zero the MAC in place."""
    tag, n = data[i], data[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(data[i:i + k], "big")
        i += k
    if i + n > len(data):
        raise ValueError("truncated BER")
    return tag, i, i + n


def _int(b: bytes) -> int:
    return int.from_bytes(b, "big", signed=True) if b else 0


def v3_message(msg_id: int, flags: int, engine_id: bytes, boots: int, etime: int, user: bytes,
               auth_param: bytes, priv_param: bytes, msg_data: bytes) -> bytes:
    """SNMPv3Message: version 3, HeaderData, USM security parameters, scopedPDU (or encrypted OCTET STRING)."""
    usm = _tlv(0x30, _tlv(0x04, engine_id) + _tlv(0x02, _ber_int(boots)) + _tlv(0x02, _ber_int(etime))
               + _tlv(0x04, user) + _tlv(0x04, auth_param) + _tlv(0x04, priv_param))
    head = _tlv(0x30, _tlv(0x02, _ber_int(msg_id)) + _tlv(0x02, _ber_int(_MAX_SIZE))
                + _tlv(0x04, bytes([flags])) + _tlv(0x02, b"\x03"))      # securityModel 3 = USM
    return _tlv(0x30, _tlv(0x02, b"\x03") + head + _tlv(0x04, usm) + msg_data)


def v3_parse(raw: bytes) -> Dict[str, Any]:
    """Split an SNMPv3 message into its fields, keeping the MAC's absolute offsets (for verification)."""
    _, i, end = _hdr(raw, 0)
    _, a, i = _hdr(raw, i)                                      # msgVersion
    if _int(raw[a:i]) != 3:
        raise ValueError("not an SNMPv3 message")
    _, g, i = _hdr(raw, i)                                      # HeaderData
    _, a, b = _hdr(raw, g)
    msg_id = _int(raw[a:b])
    _, a, b = _hdr(raw, b)                                      # msgMaxSize
    _, a, b = _hdr(raw, b)
    flags = raw[a] if b > a else 0
    _, sp, i = _hdr(raw, i)                                     # msgSecurityParameters OCTET STRING
    _, j, _ = _hdr(raw, sp)                                     # UsmSecurityParameters SEQUENCE
    f = []
    for _ in range(6):
        _, a, j = _hdr(raw, j)
        f.append((a, j))
    val = lambda k: raw[f[k][0]:f[k][1]]   # noqa: E731
    return {"msg_id": msg_id, "flags": flags, "engine_id": val(0), "boots": _int(val(1)), "time": _int(val(2)),
            "user": val(3), "auth": f[4], "priv": val(5), "data": raw[i:end]}


def mac_ok(raw: bytes, auth_span: Tuple[int, int], key: bytes, proto: str) -> bool:
    """RFC 3414 6.3.2 / RFC 7860: HMAC over the whole message with the MAC field zeroed."""
    a, b = auth_span
    h, n = _AUTH[proto]
    if b - a != n:
        return False
    mac = hmac.new(key, raw[:a] + b"\x00" * n + raw[b:], h).digest()[:n]
    return hmac.compare_digest(mac, raw[a:b])


def scoped_pdu(context_engine: bytes, context_name: bytes, pdu: bytes) -> bytes:
    return _tlv(0x30, _tlv(0x04, context_engine) + _tlv(0x04, context_name) + pdu)


def norm_auth(v: Any) -> Optional[str]:
    p = str(v or "").upper().replace("-", "").replace("_", "")
    if p in ("", "NONE"):
        return None
    p = {"SHA1": "SHA", "SHA2": "SHA256"}.get(p, p)
    if p not in _AUTH:
        raise ValueError(f"unsupported SNMPv3 auth protocol {v!r} (use MD5, SHA or SHA256)")
    return p


def norm_priv(v: Any) -> Optional[str]:
    p = str(v or "").upper().replace("-", "")
    if p in ("", "NONE"):
        return None
    if p in ("AES", "AES128"):
        return "AES"
    raise ValueError(f"unsupported SNMPv3 privacy protocol {v!r} (AES-128 only; DES is not supported)")


class UsmSession:
    """SNMPv3 user (noAuthNoPriv / authNoPriv / authPriv), bound to one agent's engine after discovery."""

    def __init__(self, user: str, auth_proto: Any = None, auth_pass: str = "", priv_proto: Any = None,
                 priv_pass: str = "", context: str = ""):
        if not user:
            raise ValueError("SNMPv3 needs a user name")
        self.user = user.encode()
        self.context = (context or "").encode()
        self.auth = norm_auth(auth_proto or "SHA") if auth_pass else None     # no auth password = noAuthNoPriv
        self.priv = norm_priv(priv_proto)
        if self.priv and not self.auth:
            raise ValueError("SNMPv3 privacy requires authentication (authPriv)")
        for name, pw, on in (("auth", auth_pass, self.auth), ("privacy", priv_pass, self.priv)):
            if on and len(pw or "") < 8:
                raise ValueError(f"SNMPv3 {name} password must be at least 8 characters (RFC 3414)")
        # Ku is the slow 1 MiB hash: once per session, then localized per engine ID.
        self._ku_auth = password_to_key(auth_pass.encode(), self.auth) if self.auth else b""
        self._ku_priv = password_to_key(priv_pass.encode(), self.auth) if self.priv else b""
        self.engine_id, self.boots, self.time, self._t0 = b"", 0, 0, 0.0
        self.k_auth = self.k_priv = b""

    @property
    def flags(self) -> int:
        return (1 if self.auth else 0) | (2 if self.priv else 0) | 4       # | reportable

    def set_engine(self, engine_id: bytes, boots: int, etime: int) -> None:
        if engine_id != self.engine_id:
            self.engine_id = engine_id
            if self.auth:
                self.k_auth = localize_key(self._ku_auth, engine_id, self.auth)
            if self.priv:
                self.k_priv = localize_key(self._ku_priv, engine_id, self.auth)
        self.boots, self.time, self._t0 = boots, etime, time.monotonic()

    def now(self) -> int:
        return self.time + int(time.monotonic() - self._t0)

    def encode(self, pdu: bytes, msg_id: int) -> bytes:
        boots, etime = self.boots, self.now()
        data = scoped_pdu(self.engine_id, self.context, pdu)
        salt = b""
        if self.priv:   # RFC 3826 3.1.2.1: IV = engineBoots || engineTime || 64-bit salt
            salt = os.urandom(8)
            data = _tlv(0x04, _aes_cfb(self.k_priv, boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + salt, data, True))
        n = _AUTH[self.auth][1] if self.auth else 0
        args = (msg_id, self.flags, self.engine_id, boots, etime, self.user)
        msg = v3_message(*args, b"\x00" * n, salt, data)
        if not self.auth:
            return msg
        mac = hmac.new(self.k_auth, msg, _AUTH[self.auth][0]).digest()[:n]
        return v3_message(*args, mac, salt, data)          # same length, so identical layout with the MAC filled in

    def decode(self, raw: bytes) -> Optional[Dict[str, Any]]:
        """Verify + decrypt a reply. None = discard (bad MAC, foreign engine, undecryptable)."""
        m = v3_parse(raw)
        m["authed"] = bool(m["flags"] & 1)
        if m["authed"]:
            if not self.auth or m["engine_id"] != self.engine_id or not mac_ok(raw, m["auth"], self.k_auth, self.auth):
                return None
        data = m["data"]
        if m["flags"] & 2:
            if not self.priv or not m["flags"] & 1:
                return None
            _, a, b = _hdr(data, 0)
            iv = m["boots"].to_bytes(4, "big") + m["time"].to_bytes(4, "big") + m["priv"]
            data = _aes_cfb(self.k_priv, iv, data[a:b], False)
        t, a, _ = _hdr(data, 0)
        if t != 0x30:
            return None
        _, _ce, i = _read_tlv(data, a)
        _, _cn, i = _read_tlv(data, i)
        ptag, pdu, _ = _read_tlv(data, i)
        if ptag != _REPORT and ((self.auth and not m["authed"]) or (self.priv and not m["flags"] & 2)):
            return None            # data must be as protected as the request: never trust a downgraded reply
        return {**m, "pdu_tag": ptag, "pdu": pdu}

    def _send(self, host: str, port: int, oid: Optional[str], pdu_tag: int, timeout: float,
              discovery: bool = False) -> Optional[Dict[str, Any]]:
        msg_id, req_id = random.randint(1, 2 ** 31 - 1), random.randint(1, 2 ** 31 - 1)
        pdu = _pdu(_encode_oid(oid) if oid else None, pdu_tag, req_id)
        pkt = (v3_message(msg_id, 4, b"", 0, 0, b"", b"", b"", scoped_pdu(b"", b"", pdu)) if discovery
               else self.encode(pdu, msg_id))
        raw = _udp_roundtrip(host, port, pkt, timeout)
        if raw is None:
            return None
        try:
            m = v3_parse(raw) if discovery else self.decode(raw)
        except Exception:  # noqa: BLE001 — a malformed reply is a non-answer
            return None
        if not m or m["msg_id"] != msg_id:
            return None
        if not discovery and m["pdu_tag"] != _REPORT:
            _, rid, _ = _read_tlv(m["pdu"], 0)
            if int.from_bytes(rid, "big") != req_id:
                return None
        if not discovery and m.get("authed"):
            self.set_engine(m["engine_id"], m["boots"], m["time"])   # authenticated clock, matching msg: resync
        return m

    def discover(self, host: str, port: int, timeout: float) -> bool:
        """RFC 3414 4: an empty unauthenticated request makes the agent report its engine ID, boots and time."""
        m = self._send(host, port, None, _GET, timeout, discovery=True)
        if not m or not m["engine_id"]:
            return False
        self.set_engine(m["engine_id"], m["boots"], m["time"])
        return True

    def request(self, host: str, port: int, oid: str, timeout: float, pdu_tag: int) -> Optional[Tuple[str, int, bytes]]:
        if not self.engine_id and not self.discover(host, port, timeout):
            return None
        for _ in range(2):          # one retry after a notInTimeWindow report resynced boots / time
            m = self._send(host, port, oid, pdu_tag, timeout)
            if m is None:
                return None
            try:
                r = _parse_pdu(m["pdu"])
            except Exception:  # noqa: BLE001
                return None
            if m["pdu_tag"] != _REPORT:
                return r
            code = r[0][len(_USM_STATS):] if r and r[0].startswith(_USM_STATS) else ""
            if code == "2.0":
                if not m.get("authed"):
                    return None        # only an authenticated notInTimeWindow report may move the clock
                continue
            raise RuntimeError(f"SNMPv3: {_USM_ERR.get(code, 'agent refused the request')}")
        return None


def snmp_auth(creds: Dict[str, Any]) -> "bytes | UsmSession":
    """v2c community bytes, or a UsmSession when snmp_version == 'v3'. Raises ValueError on bad v3 settings."""
    if str(creds.get("snmp_version") or "v2c").lower() in ("v3", "3"):
        return UsmSession(creds.get("snmp_user") or "", creds.get("snmp_auth_proto"), creds.get("snmp_auth_pass") or "",
                          creds.get("snmp_priv_proto"), creds.get("snmp_priv_pass") or "", creds.get("snmp_context") or "")
    community = creds.get("snmp_community") or "public"
    return community.encode() if isinstance(community, str) else community


def _walk_column(host: str, port: int, community: bytes, base: str,
                 timeout: float, cap: int = _CAP) -> Dict[str, Any]:
    """GETNEXT-walk one ifTable column. Returns {row_index: decoded_value}.
    Stops at the end of the column subtree, endOfMibView, or the cap."""
    out: Dict[str, Any] = {}
    cur = base
    prefix = base + "."
    for _ in range(cap):
        r = _request(host, port, community, cur, timeout, _GETNEXT)
        if r is None:
            break
        ret_oid, vtag, vval = r
        if not ret_oid.startswith(prefix) or vtag in _NOSUCH:
            break                               # left the column / end of view
        out[ret_oid[len(prefix):]] = _decode_value(vtag, vval)
        cur = ret_oid
    return out


def _interfaces(host: str, port: int, community: bytes, timeout: float) -> Dict[str, Any]:
    """ifTable → [{index, descr, type, oper_status}]. Best-effort: an empty walk
    (agent restricts ifTable) returns an empty, still-DISCOVERED table."""
    descr = _walk_column(host, port, community, _IFTABLE + ".2", timeout)
    itype = _walk_column(host, port, community, _IFTABLE + ".3", timeout)
    oper = _walk_column(host, port, community, _IFTABLE + ".8", timeout)
    idxs = sorted(set(descr) | set(itype) | set(oper),
                  key=lambda x: int(x) if x.isdigit() else 1 << 30)
    rows = [{
        "index": i,
        "descr": descr.get(i),
        "type": _IF_TYPE.get(itype.get(i), itype.get(i)),
        "oper_status": _IF_OPER.get(oper.get(i), oper.get(i)),
    } for i in idxs[:_CAP]]
    return {"items": rows, "count": len(idxs)}


def _fmt_uptime(ticks: Optional[int]) -> Optional[str]:
    """TimeTicks (hundredths of a second) → 'Xd Yh Zm'."""
    if not isinstance(ticks, int) or ticks < 0:
        return None
    s = ticks // 100
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, _ = divmod(s, 60)
    return f"{d}d {h}h {m}m"


# ── the collector ─────────────────────────────────────────────────────────────
@register("snmp_v2c")
def collect_snmp(creds: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-inventory a device over read-only SNMP. Credential keys:
    snmp_host, snmp_port (default 161), snmp_community (default 'public');
    SNMPv3 when snmp_version == 'v3': snmp_user, snmp_auth_proto (MD5|SHA|SHA256),
    snmp_auth_pass, snmp_priv_proto (AES|none), snmp_priv_pass, snmp_context."""
    host = creds.get("snmp_host")
    if not host:
        raise RuntimeError("SNMP host is required")
    port = int(creds.get("snmp_port") or SNMP_PORT)
    try:
        community = snmp_auth(creds)   # bytes (v2c) or UsmSession (v3): _request dispatches on it
    except ValueError as exc:
        raise RuntimeError(f"SNMP: {exc}") from None
    timeout = float(creds.get("snmp_timeout") or 2.0)

    def _get(oid: str) -> Any:
        r = _request(host, port, community, oid, timeout, _GET)
        if r is None:
            return None
        _oid, vtag, vval = r
        return _decode_value(vtag, vval)

    # Reachability gate: probe the three most-answered scalars first. If NONE
    # reply, the agent is off, filtered, or the community is wrong — fail clean
    # (and cheap: don't fire the remaining GETs against a dead host).
    sys_descr = _get(_SYS["descr"])
    sys_name = _get(_SYS["name"])
    sys_oid = _get(_SYS["object_id"])
    if sys_descr is None and sys_name is None and sys_oid is None:
        raise RuntimeError("SNMP: no response — agent off or wrong community")

    uptime = _get(_SYS["uptime"])
    contact = _get(_SYS["contact"])
    location = _get(_SYS["location"])
    if_number = _get(_SYS["if_number"])

    descr_line = str(sys_descr).splitlines()[0].strip()[:255] if sys_descr else None
    _dtype, vendor = _match_device(str(sys_descr or ""))    # reuse fingerprint's signature table

    props: Dict[str, Any] = {
        "device_class": "network",
        "host": host,
        "port": port,
        "snmp_version": "v3" if isinstance(community, UsmSession) else "v2c",
        "hostname": sys_name,
        "vendor": vendor,
        "model": descr_line,
        "os": descr_line,
        "description": str(sys_descr)[:1000] if sys_descr else None,
        "sys_name": sys_name,
        "sys_object_id": sys_oid,
        "sys_contact": contact,
        "sys_location": location,
        "uptime": _fmt_uptime(uptime),
        "uptime_ticks": uptime,
        "if_number": if_number,
    }
    # Deep section: ifTable walk, status-wrapped so a denied/empty table never aborts.
    props["interfaces"] = collect_section(
        lambda: _interfaces(host, port, community, timeout))
    return props


def _demo() -> None:
    """Self-check: BER OID codec + value decoding. No network. Run: python -m ...snmp"""
    # sysDescr.0 must encode to the exact bytes fingerprint.py hardcodes.
    assert _encode_oid("1.3.6.1.2.1.1.1.0") == bytes([0x2B, 6, 1, 2, 1, 1, 1, 0])
    assert _decode_oid(bytes([0x2B, 6, 1, 2, 1, 1, 1, 0])) == "1.3.6.1.2.1.1.1.0"
    # Multi-byte sub-identifiers (>127) must round-trip.
    for oid in ("1.3.6.1.4.1.9.1.516", "1.3.6.1.4.1.8072.3.2.10", "1.3.6.1.2.1.2.2.1.2.2790"):
        assert _decode_oid(_encode_oid(oid)) == oid, oid
    assert _decode_value(0x02, b"\x2a") == 42                         # INTEGER
    assert _decode_value(0x43, b"\x00\x00\x27\x10") == 10000          # TimeTicks
    assert _decode_value(0x04, b"router-1") == "router-1"             # OCTET STRING
    assert _decode_value(0x40, bytes([192, 168, 1, 1])) == "192.168.1.1"  # IpAddress
    assert _decode_value(0x06, bytes([0x2B, 6, 1])) == "1.3.6.1"      # OID value
    assert _decode_value(0x81, b"") is None                          # noSuchInstance
    assert _fmt_uptime(360000) == "0d 1h 0m"                          # 360000 ticks = 1h
    # A GET PDU parses back to our OID + a NULL value.
    pkt = _build_pdu(_encode_oid(_SYS["descr"]), b"public", _GET)
    _, seq, _ = _read_tlv(pkt, 0)
    assert seq[:1] == b"\x02"                                        # starts with version INTEGER
    print("snmp._demo OK")


if __name__ == "__main__":
    _demo()
