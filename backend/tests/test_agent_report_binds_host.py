"""An agent report binds to the host asset, never to a software child that carries the same host name."""
import os

os.environ.setdefault("SESSION_SECRET", "test-agent-report-binds-host")

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.routers import agents_router as ar


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _report(db, agent):
    return ar._upsert_asset_from_report(db, agent, ar.ReportIn(hostname="DESKTOP-CE3EFJB", os_family="windows"),
                                        datetime.utcnow())


def test_host_deleted_creates_a_new_host_instead_of_taking_the_database_child(db):
    # what prod had at 15:35 UTC: the PC asset deleted, its PostgreSQL child still there
    child = ITAsset(tenant_id=1, name="PostgreSQL 18  @ DESKTOP-CE3EFJB", asset_type="application",
                    asset_role="application", host_name="DESKTOP-CE3EFJB")
    db.add(child)
    db.commit()
    agent = SimpleNamespace(id=68, tenant_id=1, asset_id=None, hostname="DESKTOP-CE3EFJB")
    aid = _report(db, agent)
    assert aid != child.id
    host = db.get(ITAsset, aid)
    assert host.name == "DESKTOP-CE3EFJB" and host.asset_type == "infrastructure"


def test_existing_host_is_matched_even_when_a_child_is_older(db):
    child = ITAsset(tenant_id=1, name="MariaDB @ DESKTOP-CE3EFJB", asset_type="application", host_name="DESKTOP-CE3EFJB")
    db.add(child)
    db.flush()
    pc = ITAsset(tenant_id=1, name="DESKTOP-CE3EFJB", asset_type="infrastructure", host_name="DESKTOP-CE3EFJB")
    db.add(pc)
    db.commit()
    assert _report(db, SimpleNamespace(id=1, tenant_id=1, asset_id=None, hostname="DESKTOP-CE3EFJB")) == pc.id


def test_agent_takes_the_asset_defender_created_in_lowercase(db):
    # Defender's computerDnsName is lowercase; the agent reports the Windows name in capitals
    pc = ITAsset(tenant_id=1, name="desktop-ce3efjb", asset_type="infrastructure", host_name="desktop-ce3efjb",
                 origin_source="connector")
    db.add(pc)
    db.commit()
    assert _report(db, SimpleNamespace(id=2, tenant_id=1, asset_id=None, hostname="DESKTOP-CE3EFJB")) == pc.id
    assert db.query(ITAsset).count() == 1


def test_agent_short_name_takes_the_full_name_defender_stored(db):
    pc = ITAsset(tenant_id=1, name="desktop-ce3efjb.corp.local", asset_type="infrastructure",
                 host_name="desktop-ce3efjb.corp.local")
    db.add(pc)
    db.commit()
    assert _report(db, SimpleNamespace(id=3, tenant_id=1, asset_id=None, hostname="DESKTOP-CE3EFJB")) == pc.id


def test_connector_device_never_lands_on_a_software_child(db):
    from grc.modules.connectors.sync_runner import _match_ci_asset
    child = ITAsset(tenant_id=1, name="PostgreSQL 18 @ DESKTOP-CE3EFJB", asset_type="application",
                    host_name="DESKTOP-CE3EFJB", ip_address="192.168.1.20")
    db.add(child)
    db.commit()
    device = SimpleNamespace(serial_number=None, mac_address=None, fqdn=None, host_name="desktop-ce3efjb",
                             ip_address="192.168.1.20", name="desktop-ce3efjb")
    assert _match_ci_asset(db, 1, device) is None   # no host yet: the sync creates it
    pc = ITAsset(tenant_id=1, name="DESKTOP-CE3EFJB", asset_type="infrastructure", host_name="DESKTOP-CE3EFJB")
    db.add(pc)
    db.commit()
    assert _match_ci_asset(db, 1, device).id == pc.id
