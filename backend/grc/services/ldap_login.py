"""Directory (LDAP / Active Directory) password sign-in.

Opt-in per tenant (IdentityProviderConfig.ldap_login_enabled on the provider='ldap'
row). Only users imported by the directory sync (external_provider='ldap',
external_id = their DN) are ever checked against the directory, and only AFTER
their local password failed — so local accounts, including the tenant admin,
always keep working even when the directory is down or misconfigured.

Security properties:
  * The typed username never reaches LDAP: it is matched against the local user
    table, and the bind uses the DN recorded at import. No filter or DN is built
    from user input, so there is nothing to inject into.
  * An empty password is refused before any network call (an LDAP simple bind
    with an empty password is an *unauthenticated* bind and "succeeds").
  * Always TLS: ldaps:// or StartTLS, certificate verified (CERT_REQUIRED against
    the system trust store, same as itsm_integrations/directory_sync.py). There is
    no plain-ldap fallback for sign-in.
  * Connect/receive timeouts bound how long a login can hang on the directory.
  * The password is used for the one bind and never stored or logged.
  * Directory accounts follow AD's own password policy (complexity, expiry,
    lockout); AD refuses the bind for a disabled/locked/expired account.
"""
from __future__ import annotations

import logging
import ssl
from typing import Optional, Tuple

from sqlalchemy.orm import Session

from ..models import GRCUser, IdentityProviderConfig

logger = logging.getLogger(__name__)

PROVIDER_LDAP = "ldap"
CONNECT_TIMEOUT_S = 5
RECEIVE_TIMEOUT_S = 10


def ldap_config(db: Session) -> Optional[IdentityProviderConfig]:
    return db.query(IdentityProviderConfig).filter(
        IdentityProviderConfig.provider == PROVIDER_LDAP).first()


def is_directory_user(user: Optional[GRCUser]) -> bool:
    return bool(user and (user.external_provider or "") == PROVIDER_LDAP and user.external_id)


def open_bound(server_url: Optional[str], user_dn: Optional[str], password: Optional[str]):
    """One simple bind as `user_dn` over TLS. Returns (connection or None, reason); never
    raises. The caller unbinds a returned connection. The reason is safe to show an
    ADMIN (Test sign-in) but never an end user."""
    if not password:
        return None, "empty password refused (an empty LDAP bind is anonymous)"
    if not server_url or not user_dn:
        return None, "directory sign-in is not configured"
    from ldap3 import NONE, SIMPLE, Connection, Server, Tls

    url = server_url.strip()
    secure = url.lower().startswith("ldaps://")
    conn = None
    try:
        server = Server(url, use_ssl=secure, get_info=NONE, connect_timeout=CONNECT_TIMEOUT_S,
                        tls=Tls(validate=ssl.CERT_REQUIRED))
        conn = Connection(server, user=user_dn, password=password, authentication=SIMPLE,
                          auto_bind=False, read_only=True, receive_timeout=RECEIVE_TIMEOUT_S)
        conn.open()
        if not secure and not conn.start_tls():
            reason = "StartTLS failed: use ldaps:// or trust the directory's certificate"
        elif not conn.bind():
            reason = "invalid credentials (or the account is disabled/locked in the directory)"
        else:
            return conn, "ok"
    except Exception as exc:  # network / TLS / timeout — type only, never the password
        reason = f"could not reach the directory ({type(exc).__name__})"
    if conn is not None:
        try:
            conn.unbind()
        except Exception:
            pass
    return None, reason


def bind_as(server_url: Optional[str], user_dn: Optional[str], password: Optional[str]) -> Tuple[bool, str]:
    """One simple bind as `user_dn` over TLS. Returns (ok, reason); never raises."""
    conn, reason = open_bound(server_url, user_dn, password)
    if conn is None:
        return False, reason
    try:
        conn.unbind()
    except Exception:
        pass
    return True, reason


def directory_password_ok(db: Session, tenant_id: int, user: GRCUser, password: Optional[str]) -> bool:
    """Login hook: True only if directory sign-in is on for this tenant, `user` is
    directory-managed, and the directory accepts the bind. Writes an audit row for
    every attempt it actually makes; the caller does lockout + commit."""
    try:
        if not is_directory_user(user):
            return False
        cfg = ldap_config(db)
        if not cfg or not cfg.ldap_login_enabled or not cfg.ldap_server:
            return False
        ok, reason = bind_as(cfg.ldap_server, user.external_id, password)
        from ..rich_audit import write_rich_audit_log
        write_rich_audit_log(
            db=db, tenant_id=tenant_id, user_id=user.id,
            action="login_ldap" if ok else "login_ldap_failed",
            resource_type="user", resource_id=user.id, resource_url="/auth/login",
            summary="Directory (LDAP) sign-in " + ("succeeded" if ok else "failed"),
            after={"method": "ldap", "ok": ok, "reason": reason},
        )
        if not ok:
            logger.info("LDAP sign-in failed for user_id=%s: %s", user.id, reason)
        return ok
    except Exception:
        logger.exception("LDAP sign-in check errored; treating as failed")
        return False
