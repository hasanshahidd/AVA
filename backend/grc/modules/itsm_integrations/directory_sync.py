"""AD/LDAP -> Help Desk contacts (and, only when configured, agents).

Rules agreed with the Help Desk module (it owns grc_hd_contact / grc_hd_agent):
- Contacts: upsert on (tenant, lower(email_id)); fill BLANK first/last name, phone,
  mobile, company only; never overwrite an admin's value; never delete.
- Agents: only for members of the admin-mapped agent group (blank = no agents). Leaving
  the group sets is_active=False, and only on agent rows this sync activated. No
  GRCUser, role or grant is ever created: a group member without an account is reported
  as "needs account".
- Connection: Administration's LDAP settings; bind password per run, never stored or
  returned. ldaps:// or StartTLS unless the admin explicitly allows plain ldap://.
- Paged search (AD truncates at 1000 otherwise). One audit row per run with counts only.
- Dry run computes the same counts and rolls everything back.

shortcut: group membership is the direct memberOf only (nested AD groups are not
expanded); upgrade to LDAP_MATCHING_RULE_IN_CHAIN if a bank uses nested agent groups.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import GRCUser
from grc.models._60_helpdesk_native_models import HDAgent, HDContact

from .models import ItsmDirectoryPerson, ItsmDirectorySync

ATTRS = ["mail", "userPrincipalName", "givenName", "sn", "displayName", "cn", "telephoneNumber",
         "mobile", "company", "memberOf"]
PAGE_SIZE = 500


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


def settings_view(db: Session, tid: int) -> dict:
    s = get_settings(db, tid)
    ldap = _ldap_config(db)
    return {"agent_group_dn": s.agent_group_dn, "allow_insecure": bool(s.allow_insecure),
            "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None, "last_result": s.last_result,
            "ldap_server": getattr(ldap, "ldap_server", None), "ldap_base_dn": getattr(ldap, "ldap_base_dn", None),
            "ldap_configured": bool(ldap and ldap.ldap_server and ldap.ldap_base_dn and ldap.ldap_bind_dn)}


def save_settings(db: Session, tid: int, data: Dict[str, Any], user: Optional[str]) -> dict:
    s = get_settings(db, tid)
    if "agent_group_dn" in data:
        s.agent_group_dn = (data["agent_group_dn"] or "").strip() or None
    if "allow_insecure" in data:
        s.allow_insecure = bool(data["allow_insecure"])
    s.updated_by = user
    db.commit()
    return settings_view(db, tid)


# ── LDAP read ───────────────────────────────────────────────────────────────

def _first(attrs: dict, k: str) -> Optional[str]:
    v = attrs.get(k)
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    return str(v).strip() if v else None


def fetch_people(server_url: str, base_dn: str, bind_dn: str, password: str, user_filter: str,
                 allow_insecure: bool) -> List[dict]:
    """Bind (TLS unless explicitly allowed) and page through the directory."""
    from ldap3 import NONE, SUBTREE, Connection, Server, Tls
    import ssl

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
            people.append({
                "dn": e.get("dn"), "email": (_first(a, "mail") or _first(a, "userPrincipalName") or "").lower(),
                "first_name": _first(a, "givenName"), "last_name": _first(a, "sn"),
                "display_name": _first(a, "displayName") or _first(a, "cn"),
                "phone": _first(a, "telephoneNumber"), "mobile": _first(a, "mobile"), "company": _first(a, "company"),
                "groups": [str(g).lower() for g in (groups if isinstance(groups, (list, tuple)) else [groups])],
            })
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


def apply(db: Session, tid: int, people: Iterable[dict], agent_group_dn: Optional[str],
          dry_run: bool = False) -> dict:
    counts = {"seen": 0, "skipped_no_email": 0, "contacts_created": 0, "contacts_updated": 0,
              "agents_activated": 0, "agents_deactivated": 0, "needs_account": 0, "left_directory": 0}
    needs: List[str] = []
    group = (agent_group_dn or "").strip().lower() or None
    now = _now()
    seen_emails = set()

    for p in people:
        counts["seen"] += 1
        email = (p.get("email") or "").strip().lower()
        if "@" not in email:
            counts["skipped_no_email"] += 1
            continue
        if email in seen_emails:
            continue
        seen_emails.add(email)

        contact = (db.query(HDContact)
                   .filter(HDContact.tenant_id == tid, func.lower(HDContact.email_id) == email)
                   .order_by(HDContact.id).first())
        first, last = p.get("first_name"), p.get("last_name")
        if not first and not last and p.get("display_name"):
            first, _, last = p["display_name"].partition(" ")
        if contact is None:
            contact = HDContact(tenant_id=tid, email_id=email, first_name=first, last_name=last or None,
                                phone=p.get("phone"), mobile_no=p.get("mobile"), company_name=p.get("company"))
            db.add(contact)
            db.flush()
            counts["contacts_created"] += 1
        else:
            changed = [_fill(contact, "first_name", first), _fill(contact, "last_name", last),
                       _fill(contact, "phone", p.get("phone")), _fill(contact, "mobile_no", p.get("mobile")),
                       _fill(contact, "company_name", p.get("company"))]
            if any(changed):
                counts["contacts_updated"] += 1

        person = (db.query(ItsmDirectoryPerson)
                  .filter(ItsmDirectoryPerson.tenant_id == tid, ItsmDirectoryPerson.email == email).first())
        if person is None:
            person = ItsmDirectoryPerson(tenant_id=tid, email=email)
            db.add(person)
        person.dn, person.contact_id, person.in_directory, person.last_seen = p.get("dn"), contact.id, True, now

        in_group = bool(group) and group in (p.get("groups") or [])
        agent = db.query(HDAgent).filter(HDAgent.tenant_id == tid, func.lower(HDAgent.user) == email).first()
        if in_group:
            has_account = db.query(GRCUser.id).filter(func.lower(GRCUser.email) == email,
                                                      GRCUser.is_active.is_(True)).first()
            if not has_account:
                counts["needs_account"] += 1
                needs.append(email)
            elif agent is None:
                name = p.get("display_name") or " ".join(x for x in (first, last) if x) or email
                db.add(HDAgent(tenant_id=tid, user=email, agent_name=name[:255], is_active=True))
                person.agent_managed = True
                counts["agents_activated"] += 1
            elif not agent.is_active and person.agent_managed:
                agent.is_active = True
                counts["agents_activated"] += 1
        elif agent is not None and agent.is_active and person.agent_managed:
            agent.is_active = False
            counts["agents_deactivated"] += 1

    # People this sync tracked who are no longer in the directory: flag, and switch off
    # only the agent rows this sync turned on. Nothing is deleted.
    for person in db.query(ItsmDirectoryPerson).filter(ItsmDirectoryPerson.tenant_id == tid,
                                                       ItsmDirectoryPerson.in_directory.is_(True)):
        if person.email in seen_emails:
            continue
        person.in_directory = False
        counts["left_directory"] += 1
        if person.agent_managed:
            agent = db.query(HDAgent).filter(HDAgent.tenant_id == tid,
                                             func.lower(HDAgent.user) == person.email).first()
            if agent and agent.is_active:
                agent.is_active = False
                counts["agents_deactivated"] += 1

    result = {**counts, "needs_account_emails": needs[:50], "dry_run": dry_run, "agents_enabled": bool(group)}
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return result


def run(db: Session, tid: int, password: str, dry_run: bool, actor: Optional[str]) -> dict:
    if not password:
        raise ValueError("The LDAP bind password is required for each run (it is never stored).")
    ldap = _ldap_config(db)
    if not ldap or not (ldap.ldap_server and ldap.ldap_base_dn and ldap.ldap_bind_dn):
        raise ValueError("Set up the LDAP connection in Administration first (server, base DN, bind DN).")
    s = get_settings(db, tid)
    flt = ldap.ldap_user_filter or "(&(objectClass=user)(objectCategory=person))"
    try:
        people = fetch_people(ldap.ldap_server, ldap.ldap_base_dn, ldap.ldap_bind_dn, password, flt,
                              bool(s.allow_insecure))
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Could not read the directory: {exc}")
    result = apply(db, tid, people, s.agent_group_dn, dry_run=dry_run)
    if not dry_run:
        s = get_settings(db, tid)
        s.last_run_at = _now()
        s.last_result = {k: v for k, v in result.items() if k != "needs_account_emails"}
        db.commit()
        try:
            from grc.modules.helpdesk_native.audit import hd_audit
            hd_audit(db, tenant_id=tid, actor_email=actor, action="directory.sync", entity="directory",
                     entity_id=None, after=s.last_result)
        except Exception:  # noqa: BLE001
            pass
    return result
