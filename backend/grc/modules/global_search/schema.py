"""THE whitelist of the search engine: every entity, field, operator, relation, sort and group key.

Nothing outside this file can be named in a query: qparse.validate_tree() rejects any entity, field,
operator or relation that is not declared here, and the engine only ever reads values through the
accessor registered for a declared field (data.py). No SQL is built from user input anywhere.

To add a searchable field: declare it here, add its accessor in data.py (ACCESSORS). To add an
entity: declare it here, add a loader + hit builder in data.py, and (optionally) edges to others.
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Dict, Optional, Tuple

from grc.feature_flags import AI_GOVERNANCE_ENABLED

from .permissions import FEATURE_OFF

# Operators allowed per field type; any condition may also carry `not: true`.
# Text syntax: `k:v` = the type's first operator, `k=v` eq, `-k:v` / `k!=v` negated,
# `k<v` `k<=v` `k>v` `k>=v` comparisons (numbers and versions only).
OPS: Dict[str, Tuple[str, ...]] = {
    "text": ("contains", "eq"),
    "enum": ("eq",),                               # value may be a comma list: any of
    "bool": ("eq",),
    "number": ("eq", "lt", "lte", "gt", "gte"),
    "version": ("contains", "eq", "lt", "lte", "gt", "gte"),
    "pkg": ("contains", "eq"),                     # NAME match; an optional version test rides in vop/version
    "ip": ("contains", "eq", "cidr"),              # contains = starts with ("10.0.4.")
}
VERSION_OPS = ("eq", "ne", "lt", "lte", "gt", "gte")
SEVERITIES = ("critical", "high", "medium", "low", "info")

MAX_DEPTH = 3            # root + two nested relation levels
MAX_CONDITIONS = 40      # across the whole tree
MAX_VALUE_LEN = 200
MAX_LIMIT = 5000         # rows per request (CSV export pages at this size)


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    type: str = "text"
    options: Tuple[str, ...] = ()
    aliases: Tuple[str, ...] = ()
    group: str = "General"          # builder section: Identity / Hardware / Software / Network / Risk ...
    hint: str = ""                  # example shown in the palette empty state
    facet: bool = False             # offered as a facet / "in common" / group-by


@dataclass(frozen=True)
class Entity:
    key: str
    label: str                      # singular, lower case
    plural: str
    aliases: Tuple[str, ...]
    permission: Optional[str]       # None = any signed-in tenant user
    page: str                       # module page ("see all in module")
    kit: Optional[str] = None       # entity key in the frontend kit registry (drill drawer), if any
    fields: Tuple[Field, ...] = ()
    relations: Tuple[str, ...] = () # related entity keys, in display order
    columns: Tuple[Tuple[str, str], ...] = ()   # (cell key, header) of the Explore table
    sorts: Tuple[str, ...] = ()     # besides "title" and every relation key
    default_sort: str = "title"
    in_palette: bool = True
    _by_name: Dict[str, Field] = dc_field(default_factory=dict, compare=False, repr=False)

    def field(self, name: str) -> Optional[Field]:
        if name == "id":
            return ID_FIELD
        if not self._by_name:
            for f in self.fields:
                for n in (f.key,) + f.aliases:
                    self._by_name[n] = f
        return self._by_name.get(name)


F = Field
ID_FIELD = Field("id", "ID", "text", group="Identity")     # every entity: exact row id (`id=296`)
_SEV = F("sev", "Severity", "enum", SEVERITIES, ("severity",), "Risk", "sev:critical", True)

ENTITIES: Dict[str, Entity] = {e.key: e for e in (
    Entity(
        "assets", "asset", "assets", ("asset", "system", "systems", "inventory"),
        "assets:asset_inventory:*", "/assets", kit="assets",
        relations=("findings", "cves", "advisories", "packages", "services", "agents", "hosts", "pentest_findings", "pentest_runs",
                   "ai_items"),
        columns=(("kind", "Type"), ("os", "Operating system"), ("ip", "IP"), ("owner", "Owner")),
        sorts=("ram", "cores", "disk"), default_sort="-findings",
        fields=(
            F("name", "Name / host name", aliases=("asset", "hostname", "fqdn"), group="Identity", hint="asset:web-01"),
            F("ip", "IP address", "ip", group="Network", hint="ip:10.0.4."),
            F("mac", "MAC address", group="Network", hint="mac:14:85:7f"),
            F("port", "Open port", "number", group="Network", hint="port:445"),
            F("serial", "Serial number", group="Identity"),
            F("owner", "Owner / assigned user", group="Ownership", hint="owner:ali", facet=True),
            F("dept", "Department", aliases=("department",), group="Ownership", hint="dept:finance", facet=True),
            F("team", "Owning team", group="Ownership", facet=True),
            F("kind", "Asset type", aliases=("assettype",), group="Identity", facet=True),
            F("crit", "Criticality", "enum", ("critical", "high", "medium", "low"), ("criticality",), "Risk", facet=True),
            F("exposed", "Internet-facing", "bool", aliases=("internet", "internet_facing"), group="Risk", hint="exposed:yes", facet=True),
            F("scan", "Discovery", "enum", ("easm", "credential", "uncredential"), group="Identity", facet=True),
            F("env", "Environment", aliases=("environment",), group="Identity", facet=True),
            F("location", "Location", group="Identity"),
            F("status", "Status", group="Identity"),
            F("seen", "Last seen (days ago)", "number", aliases=("last_seen",), group="Identity", hint="seen<=30"),
            F("os", "Operating system", group="Software", hint='os:"Windows Server 2019"', facet=True),
            F("build", "OS build", "version", aliases=("osbuild",), group="Software", hint="build<22631", facet=True),
            F("osver", "OS version", "version", aliases=("osversion",), group="Software", facet=True),
            F("kernel", "Kernel", "version", group="Software", facet=True),
            F("pkg", "Installed package", "pkg", aliases=("package", "software"), group="Software", hint="pkg:openssl<3.0.8", facet=True),
            F("service", "Service", aliases=("svc",), group="Software", hint="service:spooler"),
            F("user", "Local user", aliases=("localuser",), group="Software"),
            F("vendor", "Manufacturer", aliases=("manufacturer",), group="Hardware", facet=True),
            F("model", "Model", group="Hardware", facet=True),
            F("cpu", "CPU model", group="Hardware", hint="cpu:i5-1145G7", facet=True),
            F("cores", "CPU cores", "number", group="Hardware"),
            F("ram", "Memory (GB)", "number", aliases=("memory",), group="Hardware", hint="ram>=16", facet=True),
            F("disk", "Storage (GB)", "number", aliases=("storage",), group="Hardware"),
            F("bios", "Firmware / BIOS version", "version", aliases=("firmware",), group="Hardware", hint="bios<1.25", facet=True),
            F("gpu", "GPU", group="Hardware", facet=True),
        ),
    ),
    Entity(
        "findings", "finding", "findings", ("finding", "vuln", "vulns", "vulnerability", "vulnerabilities"),
        "vulnerabilities:vulnerability_register:*", "/vulnerabilities", kit="findings",
        relations=("assets", "cves", "advisories", "tickets", "packages"),   # packages last: `pkg:` keeps meaning "on assets with"
        columns=(("sev", "Severity"), ("cve", "CVE"), ("cvss", "CVSS"), ("status", "Status"), ("age", "Age")),
        sorts=("sev", "cvss", "epss", "age"), default_sort="-sev",
        fields=(
            F("title", "Title", group="Finding"),
            _SEV,
            F("cve", "CVE", group="Finding", hint="cve:CVE-2024-3094"),
            F("kev", "CISA KEV", "bool", group="Risk", hint="kev:yes", facet=True),
            F("exploit", "Public exploit", "bool", group="Risk", facet=True),
            F("epss", "EPSS (0-1)", "number", group="Risk"),
            F("cvss", "CVSS", "number", group="Risk"),
            F("is", "State", "enum", ("open", "closed", "any"), group="Finding", hint="is:open"),
            F("status", "Status", aliases=("finding_status",), group="Finding", facet=True),
            F("source", "Source", group="Finding", facet=True),
            F("age", "Age (days)", "number", group="Finding"),
            F("host", "Affected host", group="Finding"),
            F("component", "Affected component", aliases=("plugin",), group="Finding"),
            F("port", "Port", "number", group="Finding"),
            F("vuln", "Finding ID", group="Finding"),
        ),
    ),
    Entity(
        "cves", "CVE", "CVEs", ("cve",), "vulnerabilities:vulnerability_register:*", "/vulnerabilities",
        relations=("findings", "assets", "advisories", "tickets"),
        columns=(("sev", "Worst severity"), ("kev", "KEV"), ("epss", "EPSS")),
        sorts=("sev", "epss"), default_sort="-findings",
        fields=(F("cve", "CVE ID", group="CVE", hint="cve:CVE-2024-3094"), _SEV,
                F("kev", "CISA KEV", "bool", group="Risk", facet=True), F("epss", "EPSS (0-1)", "number", group="Risk")),
    ),
    Entity(
        "advisories", "advisory", "advisories", ("advisory",), "vulnerabilities:vulnerability_register:*", "/advisories",
        kit="advisories", relations=("cves", "assets", "findings"),
        columns=(("sev", "Severity"), ("status", "Status"), ("ref", "Reference"), ("published", "Published")),
        sorts=("sev", "published"), default_sort="-published",
        fields=(F("title", "Title", group="Advisory"), _SEV, F("status", "Status", group="Advisory", facet=True),
                F("cve", "CVE", group="Advisory"), F("product", "Affected product", group="Advisory"),
                F("ref", "Reference", group="Advisory")),
    ),
    Entity(
        "hosts", "discovered host", "discovered hosts", ("host", "device", "devices", "discovered", "discovery"),
        "assets:asset_inventory:*", "/asset-discovery", kit="hosts", relations=("assets",),
        columns=(("ip", "IP"), ("mac", "MAC"), ("vendor", "Vendor"), ("ports", "Open ports"), ("inventory", "In inventory")),
        sorts=("ports",), default_sort="title",
        fields=(F("name", "Host name", aliases=("host", "hostname"), group="Host"), F("ip", "IP address", "ip", group="Host", hint="ip:192.168.1."),
                F("mac", "MAC address", group="Host"), F("vendor", "Vendor", group="Host", facet=True),
                F("os", "OS guess", group="Host", facet=True), F("port", "Open port", "number", group="Host", hint="port:3389"),
                F("kind", "Device type", group="Host", facet=True),
                F("inventory", "In inventory", "bool", aliases=("managed",), group="Host", hint="inventory:no", facet=True),
                F("source", "Found by", "enum", ("cidr", "external"), group="Host", facet=True)),
    ),
    Entity(
        "packages", "package", "packages", ("package", "pkg", "software"), "assets:asset_inventory:*", "/assets",
        kit="packages", relations=("assets", "findings"),
        columns=(("version", "Version"), ("publisher", "Publisher")), sorts=("version",), default_sort="-assets",
        fields=(F("pkg", "Package", "pkg", aliases=("name", "package"), group="Package", hint="pkg:firefox>=90"),
                F("version", "Version", "version", group="Package"), F("publisher", "Publisher", group="Package", facet=True)),
    ),
    Entity(
        "services", "service", "services", ("service", "svc"), "assets:asset_inventory:*", "/assets",
        kit="services", relations=("assets",),
        columns=(("state", "State"), ("start", "Start mode"), ("account", "Runs as")), default_sort="-assets",
        fields=(F("service", "Service", aliases=("name",), group="Service", hint="service:winrm"),
                F("state", "State", group="Service", facet=True), F("start", "Start mode", group="Service", facet=True),
                F("account", "Runs as", group="Service", facet=True)),
    ),
    Entity(
        "agents", "agent", "agents", ("agent",), "assets:asset_inventory:*", "/assets?tab=agents", kit="agents",
        relations=("assets",), columns=(("status", "Status"), ("os", "OS"), ("version", "Version"), ("ip", "IP")),
        fields=(F("name", "Agent / host name", aliases=("host",), group="Agent"), F("ip", "IP address", "ip", group="Agent"),
                F("status", "Status", group="Agent", facet=True), F("os", "OS", group="Agent", facet=True),
                F("version", "Agent version", "version", group="Agent")),
    ),
    Entity(
        "pentest_runs", "pentest run", "pentest runs", ("pentest", "run", "runs", "pentestrun"), "pentest:workspace:view",
        "/pentest", kit="pentestRuns", relations=("assets", "pentest_findings"),
        columns=(("status", "Status"), ("phase", "Phase"), ("mode", "Mode"), ("by", "Started by")), default_sort="-id",
                fields=(F("status", "Status", group="Run", facet=True), F("phase", "Phase", group="Run", facet=True),
                F("mode", "Mode", group="Run", facet=True), F("by", "Started by", group="Run")),
    ),
    Entity(
        "pentest_findings", "pentest finding", "pentest findings", ("pentestfinding", "pentest-finding", "exploit"),
        "pentest:workspace:view", "/pentest", kit="pentestFindings", relations=("assets", "pentest_runs"),
        columns=(("sev", "Severity"), ("cve", "CVE"), ("port", "Port"), ("status", "Exploit status")), sorts=("sev",),
        default_sort="-sev",
        fields=(F("title", "Title", group="Finding"), _SEV, F("cve", "CVE", group="Finding"), F("port", "Port", "number", group="Finding"),
                F("exploitable", "Exploitable", "bool", group="Finding", facet=True), F("status", "Exploit status", group="Finding", facet=True)),
    ),
    Entity(
        # AI Discovery (modules/ai_inventory): one row per (host, catalogue key), as the AI view lists them
        "ai_items", "AI tool", "AI tools", ("ai", "aitool", "ai_tool", "ai-tool"),
        "assets:asset_inventory:*" if AI_GOVERNANCE_ENABLED else FEATURE_OFF,  # CAIVA_AI_GOVERNANCE=off: never searched
        "/assets?tab=ai", relations=("assets",),
        columns=(("category", "Category"), ("host", "Host"), ("approval", "Approval"), ("reachable", "Reachable from the network")),
        fields=(F("name", "AI tool", aliases=("tool",), group="AI", hint="tool:ollama"),
                F("category", "Category", group="AI", facet=True),
                F("approval", "Approval", "enum", ("approved", "approved_with_conditions", "rejected", "unreviewed"),
                  group="AI", hint="approval:unreviewed", facet=True),
                F("reachable", "Reachable from the network", "bool", group="AI", hint="reachable:yes", facet=True),
                F("running", "Running", "bool", group="AI", facet=True),
                F("provider", "Provider", group="AI", facet=True),
                F("user", "User", group="AI"),
                F("model", "Model", group="AI", hint="model:llama")),
    ),
    Entity(
        "tickets", "linked ticket", "linked tickets", ("ticket",), "helpdesk:tickets:view", "/helpdesk/tickets",
        relations=("findings", "cves"), columns=(("status", "Status"), ("kind", "Kind")), in_palette=False,
        fields=(F("ref", "Ticket", group="Ticket"), F("status", "Status", group="Ticket", facet=True)),
    ),
)}

# `type:<alias>` -> entity key
TYPE_ALIASES: Dict[str, str] = {}
for _e in ENTITIES.values():
    for _n in (_e.key, _e.plural.replace(" ", ""), _e.label.replace(" ", "")) + _e.aliases:
        TYPE_ALIASES.setdefault(_n.lower(), _e.key)

# Every word that is a qualifier somewhere; anything else before a ':' is plain text ("http://x").
ALL_KEYS = {"id"} | {n for _e in ENTITIES.values() for _f in _e.fields for n in (_f.key,) + _f.aliases}

# Order in which the palette shows module groups.
PALETTE_ORDER = ("assets", "findings", "cves", "advisories", "hosts", "packages", "services", "agents",
                 "pentest_runs", "pentest_findings", "ai_items")


# ---------------------------------------------------------------- the Filters panel (plain language)
# What the palette and Explore offer under "What to search": (key, name, heading of its result group, meaning).
# Keys are entity keys, the SIMPLE palette sources (data.SIMPLE) and "tickets" (Help Desk, searched by the frontend).
TYPE_WORDS: Tuple[Tuple[str, str, str, str], ...] = (
    ("assets", "Assets", "Assets in your inventory", "Your inventory: the systems you manage"),
    ("findings", "Vulnerabilities", "Vulnerabilities on your assets", "Open issues found on your assets"),
    ("cves", "CVEs", "CVEs behind your vulnerabilities", "The public vulnerability IDs behind those issues"),
    ("advisories", "Advisories", "Advisories (published security alerts)", "Published security alerts"),
    ("hosts", "Hosts found by discovery", "Hosts found by discovery", "Devices seen on your networks, in the inventory or not"),
    ("packages", "Software", "Software installed on your assets", "Packages installed on your assets"),
    ("services", "Services", "Services running on your assets", "Services running on your assets"),
    ("agents", "Agents", "Agents on your assets", "CAIVA agents installed on your assets"),
    ("pentest_runs", "Pentest runs", "AI Pentest runs", "Runs of the AI Pentest"),
    ("pentest_findings", "Pentest findings", "AI Pentest findings", "What the AI Pentest found exploitable"),
    ("ai_items", "AI tools", "AI tools on your assets", "AI apps, model servers, coding tools and libraries found on your assets"),
    ("cis_rules", "CIS rules", "CIS rules in the library", "Benchmark checks in the CIS library"),
    ("reports", "Reports", "Reports", "Saved and scheduled reports"),
    ("users", "Users", "Users", "People with an account"),
    ("departments", "Departments", "Departments", "Departments of your organisation"),
    ("teams", "Teams", "Teams", "Owning teams"),
    ("tickets", "Tickets", "Help Desk tickets", "Help Desk tickets"),
)


@dataclass(frozen=True)
class Filter:
    key: str                # the qualifier the UI writes (a field key or alias declared above)
    label: str
    home: str               # the entity the filter is a fact of; option counts count ITS records
    kind: str               # multi (any of) | single | bool | days (a from..to range of days ago)
    prefix: str = ""        # qualifier sent with it (the status filter needs is:any to reach closed findings)
    yes: str = "Yes"
    no: str = "No"


FILTERS: Tuple[Filter, ...] = (
    Filter("sev", "Severity", "findings", "multi"),
    Filter("finding_status", "Vulnerability status", "findings", "single", prefix="is:any"),
    Filter("assettype", "Asset type", "assets", "single"),
    Filter("crit", "Criticality", "assets", "multi"),
    Filter("dept", "Department", "assets", "single"),
    Filter("owner", "Owner", "assets", "single"),
    Filter("os", "Operating system", "assets", "single"),
    Filter("exposed", "Internal / External", "assets", "bool", yes="External (internet-facing)", no="Internal"),
    Filter("kev", "Known exploited (CISA KEV)", "findings", "bool", yes="Known exploited", no="Not known exploited"),
    Filter("exploit", "Exploitable (public exploit)", "findings", "bool", yes="Public exploit exists", no="No public exploit"),
    Filter("age", "First seen", "findings", "days"),
    Filter("seen", "Last seen", "assets", "days"),
)


def filter_reach(key: str, entity: str, can) -> Optional[str]:
    """How a filter reaches an entity, by the SAME rule as qparse._build: its own field ("own"), or the
    first related entity that has the field (that entity's key); None = the filter cannot apply."""
    ent = ENTITIES[entity]
    if ent.field(key):
        return "own"
    return next((r for r in ent.relations if ENTITIES[r].field(key) and can(ENTITIES[r].permission)), None)


def public_schema(can) -> list:
    """The schema the frontend builder renders, limited to what the caller may view (`can(permission)`)."""
    out = []
    for e in ENTITIES.values():
        if not can(e.permission):
            continue
        out.append({
            "key": e.key, "label": e.label, "plural": e.plural, "page": e.page, "kit": e.kit,
            "default_sort": e.default_sort, "sorts": ["title", *e.sorts, *e.relations],
            "columns": [{"key": k, "label": l} for k, l in e.columns],
            "relations": [{"key": r, "label": ENTITIES[r].plural} for r in e.relations if can(ENTITIES[r].permission)],
            "fields": [{"key": f.key, "label": f.label, "type": f.type, "ops": list(OPS[f.type]), "options": list(f.options),
                        "aliases": list(f.aliases), "group": f.group, "hint": f.hint, "facet": f.facet} for f in e.fields],
        })
    return out
