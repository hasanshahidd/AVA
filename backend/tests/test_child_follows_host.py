"""Tracked software follows its host's IP and host name (5 Dec 2026: children kept the host's old IP)."""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import grc.services.child_follows_host  # noqa: F401  registers the listener
from grc.models import ITAsset


def test_a_host_ip_change_moves_its_tracked_software_only():
    eng = create_engine("sqlite://")
    ITAsset.__table__.create(eng)
    db = sessionmaker(bind=eng)()
    host = ITAsset(id=1, tenant_id=1, name="pc", host_name="PC", ip_address="192.168.1.3", asset_type="infrastructure")
    other = ITAsset(id=9, tenant_id=1, name="other", host_name="O", ip_address="10.0.0.9", asset_type="infrastructure")
    db.add_all([host, other,
                ITAsset(id=2, tenant_id=1, name="Edge @ PC", host_name="PC", ip_address="192.168.1.3", asset_type="application", parent_asset_id=1),
                ITAsset(id=3, tenant_id=1, name="nginx @ O", host_name="O", ip_address="10.0.0.9", asset_type="application", parent_asset_id=9)])
    db.commit()

    host.ip_address = "192.168.1.6"
    db.commit()
    assert db.get(ITAsset, 2).ip_address == "192.168.1.6"        # the child moved with its host
    assert db.get(ITAsset, 3).ip_address == "10.0.0.9"           # another host's child untouched

    host.ip_address = None                                       # a host losing its IP never blanks the child
    db.commit()
    assert db.get(ITAsset, 2).ip_address == "192.168.1.6"
