"""Decode SNMP traps (v1 / v2c; v3 after netmon.snmpv3 verified it) and syslog lines (RFC 3164 / RFC 5424) into plain dicts.

Pure functions, no I/O: the receiver hands them raw UDP payloads. Reuses the BER helpers of the
inventory SNMP collector, so nothing new is installed.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from grc.modules.asset_discovery.services.platform_collectors.snmp import _decode_oid, _decode_value, _read_tlv, _tlv

SNMP_TRAP_OID = "1.3.6.1.6.3.1.1.4.1.0"      # varbind carrying the v2c trap's identity
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
IF_INDEX = "1.3.6.1.2.1.2.2.1.1"             # ifIndex column (linkDown / linkUp varbinds)
IF_DESCR = "1.3.6.1.2.1.2.2.1.2"
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"

# The six generic traps (SNMPv2-MIB snmpTraps), by v2c OID and by v1 generic-trap number.
GENERIC = {
    "1.3.6.1.6.3.1.1.5.1": "coldStart", "1.3.6.1.6.3.1.1.5.2": "warmStart",
    "1.3.6.1.6.3.1.1.5.3": "linkDown", "1.3.6.1.6.3.1.1.5.4": "linkUp",
    "1.3.6.1.6.3.1.1.5.5": "authenticationFailure", "1.3.6.1.6.3.1.1.5.6": "egpNeighborLoss",
}
_V1_GENERIC = {0: "1.3.6.1.6.3.1.1.5.1", 1: "1.3.6.1.6.3.1.1.5.2", 2: "1.3.6.1.6.3.1.1.5.3",
               3: "1.3.6.1.6.3.1.1.5.4", 4: "1.3.6.1.6.3.1.1.5.5", 5: "1.3.6.1.6.3.1.1.5.6"}
_TRAP_V1, _TRAP_V2, _INFORM = 0xA4, 0xA7, 0xA6


def _varbinds(blob: bytes) -> List[Tuple[str, Any]]:
    out, i = [], 0
    while i < len(blob):
        _, vb, i = _read_tlv(blob, i)
        _, oid, k = _read_tlv(vb, 0)
        tag, val, _ = _read_tlv(vb, k)
        out.append((_decode_oid(oid), _decode_value(tag, val)))
    return out


def parse_trap(raw: bytes) -> Optional[Dict[str, Any]]:
    """SNMP v1 / v2c trap (or inform) -> {version, community, trap_oid, name, varbinds, if_index, if_name}.
    None for anything else (v3, a GET, garbage). The community is returned so the caller can check it."""
    try:
        tag, msg, _ = _read_tlv(raw, 0)
        if tag != 0x30:
            return None
        _, ver, i = _read_tlv(msg, 0)
        version = int.from_bytes(ver, "big") if ver else 0
        if version not in (0, 1):                 # 0 = v1, 1 = v2c; v3 needs USM keys (not handled here)
            return None
        _, community, i = _read_tlv(msg, i)
        ptag, pdu, _ = _read_tlv(msg, i)
        if version == 0 and ptag == _TRAP_V1:
            _, ent, j = _read_tlv(pdu, 0)
            _, agent, j = _read_tlv(pdu, j)
            _, gen, j = _read_tlv(pdu, j)
            _, spec, j = _read_tlv(pdu, j)
            _, _ts, j = _read_tlv(pdu, j)
            _, vbs, _ = _read_tlv(pdu, j)
            g = int.from_bytes(gen, "big") if gen else 0
            s = int.from_bytes(spec, "big") if spec else 0
            enterprise = _decode_oid(ent)
            trap_oid = _V1_GENERIC.get(g) or f"{enterprise}.0.{s}"      # RFC 3584 v1 -> v2 mapping
            binds = _varbinds(vbs)
            agent_addr = ".".join(str(b) for b in agent) if len(agent) == 4 else None
        elif version == 1 and ptag in (_TRAP_V2, _INFORM):
            return trap_from_pdu(ptag, pdu, "v2c", community.decode("utf-8", "replace"))
        else:
            return None
    except (ValueError, IndexError):
        return None
    return _result(binds, trap_oid, agent_addr, "v1", community.decode("utf-8", "replace"), False)


def trap_from_pdu(ptag: int, pdu: bytes, version: str, community: str = "") -> Optional[Dict[str, Any]]:
    """A v2c / v3 SNMPv2-Trap or InformRequest PDU body -> the same dict as parse_trap (v3: after USM checks)."""
    if ptag not in (_TRAP_V2, _INFORM):
        return None
    try:
        _, _rid, j = _read_tlv(pdu, 0)
        _, _es, j = _read_tlv(pdu, j)
        _, _ei, j = _read_tlv(pdu, j)
        _, vbs, _ = _read_tlv(pdu, j)
        binds = _varbinds(vbs)
    except (ValueError, IndexError):
        return None
    trap_oid = next((str(v) for o, v in binds if o == SNMP_TRAP_OID), None)
    return _result(binds, trap_oid, None, version, community, ptag == _INFORM) if trap_oid else None


def _result(binds, trap_oid: str, agent_addr: Optional[str], version: str, community: str, inform: bool) -> Dict[str, Any]:
    if_index = next((int(v) for o, v in binds if o.startswith(IF_INDEX + ".") and isinstance(v, int)), None)
    if_name = next((str(v) for o, v in binds if (o.startswith(IF_NAME + ".") or o.startswith(IF_DESCR + ".")) and v), None)
    return {
        "version": version,
        "community": community,
        "trap_oid": trap_oid,
        "name": GENERIC.get(trap_oid, trap_oid),
        "agent_addr": agent_addr,
        "if_index": if_index,
        "if_name": if_name,
        "varbinds": [[o, v if isinstance(v, (int, str)) or v is None else str(v)] for o, v in binds
                     if o not in (SNMP_TRAP_OID, SYS_UPTIME)][:30],
        "inform": inform,
    }


def inform_ack(raw: bytes) -> Optional[bytes]:
    """The Response-PDU for a v2c InformRequest (same community, request-id and varbinds), else None."""
    try:
        _, msg, _ = _read_tlv(raw, 0)
        _, ver, i = _read_tlv(msg, 0)
        _, community, i = _read_tlv(msg, i)
        ptag, pdu, _ = _read_tlv(msg, i)
        if ver != b"\x01" or ptag != _INFORM:
            return None
        _, rid, j = _read_tlv(pdu, 0)
        _, _es, j = _read_tlv(pdu, j)
        _, _ei, j = _read_tlv(pdu, j)
        _, vbs, _ = _read_tlv(pdu, j)
    except (ValueError, IndexError):
        return None
    body = _tlv(0x02, rid) + _tlv(0x02, b"\x00") + _tlv(0x02, b"\x00") + _tlv(0x30, vbs)
    return _tlv(0x30, _tlv(0x02, b"\x01") + _tlv(0x04, community) + _tlv(0xA2, body))


# ─── syslog ──────────────────────────────────────────────────────────────────

SYSLOG_SEV = ["emergency", "alert", "critical", "error", "warning", "notice", "info", "debug"]
_PRI = re.compile(r"^<(\d{1,3})>")
_5424 = re.compile(r"^1 (\S+) (\S+) (\S+) (\S+) (\S+) (-|\[.*?\])\s?(.*)$", re.S)
_3164 = re.compile(r"^([A-Z][a-z]{2}\s+\d{1,2} \d{2}:\d{2}:\d{2}) (\S+) ([^:\[\s]+)(?:\[\d+\])?:\s?(.*)$", re.S)
# Cisco-style mnemonic, e.g. "%LINK-3-UPDOWN: Interface GigabitEthernet1/0/3, changed state to down"
_CISCO = re.compile(r"%([A-Z0-9_]+)-(\d)-([A-Z0-9_]+):\s*(.*)$", re.S)
_LINK_STATE = re.compile(r"Interface ([\w/.:-]+), changed state to (up|down|administratively down)", re.I)


def parse_syslog(raw: bytes) -> Optional[Dict[str, Any]]:
    """One syslog datagram -> {facility, severity (0-7), level, host, tag, message, link}. None if not syslog."""
    text = raw.decode("utf-8", "replace").strip().lstrip("﻿")
    m = _PRI.match(text)
    if not m or int(m.group(1)) > 191:
        return None
    pri = int(m.group(1))
    body = text[m.end():]
    host = tag = None
    msg = body
    m5 = _5424.match(body)
    if m5:
        host, tag, msg = m5.group(2), m5.group(3), m5.group(7)
    else:
        m3 = _3164.match(body)
        if m3:
            host, tag, msg = m3.group(2), m3.group(3), m3.group(4)
    sev = pri & 7
    out: Dict[str, Any] = {"facility": pri >> 3, "severity": sev, "level": SYSLOG_SEV[sev],
                           "host": None if host in (None, "-") else host,
                           "tag": None if tag in (None, "-") else tag, "message": (msg or "").strip()[:4000]}
    mc = _CISCO.search(body)      # in a 3164 header the mnemonic is the tag itself
    if mc:
        out["tag"] = f"{mc.group(1)}-{mc.group(2)}-{mc.group(3)}"
        out["severity"] = min(sev, int(mc.group(2)))     # the mnemonic carries the device's own severity
        out["level"] = SYSLOG_SEV[out["severity"]]
    ml = _LINK_STATE.search(msg or "")
    if ml and "LINEPROTO" not in (out["tag"] or ""):       # LINK-3-UPDOWN, not the duplicate line-protocol message
        out["link"] = {"if_name": ml.group(1), "up": ml.group(2).lower() == "up"}
    return out
