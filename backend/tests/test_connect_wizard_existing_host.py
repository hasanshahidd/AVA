"""Agentless connect onto a host a connector or agent already created: by IP or short/full name, never a duplicate."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connect-wizard-existing-host")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.routers.connect_wizard_router import _existing_host


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _add(db, **kw):
    a = ITAsset(tenant_id=1, **kw)
    db.add(a)
    db.commit()
    return a


def test_ip_typed_finds_the_host_defender_created(db):
    pc = _add(db, name="desktop-ce3efjb", asset_type="infrastructure", host_name="desktop-ce3efjb",
              ip_address="192.168.1.20", origin_source="connector")
    assert _existing_host(db, 1, "192.168.1.20").id == pc.id


def test_name_typed_in_capitals_or_full_finds_it(db):
    pc = _add(db, name="desktop-ce3efjb", asset_type="infrastructure", host_name="desktop-ce3efjb")
    assert _existing_host(db, 1, "DESKTOP-CE3EFJB").id == pc.id
    assert _existing_host(db, 1, "desktop-ce3efjb.corp.local").id == pc.id


def test_ip_shared_by_two_hosts_or_held_only_by_software_binds_nothing(db):
    _add(db, name="a", asset_type="infrastructure", host_name="a", ip_address="10.0.0.5")
    _add(db, name="b", asset_type="infrastructure", host_name="b", ip_address="10.0.0.5")
    assert _existing_host(db, 1, "10.0.0.5") is None          # NAT / DHCP reuse: new asset, not a guess
    _add(db, name="PostgreSQL @ c", asset_type="application", host_name="c", ip_address="10.0.0.9")
    assert _existing_host(db, 1, "10.0.0.9") is None
    assert _existing_host(db, 2, "192.168.1.20") is None       # other tenant's hosts never match
