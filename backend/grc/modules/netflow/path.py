"""Path trace: the hop-by-hop path between two assets or addresses over the inventory network map.

The map (grc.modules.network_map.service.build) already holds the topology: measured links (LLDP / CDP / FDB),
declared links, and inferred ones (host -> its subnet's gateway, gateway -> perimeter device). The trace is the
cheapest path where a measured link costs least and an inferred one most, so a path the devices reported wins
over one guessed from addresses; a link that is down costs a lot, so a working detour is preferred and a path
that can only go through a down link is reported as broken. Each hop carries its ports, the live load of the
link (interface poller) and the device's active alarms.
"""
from __future__ import annotations

import heapq
from typing import Any, Dict, List, Optional, Tuple

from grc.modules.netmon.alarms import if_key
from grc.modules.network_map.service import _ip, is_outside, subnet_of

COST = {"measured": 1, "declared": 2, "inferred": 5}
DOWN_COST = 100


def resolve(net: Dict[str, Any], value: Any) -> Tuple[Optional[str], Optional[str]]:
    """An asset id, map node id, IP address or device name -> (map node id, note). (None, reason) if not on the map."""
    nodes = {n["id"]: n for n in net.get("nodes", [])}
    v = str(value or "").strip()
    if not v:
        return None, "Pick a device or type an IP address"
    if v.isdigit():
        v = f"a{v}"
    if v in nodes:
        return v, None
    ip = _ip(v)
    if ip is not None:
        for n in nodes.values():
            if str(ip) in (n.get("ips") or []):
                return n["id"], None
        s = subnet_of(ip)
        sub = next((x for x in net.get("subnets", []) if x["cidr"] == s), None)
        if sub and sub["anchor"] in nodes:
            return sub["anchor"], f"{ip} is not in the inventory: the trace starts at the gateway of its subnet {s} ({nodes[sub['anchor']]['name']})."
        if is_outside(ip) and "internet" in nodes:
            return "internet", f"{ip} is outside your network: the trace goes to the Internet edge."
        return None, f"{ip} is not on the network map (no device or known subnet has it)"
    low = v.lower()
    hit = [n for n in nodes.values() if (n.get("name") or "").lower() == low]
    if len(hit) == 1:
        return hit[0]["id"], None
    return None, f'No single device on the map is called "{v}"'


def shortest(net: Dict[str, Any], a: str, b: str) -> Optional[List[str]]:
    adj: Dict[str, List[Tuple[str, int]]] = {}
    for e in net.get("edges", []):
        c = COST.get(e.get("kind"), 5) + (DOWN_COST if e.get("status") == "down" else 0)
        adj.setdefault(e["source"], []).append((e["target"], c))
        adj.setdefault(e["target"], []).append((e["source"], c))
    dist, prev, heap = {a: 0}, {}, [(0, a)]
    while heap:
        d, n = heapq.heappop(heap)
        if n == b:
            break
        if d > dist.get(n, 1 << 30):
            continue
        for m, c in sorted(adj.get(n, [])):
            if d + c < dist.get(m, 1 << 30):
                dist[m], prev[m] = d + c, n
                heapq.heappush(heap, (d + c, m))
    if b not in dist:
        return None
    path = [b]
    while path[-1] != a:
        path.append(prev[path[-1]])
    return path[::-1]


def _port(edge: Dict[str, Any], node: str, ports: Dict[str, Any]) -> Optional[str]:
    """This node's port on the link: one the interface poller knows on the node, else by the map's orientation
    ("local - remote" where local belongs to the edge's target)."""
    for pair in edge.get("ports") or []:
        for part in pair.split(" - "):
            if f"{node}|{if_key(part)}" in ports:
                return part
    for pair in edge.get("ports") or []:
        parts = pair.split(" - ")
        p = parts[0] if node == edge["target"] else (parts[1] if len(parts) > 1 else None)
        if p and p != "?":
            return p
    return None


def trace(net: Dict[str, Any], src: Any, dst: Any, ports: Optional[Dict[str, Any]] = None,
          alarms: Optional[Dict[int, List[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    """ports: "a<asset>|<if key>" -> live load (as GET /netmon/links); alarms: asset id -> active alarms."""
    ports, alarms = ports or {}, alarms or {}
    nodes = {n["id"]: n for n in net.get("nodes", [])}
    a, note_a = resolve(net, src)
    b, note_b = resolve(net, dst)
    notes = [x for x in (note_a, note_b) if x]
    if a is None or b is None:
        return {"found": False, "notes": notes, "hops": [], "links": []}
    path = shortest(net, a, b) if a != b else [a]
    if path is None:
        return {"found": False, "notes": notes + ["These two are not connected on the map: no recorded or inferred link joins "
                                                  "their parts of the network."], "hops": [], "links": []}
    edges = {frozenset((e["source"], e["target"])): e for e in net.get("edges", [])}
    links, hops = [], []
    for u, v in zip(path, path[1:]):
        e = edges[frozenset((u, v))]
        load = None
        for end in (u, v):
            for pair in e.get("ports") or []:
                for part in pair.split(" - "):
                    l = ports.get(f"{end}|{if_key(part)}")
                    if l and l.get("util") is not None and (load is None or l["util"] > load["util"]):
                        load = l
        ends = [(end, _port(e, end, ports)) for end in (u, v)]
        down = e.get("status") == "down" or any(
            ports.get(f"{end}|{if_key(p)}", {}).get("up") is False
            or any(al["kind"] == "link_down" and if_key(al.get("if_name")) == if_key(p)
                   for al in alarms.get(nodes.get(end, {}).get("asset_id"), []))
            for end, p in ends if p)
        links.append({"source": u, "target": v, "kind": e.get("kind"), "method": e.get("method"), "ports": e.get("ports") or [],
                      "from_port": _port(e, u, ports), "to_port": _port(e, v, ports), "down": down, "load": load})
    for i, nid in enumerate(path):
        n = nodes.get(nid, {"id": nid, "name": nid, "kind": "device"})
        hops.append({"id": nid, "name": n.get("name"), "kind": n.get("kind"), "asset_id": n.get("asset_id"), "ip": n.get("ip"),
                     "status": n.get("status"), "in_port": links[i - 1]["to_port"] if i else None,
                     "out_port": links[i]["from_port"] if i < len(links) else None,
                     "alarms": alarms.get(n.get("asset_id"), []) if n.get("asset_id") else []})
    guessed = [l for l in links if l["kind"] != "measured"]
    if guessed:
        notes.append(f"{len(guessed)} of the {len(links)} links on this path are not measured "
                     f"({', '.join(sorted({l['kind'] for l in guessed}))}): "
                     "inferred links come from IP addresses (same subnet, nearest gateway), so the real cabling may differ. "
                     "Add the switches and routers as SNMP devices with LLDP / CDP on for a measured path.")
    if any(l["down"] for l in links):
        notes.append("The path is broken: a link on it is down and there is no other way between these two on the map.")
    alarmed = [h for h in hops if h["alarms"]]
    if alarmed:
        notes.append(f"{len(alarmed)} device{'s' if len(alarmed) > 1 else ''} on the path ha{'ve' if len(alarmed) > 1 else 's'} active alarms.")
    return {"found": True, "from": a, "to": b, "hops": hops, "links": links, "notes": notes,
            "inferred": bool(guessed), "broken": any(l["down"] for l in links)}


def live(db, tids: List[int]) -> Tuple[Dict[str, Any], Dict[int, List[Dict[str, Any]]]]:
    """Port load and active alarms for trace(), from network monitoring."""
    from grc.models import NetAlarm
    from grc.modules.netmon.alarms import ACTIVE
    from grc.modules.netmon.router import _latest_rows
    ports = {f"a{r.asset_id}|{if_key(r.if_name)}": {
        "util": max(r.in_util or 0, r.out_util or 0) if (r.in_util is not None or r.out_util is not None) else None,
        "in_bps": r.in_bps, "out_bps": r.out_bps, "up": r.oper_up, "if_name": r.if_name}
        for r in _latest_rows(db, tids) if r.asset_id and r.if_name}
    out: Dict[int, List[Dict[str, Any]]] = {}
    for al in db.query(NetAlarm).filter(NetAlarm.tenant_id.in_(tids), NetAlarm.state.in_(ACTIVE), NetAlarm.asset_id.isnot(None)).all():
        out.setdefault(al.asset_id, []).append({"id": al.id, "severity": al.severity, "kind": al.kind, "title": al.title,
                                                "if_name": al.if_name})
    return ports, out
