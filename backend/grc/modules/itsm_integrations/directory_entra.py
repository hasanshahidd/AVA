"""Microsoft Entra ID -> the directory sync's people list, over Microsoft Graph.

Uses an existing Administration -> Connectors "Microsoft Entra ID" connection: its stored,
encrypted client-credentials and the Entra adapter's token cache, so every call goes
through connectors/guarded_http (SSRF guard + pinned connection). The app registration
needs the User.Read.All and GroupMember.Read.All application permissions.

Returns the same person dicts as directory_sync.fetch_people, so directory_sync.apply
(contacts, agents, safety limits) is shared by both sources:
  * users: mail/UPN, names, phones, company, department, accountEnabled, manager (expand)
  * agent group: transitiveMembers, so members of nested groups count
A disabled account is marked "disabled", so apply() counts it as no longer in the directory.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Set

from sqlalchemy.orm import Session

GRAPH = "https://graph.microsoft.com/v1.0"
MAX_PAGES = 200  # x 999 users per page
_GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
_USER_SELECT = ("id,mail,userPrincipalName,givenName,surname,displayName,businessPhones,mobilePhone,"
                "companyName,department,accountEnabled")
_PERMS_HINT = ("Microsoft Graph refused the read (HTTP {code}). In Entra admin center -> App registrations -> "
               "API permissions, add the User.Read.All and GroupMember.Read.All application permissions and "
               "grant admin consent.")


def is_group_id(value: Optional[str]) -> bool:
    return bool(value and _GUID.match(value.strip()))


def entra_connections(db: Session, tid: int) -> List[dict]:
    from grc.models import IntegrationConnection
    rows = db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tid, IntegrationConnection.integration_type == "entra",
        IntegrationConnection.is_active.is_(True)).order_by(IntegrationConnection.id).all()
    return [{"id": c.id, "name": c.connection_name} for c in rows]


def _adapter(db: Session, tid: int, connection_id: Optional[int]):
    from grc.models import IntegrationConnection
    from grc.modules.connectors.registry import build_adapter
    from grc.services.connector_credentials import decrypt_credentials

    conn = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id, IntegrationConnection.tenant_id == tid,
        IntegrationConnection.integration_type == "entra", IntegrationConnection.is_active.is_(True)).first()
    if conn is None:
        raise ValueError("Pick a Microsoft Entra ID connection (add one under Administration -> Connectors).")
    return build_adapter(provider="entra", console_url=conn.console_url or GRAPH,
                         credentials=decrypt_credentials(conn.encrypted_credentials) or {},
                         config=conn.provider_config or {}, oauth_tokens={})


def _paged(adapter, path: str, params: dict) -> List[dict]:
    from grc.modules.connectors.providers._adapter_kit import same_origin

    out: List[dict] = []
    url: Optional[str] = path
    for _ in range(MAX_PAGES):
        r = adapter._get(url, params=params)
        if r.status_code in (401, 403):
            raise ValueError(_PERMS_HINT.format(code=r.status_code))
        if r.status_code == 404:
            raise ValueError("Microsoft Graph could not find that object: check the agent group's object ID.")
        if r.status_code >= 400:
            raise ValueError(f"Microsoft Graph error (HTTP {r.status_code}).")
        body = r.json() or {}
        out.extend(v for v in body.get("value") or [] if isinstance(v, dict))
        url, params = body.get("@odata.nextLink"), None  # nextLink already carries the query
        if not url:
            return out
        if not same_origin(url, GRAPH):
            raise ValueError("Microsoft Graph returned a next page on another host; stopped.")
    raise ValueError(f"More than {MAX_PAGES} pages of users; narrow the directory.")


def _group_members(adapter, group_id: str) -> Set[str]:
    rows = _paged(adapter, f"/groups/{group_id}/transitiveMembers", {"$select": "id", "$top": "999"})
    return {r["id"] for r in rows if r.get("id") and (r.get("@odata.type") or "").endswith(".user")}


def fetch_people(db: Session, tid: int, connection_id: Optional[int], agent_group: Optional[str]) -> List[dict]:
    if agent_group and not is_group_id(agent_group):
        raise ValueError("For Microsoft Entra ID the agent group is the group's Object ID (a GUID).")
    adapter = _adapter(db, tid, connection_id)
    try:
        users = _paged(adapter, "/users", {"$select": _USER_SELECT, "$top": "999",
                                           "$expand": "manager($select=mail,userPrincipalName)"})
        members = _group_members(adapter, agent_group.strip()) if agent_group else set()
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 — token / network: readable, never the secret
        raise ValueError(f"Could not read Microsoft Entra ID ({type(exc).__name__}): {str(exc)[:200]}")
    people: List[dict] = []
    for u in users:
        mail = (u.get("mail") or "").strip()
        mgr: Dict = u.get("manager") or {}
        phones = u.get("businessPhones") or []
        people.append({
            "disabled": u.get("accountEnabled") is False,  # apply() treats it as gone
            "dn": f"entra:{u.get('id')}", "email": (mail or u.get("userPrincipalName") or "").lower(),
            "upn_only": not mail,
            "first_name": u.get("givenName"), "last_name": u.get("surname"),
            "display_name": u.get("displayName"),
            "phone": phones[0] if phones else None, "mobile": u.get("mobilePhone"),
            "company": u.get("companyName"), "department": u.get("department"),
            "manager_email": (mgr.get("mail") or mgr.get("userPrincipalName") or "").lower() or None,
            "groups": [agent_group] if u.get("id") in members else [],
        })
    return people
