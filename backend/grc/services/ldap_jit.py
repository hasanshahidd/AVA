"""Create the account on a directory user's first LDAP sign-in (opt-in per tenant).

Off by default. On the provider='ldap' config: ldap_login_enabled AND ldap_jit_enabled,
a default role (ldap_jit_role_id), optionally a group the user must be in
(ldap_jit_group_dn, nested membership counts).

Flow, only for a sign-in name that matches no local account:
  1. The name must look like an email / userPrincipalName (letters, digits and . _ % + -
     only), so no filter or DN characters ever reach the directory. AD accepts a UPN as
     the simple-bind name, so no stored service password is needed.
  2. Rate limit: failures per name count in grc_ldap_login_attempt and lock the name for
     the password policy's lockout minutes after its threshold, always on (not behind
     AUTH_ACCOUNT_LOCKOUT_ENABLED), because these attempts reach the directory and could
     lock the person's AD account.
  3. Bind over TLS as that name (ldap_login.open_bound), then read the user's own entry
     under the base DN with an escaped filter; the group test is AD's in-chain rule.
  4. Create the GRC user (directory email + name, unloginable local hash, the DN as
     external_id so later sign-ins take the normal directory path), give the role and
     write an audit row. An email that already belongs to a non-directory account is
     refused, never linked: the directory must not take over a local account.
"""
from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timedelta
from typing import Optional

import bcrypt
from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import GRCUser, LdapLoginAttempt, Role, UserRole
from .ldap_login import PROVIDER_LDAP, ldap_config, open_bound

logger = logging.getLogger(__name__)

UPN_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})+$")
IN_CHAIN = "1.2.840.113556.1.4.1941"  # LDAP_MATCHING_RULE_IN_CHAIN: nested group membership
ATTRS = ["mail", "userPrincipalName", "displayName", "givenName", "sn", "cn"]


def jit_ready(cfg) -> bool:
    return bool(cfg and cfg.ldap_login_enabled and cfg.ldap_jit_enabled and cfg.ldap_server
                and cfg.ldap_base_dn and cfg.ldap_jit_role_id)


# ── rate limit ──────────────────────────────────────────────────────────────

def _attempt(db: Session, tid: int, ident: str) -> Optional[LdapLoginAttempt]:
    return db.query(LdapLoginAttempt).filter(
        LdapLoginAttempt.tenant_id == tid, LdapLoginAttempt.identifier == ident).first()


# shortcut: one row per failing name, never pruned; add a sweep of rows idle past the lock
# window if guessed names ever bloat grc_ldap_login_attempt.
def _fail(db: Session, tid: int, ident: str) -> None:
    from .password_policy import get_active_password_policy
    policy = get_active_password_policy(db)
    row = _attempt(db, tid, ident) or LdapLoginAttempt(tenant_id=tid, identifier=ident, failed_count=0)
    db.add(row)
    row.failed_count = (row.failed_count or 0) + 1
    if row.failed_count >= (policy.lockout_threshold or 5):
        row.locked_until = datetime.utcnow() + timedelta(minutes=policy.lockout_minutes or 30)
        row.failed_count = 0  # a fresh window after the lock expires


def _audit(db: Session, tid: int, action: str, summary: str, user_id=None, after=None) -> None:
    from ..rich_audit import write_rich_audit_log
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user_id, action=action, resource_type="user",
                         resource_id=user_id, resource_url="/auth/login", summary=summary,
                         after={"method": "ldap_first_sign_in", **(after or {})})


# ── directory read ──────────────────────────────────────────────────────────

def _first(attrs: dict, key: str) -> Optional[str]:
    v = attrs.get(key)
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    return str(v).strip() if v else None


def _own_entry(conn, base_dn: str, upn: str, group_dn: Optional[str]) -> Optional[dict]:
    from ldap3 import SUBTREE
    from ldap3.utils.conv import escape_filter_chars

    who = escape_filter_chars(upn)
    flt = f"(|(userPrincipalName={who})(mail={who}))"
    if group_dn:
        flt = f"(&{flt}(memberOf:{IN_CHAIN}:={escape_filter_chars(group_dn)}))"
    conn.search(base_dn, flt, search_scope=SUBTREE, attributes=ATTRS, size_limit=2)
    entries = [e for e in (conn.response or []) if e.get("type") == "searchResEntry"]
    if len(entries) != 1:  # none (or not in the group), or ambiguous: refuse
        return None
    return {"dn": entries[0].get("dn"), **(entries[0].get("attributes") or {})}


def _make_unloginable_hash() -> str:
    return bcrypt.hashpw(secrets.token_urlsafe(32).encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


# ── entry point (auth_router.login) ─────────────────────────────────────────

def first_sign_in(db: Session, tid: int, username: Optional[str], password: Optional[str]) -> Optional[GRCUser]:
    """The signed-in user (created now), or None. Raises 423 while the name is locked.
    Commits its own bookkeeping; the caller commits the login."""
    cfg = ldap_config(db)
    if not jit_ready(cfg):
        return None
    upn = (username or "").strip().lower()
    if not UPN_RE.match(upn) or len(upn) > 255 or not password:
        return None

    row = _attempt(db, tid, upn)
    if row and row.locked_until and row.locked_until > datetime.utcnow():
        raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=(
            "Account is temporarily locked due to repeated failed login attempts. "
            f"Try again after {row.locked_until.isoformat()} UTC."))

    conn, reason = open_bound(cfg.ldap_server, upn, password)
    entry = None
    if conn is not None:
        try:
            entry = _own_entry(conn, cfg.ldap_base_dn, upn, cfg.ldap_jit_group_dn)
            if entry is None:
                reason = "not in the required group" if cfg.ldap_jit_group_dn else "own directory entry not found"
        except Exception as exc:  # noqa: BLE001 — type only, never the password
            reason = f"directory search failed ({type(exc).__name__})"
        finally:
            try:
                conn.unbind()
            except Exception:  # noqa: BLE001
                pass

    if entry is None:
        _fail(db, tid, upn)
        _audit(db, tid, "login_ldap_first_failed", "First directory sign-in failed",
               after={"reason": reason})
        db.commit()
        return None

    email = (_first(entry, "mail") or _first(entry, "userPrincipalName") or upn).lower()
    dn = entry.get("dn") or upn
    allowed = [d.lower().strip() for d in (cfg.allowed_email_domains or []) if d]
    if allowed and email.rpartition("@")[2] not in allowed:
        return _refuse(db, tid, upn, "email domain not allowed")
    existing = db.query(GRCUser).filter(
        (func.lower(GRCUser.email) == email) | (func.lower(GRCUser.username) == email)).first()
    if existing is not None:
        if (existing.external_provider or "") == PROVIDER_LDAP and (existing.external_id or "").lower() == dn.lower():
            _clear(db, tid, upn)
            return existing  # the same directory person, signing in under their UPN
        return _refuse(db, tid, upn, "email belongs to an existing account")

    if len(email) > 100 or len(dn) > 512:  # grc_users.username / external_id widths; never truncate a DN
        return _refuse(db, tid, upn, "email or distinguished name too long for an account")
    role = db.query(Role).filter(Role.id == cfg.ldap_jit_role_id,
                                 (Role.tenant_id == tid) | Role.tenant_id.is_(None)).first()
    if role is None:
        return _refuse(db, tid, upn, "the default role no longer exists")
    first, last = _first(entry, "givenName"), _first(entry, "sn")
    name = _first(entry, "displayName") or " ".join(x for x in (first, last) if x) or _first(entry, "cn") or email
    user = GRCUser(username=email, email=email, password_hash=_make_unloginable_hash(), display_name=name[:255],
                   is_active=True, external_provider=PROVIDER_LDAP, external_id=dn)
    db.add(user)
    db.flush()
    db.add(UserRole(user_id=user.id, role_id=role.id, tenant_id=tid))
    _clear(db, tid, upn)
    _audit(db, tid, "user_created_ldap_first_sign_in", "Account created on first directory sign-in",
           user_id=user.id, after={"role_id": role.id, "role": role.name,
                                   "group_required": bool(cfg.ldap_jit_group_dn)})
    db.flush()
    return user


def _clear(db: Session, tid: int, ident: str) -> None:
    row = _attempt(db, tid, ident)
    if row is not None:
        db.delete(row)


def _refuse(db: Session, tid: int, ident: str, reason: str) -> None:
    """The directory accepted the password but we will not create the account."""
    _fail(db, tid, ident)
    _audit(db, tid, "login_ldap_first_refused", "First directory sign-in refused", after={"reason": reason})
    db.commit()
    logger.info("LDAP first sign-in refused tenant=%s: %s", tid, reason)
    return None
