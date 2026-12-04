"""Vendor drivers: the one place that knows, per network vendor / OS, how to read the running config over SSH
(netcfg backups) and CPU / memory over SNMP (netmon poller). `pick` chooses one from sysObjectID, sysDescr and the
inventory's vendor / OS text; anything unknown falls back to the generic driver (HOST-RESOURCES-MIB, no backup).

Every OID below is read-only (GET / GETNEXT) and every command a fixed `show`-style string.
UPS and printer drivers (kind) also read battery / supply status (netmon/devstate.py).
ponytail: vendor CPU / memory OIDs were taken from the vendors' MIBs, not checked on every model; a device that
does not answer them falls back to HOST-RESOURCES-MIB.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

ENT = "1.3.6.1.4.1."
HR_CPU = "1.3.6.1.2.1.25.3.3.1.2"           # hrProcessorLoad
HR_STORAGE = "1.3.6.1.2.1.25.2.3.1"         # .2 type .3 descr .5 size .6 used
HR_RAM = "1.3.6.1.2.1.25.2.1.2"


@dataclass(frozen=True)
class Driver:
    key: str
    label: str
    enterprises: Tuple[str, ...] = ()        # sysObjectID enterprise numbers
    text: str = ""                           # regex on sysDescr / vendor / OS / name
    backup: Optional[str] = None             # SSH command printing the running config
    cpu: Tuple[str, ...] = ()                # columns walked, average of the numeric rows (%)
    cpu_max: bool = False                    # take the busiest row instead (routing engine, not idle linecards)
    mem_pct: Tuple[str, ...] = ()            # columns already in %
    mem_used_free: Tuple[str, str] = ("", "")    # used / free columns (same units)
    mem_total_free: Tuple[str, str] = ("", "")   # total / free columns
    kind: str = "network"                    # network | ups | printer | nas: ups / printer also read their status tables


# Status tables of UPSes and printers (scalars are walked through their parent column: {"0": value}).
UPS_APC = {"output": ENT + "318.1.1.1.4.1.1",      # upsBasicOutputStatus: 2 onLine, 3 onBattery
           "battery": ENT + "318.1.1.1.2.1.1",     # upsBasicBatteryStatus: 2 normal, 3 batteryLow, 4 fault
           "charge": ENT + "318.1.1.1.2.2.1",      # upsAdvBatteryCapacity %
           "runtime": ENT + "318.1.1.1.2.2.3"}     # upsAdvBatteryRunTimeRemaining (TimeTicks)
UPS_STD = {"output": "1.3.6.1.2.1.33.1.4.1",       # UPS-MIB upsOutputSource: 3 normal, 5 battery
           "battery": "1.3.6.1.2.1.33.1.2.1",      # upsBatteryStatus: 2 normal, 3 low, 4 depleted
           "charge": "1.3.6.1.2.1.33.1.2.4",       # upsEstimatedChargeRemaining %
           "minutes": "1.3.6.1.2.1.33.1.2.3"}      # upsEstimatedMinutesRemaining
PRT_SUPPLY_DESCR = "1.3.6.1.2.1.43.11.1.1.6"       # Printer-MIB prtMarkerSuppliesDescription
PRT_SUPPLY_MAX = "1.3.6.1.2.1.43.11.1.1.8"         # prtMarkerSuppliesMaxCapacity
PRT_SUPPLY_LEVEL = "1.3.6.1.2.1.43.11.1.1.9"       # prtMarkerSuppliesLevel (-3 = some left, -2 = unknown)
PRT_INPUT_DESCR = "1.3.6.1.2.1.43.8.2.1.18"        # prtInputDescription (paper trays)
PRT_INPUT_LEVEL = "1.3.6.1.2.1.43.8.2.1.10"        # prtInputCurrentLevel (0 = empty, -3 = some left)
KIND_COLUMNS = {"ups": (*UPS_APC.values(), *UPS_STD.values()),
                "printer": (PRT_SUPPLY_DESCR, PRT_SUPPLY_MAX, PRT_SUPPLY_LEVEL, PRT_INPUT_DESCR, PRT_INPUT_LEVEL)}
_PRINTER_ENTS = ("11", "1602", "1347", "253", "2435", "367", "18334", "641", "2385", "1129", "236", "2001", "1248")


_CISCO_CPU = (ENT + "9.9.109.1.1.1.1.8",)                                            # cpmCPUTotal5minRev
_CISCO_MEM = (ENT + "9.9.109.1.1.1.1.12", ENT + "9.9.109.1.1.1.1.13")                # cpmCPUMemoryUsed / Free (KB)

# Order matters: the first match wins (NX-OS before IOS, Aruba before generic HP, printers before HP switches).
# Within one sysObjectID enterprise the text decides; with no text match the LAST driver of that enterprise wins.
DRIVERS: Tuple[Driver, ...] = (
    Driver("printer", "Printer (Printer-MIB)", _PRINTER_ENTS,
           r"printer|laserjet|officejet|deskjet|pagewide|jetdirect|imagerunner|i-?sensys|\bir-adv|bizhub|ecosys|taskalfa|"
           r"workcentre|versalink|altalink|phaser|lexmark|brother (hl|mfc|dcp)|ricoh|aficio|epson|sharp mx|oki ?data",
           kind="printer"),
    Driver("cisco_nxos", "Cisco NX-OS", ("9",), r"nx-?os|nexus", "show running-config",
           cpu=(ENT + "9.9.109.1.1.1.1.8",), mem_used_free=(ENT + "9.9.109.1.1.1.1.12", ENT + "9.9.109.1.1.1.1.13")),
    Driver("cisco_asa", "Cisco ASA / Firepower", ("9",), r"adaptive security appliance|\basa\b|firepower|\bftd\b",
           "show running-config", cpu=_CISCO_CPU,
           mem_used_free=(ENT + "9.9.48.1.1.1.5", ENT + "9.9.48.1.1.1.6")),                 # ciscoMemoryPoolUsed / Free
    Driver("cisco_wlc", "Cisco wireless controller", ("14179", "9"), r"cisco controller|wireless lan controller|\bwlc\b|airespace",
           "show run-config commands", cpu=(ENT + "14179.1.1.5.1",),                       # agentCurrentCPUUtilization
           mem_total_free=(ENT + "14179.1.1.5.2", ENT + "14179.1.1.5.3")),                  # agentTotalMemory / FreeMemory
    Driver("cisco_sb", "Cisco Business / Small Business", ("9",), r"small business|\b(sg|sf|cbs|cbw)\d{3}",
           "show running-config", cpu=(ENT + "9.6.1.101.1.9",)),                           # rlCpuUtilDuringLast5Minutes
    Driver("cisco_ios", "Cisco IOS / IOS-XE", ("9",), r"cisco|\bios\b|ios-xe", "show running-config",
           cpu=(ENT + "9.9.109.1.1.1.1.8",),                                        # cpmCPUTotal5minRev
           mem_used_free=(ENT + "9.9.109.1.1.1.1.12", ENT + "9.9.109.1.1.1.1.13")),   # cpmCPUMemoryUsed / Free (KB)
    Driver("juniper_srx", "Juniper SRX firewall", ("2636",), r"\bsrx\d|vsrx", "show configuration | display set",
           cpu=(ENT + "2636.3.1.13.1.8",), cpu_max=True, mem_pct=(ENT + "2636.3.1.13.1.11",)),
    Driver("juniper", "Juniper Junos", ("2636",), r"juniper|junos", "show configuration | display set",
           cpu=(ENT + "2636.3.1.13.1.8",), cpu_max=True, mem_pct=(ENT + "2636.3.1.13.1.11",)),   # jnxOperatingCPU / Buffer
    Driver("fortinet", "Fortinet FortiGate", ("12356",), r"forti", "show full-configuration",
           cpu=(ENT + "12356.101.4.1.3",), mem_pct=(ENT + "12356.101.4.1.4",)),               # fgSysCpuUsage / MemUsage
    Driver("paloalto", "Palo Alto PAN-OS", ("25461",), r"palo ?alto|pan-?os", "show config running"),
    Driver("mikrotik", "MikroTik RouterOS", ("14988",), r"mikrotik|routeros", "/export hide-sensitive"),
    Driver("aruba_controller", "Aruba controller", ("14823",), r"arubaos(?!-?(cx|switch))|aruba controller|mobility (controller|conductor)",
           "show running-config", cpu=(ENT + "14823.2.2.1.1.1.9.1.3",),                       # sysXProcessorLoad
           mem_total_free=(ENT + "14823.2.2.1.1.1.11.1.2", ENT + "14823.2.2.1.1.1.11.1.4")),
    Driver("meraki", "Cisco Meraki", ("29671",), r"meraki"),                                 # cloud-managed: no CLI backup
    Driver("arista", "Arista EOS", ("30065",), r"arista|\beos\b", "show running-config"),     # HOST-RESOURCES CPU / memory
    Driver("dell_os10", "Dell Networking OS10 / PowerConnect", ("674", "6027"),
           r"os10|dell emc networking|force10|powerconnect|dnos|dell networking", "show running-configuration"),
    Driver("ruckus_icx", "Ruckus / Brocade ICX", ("1991",), r"icx|fastiron|ironware|brocade|foundry", "show running-config",
           cpu=(ENT + "1991.1.1.2.1.52",), mem_pct=(ENT + "1991.1.1.2.1.53",)),          # snAgGblCpuUtil5MinAvg / DynMemUtil
    Driver("ruckus_sz", "Ruckus SmartZone", ("25053",), r"smartzone|\bvsz|ruckus"),
    Driver("netgear", "Netgear switch", ("4526",), r"netgear|prosafe", "show running-config"),
    Driver("tplink", "TP-Link Omada / JetStream", ("11863",), r"tp-?link|omada|jetstream", "show running-config",
           cpu=(ENT + "11863.6.4.1.1.1.1.4",), mem_pct=(ENT + "11863.6.4.1.2.1.1.2",)),   # tpSysMonitorCpu5Minutes / Memory
    Driver("dlink", "D-Link switch", ("171",), r"d-?link|\bdgs-|\bdes-|\bdxs-", "show config current_config",
           cpu=(ENT + "171.12.1.1.6.3",)),                                                 # agentCPUutilizationIn5min
    Driver("zyxel", "Zyxel", ("890",), r"zyxel|zywall|\busg ?flex", "show running-config"),
    Driver("sonicwall", "SonicWall", ("8741",), r"sonicwall|sonicos", "show current-config",
           cpu=(ENT + "8741.1.3.1.3",), mem_pct=(ENT + "8741.1.3.1.4",)),                  # sonicCurrentCPUUtil / RAMUtil
    Driver("checkpoint", "Check Point Gaia", ("2620",), r"check ?point|gaia|splat", "show configuration",
           cpu=(ENT + "2620.1.6.7.2.4",),                                                  # procUsage
           mem_total_free=(ENT + "2620.1.6.7.4.3", ENT + "2620.1.6.7.4.5")),               # memTotalReal64 / memFreeReal64
    Driver("watchguard", "WatchGuard Firebox", ("3097",), r"watchguard|fireware|firebox"),
    Driver("sophos", "Sophos Firewall (XG / XGS)", ("2604", "21067"), r"sophos|sfos|cyberoam|\bxgs?\d"),
    Driver("barracuda", "Barracuda", ("20632",), r"barracuda"),
    Driver("f5", "F5 BIG-IP", ("3375",), r"big-?ip|\bf5\b|tmos", "tmsh -q list one-line",
           cpu=(ENT + "3375.2.1.1.2.20.37",)),                                             # sysGlobalHostCpuUsageRatio5m
    Driver("citrix_adc", "Citrix ADC / NetScaler", ("5951",), r"netscaler|citrix adc", "show ns runningConfig",
           cpu=(ENT + "5951.4.1.1.41.1",), mem_pct=(ENT + "5951.4.1.1.41.2",)),            # resCpuUsage / resMemUsage
    Driver("allied", "Allied Telesis AlliedWare Plus", ("207",), r"allied ?telesis|alliedware|aw\+|awplus", "show running-config"),
    Driver("alcatel", "Alcatel-Lucent Enterprise OmniSwitch", ("6486", "800"), r"alcatel|omniswitch|\bos6\d{3}",
           "show configuration snapshot"),
    Driver("cumulus", "Cumulus Linux", ("40310",), r"cumulus", "nv config show -o commands"),
    Driver("vyos", "VyOS", (), r"vyos|vyatta", "show configuration commands"),
    Driver("pfsense", "pfSense / OPNsense", (), r"pfsense|opnsense"),                       # FreeBSD net-snmp: text only
    Driver("synology", "Synology NAS", ("6574",), r"synology|diskstation|rackstation", kind="nas"),
    Driver("qnap", "QNAP NAS", ("24681", "55062"), r"qnap|\bqts\b|\bts-\d", kind="nas"),
    Driver("apc_ups", "APC UPS (PowerNet)", ("318",), r"\bapc\b|smart-ups|powernet|symmetra", kind="ups"),
    Driver("ups", "UPS (UPS-MIB)", ("534", "476", "3808", "935", "705"),
           r"\bups\b|eaton|powerware|liebert|vertiv|cyberpower|riello", kind="ups"),
    Driver("hpe_aruba", "HPE / Aruba switch", ("11", "47196"), r"aruba|procurve|hpe|hewlett|\bhp\b|comware",
           "show running-config", cpu=(ENT + "11.2.14.11.5.1.9.6.1",),                        # hpSwitchCpuStat
           mem_total_free=(ENT + "11.2.14.11.5.1.1.2.1.1.1.5", ENT + "11.2.14.11.5.1.1.2.1.1.1.6")),
    Driver("ubiquiti", "Ubiquiti / UniFi", ("41112", "4413"), r"ubiquiti|unifi|ubnt|edgeos|edgeswitch",
           "show configuration commands"),
    Driver("extreme", "Extreme EXOS", ("1916",), r"extreme|exos|extremexos", "show configuration",
           cpu=(ENT + "1916.1.32.1.2",),                                                       # extremeCpuMonitorTotalUtilization
           mem_total_free=(ENT + "1916.1.32.2.2.1.2", ENT + "1916.1.32.2.2.1.3")),
    Driver("huawei", "Huawei VRP", ("2011",), r"huawei|\bvrp\b", "display current-configuration",
           cpu=(ENT + "2011.5.25.31.1.1.1.1.5",), cpu_max=True, mem_pct=(ENT + "2011.5.25.31.1.1.1.1.7",)),
)
GENERIC = Driver("generic", "Generic (HOST-RESOURCES-MIB)")
BY_KEY = {d.key: d for d in (*DRIVERS, GENERIC)}


def _enterprise(oid: Optional[str]) -> Optional[str]:
    o = str(oid or "").lstrip(".")
    return o[len(ENT):].split(".")[0] if o.startswith(ENT) else None


def pick(sys_object_id: Optional[str] = None, sys_descr: Optional[str] = None, vendor: Optional[str] = None,
         os: Optional[str] = None, name: Optional[str] = None) -> Driver:
    """The driver for a device. sysObjectID's enterprise narrows the candidates; the text picks among them
    (Cisco NX-OS vs IOS). With no SNMP identity the inventory text alone decides."""
    text = " ".join(str(x) for x in (sys_descr, vendor, os, name) if x).lower()
    ent = _enterprise(sys_object_id)
    if ent:
        cands = [d for d in DRIVERS if ent in d.enterprises]
        if cands:
            return next((d for d in cands if d.text and re.search(d.text, text)), cands[-1] if len(cands) > 1 else cands[0])
    return next((d for d in DRIVERS if d.text and re.search(d.text, text)), GENERIC)


def columns(d: Driver) -> Tuple[str, ...]:
    """Every column this driver walks (the branch collector reads them for the server's replay)."""
    return tuple(c for c in (*d.cpu, *d.mem_pct, *d.mem_used_free, *d.mem_total_free, *KIND_COLUMNS.get(d.kind, ())) if c)


def columns_by_enterprise() -> Dict[str, list]:
    out: Dict[str, list] = {}
    for d in DRIVERS:
        for e in d.enterprises:
            out.setdefault(e, [])
            out[e] += [c for c in columns(d) if c not in out[e]]
    return out


# ─── CPU / memory over SNMP ──────────────────────────────────────────────────

def _nums(rows: Dict[str, Any]) -> list:
    return [v for v in (rows or {}).values() if isinstance(v, int) and not isinstance(v, bool)]


def _walk_all(client, oids) -> list:
    return [n for oid in oids for n in _nums(client.walk(oid))]


def _hr_mem(client) -> Optional[float]:
    types, size, used = (client.walk(HR_STORAGE + c) for c in (".2", ".5", ".6"))
    for i, t in types.items():
        if str(t) == HR_RAM and isinstance(size.get(i), int) and size[i] > 0 and isinstance(used.get(i), int):
            return round(100.0 * used[i] / size[i], 1)
    return None


def cpu_mem(client, d: Driver) -> Tuple[Optional[float], Optional[float]]:
    """(cpu %, memory %) for one device, None where the device does not expose it. Falls back to HOST-RESOURCES."""
    cpu = mem = None
    vals = [v for v in _walk_all(client, d.cpu) if 0 <= v <= 100]
    if not vals:
        vals = [v for v in _nums(client.walk(HR_CPU)) if 0 <= v <= 100]
    elif d.cpu_max:
        vals = [max(vals)]
    if vals:
        cpu = round(sum(vals) / len(vals), 1)
    if d.mem_pct:
        m = [v for v in _walk_all(client, d.mem_pct) if 0 <= v <= 100]
        mem = float(max(m)) if m else None
    for (a, b), used_free in ((d.mem_used_free, True), (d.mem_total_free, False)):
        if mem is None and a:
            x, y = sum(_walk_all(client, (a,))), sum(_walk_all(client, (b,)))
            total = x + y if used_free else x
            used = x if used_free else x - y
            mem = round(100.0 * used / total, 1) if total > 0 and used >= 0 else None
    if mem is None:
        mem = _hr_mem(client)
    return cpu, mem
