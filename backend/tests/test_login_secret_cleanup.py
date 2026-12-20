"""Saved logins: a device login needs subnets or an explicit "every device" choice, and deleting a login, an asset or
a connection does not leave the password behind in a CIS connection (bank file test round, 20 Dec 2026)."""
import importlib

import pytest
from fastapi import HTTPException

from tests.pg_scratch import scratch_session

disc = importlib.import_module("grc.modules.asset_discovery.router")
integ = importlib.import_module("grc.modules.integrations.router")
assets_router = importlib.import_module("grc.routers.assets_router")


class _User:
    id = None   # no grc_users row in the scratch DB; created_by_id is nullable
    display_name = "tester"


def _setup(db, monkeypatch):
    from grc.models import Tenant
    from sqlalchemy import text
    db.execute(text("CREATE TABLE IF NOT EXISTS grc_license_assignments (asset_id integer)"))  # outside Base.metadata
    db.add(Tenant(id=1, name="t1", slug="t1"))
    db.flush()
    monkeypatch.setattr(disc, "get_user_primary_tenant", lambda u, d: 1)
    monkeypatch.setattr(integ, "get_user_primary_tenant", lambda u, d: 1)


def test_device_login_needs_subnets_or_explicit_choice(monkeypatch):
    with scratch_session(full_schema=True) as db:
        _setup(db, monkeypatch)
        body = dict(name="ssh login", kind="ssh", username="u", secret="s")
        with pytest.raises(HTTPException) as e:
            disc.create_credential(disc.CredentialIn(**body), db=db, current_user=_User(), _perm=True)
        assert e.value.status_code == 422
        scoped = disc.create_credential(disc.CredentialIn(**body, applies_to_cidrs=["10.0.0.0/24"]),
                                        db=db, current_user=_User(), _perm=True)
        assert scoped["tried_on_every_device"] is False and scoped["try_every_device"] is None
        every = disc.create_credential(disc.CredentialIn(**{**body, "name": "ssh all"}, try_every_device=True),
                                       db=db, current_user=_User(), _perm=True)
        assert every["tried_on_every_device"] is True and every["try_every_device"] is True
        cloud = disc.create_credential(disc.CredentialIn(name="aws", kind="aws", username="AKIA", secret="x"),
                                       db=db, current_user=_User(), _perm=True)
        assert cloud["tried_on_every_device"] is False   # account-wide logins are not tried on devices


def test_deletes_drop_the_password_copy(monkeypatch):
    from grc.models import CredentialProfile, IntegrationConnection, ITAsset
    with scratch_session(full_schema=True) as db:
        _setup(db, monkeypatch)
        prof = CredentialProfile(tenant_id=1, name="win", kind="winrm", username="u", secret_encrypted="ENC1",
                                 applies_to_cidrs=["10.0.0.5/32"])
        db.add(prof)
        db.flush()
        def conn(name, host, pw):
            c = IntegrationConnection(tenant_id=1, connection_name=name, category="compliance",
                                      integration_type="windows_winrm", console_url=host, auth_method="basic",
                                      username="u", password=pw, is_active=True, status="connected")
            db.add(c)
            return c
        c_login, c_other = conn("Discovery — a", "a", "ENC1"), conn("other", "b", "ENC2")
        c_asset, c_manual = conn("Discovery — pc", "pc", "ENC3"), conn("manual", "m", "ENC4")
        c_manual.encrypted_credentials = "BLOB"
        pc = ITAsset(tenant_id=1, name="pc", host_name="pc", asset_type="infrastructure", status="active")
        db.add(pc)
        db.commit()

        disc.delete_credential(prof.id, db=db, current_user=_User(), _perm=True)
        db.expire_all()
        assert c_login.password is None and c_login.is_active is False
        assert c_other.password == "ENC2" and c_other.is_active is True   # another login's copy is untouched

        assets_router._purge_asset_references(db, pc)
        db.commit()
        db.expire_all()
        assert c_asset.password is None and c_asset.is_active is False

        integ.delete_connection(c_manual.id, purge=False, db=db, current_user=_User(), _perm=True)
        db.expire_all()
        assert c_manual.password is None and c_manual.encrypted_credentials is None
        assert c_manual.status == "deactivated"
