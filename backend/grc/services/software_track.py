"""A tracked piece of software becomes a full asset: what it inherits from its host, how it is linked, and the
credential-free ("non-credential") scan of its network service.

  inherit_from_host      ownership and business context from the host (editable afterwards). A software asset
                         is not hardware: the host's hardware / network / security telemetry stays on the host
                         (strip_host_hardware removes what earlier releases copied)
  software_kind          database / web / browser / app / developer / generic: what its pages show, and whether
                         checking it needs a login
  record_tracking        the "runs on" relationship (shown on both records) and a history entry on both records:
                         "Tracked from host X on <date>, via <way>"
  link_findings_in_software  the host's findings that are IN this software (same basis as the Software register:
                         on the host AND naming the product by title or CPE) are linked to the new asset
  software_ports / probe_service / scan_software   the credential-free scan: which ports the software answers on,
                         what each port says without a login (banner / handshake / TLS), the version, a CPE, and the
                         CVEs on the host whose NVD entry lists that CPE
  queue_agent_scan       agent-managed host: the request is queued on the asset and the agent is nudged
                         (pending_scan_at); GET /agents/jobs hands it to the agent and POST /agents/software-results
                         stores what the agent found. The agent-side collectors are built separately.
"""
from __future__ import annotations

import logging
import re
import socket
import struct
from datetime import datetime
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


# ─────────────────────────── credential-free scan ───────────────────────────

def software_ports(name: str, entry: Dict[str, Any], open_ports: List[int]) -> List[int]:
    """Ports to probe: the port the inventory recorded, else the product's ports (+ any of them the last
    discovery sweep saw open). Desktop software has none."""
    if entry.get("port"):
        return [int(entry["port"])]
    p = product_info(name)
    if not p:
        return []
    return sorted(set(p[3]) | {x for x in open_ports if x in p[3]})


def _pg_ssl(ip: str, port: int, timeout: float) -> Optional[str]:
    """PostgreSQL answers an SSLRequest with one byte, 'S' (TLS) or 'N' (plain), before any login."""
    try:
        with socket.create_connection((ip, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(struct.pack("!ii", 8, 80877103))
            b = s.recv(1)
            return {b"S": "TLS offered", b"N": "no TLS"}.get(b)
    except Exception:
        return None


def probe_service(ip: str, port: int, name: str, timeout: float = 2.0) -> Dict[str, Any]:
    """What one port says without a login: open or not, and the banner / handshake / version it volunteers."""
    from grc.modules.asset_discovery.services import surface_enrich as se
    out: Dict[str, Any] = {"port": port}
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            out["open"] = True
    except Exception:
        out["open"] = False
        return out
    try:
        from grc.modules.asset_discovery.services import fingerprint as fp
        svc = se.service_versions(ip, [port], timeout, http_server=fp.http_server)
        if svc:
            out.update({k: v for k, v in svc[0].items() if k != "port"})
    except Exception:
        pass
    if "postgres" in name.lower():
        tls = _pg_ssl(ip, port, timeout)
        if tls:
            out.update({"service": "postgresql", "product": "PostgreSQL", "tls": tls})
    if port in getattr(se, "_TLS_PORTS", ()):
        try:
            c = se.tls_cert(ip, port, timeout)
            if c:
                out["tls_cert"] = c
        except Exception:
            pass
    return out


def cves_for_cpe(db, tenant_id: int, host_id: int, cpe: str) -> Dict[str, Any]:
    """The CVEs of the host's findings whose NVD entry lists this CPE as vulnerable (cpe_matcher + NVD, the
    existing machinery). Bounded to the host's CVEs. Returns {checked, matched, note}."""
    from grc.models import Vulnerability, VulnerabilityAssetLink
    from grc.services.cpe_matcher import _process_node, parse_cpe
    target = parse_cpe(cpe)
    cves = sorted({(c or "").upper() for (c,) in db.query(Vulnerability.cve_id)
                   .join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
                   .filter(VulnerabilityAssetLink.asset_id == host_id, Vulnerability.tenant_id == tenant_id,
                           Vulnerability.cve_id.isnot(None)).all() if c})
    if not target or not cves:
        return {"checked": 0, "matched": [], "note": "No CVEs on the host to check against." if target else "No CPE for this software."}
    try:
        from grc.modules.vuln_management.enrichment.nvd_client import fetch_nvd
    except Exception:
        return {"checked": 0, "matched": [], "note": "The NVD client is not available."}
    matched, reached = [], 0
    for cve in cves[:60]:
        try:
            nvd = fetch_nvd(cve)
        except Exception:
            nvd = None
        if nvd is None:
            continue
        reached += 1
        # the matcher's own node logic, over a one-row inventory: this software's CPE
        inventory = [(0, target, target.version)]
        for node in nvd.configurations or []:
            for n in (node.get("nodes") or [node]):
                if isinstance(n, dict) and _process_node(n, inventory):
                    matched.append(cve)
    note = None if reached else "NVD could not be reached, so the CVE check is incomplete."
    return {"checked": reached, "matched": sorted(set(matched)), "note": note}


KNOWN_CVES_KEPT = 50


def known_cves_for(cpe: str, fetch=None) -> Dict[str, Any]:
    """The CVEs NVD lists for this product + version (by CPE). Shown with their source on the software asset;
    they are NOT scan findings (nothing on the host was observed vulnerable), so they never count as findings."""
    if fetch is None:
        from grc.modules.vuln_management.enrichment.nvd_client import fetch_cves_for_cpe as fetch
    try:
        got = fetch(cpe)
    except Exception:  # noqa: BLE001
        got = None
    if got is None:
        return {"source": "NVD (by CPE)", "cpe": cpe, "total": None, "items": [],
                "note": "NVD could not be reached; run the scan again later."}
    return {"source": "NVD (by CPE)", "cpe": cpe, "total": got.get("total_results", 0),
            "items": (got.get("items") or [])[:KNOWN_CVES_KEPT], "fetched_at": got.get("fetched_at"), "note": None}


def scan_software(ip: Optional[str], name: str, version: Optional[str], entry: Dict[str, Any],
                  open_ports: List[int]) -> Dict[str, Any]:
    """The credential-free scan of one software on one host (no database writes)."""
    ports = software_ports(name, entry, open_ports)
    result: Dict[str, Any] = {"provenance": "surface", "scanned_at": datetime.utcnow().isoformat(), "target": ip,
                              "ports_checked": ports, "services": []}
    if not ports:
        result["reason"] = (f"{name} has no network service of its own, so no port is probed. "
                            + ("CAIVA looks up the CVEs NVD lists for its version; its other vulnerabilities come from "
                               "the host's scans." if cpe_for(name, version) else
                               "Its vulnerabilities come from the host's scans."))
    elif not ip:
        result["reason"] = "The host has no IP address to scan."
    else:
        for port in ports:
            s = probe_service(ip, port, name)
            if s.get("open"):
                result["services"].append(s)
        if not result["services"]:
            result["reason"] = f"None of {', '.join(map(str, ports))} answered on {ip}; the service may be off or firewalled."
    banner_version = next((s.get("version") for s in result["services"] if s.get("version")), None)
    result["version"] = banner_version or version
    result["version_source"] = "service banner" if banner_version else ("host's installed-software list" if version else None)
    result["cpe"] = cpe_for(name, result["version"])
    return result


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
# desktop apps are read from the machine (agent) or looked up by version (NVD) without one.
KIND_OF_CATEGORY = {
    "database": "database", "web": "web", "mail": "web", "directory": "web", "collaboration": "web",
    "messaging": "web", "virtualization": "web", "browser": "browser",
    "communication": "app", "ai": "app", "remote": "app", "vpn": "app", "office": "app", "security": "app",
    "transfer": "app", "monitoring": "app", "developer": "developer", "utilities": "generic",
}
NEEDS_LOGIN_KINDS = ("database", "web")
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
