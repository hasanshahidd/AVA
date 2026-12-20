"""Software agents — one CAIVA agent per software type (PostgreSQL, MySQL, MariaDB,
SQL Server, Apache httpd, Nginx, IIS), next to the OS agents.

Same token model as the OS agent (agents_router): a single-use enrollment token
becomes a long-lived api_token; heartbeat, /agents/jobs and /agents/jobs/results
are shared. What differs:
  * the agent row's ``mode`` is ``sw:<key>`` (no new column);
  * it is bound to the TRACKED SOFTWARE ASSET (the child of the host), given up
    front (child_asset_id) or found / created on its first report under the host
    it runs on;
  * its report lands version, config facts and sections on that child, plus a
    collector connection typed with the software's runner (postgres_sql, …) so a
    CIS scan of the child dispatches to the agent, which runs the rules locally.

The agent never sends database passwords: it reads a local-only login file.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from grc.models import get_db, ITAsset
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.routers.auth_router import get_user_primary_tenant, require_auth, GRCUser
from grc.routers.agents_router import (
    AGENT_DIST, AGENT_VERSION, ENROLLMENT_TTL, _agent_base, _agent_by_api_token,
    _auto_cis_first_scan, _effective_status, _new_agent,
)
from grc.services.asset_change_log import change_source

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/agents/software-agents", tags=["Software Agents"])

SW_AGENT_VERSION = "1.0.1"   # bump with swagent/main.go swVersion

_OS_STEPS = {
    "linux": "On that machine, open a terminal as root (sudo).",
    "windows": "On that machine, open Windows PowerShell as Administrator (not Command Prompt).",
}

# ── The library: every agent CAIVA lists. built=False entries never get a command. ──
# login: what the agent needs to read the product, per OS (shown as an install step).
LIBRARY: List[Dict[str, Any]] = [
    # Operating systems (the existing OS agent; installed through POST /agents)
    {"key": "windows", "name": "Windows", "category": "os", "built": True, "os": ["windows"],
     "arch": {"windows": ["amd64"]}, "version": AGENT_VERSION,
     "collects": ["Hardware, OS and installed software", "Security telemetry (Defender, firewall, BitLocker)", "CIS Windows checks run locally"],
     "cis": "CIS Microsoft Windows 10/11 and Server"},
    {"key": "linux", "name": "Linux", "category": "os", "built": True, "os": ["linux"],
     "arch": {"linux": ["amd64"]}, "version": AGENT_VERSION,
     "collects": ["Hardware, OS and installed packages", "Listening ports and services", "CIS Linux checks run locally (OpenSCAP)"],
     "cis": "CIS Ubuntu, Debian, RHEL, Alma, Rocky, Amazon Linux"},
    {"key": "macos", "name": "macOS", "category": "os", "built": True, "os": ["macos"],
     "arch": {"macos": ["amd64", "arm64"]}, "version": AGENT_VERSION,
     "collects": ["Hardware, OS and Homebrew software", "CIS macOS shell checks run locally"],
     "cis": "CIS Apple macOS"},
    # Databases
    {"key": "postgresql", "name": "PostgreSQL", "category": "database", "built": True, "runner": "postgres_sql",
     "os": ["linux", "windows"], "arch": {"linux": ["amd64", "arm64"], "windows": ["amd64"]},
     "collects": ["Version, build, port and config files", "Settings: listen addresses, TLS, password hashing, logging",
                  "Roles and privileges, databases, extensions, pg_hba rules", "CIS PostgreSQL rules run as read-only SQL"],
     "cis": "CIS PostgreSQL 10 to 18",
     "login": {"linux": "No login needed: the agent runs as root and reads PostgreSQL as the postgres OS user (peer authentication).",
               "windows": "PostgreSQL on Windows has no OS login. Create {dir}\\local.json with a read-only role, "
                          "for example {{\"user\": \"caiva_ro\", \"password\": \"...\"}} (grant it pg_read_all_settings and pg_monitor), "
                          "then run Restart-Service {svc}. The file stays on this server; the agent never sends it."}},
    {"key": "mysql", "name": "MySQL", "category": "database", "built": True, "runner": "mysql_sql",
     "os": ["linux", "windows"], "arch": {"linux": ["amd64", "arm64"], "windows": ["amd64"]},
     "collects": ["Version, edition, port and config files", "Variables: file access, logging, passwords, TLS",
                  "Accounts and their authentication plugins", "CIS MySQL rules run as read-only SQL"],
     "cis": "CIS Oracle MySQL 5.6 to 8.4",
     "login": {"linux": "No login needed when root can sign in over the local socket (auth_socket). Otherwise create {dir}/local.json "
                        "with a read-only user, for example {{\"user\": \"caiva_ro\", \"password\": \"...\"}}. It never leaves this server.",
               "windows": "Create {dir}\\local.json with a read-only user, for example {{\"user\": \"caiva_ro\", \"password\": \"...\"}} "
                          "(add \"port\" if not 3306; GRANT it SELECT ON mysql.* and SHOW DATABASES, or other databases stay hidden), "
                          "then run Restart-Service {svc}. The file stays on this server; the agent never sends it."}},
    {"key": "mariadb", "name": "MariaDB", "category": "database", "built": True, "runner": "mysql_sql",
     "os": ["linux", "windows"], "arch": {"linux": ["amd64", "arm64"], "windows": ["amd64"]},
     "collects": ["Version, port and config files", "Variables: file access, logging, passwords, TLS",
                  "Accounts and their authentication plugins", "Settings report (no CIS MariaDB benchmark in the library yet)"],
     "cis": "No CIS MariaDB benchmark in the library",
     "login": {"linux": "No login needed when root can sign in over the local socket (unix_socket). Otherwise create {dir}/local.json "
                        "with a read-only user. It never leaves this server.",
               "windows": "Create {dir}\\local.json with a read-only user, for example {{\"user\": \"caiva_ro\", \"password\": \"...\"}} "
                          "(add \"port\" if not 3306; GRANT it SELECT ON mysql.* and SHOW DATABASES, or other databases stay hidden), "
                          "then run Restart-Service {svc}. The file stays on this server."}},
    {"key": "mssql", "name": "Microsoft SQL Server", "category": "database", "built": True, "runner": "mssql_sql",
     "os": ["windows", "linux"], "arch": {"windows": ["amd64"], "linux": ["amd64", "arm64"]},
     "collects": ["Version, edition, instance and TCP port", "Server configuration (xp_cmdshell, CLR, remote access, …)",
                  "Logins with password policy, databases (trustworthy, encryption), audits", "CIS SQL Server rules run as read-only SQL"],
     "cis": "CIS Microsoft SQL Server 2008 R2 to 2025",
     "login": {"windows": "The agent signs in with Windows authentication as its service account (LocalSystem). Give that account a "
                          "read-only login in SQL Server (VIEW SERVER STATE and VIEW ANY DEFINITION), or put a SQL login in "
                          "{dir}\\local.json and run Restart-Service {svc}. The file stays on this server.",
               "linux": "Install sqlcmd (mssql-tools18) and create {dir}/local.json with a read-only SQL login, for example "
                        "{{\"user\": \"caiva_ro\", \"password\": \"...\"}}. It never leaves this server."}},
    {"key": "oracle", "name": "Oracle Database", "category": "database", "built": False, "os": ["linux", "windows"],
     "collects": ["Planned: version, parameters, users and profiles, auditing"], "cis": "CIS Oracle Database 11g to 26ai"},
    {"key": "db2", "name": "IBM Db2", "category": "database", "built": False, "os": ["linux", "windows"],
     "collects": ["Planned: version, instance configuration, authorities"], "cis": "CIS IBM Db2 9 to 12.1"},
    # Web and application servers
    {"key": "apache", "name": "Apache HTTP Server", "category": "web", "built": True, "runner": "linux_ssh",
     "os": ["linux", "windows"], "arch": {"linux": ["amd64", "arm64"], "windows": ["amd64"]},
     "collects": ["Version, loaded modules, config files and Listen ports", "Settings: ServerTokens, TraceEnable, limits, timeouts",
                  "TLS protocols and ciphers, logging, headers, directory listing", "CIS Apache rules run locally (Linux)"],
     "cis": "CIS Apache HTTP Server 2.2 and 2.4",
     "login": {"linux": "No login needed: the agent reads the configuration files as root.",
               "windows": "No login needed: the agent reads the configuration files as LocalSystem."}},
    {"key": "nginx", "name": "Nginx", "category": "web", "built": True, "runner": "linux_ssh",
     "os": ["linux", "windows"], "arch": {"linux": ["amd64", "arm64"], "windows": ["amd64"]},
     "collects": ["Version, build options, every config file (nginx -T) and listen ports", "Settings: server_tokens, limits, timeouts, user",
                  "TLS protocols and ciphers, logging, security headers, autoindex", "CIS NGINX rules run locally (Linux)"],
     "cis": "CIS NGINX",
     "login": {"linux": "No login needed: the agent reads the configuration as root.",
               "windows": "No login needed: the agent reads the configuration as LocalSystem."}},
    {"key": "iis", "name": "Microsoft IIS", "category": "web", "built": True, "runner": "windows_winrm",
     "os": ["windows"], "arch": {"windows": ["amd64"]},
     "collects": ["Version, sites, bindings and application pools", "Server settings: directory browsing, request filtering, error pages, authentication",
                  "Logging, custom headers and SCHANNEL TLS protocols", "CIS IIS rules run locally in PowerShell"],
     "cis": "CIS Microsoft IIS 8 and 10",
     "login": {"windows": "No login needed: the agent reads IIS configuration as LocalSystem."}},
    {"key": "websphere", "name": "IBM WebSphere Liberty", "category": "web", "built": False, "os": ["linux", "windows"],
     "collects": ["Planned: version, server.xml security settings"], "cis": "CIS IBM WebSphere Liberty"},
    {"key": "safari", "name": "Safari", "category": "browser", "built": False, "os": ["macos"],
     "collects": ["Planned: version, managed profiles and extensions (macOS)"], "cis": "No CIS Safari benchmark in the library"},
    # Collaboration
    {"key": "sharepoint", "name": "Microsoft SharePoint", "category": "collaboration", "built": False, "os": ["windows"],
     "collects": ["Planned: version, farm and web application security settings"], "cis": "CIS Microsoft SharePoint 2016 and 2019"},
]
from grc.routers.software_agent_apps import APP_ENTRIES  # noqa: E402

# Aliases of the dedicated / planned rows (app rows carry their own).
_ALIASES = {
    "windows": r"^windows\b|microsoft.?windows", "linux": r"\blinux\b|ubuntu|debian|rhel|red.?hat|centos|rocky|alma",
    "macos": r"macos|mac.?os|os.?x", "postgresql": r"postgres", "mysql": r"^mysql|mysql.?server", "mariadb": r"mariadb",
    "mssql": r"^mssql|sql.?server|microsoft.?sql", "apache": r"^apache.?(httpd|http|2\b|$)|^httpd$|^apache2$",
    "nginx": r"nginx", "iis": r"^iis\b|internet.?information", "oracle": r"oracle.?(db|database)",
    "db2": r"\bdb2\b", "websphere": r"websphere", "sharepoint": r"sharepoint", "safari": r"^safari\b",
}
for _e in LIBRARY:
    _e.setdefault("aliases", _ALIASES.get(_e["key"], "^" + _e["key"] + "$"))
    _e.setdefault("level", "os" if _e["category"] == "os" else ("full" if _e.get("built") else "planned"))
LIBRARY.extend(APP_ENTRIES)
LIB = {e["key"]: e for e in LIBRARY}
SOFTWARE_KEYS = {e["key"] for e in LIBRARY if e["category"] != "os"}
_ALIAS_RE = [(re.compile(e["aliases"], re.I), e["key"]) for e in LIBRARY if e["category"] != "os"]


def library_key_for(software: Optional[str]) -> Optional[str]:
    """'postgresql-18', 'PostgreSQL 18 (x64)', 'postgres' → 'postgresql'. None when no agent covers it."""
    s = (software or "").strip()
    if not s:
        return None
    from grc.modules.compliance_plugins.services.software_normaliser import normalise_software
    cands = []
    try:
        k = normalise_software(s)
        if k:
            cands.append(k)
    except Exception:  # noqa: BLE001 — a normaliser hiccup must not hide a plain match below
        pass
    cands += [s.lower(), re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")]
    for c in cands:
        if c in SOFTWARE_KEYS:
            return c
    for c in cands:
        for pat, key in _ALIAS_RE:
            if pat.search(c):
                return key
    return None


# ── binaries ──────────────────────────────────────────────────────────────────
def _bin_key(key: str) -> str:
    """Dedicated agents have their own binary; every app-level product shares the app agent."""
    return "app" if LIB.get(key, {}).get("level") == "app" else key


def _bin_name(key: str, platform: str) -> str:
    return f"ava-swagent-{_bin_key(key)}-{platform}" + (".exe" if platform.startswith("windows") else "")


def _platforms(e: Dict[str, Any]) -> List[str]:
    return [f"{o}-{a}" for o, archs in (e.get("arch") or {}).items() for a in archs]


def _binaries(e: Dict[str, Any]) -> Dict[str, bool]:
    if e["category"] == "os" or not e.get("built"):
        return {}
    return {p: os.path.exists(os.path.join(AGENT_DIST, _bin_name(e["key"], p))) for p in _platforms(e)}


def _public_entry(e: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in e.items() if k not in ("login", "runner", "spec", "aliases")}
    out["version"] = e.get("version") or (SW_AGENT_VERSION if e.get("built") else None)
    out["mode"] = None if e["category"] == "os" else f"sw:{e['key']}"
    out["binaries"] = _binaries(e)
    return out


# ── install commands + steps ──────────────────────────────────────────────────
_TOKEN_RE = re.compile(r"^enr_[A-Za-z0-9_-]{20,80}$")
_SLUG_RE = re.compile(r"^[a-z0-9_-]{0,63}$")


def _state_dir(key: str, os_name: str) -> str:
    return f"C:\\ProgramData\\AvaAgent-{key}" if os_name == "windows" else f"/etc/ava-agent-{key}"


def _install(request: Request, key: str, token: str, tenant: str, reach: Optional[str],
             login: Optional[str] = None) -> Dict[str, Any]:
    e = LIB[key]
    base = _agent_base(request, reach)
    params = [f"tenant_slug={tenant}"] if tenant else []
    if (reach or "public").strip().lower() == "private":
        params.append("reach=private")
    prompt = login == "prompt" and key in LOGIN_ENGINE
    if prompt:
        params.append("login=prompt")
    q = ("?" + "&".join(params)) if params else ""
    out: Dict[str, Any] = {}
    for os_name in ("linux", "windows"):
        if os_name not in e["os"]:
            out[os_name] = None
            continue
        url = f"{base}/api/agents/software-agents/installer/{key}/{os_name}/{token}{q}"
        cmd = (f'iwr "{url}" -UseBasicParsing | iex' if os_name == "windows" else f'curl -fsSL "{url}" | sudo sh')
        svc = f"AvaAgent-{key}" if os_name == "windows" else f"ava-agent-{key}"
        how = (e.get("login") or {}).get(os_name, "").format(dir=_state_dir(key, os_name), svc=svc) or (
            f"No login needed: the agent reads {e['name']}'s install, services, processes and settings as "
            f"{'LocalSystem' if os_name == 'windows' else 'root'}, read-only.")
        out[os_name] = {"command": cmd, "service": svc, "state_dir": _state_dir(key, os_name), "steps": [
            f"{_OS_STEPS[os_name]} It must be the machine where {e['name']} runs.",
            f"Paste the command and press Enter. It installs the CAIVA {e['name']} agent as the "
            f"{'Windows service' if os_name == 'windows' else 'systemd service'} {svc}.",
            (_PROMPT_STEP[os_name] if prompt else _SAVED_STEP if login == "saved" and key in LOGIN_ENGINE else how),
            "Within a minute this panel shows Connected, and the asset gets the version, the settings and its CIS results.",
        ]}
    return out


_PROMPT_STEP = {
    "windows": "The command asks for the agent's read-only database login (user, password, optional host and port) and "
               "writes it to local.json on this server only (SYSTEM and Administrators). It never reaches CAIVA. "
               "For automation set CAIVA_DB_USER / CAIVA_DB_PASSWORD (optional CAIVA_DB_HOST, CAIVA_DB_PORT) first.",
    "linux": "The command asks for the agent's read-only database login (Enter on an empty user keeps OS peer / socket "
             "auth) and writes it to local.json on this server only (root, 0600). It never reaches CAIVA. For "
             "automation export CAIVA_DB_USER / CAIVA_DB_PASSWORD (optional CAIVA_DB_HOST, CAIVA_DB_PORT) first.",
}
_SAVED_STEP = ("No login to type: the agent fetches the saved login bound to this asset once, over its own "
               "authenticated channel, and keeps it on this server only.")


def _cleanup_unused(db: Session, tenant_id: int, mode: str, asset_id: Optional[int], user_id: Optional[int]) -> None:
    """Drop this user's earlier never-used tokens for the same agent + asset, so
    opening the panel again does not pile up pending rows in the fleet list."""
    q = (db.query(ComplianceAgent)
         .filter(ComplianceAgent.tenant_id == tenant_id, ComplianceAgent.mode == mode,
                 ComplianceAgent.status == "pending", ComplianceAgent.enrolled_at.is_(None),
                 ComplianceAgent.api_token_hash.is_(None), ComplianceAgent.created_by_user_id == user_id))
    q = q.filter(ComplianceAgent.asset_id == asset_id) if asset_id else q.filter(ComplianceAgent.asset_id.is_(None))
    for a in q.all():
        db.delete(a)


def _tenant_asset(db: Session, tenant_id: int, asset_id: Optional[int], what: str) -> Optional[ITAsset]:
    if asset_id is None:
        return None
    a = db.get(ITAsset, asset_id)
    if a is None or a.tenant_id != tenant_id:
        raise HTTPException(404, f"{what} not found")
    return a


# Owner rule 2026-12-07: software that needs no login (browsers, apps, web servers…) gets no agent of its own; the
# host's OS agent reads it. Only software with its own users (databases) keeps a separate agent.
_HOST_READS_WHY = ("{name} needs no login, so it has no separate agent: the host's own CAIVA agent (Windows / Linux) reads it "
                   "once it is tracked as an asset.")


def _host_reads(e: Dict[str, Any]) -> bool:
    from grc.services.software_track import host_reads
    return host_reads(None, e["key"]) == e["key"]


# Products whose deep settings sit behind their own admin login even though they are not databases (owner 2026-12-07).
_OWN_LOGIN = {"sharepoint", "exchange"}


def _read_by(e: Dict[str, Any]) -> str:
    """'host': no login, the host's agent reads it (or will, once its recipe is built); 'own': it has its own login."""
    from grc.services.software_track import software_kind
    if e["category"] == "os":
        return "own"
    if _host_reads(e):
        return "host"
    return "own" if e["key"] in _OWN_LOGIN or software_kind(None, e["key"])["needs_login"] else "host"


def _issue(db: Session, request: Request, current_user: GRCUser, key: str, *,
           host_asset_id: Optional[int], child_asset_id: Optional[int], reach: Optional[str],
           login: Optional[str] = None) -> Dict[str, Any]:
    e = LIB.get(key)
    if e is None or e["category"] == "os":
        raise HTTPException(404, "Unknown software agent")
    if not e.get("built"):
        raise HTTPException(409, f"The {e['name']} agent is not built yet")
    if _host_reads(e):
        raise HTTPException(409, _HOST_READS_WHY.format(name=e["name"]))
    tenant_id = get_user_primary_tenant(current_user, db)
    host = _tenant_asset(db, tenant_id, host_asset_id, "Host asset")
    child = _tenant_asset(db, tenant_id, child_asset_id, "Software asset")
    if host is not None and child is not None and child.parent_asset_id not in (None, host.id):
        raise HTTPException(400, "That software asset is not on this host")
    mode = f"sw:{key}"
    _cleanup_unused(db, tenant_id, mode, child.id if child else None, current_user.id)
    where = (child.name if child else None) or (host.host_name or host.name if host else None)
    agent, enr = _new_agent(db, tenant_id, name=f"{e['name']} agent" + (f" · {where}" if where else ""),
                            mode=mode, os_family=None, asset_id=child.id if child else None,
                            user_id=current_user.id,
                            hostname=(host.host_name if host else (child.host_name if child else None)))
    agent.agent_name = agent.agent_name[:255]
    db.commit()
    db.refresh(agent)
    tenant = getattr(request.state, "tenant_slug", None) or ""
    on = host or child
    fam = " ".join(str(getattr(on, f, None) or "") for f in ("os_family", "os_version", "os_normalized")).lower() if on else ""
    # the install panel opens on the server's own OS; unknown -> None (the panel falls back to Linux)
    host_os = "windows" if "windows" in fam else ("linux" if any(x in fam for x in ("linux", "ubuntu", "debian", "rhel", "centos", "red hat", "rocky", "alma", "suse", "amazon")) else None)
    return {"agent_id": agent.id, "expires_in": int(ENROLLMENT_TTL.total_seconds()),
            "bound_asset_id": agent.asset_id, "host_os": host_os, "install": _install(request, key, enr, tenant, reach, login)}


# ── USER-facing ───────────────────────────────────────────────────────────────
@router.get("/library")
def library(current_user: GRCUser = Depends(require_auth)):
    """Every agent CAIVA lists (OS + software), built or not, with binaries present."""
    return {"agents": [{**_public_entry(e), "read_by": _read_by(e)}
                       for e in LIBRARY], "os_agent_version": AGENT_VERSION,
            "software_agent_version": SW_AGENT_VERSION}


class SwEnrollIn(BaseModel):
    reachability: Optional[str] = "public"
    host_asset_id: Optional[int] = None
    child_asset_id: Optional[int] = None


@router.post("/{key}/enroll")
def enroll_software_agent(key: str, body: SwEnrollIn, request: Request,
                          current_user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)):
    """A fresh single-use install command for one software agent (24 h)."""
    return _issue(db, request, current_user, key, host_asset_id=body.host_asset_id,
                  child_asset_id=body.child_asset_id, reach=body.reachability)


@router.get("/for-software")
def for_software(request: Request, software_key: str, host_asset_id: Optional[int] = None,
                 child_asset_id: Optional[int] = None, reachability: Optional[str] = "public",
                 name: Optional[str] = None, issue: bool = True, login: Optional[str] = None,
                 current_user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)):
    """Contract for the Track-as-asset drawer: is there an agent for this software,
    and if so the install commands, with an enrollment token bound to the child
    asset (child_asset_id) or, without one, attached on first report to the
    software on the host it runs on. Each call issues a new token and retires this
    user's earlier unused one for the same asset."""
    key = library_key_for(software_key) or (library_key_for(name) if name else None)
    e = LIB.get(key) if key else None
    if e is None:
        return {"available": False, "agent": None, "install": None,
                "reason": f"No CAIVA agent covers '{software_key}'."}
    agent_meta = {"key": e["key"], "name": e["name"], "versions": [SW_AGENT_VERSION] if e.get("built") else [],
                  "os_supported": e["os"], "collects": e["collects"], "cis": e.get("cis"), "level": e.get("level"),
                  "login_needed": login_needed(e["key"])}
    if not e.get("built"):
        return {"available": False, "agent": agent_meta, "install": None,
                "reason": f"The {e['name']} agent is not built yet."}
    if _host_reads(e):
        return {"available": False, "agent": {**agent_meta, "read_by": "host"}, "install": None, "reason": _HOST_READS_WHY.format(name=e["name"])}
    if not issue:   # preview (before the software asset exists): what would be installed, no token minted
        return {"available": True, "agent": agent_meta, "install": None, "reason": None}
    out = _issue(db, request, current_user, e["key"], host_asset_id=host_asset_id,
                 child_asset_id=child_asset_id, reach=reachability, login=login if login in LOGIN_MODES else None)
    return {"available": True, "agent": agent_meta, "agent_id": out["agent_id"], "bound_asset_id": out["bound_asset_id"],
            "expires_in": out["expires_in"], "host_os": out.get("host_os"), "install": out["install"], "reason": None}


@router.get("/status/{agent_id}")
def agent_status(agent_id: int, current_user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)):
    """Live state for the install panel: waiting → connected → reported."""
    tenant_id = get_user_primary_tenant(current_user, db)
    a = db.get(ComplianceAgent, agent_id)
    if a is None or a.tenant_id != tenant_id:
        raise HTTPException(404, "Agent not found")
    now = datetime.utcnow()
    st = _effective_status(a, now)
    asset = db.get(ITAsset, a.asset_id) if a.asset_id else None
    sw = ((asset.platform_properties or {}).get("software_agent") if asset is not None else None) or {}
    return {"agent_id": a.id, "status": st, "connected": st == "active", "reported": a.last_result_at is not None,
            "hostname": a.hostname, "asset_id": a.asset_id, "asset_name": asset.name if asset is not None else None,
            "product": sw.get("product"), "version": sw.get("version"),
            "last_heartbeat_at": a.last_heartbeat_at.isoformat() if a.last_heartbeat_at else None,
            "last_result_at": a.last_result_at.isoformat() if a.last_result_at else None}


# ── downloads (token / file gated, no session — same model as the OS agent) ───
@router.get("/bin/{key}/{platform}")
def download_binary(key: str, platform: str):
    e = LIB.get(key)
    if e is None or e["category"] == "os" or not e.get("built") or platform not in _platforms(e):
        raise HTTPException(404, "Unknown agent or platform")
    path = os.path.join(AGENT_DIST, _bin_name(key, platform))
    if not os.path.exists(path):
        raise HTTPException(503, "Agent binary not built yet for this platform")
    return FileResponse(path, media_type="application/octet-stream", filename=_bin_name(key, platform))


def _linux_script(url: str, key: str, token: str, tenant: str, prompt: bool = False) -> str:
    bkey = _bin_key(key)
    args = f" --app {key}" if bkey == "app" else ""
    return f"""#!/bin/sh
# CAIVA {LIB[key]['name']} agent installer (Linux): installs the agent as the systemd
# service ava-agent-{key}; it enrols, reports the instance and runs its CIS rules locally.
set -e
AVA_URL="{url}"
AVA_ENROLL="{token}"
AVA_TENANT="{tenant}"
KEY="{key}"
[ "$(id -u)" -eq 0 ] || {{ echo "Run as root (sudo)"; exit 1; }}
case "$(uname -m)" in
  x86_64|amd64) ARCH=amd64 ;;
  aarch64|arm64) ARCH=arm64 ;;
  *) echo "Unsupported architecture: $(uname -m)"; exit 1 ;;
esac
DIR="/etc/ava-agent-$KEY"
install -d -m 755 /opt/ava-agent
install -d -m 700 "$DIR"
systemctl stop "ava-agent-$KEY" 2>/dev/null || true
rm -f "$DIR/agent.json"   # this (re)install claims the fresh enrollment; local.json is kept
echo "Downloading the CAIVA $KEY agent..."
curl -fsSL "$AVA_URL/api/agents/software-agents/bin/$KEY/linux-$ARCH" -o "/opt/ava-agent/ava-swagent-$KEY"   # {bkey} agent
chmod 755 "/opt/ava-agent/ava-swagent-$KEY"
umask 077
{_LINUX_PROMPT if prompt else ""}cat > "$DIR/config.json" <<CFG
{{"URL": "$AVA_URL", "Tenant": "$AVA_TENANT", "Enroll": "$AVA_ENROLL", "Proxy": "${{HTTPS_PROXY:-}}"}}
CFG
cat > "/etc/systemd/system/ava-agent-$KEY.service" <<UNIT
[Unit]
Description=CAIVA $KEY agent
After=network-online.target
Wants=network-online.target
[Service]
ExecStart=/opt/ava-agent/ava-swagent-$KEY{args}
Restart=always
RestartSec=10
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now "ava-agent-$KEY"
echo "CAIVA $KEY agent installed and started (log: $DIR/agent.log, optional local login: $DIR/local.json)."
"""


def _windows_script(url: str, key: str, token: str, tenant: str, prompt: bool = False) -> str:
    args = f" --app {key}" if _bin_key(key) == "app" else ""
    return f"""# CAIVA {LIB[key]['name']} agent installer (Windows). Run in an elevated PowerShell.
$ErrorActionPreference = "Stop"
# Not elevated -> the locked agent folder gives a bare "Access denied" later; say so now. (throw, not exit: iex runs in the user's shell)
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {{ throw "Run this in PowerShell opened as Administrator (right-click PowerShell > Run as administrator), then paste the same command again." }}
$AvaUrl = "{url}"
$AvaEnroll = "{token}"
$AvaTenant = "{tenant}"
$Key = "{key}"
$Svc = "AvaAgent-$Key"
$dir = "$env:ProgramData\\AvaAgent-$Key"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
icacls "$dir" /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" 2>$null | Out-Null
$ErrorActionPreference = "SilentlyContinue"
sc.exe failure $Svc reset= 0 actions= "" 2>$null | Out-Null
sc.exe stop $Svc 2>$null | Out-Null
Stop-Process -Name "ava-swagent-$Key" -Force -ErrorAction SilentlyContinue
sc.exe delete $Svc 2>$null | Out-Null
Remove-Item "$dir\\agent.json" -Force -ErrorAction SilentlyContinue   # claim the fresh enrollment; local.json is kept
$exe = "$dir\\ava-swagent-$Key.exe"
for ($i = 0; $i -lt 20; $i++) {{
  if (-not (Test-Path $exe)) {{ break }}
  try {{ $fh = [System.IO.File]::Open($exe, 'Open', 'ReadWrite', 'None'); $fh.Close(); break }}
  catch {{ Stop-Process -Name "ava-swagent-$Key" -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 1000 }}
}}
$ErrorActionPreference = "Stop"
Write-Host "Downloading the CAIVA $Key agent..."
Invoke-WebRequest "$AvaUrl/api/agents/software-agents/bin/$Key/windows-amd64" -OutFile $exe -UseBasicParsing
$cfg = @{{ URL = $AvaUrl; Tenant = $AvaTenant; Enroll = $AvaEnroll; Proxy = $env:HTTPS_PROXY }} | ConvertTo-Json -Compress
[IO.File]::WriteAllText("$dir\\config.json", $cfg, (New-Object Text.UTF8Encoding $false))   # no BOM: the agent JSON reader rejects one
{_WINDOWS_PROMPT if prompt else ""}$bin = "`"$exe`"{args}"
sc.exe create $Svc binPath= $bin start= auto obj= LocalSystem DisplayName= "CAIVA $Key agent" 2>$null | Out-Null
sc.exe config $Svc binPath= $bin start= auto obj= LocalSystem | Out-Null
sc.exe failure $Svc reset= 86400 actions= restart/5000/restart/5000/restart/5000 | Out-Null
sc.exe description $Svc "CAIVA $Key agent - read-only instance facts + CIS checks" | Out-Null
sc.exe start $Svc | Out-Null
Write-Host "CAIVA $Key agent installed as the Windows service $Svc (log: $dir\\agent.log, optional local login: $dir\\local.json)."
"""


# Option A: the agent's database login is typed ON THE SERVER and written to local.json there (no BOM, locked down);
# the password never reaches CAIVA. CAIVA_DB_USER / CAIVA_DB_PASSWORD (+ _HOST, _PORT) make it non-interactive.
_WINDOWS_PROMPT = r"""$lj = "$dir\local.json"
if ($env:CAIVA_DB_USER) {
  $u = $env:CAIVA_DB_USER; $pw = $env:CAIVA_DB_PASSWORD; $h = $env:CAIVA_DB_HOST; $pt = $env:CAIVA_DB_PORT
} else {
  Write-Host "The agent needs a read-only database login. It is stored on this server only and never sent to CAIVA."
  $u = Read-Host "Database user (Enter to keep the current one)"
  if ($u) {
    $sp = Read-Host "Password" -AsSecureString
    $bs = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sp)
    try { $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bs) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bs) }
    $h = Read-Host "Host (Enter for 127.0.0.1)"; $pt = Read-Host "Port (Enter for the default)"
  }
}
if ($u) {
  $o = [ordered]@{ user = $u; password = $pw }
  if ($h) { $o.host = $h }
  if ($pt) { $o.port = [int]$pt }
  [IO.File]::WriteAllText($lj, ($o | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding $false))
  icacls "$lj" /inheritance:r /grant:r "SYSTEM:F" "Administrators:F" 2>$null | Out-Null
  Remove-Variable pw, o -ErrorAction SilentlyContinue
  Write-Host "Saved the agent's login to $lj (SYSTEM and Administrators only)."
}
"""
_LINUX_PROMPT = r"""LJ="$DIR/local.json"
jesc() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }
if [ -n "${CAIVA_DB_USER:-}" ]; then
  U="$CAIVA_DB_USER"; P="${CAIVA_DB_PASSWORD:-}"; H="${CAIVA_DB_HOST:-}"; PT="${CAIVA_DB_PORT:-}"
elif (: < /dev/tty) 2>/dev/null; then   # a terminal to ask on (automation without CAIVA_DB_USER: skipped)
  echo "The agent may need a read-only database login (stored on this server only, never sent to CAIVA)."
  printf "Database user (Enter to use OS peer / socket auth): " > /dev/tty; read -r U < /dev/tty || U=""
  if [ -n "$U" ]; then
    printf "Password: " > /dev/tty; stty -echo < /dev/tty; read -r P < /dev/tty || P=""; stty echo < /dev/tty; echo > /dev/tty
    printf "Host (Enter for 127.0.0.1): " > /dev/tty; read -r H < /dev/tty || H=""
    printf "Port (Enter for the default): " > /dev/tty; read -r PT < /dev/tty || PT=""
  fi
fi
if [ -n "${U:-}" ]; then
  J="{\"user\": \"$(jesc "$U")\", \"password\": \"$(jesc "$P")\""
  [ -n "${H:-}" ] && J="$J, \"host\": \"$(jesc "$H")\""
  case "${PT:-}" in ''|*[!0-9]*) ;; *) J="$J, \"port\": $PT" ;; esac
  printf '%s}\n' "$J" > "$LJ"; chmod 600 "$LJ"; unset P J
  echo "Saved the agent's login to $LJ (root only, 0600)."
fi
"""


@router.get("/installer/{key}/{os_name}/{enrollment_token}", response_class=PlainTextResponse)
def download_installer(key: str, os_name: str, enrollment_token: str, request: Request, reach: str = "public",
                       login: str = "none"):
    """Personalised installer with the enrollment token and tenant baked in. The token
    is the auth (as for the OS agent). Inputs are whitelisted: they end up in a script."""
    e = LIB.get(key)
    if e is None or e["category"] == "os" or not e.get("built") or os_name not in e["os"]:
        raise HTTPException(404, "Unknown agent or OS")
    tenant = getattr(request.state, "tenant_slug", None) or ""
    if not _TOKEN_RE.match(enrollment_token) or not _SLUG_RE.match(tenant):
        raise HTTPException(400, "Malformed enrollment token")
    url = _agent_base(request, reach)
    prompt = login == "prompt" and key in LOGIN_ENGINE
    return (_linux_script if os_name == "linux" else _windows_script)(url, key, enrollment_token, tenant, prompt)


@router.get("/app-spec")
def app_spec(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    """What the application agent looks for (its product's AppSpec). Agent token auth."""
    agent = _agent_by_api_token(db, authorization)
    e = LIB.get((agent.mode or "")[3:]) if (agent.mode or "").startswith("sw:") else None
    if e is None or e.get("level") != "app":
        raise HTTPException(404, "No application spec for this agent")
    return e["spec"]


# ── The agent's database login: entered on the server (A) or a saved login from CAIVA (B) ──
# Only databases need one (Windows always; Linux when peer / socket auth is not available). A: the install command
# prompts on the server and writes local.json there; the password never reaches CAIVA. B: a saved login is bound to
# this software asset and the agent fetches it once over its own authenticated channel.
LOGIN_ENGINE = {"postgresql": "postgres", "mysql": "mysql", "mariadb": "mysql", "mssql": "mssql"}
LOGIN_MODES = ("prompt", "saved", "none")


def login_needed(key: Optional[str]) -> Dict[str, bool]:
    """Per OS: does this agent need a database login? Linux PostgreSQL uses peer auth and MySQL / MariaDB the root
    socket; SQL Server on Linux has neither."""
    if key not in LOGIN_ENGINE:
        return {}
    return {"windows": True, "linux": key == "mssql"}


class AgentLoginIn(BaseModel):
    mode: str
    credential_id: Optional[int] = None    # a Saved login (CredentialProfile) of the same engine
    connection_id: Optional[int] = None    # or the connection the embedded wizard just saved for this asset
    # or a new login typed for the agent: saved WITHOUT a test from CAIVA (the database is usually behind NAT, reachable
    # only from the server the agent runs on); the agent tests it when it fetches it and reports the result
    user: Optional[str] = None
    password: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None


_SQL_ITYPE = {"postgres": "postgres_sql", "mysql": "mysql_sql", "mssql": "mssql_sql"}


def _agent_key_of(child: ITAsset) -> Optional[str]:
    pp = child.platform_properties if isinstance(child.platform_properties, dict) else {}
    sw = pp.get("software_agent") or {}
    return sw.get("key") or library_key_for(child.os_normalized or "") or library_key_for((child.name or "").split(" @ ")[0])


@router.put("/login/{asset_id}")
def set_agent_login(asset_id: int, body: AgentLoginIn, request: Request,
                    current_user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)):
    """How this software asset's agent signs in to its database: 'prompt' (entered on the server), 'saved' (a saved
    login bound to this asset, fetched by its agent) or 'none' (OS auth). Can be changed at any time."""
    from grc.models import AuditLog, CredentialProfile, IntegrationConnection
    tenant_id = get_user_primary_tenant(current_user, db)
    child = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tenant_id).first()
    if child is None:
        raise HTTPException(404, "Asset not found")
    engine = LOGIN_ENGINE.get(_agent_key_of(child) or "")
    if engine is None:
        raise HTTPException(400, "This software's agent does not use a database login.")
    if body.mode not in LOGIN_MODES:
        raise HTTPException(400, f"mode must be one of {', '.join(LOGIN_MODES)}")
    rec: Dict[str, Any] = {"mode": body.mode, "set_at": datetime.utcnow().isoformat(), "set_by": getattr(current_user, "id", None)}
    if body.mode == "saved":
        if body.connection_id:
            c = db.query(IntegrationConnection).filter(IntegrationConnection.id == body.connection_id,
                                                       IntegrationConnection.tenant_id == tenant_id).first()
            if c is None or not str(c.integration_type or "").startswith(engine):
                raise HTTPException(404, f"No {engine} login with that id.")
            from grc.services.software_track import bind_login
            bind_login(c, child)   # a bound login serves this asset only (connection_matcher)
            rec.update({"connection_id": c.id, "label": c.connection_name})
        elif body.credential_id:
            cp = db.query(CredentialProfile).filter(CredentialProfile.id == body.credential_id, CredentialProfile.tenant_id == tenant_id,
                                                    CredentialProfile.is_active.is_(True)).first()
            if cp is None or (cp.kind or "").lower() != engine:
                raise HTTPException(404, f"No saved {engine} login with that id.")
            rec.update({"credential_id": cp.id, "label": cp.name})
        elif body.user:
            if not body.password or not (body.port is None or 0 < body.port < 65536):
                raise HTTPException(400, "Enter the login's password (and a port between 1 and 65535).")
            from grc.routers.assets_router import _save_software_login
            cp = _save_software_login(db, child, engine, _SQL_ITYPE[engine], f"{child.name} · agent",
                                      (body.host or "127.0.0.1").strip(), body.port or {"postgres": 5432, "mysql": 3306, "mssql": 1433}[engine],
                                      (body.database or "").strip(), body.user.strip(), body.password)
            rec.update({"credential_id": cp.id, "label": cp.name, "tested_by": "agent"})
        else:
            raise HTTPException(400, "Pick a saved login (credential_id), or enter one for the agent (user, password).")
    pp = dict(child.platform_properties or {})
    pp["agent_login"] = rec
    child.platform_properties = pp
    db.add(AuditLog(tenant_id=tenant_id, user_id=getattr(current_user, "id", None), action="agent_login.set",
                    resource_type="it_asset", resource_id=child.id,
                    changes={"mode": body.mode, "label": rec.get("label"), "credential_id": rec.get("credential_id"),
                             "connection_id": rec.get("connection_id")}))
    request.state.audit_explicit = True
    db.commit()
    return {"ok": True, "asset_id": child.id, "mode": body.mode, "label": rec.get("label")}


def saved_login_for_agent(db: Session, agent: ComplianceAgent) -> Dict[str, Any]:
    """The decrypted login bound to this agent's software asset. 403 for any agent that is not the current agent
    of that asset, or when the asset's login is not a saved one."""
    from grc.crypto import decrypt_secret
    from grc.models import CredentialProfile, IntegrationConnection
    if not (agent.mode or "").startswith("sw:") or not agent.asset_id:
        raise HTTPException(403, "Only a software agent bound to a software asset can fetch its login.")
    child = db.query(ITAsset).filter(ITAsset.id == agent.asset_id, ITAsset.tenant_id == agent.tenant_id).first()
    # the asset's current agent = its newest ENROLLED one (a command shown but never run is not an agent yet)
    current = (db.query(ComplianceAgent).filter(ComplianceAgent.tenant_id == agent.tenant_id, ComplianceAgent.asset_id == agent.asset_id,
                                                ComplianceAgent.mode.like("sw:%"), ComplianceAgent.revoked_at.is_(None),
                                                ComplianceAgent.api_token_hash.isnot(None))
               .order_by(ComplianceAgent.id.desc()).first())
    pp = child.platform_properties if child is not None and isinstance(child.platform_properties, dict) else {}
    rec = pp.get("agent_login") or {}
    if child is None or current is None or current.id != agent.id or rec.get("mode") != "saved":
        raise HTTPException(403, "No saved login is bound to this agent.")
    engine = LOGIN_ENGINE.get((agent.mode or "")[3:]) or "postgres"
    if rec.get("connection_id"):
        c = db.query(IntegrationConnection).filter(IntegrationConnection.id == rec["connection_id"],
                                                   IntegrationConnection.tenant_id == agent.tenant_id).first()
        ex = (c.credentials_extra_json if c is not None and isinstance(c.credentials_extra_json, dict) else None) or {}
        if c is None or ex.get("asset_id") != child.id:
            raise HTTPException(403, "The saved login is not bound to this asset.")
        return {"user": ex.get(f"{engine}_username") or c.username,
                "password": decrypt_secret(ex.get(f"{engine}_password") or c.password) or "",
                "host": ex.get(f"{engine}_host"), "port": ex.get(f"{engine}_port") or c.console_port,
                "database": ex.get(f"{engine}_database")}
    cp = db.query(CredentialProfile).filter(CredentialProfile.id == rec.get("credential_id"), CredentialProfile.tenant_id == agent.tenant_id,
                                            CredentialProfile.is_active.is_(True)).first()
    if cp is None:
        raise HTTPException(403, "The saved login no longer exists.")
    ex = cp.extra_json if isinstance(cp.extra_json, dict) else {}
    return {"user": cp.username, "password": decrypt_secret(cp.secret_encrypted) or "", "host": ex.get(f"{engine}_host"),
            "port": cp.port or ex.get(f"{engine}_port"), "database": ex.get(f"{engine}_database")}


@router.get("/login")
def agent_fetch_login(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    """AGENT-facing (its aak_ token): the saved login bound to its software asset. Every fetch, and every refusal,
    is audit-logged (never the secret); any other agent gets 403."""
    from grc.models import AuditLog
    agent = _agent_by_api_token(db, authorization)
    try:
        login = saved_login_for_agent(db, agent)
    except HTTPException as ex:
        db.add(AuditLog(tenant_id=agent.tenant_id, action="agent_login.refused", resource_type="it_asset",
                        resource_id=agent.asset_id, changes={"agent_id": agent.id, "reason": ex.detail}))
        db.commit()
        raise
    db.add(AuditLog(tenant_id=agent.tenant_id, action="agent_login.fetched", resource_type="it_asset",
                    resource_id=agent.asset_id, changes={"agent_id": agent.id, "user": login.get("user")}))
    db.commit()
    port = str(login.get("port") or "").strip()
    login["port"] = int(port) if port.isdigit() else None   # the agent's local.json port is a number
    return {k: v for k, v in login.items() if v not in (None, "")}


class AgentLoginTestIn(BaseModel):
    ok: bool
    error: Optional[str] = None


@router.post("/login/result")
def agent_login_result(body: AgentLoginTestIn, authorization: Optional[str] = Header(default=None),
                       db: Session = Depends(get_db)):
    """AGENT-facing: the result of the agent's own test of the saved login it fetched (CAIVA cannot reach the
    database itself). Shown on the asset as "tested by the agent at ... · OK / failed: <reason>"."""
    from grc.models import AuditLog
    agent = _agent_by_api_token(db, authorization)
    saved_login_for_agent(db, agent)   # the same gate as the fetch: only the asset's current agent, only a saved login
    child = db.query(ITAsset).filter(ITAsset.id == agent.asset_id, ITAsset.tenant_id == agent.tenant_id).first()
    pp = dict(child.platform_properties or {})
    test = {"at": datetime.utcnow().isoformat(), "ok": bool(body.ok),
            "error": None if body.ok else (body.error or "the agent could not sign in")[:300], "agent_id": agent.id}
    pp["agent_login"] = {**(pp.get("agent_login") or {}), "test": test}
    child.platform_properties = pp
    db.add(AuditLog(tenant_id=agent.tenant_id, action="agent_login.tested", resource_type="it_asset",
                    resource_id=child.id, changes={"agent_id": agent.id, "ok": test["ok"], "error": test["error"]}))
    db.commit()
    return {"ok": True}


# ── AGENT-facing: the report ──────────────────────────────────────────────────
class SoftwareReportIn(BaseModel):
    software_key: str
    hostname: Optional[str] = None
    ip_address: Optional[str] = None
    os_family: Optional[str] = None
    agent_version: Optional[str] = None
    product: Optional[str] = None
    version: Optional[str] = None
    edition: Optional[str] = None
    ports: Optional[List[int]] = None
    config_paths: Optional[List[str]] = None
    properties: Optional[Dict[str, Any]] = None


_MAX_PROPS_BYTES = 2 * 1024 * 1024
_RESERVED_PP = {"software_agent", "agent", "recon"}


def _find_host(db: Session, tenant_id: int, hostname: Optional[str], ip: Optional[str]) -> Optional[ITAsset]:
    base = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.parent_asset_id.is_(None),
                                    ITAsset.asset_type != "application")
    if hostname:
        h = base.filter(ITAsset.host_name.ilike(hostname.strip())).order_by(ITAsset.id).first()
        if h is not None:
            return h
    if ip:
        return base.filter(ITAsset.ip_address == ip.strip()).order_by(ITAsset.id).first()
    return None


def _resolve_child(db: Session, agent: ComplianceAgent, key: str, body: SoftwareReportIn, now: datetime) -> ITAsset:
    """The child asset this agent reports into: the bound one, else the host's
    child for this software, else a new child under the host (or standalone)."""
    if agent.asset_id:
        child = db.get(ITAsset, agent.asset_id)
        if child is not None and child.tenant_id == agent.tenant_id:
            return child
    host = _find_host(db, agent.tenant_id, body.hostname or agent.hostname, body.ip_address)
    name = body.product or LIB[key]["name"]
    if host is not None:
        for c in db.query(ITAsset).filter(ITAsset.tenant_id == agent.tenant_id, ITAsset.parent_asset_id == host.id).all():
            if library_key_for(c.os_normalized or "") == key or library_key_for(c.name or "") == key:
                return c
        from grc.routers.assets_router import _create_child_from_software_entry
        from grc.modules.compliance_plugins.services.software_normaliser import normalise_software
        sk = normalise_software(f"{name} {body.version or ''}".strip(), body.version) or key
        # attributes present → the constructor skips its remote profiling probe (agent hosts are never reached remotely)
        child = _create_child_from_software_entry(db, host, {
            "software_key": sk, "name": name, "version": body.version, "source": "software-agent",
            "attributes": {"monitored_by": f"CAIVA {LIB[key]['name']} agent"}})
        import copy as _copy
        inv = _copy.deepcopy(host.detected_software_json or [])
        for entry in inv:
            if isinstance(entry, dict) and not entry.get("promoted_asset_id") and \
                    library_key_for(entry.get("software_key") or entry.get("name") or "") == key:
                entry["promoted_asset_id"] = child.id
                host.detected_software_json = inv
                break
        return child
    host_label = (body.hostname or agent.hostname or "host").strip()
    child = ITAsset(tenant_id=agent.tenant_id, name=f"{name} @ {host_label}", asset_type="application",
                    asset_role="application", host_name=body.hostname, ip_address=body.ip_address,
                    os_family=body.os_family, origin_source="agent", source_system="agent",
                    discovery_state="discovered", first_seen_at=now)
    db.add(child)
    db.flush()
    return child


@change_source("agent")
def _apply_report(db: Session, agent: ComplianceAgent, child: ITAsset, key: str, body: SoftwareReportIn, now: datetime) -> bool:
    """Land the report on the child. Returns True when the version changed (or is new)."""
    from grc.modules.compliance_plugins.services.software_normaliser import normalise_software
    e = LIB[key]
    product = (body.product or e["name"]).strip()[:120]
    version = (body.version or "").strip()[:60]
    ports = [p for p in (body.ports or []) if isinstance(p, int) and 0 < p < 65536][:50]
    paths = [str(p)[:500] for p in (body.config_paths or [])][:100]
    pp = dict(child.platform_properties or {})
    old_version = (pp.get("software_agent") or {}).get("version")
    for k, v in (body.properties or {}).items():
        if isinstance(k, str) and 0 < len(k) <= 64 and k not in _RESERVED_PP:
            pp[k] = v
    req = pp.get("agent_software_scan")
    if isinstance(req, dict) and req.get("status") != "done":
        # Track as asset -> Agent: the asset waited for an agent; this report is the answer
        pp["agent_software_scan"] = {**req, "status": "done", "completed_at": now.isoformat(), "reported_by_agent_id": agent.id,
                                     "result": {"product": product, "version": version, "ports": ports}}
    pp["software_agent"] = {"agent_id": agent.id, "key": key, "product": product, "version": version,
                            "edition": (body.edition or "")[:300], "ports": ports, "config_paths": paths,
                            "agent_version": body.agent_version, "reported_at": now.isoformat()}
    child.platform_properties = pp
    if e["category"] == "database":
        child.platform_kind = "database"
    if version:
        child.os_version = f"{product} {version}"
        sk = normalise_software(f"{product} {version}", version)
        if sk:
            child.os_normalized = sk
        child.detected_software_json = [{"name": product, "version": version, "software_key": sk or key,
                                         "source": "software-agent"}]
    attrs = dict(child.app_attributes_json or {})
    attrs.update({"monitored_by": f"CAIVA {e['name']} agent", "config_paths": paths, "listen_ports": ports,
                  "edition": (body.edition or "")[:300] or None})
    if ports:
        attrs["listen_port"] = ports[0]
    child.app_attributes_json = attrs
    child.last_seen_at = now
    child.last_seen_source = "agent"
    return bool(version) and version != old_version


def _ensure_sw_connection(db: Session, agent: ComplianceAgent, child: ITAsset, runner: str, now: datetime) -> None:
    """Collector connection for the child, typed with the software's runner, tagged
    with this agent: a CIS scan of the child creates PENDING runs the agent pulls."""
    from grc.models import IntegrationConnection
    host = (child.host_name or child.ip_address or "").strip()
    if not host:
        return
    c = (db.query(IntegrationConnection)
         .filter(IntegrationConnection.tenant_id == agent.tenant_id,
                 IntegrationConnection.assigned_collector_agent_id == agent.id).first())
    if c is None:
        db.add(IntegrationConnection(
            tenant_id=agent.tenant_id, integration_type=runner, category="collector",
            connection_name=f"Software agent · {LIB[agent.mode[3:]]['name']} (#{agent.id})"[:200],
            console_url=host, assigned_collector_agent_id=agent.id, is_active=True, status="connected",
            credentials_extra_json={"asset_id": child.id},   # serves this software asset only (connection_matcher)
            created_at=now, updated_at=now))
        return
    c.console_url, c.integration_type, c.is_active, c.status, c.updated_at = host, runner, True, "connected", now
    from grc.services.software_track import bind_login
    bind_login(c, child)


def _auto_software_vuln_scan(tenant_engine, tenant_id: int, asset_id: int) -> None:
    """Version → CVEs with the existing installed-software matcher (CPE + grype), the
    same tail the agent host sweep runs. Background; never raises into the report."""
    import threading

    def _worker():
        from sqlalchemy.orm import sessionmaker
        from grc.models import PentestScanJob
        from grc.modules.pentest import matcher_slots, service as _pt
        wdb = sessionmaker(bind=tenant_engine, expire_on_commit=False)()
        sj = None
        try:
            asset = wdb.get(ITAsset, asset_id)
            if asset is None:
                return
            target = asset.host_name or asset.ip_address or ""
            sj = PentestScanJob(tenant_id=tenant_id, asset_id=asset_id, target=target, lane="host",
                                find_mcp="agent", status="queued", stage=matcher_slots.WAITING, progress=0)
            wdb.add(sj)
            wdb.commit()
            asset = None
            if not _pt.wait_for_matcher(wdb, sj.id, "software-cve"):
                sj = None
                return
            sj.findings_count = _pt._software_cve_findings(wdb, tenant_id, asset_id, target)
            matcher_slots.slots.give()
            for fn in (_pt._enrich_cve_metadata, _pt._arm_cve_signals):
                try:
                    fn(wdb, asset_id, tenant_id)
                except Exception:  # noqa: BLE001
                    logger.warning("software-agent vuln enrich failed (non-fatal)", exc_info=True)
            sj.status, sj.progress, sj.finished_at = "done", 100, datetime.utcnow()
            wdb.commit()
        except Exception:  # noqa: BLE001
            logger.exception("software-agent vuln scan failed (non-fatal)")
            if sj is not None:
                try:
                    sj.status, sj.finished_at = "failed", datetime.utcnow()
                    wdb.commit()
                except Exception:  # noqa: BLE001
                    pass
        finally:
            matcher_slots.slots.give()
            wdb.close()

    threading.Thread(target=_worker, daemon=True, name=f"sw-agent-vuln-t{tenant_id}-a{asset_id}").start()


def land_host_agent_result(db: Session, agent: ComplianceAgent, child: ITAsset, result: Dict[str, Any]) -> bool:
    """The HOST's OS agent ran this software's collector for a tracked child (Track as asset -> Agent on an
    agent-managed host, POST /agents/software-results): land it exactly like a software agent's report.
    Returns True when the version changed (the caller re-runs the CVE pass)."""
    key = library_key_for(str(result.get("software_key") or "")) or library_key_for(child.os_normalized or "")         or library_key_for((child.name or "").split(" @ ")[0])
    if key is None or key not in LIB:
        raise HTTPException(422, "No CAIVA collector covers this software")
    allowed = set(SoftwareReportIn.model_fields)
    body = SoftwareReportIn(**{**{k: v for k, v in result.items() if k in allowed}, "software_key": key})
    if len(json.dumps(body.properties or {}, default=str)) > _MAX_PROPS_BYTES:
        raise HTTPException(413, "Report too large")
    return _apply_report(db, agent, child, key, body, datetime.utcnow())


def host_agent_request(child: ITAsset, req: Dict[str, Any]) -> Dict[str, Any]:
    """What the host's OS agent needs to collect a tracked child: the library card and, for app-level
    products, the AppSpec (so the OS agent runs the same collector as the software / App agent)."""
    key = library_key_for(str(req.get("software_key") or "")) or library_key_for(req.get("name") or "")         or library_key_for(child.os_normalized or "")
    e = LIB.get(key) if key else None
    if e is None or e["category"] == "os" or not e.get("built"):
        return {"library_key": None, "level": None, "spec": None}
    return {"library_key": key, "level": e["level"], "spec": e.get("spec") if e["level"] == "app" else None}


@router.post("/report")
def software_report(body: SoftwareReportIn, authorization: Optional[str] = Header(default=None),
                    db: Session = Depends(get_db)):
    """A software agent POSTs what it found. Authed by its api_token; a token may only
    report for its own software type."""
    agent = _agent_by_api_token(db, authorization)
    key = (body.software_key or "").strip().lower()
    if agent.mode != f"sw:{key}" or key not in LIB or not LIB[key].get("built"):
        raise HTTPException(403, "This agent token is not for that software")
    if len(json.dumps(body.properties or {}, default=str)) > _MAX_PROPS_BYTES:
        raise HTTPException(413, "Report too large")
    now = datetime.utcnow()
    first_report = agent.last_result_at is None
    child = _resolve_child(db, agent, key, body, now)
    changed = _apply_report(db, agent, child, key, body, now)
    agent.asset_id = child.id
    runner = LIB[key].get("runner") or ("windows_winrm" if (body.os_family or "").lower() == "windows" else "linux_ssh")
    _ensure_sw_connection(db, agent, child, runner, now)
    agent.last_result_at = agent.last_heartbeat_at = now
    agent.status = "active"
    agent.hostname = body.hostname or agent.hostname
    agent.os_family = body.os_family or agent.os_family
    agent.agent_version = body.agent_version or agent.agent_version
    agent.updated_at = now
    # One agent per software asset: a re-install supersedes the older agent row.
    from grc.models import IntegrationConnection
    for old in (db.query(ComplianceAgent)
                .filter(ComplianceAgent.tenant_id == agent.tenant_id, ComplianceAgent.asset_id == child.id,
                        ComplianceAgent.id != agent.id, ComplianceAgent.mode == agent.mode,
                        ComplianceAgent.status != "revoked").all()):
        old.status, old.revoked_at, old.updated_at = "revoked", now, now
        old.revoke_reason = f"superseded by re-install (agent #{agent.id})"
        old.api_token_hash = old.enrollment_token_hash = None
        (db.query(IntegrationConnection).filter(IntegrationConnection.assigned_collector_agent_id == old.id)
         .update({"is_active": False, "status": "revoked"}, synchronize_session=False))
    db.commit()
    # Every report re-checks (fire-once is guarded inside: any prior run = skip), so a first report that
    # could not scan yet (no benchmark key, a lock, an error) heals on the next hourly report.
    _auto_cis_first_scan(db.get_bind(), agent.tenant_id, child.id, agent.id)
    if first_report or changed:
        _auto_software_vuln_scan(db.get_bind(), agent.tenant_id, child.id)
    return {"ok": True, "asset_id": child.id}


if __name__ == "__main__":  # self-check — pure logic, no DB
    assert library_key_for("postgresql-18") == "postgresql"
    assert library_key_for("PostgreSQL 18 (x64)") == "postgresql"
    assert library_key_for("Microsoft SQL Server 2022 (64-bit)") == "mssql"
    assert library_key_for("apache-httpd-2.4") == "apache"
    assert library_key_for("nginx") == "nginx" and library_key_for("iis-10") == "iis"
    assert library_key_for("Notepad++") is None and library_key_for("") is None
    assert library_key_for("tomcat-9.0") == "tomcat"
    for name, want in [("Google Chrome", "chrome"), ("chrome", "chrome"), ("WhatsApp Desktop", "whatsapp"),
                       ("Microsoft Edge", "edge"), ("Microsoft Edge WebView2 Runtime", None), ("Mozilla Firefox (x64 en-US)", "firefox"),
                       ("Microsoft Teams", "teams"), ("Zoom Workplace", "zoom"), ("Microsoft 365 - en-us", "msoffice"),
                       ("Microsoft 365 Copilot", "copilot"), ("AnyDesk", "anydesk"), ("Cisco Secure Client - AnyConnect VPN", "anyconnect"),
                       ("Docker Desktop", "docker"), ("7-Zip 24.08 (x64)", "7zip"), ("Microsoft Visual Studio Code (User)", "vscode"),
                       ("Git", "git"), ("GitHub Desktop", None), ("Python 3.12.4 (64-bit)", "python"), ("Node.js", "nodejs"),
                       ("MariaDB 11.4 (x64)", "mariadb"), ("mysql-8.4", "mysql"), ("Microsoft .NET Runtime - 8.0.6 (x64)", "dotnet"),
                       ("Microsoft .NET Framework 4.8", None), ("mongodb-7", "mongodb"), ("OpenVPN 2.6.10-I001 amd64", "openvpn")]:
        got = library_key_for(name)
        assert got == want, (name, got, want)
    keys = [e["key"] for e in LIBRARY]
    assert len(keys) == len(set(keys)), "duplicate library keys"
    assert all(e["level"] in ("os", "full", "app", "planned") for e in LIBRARY)
    assert _bin_name("chrome", "linux-amd64") == "ava-swagent-app-linux-amd64"
    assert _bin_name("iis", "windows-amd64") == "ava-swagent-iis-windows-amd64.exe"
    assert all(e.get("runner") for e in LIBRARY if e["level"] == "full")
    print("software_agents_router self-check PASSED")
