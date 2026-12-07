"""Setting detected software up as its own asset (POST /assets/{id}/setup-software): which ways make sense for
one piece of software on one host, and the software_key every way needs.

The ways mirror how CAIVA already reaches things:
  agent        - the host runs the CAIVA endpoint agent: no login is asked and nothing is scanned remotely
                 (an agent-managed host is never remote-scanned). The agent already reports the software.
  saved_login  - a database, with a login from Saved logins (Asset Discovery -> Connections, CredentialProfile)
  new_login    - a database, with a new login entered in the connect wizard's database step; tested first,
                 then saved into Saved logins AND as the CIS-scan connection, exactly as the wizard does
  host_connection - software with CIS rules that run through the host's own login (WinRM / SSH)
  track        - inventory only (desktop apps such as Google Chrome: no login of their own)
Only the ways that can work are offered; each says in one line why.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

SQL_KINDS = ("postgres", "mssql", "mysql", "oracle")
SQL_LABEL = {"postgres": "PostgreSQL", "mssql": "SQL Server", "mysql": "MySQL / MariaDB", "oracle": "Oracle"}


def sql_kind(software_key: Optional[str]) -> Optional[str]:
    """The database engine a software_key stands for (the same prefixes setup-software has always used)."""
    k = (software_key or "").lower()
    if k.startswith(("postgres", "postgresql")):
        return "postgres"
    if k.startswith(("mssql", "sql-server")):
        return "mssql"
    if k.startswith(("mysql", "mariadb")):
        return "mysql"
    if k.startswith("oracle"):
        return "oracle"
    return None


def _slug(s: str) -> str:
    s = re.sub(r"\s*\(.*?\)\s*", " ", s or "")
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:48].rstrip("-") or "app"


def find_entry(inventory: List[Dict[str, Any]], software_key: Optional[str], name: Optional[str] = None,
               version: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The detected-software entry: by software_key, else (an entry no scan identified) by name and version."""
    if software_key:
        hit = next((e for e in inventory if isinstance(e, dict) and e.get("software_key") == software_key), None)
        if hit is not None:
            return hit
    if not name:
        return None
    n, v = name.strip().lower(), (version or "").strip()
    same = [e for e in inventory if isinstance(e, dict) and str(e.get("name") or "").strip().lower() == n]
    return next((e for e in same if str(e.get("version") or "").strip() == v), None) or (same[0] if len(same) == 1 else None)


def ensure_key(inventory: List[Dict[str, Any]], entry: Dict[str, Any]) -> str:
    """The entry's software_key; one is derived from its name (then name + version, then a counter) when no scan
    set it, unique within the host's inventory. Stored on the entry, so a second call returns the same key and
    the next re-inventory keeps the link (preserve_promotions matches on software_key; enrich_inventory slugs an
    unrecognised name the same way)."""
    if entry.get("software_key"):
        return entry["software_key"]
    taken = {e.get("software_key") for e in inventory if isinstance(e, dict) and e is not entry}
    base = _slug(str(entry.get("name") or ""))
    key = base
    if key in taken and entry.get("version"):
        key = f"{base}-{_slug(str(entry['version']))}"[:60]
    n = 2
    while key in taken:
        key, n = f"{base}-{n}", n + 1
    entry["software_key"] = key
    return key


def setup_ways(*, name: str, host: str, kind: Optional[str], benchmark: bool, agent: bool, host_login: bool,
               saved_logins: int) -> List[Dict[str, str]]:
    """The ways to offer, first = recommended. Each: {way, mode, title, why}."""
    if agent:
        note = (f" The host's agent reads its inventory; its {SQL_LABEL[kind]} CIS checks run through {name}'s own "
                f"CAIVA agent (from the library) or a {SQL_LABEL[kind]} login." if kind else "")
        return [{"way": "agent", "mode": "agent", "title": "Track it through the host's agent",
                 "why": f"{host} runs the CAIVA agent, which already reports {name}. No login is needed.{note}"}]
    ways: List[Dict[str, str]] = []
    if kind:
        label = SQL_LABEL[kind]
        if saved_logins:
            ways.append({"way": "saved_login", "mode": "scan", "title": "Use a saved login",
                         "why": f"Pick a {label} login from Saved logins. CAIVA tests it, then scans {name} with it."})
        ways.append({"way": "new_login", "mode": "scan", "title": "Add a new login",
                     "why": f"{name} is a database with a login of its own. Enter a read-only {label} login; CAIVA tests it "
                            "and saves it in Saved logins."})
    elif benchmark and host_login:
        ways.append({"way": "host_connection", "mode": "host_connection", "title": "Scan through the host's login",
                     "why": f"Its CIS rules run through the login already saved for {host}. No new login."})
    track_why = (f"{name} has no login of its own; its vulnerabilities still come from {host}'s scans."
                 if not kind else "Inventory only: no login and no scans, so no CIS results.")
    if not kind and benchmark and not host_login:
        track_why += f" To get CIS results, connect {host} with a login first (Asset Discovery > Connections)."
    ways.append({"way": "track", "mode": "track", "title": "Track it as an asset" if not ways else "Track only (no CIS results)",
                 "why": track_why})
    return ways


def tracked_next(*, name: str, host: str, mode: str, kind: Optional[str], benchmark: bool, host_agent: bool,
                 windows: bool, connectors: List[str]) -> str:
    """What happens after tracking, naming only the lanes that really serve this software (tracking itself runs
    nothing). `connectors`: the tenant's active vulnerability connectors (e.g. Nessus) that sync host findings."""
    login = "WinRM" if windows else "SSH"
    if not benchmark:
        cis = f"CAIVA has no CIS benchmark for {name}, so no CIS checks run"
    elif mode == "agent":
        cis = f"CIS runs through its CAIVA agent once the agent reports"
    elif mode == "scan":
        cis = f"CIS runs through its {SQL_LABEL.get(kind or '', 'database')} login"
    elif mode == "host_connection":
        cis = f"CIS runs through {host}'s {login} login"
    else:
        cis = f"CIS needs a login or its agent, so none runs until one is added"
    vuln = ["the installed-software CVE matcher (CPE + grype) on its version"]
    if host_agent:
        vuln.append(f"{host}'s CAIVA agent vulnerability pass")
    else:
        vuln.append(f"{host}'s scans in the Scan launcher (Host > {'Windows' if windows else 'Linux'}"
                    + (" and the Database lane" if kind else "") + f", with {host}'s {login} login)")
    vuln += [f"the {c} sync" for c in connectors]
    lanes = ", ".join(vuln[:-1]) + " and " + vuln[-1] if len(vuln) > 1 else vuln[0]
    return f"Tracked. {cis}. Vulnerabilities come from {lanes}."


# ---- tracked software: the child assets are the truth, not the entry marker ----
# Every inventory write replaces the host's detected_software_json, so a marker (promoted_asset_id) on an entry can be
# lost. The link is derived from the host's tracked children (parent_asset_id = host, asset_type application), matched
# by software key, else by normalised name (trim, case, inner spaces); an entry marker is kept as the fallback.
def norm_name(s: Any) -> str:
    return " ".join(str(s or "").lower().split())


def link_children(inventory: Optional[List[Any]], children: List[Any]) -> List[Any]:
    """Pure. `children`: (id, software key or None, child name "<software> @ <host>"). A new list; each entry a child
    matches carries promoted_asset_id (an entry that already has one keeps it). One child links one entry."""
    inv = list(inventory or [])
    kids = [(cid, norm_name(key), norm_name(str(name or "").split(" @ ")[0])) for cid, key, name in children]
    if not kids:
        return inv
    used = {e.get("promoted_asset_id") for e in inv if isinstance(e, dict) and e.get("promoted_asset_id")}
    out = []
    for e in inv:
        if isinstance(e, dict) and not e.get("promoted_asset_id"):
            k, n = norm_name(e.get("software_key")), norm_name(e.get("name"))
            hit = next((cid for cid, ck, _ in kids if cid not in used and k and ck == k), None) or \
                next((cid for cid, _, cn in kids if cid not in used and n and cn == n), None)
            if hit:
                used.add(hit)
                e = {**e, "promoted_asset_id": hit}
        out.append(e)
    return out


def tracked_children(db, host) -> List[Any]:
    from grc.models import ITAsset
    return [(r.id, r.os_normalized, r.name) for r in db.query(ITAsset.id, ITAsset.os_normalized, ITAsset.name).filter(
        ITAsset.tenant_id == host.tenant_id, ITAsset.parent_asset_id == host.id,
        ITAsset.asset_type == "application").order_by(ITAsset.id).all()]


def link_tracked(db, host, inventory: Optional[List[Any]] = None) -> List[Any]:
    """The host's inventory with every tracked software linked to its asset (see link_children)."""
    return link_children(host.detected_software_json if inventory is None else inventory, tracked_children(db, host))


def software_way(child, bound_login: bool) -> Optional[str]:
    """How a tracked software asset itself is read, for the register chip: its own software agent reported -> agent;
    else agentless (with its own saved login) or agentless_nologin. None for anything that is not tracked software."""
    if str(getattr(child, "asset_type", "") or "").lower() != "application" or not getattr(child, "parent_asset_id", None):
        return None
    pp = child.platform_properties if isinstance(getattr(child, "platform_properties", None), dict) else {}
    sa, req = pp.get("software_agent"), pp.get("agent_software_scan")
    if isinstance(sa, dict) and isinstance(req, dict) and req.get("agent_id") == sa.get("agent_id"):
        return "host_agent"            # read by the host's own CAIVA agent (no login, nothing installed for it)
    if sa:
        return "agent"
    return "agentless" if (bound_login or getattr(child, "credential_profile_id", None)) else "agentless_nologin"
