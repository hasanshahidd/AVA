"""Tracked software keeps its link when the host's inventory is replaced (deploy 8.1): the child assets are the truth,
a re-inventory carries the entry markers over, tracking twice is refused, and the register chip says how the tracked
software itself is read."""
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from grc.modules.compliance_plugins.services.software_normaliser import preserve_promotions
from grc.services import software_setup
from grc.services.software_setup import link_children, software_way

KIDS = [(142, "edge", "Microsoft Edge @ DESKTOP-CE3EFJB"), (143, "postgresql-18", "PostgreSQL 18  @ DESKTOP-CE3EFJB")]


def test_a_new_inventory_without_markers_still_shows_the_link():
    fresh = [{"name": "Microsoft Edge", "version": "143.0"}, {"name": "PostgreSQL 18 ", "version": "18.1"}, {"name": "7-Zip"}]
    linked = link_children(fresh, KIDS)
    assert [e.get("promoted_asset_id") for e in linked] == [142, 143, None]
    assert all("promoted_asset_id" not in e for e in fresh)          # the stored list is not mutated


def test_the_inventory_write_carries_the_markers_over_and_a_version_change_keeps_them():
    previous = [{"name": "Microsoft Edge", "version": "142.0", "promoted_asset_id": 142},
                {"name": "PostgreSQL 18 ", "version": "18.0", "software_key": "postgresql-18-a", "promoted_asset_id": 143,
                 "login_pending": True}]
    new = preserve_promotions(previous, [{"name": "Microsoft Edge", "version": "143.0"}, {"name": "postgresql 18", "version": "18.0"}])
    assert new[0]["promoted_asset_id"] == 142                       # upgraded version, same product
    assert (new[1]["promoted_asset_id"], new[1]["software_key"], new[1]["login_pending"]) == (143, "postgresql-18-a", True)


def test_tracking_an_already_tracked_package_is_refused(monkeypatch):
    import importlib
    assets_router = importlib.import_module("grc.routers.assets_router")   # the package exports the APIRouter
    host = NS(id=100, tenant_id=1, name="DESKTOP-CE3EFJB", host_name="DESKTOP-CE3EFJB",
              detected_software_json=[{"name": "Microsoft Edge", "version": "143.0", "software_key": "edge"}])   # no marker
    monkeypatch.setattr(assets_router, "_tenant_asset_or_404", lambda db, user, aid: host)
    monkeypatch.setattr(software_setup, "tracked_children", lambda db, h: KIDS)
    body = assets_router.SetupSoftwareIn(mode="track", software_key="edge", name="Microsoft Edge", version="143.0")
    with pytest.raises(HTTPException) as e:
        assets_router.setup_software(100, body, background=None, db=None, current_user=None)
    assert e.value.status_code == 409 and "Already tracked as asset #142" in e.value.detail["message"]


def test_the_register_chip_says_how_the_software_itself_is_read():
    app = dict(asset_type="application", parent_asset_id=100, credential_profile_id=None)
    assert software_way(NS(**app, platform_properties={"software_agent": {"version": "1.0"}}), False) == "agent"
    assert software_way(NS(**app, platform_properties={}), True) == "agentless"
    assert software_way(NS(**app, platform_properties={}), False) == "agentless_nologin"
    assert software_way(NS(asset_type="infrastructure", parent_asset_id=None, platform_properties={}, credential_profile_id=None), False) is None
