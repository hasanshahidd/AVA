"""API test users ("API login" in the plan): up to 3 test logins per role for the ID-swap and role checks
(OWASP API1 BOLA, API5 BFLA). Tokens are encrypted (grc.crypto, like CredentialProfile), write-only: listed
without the value, handed to a scan only as env vars."""
from __future__ import annotations

import re

from sqlalchemy.orm import Session

from grc.crypto import decrypt_secret, encrypt_secret

from .models import ApiTestUser
from .service import CatalogueError, get_api

MAX_PER_ROLE = 3
MAX_USERS = 12
_ROLE = re.compile(r"^[A-Za-z0-9_.\- ]{1,40}$")


def _public(u: ApiTestUser) -> dict:
    return {"id": u.id, "role": u.role, "role_level": u.role_level, "label": u.label}


def list_test_users(db: Session, asset_id: int) -> list:
    return [_public(u) for u in db.query(ApiTestUser).filter(ApiTestUser.asset_id == asset_id)
            .order_by(ApiTestUser.role_level, ApiTestUser.id)]


def add_test_user(db: Session, tid: int, asset_id: int, *, role: str, role_level: int, label: str | None,
                  token: str) -> ApiTestUser:
    a, _ = get_api(db, tid, asset_id)
    if a is None:
        raise CatalogueError("API not found.")
    role = (role or "").strip()
    if not _ROLE.match(role):
        raise CatalogueError("Role: 1-40 letters, digits, space, dot, dash or underscore.")
    if not (token or "").strip():
        raise CatalogueError("The test user's login token is empty.")
    q = db.query(ApiTestUser).filter(ApiTestUser.asset_id == a.id)
    if q.count() >= MAX_USERS:
        raise CatalogueError(f"At most {MAX_USERS} test users per API.")
    if q.filter(ApiTestUser.role == role).count() >= MAX_PER_ROLE:
        raise CatalogueError(f"At most {MAX_PER_ROLE} test users per role.")
    u = ApiTestUser(tenant_id=tid, asset_id=a.id, role=role, role_level=max(1, min(100, int(role_level or 1))),
                    label=(label or "").strip()[:80] or None, auth_secret_encrypted=encrypt_secret(token.strip()))
    db.add(u)
    db.commit()
    return u


def remove_test_user(db: Session, tid: int, asset_id: int, user_id: int) -> ApiTestUser | None:
    u = db.query(ApiTestUser).filter(ApiTestUser.id == user_id, ApiTestUser.asset_id == asset_id,
                                     ApiTestUser.tenant_id == tid).first()
    if u is not None:
        db.delete(u)
        db.commit()
    return u


def scan_users(db: Session, asset_id: int) -> list:
    """[(public dict, token)] for a scan, lowest role first. A token that no longer decrypts is left out."""
    out = []
    for u in db.query(ApiTestUser).filter(ApiTestUser.asset_id == asset_id).order_by(
            ApiTestUser.role_level, ApiTestUser.id).limit(MAX_USERS):
        try:
            tok = decrypt_secret(u.auth_secret_encrypted)
        except Exception:  # noqa: BLE001 — key rotated / corrupt: that user is skipped, the scan goes on
            tok = None
        if tok:
            out.append((_public(u), tok))
    return out
