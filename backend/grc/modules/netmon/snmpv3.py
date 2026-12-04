"""SNMPv3 (USM) notifications for the trap receiver: verify + decrypt v3 TRAPs and INFORMs, answer engine discovery.

- TRAP: sent with the device's own (authoritative) engine ID. Keys are localized with that engine ID and cached; the
  device's boots / time are learnt from the first authenticated trap and later traps must fall in the 150 s window.
- INFORM: the receiver is authoritative. The device first discovers our engine ID (we answer with a Report), then
  sends the inform localized with our engine ID; we answer with a Response PDU so it stops retrying.
- Credentials: the device's SNMP login in DB & Device Health (v3 user, MD5 / SHA / SHA-256, AES-128), read by the
  receiver's directory. Nothing is stored; keys live in this process only.

Reuses the inventory collector's USM primitives (v3_parse, mac_ok, localize_key, password_to_key, _aes_cfb).
ponytail: our engine boots = wall-clock tens of seconds at start (always grows across restarts, no state file).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import socket
import time
from typing import Any, Dict, List, Optional, Tuple

from grc.modules.asset_discovery.services.platform_collectors.snmp import (
    _AUTH, _aes_cfb, _ber_int, _hdr, _read_tlv, _tlv, localize_key, mac_ok, norm_auth, norm_priv, password_to_key,
    scoped_pdu, v3_message, v3_parse,
)

WINDOW = 150                       # RFC 3414 time window, seconds
REPORT, RESPONSE = 0xA8, 0xA2
TRAP_V2, INFORM = 0xA7, 0xA6
_STATS = "1.3.6.1.6.3.15.1.1."     # usmStats: 2 notInTimeWindows, 4 unknownEngineIDs


def _our_engine() -> bytes:
    env = os.environ.get("NETMON_ENGINE_ID", "").strip()
    if env:
        return bytes.fromhex(env[2:] if env.lower().startswith("0x") else env)
    return b"\x80\x00\x00\x00\x04" + b"caiva-" + socket.gethostname().encode()[:20]   # RFC 3411 text format


class V3:
    """Per-process v3 state: our engine, localized key cache, the learnt clock of each sending engine."""

    def __init__(self, engine_id: Optional[bytes] = None, boots: Optional[int] = None):
        self.engine = engine_id or _our_engine()
        self.boots = boots if boots is not None else int(time.time()) // 10
        self._t0 = time.monotonic()
        self._ku: Dict[Tuple[str, str], bytes] = {}
        self._kul: Dict[Tuple[str, str, bytes], bytes] = {}
        self.clocks: Dict[bytes, Tuple[int, int, float]] = {}      # engine -> (boots, time, local monotonic)
        self.reports = 0

    def now(self) -> int:
        return int(time.monotonic() - self._t0)

    def key(self, password: str, proto: str, engine: bytes) -> bytes:
        pw = hashlib.sha256(password.encode()).hexdigest()          # cache key without keeping the password itself
        ku = self._ku.get((proto, pw))
        if ku is None:
            ku = self._ku[(proto, pw)] = password_to_key(password.encode(), proto)
        k = self._kul.get((proto, pw, engine))
        if k is None:
            k = self._kul[(proto, pw, engine)] = localize_key(ku, engine, proto)
        return k

    # ─── replies ─────────────────────────────────────────────────────────────
    def _encode(self, msg_id: int, user: Dict[str, Any], body: bytes, ctx_name: bytes, auth: bool, priv: bool) -> bytes:
        boots, etime = self.boots, self.now()
        data, salt = scoped_pdu(self.engine, ctx_name, body), b""
        if priv:
            salt = os.urandom(8)
            data = _tlv(0x04, _aes_cfb(self.key(user["priv_pass"], user["auth"], self.engine),
                                       boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + salt, data, True))
        n = _AUTH[user["auth"]][1] if auth else 0
        args = (msg_id, (1 if auth else 0) | (2 if priv else 0), self.engine, boots, etime, user["user"].encode() if auth else b"")
        msg = v3_message(*args, b"\x00" * n, salt, data)
        if auth:
            mac = hmac.new(self.key(user["auth_pass"], user["auth"], self.engine), msg, _AUTH[user["auth"]][0]).digest()[:n]
            msg = v3_message(*args, mac, salt, data)
        return msg

    def _report(self, msg_id: int, req_id: bytes, stat: str, user: Optional[Dict[str, Any]] = None) -> bytes:
        self.reports += 1
        vb = _tlv(0x30, _tlv(0x30, _tlv(0x06, _oid(_STATS + stat + ".0")) + _tlv(0x41, _ber_int(self.reports))))
        pdu = _tlv(REPORT, _tlv(0x02, req_id) + _tlv(0x02, b"\x00") + _tlv(0x02, b"\x00") + vb)
        return self._encode(msg_id, user or {}, pdu, b"", auth=user is not None, priv=False)

    # ─── one message ─────────────────────────────────────────────────────────
    def handle(self, raw: bytes, users: List[Dict[str, Any]]) -> Tuple[Optional[Tuple[int, bytes]], str, Optional[bytes]]:
        """-> ((pdu tag, pdu body) | None, outcome, bytes to send back | None).
        Outcomes: ok | discovery | bad | v3_unknown_user | v3_bad_auth | v3_time_window | v3_decrypt."""
        try:
            m = v3_parse(raw)
        except (ValueError, IndexError):
            return None, "bad", None
        flags, engine = m["flags"], m["engine_id"]
        inform_side = engine == self.engine
        if not engine or (not m["user"] and flags & 4):              # engine ID discovery (RFC 3414 4)
            try:
                rid = _request_id_plain(m["data"])
            except (ValueError, IndexError):
                return None, "bad", None
            return None, "discovery", self._report(m["msg_id"], rid, "4")
        user = next((u for u in users if u["user"].encode() == m["user"]), None)
        if user is None:
            return None, "v3_unknown_user", None
        if bool(flags & 1) != bool(user["auth"]) or (flags & 2 and not user["priv"]) or (user["priv"] and not flags & 2):
            return None, "v3_bad_auth", None                          # security level must match the stored login
        if user["auth"] and not mac_ok(raw, m["auth"], self.key(user["auth_pass"], user["auth"], engine), user["auth"]):
            return None, "v3_bad_auth", None
        boots, etime = m["boots"], m["time"]
        if user["auth"]:
            if inform_side:
                if boots != self.boots or abs(etime - self.now()) > WINDOW:
                    try:   # authenticated notInTimeWindow report: the sender resyncs and retries
                        rid = _request_id(self, m, user)
                    except Exception:  # noqa: BLE001
                        return None, "v3_time_window", None
                    return None, "v3_time_window", self._report(m["msg_id"], rid, "2", user)
            else:
                c = self.clocks.get(engine)
                if c is not None:
                    est = c[1] + (time.monotonic() - c[2])
                    if boots < c[0] or (boots == c[0] and abs(etime - est) > WINDOW):
                        return None, "v3_time_window", None
                self.clocks[engine] = (boots, etime, time.monotonic())
        try:
            ptag, body, ctx = _scoped(self, m, user)
        except Exception:  # noqa: BLE001 - wrong privacy password or garbage
            return None, "v3_decrypt", None
        if ptag not in (TRAP_V2, INFORM):     # encrypted: garbage after a wrong privacy key; plain: not a notification
            return None, "v3_decrypt" if m["flags"] & 2 else "bad", None
        reply = None
        if ptag == INFORM:
            reply = self._encode(m["msg_id"], user, _response(body), ctx, auth=bool(user["auth"]), priv=bool(user["priv"]))
        return (ptag, body), "ok", reply


def users_from_creds(creds: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A DB & Device Health SNMP login -> the v3 user the receiver accepts, or None (v2c / incomplete)."""
    if str(creds.get("snmp_version") or "").lower() not in ("v3", "3") or not creds.get("snmp_user"):
        return None
    try:
        auth = norm_auth(creds.get("snmp_auth_proto") or "SHA") if creds.get("snmp_auth_pass") else None
        priv = norm_priv(creds.get("snmp_priv_proto")) if auth else None
    except ValueError:
        return None
    return {"user": str(creds["snmp_user"]), "auth": auth, "auth_pass": str(creds.get("snmp_auth_pass") or ""),
            "priv": priv, "priv_pass": str(creds.get("snmp_priv_pass") or "")}


# ─── helpers ─────────────────────────────────────────────────────────────────

def _oid(oid: str) -> bytes:
    from grc.modules.asset_discovery.services.platform_collectors.snmp import _encode_oid
    return _encode_oid(oid)


def _plain_pdu(data: bytes) -> Tuple[int, bytes, bytes]:
    """Unencrypted scopedPDU TLV -> (pdu tag, pdu body, context name)."""
    t, a, _ = _hdr(data, 0)
    if t != 0x30:
        raise ValueError("not a scopedPDU")
    _, _ce, i = _read_tlv(data, a)
    _, cn, i = _read_tlv(data, i)
    ptag, body, _ = _read_tlv(data, i)
    return ptag, body, cn


def _request_id_plain(data: bytes) -> bytes:
    _t, body, _cn = _plain_pdu(data)
    return _read_tlv(body, 0)[1]


def _scoped(v3: V3, m: Dict[str, Any], user: Dict[str, Any]) -> Tuple[int, bytes, bytes]:
    data = m["data"]
    if m["flags"] & 2:
        _, a, b = _hdr(data, 0)
        iv = m["boots"].to_bytes(4, "big") + m["time"].to_bytes(4, "big") + m["priv"]
        data = _aes_cfb(v3.key(user["priv_pass"], user["auth"], m["engine_id"]), iv, data[a:b], False)
    return _plain_pdu(data)


def _request_id(v3: V3, m: Dict[str, Any], user: Dict[str, Any]) -> bytes:
    _t, body, _cn = _scoped(v3, m, user)
    return _read_tlv(body, 0)[1]


def _response(body: bytes) -> bytes:
    """INFORM body -> Response-PDU with the same request-id and varbinds, no error."""
    _, rid, j = _read_tlv(body, 0)
    _, _es, j = _read_tlv(body, j)
    _, _ei, j = _read_tlv(body, j)
    _, vbs, _ = _read_tlv(body, j)
    return _tlv(RESPONSE, _tlv(0x02, rid) + _tlv(0x02, b"\x00") + _tlv(0x02, b"\x00") + _tlv(0x30, vbs))
