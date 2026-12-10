"""Deleting a saved login (Discovery > Saved logins > Delete).

r7 (MCB, 8 Dec) refused the delete because assets still referenced the login (FK), so the button did
nothing and the login had to be removed by hand in the database. The delete now unlinks those assets
first: they keep their data and fall back to scanning without a login. Foreign keys are switched on
just before the delete (not during setup, which has unrelated FKs), so the r7 behaviour fails this test.
"""
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from grc.crypto import encrypt_secret
from grc.models import CredentialProfile, ITAsset
from grc.modules.asset_discovery import router as r


def _with_parents(tables):
    """The tables plus every table their foreign keys point at (SQLite checks them once FKs are on)."""
    seen, todo = {}, list(tables)
    while todo:
        t = todo.pop()
        if t.name not in seen:
            seen[t.name] = t
            todo.extend(fk.column.table for fk in t.foreign_keys)
    return list(seen.values())


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=_with_parents([CredentialProfile.__table__, ITAsset.__table__]))
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    monkeypatch.setattr(r, "get_user_primary_tenant", lambda _user, _db: 1)
    yield s
    s.close()


def _enforce_fks(db):
    db.commit()
    db.execute(text("PRAGMA foreign_keys=ON"))


def _login(db, tenant_id=1, name="Windows domain login"):
    cp = CredentialProfile(tenant_id=tenant_id, name=name, kind="windows", username="svc.caiva",
                           secret_encrypted=encrypt_secret("x"))
    db.add(cp)
    db.commit()
    return cp


def test_delete_unlinks_assets_and_removes_the_login(db):
    cp = _login(db)
    hosts = [ITAsset(tenant_id=1, name=f"pc-{i}", asset_type="workstation", credential_profile_id=cp.id) for i in (1, 2)]
    db.add_all(hosts)
    db.commit()
    _enforce_fks(db)

    r.delete_credential(cp.id, db=db, current_user=object(), _perm=True)

    db.expire_all()
    assert db.get(CredentialProfile, cp.id) is None
    kept = db.query(ITAsset).order_by(ITAsset.name).all()
    assert [a.name for a in kept] == ["pc-1", "pc-2"]          # assets keep their data
    assert all(a.credential_profile_id is None for a in kept)  # and scan without a login from now on


def test_delete_another_tenants_login_is_not_found(db):
    other = _login(db, tenant_id=2, name="their login")
    _enforce_fks(db)
    with pytest.raises(HTTPException) as e:
        r.delete_credential(other.id, db=db, current_user=object(), _perm=True)
    assert e.value.status_code == 404
    assert db.get(CredentialProfile, other.id) is not None
