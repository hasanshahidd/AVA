"""CMDB connectors bring risk fields only (owner rule 22 Dec): no installed-software, CVE, relationship or licence
read is made, the CI still matches its existing asset (no duplicate) and the asset's program list is untouched.
FakeHTTP raises on any request without a route, so a stopped read that came back would fail these tests."""
import os

os.environ.setdefault("SESSION_SECRET", "test-cmdb-extra-reads")

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import lansweeper, servicenow_cmdb
from grc.services import connector_asset

from tests._connector_fakes import FakeHTTP, FakeResp


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _conn(provider):
    return SimpleNamespace(id=3, tenant_id=1, category="cmdb", integration_type=provider, provider_config={},
                           last_sync_at=None)


def test_servicenow_reads_only_the_ci_table_and_leaves_the_program_list(monkeypatch, db):
    existing = ITAsset(tenant_id=1, name="web01", asset_type="server", serial_number="SN1",
                       detected_software_json=[{"name": "agent-read", "version": "1"}])
    db.add(existing)
    db.commit()
    fake = FakeHTTP(monkeypatch)
    ci = {"sys_id": "abc", "name": "web01", "host_name": "web01", "serial_number": "SN1",
          "sys_class_name": "Linux Server", "operational_status": "Operational", "install_status": "Retired"}
    fake.add("GET", "/api/now/table/cmdb_ci_computer", json={"result": [ci]})
    adapter = servicenow_cmdb.META.adapter_cls(console_url="https://bank.service-now.com",
                                               credentials={"username": "svc", "password": "pw"}, config={})
    res = sync_runner._dispatch_sync(adapter, _conn("servicenow_cmdb"), db)

    assert res.success, res.errors
    assert db.query(ITAsset).count() == 1                           # matched by serial: no duplicate
    assert [u for _, u, _ in fake.calls] == [fake.calls[0][1]]      # the CI table only
    db.refresh(existing)
    assert existing.detected_software_json == [{"name": "agent-read", "version": "1"}]
    assert adapter.read_notes == {}


def test_lansweeper_asks_one_request_per_page_without_software_or_cves(monkeypatch, db):
    existing = ITAsset(tenant_id=1, name="ws04", asset_type="workstation", serial_number="SN4")
    db.add(existing)
    db.commit()
    got = []
    monkeypatch.setattr(connector_asset, "write_connector_vulns", lambda db, **kw: got.append(kw) or 0)
    fake = FakeHTTP(monkeypatch)
    item = {"key": "a1", "assetBasicInfo": {"name": "ws04"}, "assetCustom": {"serialNumber": "SN4"}}
    fake.add("POST", "/graphql", FakeResp(json={"data": {"site": {"assetResources": {
        "pagination": {"next": None}, "items": [item]}}}}))
    adapter = lansweeper.META.adapter_cls(console_url="", credentials={"api_token": "t"}, config={"site_id": "s1"})
    res = sync_runner._dispatch_sync(adapter, _conn("lansweeper"), db)

    assert res.success, res.errors
    assert db.query(ITAsset).count() == 1 and not got
    (q,) = [kw["json"]["query"] for _, _, kw in fake.calls]
    assert "softwares" not in q and "vulnerabilities" not in q and len(lansweeper._FIELDS) <= 30


def test_snipeit_reads_hardware_only(monkeypatch):
    from grc.modules.connectors.providers import snipeit
    fake = FakeHTTP(monkeypatch)
    fake.add("GET", "/api/v1/hardware", json={"total": 1, "rows": [{"id": 9, "name": "ws09", "serial": "SN9"}]})
    ad = snipeit.META.adapter_cls(console_url="https://snipe.bank.local", credentials={"api_token": "t"}, config={})
    (ci,) = ad.fetch_cis()
    assert ci.serial_number == "SN9" and "licenses" not in ci.raw and len(fake.calls) == 1


def test_broadcom_reads_no_hier_relationships():
    from grc.modules.connectors.providers import broadcom_cmdb
    ad = broadcom_cmdb.META.adapter_cls(console_url="https://sdm.bank.local:8050", credentials={}, config={})
    asked = []
    ad._all = lambda obj, wc, limit: asked.append(obj) or [{"@id": "U'1'", "name": "srv01"}]
    (ci,) = ad.fetch_cis()
    assert asked == ["nr"] and ci.name == "srv01" and "relationships" not in ci.raw
