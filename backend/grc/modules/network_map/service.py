"""Network map of the IT asset inventory.

Draws the organisation's network from what is IN THE INVENTORY (grc_it_assets),
so the diagram matches the asset register. Links come from four sources, strongest
first; every edge says which one it came from so the UI can show how sure it is:

  measured  SNMP LLDP / CDP / bridge-FDB tables: the discovery SNMP walk stored on the
            asset's observations, and the DB & Device Health SNMP checks (with ports and
            link up/down).
  declared  a person recorded it: AssetRelationship "connects_to" (and "hosts" / "runs_on"
            for hypervisor -> VM, reported separately, not drawn as cabling).
            The netmon poller adds STP (a switch's root port points at its upstream bridge) and
            routing next hops (a router's next hop is an inventory device) as method "stp" / "route".
  inferred  the asset's IP: hosts hang off their subnet's gateway (the router / firewall /
            switch at .1 / .254, or the network device in it, else a synthetic subnet node),
            and when the org has exactly one perimeter device every subnet is assumed to sit
            behind it.

Read-only, computed on request. ponytail: IPv4 subnets assume /24 (an inventory row holds
an address, not a mask) and IPv6 /64; recorded network_segment names only label them.
"""
from __future__ import annotations

import ipaddress
import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

MAX_NODES = 2500                       # beyond this the hosts are cut (network gear always kept)
NETWORK_KINDS = ("firewall", "router", "switch")
_GATEWAY_RANK = {"firewall": 0, "router": 1, "switch": 2}
# Hosts plug into the switch of their subnet; the router / firewall is the anchor only when no switch is known.
_ANCHOR_RANK = {"switch": 0, "router": 1, "firewall": 2}
_EXCLUDED_TYPES = {"application", "data", "third_party"}
_RETIRED = {"decommissioned", "retired", "disposed", "inactive"}
_KIND_RANK = {"measured": 0, "declared": 1, "inferred": 2}

# Device kind from the name / vendor / product when discovery did not say. Order matters.
_NAME_RULES: Tuple[Tuple[str, str], ...] = (
    ("firewall", r"firewall|\bfw\b|fw-|-fw|fortigate|forti|palo ?alto|\bpa-\d|\basa\b|sophos|checkpoint|pfsense|opnsense|sonicwall|watchguard"),
    ("router", r"router|\brtr\b|rtr-|-rtr|\bgw\b|gw-|-gw|gateway|\bwan\b|-wan|wan-|edge-r|mikrotik|\bisr\b"),
    ("switch", r"switch|\bsw\b|sw-|-sw|catalyst|nexus|procurve|aruba ?cx|\bcore\b|\bdist\b|\baccess-sw"),
    ("ap", r"access ?point|\bap\b|ap-|-ap\b|\bwap\b|wifi|wlan|unifi"),
    ("printer", r"print|\bprn\b|mfp|laserjet|officejet|ricoh|kyocera|xerox|brother|canon"),
    ("storage", r"\bnas\b|nas-|-nas|storage|synology|qnap|netapp|\bsan\b"),
    ("camera", r"camera|\bcam\b|cam-|cctv|\bnvr\b|hikvision|axis"),
    ("voip", r"voip|\bphone\b|\bpbx\b|polycom|yealink"),
    ("ups", r"\bups\b|ups-|apc\b|eaton"),
    ("hypervisor", r"esxi|vcenter|hyper-v|proxmox|xenserver|hypervisor"),
    ("workstation", r"laptop|desktop|\bpc\b|pc-|-pc|workstation|\bws\b|ws-|macbook|imac|surface"),
)
_DISCOVERY_KIND = {"network_device": "switch", "router": "router", "switch": "switch", "firewall": "firewall",
                   "gateway": "router", "printer": "printer", "storage": "storage", "camera": "camera",
                   "voip": "voip", "ups": "ups", "hypervisor": "hypervisor", "dns_server": "server"}
_PLATFORM_KIND = {"network": "switch", "printer": "printer", "storage": "storage", "camera": "camera",
                  "voip": "voip", "ups": "ups", "database": "database", "cluster": "server", "cloud": "cloud"}


def classify(name: str, dev_type: Optional[str], platform_kind: Optional[str],
             os_family: Optional[str], os_version: Optional[str], vendor: Optional[str]) -> str:
    """Device kind for the icon and tier. Name hints refine generic network gear (a 'network
    device' called fw-01 is a firewall); discovery's fingerprint wins over the name otherwise."""
    text = " ".join(x for x in (name, vendor) if x).lower()
    by_name = next((k for k, rx in _NAME_RULES if re.search(rx, text)), None)
    found = _DISCOVERY_KIND.get(dev_type or "") or _PLATFORM_KIND.get(platform_kind or "")
    if found == "switch" and by_name in ("firewall", "router", "ap"):
        return by_name
    if found:
        return found
    if by_name:
        return by_name
    osv = (os_version or "").lower()
    if os_family in ("windows", "linux", "macos") or dev_type == "host" or platform_kind == "server":
        if os_family == "macos" or (os_family == "windows" and "server" not in osv and osv):
            return "workstation"
        return "server"
    return "device"


def asset_kind(a) -> str:
    """classify() for an inventory row (discovery's device type lives in platform_properties)."""
    pp = a.platform_properties if isinstance(a.platform_properties, dict) else {}
    dev = ((pp.get("discovery_classification") or {}).get("device_type") or (pp.get("surface") or {}).get("device_type"))
    return classify(a.name or "", dev, a.platform_kind, a.os_family, a.os_version, a.vendor)


def _ip(value: Any) -> Optional[ipaddress._BaseAddress]:
    try:
        return ipaddress.ip_address(str(value).strip().split("/")[0].split("%")[0])
    except (ValueError, AttributeError):
        return None


_LAN = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))


def _special(ip) -> bool:
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


def is_lan(ip) -> bool:
    """An internal (RFC 1918 / IPv6 unique-local) address. Everything else that is not loopback or
    link-local is treated as outside: public, carrier-grade NAT, documentation ranges."""
    return ip is not None and any(ip in n for n in _LAN if n.version == ip.version)


def is_outside(ip) -> bool:
    return ip is not None and not _special(ip) and not is_lan(ip)


def subnet_of(ip: Optional[ipaddress._BaseAddress]) -> Optional[str]:
    """The segment an address sits in: internal IPv4 /24, IPv6 /64. Outside addresses have no
    segment here (they hang off the Internet node)."""
    if ip is None or _special(ip) or not is_lan(ip):
        return None
    return str(ipaddress.ip_network(f"{ip}/{24 if ip.version == 4 else 64}", strict=False))


def _norm(name: Optional[str]) -> str:
    n = (name or "").strip().lower()
    return n if _ip(n) else n.split(".")[0]


def _addresses(a) -> List[str]:
    out: List[str] = []
    for v in [a.ip_address, *(a.known_ips if isinstance(a.known_ips, list) else [])]:
        ip = _ip(v)
        if ip is not None and str(ip) not in out:
            out.append(str(ip))
    return out


def _latest_runs(db: Session, asset_ids: List[int]) -> Dict[int, Any]:
    from grc.models import DbHealthRun
    if not asset_ids:
        return {}
    newest = (db.query(func.max(DbHealthRun.id)).filter(DbHealthRun.asset_id.in_(asset_ids))
              .group_by(DbHealthRun.asset_id, DbHealthRun.connection_id))
    runs = db.query(DbHealthRun).filter(DbHealthRun.id.in_(newest.subquery().select())).all()
    out: Dict[int, List[Any]] = {}
    for r in runs:
        out.setdefault(r.asset_id, []).append(r)
    return out


def _health(runs: List[Any]) -> Tuple[str, Optional[str], List[Any]]:
    """Worst latest status across every health login on the asset, with its one-line reason."""
    from grc.modules.db_health.service import _map_issue
    if not runs:
        return "none", None, []
    order = {"offline": 4, "crit": 3, "error": 2, "warn": 1, "ok": 0, "n_a": 0}

    def st(r) -> str:
        return "offline" if (r.error or "").startswith("could not connect") else r.status

    worst = max(runs, key=lambda r: order.get(st(r), 0))
    s = st(worst)
    return ("ok" if s == "n_a" else s), (_map_issue(worst) if s not in ("ok", "n_a") else None), runs


class _Edges:
    """Undirected edges keyed by node pair; the strongest evidence wins, ports accumulate."""

    def __init__(self) -> None:
        self.e: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def add(self, child: str, parent: str, kind: str, method: str, ports: Iterable[str] = (), down: bool = False) -> None:
        if child == parent:
            return
        key = tuple(sorted((child, parent)))
        cur = self.e.get(key)
        if cur is None or _KIND_RANK[kind] < _KIND_RANK[cur["kind"]]:
            new = {"source": child, "target": parent, "kind": kind, "method": method, "ports": list(ports), "status": "down" if down else "up"}
            if cur is not None:      # keep ports / down state from weaker evidence of the same link
                new["ports"] = new["ports"] or cur["ports"]
                new["status"] = "down" if down or cur["status"] == "down" else "up"
            self.e[key] = new
        else:
            cur["ports"] += [p for p in ports if p not in cur["ports"]]
            if down:
                cur["status"] = "down"

    def touching(self, nid: str) -> List[Dict[str, Any]]:
        return [x for k, x in self.e.items() if nid in k]


def state_edges(states: Dict[str, Dict[str, Any]], ip_owner: Dict[str, str]) -> List[Tuple[str, str, str, List[str]]]:
    """(node, upstream node, method, ports) from the poller's device state: the switch owning the designated
    bridge on a switch's STP root port, and the inventory device holding a router's next-hop address."""
    bridges = {(s.get("stp") or {}).get("bridge"): nid for nid, s in states.items() if (s.get("stp") or {}).get("bridge")}
    out = []
    for nid, s in states.items():
        stp = s.get("stp") or {}
        up = bridges.get(stp.get("upstream"))
        if up and up != nid and not stp.get("is_root"):
            out.append((up, nid, "stp", [f"{stp.get('root_port') or '?'} - ?"]))
        for r in s.get("routes") or []:
            other = ip_owner.get(r.get("next_hop"))
            if other and other != nid:
                out.append((other, nid, "route", [f"{r.get('if_name') or '?'} - ?"]))
    return out


def _device_states(db: Session, tenant_ids: List[int], nodes: Dict[str, Dict[str, Any]], alias: Dict[str, str]):
    """Attach the poller's per-device state to the nodes (CPU / memory, VLANs, STP, wireless) and return the
    VLAN list and the STP / route edges."""
    from grc.models import NetDeviceState
    states: Dict[str, Dict[str, Any]] = {}
    vlan_names: Dict[int, str] = {}
    vlan_switches: Counter = Counter()
    for st in db.query(NetDeviceState).filter(NetDeviceState.tenant_id.in_(tenant_ids)).all():
        nid = f"a{st.asset_id}"
        if nid not in nodes:
            continue
        n = nodes[nid]
        states[nid] = {"stp": st.stp or {}, "routes": st.routes or []}
        n.update(driver=st.driver, cpu=st.cpu_pct, mem=st.mem_pct)
        if st.vlans:
            n["vlans"] = [v["id"] for v in st.vlans]
            by_vlan: Dict[int, List[str]] = {}
            for port, vids in (st.port_vlans or {}).items():
                for v in vids:
                    by_vlan.setdefault(v, []).append(port)
            n["vlan_ports"] = {str(k): v for k, v in by_vlan.items()}
            for v in st.vlans:
                vlan_names.setdefault(v["id"], v.get("name") or f"VLAN {v['id']}")
                vlan_switches[v["id"]] += 1
        if st.stp:
            n["stp"] = {"is_root": st.stp.get("is_root"), "root_port": st.stp.get("root_port"), "blocked": st.stp.get("blocked") or []}
        wl = st.wireless or {}
        if wl.get("role") == "ap":
            n["wireless"] = {"status": "up", "clients": wl.get("clients")}
        elif wl.get("role") == "controller":
            aps = wl.get("aps") or []
            n["wireless"] = {"role": "controller", "aps": len(aps), "aps_down": sum(1 for a in aps if not a.get("up")),
                             "clients": wl.get("clients")}
            for a in aps:          # the AP's own node: status and clients as the controller sees them
                ap = nodes.get(alias.get(_norm(a.get("name"))) or "")
                if ap is not None and "role" not in (ap.get("wireless") or {}):
                    ap["wireless"] = {"status": "up" if a.get("up") else "down", "clients": a.get("clients"), "controller": n["name"]}
    ip_owner = {ip: nid for nid, n in nodes.items() for ip in n["ips"]}
    vlans = [{"id": v, "name": vlan_names[v], "switches": vlan_switches[v]} for v in sorted(vlan_names)]
    return vlans, state_edges(states, ip_owner)


def build(db: Session, tenant_ids: List[int]) -> Dict[str, Any]:
    from grc.models import AssetRelationship, DiscoveryObservation, IntegrationConnection, ITAsset
    rows = (db.query(ITAsset).filter(ITAsset.tenant_id.in_(tenant_ids)).order_by(ITAsset.id).all())
    assets = [a for a in rows
              if (a.status or "active").lower() not in _RETIRED | {"adhoc"}   # ad-hoc pentest targets aren't inventory
              and (a.lifecycle_state or "").lower() not in _RETIRED
              and (a.asset_type or "").lower() not in _EXCLUDED_TYPES
              and (a.asset_role or "") != "application"]
    excluded = len(rows) - len(assets)

    health = _latest_runs(db, [a.id for a in assets])
    nodes: Dict[str, Dict[str, Any]] = {}
    alias: Dict[str, str] = {}
    for a in assets:
        kind = asset_kind(a)
        ips = _addresses(a)
        prim = _ip(ips[0]) if ips else None
        status, issue, _ = _health(health.get(a.id, []))
        nid = f"a{a.id}"
        nodes[nid] = {
            "id": nid, "asset_id": a.id, "name": a.name or a.host_name or (ips[0] if ips else f"asset {a.id}"),
            "kind": kind, "ip": ips[0] if ips else None, "ips": ips,
            "subnet": subnet_of(prim), "public": is_outside(prim),
            "has_public": any(is_outside(_ip(v)) for v in ips),
            "segment": a.network_segment, "status": status, "issue": issue, "monitored": a.id in health,
            "criticality": a.criticality, "internet_facing": bool(a.internet_facing),
            "os": a.os_version or a.os_family, "vendor": a.vendor or a.manufacturer, "location": a.location,
            "last_seen": a.last_seen_at.isoformat() if a.last_seen_at else None,
        }
        for k in (a.name, a.host_name, *ips, *(a.dns_aliases if isinstance(a.dns_aliases, list) else [])):
            if k:
                alias.setdefault(_norm(str(k)), nid)

    edges = _Edges()
    ids = {n["asset_id"]: k for k, n in nodes.items()}

    # ── measured: discovery SNMP walk (LLDP / CDP / FDB) stored on the asset's observations
    obs = (db.query(DiscoveryObservation).filter(DiscoveryObservation.tenant_id.in_(tenant_ids),
                                                 DiscoveryObservation.resolved_asset_id.in_(list(ids) or [0]))
           .order_by(DiscoveryObservation.id.desc()).all())
    collected: Dict[int, Any] = {}
    macs: Dict[int, str] = {}
    for o in obs:
        raw = o.raw if isinstance(o.raw, dict) else {}
        if raw.get("snmp_topology") and o.resolved_asset_id not in collected:
            collected[o.resolved_asset_id] = raw["snmp_topology"]
        if o.mac_address and o.resolved_asset_id not in macs:
            macs[o.resolved_asset_id] = o.mac_address
    if collected:
        from grc.modules.asset_discovery.services.snmp_topology import correlate_edges
        reprs = [{"id": n["asset_id"], "ip": n["ip"], "name": n["name"], "mac": macs.get(n["asset_id"]),
                  "type": n["kind"] if n["kind"] in NETWORK_KINDS else "host"} for n in nodes.values()]
        for c, p, method in correlate_edges(reprs, collected):
            edges.add(ids[c], ids[p], "measured", method)

    # ── measured: DB & Device Health SNMP checks (neighbours with ports, link down)
    snmp_ids = [c for (c,) in db.query(IntegrationConnection.id).filter(
        IntegrationConnection.tenant_id.in_(tenant_ids), IntegrationConnection.integration_type == "snmp_v2c")]
    for runs in health.values():
        for r in runs:
            if r.connection_id not in snmp_ids or f"a{r.asset_id}" not in nodes:
                continue
            res = {x.get("key"): x for x in (r.results or [])}
            down = {n for i in ((res.get("interfaces_down") or {}).get("detail") or {}).get("interfaces", [])
                    for n in (i.get("name"), i.get("if_name")) if n}
            for nb in ((res.get("neighbors") or {}).get("detail") or {}).get("neighbors", []):
                other = alias.get(_norm(nb.get("device")))
                if other:
                    port = f"{nb.get('local_port') or '?'} - {nb.get('remote_port') or '?'}"
                    edges.add(other, f"a{r.asset_id}", "measured", (nb.get("via") or "lldp").lower(), [port],
                              down=nb.get("local_port") in down)

    # ── measured: STP root ports and routing next hops (netmon poller)
    vlans, extra = _device_states(db, tenant_ids, nodes, alias)
    for a, b, method, ports in extra:
        edges.add(a, b, "measured", method, ports)

    # ── declared: relationships people recorded
    hosts_rel: List[Dict[str, Any]] = []
    rels = db.query(AssetRelationship).filter(AssetRelationship.tenant_id.in_(tenant_ids),
                                              AssetRelationship.relationship_type.in_(("connects_to", "hosts", "runs_on"))).all()
    for r in rels:
        s, t = f"a{r.source_asset_id}", f"a{r.target_asset_id}"
        if s not in nodes or t not in nodes:
            continue
        if r.relationship_type == "connects_to":
            edges.add(s, t, "declared", "relationship")
        else:   # hypervisor -> VM: the VM's host, not a cable
            host, vm = (s, t) if r.relationship_type == "hosts" else (t, s)
            hosts_rel.append({"host": host, "vm": vm})

    # ── inferred: subnet gateway star
    def has_net_link(nid: str) -> bool:
        return any(nodes.get(x["source" if x["target"] == nid else "target"], {}).get("kind") in NETWORK_KINDS
                   or x["source" if x["target"] == nid else "target"] == "internet"
                   for x in edges.touching(nid) if x["kind"] != "inferred")

    members: Dict[str, List[str]] = {}
    for nid, n in nodes.items():
        for v in n["ips"]:
            s = subnet_of(_ip(v))
            if s and (v == n["ip"] or n["kind"] in NETWORK_KINDS):   # gear can sit in several subnets
                members.setdefault(s, [])
                if nid not in members[s]:
                    members[s].append(nid)
    synthetic: Dict[str, Dict[str, Any]] = {}
    subnets: List[Dict[str, Any]] = []
    for cidr, mem in sorted(members.items(), key=lambda kv: ipaddress.ip_network(kv[0]).network_address.packed):
        net = ipaddress.ip_network(cidr)

        def score(nid: str) -> Tuple[int, int]:
            n = nodes[nid]
            on = [_ip(v) for v in n["ips"] if _ip(v) in net]
            last = int(on[0]) - int(net.network_address) if on else 999
            conventional = 0 if last in (1, 254) else 1
            return _ANCHOR_RANK.get(n["kind"], 9), conventional * 1000 + last

        gear = [m for m in mem if nodes[m]["kind"] in NETWORK_KINDS]
        conventional = [m for m in mem if any(
            (int(ip) - int(net.network_address)) in (1, 254) for ip in (_ip(v) for v in nodes[m]["ips"]) if ip in net)]
        gw = min(gear, key=score) if gear else (conventional[0] if conventional else None)
        if gw is None:
            gw = f"s:{cidr}"
            synthetic[gw] = {"id": gw, "kind": "subnet", "name": cidr, "subnet": cidr}
        seg = Counter(nodes[m]["segment"] for m in mem if nodes[m]["segment"]).most_common(1)
        subnets.append({"cidr": cidr, "segment": seg[0][0] if seg else None, "anchor": gw,
                        "gateway_asset_id": nodes[gw]["asset_id"] if gw in nodes else None, "devices": len(mem)})
        for m in mem:
            if m == gw:
                continue
            if nodes[m]["kind"] in NETWORK_KINDS:
                if not has_net_link(m) and gw in nodes:      # gear in a subnet with another gateway
                    edges.add(m, gw, "inferred", "same subnet")
            elif not has_net_link(m):
                edges.add(m, gw, "inferred", "same subnet")

    # ── perimeter and the Internet
    all_nodes = {**nodes, **synthetic}
    perimeter = sorted([k for k, n in nodes.items() if n["kind"] in ("firewall", "router")],
                       key=lambda k: (_GATEWAY_RANK[nodes[k]["kind"]], nodes[k]["asset_id"]))
    top = [k for k in perimeter if nodes[k]["kind"] == "firewall"] or perimeter
    public = [k for k, n in nodes.items() if n["public"] and not n["subnet"]]
    internet_needed = bool(top or public or any(n["internet_facing"] for n in nodes.values()))
    if internet_needed:
        all_nodes["internet"] = {"id": "internet", "kind": "internet", "name": "Internet"}
        uplinks = [k for k in perimeter if nodes[k]["has_public"] or nodes[k]["internet_facing"]] or top[:1] or []
        for k in uplinks:
            edges.add(k, "internet", "inferred", "perimeter device")
        for k in public:
            if not has_net_link(k):
                edges.add(k, top[0] if top else "internet", "inferred", "public address")

    # every anchor with no path upward: behind the single perimeter device, when there is exactly one
    def linked_up(nid: str) -> bool:
        return any(True for _ in edges.touching(nid)
                   if all_nodes.get(_["source" if _["target"] == nid else "target"], {}).get("kind") in (*NETWORK_KINDS, "internet")
                   and _["source" if _["target"] == nid else "target"] != nid)

    def closeness(k: str, net) -> int:      # shared leading address bits with the subnet
        best = 0
        for v in nodes[k]["ips"]:
            ip = _ip(v)
            if ip is not None and ip.version == net.version:
                diff = int(ip) ^ int(net.network_address)
                best = max(best, net.max_prefixlen - diff.bit_length())
        return best

    for s in subnets:
        a = s["anchor"]
        if a in top or linked_up(a):
            continue
        if not top:   # no perimeter device known at all: the subnet still routes out, via a gateway we haven't found
            all_nodes.setdefault("internet", {"id": "internet", "kind": "internet", "name": "Internet"})
            edges.add(a, "internet", "inferred", "gateway not in inventory")
            continue
        net = ipaddress.ip_network(s["cidr"])
        best = max(top, key=lambda k: (closeness(k, net), -nodes[k]["asset_id"]))
        edges.add(a, best, "inferred", "only perimeter device" if len(top) == 1 else "nearest perimeter device by address")

    # ── size cap: keep all network gear, cut hosts beyond MAX_NODES
    truncated = 0
    if len(all_nodes) > MAX_NODES:
        keep = {k for k, n in all_nodes.items() if n["kind"] in (*NETWORK_KINDS, "internet", "subnet")}
        crit_first = sorted((k for k in all_nodes if k not in keep),
                            key=lambda k: (all_nodes[k].get("status") in ("ok", "none"), all_nodes[k].get("asset_id") or 0))
        keep |= set(crit_first[:max(0, MAX_NODES - len(keep))])
        truncated = len(all_nodes) - len(keep)
        all_nodes = {k: v for k, v in all_nodes.items() if k in keep}

    edge_list = [e for e in edges.e.values() if e["source"] in all_nodes and e["target"] in all_nodes]
    linked = {e["source"] for e in edge_list} | {e["target"] for e in edge_list}
    unplaced = [{"asset_id": n["asset_id"], "name": n["name"], "kind": n["kind"],
                 "reason": "No IP address and no recorded connection" if not n["ips"] else "Address is not in a private subnet and no connection is recorded"}
                for k, n in all_nodes.items() if k.startswith("a") and k not in linked]
    for u in unplaced:
        all_nodes.pop(f"a{u['asset_id']}", None)
    for s in subnets:   # drop anchors left without members after the cut
        s["devices"] = sum(1 for m in members.get(s["cidr"], []) if m in all_nodes)

    by_kind = Counter(n["kind"] for n in all_nodes.values() if "asset_id" in n)
    return {
        "nodes": list(all_nodes.values()),
        "edges": edge_list,
        "subnets": [s for s in subnets if s["anchor"] in all_nodes],
        "hosts": [h for h in hosts_rel if h["host"] in all_nodes and h["vm"] in all_nodes],
        "vlans": vlans,
        "unplaced": unplaced[:500],
        # assets = whole inventory: the unplaced were popped from all_nodes above, so add them back
        "stats": {"assets": sum(by_kind.values()) + len(unplaced), "by_kind": dict(by_kind), "excluded": excluded,
                  "unplaced": len(unplaced), "truncated": truncated,
                  "links": {k: sum(1 for e in edge_list if e["kind"] == k) for k in _KIND_RANK},
                  "down": sum(1 for e in edge_list if e["status"] == "down"),
                  "problems": sum(1 for n in all_nodes.values() if n.get("status") in ("crit", "warn", "error", "offline"))},
    }
