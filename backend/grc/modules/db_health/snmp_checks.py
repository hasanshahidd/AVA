"""Network device health over read-only SNMPv2c or SNMPv3 USM (GET / GETNEXT only, never SET).

v3 when snmp_version == "v3" (snmp_user, snmp_auth_proto MD5|SHA|SHA256, snmp_auth_pass,
snmp_priv_proto AES|none, snmp_priv_pass, snmp_context); otherwise snmp_community.

Reuses the dependency-free SNMP client of the inventory collector (platform_collectors/snmp.py),
so nothing new is installed. Same check contract as postgres_checks: fn(c, th) -> (status, value, detail).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from .engine import level as _level, run_catalogue

Result = Tuple[str, Any, Dict[str, Any]]

IF = "1.3.6.1.2.1.2.2.1"   # ifTable entry
COL = {"descr": ".2", "admin": ".7", "oper": ".8", "in_ucast": ".11", "in_err": ".14", "out_ucast": ".17", "out_err": ".20"}
IFNAME = "1.3.6.1.2.1.31.1.1.1.1"   # ifXTable ifName (short name, what LLDP usually reports)
UPTIME = "1.3.6.1.2.1.1.3.0"
WALK_CAP = 4096                       # rows per column; large stacked switches exceed the collector's 256
NAME = "1.3.6.1.2.1.1.5.0"


class SnmpClient:
    """Tiny read-only client over the collector's primitives: get(oid), walk(column_oid)."""

    def __init__(self, creds: Dict[str, Any]):
        from grc.modules.asset_discovery.services.platform_collectors import snmp
        self._s = snmp
        self.host = creds.get("snmp_host")
        if not self.host:
            raise RuntimeError("SNMP host is required")
        self.port = int(creds.get("snmp_port") or snmp.SNMP_PORT)
        from .netguard import check_host
        check_host(self.host, allow_private=True)   # never CAIVA's own host / cloud metadata
        try:
            self.community = snmp.snmp_auth(creds)  # community bytes (v2c) or UsmSession (v3)
        except ValueError as exc:
            raise RuntimeError(f"SNMP: {exc}") from None
        self.timeout = float(creds.get("snmp_timeout") or 2.0)
        if self.get(UPTIME) is None and self.get(NAME) is None:
            raise RuntimeError("SNMP: no response (agent off, filtered, or wrong community / v3 user)")

    def get(self, oid: str) -> Any:
        r = self._s._request(self.host, self.port, self.community, oid, self.timeout, self._s._GET)
        return None if r is None or r[1] in self._s._NOSUCH else self._s._decode_value(r[1], r[2])

    def walk(self, base: str) -> Dict[str, Any]:
        return self._s._walk_column(self.host, self.port, self.community, base, self.timeout, cap=WALK_CAP)

    def close(self) -> None:   # UDP: nothing to close
        pass


ENGINE_TIME = "1.3.6.1.6.3.10.2.1.3.0"   # snmpEngineTime: seconds, does not wrap like sysUpTime (~497 days)


def availability(c, th) -> Result:
    secs = c.get(ENGINE_TIME)
    ticks = c.get(UPTIME)
    hours = (round(secs / 3600, 1) if isinstance(secs, int) and secs > 0
             else round(ticks / 360000, 1) if isinstance(ticks, int) else None)
    if hours is None:
        return "warn", None, {"note": "device answered but did not report sysUpTime"}
    return ("warn" if hours < th["restart_hours"] else "ok"), hours, {
        "device": c.get(NAME), "note": "restarted recently" if hours < th["restart_hours"] else ""}


def _ifaces(c) -> Dict[str, Dict[str, Any]]:
    """ifTable rows. Raises when the walk came back empty or incomplete (UDP loss, timeout, cap):
    an unread table must be an error, never "0 interfaces down" (that would resolve findings)."""
    cols = {k: c.walk(IF + v) for k, v in COL.items()}
    n = len(cols["descr"])
    if not n:
        raise RuntimeError("SNMP ifTable walk returned nothing (timeout, packet loss or view restriction)")
    if len(cols["admin"]) != n or len(cols["oper"]) != n:
        raise RuntimeError(f"incomplete SNMP walk: {n} interfaces but {len(cols['admin'])} admin / {len(cols['oper'])} oper statuses")
    if n >= WALK_CAP:
        raise RuntimeError(f"more than {WALK_CAP} interfaces: walk capped, result would be partial")
    names = c.walk(IFNAME)
    return {i: {**{k: cols[k].get(i) for k in COL}, "if_name": names.get(i)} for i in cols["descr"]}


def interfaces_down(c, th) -> Result:
    """Interfaces an operator enabled (ifAdminStatus up) that are not passing traffic (ifOperStatus down)."""
    rows = [dict(index=i, name=r["descr"], if_name=r.get("if_name")) for i, r in _ifaces(c).items()
            if r["admin"] == 1 and r["oper"] == 2]
    return _level(len(rows), th), len(rows), {"interfaces": rows}


def interface_errors(c, th) -> Result:
    """Error share of packets per interface since the counters last reset.
    ponytail: cumulative ratio; a per-interval rate needs the previous run's counters."""
    bad = []
    for i, r in _ifaces(c).items():
        pkts = (r["in_ucast"] or 0) + (r["out_ucast"] or 0)
        errs = (r["in_err"] or 0) + (r["out_err"] or 0)
        if pkts >= 1000 and errs:
            bad.append({"index": i, "name": r["descr"], "errors": errs, "packets": pkts, "error_pct": round(100.0 * errs / pkts, 3)})
    bad.sort(key=lambda x: -x["error_pct"])
    worst = bad[0]["error_pct"] if bad else 0.0
    return _level(worst, th), worst, {"interfaces": bad[:20]}


# LLDP-MIB remote table (any vendor) and Cisco CDP cache: who is plugged into which port.
LLDP_REM = "1.0.8802.1.1.2.1.4.1.1"          # .7 lldpRemPortId, .9 lldpRemSysName  (index: time.localPort.idx)
LLDP_LOC_PORT = "1.0.8802.1.1.2.1.3.7.1.4"   # lldpLocPortId by local port number
CDP_CACHE = "1.3.6.1.4.1.9.9.23.1.2.1.1"     # .6 cdpCacheDeviceId, .7 cdpCacheDevicePort (index: ifIndex.idx)


def _txt(v) -> str:
    return v.decode(errors="replace") if isinstance(v, (bytes, bytearray)) else str(v or "")


def neighbors(c, th) -> Result:
    """Directly connected devices from LLDP and CDP; feeds the network map."""
    out, seen = [], set()
    names, rports = c.walk(LLDP_REM + ".9"), c.walk(LLDP_REM + ".7")
    lports = c.walk(LLDP_LOC_PORT)
    for idx, name in names.items():
        parts = idx.split(".")
        local = lports.get(parts[1]) if len(parts) > 2 else None
        key = (_txt(name), _txt(rports.get(idx)))
        if key not in seen:
            seen.add(key)
            out.append({"device": _txt(name), "remote_port": _txt(rports.get(idx)), "local_port": _txt(local), "via": "LLDP"})
    devs, dports = c.walk(CDP_CACHE + ".6"), c.walk(CDP_CACHE + ".7")
    descr = c.walk(IF + COL["descr"])
    for idx, name in devs.items():
        key = (_txt(name), _txt(dports.get(idx)))
        if key not in seen:
            seen.add(key)
            out.append({"device": _txt(name), "remote_port": _txt(dports.get(idx)),
                        "local_port": _txt(descr.get(idx.split(".")[0])), "via": "CDP"})
    note = "" if out else "no LLDP/CDP neighbours reported (enable LLDP or CDP on the device to draw links)"
    return "ok", len(out), {"neighbors": out[:200], "note": note}


# HOST-RESOURCES-MIB (RFC 2790): servers, NAS, printers and some appliances expose it; most switches do not.
HR_CPU = "1.3.6.1.2.1.25.3.3.1.2"           # hrProcessorLoad, % over the last minute, one row per CPU
HR_STORAGE = "1.3.6.1.2.1.25.2.3.1"         # .2 type .3 descr .4 allocation units .5 size .6 used
HR_TYPES = {"1.3.6.1.2.1.25.2.1.4": "disk", "1.3.6.1.2.1.25.2.1.2": "ram"}   # hrStorageFixedDisk / hrStorageRam


def cpu_load(c, th) -> Result:
    loads = [v for v in c.walk(HR_CPU).values() if isinstance(v, int)]
    if not loads:
        return "n_a", None, {"note": "device does not expose HOST-RESOURCES-MIB hrProcessorLoad"}
    avg = round(sum(loads) / len(loads), 1)
    return _level(avg, th), avg, {"cpus": len(loads), "max_cpu_pct": max(loads)}


def storage(c, th) -> Result:
    """Fixed disks and RAM, % used per volume; the worst one sets the status."""
    cols = {k: c.walk(HR_STORAGE + v) for k, v in (("type", ".2"), ("descr", ".3"), ("size", ".5"), ("used", ".6"))}
    vols = []
    for i, t in cols["type"].items():
        size, used = cols["size"].get(i), cols["used"].get(i)
        if HR_TYPES.get(str(t)) and isinstance(size, int) and size > 0 and isinstance(used, int):
            vols.append({"name": _txt(cols["descr"].get(i)) or i, "type": HR_TYPES[str(t)],
                         "used_pct": round(100.0 * used / size, 1)})
    if not vols:
        return "n_a", None, {"note": "device does not expose HOST-RESOURCES-MIB hrStorageTable disks / RAM"}
    vols.sort(key=lambda v: -v["used_pct"])
    worst = vols[0]["used_pct"]
    return _level(worst, th), worst, {"worst": vols[0]["name"], "volumes": vols[:50]}


def connect(creds: Dict[str, Any]) -> "SnmpClient":
    return SnmpClient(creds)


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability":     ("Device reachable (uptime)", "hours up", availability, {"restart_hours": 1}),
    "interfaces_down":  ("Enabled interfaces that are down", "interfaces", interfaces_down, {"warn": 1, "crit": 3}),
    "interface_errors": ("Interface error rate", "% of packets", interface_errors, {"warn": 0.1, "crit": 1}),
    "neighbors":        ("Connected neighbours (LLDP / CDP)", "devices", neighbors, {}),
    "cpu_load":         ("CPU load (HOST-RESOURCES-MIB)", "%", cpu_load, {"warn": 80, "crit": 95}),
    "storage":          ("Disk / memory used, worst volume", "% used", storage, {"warn": 85, "crit": 95}),
}


def run_checks(client, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, client, overrides)
