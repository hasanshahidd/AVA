"""A database connected from Asset Discovery: version + login kept for CIS, no silent other benchmark, nothing left
behind when the login or the asset goes, and only rules that can decide something give a result."""
import sys
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

import grc.main  # noqa: F401  (every module's tables: an asset delete touches them)
from grc.crypto import encrypt_secret
from grc.models import CredentialProfile, IntegrationConnection, ITAsset, Tenant
from grc.modules.asset_discovery.services import database_login as dl
from grc.modules.compliance_plugins.runners.database_rules import no_score_reason, not_checked_reason, not_released
from grc.modules.compliance_plugins.services import os_detector
from tests.pg_scratch import scratch_session

CREDS = {"postgres_host": "10.0.0.5", "postgres_port": 5432, "postgres_username": "scan", "postgres_password": "pw"}


@pytest.fixture(scope="module")
def db():
    with scratch_session(full_schema=True) as s:
        s.add(Tenant(id=1, name="T", slug="t"))
        s.commit()
        yield s


def _asset(db, name, **kw):
    a = ITAsset(tenant_id=1, name=name, asset_type="infrastructure", ip_address="10.0.0.5", **kw)
    p = CredentialProfile(tenant_id=1, name=name, kind="postgres", username="scan", port=5432,
                          secret_encrypted=encrypt_secret("pw"), is_active=True)
    db.add_all([a, p])
    db.flush()
    a.credential_profile_id = p.id
    db.flush()
    return a, p


def _detects(monkeypatch, build, key):
    monkeypatch.setattr(os_detector, "detect_for_runner_full", lambda i, c: ("database", "PostgreSQL", key, build, None))


def _conns(db, a):
    return dl.bound_connections(db, 1, [a.id])


def test_version_and_login_are_kept_once(db, monkeypatch):
    a, p = _asset(db, "pg-once")
    _detects(monkeypatch, "16", "postgresql-16")
    assert dl.register_database(db, a, "postgres", CREDS, p)
    _detects(monkeypatch, "17", "postgresql-17")
    assert dl.register_database(db, a, "postgres", {**CREDS, "postgres_username": "scan2"}, p)
    (c,) = _conns(db, a)
    assert (a.os_normalized, c.username, c.is_active, c.password) == ("postgresql-17", "scan2", True, p.secret_encrypted)
    assert "pw" not in str(c.credentials_extra_json)


def test_a_database_without_a_version_gets_no_key(db, monkeypatch):
    a, p = _asset(db, "pg-nov")
    _detects(monkeypatch, None, "postgresql")
    assert dl.register_database(db, a, "postgres", CREDS, p)
    assert a.os_normalized is None and len(_conns(db, a)) == 1


def test_a_host_keeps_its_own_system(db, monkeypatch):
    a, p = _asset(db, "pg-host", os_normalized="ubuntu-24.04")
    _detects(monkeypatch, "16", "postgresql-16")
    assert not dl.register_database(db, a, "postgres", CREDS, p)
    assert a.os_normalized == "ubuntu-24.04" and not _conns(db, a)


def test_connected_before_the_fix_is_read_with_the_saved_login(db, monkeypatch):
    a, p = _asset(db, "pg-old")
    _detects(monkeypatch, "16", "postgresql-16")
    assert dl.register_from_saved_login(db, a) and a.os_normalized == "postgresql-16" and _conns(db, a)
    _conns(db, a)[0].is_active = False      # somebody disconnects it: a re-detect must not undo that
    db.flush()
    assert not dl.register_from_saved_login(db, a) and not _conns(db, a)[0].is_active
    b, q = _asset(db, "pg-old-off")
    q.is_active = False
    assert not dl.register_from_saved_login(db, b)


def test_a_login_somebody_set_up_for_the_asset_is_not_overwritten(db, monkeypatch):
    a, p = _asset(db, "pg-mine")
    mine = IntegrationConnection(tenant_id=1, integration_type="postgres_sql", connection_name="mine", console_url="pg-mine",
                                 username="own", password="own-secret", is_active=True, credentials_extra_json={"asset_id": a.id})
    db.add(mine)
    _detects(monkeypatch, "16", "postgresql-16")
    dl.register_database(db, a, "postgres", CREDS, p)
    assert (mine.username, mine.password) == ("own", "own-secret") and len(_conns(db, a)) == 2


def test_deleting_the_asset_drops_the_password(db, monkeypatch):
    from grc.routers.assets_router import _purge_asset_references
    a, p = _asset(db, "pg-del")
    _detects(monkeypatch, "16", "postgresql-16")
    dl.register_database(db, a, "postgres", CREDS, p)
    cid = _conns(db, a)[0].id
    db.commit()
    _purge_asset_references(db, a)
    db.commit()
    c = db.get(IntegrationConnection, cid)
    assert (c.is_active, c.password) == (False, None)


def test_deleting_an_edited_login_drops_the_password(db, monkeypatch):
    from grc.modules.asset_discovery import router as r
    a, p = _asset(db, "pg-login")
    _detects(monkeypatch, "16", "postgresql-16")
    dl.register_database(db, a, "postgres", CREDS, p)
    c = _conns(db, a)[0]
    c.password = encrypt_secret("pw")     # what an edit of the login leaves: same password, other cipher text
    db.commit()
    monkeypatch.setattr(r, "get_user_primary_tenant", lambda u, d: 1)
    r.delete_credential(p.id, db=db, current_user=NS(id=1, role="admin", email="a@t"))
    db.refresh(c)
    assert (c.is_active, c.password) == (False, None)


@pytest.mark.parametrize("banner,key", [
    ("Oracle Database 19c Enterprise Edition Release 19.0.0.0.0", "oracle-db-19c"),
    ("Oracle AI Database 26ai Free Release 23.26.0.0.0", "oracle-db-26ai"),
    ("Oracle Database 23ai Free Release 23.0.0.0.0", "oracle-db-23ai")])
def test_oracle_release_comes_from_the_banner(banner, key, monkeypatch):
    cn = MagicMock()
    cn.connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = (banner,)
    monkeypatch.setitem(sys.modules, "oracledb", cn)
    got = os_detector.detect_for_runner_full("oracle_sql", {"oracle_host": "h", "oracle_username": "u",
                                                            "oracle_password": "p", "oracle_service_name": "s"})
    assert got[2] == key


def _rule(benchmark, rule_id, runner="postgres_sql"):
    return NS(benchmark=benchmark, rule_id=rule_id, runner_type=runner)


def test_only_rules_that_can_decide_give_a_result():
    pg16, pg18 = "CIS_PostgreSQL_16_Benchmark_v1.1.0", "CIS_PostgreSQL_18_Benchmark_v1.0.0"
    assert not_checked_reason(_rule(pg16, "3.1.3")) is None
    assert not_checked_reason(_rule(pg16, "5.1")).startswith("Check by hand: ")
    assert not_checked_reason(_rule(pg16, "3.1.20")) is None and not_checked_reason(_rule(pg18, "3.1.20"))
    assert not_checked_reason(_rule("CIS_Ubuntu_Linux_24.04", "5.1", "oscap")) is None
    assert not_checked_reason(_rule("CIS_MICROSOFT_SQL_SERVER_2014_v1.5.0", "2.1", "mssql_sql"))
    assert not_checked_reason(_rule("CIS_Microsoft_SQL_Server_2022_Benchmark_v1.2.1", "2.1", "manual")) is None


def test_what_is_released():
    for b in ("CIS_PostgreSQL_12_Benchmark_v1.1.0_ARCHIVE", "CIS_Oracle_MySQL_Enterprise_Edition_8.4_Benchmark_v1.1.0",
              "CIS_Oracle_Database_19c_Benchmark_v2.0.0", "CIS_MongoDB8_Benchmark_v1.0.0"):
        assert not_released(b)
    for b in ("CIS_PostgreSQL_16_Benchmark_v1.1.0", "CIS_Oracle_Linux_9_Benchmark_v2.0.0", None):
        assert not not_released(b)
    assert no_score_reason("mariadb-11.8", None).startswith("There is no CIS benchmark for MariaDB 11.8")
    assert "not released" in no_score_reason("mysql-8.4", "CIS_Oracle_MySQL_Enterprise_Edition_8.4_Benchmark_v1.1.0")
    assert no_score_reason("postgresql-16", "CIS_PostgreSQL_16_Benchmark_v1.1.0") is None
    assert no_score_reason("ubuntu-24.04", None) is None


def test_old_installs_get_the_wide_column(db):
    from grc.db import _ensure_selection_control_id_width as widen
    eng = db.get_bind()
    db.commit()
    q = text("SELECT character_maximum_length FROM information_schema.columns "
             "WHERE table_name='grc_asset_security_compliance_selections' AND column_name='control_id'")
    with eng.begin() as c:
        c.execute(text("ALTER TABLE grc_asset_security_compliance_selections ALTER COLUMN control_id TYPE VARCHAR(128)"))
    for _ in range(2):
        widen(eng)
        with eng.connect() as c:
            assert c.execute(q).scalar() == 512


def test_a_shell_rule_of_a_database_is_not_called_not_applicable():
    from grc.modules.compliance_plugins.services.run_service import _resolve_host_family, agent_not_applicable
    a = NS(os_family="postgresql", os_normalized="postgresql-16", parent_asset_id=None)
    assert agent_not_applicable({}, "linux_ssh", _resolve_host_family(a)) is None
