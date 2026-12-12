"""Directory people -> CAIVA user accounts: the one set of rules every directory sync applies.

Callers: the cloud-IdP connectors (sync_runner._sync_directory), the on-prem AD/LDAP import
(sso_router /sso/ldap/sync) and the scheduled AD/LDAP or Entra directory sync
(itsm_integrations.directory_sync). Rules:

- Only accounts linked to THIS directory (external_provider + external_id) are ever changed. An
  unlinked account with the same email is linked (and named) and left alone on that run.
- Gone from the directory, or disabled / suspended there -> is_active False, never deleted.
  account_enabled False marks "the directory sync switched this off", so only those accounts are
  switched back on when the person is enabled again: an account an admin switched off stays off.
- Email and display name follow the directory. An email another account already holds skips that
  person's email change (logged), never the run.
- Administrators, the tenant primary contact and the user running the sync are never deactivated.
- Safety stop: an empty read, or a run that would deactivate more than 20% of the directory's
  linked active accounts, deactivates nobody and says so; creates and updates still apply. A read
  the adapter cut short (complete=False) never deactivates anyone for being missing.

Never commits: the caller owns the transaction (a dry run simply rolls back).
"""
from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import GRCUser

logger = logging.getLogger(__name__)

MAX_DEACTIVATE_SHARE = 0.20
# Floor so a tiny directory can still lose one or two people without an admin override
# (same floor the Help Desk directory sync always had).
MIN_DEACTIVATE_ALLOWED = 2


@dataclass
class Outcome:
    counts: Dict[str, int]
    warnings: List[str] = field(default_factory=list)
    deactivated: List[Tuple[GRCUser, str]] = field(default_factory=list)
    reactivated: List[GRCUser] = field(default_factory=list)


def plain_id(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def _unloginable() -> str:
    import bcrypt
    # Hash of a random secret nobody holds. Low cost on purpose: there is no password to protect,
    # and 10k imports at cost 12 would take most of an hour.
    return bcrypt.hashpw(secrets.token_urlsafe(32).encode(), bcrypt.gensalt(rounds=4)).decode()


def protected_ids(db: Session, users: Iterable[GRCUser], actor_user_id: Optional[int]) -> set:
    """Administrators, the tenant primary contact, and whoever runs the sync."""
    from ...models import Role, Tenant, UserRole
    ids = {uid for (uid,) in db.query(UserRole.user_id).join(Role, Role.id == UserRole.role_id)
           .filter(Role.name == "Administrator")}
    tenant = db.query(Tenant).first()
    contact = plain_id(getattr(tenant, "primary_contact_email", None))
    if contact:
        ids |= {u.id for u in users if plain_id(u.email) == contact}
    if actor_user_id:
        ids.add(actor_user_id)
    return ids


def reconcile(db: Session, provider: str, people: Iterable[Dict[str, Any]], *,
              norm: Callable[[Optional[str]], str] = plain_id, create: bool = True, link: bool = True,
              complete: bool = True, force: bool = False, actor_user_id: Optional[int] = None) -> Outcome:
    """people: dicts with external_id, email, display_name, active (bool) and optional username.
    create / link: whether this caller may create accounts / link an unlinked account by email."""
    people = list(people)
    counts = {"created": 0, "updated": 0, "skipped": 0, "deactivated": 0, "reactivated": 0,
              "admins_kept": 0, "email_clashes": 0, "deactivations_held": 0}
    out = Outcome(counts=counts)
    users = db.query(GRCUser).all()
    by_email = {plain_id(u.email): u for u in users if u.email}
    linked = {norm(u.external_id): u for u in users if u.external_provider == provider and u.external_id}
    n_active = sum(1 for u in linked.values() if u.is_active)
    in_read = {norm(p.get("external_id")) for p in people} - {""}
    seen, disabled = set(), set()

    for p in people:
        ext = str(p.get("external_id") or "").strip()
        key = norm(ext)
        if not key or key in seen:
            counts["skipped"] += 1
            continue
        seen.add(key)
        email = plain_id(p.get("email"))
        email = email if "@" in email else ""
        name = (p.get("display_name") or "").strip() or None
        active = p.get("active", True) is not False
        user = linked.get(key)
        if user is None:
            cand = by_email.get(email) if email else None
            if cand is not None:
                # Link an unlinked account, or follow a moved entry (an AD DN after an OU move);
                # an account linked to another directory is never touched.
                if (cand.external_id and (cand.external_provider != provider or norm(cand.external_id) in in_read)) \
                        or (not cand.external_id and not link):
                    counts["skipped"] += 1
                    continue
                linked.pop(norm(cand.external_id), None)
                cand.external_provider, cand.external_id = provider, ext[:128]
                if name:
                    cand.display_name = name
                linked[key] = cand
                counts["updated"] += 1
                continue
            if not (create and active and email):
                counts["skipped"] += 1
                continue
            try:
                with db.begin_nested():
                    new = GRCUser(username=(p.get("username") or email)[:100], email=email,
                                  password_hash=_unloginable(), display_name=name or email, is_active=True,
                                  external_provider=provider, external_id=ext[:128])
                    db.add(new)
                by_email[email] = linked[key] = new
                counts["created"] += 1
            except IntegrityError:
                counts["skipped"] += 1
            continue
        if not active:
            disabled.add(key)
            continue
        changed = False
        if not user.is_active and user.account_enabled is False:   # this sync switched it off
            user.is_active, user.account_enabled = True, True
            out.reactivated.append(user)
        if email and email != plain_id(user.email):
            if by_email.get(email) not in (None, user):
                counts["email_clashes"] += 1
                logger.info("directory %s: email change of user %s to %s skipped, another account holds it",
                            provider, user.id, email)
            else:
                by_email.pop(plain_id(user.email), None)
                by_email[email] = user
                user.email = email
                changed = True
        if name and name != user.display_name:
            user.display_name, changed = name, True
        counts["updated"] += changed

    to_off: List[Tuple[GRCUser, str]] = []
    protected = None   # looked up only when someone would be deactivated
    for key, user in linked.items():
        if not user.is_active or (key in seen and key not in disabled) or (key not in seen and not complete):
            continue
        if protected is None:
            protected = protected_ids(db, users, actor_user_id)
        if user.id in protected:
            counts["admins_kept"] += 1
            continue
        to_off.append((user, "disabled_in_directory" if key in disabled else "not_in_directory"))

    if not complete:
        out.warnings.append("The directory read was cut short, so people missing from it were not deactivated.")
    if to_off and not force and (not people or len(to_off) > max(MIN_DEACTIVATE_ALLOWED, MAX_DEACTIVATE_SHARE * n_active)):
        counts["deactivations_held"] = len(to_off)
        out.warnings.append(
            ("The directory returned nobody" if not people else
             f"This run would deactivate {len(to_off)} of {n_active} directory accounts (over "
             f"{int(MAX_DEACTIVATE_SHARE * 100)}%)") + ", so nobody was deactivated. Check the directory "
            "connection, filter and permissions.")
        logger.warning("directory %s: safety stop, %s deactivations held (%s linked active accounts)",
                       provider, len(to_off), n_active)
        to_off = []
    for user, _reason in to_off:
        user.is_active, user.account_enabled = False, False
    out.deactivated = to_off
    counts["deactivated"], counts["reactivated"] = len(to_off), len(out.reactivated)
    if counts["admins_kept"]:
        out.warnings.append(f"{counts['admins_kept']} Administrator account(s) are no longer active in the "
                            "directory but were left active. Review them in Administration -> Users.")
    return out


def audit(db: Session, tenant_id: Optional[int], actor_user_id: Optional[int], source: str, outcome: Outcome) -> None:
    """One rich-audit row per account switched off or on (added to the session; the caller commits)."""
    if not tenant_id:
        return
    from ...rich_audit import write_rich_audit_log
    rows = [(u, "deactivate", False, reason) for u, reason in outcome.deactivated]
    rows += [(u, "reactivate", True, "enabled_in_directory") for u in outcome.reactivated]
    for user, action, now_active, reason in rows:
        write_rich_audit_log(
            db=db, tenant_id=tenant_id, user_id=actor_user_id, action=action, resource_type="user",
            resource_id=user.id, resource_name=user.email, resource_url="/admin/users",
            summary=f"{source}: user {'reactivated' if now_active else 'deactivated'} ({reason})",
            before={"is_active": not now_active}, after={"is_active": now_active, "reason": reason, "source": source},
            actor_type=None if actor_user_id else "system")
