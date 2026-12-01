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
        note = (f" The agent cannot run {SQL_LABEL[kind]} checks yet, so this gives inventory, not CIS results."
                if kind else "")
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


# How the HOST is connected never decides how its software is tracked: every mode is allowed on every host.
# One guard keeps the old rule "never remote-scan an agent-managed host": a scan without a login (a network probe
# from outside) of software on such a host needs the user's explicit confirmation, recorded in history.
REMOTE_SCAN_CONFIRM = ("{host} already runs the CAIVA agent. A scan without a login will also probe it from outside "
                       "over the network. Continue?")


def mode_refusal(mode: str, agent_managed: bool, host: str, confirmed: bool = False, probes: bool = True) -> Optional[str]:
    """Why this setup mode cannot go ahead yet on this host, or None when it can. Only a scan that really probes a
    port needs the confirmation: software with no network service is only looked up in NVD, nothing touches the host."""
    if mode == "surface" and agent_managed and probes and not confirmed:
        return REMOTE_SCAN_CONFIRM.format(host=host)
    return None
