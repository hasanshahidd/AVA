# Ported from Avacom (avacom/rca/fault_map/signals.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Which part of a system a component is, and what kind of fault the evidence shows on it, for the fault map
(``grc.modules.helpdesk_native.rca.rca.fault_map``).

A component's module comes from the first rule that names one:
1. its service in the Service Topology: the category, then the tags, then the manufacturer;
2. the tools that recorded it, for tools that watch one layer only: NetFlow, SNMP or a network vendor is
   Network, a database audit Database, VMware Compute, a storage array Storage, a security tool Security.
   General monitoring (SolarWinds, Zabbix, Prometheus, Datadog, Splunk, Dynatrace, MSN...) watches every
   layer, so it names none;
3. an alert's category label, and for the component the RCA names, the RCA's category;
4. its name, then its service's: rtr, sw, fw, wan, dns... Network; db, pg, ora, sql, redis... Database;
   vm, esx, lnx, win... Compute; san, nas, nfs... Storage; hsm, waf, ldap, idp... Security. A payment switch
   (atm-sw, card-switch) is an application. Anything else is Application.

A fault's kind comes from the evidence about the component, the first kind that shows:
- down: an alert or log line says down, offline, unreachable, not responding, failed over, rebooted;
- capacity: a disk, volume, heap or table space full, or a series of one over its threshold;
- change: a deployment, a configuration or policy change, a maintenance, an override;
- threshold_exceeded: a metric series that reached its threshold, as its value against it;
- errors: error lines or failures;
- other: none of these.
A change comes before a series over its threshold: the series shows what the change did. A link that
flaps is unstable, not down.
"""

import re
from dataclasses import dataclass
from typing import Iterable, Literal

from grc.modules.helpdesk_native.rca.rca.correlation import host_key

MODULES = ("Application", "Database", "Compute", "Storage", "Network", "Security", "External")
ModuleName = Literal["Application", "Database", "Compute", "Storage", "Network", "Security", "External"]
FaultKind = Literal["down", "capacity", "change", "threshold_exceeded", "errors", "other"]
FAULT_ORDER: tuple[FaultKind, ...] = ("down", "capacity", "change", "threshold_exceeded", "errors")
FAULT_NAMES = {"down": "Down or unreachable", "capacity": "Capacity full", "change": "Change",
               "threshold_exceeded": "Threshold exceeded", "errors": "Errors", "other": "Fault"}
MAX_LABEL = 80
ERROR_SEVERITIES = frozenset({"error", "high", "critical", "alert", "emergency", "fatal"})

# --- modules ----------------------------------------------------------------------------------------------
# words of a name, a category or a tag, and the module each points to; the first module with a word wins
_WORDS: tuple[tuple[ModuleName, frozenset[str]], ...] = (
    ("Security", frozenset({"hsm", "waf", "ids", "ips", "siem", "ad", "ldap", "ldaps", "idp", "iam", "sso", "pki",
                            "kms", "vault", "identity", "directory", "radius", "tacacs", "pam", "security",
                            "authentication", "crypto"})),
    ("Network", frozenset({"rtr", "router", "routers", "sw", "switch", "switches", "fw", "firewall", "firewalls",
                           "lb", "wan", "lan", "mpls", "dns", "vpn", "proxy", "nat", "bgp", "network",
                           "networking", "balancer", "loadbalancer"})),
    ("Storage", frozenset({"san", "nas", "nfs", "stor", "storage", "lun", "array", "backup", "netapp"})),
    ("Database", frozenset({"db", "dbs", "pg", "postgres", "postgresql", "ora", "oracle", "sql", "mysql", "mssql",
                            "mongo", "mongodb", "redis", "cache", "replica", "database", "databases"})),
    ("Compute", frozenset({"vm", "vms", "esx", "esxi", "lnx", "linux", "win", "windows", "hyperv", "kube",
                           "kubernetes", "hypervisor", "vdi", "compute", "server", "servers", "virtualization",
                           "virtualisation", "container", "containers"})),
    ("External", frozenset({"ext", "external", "partner", "vendor", "thirdparty", "carrier", "isp", "saas"})),
    ("Application", frozenset({"app", "application", "applications", "api", "web", "middleware", "broker", "mq",
                               "queue", "esb"})),
)
# a switch that moves payments, not packets
_PAYMENT_SWITCH = re.compile(r"\b(?:atm|card|pos|eft|pay\w*)[\s_-]*(?:sw|switch)\b")
# tools that watch one layer only; general monitoring names no module
_TOOLS: dict[str, ModuleName] = {
    **dict.fromkeys(("netflow", "sflow", "snmp", "snmptrap", "cisco", "meraki", "juniper", "arista",
                     "thousandeyes", "kentik", "infoblox", "paloalto", "fortinet", "fortigate", "checkpoint", "f5"),
                    "Network"),
    **dict.fromkeys(("pgaudit", "postgres", "postgresql", "oracle", "mysql", "mssql", "sqlserver", "mongodb",
                     "db2"), "Database"),
    **dict.fromkeys(("vmware", "vcenter", "vsphere", "nutanix", "hyperv", "kubernetes", "openshift"), "Compute"),
    **dict.fromkeys(("netapp", "purestorage", "emc", "isilon", "hitachi"), "Storage"),
    **dict.fromkeys(("wazuh", "crowdstrike", "qradar", "sentinel", "imperva", "cyberark"), "Security"),
}
_MANUFACTURERS: tuple[tuple[ModuleName, re.Pattern], ...] = (
    ("Network", re.compile(r"(?i)\b(cisco|juniper|arista|fortinet|palo ?alto|check ?point|f5|aruba|mikrotik)\b")),
    ("Storage", re.compile(r"(?i)\b(netapp|pure ?storage|emc|hitachi|isilon)\b")),
    ("Compute", re.compile(r"(?i)\b(vmware|nutanix)\b")),
    ("Security", re.compile(r"(?i)\b(thales|entrust|utimaco|gemalto)\b")),
)
# the RCA's categories that name a module; the others (capacity, change, infrastructure...) name none
RCA_CATEGORIES: dict[str, ModuleName] = {"network": "Network", "database": "Database", "security": "Security",
                                         "application": "Application"}
_LETTERS = re.compile(r"[a-z]+")


def _module_of_words(text: str) -> ModuleName | None:
    text = (text or "").lower()
    if _PAYMENT_SWITCH.search(text):
        return "Application"
    words = set(_LETTERS.findall(text))
    return next((module for module, known in _WORDS if words & known), None)


def _tool(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


@dataclass(frozen=True)
class Facts:
    """What is known about a component to place it: its name, its service's name, its topology entry and
    the tools and categories its alerts and evidence carry."""

    name: str
    service: str | None = None
    category: str | None = None
    tags: tuple[str, ...] = ()
    manufacturer: str | None = None
    tools: tuple[str, ...] = ()
    alert_categories: tuple[str, ...] = ()
    rca_category: str | None = None


def module_of(facts: Facts) -> tuple[ModuleName, str]:
    """The component's module and the rule that placed it: topology, tool, category or name."""
    for text in (facts.category, " ".join(facts.tags)):
        if text and (module := _module_of_words(text)):
            return module, "topology"
    for module, maker in _MANUFACTURERS:
        if facts.manufacturer and maker.search(facts.manufacturer):
            return module, "topology"
    for tool in facts.tools:
        if module := _TOOLS.get(_tool(tool)):
            return module, "tool"
    for category in (*facts.alert_categories, facts.rca_category):
        if category and (module := RCA_CATEGORIES.get(category.strip().lower()) or _module_of_words(category)):
            return module, "category"
    for name in (facts.name, facts.service):
        if name and (module := _module_of_words(name)):
            return module, "name"
    return "Application", "name"


# --- faults -----------------------------------------------------------------------------------------------
_FLAP = re.compile(r"(?i)flap|updown|\bdown and up\b|\bup and down\b")
# a reason code in quotes ("declined: 'issuer unavailable'") is what another system answered
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|‘[^’]*’|“[^”]*”")
_PAREN = re.compile(r"\(([^()]*)\)")
# "down 44%" and "down to 41 GB" are a fall, not an outage
_DOWN = re.compile(r"(?i)\b(?:(?:is |went |link |gone )?down\b(?!\s*(?:[\d(%]|to\b|by\b|from\b))|offline|unreachable"
                   r"|not respond\w*"
                   r"|unresponsive|no response|stopped responding|not available|unavailable|failed over|failover"
                   r"|reboot(?:ed|ing)?|crash(?:ed|es)?|connection refused|lost connectivity|outage)")
_CAPACITY = re.compile(r"(?i)\b(?:no space left|out of (?:disk|space|memory)|outofmemory|oom|gc overhead limit"
                       r"|full\b(?!\s+(?:gc|scan|sync|backup|load|text|name|table scan))|exhausted|quota exceeded"
                       r"|at 100 ?%)")
_CHANGE = re.compile(r"(?i)\b(?:deploy(?:ed|ment|ing)?|releas(?:e|ed) v?\d|rolled out|roll-?out|upgrad(?:e|ed|ing)"
                     r"|patch(?:ed|ing)|config(?:uration)? (?:change\w*|set|update\w*)|changed by|change (?:request|"
                     r"ticket)|chg\d+|policy installed|rule \S+ added|added rule|signature update|applied "
                     r"automatically|firmware update|maintenance|override|modified by|replaced with)")
_ERRORS = re.compile(r"(?i)\b(?:errors?|fail(?:ed|s|ure|ures|ing)?|denied|deny|rejected|exception|timed out"
                     r"|time-?outs?|mismatch|expired|refused|servfail|flap\w*|crc|abort\w*|corrupt\w*|panic)\b")
_CHANGE_CATEGORIES = frozenset({"change", "configuration", "deployment", "config"})
# a series of a resource that fills up, not of how busy it is
_CAPACITY_METRIC = re.compile(r"(?i)(disk|volume|\bfs\b|filesystem|space|storage|mem|heap|tablespace|temp|inode"
                              r"|quota|swap)")
_USAGE_METRIC = re.compile(r"(?i)(used|usage|full|free|avail|size|bytes)")
_BUSY_METRIC = re.compile(r"(?i)(wait|latency|iops|throughput|read|write)")
_CLAUSES = re.compile(r"\s*(?:;|:\s|\.\s|\s[-–—]\s)\s*")
_QUIET_SEVERITIES = frozenset({"debug", "low", "info", "informational", "notice"})
# a host as banks name them: letters, then parts, the last one a number (sag-01, dr-nas-01, fw-dc1-01)
_HOSTISH = re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)*-\d+\b")


@dataclass(frozen=True)
class Fault:
    kind: FaultKind
    label: str
    evidence: tuple[str, ...]  # the ids it was read from


def _clip(text: str, limit: int = MAX_LABEL) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _number(value: float) -> str:
    return f"{round(value):d}" if abs(value) >= 100 else f"{round(value, 1):g}"


def series_label(series: dict) -> str:
    """A series against its threshold: "cpu.utilization_pct 97% > 90%", "latency_ms 140 > 30 ms"."""
    unit = str(series.get("unit") or "")
    top = series["max"].get("value") if isinstance(series.get("max"), dict) else None
    threshold = series.get("threshold")
    metric = series.get("metric") or "metric"
    if isinstance(threshold, bool) or isinstance(top, bool) or not isinstance(top, (int, float)):
        return _clip(metric)
    if unit == "%" or unit.startswith("/"):  # 97% > 90%, 1829/min > 100/min
        against = f" > {_number(threshold)}{unit}" if isinstance(threshold, (int, float)) else ""
        return _clip(f"{metric} {_number(top)}{unit}{against}")
    words = f" {unit}" if unit else ""  # 14.1 > 5 sessions
    against = f" > {_number(threshold)}" if isinstance(threshold, (int, float)) else ""
    return _clip(f"{metric} {_number(top)}{against}{words}")


def _clauses(text: str) -> list[str]:
    """A line's parts: what stands outside brackets first, then what stands in them."""
    text = str(text or "")
    outer = " ".join(_PAREN.sub(" ", text).split())
    parts = _CLAUSES.split(outer) + [part for inner in _PAREN.findall(text) for part in _CLAUSES.split(inner)]
    return [part.strip() for part in parts if part.strip()]


def clause(text: str, rule: re.Pattern) -> str:
    """The part of a line that says what the rule found: "Controller A offline", not the whole line."""
    found = next((part for part in _clauses(text) if rule.search(part)), None)
    return _clip(found or text)


def capacity_series(series: dict) -> bool:
    metric = str(series.get("metric") or "")
    return bool(_CAPACITY_METRIC.search(metric) and _USAGE_METRIC.search(metric) and not _BUSY_METRIC.search(metric))


@dataclass(frozen=True)
class Item:
    """One piece of evidence about a component: an alert, a log line (pattern or record) or a series."""

    id: str
    kind: Literal["alert", "pattern", "record", "metric"]
    texts: tuple[str, ...] = ()      # what it says, most telling first
    severity: str | None = None
    category: str | None = None      # a record's category (audit, change, network...)
    series: dict | None = None


_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")


def _about_another(kind: FaultKind, text: str, own: str, foreign: frozenset[str]) -> bool:
    """Whether words speak of another host and not this one: "NFS server dr-nas-01 not responding" in a log line
    of db-core-01 shows dr-nas-01 down, not db-core-01. A host the map does not know counts too when the words
    say it is down ("remote host sag-01 not available")."""
    lowered = text.lower()
    words = {host_key(word.rstrip("._-")) for word in _NAME.findall(lowered)}
    if own in words:
        return False
    return bool(words & foreign) or (kind == "down" and any(name != own for name in _HOSTISH.findall(lowered)))


def _text_fault(item: Item, own: str = "", foreign: frozenset[str] = frozenset()) -> list[tuple[FaultKind, str]]:
    """The kinds of fault one alert or log line shows, each with the words that show it. A routine log line
    (info, notice) shows no errors, whatever its words."""
    quiet = item.kind in ("pattern", "record") and (item.severity or "").lower() in _QUIET_SEVERITIES
    found: list[tuple[FaultKind, str]] = []
    for text in (_QUOTED.sub(" ", text) for text in item.texts):
        if _DOWN.search(text) and not _FLAP.search(text):
            found.append(("down", clause(text, _DOWN)))
        if _CAPACITY.search(text):
            found.append(("capacity", clause(text, _CAPACITY)))
        if _CHANGE.search(text):
            found.append(("change", clause(text, _CHANGE)))
        if _ERRORS.search(text) and not quiet:
            found.append(("errors", clause(text, _ERRORS)))
    if (item.category or "").lower() in _CHANGE_CATEGORIES and item.texts:
        found.append(("change", _clip(item.texts[0])))
    if (item.severity or "").lower() in ERROR_SEVERITIES and item.kind in ("pattern", "record") and item.texts:
        found.append(("errors", clause(item.texts[0], _ERRORS) if _ERRORS.search(item.texts[0])
                      else _clip(item.texts[0])))
    return [(kind, label) for kind, label in found if not _about_another(kind, label, own, foreign)]


def _series_fault(item: Item) -> list[tuple[FaultKind, str]]:
    series = item.series or {}
    if not series.get("crossed_at"):
        return []
    kind: FaultKind = "capacity" if capacity_series(series) else "threshold_exceeded"
    return [(kind, series_label(series))]


# which item gives a kind its label: alerts are written for people, records hold the concrete values
_LABEL_ORDER = {"metric": 0, "alert": 1, "record": 2, "pattern": 3}


def fault_of(items: Iterable[Item], fallback: str | None = None, own: str = "",
             foreign: frozenset[str] = frozenset()) -> Fault | None:
    """The kind of fault the items show on the component ``own`` and a short label for it. Words that name
    one of the ``foreign`` hosts and not ``own`` speak of that host. ``fallback`` (the RCA's component or
    category, for the root) labels a fault no item shows; None when nothing shows one and there is none."""
    signals: dict[FaultKind, list[tuple[int, str, str]]] = {}
    for position, item in enumerate(items):
        found = _series_fault(item) if item.kind == "metric" else _text_fault(item, own, foreign)
        for kind, label in found:  # the first item of the most telling kind, then the shortest words
            signals.setdefault(kind, []).append((_LABEL_ORDER[item.kind] * 1000 + position, len(label), label,
                                                 item.id))
    for kind in FAULT_ORDER:
        if kind in signals:
            ranked = sorted(signals[kind])
            ids = tuple(dict.fromkeys(item_id for *_, item_id in ranked))
            return Fault(kind=kind, label=ranked[0][2], evidence=ids)
    if fallback:
        return Fault(kind="other", label=_clip(fallback), evidence=())
    return None
