"""Option B of the agent's database login: only the current software agent of the asset the saved login is bound
to may fetch it; every other agent gets 403; every fetch and refusal is audit-logged without the secret."""
from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.crypto import encrypt_secret
from grc.models import AuditLog, CredentialProfile, ITAsset
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.routers import software_agents_router as r


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    tables = [ITAsset.__table__, ComplianceAgent.__table__, CredentialProfile.__table__, AuditLog.__table__]
    ITAsset.__table__.metadata.create_all(eng, tables=tables)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


_N = iter(range(1, 10_000))


def _agent(db, asset_id, mode="sw:postgresql", enrolled=True):
    a = ComplianceAgent(tenant_id=1, asset_id=asset_id, agent_name=f"a{asset_id}-{mode}-{next(_N)}",
                        mode=mode, status="active" if enrolled else "pending", enrollment_token_hash="x" * 64,
                        api_token_hash=("y" * 64 if enrolled else None), created_at=datetime.utcnow())
    db.add(a)
    db.commit()
    return a


def _setup(db):
    pg = ITAsset(tenant_id=1, name="PostgreSQL @ srv", asset_type="application", os_normalized="postgresql-18")
    other = ITAsset(tenant_id=1, name="MySQL @ srv", asset_type="application", os_normalized="mysql-8.0")
    cp = CredentialProfile(tenant_id=1, name="pg ro", kind="postgres", username="caiva_ro",
                           secret_encrypted=encrypt_secret("s3cret"), port=5433, extra_json={"postgres_database": "postgres"})
    db.add_all([pg, other, cp])
    db.commit()
    pg.platform_properties = {"agent_login": {"mode": "saved", "credential_id": cp.id}}
    db.commit()
    return pg, other


def _fetch(db, monkeypatch, agent):
    monkeypatch.setattr(r, "_agent_by_api_token", lambda db_, auth: agent)
    return r.agent_fetch_login(authorization="Bearer aak_x", db=db)


def test_the_bound_agent_gets_its_login_and_it_is_audited(db, monkeypatch):
    pg, _ = _setup(db)
    a = _agent(db, pg.id)
    got = _fetch(db, monkeypatch, a)
    assert got == {"user": "caiva_ro", "password": "s3cret", "port": 5433, "database": "postgres"}
    row = db.query(AuditLog).filter(AuditLog.action == "agent_login.fetched").one()
    assert row.resource_id == pg.id and "s3cret" not in str(row.changes)


@pytest.mark.parametrize("who", ["other_asset", "older_agent", "os_agent"])
def test_any_other_agent_gets_403(db, monkeypatch, who):
    pg, other = _setup(db)
    old = _agent(db, pg.id)
    _agent(db, pg.id)                                   # the asset's current agent is the newer one
    agent = {"other_asset": _agent(db, other.id, "sw:mysql"), "older_agent": old,
             "os_agent": _agent(db, pg.id, "windows")}[who]
    with pytest.raises(HTTPException) as ex:
        _fetch(db, monkeypatch, agent)
    assert ex.value.status_code == 403
    assert db.query(AuditLog).filter(AuditLog.action == "agent_login.refused").count() == 1


def test_a_newer_command_never_run_does_not_lock_out_the_running_agent(db, monkeypatch):
    pg, _ = _setup(db)
    running = _agent(db, pg.id)
    _agent(db, pg.id, enrolled=False)   # "Change the agent's login" issued a new command; nobody ran it yet
    assert _fetch(db, monkeypatch, running)["user"] == "caiva_ro"


def test_a_login_typed_on_the_server_is_not_served(db, monkeypatch):
    pg, _ = _setup(db)
    pg.platform_properties = {"agent_login": {"mode": "prompt"}}
    db.commit()
    with pytest.raises(HTTPException) as ex:
        _fetch(db, monkeypatch, _agent(db, pg.id))
    assert ex.value.status_code == 403


def test_installer_prompt_only_for_databases():
    w = r._windows_script("https://x", "postgresql", "enr_" + "a" * 30, "ava", True)
    assert "Read-Host \"Password\" -AsSecureString" in w and "UTF8Encoding $false" in w and "CAIVA_DB_USER" in w
    assert "Read-Host" not in r._windows_script("https://x", "postgresql", "enr_" + "a" * 30, "ava", False)
    lx = r._linux_script("https://x", "postgresql", "enr_" + "a" * 30, "ava", True)
    assert "stty -echo" in lx and "chmod 600" in lx
    assert r.login_needed("postgresql") == {"windows": True, "linux": False} and r.login_needed("nginx") == {}
