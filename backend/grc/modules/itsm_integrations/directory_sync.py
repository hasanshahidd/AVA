"""AD/LDAP or Microsoft Entra ID -> Help Desk contacts (and, only when configured, agents).

Rules agreed with the Help Desk module (it owns grc_hd_contact / grc_hd_agent):
- Contacts: upsert on (tenant, lower(email_id)); fill BLANK first/last name, phone,
  mobile, company only; never overwrite an admin's value; never delete.
- Agents: only for members of the admin-mapped agent group (blank = no agents). Leaving
  the group sets is_active=False, and only on agent rows this sync activated. No
  GRCUser, role or grant is ever created: a group member without an account is reported
  as "needs account".
- Connection (source "ldap"): Administration's LDAP settings. The bind password is typed per
  run, or saved ENCRYPTED with the connector secret encryption (connector_credentials) so
  the sync can run on a schedule; it is never returned by any API. ldaps:// or StartTLS
  unless the admin explicitly allows plain ldap://.
- Connection (source "entra"): an Administration -> Connectors Microsoft Entra ID
  connection over Microsoft Graph (directory_entra); its stored credentials let the
  sync run on a schedule (off / hourly / daily) from the celery beat.
- CAIVA accounts follow the rules every directory sync shares (connectors.directory_accounts):
  a directory account (external_provider ldap / entra_id, imported by Administration or created
  on first sign-in) whose person is gone from the synced scope, or disabled there (is_disabled:
  AD userAccountControl, OpenLDAP / 389-DS / FreeIPA locks and expiry; Entra accountEnabled=false),
  is set inactive, one audit row each; re-enabled in the directory, an account this sync switched
  off is switched back on; email and display name follow the directory. Local accounts and
  Administrators are never touched. The SCHEDULED AD / LDAP run also creates accounts for new,
  enabled people exactly as Administration's AD / LDAP import does (sso_router.ldap_account_person
  + directory_accounts.reconcile); manual and Entra runs never create accounts.
- Department and manager are recorded per person (grc_itsm_directory_people).
- Paged search (AD truncates at 1000 otherwise). One audit row per run with counts only.
- Dry run computes the same counts and rolls everything back.
- Safety: an empty read changes nothing; a run that would flag/deactivate more than
  20% of tracked people needs an explicit force=True (a scheduled run never forces); a run
  that would disable more than 20% of directory accounts disables none of them (the rest
  applies) unless forced;
  a blank agent group never touches agents (switching synced agents off is not a side
  effect of clearing it).

Agent group membership includes nested groups: AD's LDAP_MATCHING_RULE_IN_CHAIN, and
Graph transitiveMembers for Entra. A directory without the AD rule falls back to the
direct memberOf.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import GRCUser
from grc.models._60_helpdesk_native_models import HDAgent, HDContact

from .models import ItsmDirectoryPerson, ItsmDirectorySync

# OpenLDAP (ppolicy, shadowAccount) and 389-DS / FreeIPA have no userAccountControl: is_disabled reads these.
LOCK_ATTRS = ["pwdAccountLockedTime", "nsAccountLock", "shadowExpire"]
ATTRS = ["mail", "userPrincipalName", "sAMAccountName", "uid", "givenName", "sn", "displayName", "cn",
         "telephoneNumber", "mobile", "company", "memberOf", "department", "manager", "userAccountControl",
         *LOCK_ATTRS]
ACCOUNTDISABLE = 0x2  # AD userAccountControl bit
_EPOCH = datetime(1970, 1, 1)
ACCOUNT_PROVIDER = {"ldap": "ldap", "entra": "entra_id"}  # GRCUser.external_provider per source
PAGE_SIZE = 500
MAX_CHANGE_SHARE = 0.20   # above this share of tracked people, a run needs force=True
IN_CHAIN = "1.2.840.113556.1.4.1941"  # AD: membership through nested groups
SOURCES = ("ldap", "entra")
# Same choices as the connector auto-sync timers (connectors.auto_sync); hourly / daily keep their old names.
SCHEDULES = {"off": None, "5m": timedelta(minutes=5), "15m": timedelta(minutes=15), "30m": timedelta(minutes=30),
             "hourly": timedelta(hours=1), "4h": timedelta(hours=4), "12h": timedelta(hours=12),
             "daily": timedelta(days=1)}
_SLACK = timedelta(minutes=1)  # the beat ticks every minute: don't let "hourly" drift to 61 min

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.utcnow()


# ── settings ────────────────────────────────────────────────────────────────

def get_settings(db: Session, tid: int) -> ItsmDirectorySync:
    s = db.query(ItsmDirectorySync).filter(ItsmDirectorySync.tenant_id == tid).first()
    if not s:
        s = ItsmDirectorySync(tenant_id=tid, allow_insecure=False)
        db.add(s)
        db.commit()
    return s


def _ldap_config(db: Session):
    """Administration's LDAP connection, or None. An older tenant DB without the LDAP
    columns counts as "not configured" instead of failing the page."""
    from grc.models import IdentityProviderConfig
    try:
        with db.begin_nested():
            return db.query(IdentityProviderConfig).filter(IdentityProviderConfig.provider == "ldap").first()
    except Exception:  # noqa: BLE001
        return None


def _next_run(s: ItsmDirectorySync) -> Optional[str]:
    every = SCHEDULES.get(s.schedule or "off")
    if not every:
        return None
    return (s.last_run_at + every).isoformat() if s.last_run_at else _now().isoformat()


def _schedulable(s: ItsmDirectorySync) -> bool:
    return (s.source or "ldap") == "entra" or bool(s.bind_secret_enc)


def settings_view(db: Session, tid: int) -> dict:
    from grc.services.connector_credentials import has_master_key

    from .directory_entra import entra_connections
    s = get_settings(db, tid)
    ldap = _ldap_config(db)
    return {"agent_group_dn": s.agent_group_dn, "allow_insecure": bool(s.allow_insecure),
            "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None, "last_result": s.last_result,
            "source": s.source or "ldap", "entra_connection_id": s.entra_connection_id,
            "schedule": s.schedule or "off", "last_status": s.last_status, "last_error": s.last_error,
            "last_trigger": s.last_trigger, "entra_connections": entra_connections(db, tid),
            "bind_password_saved": bool(s.bind_secret_enc), "encryption_key_set": has_master_key(),
            "next_run_at": _next_run(s),
            "ldap_server": getattr(ldap, "ldap_server", None), "ldap_base_dn": getattr(ldap, "ldap_base_dn", None),
            "ldap_configured": bool(ldap and ldap.ldap_server and ldap.ldap_base_dn and ldap.ldap_bind_dn)}


_SETTING_KEYS = ("agent_group_dn", "allow_insecure", "source", "entra_connection_id", "schedule")


def save_settings(db: Session, tid: int, data: Dict[str, Any], user: Optional[str]) -> dict:
    from .directory_entra import entra_connections, is_group_id
    s = get_settings(db, tid)
    before = {**{k: getattr(s, k) for k in _SETTING_KEYS}, "stored_bind_credential": bool(s.bind_secret_enc)}
    if data.get("bind_password"):
        s.bind_secret_enc = _encrypt_password(data["bind_password"])
    elif data.get("forget_bind_password"):
        s.bind_secret_enc = None
    if "agent_group_dn" in data:
        s.agent_group_dn = (data["agent_group_dn"] or "").strip() or None
    if "allow_insecure" in data:
        s.allow_insecure = bool(data["allow_insecure"])
    if data.get("source") is not None:
        if data["source"] not in SOURCES:
            raise ValueError("The source is ldap or entra.")
        s.source = data["source"]
    if "entra_connection_id" in data:
        cid = data["entra_connection_id"]
        if cid is not None and cid not in {c["id"] for c in entra_connections(db, tid)}:
            raise ValueError("That Microsoft Entra ID connection does not exist.")
        s.entra_connection_id = cid
    if data.get("schedule") is not None:
        if data["schedule"] not in SCHEDULES:
            raise ValueError("The schedule is off, 5m, 15m, 30m, hourly, 4h, 12h or daily.")
        s.schedule = data["schedule"]
    entra = (s.source or "ldap") == "entra"
    if (s.schedule or "off") != "off" and not _schedulable(s):
        raise ValueError("To run Active Directory / LDAP on a schedule, save the bind password first.")
    if entra and s.agent_group_dn and not is_group_id(s.agent_group_dn):
        raise ValueError("For Microsoft Entra ID the agent group is the group's Object ID (a GUID).")
    s.updated_by = user
    db.commit()
    after = {**{k: getattr(s, k) for k in _SETTING_KEYS}, "stored_bind_credential": bool(s.bind_secret_enc)}
    if after != before:
        from grc.modules.helpdesk_native.audit import hd_audit
        hd_audit(db, tenant_id=tid, actor_email=user, action="directory.settings", entity="directory",
                 entity_id=s.id, before=before, after=after)
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return settings_view(db, tid)


def _encrypt_password(password: str) -> str:
    from grc.services.connector_credentials import ConnectorCredentialError, encrypt_credentials
    if len(password) > 1024:
        raise ValueError("The bind password is too long.")
    try:
        return encrypt_credentials({"bind_password": password})
    except ConnectorCredentialError:
        raise ValueError("The password was not saved: the server's encryption key is not set up correctly. "
                         "Ask your administrator to check CONNECTOR_MASTER_KEY.")


def _stored_password(s: ItsmDirectorySync) -> str:
    from grc.services.connector_credentials import decrypt_credentials
    if not s.bind_secret_enc:
        return ""
    data = decrypt_credentials(s.bind_secret_enc)
    if not isinstance(data, dict) or not data.get("bind_password"):
        raise ValueError("The saved bind password can no longer be read (the server's encryption key changed). "
                         "Replace it and run again.")
    return str(data["bind_password"])


def people_view(db: Session, tid: int, limit: int = 100) -> List[dict]:
    """Most recently seen directory people, with department and manager."""
    rows = (db.query(ItsmDirectoryPerson).filter(ItsmDirectoryPerson.tenant_id == tid)
            .order_by(ItsmDirectoryPerson.last_seen.desc(), ItsmDirectoryPerson.id.desc()).limit(limit).all())
    return [{"email": p.email, "department": p.department, "manager_email": p.manager_email,
             "in_directory": bool(p.in_directory), "agent_managed": bool(p.agent_managed),
             "last_seen": p.last_seen.isoformat() if p.last_seen else None} for p in rows]


# ── LDAP read ───────────────────────────────────────────────────────────────

def _first(attrs: dict, k: str) -> Optional[str]:
    v = attrs.get(k)
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    return str(v).strip() if v else None


def is_disabled(attrs: dict, now: Optional[datetime] = None) -> bool:
    """The entry cannot sign in: AD userAccountControl ACCOUNTDISABLE; an OpenLDAP ppolicy lock
    (pwdAccountLockedTime present, any value; 000001010000Z = locked for good); 389-DS / FreeIPA
    nsAccountLock TRUE; or a shadowExpire day (days since 1970-01-01) already reached."""
    uac = _first(attrs, "userAccountControl")
    if uac and uac.isdigit() and int(uac) & ACCOUNTDISABLE:
        return True
    if _first(attrs, "pwdAccountLockedTime"):
        return True
    if (_first(attrs, "nsAccountLock") or "").lower() == "true":
        return True
    expire = _first(attrs, "shadowExpire")
    if expire and expire.lstrip("-").isdigit():
        return 0 < int(expire) <= ((now or _now()) - _EPOCH).days   # -1 / 0: never expires
    return False


def norm_dn(dn: Optional[str]) -> str:
    """Comparable DN: lower-case, no spaces around separators ("CN=A, OU=B" == "cn=a,ou=b")."""
    if not dn:
        return ""
    try:
        from ldap3.utils.dn import parse_dn
        return ",".join(f"{a.strip().lower()}={v.strip().lower()}" for a, v, _sep in parse_dn(str(dn)))
    except Exception:  # noqa: BLE001
        return re.sub(r"\s*([,=])\s*", r"\1", str(dn).strip().lower())


def _nested_members(conn, base_dn: str, user_filter: str, group_dn: str) -> Optional[set]:
    """Normalised DNs of everyone in `group_dn` directly or through nested groups, or None
    when the directory does not support AD's in-chain rule."""
    from ldap3 import SUBTREE
    from ldap3.utils.conv import escape_filter_chars

    uf = user_filter if user_filter.startswith("(") else f"({user_filter})"
    flt = f"(&{uf}(memberOf:{IN_CHAIN}:={escape_filter_chars(group_dn)}))"
    try:
        return {norm_dn(e.get("dn")) for e in conn.extend.standard.paged_search(
            search_base=base_dn, search_filter=flt, search_scope=SUBTREE, attributes=[],
            paged_size=PAGE_SIZE, generator=True) if e.get("type") == "searchResEntry"}
    except Exception:  # noqa: BLE001 — not AD: direct memberOf only
        logger.info("directory sync: nested group lookup unsupported, using direct memberOf", exc_info=True)
        return None


def fetch_people(server_url: str, base_dn: str, bind_dn: str, password: str, user_filter: str,
                 allow_insecure: bool, agent_group_dn: Optional[str] = None,
                 allowed_domains: Optional[List[str]] = None) -> List[dict]:
    """Bind (TLS unless explicitly allowed) and page through the directory. Each person also
    carries "account": the entry as Administration's AD / LDAP import reads it."""
    from ldap3 import NONE, SUBTREE, Connection, Server, Tls
    import ssl

    from grc.routers.sso_router import ldap_account_person

    url = (server_url or "").strip()
    secure = url.lower().startswith("ldaps://")
    # The server's TLS settings drive both ldaps:// and StartTLS; certificates are verified
    # against the system trust store (a bank's internal CA must be trusted there).
    server = Server(url, use_ssl=secure, get_info=NONE, connect_timeout=10, tls=Tls(validate=ssl.CERT_REQUIRED))
    conn = Connection(server, user=bind_dn, password=password, auto_bind=False, receive_timeout=30)
    conn.open()
    if not secure and not allow_insecure and not conn.start_tls():
        raise ValueError("StartTLS failed. Use ldaps://, make the directory's certificate trusted, "
                         "or allow an insecure connection.")
    if not conn.bind():
        raise ValueError("LDAP bind failed: check the bind DN and password.")
    people: List[dict] = []
    try:
        for e in conn.extend.standard.paged_search(search_base=base_dn, search_filter=user_filter,
                                                   search_scope=SUBTREE, attributes=ATTRS,
                                                   paged_size=PAGE_SIZE, generator=True):
            if e.get("type") != "searchResEntry":
                continue
            a = e.get("attributes", {}) or {}
            groups = a.get("memberOf") or []
            mail = _first(a, "mail")
            people.append({
                "disabled": is_disabled(a), "account": ldap_account_person(e.get("dn"), a, allowed_domains or []),
                "dn": e.get("dn"), "email": (mail or _first(a, "userPrincipalName") or "").lower(),
                "upn_only": not mail,
                "first_name": _first(a, "givenName"), "last_name": _first(a, "sn"),
                "display_name": _first(a, "displayName") or _first(a, "cn"),
                "phone": _first(a, "telephoneNumber"), "mobile": _first(a, "mobile"), "company": _first(a, "company"),
                "department": _first(a, "department"), "manager_dn": _first(a, "manager"),
                "groups": [str(g) for g in (groups if isinstance(groups, (list, tuple)) else [groups])],
            })
        nested = _nested_members(conn, base_dn, user_filter, agent_group_dn) if agent_group_dn else None
        if nested:
            for p in people:
                if norm_dn(p["dn"]) in nested:
                    p["groups"].append(agent_group_dn)
        by_dn = {norm_dn(p["dn"]): p["email"] for p in people}
        for p in people:  # manager is a DN: name it by the manager's email when they were read too
            p["manager_email"] = by_dn.get(norm_dn(p.pop("manager_dn"))) or None
    finally:
        try:
            conn.unbind()
        except Exception:  # noqa: BLE001
            pass
    return people


# ── apply ───────────────────────────────────────────────────────────────────

def _fill(obj, field: str, value: Optional[str]) -> bool:
    if value and not getattr(obj, field):
        setattr(obj, field, value[:255])
        return True
    return False


def _maps(db: Session, tid: int):
    """Everything the loop needs, in four queries (no per-person queries)."""
    contacts: Dict[str, HDContact] = {}
    for c in (db.query(HDContact).filter(HDContact.tenant_id == tid, HDContact.email_id.isnot(None))
              .order_by(HDContact.id)):
        contacts.setdefault(c.email_id.strip().lower(), c)
    persons = {p.email: p for p in db.query(ItsmDirectoryPerson).filter(ItsmDirectoryPerson.tenant_id == tid)}
    agents = {a.user.strip().lower(): a for a in db.query(HDAgent).filter(HDAgent.tenant_id == tid)}
    users = {e.strip().lower() for (e,) in db.query(GRCUser.email).filter(GRCUser.is_active.is_(True)) if e}
    return contacts, persons, agents, users


def _is_admin(db: Session, user: GRCUser) -> bool:
    from grc.modules.helpdesk_native.views import _is_admin as is_admin
    return is_admin(db, user)


def _account_people(people: List[dict], source: str) -> List[dict]:
    """The read as directory_accounts.reconcile wants it: Entra keys are the Graph id (stored
    as external_id by the Entra import and sign-in), AD keys the entry's DN."""
    out = []
    for p in people:
        if p.get("account"):
            out.append(p["account"])
            continue
        ext = p.get("dn") or ""
        if source == "entra" and ext.startswith("entra:"):
            ext = ext[len("entra:"):]
        out.append({"external_id": ext, "email": p.get("email"), "display_name": p.get("display_name"),
                    "active": not p.get("disabled")})
    return out


def apply(db: Session, tid: int, people: Iterable[dict], agent_group_dn: Optional[str],
          dry_run: bool = False, force: bool = False, source: str = "ldap", actor: Optional[str] = None,
          create_accounts: bool = False) -> dict:
    """create_accounts: also create CAIVA accounts for new, enabled people (the scheduled AD / LDAP run)."""
    people = list(people)
    counts = {"seen": len(people), "skipped_no_email": 0, "skipped_upn_only": 0, "contacts_created": 0,
              "accounts_created": 0,
              "contacts_updated": 0, "agents_activated": 0, "agents_deactivated": 0, "needs_account": 0,
              "left_directory": 0, "group_members": 0, "disabled_in_directory": 0, "accounts_disabled": 0,
              "admins_kept": 0, "accounts_reactivated": 0, "accounts_updated": 0, "accounts_held": 0}
    warnings: List[str] = []
    needs: List[str] = []
    group = norm_dn(agent_group_dn) or None
    now = _now()

    if not people:
        db.rollback()
        return {**counts, "needs_account_emails": [], "dry_run": dry_run, "agents_enabled": bool(group),
                "blocked": True, "warnings": ["The directory returned nobody, so nothing was changed. "
                                              "Check the base DN, the user filter and the bind account's rights."]}

    contacts, persons, agents, users = _maps(db, tid)
    tracked_before = sum(1 for p in persons.values() if p.in_directory)
    seen = set()

    for p in people:
        email = (p.get("email") or "").strip().lower()
        if p.get("disabled"):             # disabled in the directory counts as gone (below)
            counts["disabled_in_directory"] += 1
            continue
        if "@" not in email:
            counts["skipped_no_email"] += 1
            continue
        if email in seen:
            continue
        seen.add(email)
        first, last = p.get("first_name"), p.get("last_name")
        if not first and not last and p.get("display_name"):
            first, _, last = p["display_name"].partition(" ")

        contact = contacts.get(email)
        if p.get("upn_only") and contact is None:
            counts["skipped_upn_only"] += 1      # a login name, maybe not a mailbox: no new contact
        elif contact is None:
            contact = HDContact(tenant_id=tid, email_id=email, first_name=first, last_name=last or None,
                                phone=p.get("phone"), mobile_no=p.get("mobile"), company_name=p.get("company"))
            db.add(contact)
            contacts[email] = contact
            counts["contacts_created"] += 1
        elif any([_fill(contact, "first_name", first), _fill(contact, "last_name", last),
                  _fill(contact, "phone", p.get("phone")), _fill(contact, "mobile_no", p.get("mobile")),
                  _fill(contact, "company_name", p.get("company"))]):
            counts["contacts_updated"] += 1

        person = persons.get(email)
        if person is None:
            person = ItsmDirectoryPerson(tenant_id=tid, email=email)
            db.add(person)
            persons[email] = person
        person.dn, person.in_directory, person.last_seen = p.get("dn"), True, now
        person.department = (p.get("department") or "")[:255] or None
        person.manager_email = (p.get("manager_email") or "")[:255] or None
        if contact is not None:
            db.flush()
            person.contact_id = contact.id

        if not group:
            continue                              # contacts only: agents are never touched
        agent = agents.get(email)
        if group in {norm_dn(g) for g in (p.get("groups") or [])}:
            counts["group_members"] += 1
            if email not in users:
                counts["needs_account"] += 1
                needs.append(email)
            elif agent is None:
                name = p.get("display_name") or " ".join(x for x in (first, last) if x) or email
                agent = HDAgent(tenant_id=tid, user=email, agent_name=name[:255], is_active=True)
                db.add(agent)
                agents[email] = agent
                person.agent_managed = True
                counts["agents_activated"] += 1
            elif not agent.is_active and person.agent_managed:
                agent.is_active = True
                counts["agents_activated"] += 1
        elif agent is not None and agent.is_active and person.agent_managed:
            agent.is_active = False
            counts["agents_deactivated"] += 1

    for email, person in persons.items():
        if not person.in_directory or email in seen:
            continue
        person.in_directory = False
        counts["left_directory"] += 1
        agent = agents.get(email)
        if group and person.agent_managed and agent is not None and agent.is_active:
            agent.is_active = False
            counts["agents_deactivated"] += 1

    from grc.modules.connectors import directory_accounts
    outcome = directory_accounts.reconcile(
        db, ACCOUNT_PROVIDER.get(source, source), _account_people(people, source),
        norm=norm_dn if source == "ldap" else directory_accounts.plain_id, create=create_accounts, link=False,
        force=force)
    to_disable = outcome.deactivated
    counts["accounts_created"] = outcome.counts["created"]
    counts["accounts_disabled"], counts["admins_kept"] = len(to_disable), outcome.counts["admins_kept"]
    counts["accounts_reactivated"], counts["accounts_held"] = len(outcome.reactivated), outcome.counts["deactivations_held"]
    counts["accounts_updated"] = outcome.counts["updated"]
    warnings.extend(outcome.warnings)
    for u, _reason in to_disable:
        agent = agents.get((u.email or "").strip().lower())
        if agent is not None and agent.is_active:
            agent.is_active = False
            counts["agents_deactivated"] += 1

    if group and counts["group_members"] == 0:
        warnings.append("Nobody in the directory is a member of the agent group. Check the group DN.")
    risky = counts["left_directory"] + counts["agents_deactivated"]
    too_many_people = bool(tracked_before) and risky > max(2, MAX_CHANGE_SHARE * tracked_before)
    blocked = too_many_people and not force
    if blocked:
        warnings.append(f"This run would mark {counts['left_directory']} people as gone, switch off "
                        f"{counts['agents_deactivated']} agents and disable {counts['accounts_disabled']} CAIVA "
                        f"accounts (over {int(MAX_CHANGE_SHARE * 100)}% of the {tracked_before} tracked people). "
                        "Nothing was changed; confirm to run it anyway.")

    result = {**counts, "needs_account_emails": needs[:50], "dry_run": dry_run, "agents_enabled": bool(group),
              "blocked": blocked, "warnings": warnings}
    if dry_run or blocked:
        db.rollback()
        return result
    from grc.modules.helpdesk_native.audit import hd_audit
    for u, reason in to_disable:          # one row per account, in the same transaction
        hd_audit(db, tenant_id=tid, actor_email=actor or "directory-sync", action="directory.account_disabled",
                 entity="user", entity_id=u.id, before={"is_active": True},
                 after={"is_active": False, "reason": reason, "source": source})
    for u in outcome.reactivated:
        hd_audit(db, tenant_id=tid, actor_email=actor or "directory-sync", action="directory.account_enabled",
                 entity="user", entity_id=u.id, before={"is_active": False},
                 after={"is_active": True, "reason": "enabled_in_directory", "source": source})
    db.commit()
    return result


# ── run (manual or scheduled) ───────────────────────────────────────────────

def _read(db: Session, tid: int, s: ItsmDirectorySync, password: str) -> List[dict]:
    if (s.source or "ldap") == "entra":
        from .directory_entra import fetch_people as fetch_entra
        return fetch_entra(db, tid, s.entra_connection_id, s.agent_group_dn)
    password = password or _stored_password(s)
    if not password:
        raise ValueError("Type the bind password, or save it for scheduled runs.")
    ldap = _ldap_config(db)
    if not ldap or not (ldap.ldap_server and ldap.ldap_base_dn and ldap.ldap_bind_dn):
        raise ValueError("Set up the LDAP connection in Administration first (server, base DN, bind DN).")
    flt = ldap.ldap_user_filter or "(&(objectClass=user)(objectCategory=person))"
    try:
        return fetch_people(ldap.ldap_server, ldap.ldap_base_dn, ldap.ldap_bind_dn, password, flt,
                            bool(s.allow_insecure), s.agent_group_dn,
                            list(getattr(ldap, "allowed_email_domains", None) or []))
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Could not read the directory: {exc}")


def _record(db: Session, tid: int, status: str, trigger: str, error: Optional[str] = None,
            result: Optional[dict] = None) -> None:
    """Last-run status shown on Integrations -> Directory sync (every real run, any outcome)."""
    s = get_settings(db, tid)
    s.last_run_at, s.last_status, s.last_trigger, s.last_error = _now(), status, trigger, (error or None)
    if result is not None:
        s.last_result = {k: v for k, v in result.items() if k != "needs_account_emails"}
    db.commit()


def run(db: Session, tid: int, password: str, dry_run: bool, actor: Optional[str], force: bool = False,
        trigger: str = "manual") -> dict:
    s = get_settings(db, tid)
    source = s.source or "ldap"
    try:
        people = _read(db, tid, s, password)
    except ValueError as exc:
        if not dry_run:
            db.rollback()
            _record(db, tid, "failed", trigger, str(exc)[:500])
        raise
    # The scheduled AD / LDAP run creates new people like the Administration import (an Administrator set the timer).
    result = apply(db, tid, people, s.agent_group_dn, dry_run=dry_run, force=force, source=source, actor=actor,
                   create_accounts=trigger == "schedule" and source == "ldap")
    if dry_run:
        return result
    if result["blocked"]:
        _record(db, tid, "blocked", trigger, " ".join(result["warnings"])[:500])
        return result
    _record(db, tid, "ok", trigger, result=result)
    try:
        from grc.modules.helpdesk_native.audit import hd_audit
        hd_audit(db, tenant_id=tid, actor_email=actor, action="directory.sync", entity="directory",
                 entity_id=None, after={**get_settings(db, tid).last_result, "trigger": trigger, "source": source})
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
    except Exception:  # noqa: BLE001
        logger.warning("directory sync: audit row failed for tenant %s", tid, exc_info=True)
    return result


def run_if_due(db: Session, tid: int) -> Optional[dict]:
    """The beat's entry point: run a scheduled sync (Entra, or LDAP with a saved bind password)
    once its interval has passed. Never forces: a run that would switch off too many people
    stops and says so."""
    s = get_settings(db, tid)
    every = SCHEDULES.get(s.schedule or "off")
    if not every or not _schedulable(s):
        return None
    if s.last_run_at and _now() - s.last_run_at < every - _SLACK:
        return None
    try:
        return run(db, tid, "", dry_run=False, actor="directory-sync (scheduled)", trigger="schedule")
    except ValueError as exc:  # already recorded as the last-run status
        logger.warning("directory sync: scheduled run failed for tenant %s: %s", tid, exc)
        return {"error": str(exc)}
