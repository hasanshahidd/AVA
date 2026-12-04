"""Flow export decoders: NetFlow v5, NetFlow v9 and IPFIX (template based) and sFlow v5 flow samples.

Pure functions over bytes (stdlib only). Every decoder returns a list of flows:
    {"src", "dst", "proto", "sport", "dport", "bytes", "packets", "if_in", "if_out"}
bytes / packets are already scaled by the sampling rate when the packet says it (v5 header, v9 / IPFIX
sampling fields inside the data record, sFlow sample rate).

ponytail: sampling rates sent only in v9 / IPFIX *options* templates are not applied (counts as exported);
IPv6 extension headers inside sFlow samples are not walked (ports stay 0 behind them).
"""
from __future__ import annotations

import ipaddress
import struct
from typing import Any, Dict, List, Optional, Tuple

Flow = Dict[str, Any]
Templates = Dict[Tuple[Any, ...], List[Tuple[Optional[int], int]]]   # (exporter, domain, template id) -> [(field, len)]

# IANA IPFIX / NetFlow v9 information elements we use
_FIELDS = {1: "bytes", 2: "packets", 4: "proto", 7: "sport", 8: "src", 10: "if_in", 11: "dport", 12: "dst", 14: "if_out",
           23: "out_bytes", 24: "out_packets", 27: "src", 28: "dst", 34: "rate", 85: "bytes", 86: "packets", 305: "rate"}
MAX_TEMPLATES = 4096           # per receiver: a misbehaving exporter cannot grow the cache forever


def version(data: bytes) -> Optional[str]:
    if len(data) >= 4 and data[:4] == b"\x00\x00\x00\x05":
        return "sflow"
    if len(data) >= 2:
        return {5: "v5", 9: "v9", 10: "ipfix"}.get(struct.unpack("!H", data[:2])[0])
    return None


def decode(data: bytes, exporter: str, templates: Templates) -> Tuple[str, List[Flow], int]:
    """Any supported format -> (format, flows, data records skipped for lack of a template). ValueError if not a flow packet."""
    v = version(data)
    if v == "v5":
        return v, decode_v5(data), 0
    if v == "sflow":
        return v, decode_sflow(data), 0
    if v in ("v9", "ipfix"):
        flows, skipped = decode_templated(data, exporter, templates)
        return v, flows, skipped
    raise ValueError("not a NetFlow / IPFIX / sFlow packet")


def _ip(b: bytes) -> Optional[str]:
    if len(b) == 4:
        return str(ipaddress.IPv4Address(b))
    if len(b) == 16:
        return str(ipaddress.IPv6Address(b))
    return None


# ─── NetFlow v5 ──────────────────────────────────────────────────────────────

def decode_v5(data: bytes) -> List[Flow]:
    if len(data) < 24:
        raise ValueError("NetFlow v5: short header")
    count, samp = struct.unpack("!H", data[2:4])[0], struct.unpack("!H", data[22:24])[0]
    if count > 30 or len(data) < 24 + 48 * count:
        raise ValueError("NetFlow v5: truncated")
    rate = (samp & 0x3FFF) or 1                       # top 2 bits: sampling mode
    out = []
    for i in range(count):
        src, dst, _nh, i_in, i_out, pkts, octs, _first, _last, sport, dport, _pad, _flags, proto = struct.unpack(
            "!4s4s4sHHIIIIHHBBB", data[24 + 48 * i: 24 + 48 * i + 39])
        out.append({"src": _ip(src), "dst": _ip(dst), "proto": proto, "sport": sport, "dport": dport,
                    "bytes": octs * rate, "packets": pkts * rate, "if_in": i_in, "if_out": i_out})
    return out


# ─── NetFlow v9 / IPFIX ──────────────────────────────────────────────────────

def _learn(body: bytes, key: Tuple[Any, ...], templates: Templates, ipfix: bool) -> None:
    pos = 0
    while pos + 4 <= len(body):
        tid, count = struct.unpack("!HH", body[pos:pos + 4])
        pos += 4
        if tid < 256:
            return                                     # padding
        if count == 0:                                  # IPFIX template withdrawal
            templates.pop((*key, tid), None)
            continue
        fields: List[Tuple[Optional[int], int]] = []
        for _ in range(count):
            if pos + 4 > len(body):
                return
            fid, ln = struct.unpack("!HH", body[pos:pos + 4])
            pos += 4
            if ipfix and fid & 0x8000:                  # enterprise-specific: skip its number, never decode it
                pos += 4
                fid = None
            fields.append((fid, ln))
        if (*key, tid) in templates or len(templates) < MAX_TEMPLATES:
            templates[(*key, tid)] = fields


def _flow(rec: Dict[str, bytes]) -> Optional[Flow]:
    src, dst = _ip(rec.get("src", b"")), _ip(rec.get("dst", b""))
    if not src or not dst:
        return None
    n = {k: int.from_bytes(v, "big") for k, v in rec.items() if k not in ("src", "dst")}
    rate = n.get("rate") or 1
    return {"src": src, "dst": dst, "proto": n.get("proto", 0), "sport": n.get("sport", 0), "dport": n.get("dport", 0),
            "bytes": (n.get("bytes") or n.get("out_bytes") or 0) * rate,
            "packets": (n.get("packets") or n.get("out_packets") or 0) * rate,
            "if_in": n.get("if_in"), "if_out": n.get("if_out")}


def _records(fields: List[Tuple[Optional[int], int]], body: bytes) -> List[Flow]:
    out, pos = [], 0
    while pos < len(body):
        rec, p = {}, pos
        try:
            for fid, ln in fields:
                if ln == 65535:                         # IPFIX variable length
                    ln = body[p]
                    p += 1
                    if ln == 255:
                        ln = struct.unpack("!H", body[p:p + 2])[0]
                        p += 2
                if p + ln > len(body):
                    raise IndexError
                name = _FIELDS.get(fid) if fid is not None else None
                if name:
                    rec[name] = body[p:p + ln]
                p += ln
        except (IndexError, struct.error):
            break                                       # the rest is set padding
        if p == pos:
            break
        pos = p
        f = _flow(rec)
        if f:
            out.append(f)
    return out


def decode_templated(data: bytes, exporter: str, templates: Templates) -> Tuple[List[Flow], int]:
    ver = struct.unpack("!H", data[:2])[0]
    ipfix = ver == 10
    if ipfix:
        if len(data) < 16:
            raise ValueError("IPFIX: short header")
        length, domain = struct.unpack("!H", data[2:4])[0], struct.unpack("!I", data[12:16])[0]
        data, pos, tpl_ids, opt_ids = data[:length], 16, (2,), (3,)
    else:
        if len(data) < 20:
            raise ValueError("NetFlow v9: short header")
        domain, pos, tpl_ids, opt_ids = struct.unpack("!I", data[16:20])[0], 20, (0,), (1,)
    key = (exporter, domain)
    flows: List[Flow] = []
    skipped = 0
    while pos + 4 <= len(data):
        sid, ln = struct.unpack("!HH", data[pos:pos + 4])
        if ln < 4 or pos + ln > len(data):
            break
        body = data[pos + 4: pos + ln]
        if sid in tpl_ids:
            _learn(body, key, templates, ipfix)
        elif sid >= 256 and sid not in opt_ids:
            fields = templates.get((*key, sid))
            if fields is None:
                skipped += 1                            # data before its template: exporters resend templates
            else:
                flows += _records(fields, body)
        pos += ln
    return flows, skipped


# ─── sFlow v5 ────────────────────────────────────────────────────────────────

def parse_ip(b: bytes) -> Optional[Flow]:
    """IPv4 / IPv6 header (+ TCP / UDP ports) -> {src, dst, proto, sport, dport}."""
    if not b:
        return None
    v = b[0] >> 4
    if v == 4 and len(b) >= 20:
        proto, src, dst, l4 = b[9], b[12:16], b[16:20], b[(b[0] & 0x0F) * 4:]
    elif v == 6 and len(b) >= 40:
        proto, src, dst, l4 = b[6], b[8:24], b[24:40], b[40:]
    else:
        return None
    sport = dport = 0
    if proto in (6, 17) and len(l4) >= 4:
        sport, dport = struct.unpack("!HH", l4[:4])
    return {"src": _ip(src), "dst": _ip(dst), "proto": proto, "sport": sport, "dport": dport}


def parse_ethernet(b: bytes) -> Optional[Flow]:
    if len(b) < 14:
        return None
    pos, etype = 12, struct.unpack("!H", b[12:14])[0]
    while etype in (0x8100, 0x88A8) and len(b) >= pos + 6:   # VLAN tags
        pos += 4
        etype = struct.unpack("!H", b[pos:pos + 2])[0]
    return parse_ip(b[pos + 2:]) if etype in (0x0800, 0x86DD) else None


def decode_sflow(data: bytes) -> List[Flow]:
    try:
        ver, atype = struct.unpack("!II", data[:8])
        if ver != 5:
            raise ValueError("sFlow: only version 5")
        pos = 8 + (4 if atype == 1 else 16)
        _sub, _seq, _up, n = struct.unpack("!IIII", data[pos:pos + 16])
        pos += 16
        flows: List[Flow] = []
        for _ in range(min(n, 1000)):
            fmt, ln = struct.unpack("!II", data[pos:pos + 8])
            body = data[pos + 8: pos + 8 + ln]
            pos += 8 + ln
            if fmt >> 12 or (fmt & 0xFFF) not in (1, 3):   # counter samples and vendor formats: not traffic
                continue
            if fmt == 1:
                _s, _src, rate, _pool, _drops, i_in, i_out, nrec = struct.unpack("!8I", body[:32])
                i_in, i_out, p = i_in & 0x3FFFFFFF, i_out & 0x3FFFFFFF, 32
            else:                                       # expanded flow sample
                _s, _st, _si, rate, _pool, _drops, _inf, i_in, _outf, i_out, nrec = struct.unpack("!11I", body[:44])
                p = 44
            for _ in range(min(nrec, 100)):
                rf, rl = struct.unpack("!II", body[p:p + 8])
                rb = body[p + 8: p + 8 + rl]
                p += 8 + rl
                if rf != 1 or len(rb) < 16:             # 1 = raw packet header
                    continue
                hproto, frame_len, _stripped, hlen = struct.unpack("!IIII", rb[:16])
                hdr = rb[16:16 + hlen]
                pk = parse_ethernet(hdr) if hproto == 1 else parse_ip(hdr) if hproto in (11, 12) else None
                if pk and pk["src"] and pk["dst"]:
                    rate = rate or 1
                    flows.append({**pk, "bytes": frame_len * rate, "packets": rate, "if_in": i_in, "if_out": i_out})
        return flows
    except struct.error:
        raise ValueError("sFlow: truncated") from None
