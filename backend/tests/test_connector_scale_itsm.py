"""Ticketing / CMDB reads at bank scale: ServiceNow reads only tickets that name a CI and stops at the limit,
Freshservice views tickets and asset components a share per sync (the next sync continues from the cursor), and
what a sync did not read keeps what the asset holds."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-scale-itsm")

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import _device_reports as rep
from grc.modules.connectors.providers import freshservice_assets
from grc.modules.connectors.providers.freshservice import FreshserviceAdapter
from grc.modules.connectors.providers.servicenow import ServiceNowAdapter

from tests._connector_fakes import FakeHTTP, FakeResp
from tests.vendor_mock import VendorMock, basic


@pytest.fixture()
def two_a_sync(monkeypatch):
    """Per-item reads limited to two items a sync, so a small fixture shows the rotation."""
    monkeypatch.setattr(rep, "rotation", lambda ad, what, items, key, **kw: rep.Rotation(
        ad.__dict__.setdefault("cursors", {}), what, items, key, max_items=2))


# ─── ServiceNow: the CI filter, task_ci-only tickets, the limit ───────────────────

INCIDENTS = [{"sys_id": "t1", "number": "INC1", "cmdb_ci": "ci1"}, {"sys_id": "t2", "number": "INC2", "cmdb_ci": "ci1"},
             {"sys_id": "t3", "number": "INC3", "cmdb_ci": ""},       # names a CI only through task_ci
             {"sys_id": "t4", "number": "INC4", "cmdb_ci": ""}]       # names no CI at all


@pytest.fixture()
def sn(monkeypatch):
    m = VendorMock("bank.service-now.com")
    params = {"sysparm_query", "sysparm_display_value", "sysparm_exclude_reference_link", "sysparm_limit",
              "sysparm_offset"}

    def page(r, rows):
        off, lim = int(r.query["sysparm_offset"]), int(r.query["sysparm_limit"])
        return {"result": rows[off:off + lim]}

    def table(r):
        q = r.query["sysparm_query"]
        rows = INCIDENTS if r.match.group(1) == "incident" else []
        if q == "active=true^cmdb_ciISNOTEMPTY":
            rows = [x for x in rows if x["cmdb_ci"]]
        else:
            assert q.startswith("active=true^sys_idIN"), q
            rows = [x for x in rows if x["sys_id"] in q.removeprefix("active=true^sys_idIN").split(",")]
        return page(r, [{k: {"value": v, "display_value": v} for k, v in x.items()} for x in rows])
    m.route("GET", r"/api/now/table/(incident|change_request)", auth=basic("svc", "pw"), required=params, reply=table)
    m.route("GET", "/api/now/table/task_ci", auth=basic("svc", "pw"), required=params | {"sysparm_fields"},
            reply=lambda r: page(r, [{"task": "t3", "ci_item": "ci2"}]))
    m.route("GET", "/api/now/table/task_sla", auth=basic("svc", "pw"), required=params,
            reply=lambda r: page(r, []))
    m.route("GET", "/api/now/table/cmdb_ci", auth=basic("svc", "pw"), required=params | {"sysparm_fields"},
            reply=lambda r: page(r, [{"sys_id": "ci1", "name": "srv01"}, {"sys_id": "ci2", "name": "web01"}]))
    m.start(monkeypatch)
    yield m
    m.stop()


def _sn():
    return ServiceNowAdapter(console_url="https://bank.service-now.com", credentials={"username": "svc", "password": "pw"})


def test_servicenow_reads_tickets_that_name_a_ci_including_task_ci_only_ones(sn):
    ad = _sn()
    got = ad.fetch_asset_tickets(limit=100)
    assert sorted((t.ticket_id, t.name) for t in got) == [("INC1", "srv01"), ("INC2", "srv01"), ("INC3", "web01")]
    queries = [r.query["sysparm_query"] for r in sn.requests_to("/api/now/table/incident")]
    assert queries == ["active=true^cmdb_ciISNOTEMPTY", "active=true^sys_idINt3"]   # INC4 is never read
    assert "open tickets" not in ad.read_notes


def test_servicenow_honours_the_limit_and_notes_the_cut(sn):
    ad = _sn()
    got = ad.fetch_asset_tickets(limit=1)
    assert [t.ticket_id for t in got] == ["INC1"]
    assert [r.query["sysparm_limit"] for r in sn.requests_to("/api/now/table/incident")] == ["1"]
    assert ad.read_notes["open tickets"] == "truncated at 1 tickets"
    assert ad.read_notes["affected CIs (task_ci)"] == "truncated at 1 rows"


# ─── Freshservice: ticket views go round over syncs ──────────────────────────

@pytest.fixture()
def fs(monkeypatch):
    m = VendorMock("bank.freshservice.com")
    auth = basic("fs-key", "X")
    m.route("GET", "/api/v2/tickets/filter", auth=auth, required={"query", "page"},
            reply={"tickets": [{"id": i, "type": "Incident", "status": 2} for i in (11, 12, 13)]})
    m.route("GET", r"/api/v2/tickets/(\d+)", auth=auth, required={"include"}, reply=lambda r: {"ticket": {
        "id": int(r.match.group(1)), "status": 2, "priority": 3, "assets": [{"display_id": 1, "name": "web"}]}})
    m.start(monkeypatch)
    yield m
    m.stop()


def test_freshservice_views_a_share_of_the_tickets_and_the_next_sync_continues(fs, two_a_sync):
    ad = FreshserviceAdapter(console_url="https://bank.freshservice.com", credentials={"api_key": "fs-key"})
    assert [t.ticket_id for t in ad.fetch_asset_tickets()] == ["11", "12"]
    assert ad.read_notes["ticket views"] == "read 2 of 3 this sync; the rest follow next sync"
    assert ad.open_ticket_ids == {"11", "12", "13"}                 # the summaries keep 13 until it is viewed
    nxt = FreshserviceAdapter(console_url="https://bank.freshservice.com", credentials={"api_key": "fs-key"})
    nxt.cursors = ad.cursors                                          # what the sync history carries over
    assert [t.ticket_id for t in nxt.fetch_asset_tickets()] == ["13", "11"]


def test_freshservice_all_viewed_sets_no_open_ticket_ids(fs):
    ad = FreshserviceAdapter(console_url="https://bank.freshservice.com", credentials={"api_key": "fs-key"})
    assert len(ad.fetch_asset_tickets()) == 3
    assert not hasattr(ad, "open_ticket_ids") and "ticket views" not in ad.read_notes and ad.cursors == {}


# ─── Freshservice CMDB: components per asset go round (Network Adapter MAC only); an unread CI keeps its MAC ───

@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _fs_cmdb(monkeypatch):
    fake = FakeHTTP(monkeypatch)
    assets = [{"id": 100 + d, "display_id": d, "name": f"host{d}", "asset_type_id": 7,
               "type_fields": {"hostname_7": f"host{d}"}} for d in (14, 15, 16)]
    fake.add("GET", "/components", lambda m, u, kw: FakeResp(json={"components": [
        {"component_type": "Processor", "component_data": [{"name": "cpu"}]},
        {"component_type": "Network Adapter",
         "component_data": [{"mac_address": "00:11:22:33:44:" + u.split("/assets/")[1].split("/")[0]}]}]}))
    fake.add("GET", "/api/v2/assets", lambda m, u, kw: FakeResp(json={"assets": assets if kw["params"]["page"] == 1 else []}))
    for path, key in (("/api/v2/applications", "applications"), ("/api/v2/relationship_types", "relationship_types"),
                      ("/api/v2/relationships", "relationships"), ("/api/v2/contracts", "contracts")):
        fake.add("GET", path, json={key: []})
    return fake


def test_freshservice_cmdb_unread_ci_keeps_its_component_mac(monkeypatch, db, two_a_sync):
    _fs_cmdb(monkeypatch)
    conn = SimpleNamespace(id=3, tenant_id=1, category="cmdb", integration_type="freshservice_assets",
                           provider_config={}, last_sync_at=None)
    ad = freshservice_assets.META.adapter_cls(console_url="https://acme.freshservice.com", credentials={"api_key": "k"})
    first = sync_runner._dispatch_sync(ad, conn, db)
    assert first.success, first.errors
    assert ad.read_notes["components per asset"] == "read 2 of 3 this sync; the rest follow next sync"

    def comps(host):
        a = db.query(ITAsset).filter(ITAsset.host_name == host).one()
        db.refresh(a)
        assert "all_fields" not in a.platform_properties["connector_freshservice_assets"]   # component lists not stored
        return a.primary_mac[-2:] if a.primary_mac else None
    assert (comps("host14"), comps("host15"), comps("host16")) == ("14", "15", None)

    nxt = freshservice_assets.META.adapter_cls(console_url="https://acme.freshservice.com", credentials={"api_key": "k"})
    nxt.cursors = ad.cursors                                          # continues after 15: reads 16, then 14
    assert sync_runner._dispatch_sync(nxt, conn, db).success
    assert (comps("host14"), comps("host15"), comps("host16")) == ("14", "15", "16")   # 15 kept
