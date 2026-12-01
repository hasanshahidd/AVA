"""Edit a saved database login (Asset Discovery -> Connections -> Saved logins, and a software asset's login card).

A database login lives in two stores that must stay one login:
  * the saved login     - CredentialProfile (kind postgres|mysql|mssql|oracle; extra_json "<kind>_host/_port/_database";
                          the password encrypted in secret_encrypted)
  * the CIS-scan login  - the IntegrationConnection of each software asset set up with it (that asset's
                          credential_profile_id = the profile), bound to the asset by credentials_extra_json["asset_id"]
An edit is tested live first (compliance_plugins preflight, the same check the setup ran); nothing is saved unless the
test passes. The password is write-only: blank keeps the stored one; it is never returned.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

DB_KINDS = {"postgres": ("postgres_sql", 5432), "mysql": ("mysql_sql", 3306), "mssql": ("mssql_sql", 1433), "oracle": ("oracle_sql", 1521)}


def merged_login(kind: str, extra: Optional[dict], username: str, port: Optional[int], change: Dict[str, Any],
                 stored_password: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(the values after the edit, the preflight creds). Pure. `change` holds only what the user changed
    (host / port / username / password / database); blank password = keep the stored one."""
    ex = dict(extra or {}) if isinstance(extra, dict) else {}
    itype, default_port = DB_KINDS[kind]
    host = (change.get("host") or ex.get(f"{kind}_host") or "").strip()
    new_port = int(change.get("port") or ex.get(f"{kind}_port") or port or default_port)
    user = (change.get("username") or username or "").strip()
    pw = change.get("password") or stored_password or ""
    dbname = (change.get("database") if change.get("database") is not None else ex.get(f"{kind}_database")) or None
    values = {"host": host, "port": new_port, "username": user, "password": pw, "database": dbname, "integration_type": itype}
    creds = {f"{kind}_host": host, f"{kind}_port": new_port, f"{kind}_username": user, f"{kind}_password": pw,
             f"{kind}_database": dbname}
    if kind == "oracle":
        creds["oracle_service_name"] = dbname
    return values, creds


def apply_to_profile(profile, kind: str, v: Dict[str, Any], encrypt) -> None:
    ex = dict(profile.extra_json or {}) if isinstance(profile.extra_json, dict) else {}
    ex.update({f"{kind}_host": v["host"], f"{kind}_port": v["port"], f"{kind}_database": v["database"]})
    profile.extra_json, profile.username, profile.port = ex, v["username"], v["port"]
    profile.secret_encrypted = encrypt(v["password"])


def apply_to_connection(conn, kind: str, v: Dict[str, Any], encrypt) -> None:
    """Same login on a software asset's CIS-scan connection; its asset binding (credentials_extra_json.asset_id)
    and anything else it carries are kept."""
    ex = dict(conn.credentials_extra_json or {}) if isinstance(conn.credentials_extra_json, dict) else {}
    ex.update({f"{kind}_host": v["host"], f"{kind}_port": v["port"], f"{kind}_username": v["username"],
               f"{kind}_password": encrypt(v["password"]), f"{kind}_database": v["database"]})
    if kind == "oracle":
        ex["oracle_service_name"] = v["database"]
    conn.credentials_extra_json = ex
    conn.console_port, conn.username, conn.password = v["port"], v["username"], encrypt(v["password"])
    conn.status = "connected"


# ---- every other saved login (WinRM, SSH, Cisco, SNMP, LDAP, cloud ...): same rules as a database login ----
# The test runs against a host: the one typed in the form, else a host that already uses this login.
LIVE_TEST_KINDS = ("winrm", "ssh", "cisco", "snmp")


def merged_host_login(username: Optional[str], port: Optional[int], domain: Optional[str], change: Dict[str, Any],
                      stored_secret: str) -> Dict[str, Any]:
    """The values after the edit. Pure. Blank / omitted = keep (the secret is write-only)."""
    return {"username": (change.get("username") or username or "").strip(),
            "password": change.get("password") or stored_secret or "",
            "port": int(change["port"]) if change.get("port") else port,
            "domain": (change["domain"].strip() or None) if change.get("domain") is not None else domain}


def host_test_creds(kind: str, v: Dict[str, Any], ip: str, secret_kind: str = "password",
                    winrm_transport: Optional[str] = None) -> Tuple[Optional[str], Dict[str, Any]]:
    """(preflight integration type, creds) built the way discovery logs in with a saved login (deep_collect)."""
    from .deep_collect import winrm_endpoint_for, winrm_port_for
    if kind == "winrm":
        user = f"{v['domain']}\\{v['username']}" if v.get("domain") else v["username"]
        return "windows_winrm", {"winrm_endpoint": winrm_endpoint_for(ip, winrm_port_for(ip, v.get("port"))),
                                 "winrm_username": user, "winrm_password": v["password"],
                                 "winrm_transport": winrm_transport or "ntlm", "winrm_server_cert_validation": "ignore"}
    if kind in ("ssh", "cisco"):
        key = secret_kind == "ssh_key"
        return "linux_ssh", {"ssh_host": ip, "ssh_username": v["username"], "ssh_port": v.get("port") or 22,
                             "ssh_password": None if key else v["password"], "ssh_private_key": v["password"] if key else None,
                             "ssh_accept_unknown_hosts": "1"}
    return None, {}


def apply_host_profile(profile, v: Dict[str, Any], encrypt) -> None:
    profile.username, profile.port, profile.domain = v["username"], v["port"], v["domain"]
    profile.secret_encrypted = encrypt(v["password"])


def apply_host_connection(conn, kind: str, v: Dict[str, Any], profile_secret: str) -> None:
    """A host's CIS-scan connection made from this login (deep_collect._ensure_integration_connection): user, port and
    secret follow the login; its host, asset binding (credentials_extra_json) and the rest are kept."""
    from .deep_collect import winrm_port_for
    windows = (conn.integration_type or "").startswith("windows_")
    conn.username = f"{v['domain']}\\{v['username']}" if windows and v.get("domain") else v["username"]
    conn.password = profile_secret                    # same grc.crypto scheme as the profile, as discovery stores it
    if conn.integration_type == "windows_winrm":
        conn.console_port = winrm_port_for(conn.console_url, v.get("port"))
    elif conn.integration_type == "linux_ssh":
        conn.console_port = v.get("port") or 22
    conn.status = "connected"
