"""A tracked piece of software becomes a full asset: what it inherits from its host and how it is linked. Tracking
only makes it an asset: no scan and no lookup is run for it here; it is then scanned like every other asset, through
its lanes (CIS by its agent or its login, vulnerabilities by the installed-software CVE matcher and the host's scans).

  inherit_from_host      ownership and business context from the host (editable afterwards). A software asset
                         is not hardware: the host's hardware / network / security telemetry stays on the host
                         (strip_host_hardware removes what earlier releases copied)
  software_kind          database / web / browser / app / developer / generic: what its pages show, and whether
                         checking it needs a login
  record_tracking        the "runs on" relationship (shown on both records) and a history entry on both records:
                         "Tracked from host X on <date>, via <way>"
  link_findings_in_software  the host's findings that are IN this software (same basis as the Software register:
                         on the host AND naming the product by title or CPE) are linked to the new asset
  queue_agent_scan       agent-managed host: the request is queued on the asset and the agent is nudged
                         (pending_scan_at); GET /agents/jobs hands it to the agent and POST /agents/software-results
                         stores what the agent found. The agent-side collectors are built separately.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# hardware / platform telemetry sections a software asset shares with its host
HOST_SECTIONS = ("cpu", "memory", "storage", "gpu", "firmware", "network", "os", "identity",
                 "defender", "firewall", "bitlocker", "security_products", "windows_update")
# A software asset is not hardware: it inherits only who owns it and the business around it (editable).
# Hardware, network and security telemetry stay on the host, reached through the "runs on" link.
INHERITED_COLUMNS = (
    "department", "department_id", "owning_team", "location", "environment", "assigned_user", "custodian",
    "business_owner", "business_unit", "cost_center",
)
# columns earlier releases copied from the host; strip_host_hardware() removes them from existing records
HOST_HARDWARE_COLUMNS = ("manufacturer", "model", "serial_number", "cpu_cores", "memory_gb", "storage_gb",
                         "known_ips", "network_segment", "security_posture")

# (product words in the package name, as whole words) -> (CPE vendor, CPE product, ports it listens on by
# default). Vendor:product pairs checked against NVD's CPE dictionary. More specific words first.
PRODUCTS = (
    # desktop apps: no service of their own; the CPE still finds the CVEs NVD lists for the version
    ("google chrome", "google", "chrome", ()),
    ("mozilla firefox", "mozilla", "firefox", ()),
    ("microsoft edge", "microsoft", "edge_chromium", ()),
    ("zoom workplace", "zoom", "workplace_desktop", ()),
    ("zoom", "zoom", "meetings", ()),
    ("microsoft teams", "microsoft", "teams", ()),
    ("teams machine-wide", "microsoft", "teams", ()),
    ("anydesk", "anydesk", "anydesk", ()),
    ("teamviewer", "teamviewer", "teamviewer", ()),
    ("7-zip", "7-zip", "7-zip", ()),
    ("winrar", "rarlab", "winrar", ()),
    ("java se development kit", "oracle", "jdk", ()),
    ("java(tm) se development kit", "oracle", "jdk", ()),
    ("java", "oracle", "jre", ()),
    ("python", "python", "python", ()),
    ("node.js", "nodejs", "node.js", ()),
    ("git", "git-scm", "git", ()),
    ("visual studio code", "microsoft", "visual_studio_code", ()),
    ("openssl", "openssl", "openssl", ()),
    # servers
    ("postgresql", "postgresql", "postgresql", (5432, 5433)),
    ("mariadb", "mariadb", "mariadb", (3306, 3307)),
    ("mysql", "oracle", "mysql", (3306, 3307)),
    ("sql server", "microsoft", "sql_server", (1433,)),
    ("oracle database", "oracle", "database_server", (1521,)),
    ("redis", "redis", "redis", (6379,)),
    ("mongodb", "mongodb", "mongodb", (27017,)),
    ("elasticsearch", "elastic", "elasticsearch", (9200,)),
    ("nginx", "f5", "nginx", (80, 443, 8080)),
    ("apache http", "apache", "http_server", (80, 443, 8080)),
    ("tomcat", "apache", "tomcat", (8080, 8443)),
    ("openssh", "openbsd", "openssh", (22,)),
    ("filezilla server", "filezilla-project", "filezilla_server", (21,)),
    ("odoo", "odoo", "odoo", (8069,)),
    ("tenable nessus", "tenable", "nessus", (8834,)),
)


def product_info(name: str) -> Optional[tuple]:
    n = (name or "").lower()
    return next((p for p in PRODUCTS if re.search(r"(?<![\w.-])" + re.escape(p[0]) + r"(?![\w-])", n)), None)


# products whose Windows installer version is not the product version (Python 3.12.1 installs as 3.12.1150.0):
# the version in the package name is the real one
NAME_VERSION = ("python",)


def cpe_for(name: str, version: Optional[str]) -> Optional[str]:
    """CPE 2.3 for a known product (the table above); None for anything else (never guessed)."""
    p = product_info(name)
    if not p:
        return None
    ver = (version or "").split("-")[0].split(" ")[0].strip()
    if p[2] in NAME_VERSION:
        m = re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", name or "")
        if not m:
            return None              # e.g. "Python Launcher": not Python itself, and no real version to look up
        ver = m.group(1)
    return f"cpe:2.3:a:{p[1]}:{p[2]}:{ver or '*'}:*:*:*:*:*:*:*"


# ─────────────────────────── full asset ───────────────────────────

TRACKING_KEYS = ("inherited_from", "software_setup", "software_scan", "agent_software_scan")


def keep_tracking(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> Dict[str, Any]:
    """A collector's fresh platform_properties for a tracked software asset, keeping what tracking put there
    (its host link and scan state) unless the collector sent its own."""
    old = old or {}
    if not old.get("inherited_from"):
        return new
    kept = {k: old[k] for k in TRACKING_KEYS if k in old and k not in new}
    return {**new, **kept}


def bind_login(connection, asset) -> bool:
    """Bind a login saved for one software asset to that asset (credentials_extra_json["asset_id"]), so the CIS
    connection matcher serves it to that asset only, never to other software on the same host. True if changed."""
    extra = dict(connection.credentials_extra_json or {}) if isinstance(connection.credentials_extra_json, dict) else {}
    if extra.get("asset_id") == asset.id:
        return False
    extra["asset_id"] = asset.id
    connection.credentials_extra_json = extra
    return True


def login_owner(connection, children, agent_asset_id: Optional[int] = None):
    """Backfill: the software asset an unbound login was created for, or None when it cannot be told for sure.
    Evidence, strongest first: the software agent's own asset (agent collector connection), the asset whose
    setup recorded this connection (software_setup.connection_id), else the only software asset on that host whose
    engine is this login's runner (several: the one whose name starts the connection's name)."""
    from grc.modules.compliance_plugins.services.connection_matcher import preferred_runner_for_asset
    ids = {c.id: c for c in children}
    if agent_asset_id is not None:
        return ids.get(agent_asset_id)
    by_setup = [c for c in children if ((c.platform_properties or {}).get("software_setup") or {}).get("connection_id") == connection.id]
    if len(by_setup) == 1:
        return by_setup[0]
    url = (connection.console_url or "").strip().lower()
    own = lambda c: ((c.platform_properties or {}).get("software_setup") or {}).get("connection_id")  # noqa: E731
    same = [c for c in children if url and url in ((c.host_name or "").strip().lower(), (c.ip_address or "").strip().lower())
            and preferred_runner_for_asset(c) == connection.integration_type and own(c) in (None, connection.id)]
    if len(same) > 1:
        same = [c for c in same if (connection.connection_name or "").lower().startswith((c.name or "").split(" @ ")[0].lower())]
    return same[0] if len(same) == 1 else None


def strip_host_hardware(child, host) -> List[str]:
    """Remove the host's hardware / network / security telemetry an earlier release copied onto a software asset
    (only values that are the host's own, so anything set on the software itself stays). Returns what went."""
    gone = []
    pp = dict(child.platform_properties or {})
    hpp = (host.platform_properties if host is not None and isinstance(host.platform_properties, dict) else {}) or {}
    for sec in HOST_SECTIONS:
        if sec in pp and (host is None or pp[sec] == hpp.get(sec) or sec not in hpp):
            pp.pop(sec)
            gone.append(sec)
    if gone:
        child.platform_properties = pp
    for col in HOST_HARDWARE_COLUMNS:
        val = getattr(child, col, None)
        if val not in (None, "", 0, [], {}) and (host is None or val == getattr(host, col, None)):
            setattr(child, col, None)
            gone.append(col)
    return gone


def inherit_from_host(child, host) -> List[str]:
    """Copy what the host knows onto the new software asset; returns the fields filled."""
    filled = []
    for col in INHERITED_COLUMNS:
        if hasattr(child, col) and hasattr(host, col) and getattr(child, col, None) in (None, "", 0) \
                and getattr(host, col, None) not in (None, "", 0):
            setattr(child, col, getattr(host, col))
            filled.append(col)
    pp = dict(child.platform_properties or {})
    pp["inherited_from"] = {"asset_id": host.id, "name": host.name, "at": datetime.utcnow().isoformat(),
                            "note": "Ownership and business context come from the host; its hardware stays on the host."}
    child.platform_properties = pp
    return filled


def record_tracking(db, child, host, way: str, user=None) -> None:
    """"runs on" relationship child -> host, and a history entry on both records."""
    from grc.models import AssetRelationship, AuditLog
    if not db.query(AssetRelationship.id).filter(AssetRelationship.tenant_id == child.tenant_id,
                                                 AssetRelationship.source_asset_id == child.id,
                                                 AssetRelationship.target_asset_id == host.id).first():
        db.add(AssetRelationship(tenant_id=child.tenant_id, source_asset_id=child.id, target_asset_id=host.id,
                                 relationship_type="runs_on", notes=f"Tracked from host {host.name} ({way})",
                                 created_by_id=getattr(user, "id", None),
                                 created_by_name=getattr(user, "display_name", None) or getattr(user, "username", None)))
    day = datetime.utcnow().strftime("%Y-%m-%d")
    uid = getattr(user, "id", None)
    db.add(AuditLog(tenant_id=child.tenant_id, user_id=uid, action="asset.created", resource_type="it_asset",
                    resource_id=child.id, changes={"detail": f"Tracked from host {host.name} on {day}, via {way}",
                                                   "source": "software-setup"}))
    db.add(AuditLog(tenant_id=host.tenant_id, user_id=uid, action="asset.updated", resource_type="it_asset",
                    resource_id=host.id, changes={"detail": f"{child.name} tracked as its own asset #{child.id} on {day}, via {way}",
                                                  "source": "software-setup"}))


def link_findings_in_software(db, child, host, package_name: str) -> int:
    """Link the host's findings that are IN this software to the new asset (the Software register's basis)."""
    from grc.models import Vulnerability, VulnerabilityAssetLink
    from grc.modules.global_search.data import names_product, product_of
    product = product_of(package_name)
    rows = (db.query(Vulnerability.id, Vulnerability.title, Vulnerability.cpe)
            .join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
            .filter(VulnerabilityAssetLink.asset_id == host.id, Vulnerability.tenant_id == child.tenant_id,
                    Vulnerability.template_type.is_(None)).all())
    have = {v for (v,) in db.query(VulnerabilityAssetLink.vulnerability_id).filter(VulnerabilityAssetLink.asset_id == child.id)}
    n = 0
    for vid, title, cpe in rows:
        f = {"title": title, "cpe": [c.strip().lower() for c in (cpe or "").splitlines() if c.strip()]}
        if vid not in have and names_product(f, product, package_name):
            db.add(VulnerabilityAssetLink(vulnerability_id=vid, asset_id=child.id, link_source="software",
                                          notes=f"In {package_name}: found on host {host.name}"))
            have.add(vid)
            n += 1
    return n


# ─────────────────────────── agent-managed host ───────────────────────────

def queue_agent_scan(db, child, agent, entry: Dict[str, Any]) -> None:
    """Queue the software scan for the host's agent: stored on the asset (what the agent is asked, and its state)
    and the agent is nudged to pull its jobs."""
    pp = dict(child.platform_properties or {})
    pp["agent_software_scan"] = {"status": "waiting", "requested_at": datetime.utcnow().isoformat(),
                                 "agent_id": agent.id if agent is not None else None,
                                 "software_key": entry.get("software_key"),
                                 "name": entry.get("name"), "version": entry.get("version")}
    child.platform_properties = pp
    if agent is not None:              # the host's agent pulls it now; otherwise it waits for a software agent
        agent.pending_scan_at = datetime.utcnow()


# ─────────────────────────── kind of software ───────────────────────────
# library category -> page layout. Servers that hold data or users need a login to be checked (CIS, users, roles);
# desktop apps are read from the machine (agent) or matched by their installed version without one.
KIND_OF_CATEGORY = {
    "database": "database", "web": "web", "mail": "web", "directory": "web", "collaboration": "web",
    "messaging": "web", "virtualization": "web", "browser": "browser",
    "communication": "app", "ai": "app", "remote": "app", "vpn": "app", "office": "app", "security": "app",
    "transfer": "app", "monitoring": "app", "developer": "developer", "utilities": "generic",
}
# owner 2026-12-07: only software with its own users (databases) needs a login; web servers, browsers and apps are
# read by the host's own CAIVA agent (root / LocalSystem reads their files), so they need no login and no agent of their own
NEEDS_LOGIN_KINDS = ("database",)
KIND_LABEL = {"database": "Database", "web": "Web / app server", "browser": "Browser",
              "app": "Desktop app", "developer": "Developer tool / runtime", "generic": "Application"}
CATEGORY_LABEL = {"mail": "Mail server", "directory": "Directory service", "collaboration": "Collaboration server",
                  "messaging": "Message queue", "virtualization": "Container / virtualization platform",
                  "communication": "Communication app", "ai": "AI app", "remote": "Remote-access app", "vpn": "VPN client",
                  "office": "Office app", "security": "Security tool", "transfer": "File-transfer app",
                  "monitoring": "Monitoring or backup agent", "utilities": "Utility"}


def software_kind(name: Optional[str], key: Optional[str] = None) -> Dict[str, Any]:
    """{kind, label, needs_login, library: {key, name, category, level, built} | None} for one software."""
    lib = None
    try:
        from grc.routers.software_agents_router import LIB, library_key_for
        k = library_key_for(key or "") or library_key_for(name or "")
        e = LIB.get(k) if k else None
        if e:
            lib = {"key": e["key"], "name": e["name"], "category": e["category"], "level": e.get("level"),
                   "built": bool(e.get("built"))}
    except Exception:  # noqa: BLE001 — classification must never break a page
        lib = None
    if lib:
        kind = KIND_OF_CATEGORY.get(lib["category"], "generic")
    else:
        p = product_info(name or "")
        kind = ("database" if p and p[1:3] in (("postgresql", "postgresql"), ("mariadb", "mariadb"), ("oracle", "mysql"),
                                               ("microsoft", "sql_server"), ("oracle", "database_server"),
                                               ("redis", "redis"), ("mongodb", "mongodb"))
                else "web" if p and p[3] else "generic")
    label = CATEGORY_LABEL.get((lib or {}).get("category") or "", KIND_LABEL[kind])
    return {"kind": kind, "label": label, "needs_login": kind in NEEDS_LOGIN_KINDS, "library": lib}


# ─────────────────────────── read by the host's agent ───────────────────────────
# Owner rule 2026-12-07: everything that needs no login is read by the host's own CAIVA agent, hourly, for every such
# product installed on the host. Untracked products land hidden in the host's "software_facts"; tracking one makes
# it an asset at once (its facts are copied in) and the host keeps it current. Agents >= 1.3.3 run these reads
# (main.go softwareRun) with the same collectors a software agent uses, so no new agent build is needed.
HOST_READ_EVERY = timedelta(hours=1)
WAITING_RETRY = timedelta(minutes=10)
ISSUED = "host_read_issued_at"     # per-asset stamps of the last read asked (volatile: never journalled)
FACTS = "software_facts"           # host: {library_key: last read}, hidden until that software is tracked


@lru_cache(maxsize=8192)
def host_reads(name: Optional[str], key: Optional[str] = None) -> Optional[str]:
    """The library key when the host's own agent reads this software without a login (a built product that is
    neither the OS nor a database); None otherwise."""
    k = software_kind(name, key)
    lib = k["library"]
    if not lib or not lib["built"] or lib["category"] == "os" or k["needs_login"]:
        return None
    return lib["key"]


def _due(stamp: Any, every: timedelta, now: datetime) -> bool:
    try:
        return not stamp or now - datetime.fromisoformat(str(stamp)) >= every
    except ValueError:
        return True


def host_agent_requests(agent, host, children, now: Optional[datetime] = None, mode: str = "poll") -> List[Dict[str, Any]]:
    """The software the host's agent reads this round: tracked software waiting for it (retried every 10 min until
    it answers), tracked no-login software (re-read hourly), and installed no-login software nobody tracked yet
    (read hourly into the host, asset_id 0). Every ask is stamped, so a read that never answers is not re-run on
    each 15 s poll. Mutates the stamps on the assets; the caller commits.
    mode "poll": the 15 s job poll of an agent < 1.3.5, everything on the throttle above.
    mode "waiting": the job poll of an agent >= 1.3.5, only software just tracked and waiting for it (it reads the
    rest itself after each hourly inventory). mode "self": that hourly self-read, everything, no throttle."""
    now = now or datetime.utcnow()
    force = mode == "self"
    entries = [e for e in (host.detected_software_json or []) if isinstance(e, dict)]
    by_child = {e.get("promoted_asset_id"): e for e in entries if e.get("promoted_asset_id")}
    out: List[Dict[str, Any]] = []
    tracked = set()
    for a in children:
        pp = dict(a.platform_properties) if isinstance(a.platform_properties, dict) else {}
        req = pp.get("agent_software_scan") if isinstance(pp.get("agent_software_scan"), dict) else None
        e = by_child.get(a.id) or {}
        key = host_reads(e.get("name") or (a.name or "").split(" @ ")[0], e.get("software_key") or (req or {}).get("software_key"))
        if key:
            tracked.add(key)
        if req and req.get("status") == "waiting" and req.get("agent_id") == agent.id:
            due = force or _due(pp.get(ISSUED), WAITING_RETRY, now)
        elif key and mode != "waiting":
            due = force or (_due((pp.get("software_agent") or {}).get("reported_at"), HOST_READ_EVERY, now)
                    and _due(pp.get(ISSUED), HOST_READ_EVERY, now))
            if due and not (req and req.get("agent_id") == agent.id):
                # tracked without the host's agent (or by a retired software agent): the host's agent takes it over
                req = {"status": "waiting", "requested_at": now.isoformat(), "agent_id": agent.id,
                       "software_key": e.get("software_key") or key, "name": e.get("name"), "version": e.get("version")}
                pp["agent_software_scan"] = req
        else:
            continue
        if not due:
            continue
        pp[ISSUED] = now.isoformat()
        a.platform_properties = pp
        out.append({"asset_id": a.id, "software_key": req.get("software_key"), "name": req.get("name"),
                    "version": req.get("version")})
    if mode == "waiting":
        return out
    hp = dict(host.platform_properties) if isinstance(host.platform_properties, dict) else {}
    issued = dict(hp.get(ISSUED) or {}) if isinstance(hp.get(ISSUED), dict) else {}
    asked = False
    for e in entries:
        key = None if e.get("promoted_asset_id") else host_reads(e.get("name"), e.get("software_key"))
        if not key or key in tracked or not (force or _due(issued.get(key), HOST_READ_EVERY, now)):
            continue
        tracked.add(key)                   # one read per product, however many rows name it
        issued[key] = now.isoformat()
        asked = True
        out.append({"asset_id": 0, "software_key": key, "name": e.get("name"), "version": e.get("version")})
    if asked:
        hp[ISSUED] = issued
        host.platform_properties = hp
    return out


def store_host_facts(host, key: str, result: Dict[str, Any], now: Optional[datetime] = None, via: str = "host_agent") -> None:
    """Keep the host agent's read of an untracked product on the host, hidden until it is tracked."""
    hp = dict(host.platform_properties) if isinstance(host.platform_properties, dict) else {}
    facts = dict(hp.get(FACTS) or {}) if isinstance(hp.get(FACTS), dict) else {}
    facts[key] = {**{k: result.get(k) for k in ("product", "version", "edition", "ports", "config_paths", "properties")},
                  "software_key": key, "read_at": (now or datetime.utcnow()).isoformat(), "via": via}
    hp[FACTS] = facts
    host.platform_properties = hp


def host_facts(host, key: Optional[str]) -> Optional[Dict[str, Any]]:
    facts = (host.platform_properties or {}).get(FACTS) if isinstance(host.platform_properties, dict) else None
    return facts.get(key) if isinstance(facts, dict) and key else None


@lru_cache(maxsize=8192)
def _needs_login(name: Optional[str], key: Optional[str]) -> bool:
    return bool(software_kind(name, key)["needs_login"])


def _rich(host, name: str, key: Optional[str]) -> Dict[str, Any]:
    """What a register row adds from the host's in-depth read: the kind, a summary and the program's own icon."""
    from grc.services.software_details import details_for, icon_src, summary
    d = details_for(host, name)
    return {"kind_label": software_kind(name, key)["label"], "detail": summary(d), "icon": icon_src(d)}


def component_names(host) -> set:
    """Names the host's deep read folded under a program as its installer parts (agent 1.3.7+ 'components')."""
    progs = ((host.software_details_json or {}).get("programs") or {}) if isinstance(host.software_details_json, dict) else {}
    return {str(c).strip().lower() for p in progs.values() if isinstance(p, dict) for c in (p.get("components") or []) if c}


def untracked_software(host, rich: bool = True) -> List[Dict[str, Any]]:
    """Every software on this host that is not an asset yet, shown under the host in the register at once (owner
    2026-12-07), with what the host's agent read for it when it has: no-login products the agent read first, then
    databases (they need a login), then the rest of the installed list. Never counted in the inventory, dashboards or
    risk posture until it is tracked as an asset."""
    entries = [e for e in (host.detected_software_json or []) if isinstance(e, dict)]
    tracked = {host_reads(e.get("name"), e.get("software_key")) or e.get("software_key")
               for e in entries if e.get("promoted_asset_id")}
    pp = host.platform_properties if isinstance(host.platform_properties, dict) else {}
    facts = pp.get(FACTS) if isinstance(pp.get(FACTS), dict) else {}
    out: List[Dict[str, Any]] = []
    seen = set()
    parts = component_names(host)   # installer sub-parts (Python's MSI pieces): shown on their program's page, not as rows
    for e in entries:
        name = str(e.get("name") or "").strip()
        rk = host_reads(name, e.get("software_key"))
        ident = rk or e.get("software_key") or name.lower()
        if not name or e.get("promoted_asset_id") or ident in seen or ident in tracked or name.lower() in parts:
            continue
        seen.add(ident)
        f = facts.get(rk) if rk and isinstance(facts.get(rk), dict) else None
        props = (f or {}).get("properties") if isinstance((f or {}).get("properties"), dict) else {}
        out.append({"key": ident, "name": name, "software_key": e.get("software_key"), "version": e.get("version"),
                    "publisher": (f or {}).get("edition") or e.get("publisher"),
                    "install_path": ((f or {}).get("config_paths") or [None])[0] or e.get("install_location"),
                    "read_at": (f or {}).get("read_at"), "read_version": (f or {}).get("version"),
                    "needs_login": _needs_login(name, e.get("software_key")),
                    "read_by": (f.get("via") or "host_agent") if f else None, "properties": props,
                    **(_rich(host, name, e.get("software_key")) if rich else {})})
    return sorted(out, key=lambda r: (r["read_by"] is None, not r["needs_login"], r["name"].lower()))


_RESERVED = {"software_agent", "agent_software_scan", "software_setup", "software_scan", "inherited_from", ISSUED, FACTS}


def copy_facts_to_child(child, facts: Dict[str, Any], via: str) -> None:
    """A read made on the host (its agent or its credentialed scan) onto the tracked software asset: the same sections a
    software agent's report fills, so its pages show them."""
    props = facts.get("properties") if isinstance(facts.get("properties"), dict) else {}
    pp = dict(child.platform_properties) if isinstance(child.platform_properties, dict) else {}
    for k, v in props.items():
        if isinstance(k, str) and 0 < len(k) <= 64 and k not in _RESERVED:
            pp[k] = v
    pp["host_read"] = {"via": via, "version": facts.get("version"), "read_at": facts.get("read_at")}
    child.platform_properties = pp
    summary = (props.get("summary") or {}).get("data") if isinstance(props.get("summary"), dict) else None
    pub = (summary or {}).get("publisher") or facts.get("edition")
    if pub and not getattr(child, "vendor", None):      # never over a vendor someone set
        child.vendor = str(pub)[:255]


def refresh_tracked_from_host(db, host, via: str) -> int:
    """Tracked no-login software on this host takes the host's latest reads (credentialed scan path)."""
    from grc.models import ITAsset
    entries = {e.get("promoted_asset_id"): e for e in (host.detected_software_json or []) if isinstance(e, dict) and e.get("promoted_asset_id")}
    n = 0
    for child in db.query(ITAsset).filter(ITAsset.parent_asset_id == host.id, ITAsset.tenant_id == host.tenant_id).all():
        e = entries.get(child.id) or {}
        f = host_facts(host, host_reads(e.get("name") or (child.name or "").split(" @ ")[0], e.get("software_key")))
        if f:
            copy_facts_to_child(child, f, via)
            n += 1
    return n
