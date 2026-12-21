"""Owner rule 2026-12-21: a PC is managed even when one program on it is not. Software on a host is not a host:
it takes its host's management state and is never listed in a host-lane picker."""
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

from grc.modules.estate_overview.service import management, management_of, summarize
from grc.modules.it_assets.hosts import is_host_asset, runs_on_host

NOW = datetime(2026, 12, 21, 12, 0)


def _asset(i, **kw):
    base = dict(id=i, name=f"a{i}", fqdn=None, host_name=None, asset_type="infrastructure", asset_role=None,
                parent_asset_id=None, platform_kind=None, origin_source=None, internet_facing=False,
                last_seen_source=None, status="active", lifecycle_state=None, os_family=None, os_version=None,
                os_normalized=None, os_build=None, manufacturer=None, model=None, owner_id=None,
                primary_owner_id=None, criticality=None, last_seen_at=NOW - timedelta(days=1), eol_date=None,
                platform_properties={}, detected_software_json=None, environment=None, data_classification=None,
                department=None, owning_team=None, discovery_state=None, cde_environment=False,
                ephi_environment=False, regulated_data_type="none", compliance_scope=None, valuation=None,
                purchase_cost=None, cpu_cores=None, memory_gb=None, storage_gb=None, security_posture=None,
                ip_address="192.168.1.20", vendor=None, description=None)
    return NS(**{**base, **kw})


# the reported case: an agent PC, the agent's "Docker Desktop @ PC" child (no origin, same host / IP), a swept Linux box
PC = _asset(1, name="DESKTOP-TEST1", host_name="DESKTOP-TEST1", os_family="windows",
            os_version="Microsoft Windows 11 Pro", origin_source="agent", last_seen_source="agent",
            discovery_state="discovered")
DOCKER = _asset(2, name="Docker Desktop @ DESKTOP-TEST1", host_name="DESKTOP-TEST1", asset_type="application",
                asset_role="application", parent_asset_id=1, os_family="windows", os_normalized="docker-desktop")
LINUX = _asset(3, name="192.168.1.30", ip_address="192.168.1.30", os_family="linux", origin_source="network_sweep",
               discovery_state="discovered")


def test_software_on_a_host_is_not_a_host():
    assert runs_on_host(DOCKER) and not is_host_asset(DOCKER)
    assert is_host_asset(PC) and is_host_asset(LINUX)
    assert runs_on_host(_asset(9, asset_role="application"))          # a tracked app whose host was not found
    assert runs_on_host(_asset(9, asset_type="application"))


def test_agent_host_is_managed_and_its_app_takes_the_hosts_state():
    assert management(PC) == "managed"                                 # an agent host, though stored "discovered"
    assert management(DOCKER) == "baseline"                            # on its own the child reads as not managed...
    assert management_of(DOCKER, {1: PC}) == "managed"                 # ...but it takes its managed host's state
    assert management_of(LINUX, {}) == "discovered"
    assert management(_asset(9, discovery_state="managed")) == "managed"   # agentless login


def test_estate_overview_counts_only_the_swept_host_as_not_managed():
    tags = {}
    out = summarize([PC, DOCKER, LINUX], set(), {}, {}, NOW, tags_out=tags)
    prov = out["provenance"]
    assert (prov["managed"], prov["discovered"], prov["baseline"]) == (2, 1, 0)
    assert {i: t["mgmt"] for i, t in tags.items()} == {1: "managed", 2: "managed", 3: "discovered"}


def test_child_of_a_not_managed_host_is_not_called_managed():
    swept = _asset(4, discovery_state="discovered", origin_source="network_sweep")
    app = _asset(5, asset_type="application", parent_asset_id=4)
    assert management_of(app, {4: swept}) == "discovered"


def test_host_lane_pickers_never_list_software(monkeypatch):
    from grc.modules.pentest import service as pentest
    from grc.routers.assets_router import _fleet_lane
    monkeypatch.setattr(pentest, "_stored_brain_pick", lambda a: None)
    assert _fleet_lane(PC) == "windows"
    assert _fleet_lane(DOCKER) is None                                 # was "windows": listed beside its own PC
    monkeypatch.setattr(pentest, "_stored_brain_pick", lambda a: "windows")   # a saved AI lane cannot bring it back
    assert _fleet_lane(DOCKER) is None
    pg = _asset(6, name="PostgreSQL 16 @ DESKTOP-TEST1", asset_type="application", parent_asset_id=1,
                os_normalized="postgresql-16", os_family="windows")
    monkeypatch.setattr(pentest, "_stored_brain_pick", lambda a: None)
    assert _fleet_lane(pg) == "database"                               # software keeps its own lane


def test_cis_overview_never_groups_software_under_a_host_bucket():
    from grc.modules.compliance_plugins.router import _classify_asset_os
    assert _classify_asset_os(PC, {}, {}) == "windows_workstation"
    assert _classify_asset_os(DOCKER, {}, {}) == "container"           # its own kind, not the PC's Windows bucket
    np = _asset(7, name="Notepad++ @ DESKTOP-TEST1", asset_type="application", parent_asset_id=1, os_family="windows")
    assert _classify_asset_os(np, {}, {}) == "unclassified"            # "desktop-" in its name used to say Windows
