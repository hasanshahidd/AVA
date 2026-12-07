"""Traffic analysis over the stored flow buckets: top talkers, traffic over time, per device / interface,
internal vs Internet, which assets use the Internet most, new external destinations. Read-only.

Addresses are labelled with the inventory asset that owns them. "Internet" = not RFC 1918 / unique-local and not
loopback / link-local / multicast (same rule as the network map).
"""
from __future__ import annotations

import ipaddress
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, case, cast, func, literal, not_, or_
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Session

from .store import ip_directory

PROTOCOLS = {1: "ICMP", 6: "TCP", 17: "UDP", 47: "GRE", 50: "ESP", 51: "AH", 58: "ICMPv6", 89: "OSPF", 132: "SCTP"}
PORTS = {20: "FTP data", 21: "FTP", 22: "SSH", 23: "Telnet", 25: "SMTP", 53: "DNS", 67: "DHCP", 69: "TFTP", 80: "HTTP",
         88: "Kerberos", 110: "POP3", 123: "NTP", 135: "RPC", 137: "NetBIOS", 139: "NetBIOS", 143: "IMAP", 161: "SNMP",
         162: "SNMP trap", 389: "LDAP", 443: "HTTPS", 445: "SMB", 465: "SMTPS", 500: "IKE", 514: "Syslog", 587: "SMTP submission",
         636: "LDAPS", 993: "IMAPS", 995: "POP3S", 1433: "SQL Server", 1521: "Oracle", 2055: "NetFlow", 3268: "Global catalog",
         3306: "MySQL", 3389: "RDP", 4500: "IPsec NAT-T", 5060: "SIP", 5432: "PostgreSQL", 5985: "WinRM", 5986: "WinRM (TLS)",
         6379: "Redis", 8080: "HTTP alt", 8443: "HTTPS alt", 9200: "Elasticsearch", 27017: "MongoDB",
         111: "RPC portmapper", 554: "Video stream (RTSP)", 631: "Printing (IPP)", 1194: "OpenVPN", 1812: "RADIUS",
         2049: "File share (NFS)", 3478: "Teams / Zoom calls (STUN)", 3479: "Teams / Zoom calls (STUN)",
         5004: "Video / voice (RTP)", 5222: "Chat (XMPP)", 5353: "mDNS", 8000: "HTTP alt", 8291: "MikroTik Winbox",
         8883: "MQTT (TLS)", 1883: "MQTT", 9100: "Printing (raw)", 51820: "WireGuard VPN", 1900: "SSDP / UPnP"}
# addresses that are NOT the Internet: private, unique-local, loopback, link-local, multicast, unspecified
_LOCAL = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16", "224.0.0.0/4", "0.0.0.0/8",
          "255.255.255.255/32", "fc00::/7", "::1/128", "fe80::/10", "ff00::/8", "::/128")
_LAN = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")


def _in(col, nets) -> Any:
    return or_(*[cast(col, INET).op("<<=")(cast(literal(n), INET)) for n in nets])


def _ext(col):
    return and_(col.isnot(None), not_(_in(col, _LOCAL)))


def _lan(col):
    return and_(col.isnot(None), _in(col, _LAN))


def app_name(proto: Optional[int], port: Optional[int]) -> str:
    p = PROTOCOLS.get(proto or -1, f"IP {proto}" if proto else "other")
    if port:
        return f"{PORTS[port]} ({p} {port})" if port in PORTS else f"{p} {port}"
    return p


def source(hours: int, db: Optional[Session] = None, tids: Optional[List[int]] = None):
    """(model, resolution) for a window: raw 5-minute buckets up to 24 h, then hourly, then daily rollups.
    Before the first rollup has run (new install) the raw buckets still answer."""
    from grc.models import NetFlowBucket, NetFlowRollup
    from grc.modules.netmon.rollup import has_rollups, pick
    res = pick(hours)
    if res != "raw" and db is not None and not has_rollups(db, NetFlowRollup, tids or [], res):
        res = "raw"
    return (NetFlowBucket if res == "raw" else NetFlowRollup), res


def query(db: Session, tids: List[int], hours: int = 24, exporter_id: Optional[int] = None, asset_id: Optional[int] = None,
          subnet: Optional[str] = None, now: Optional[datetime] = None):
    """The bucket rows matching the filters. ValueError on a bad subnet or an asset outside the workspace."""
    from grc.models import ITAsset
    from grc.modules.netmon.rollup import floor
    B, res = source(hours, db, tids)
    now = now or datetime.utcnow()
    since = now - timedelta(hours=hours)
    q = db.query(B).filter(B.tenant_id.in_(tids), B.ts >= (since if res == "raw" else floor(since, res)), B.ts <= now)
    if res != "raw":
        q = q.filter(B.res == res)
    if exporter_id:
        q = q.filter(B.exporter_asset_id == exporter_id)
    if asset_id:
        a = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id.in_(tids)).first()
        if a is None:
            raise ValueError("Asset not found")
        ips = sorted({str(x).split("/")[0].strip() for x in [a.ip_address, *(a.known_ips if isinstance(a.known_ips, list) else [])] if x})
        q = q.filter(or_(B.src_ip.in_(ips or ["-"]), B.dst_ip.in_(ips or ["-"])))
    if subnet:
        try:
            net = str(ipaddress.ip_network(subnet.strip(), strict=False))
        except ValueError:
            raise ValueError("Subnet must look like 10.1.2.0/24") from None
        q = q.filter(or_(_in(B.src_ip, [net]), _in(B.dst_ip, [net])))
    return q


def _top(q, cols, limit: int) -> List[Any]:
    B = cols[0].class_
    total = func.sum(B.bytes)
    return (q.with_entities(*cols, total.label("bytes"), func.sum(B.packets).label("packets"), func.sum(B.flows).label("flows"))
            .filter(*[c.isnot(None) for c in cols]).group_by(*cols).order_by(total.desc()).limit(limit).all())


def summary(db: Session, tids: List[int], hours: int = 24, exporter_id: Optional[int] = None, asset_id: Optional[int] = None,
            subnet: Optional[str] = None, limit: int = 10, now: Optional[datetime] = None) -> Dict[str, Any]:
    from grc.modules.netmon.rollup import LABELS
    B, res = source(hours, db, tids)
    q = query(db, tids, hours, exporter_id, asset_id, subnet, now)
    names = ip_directory(db, tids)

    def host(ip: Optional[str]) -> Dict[str, Any]:
        from grc.modules.network_map.service import _ip, is_outside
        return {"ip": ip, "asset": names.get(ip or ""), "internet": bool(ip) and is_outside(_ip(ip))}

    def vol(r) -> Dict[str, Any]:
        return {"bytes": float(r.bytes or 0), "packets": float(r.packets or 0), "flows": int(r.flows or 0)}

    b = B.bytes
    tot = q.with_entities(func.sum(b), func.sum(B.packets), func.sum(B.flows),
                          func.sum(case((and_(_lan(B.src_ip), _lan(B.dst_ip)), b), else_=0)),
                          func.sum(case((and_(_lan(B.src_ip), _ext(B.dst_ip)), b), else_=0)),
                          func.sum(case((and_(_ext(B.src_ip), _lan(B.dst_ip)), b), else_=0))).one()
    totals = {"bytes": float(tot[0] or 0), "packets": float(tot[1] or 0), "flows": int(tot[2] or 0),
              "internal": float(tot[3] or 0), "outbound": float(tot[4] or 0), "inbound": float(tot[5] or 0)}
    totals["other"] = max(0.0, totals["bytes"] - totals["internal"] - totals["outbound"] - totals["inbound"])
    internet = or_(_ext(B.src_ip), _ext(B.dst_ip))
    series = [{"ts": t.isoformat() + "Z", "bytes": float(v or 0), "internet": float(i or 0)}
              for t, v, i in q.with_entities(B.ts, func.sum(b), func.sum(case((internet, b), else_=0)))
              .group_by(B.ts).order_by(B.ts).all()]

    # the internal side of Internet traffic, both directions, per asset (an asset can own several addresses)
    talk: Dict[str, float] = {}
    for col, other in ((B.src_ip, B.dst_ip), (B.dst_ip, B.src_ip)):
        for ip, v in (q.with_entities(col, func.sum(b)).filter(_lan(col), _ext(other)).group_by(col)
                      .order_by(func.sum(b).desc()).limit(500).all()):
            talk[ip] = talk.get(ip, 0) + float(v or 0)
    per_asset: Dict[Any, Dict[str, Any]] = {}
    for ip, v in talk.items():
        a = names.get(ip)
        k = ("a", a["id"]) if a else ("ip", ip)
        cur = per_asset.setdefault(k, {"asset": a, "ips": [], "bytes": 0.0})
        cur["ips"].append(ip)
        cur["bytes"] += v
    internet_talkers = sorted(per_asset.values(), key=lambda x: -x["bytes"])[:limit]

    if_names = _if_names(db, tids)
    exp_names = {r["id"]: r["name"] for r in names.values()}

    def iface(aid, idx) -> Optional[str]:
        return if_names.get((aid, idx)) or (f"ifIndex {idx}" if idx else None)

    return {
        "hours": hours, "resolution": res, "resolution_label": LABELS[res], "totals": totals, "series": series,
        "by_source": [{**host(r.src_ip), **vol(r)} for r in _top(q, [B.src_ip], limit)],
        "by_destination": [{**host(r.dst_ip), **vol(r)} for r in _top(q, [B.dst_ip], limit)],
        "by_conversation": [{"src": host(r.src_ip), "dst": host(r.dst_ip), **vol(r)} for r in _top(q, [B.src_ip, B.dst_ip], limit)],
        "by_application": [{"protocol": r.protocol, "port": r.app_port, "name": app_name(r.protocol, r.app_port), **vol(r)}
                           for r in _top(q, [B.protocol, B.app_port], limit)],
        "by_protocol": [{"protocol": r.protocol, "name": PROTOCOLS.get(r.protocol, f"IP {r.protocol}"), **vol(r)}
                        for r in _top(q, [B.protocol], limit)],
        "by_device": [{"asset_id": r.exporter_asset_id, "name": exp_names.get(r.exporter_asset_id) or r.exporter_ip, "ip": r.exporter_ip, **vol(r)}
                      for r in _top(q, [B.exporter_asset_id, B.exporter_ip], limit)],
        "by_interface": sorted(
            [{"asset_id": r.exporter_asset_id, "device": exp_names.get(r.exporter_asset_id), "direction": "in", "if_index": r.if_in,
              "if_name": iface(r.exporter_asset_id, r.if_in), **vol(r)} for r in _top(q, [B.exporter_asset_id, B.if_in], limit)]
            + [{"asset_id": r.exporter_asset_id, "device": exp_names.get(r.exporter_asset_id), "direction": "out", "if_index": r.if_out,
                "if_name": iface(r.exporter_asset_id, r.if_out), **vol(r)} for r in _top(q, [B.exporter_asset_id, B.if_out], limit)],
            key=lambda x: -x["bytes"])[:limit],
        "internet_talkers": internet_talkers,
    }


def _if_names(db: Session, tids: List[int]) -> Dict[tuple, str]:
    """(asset id, ifIndex) -> port name from the interface poller's latest samples."""
    from grc.models import NetIfSample
    sub = (db.query(func.max(NetIfSample.id)).filter(NetIfSample.tenant_id.in_(tids), NetIfSample.asset_id.isnot(None),
                                                     NetIfSample.ts >= datetime.utcnow() - timedelta(days=2))
           .group_by(NetIfSample.asset_id, NetIfSample.if_index))
    return {(r.asset_id, r.if_index): r.if_name for r in db.query(NetIfSample.asset_id, NetIfSample.if_index, NetIfSample.if_name)
            .filter(NetIfSample.id.in_(sub.subquery().select())).all()}


def new_destinations(db: Session, tids: List[int], hours: int = 24, limit: int = 200) -> List[Dict[str, Any]]:
    from grc.models import NetFlowSeen
    from .store import LEARNING
    rows = (db.query(NetFlowSeen).filter(NetFlowSeen.tenant_id.in_(tids),
                                         NetFlowSeen.first_seen >= datetime.utcnow() - timedelta(hours=hours))
            .order_by(NetFlowSeen.first_seen.desc()).limit(limit).all())
    names = ip_directory(db, tids)
    started = dict(db.query(NetFlowSeen.src_ip, func.min(NetFlowSeen.first_seen)).filter(
        NetFlowSeen.tenant_id.in_(tids), NetFlowSeen.src_ip.in_({r.src_ip for r in rows} or {"-"})).group_by(NetFlowSeen.src_ip).all())
    return [{"src_ip": r.src_ip, "asset": names.get(r.src_ip), "dst_ip": r.dst_ip, "bytes": r.bytes,
             "first_seen": r.first_seen.isoformat() + "Z", "last_seen": r.last_seen.isoformat() + "Z",
             "learning": started.get(r.src_ip, r.first_seen) > r.first_seen - LEARNING} for r in rows]


def status(db: Session, tids: List[int]) -> Dict[str, Any]:
    from grc.models import NetFlowBucket as B
    from grc.modules.netmon.alarms import settings
    last = db.query(func.max(B.ts)).filter(B.tenant_id.in_(tids)).scalar()
    names = ip_directory(db, tids)
    exp_names = {r["id"]: r["name"] for r in names.values()}
    exporters = (db.query(B.exporter_asset_id, B.exporter_ip, func.max(B.ts)).filter(
        B.tenant_id.in_(tids), B.ts >= datetime.utcnow() - timedelta(days=1)).group_by(B.exporter_asset_id, B.exporter_ip).all())
    cfg = settings(db, tids[0])
    from grc.models import ITAsset
    proxies = dict(db.query(ITAsset.id, ITAsset.name).filter(ITAsset.tenant_id == tids[0],
                                                             ITAsset.id.in_(cfg.get("proxy_sources") or [-1])).all())
    return {"last_bucket": last.isoformat() + "Z" if last else None,
            "exporters": [{"asset_id": a, "name": exp_names.get(a) or ip, "ip": ip, "last": t.isoformat() + "Z"} for a, ip, t in exporters],
            "retention_days": int(cfg.get("flow_retention_days") or 7),
            "proxy_sources": [{"asset_id": i, "name": proxies.get(i)} for i in cfg.get("proxy_sources") or [] if i in proxies],
            "ports": {"netflow": 2055, "sflow": 6343}}
