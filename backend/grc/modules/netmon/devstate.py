"""Per-device SNMP state beyond interfaces, read by the poller with the device's vendor driver:

- CPU / memory every poll -> "cpu" / "memory" alarms when over the threshold two polls in a row;
- UPS (APC PowerNet / UPS-MIB) on battery -> "ups" alarm; printer toner low / paper empty (Printer-MIB) -> "supplies" info alarms;
- wireless every poll: AP list + client counts from a controller (Cisco AIRESPACE, Aruba WLSX) or the AP itself
  (UniFi) -> "ap_down" alarm per access point;
- hourly: VLANs (Q-BRIDGE / Cisco VTP) with the ports carrying them, STP root / blocked ports (BRIDGE-MIB) and
  routing next hops (IP-FORWARD-MIB) -> extra measured link evidence on the network map.

Read-only GET / GETNEXT. Binary values (port bitmaps, bridge ids) are read raw, the shared client decodes text.
ponytail: BRIDGE-MIB on Cisco PVST answers for VLAN 1 only (per-VLAN needs community@vlan indexing).
"""
from __future__ import annotations

import ipaddress
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import alarms, drivers

SYS_DESCR, SYS_OID = "1.3.6.1.2.1.1.1.0", "1.3.6.1.2.1.1.2.0"
BASE_PORT_IF = "1.3.6.1.2.1.17.1.4.1.2"            # dot1dBasePortIfIndex: bridge port -> ifIndex
BRIDGE_ADDR = "1.3.6.1.2.1.17.1.1"                 # dot1dBaseBridgeAddress (.0)
STP_ROOT, STP_ROOT_PORT = "1.3.6.1.2.1.17.2.5", "1.3.6.1.2.1.17.2.7"
STP_PORT_STATE, STP_PORT_DBRIDGE = "1.3.6.1.2.1.17.2.15.1.3", "1.3.6.1.2.1.17.2.15.1.8"
Q_VLAN_NAME = "1.3.6.1.2.1.17.7.1.4.3.1.1"         # dot1qVlanStaticName (index vid)
Q_VLAN_EGRESS = "1.3.6.1.2.1.17.7.1.4.2.1.4"       # dot1qVlanCurrentEgressPorts (index timeMark.vid) bitmap of bridge ports
Q_PVID = "1.3.6.1.2.1.17.7.1.5.1.1.1"              # dot1qPvid (index bridge port)
VTP_NAME = "1.3.6.1.4.1.9.9.46.1.3.1.1.4"          # vtpVlanName (index domain.vid)
VM_VLAN = "1.3.6.1.4.1.9.9.68.1.2.2.1.2"           # vmVlan: access VLAN per ifIndex
TRUNK_STATUS = "1.3.6.1.4.1.9.9.46.1.6.1.1.14"     # vlanTrunkPortDynamicStatus 1 = trunking
TRUNK_VLANS = "1.3.6.1.4.1.9.9.46.1.6.1.1.4"       # vlanTrunkPortVlansEnabled bitmap, VLANs 0..1023
CIDR_ROUTE_IF = "1.3.6.1.2.1.4.24.4.1.5"           # ipCidrRouteIfIndex (index dest.mask.tos.nexthop)
INET_ROUTE_IF = "1.3.6.1.2.1.4.24.7.1.7"           # inetCidrRouteIfIndex
ROUTE_NEXT_HOP, ROUTE_IF = "1.3.6.1.2.1.4.21.1.7", "1.3.6.1.2.1.4.21.1.2"   # RFC 1213 ipRouteTable
BSN_AP = "1.3.6.1.4.1.14179.2.2.1.1"               # AIRESPACE bsnAPTable: .3 name .6 status (1 associated) .19 ip
BSN_AP_USERS = "1.3.6.1.4.1.14179.2.2.2.1.15"      # bsnAPIfNoOfUsers (index apmac.slot)
ARUBA_AP = "1.3.6.1.4.1.14823.2.2.1.5.2.1.4.1"     # WLSX wlsxWlanAPTable: .2 ip .3 name .19 status (1 up)
ARUBA_RADIO_CLIENTS = "1.3.6.1.4.1.14823.2.2.1.5.2.1.5.1.7"   # wlanAPRadioNumAssociatedClients (index apmac.radio)
UNIFI_VAP_STATIONS = "1.3.6.1.4.1.41112.1.6.1.2.1.8"          # unifiVapNumStations: clients on this AP
TOPOLOGY_EVERY = timedelta(hours=1)
AP_FORGET = timedelta(hours=24)                    # an AP gone from the controller list is "down" this long, then dropped
MAX_ROUTES = 200


# ─── raw reads ───────────────────────────────────────────────────────────────

def walk_raw(c, base: str) -> Dict[str, bytes]:
    """Column walk returning value bytes (bitmaps, MACs). Clients without raw access fall back to walk()."""
    if hasattr(c, "walk_raw"):
        return c.walk_raw(base)
    s = getattr(c, "_s", None)
    if s is None:
        return {k: v if isinstance(v, (bytes, bytearray)) else str(v).encode("latin-1", "replace")
                for k, v in c.walk(base).items() if v is not None}
    from grc.modules.db_health.snmp_checks import WALK_CAP
    out: Dict[str, bytes] = {}
    cur, prefix = base, base + "."
    for _ in range(WALK_CAP):
        r = s._request(c.host, c.port, c.community, cur, c.timeout, s._GETNEXT)
        if r is None or not r[0].startswith(prefix) or r[1] in s._NOSUCH:
            break
        out[r[0][len(prefix):]] = bytes(r[2])
        cur = r[0]
    return out


def mac(b: Optional[bytes]) -> Optional[str]:
    """6-byte MAC, or the MAC part of an 8-byte bridge id (2-byte priority first)."""
    if not b or len(b) not in (6, 8):
        return None
    return ":".join(f"{x:02x}" for x in b[-6:])


def bitmap(b: Optional[bytes], first: int = 1) -> List[int]:
    """Set bits of an SNMP PortList / VLAN bitmap, most significant bit first, numbered from `first`."""
    return [i * 8 + j + first for i, byte in enumerate(b or b"") for j in range(8) if byte & (0x80 >> j)]


def _int(v) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) else (int(v) if str(v or "").isdigit() else None)


# ─── VLANs ───────────────────────────────────────────────────────────────────

def read_vlans(c, names: Dict[int, str]) -> Tuple[List[Dict[str, Any]], Dict[str, List[int]]]:
    """([{id, name}], {if_name: [vlan ids carried]}) from Q-BRIDGE, else Cisco VTP / VMVLAN / trunk tables."""
    bp_if = {int(k): _int(v) for k, v in c.walk(BASE_PORT_IF).items() if str(k).isdigit()}
    port_name = lambda bp: names.get(bp_if.get(bp) or -1) or (f"port {bp}" if bp else None)   # noqa: E731
    vlans: Dict[int, str] = {}
    carry: Dict[str, set] = {}
    for idx, name in c.walk(Q_VLAN_NAME).items():
        if str(idx).isdigit():
            vlans[int(idx)] = str(name or "")
    for idx, bits in walk_raw(c, Q_VLAN_EGRESS).items():
        vid = _int(str(idx).split(".")[-1])
        if vid is None:
            continue
        vlans.setdefault(vid, "")
        for bp in bitmap(bits):
            if port_name(bp):
                carry.setdefault(port_name(bp), set()).add(vid)
    for bp, vid in c.walk(Q_PVID).items():
        if str(bp).isdigit() and _int(vid) and port_name(int(bp)):
            vlans.setdefault(_int(vid), "")
            carry.setdefault(port_name(int(bp)), set()).add(_int(vid))
    if not vlans:     # Cisco without Q-BRIDGE
        for idx, name in c.walk(VTP_NAME).items():
            vid = _int(str(idx).split(".")[-1])
            if vid is not None and not 1002 <= vid <= 1005:      # FDDI / Token Ring defaults
                vlans[vid] = str(name or "")
        for ifx, vid in c.walk(VM_VLAN).items():
            if str(ifx).isdigit() and _int(vid) and names.get(int(ifx)):
                carry.setdefault(names[int(ifx)], set()).add(_int(vid))
        trunk_bits = walk_raw(c, TRUNK_VLANS)
        for ifx, st in c.walk(TRUNK_STATUS).items():
            if _int(st) == 1 and str(ifx).isdigit() and names.get(int(ifx)):
                on = set(bitmap(trunk_bits.get(ifx), first=0)) & set(vlans)
                carry.setdefault(names[int(ifx)], set()).update(on or set(vlans))
    out = [{"id": v, "name": vlans[v] or f"VLAN {v}"} for v in sorted(vlans)]
    return out, {p: sorted(v) for p, v in sorted(carry.items())}


# ─── STP ─────────────────────────────────────────────────────────────────────

def read_stp(c, names: Dict[int, str]) -> Dict[str, Any]:
    bridge = mac(next(iter(walk_raw(c, BRIDGE_ADDR).values()), None))
    root = mac(next(iter(walk_raw(c, STP_ROOT).values()), None))
    if not bridge or not root:
        return {}
    bp_if = {int(k): _int(v) for k, v in c.walk(BASE_PORT_IF).items() if str(k).isdigit()}
    pname = lambda bp: names.get(bp_if.get(bp) or -1) or f"port {bp}"    # noqa: E731
    rp = _int(next(iter(c.walk(STP_ROOT_PORT).values()), None)) or 0
    states = c.walk(STP_PORT_STATE)
    blocked = [pname(int(bp)) for bp, s in states.items() if str(bp).isdigit() and _int(s) == 2]
    upstream = mac(walk_raw(c, STP_PORT_DBRIDGE).get(str(rp))) if rp else None
    return {"bridge": bridge, "root": root, "is_root": bridge == root or not rp,
            "root_port": pname(rp) if rp else None, "upstream": upstream, "blocked": sorted(blocked)[:200]}


# ─── routes ──────────────────────────────────────────────────────────────────

def _inet_nh(idx: str) -> Optional[str]:
    """IPv4 next hop out of an inetCidrRouteTable index:
    destType.destLen.dest(n).pfxLen.policyLen.policy(k).nhType.nhLen.nh(m)."""
    p = [int(x) for x in idx.split(".") if x.isdigit()]
    try:
        i = 1
        n = p[i]; i += 1 + n + 1            # dest length, dest, prefix length  # noqa: E702
        k = p[i]; i += 1 + k                # policy OID length, policy  # noqa: E702
        nh_type, m = p[i], p[i + 1]
        nh = p[i + 2:i + 2 + m]
    except IndexError:
        return None
    return ".".join(map(str, nh)) if nh_type == 1 and m == 4 and len(nh) == 4 else None


def read_routes(c, names: Dict[int, str]) -> List[Dict[str, Any]]:
    """Distinct next hops (not 0.0.0.0 / directly connected) with the egress interface."""
    hops: Dict[str, Optional[str]] = {}
    for idx, ifx in c.walk(CIDR_ROUTE_IF).items():
        p = str(idx).split(".")
        if len(p) == 13:
            hops.setdefault(".".join(p[9:13]), names.get(_int(ifx) or -1))
    if not hops:
        for idx, ifx in c.walk(INET_ROUTE_IF).items():
            nh = _inet_nh(str(idx))
            if nh:
                hops.setdefault(nh, names.get(_int(ifx) or -1))
    if not hops:
        ifs = c.walk(ROUTE_IF)
        for dest, nh in c.walk(ROUTE_NEXT_HOP).items():
            if nh:
                hops.setdefault(str(nh), names.get(_int(ifs.get(dest)) or -1))
    out = []
    for nh, ifn in hops.items():
        try:
            ip = ipaddress.ip_address(nh)
        except ValueError:
            continue
        if not (ip.is_unspecified or ip.is_loopback):
            out.append({"next_hop": nh, "if_name": ifn})
    return sorted(out, key=lambda r: ipaddress.ip_address(r["next_hop"]))[:MAX_ROUTES]


# ─── wireless ────────────────────────────────────────────────────────────────

def _mac_idx(idx: str, n: int = 6) -> str:
    return ".".join(str(idx).split(".")[:n])


def read_wireless(c) -> Dict[str, Any]:
    """{role: controller|ap, clients, aps: [{name, up, clients, ip}]} or {} for a non-wireless device."""
    def sums(base: str) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for idx, v in c.walk(base).items():
            if _int(v) is not None:
                out[_mac_idx(idx)] = out.get(_mac_idx(idx), 0) + _int(v)
        return out

    for table, name_col, status_col, ip_col, users in ((BSN_AP, ".3", ".6", ".19", BSN_AP_USERS),
                                                       (ARUBA_AP, ".3", ".19", ".2", ARUBA_RADIO_CLIENTS)):
        apn = c.walk(table + name_col)
        if apn:
            st, ips, cl = c.walk(table + status_col), c.walk(table + ip_col), sums(users)
            aps = [{"name": str(n), "up": _int(st.get(i)) == 1, "clients": cl.get(_mac_idx(i), 0),
                    "ip": str(ips[i]) if ips.get(i) else None} for i, n in apn.items() if n]
            return {"role": "controller", "clients": sum(a["clients"] for a in aps), "aps": aps}
    st = [_int(v) for v in c.walk(UNIFI_VAP_STATIONS).values()]
    if any(v is not None for v in st):
        return {"role": "ap", "clients": sum(v for v in st if v is not None), "aps": []}
    return {}


# ─── UPS / printers ──────────────────────────────────────────────────────────

def _scalar(c, oid: str) -> Optional[int]:
    rows = c.walk(oid)
    return _int(rows.get("0", next(iter(rows.values()), None))) if rows else None


def read_ups(c) -> Dict[str, Any]:
    """{on_battery, low, charge %, minutes left} from APC PowerNet, else the standard UPS-MIB; {} if neither answers."""
    A, S = drivers.UPS_APC, drivers.UPS_STD
    out = _scalar(c, A["output"])
    if out is not None:
        ticks = _scalar(c, A["runtime"])
        return {"on_battery": out == 3, "low": _scalar(c, A["battery"]) in (3, 4), "charge": _scalar(c, A["charge"]),
                "minutes": ticks // 6000 if ticks is not None else None}
    src = _scalar(c, S["output"])
    if src is None:
        return {}
    return {"on_battery": src == 5, "low": _scalar(c, S["battery"]) in (3, 4), "charge": _scalar(c, S["charge"]),
            "minutes": _scalar(c, S["minutes"])}


def read_printer(c) -> Tuple[List[Dict[str, Any]], List[str]]:
    """([{name, pct}] for supplies with a known level, [empty paper trays])."""
    names, maxes, levels = (c.walk(o) for o in (drivers.PRT_SUPPLY_DESCR, drivers.PRT_SUPPLY_MAX, drivers.PRT_SUPPLY_LEVEL))
    supplies = []
    for i, lvl in levels.items():
        lvl, mx = _int(lvl), _int(maxes.get(i))
        if lvl is not None and lvl >= 0 and mx and mx > 0:
            supplies.append({"name": str(names.get(i) or f"supply {i}")[:120], "pct": round(100 * lvl / mx)})
    trays = c.walk(drivers.PRT_INPUT_DESCR)
    empty = [str(trays.get(i) or f"tray {i}")[:80] for i, v in c.walk(drivers.PRT_INPUT_LEVEL).items() if _int(v) == 0]
    return supplies, empty


SUPPLY_LOW, SUPPLY_OK = 10, 20      # % : raise at or below, clear above (a fresh cartridge)


def _ups_and_printer(db: Session, tid: int, d, client, base, dev: str, common: Dict[str, Any], now: datetime) -> int:
    raised = 0
    if d.kind == "ups":
        u = read_ups(client)
        if u.get("on_battery") or u.get("low"):
            left = ", ".join(x for x in (f"{u['charge']}% charge" if u.get("charge") is not None else "",
                                         f"{u['minutes']} min left" if u.get("minutes") is not None else "") if x)
            alarms.raise_alarm(db, tid, f"ups:{base}", kind="ups", severity="critical" if u["low"] else "major",
                               title=f"UPS {dev} {'on battery' if u['on_battery'] else 'battery low'}" + (f" ({left})" if left else ""),
                               detail={k: u.get(k) for k in ("on_battery", "low", "charge", "minutes")}, **common)
            raised += 1
        elif u:
            alarms.clear_alarm(db, tid, f"ups:{base}", reason="UPS back on mains power", now=now)
    elif d.kind == "printer":
        supplies, empty = read_printer(client)
        for s in supplies:
            key = f"supply:{base}:{s['name'].lower()}"[:200]
            if s["pct"] <= SUPPLY_LOW:
                alarms.raise_alarm(db, tid, key, kind="supplies", severity="info",
                                   title=f"Toner low on {dev}: {s['name']} at {s['pct']}%", detail=s, **common)
                raised += 1
            elif s["pct"] > SUPPLY_OK:
                alarms.clear_alarm(db, tid, key, reason="supply replaced", now=now)
        for t in empty:
            alarms.raise_alarm(db, tid, f"paper:{base}:{t.lower()}"[:200], kind="supplies", severity="info",
                               title=f"Paper empty on {dev}: {t}", detail={"tray": t}, **common)
            raised += 1
        for t in client.walk(drivers.PRT_INPUT_DESCR).values():
            if str(t) not in empty:
                alarms.clear_alarm(db, tid, f"paper:{base}:{str(t).lower()}"[:200], reason="paper refilled", now=now)
    return raised


def merge_aps(prev: List[Dict[str, Any]], cur: List[Dict[str, Any]], now: datetime) -> List[Dict[str, Any]]:
    """Controllers drop a disconnected AP from their table: keep it as down for AP_FORGET after it was last seen."""
    seen = {a["name"] for a in cur}
    out = [{**a, "last_seen": now.isoformat()} for a in cur]
    for a in prev or []:
        last = a.get("last_seen")
        if a["name"] not in seen and last and datetime.fromisoformat(last) > now - AP_FORGET:
            out.append({**a, "up": False, "clients": 0, "missing": True})
    return out


# ─── one device ──────────────────────────────────────────────────────────────

def _over(cur: Optional[float], prev: Optional[float], limit: float) -> Optional[bool]:
    if cur is None:
        return None
    return cur >= limit and prev is not None and prev >= limit


def update(db: Session, conn, asset, client, cfg: Dict[str, Any], names: Dict[int, str], dev: str,
           now: Optional[datetime] = None) -> Dict[str, Any]:
    """Read and store this device's state, raise / clear its CPU, memory and AP alarms. Caller commits."""
    from grc.models import ITAsset, NetDeviceState
    now = now or datetime.utcnow()
    tid, asset_id = conn.tenant_id, (asset.id if asset else None)
    st = db.query(NetDeviceState).filter(NetDeviceState.tenant_id == tid, NetDeviceState.connection_id == conn.id).first()
    if st is None:
        st = NetDeviceState(tenant_id=tid, connection_id=conn.id, vlans=[], port_vlans={}, stp={}, routes=[], wireless={})
        db.add(st)
    descr, oid = client.get(SYS_DESCR), client.get(SYS_OID)
    d = drivers.pick(oid, descr, getattr(asset, "vendor", None) or getattr(asset, "manufacturer", None),
                     getattr(asset, "os_version", None), getattr(asset, "name", None))
    cpu, mem = drivers.cpu_mem(client, d)
    wl = read_wireless(client)
    if wl.get("role") == "controller":
        wl["aps"] = merge_aps((st.wireless or {}).get("aps") or [], wl["aps"], now)
    if (st.topology_at is None or st.topology_at < now - TOPOLOGY_EVERY) and getattr(client, "topology", True):
        st.vlans, st.port_vlans = read_vlans(client, names)
        st.stp, st.routes = read_stp(client, names), read_routes(client, names)
        st.topology_at = now
    prev_cpu, prev_mem = st.cpu_pct, st.mem_pct
    st.asset_id, st.driver, st.polled_at = asset_id, d.key, now
    st.sys_descr, st.sys_object_id = (str(descr)[:500] if descr else None), (str(oid)[:200] if oid else None)
    st.cpu_pct, st.mem_pct, st.wireless = cpu, mem, wl

    base = asset_id or f"c{conn.id}"
    common = dict(source="poll", asset_id=asset_id, connection_id=conn.id, now=now)
    raised = 0
    for kind, cur, prev, limit, label in (("cpu", cpu, prev_cpu, float(cfg["cpu_pct"]), "CPU"),
                                          ("memory", mem, prev_mem, float(cfg["mem_pct"]), "Memory")):
        o = _over(cur, prev, limit)
        if o:
            alarms.raise_alarm(db, tid, f"{kind}:{base}", kind=kind, severity="major",
                               title=f"High {label.lower()} on {dev}: {cur:.0f}%", detail={"pct": cur, "limit": limit}, **common)
            raised += 1
        elif cur is not None and cur < limit:
            alarms.clear_alarm(db, tid, f"{kind}:{base}", reason=f"{label} back to {cur:.0f}%", now=now)

    raised += _ups_and_printer(db, tid, d, client, base, dev, common, now)

    by_name = {}
    ap_names = [a["name"].lower() for a in wl.get("aps", [])]
    if ap_names:     # the AP's own inventory row carries its alarm when there is one
        by_name = {n.lower(): i for i, n in db.query(ITAsset.id, ITAsset.name).filter(
            ITAsset.tenant_id == tid, func.lower(ITAsset.name).in_(ap_names)).all()}
    for ap in wl.get("aps", []):
        key = f"ap:{base}:{ap['name'].lower()}"[:200]
        if ap["up"]:
            alarms.clear_alarm(db, tid, key, reason="access point is up", now=now)
        else:
            alarms.raise_alarm(db, tid, key, kind="ap_down", severity="major",
                               title=f"Access point down: {ap['name']} (controller {dev})",
                               detail={"controller": dev, "missing": bool(ap.get("missing"))},
                               **{**common, "asset_id": by_name.get(ap["name"].lower(), asset_id)})
            raised += 1
    return {"driver": d.key, "cpu": cpu, "mem": mem, "alarms": raised}

