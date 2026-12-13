"""CMDB extra reports through the real sync runner: an installed-software row lands on the existing asset the CI
matches (no duplicate asset), a row naming no CI of the import is counted in details["unmatched"], a refused
report is noted in details["extra_reads"], and CVEs a CMDB reports reach the vulnerability register."""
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


def _dv(v):
    return {"value": v, "display_value": v}


def test_servicenow_software_installs_land_on_the_matching_asset_and_strays_are_counted(monkeypatch, db):
    existing = ITAsset(tenant_id=1, name="web01", asset_type="server", serial_number="SN1")
    db.add(existing)
    db.commit()
    fake = FakeHTTP(monkeypatch)
    ci = {"sys_id": "abc", "name": "web01", "host_name": "web01", "serial_number": "SN1",
          "sys_class_name": "Linux Server", "operational_status": "Operational"}
    installs = [{"sys_id": _dv("i1"), "installed_on": {"value": "abc", "display_value": "web01"},
                 "display_name": _dv("OpenSSL"), "version": _dv("3.0.13"), "publisher": _dv("OpenSSL Project")},
                {"sys_id": _dv("i2"), "installed_on": {"value": "zzz", "display_value": "gone01"},
                 "display_name": _dv("curl"), "version": _dv("8.5"), "publisher": _dv("curl")}]
    fake.add("GET", "/api/now/table/cmdb_ci_computer", json={"result": [ci]})
    fake.add("GET", "/api/now/table/cmdb_sam_sw_install", json={"result": installs})
    fake.add("GET", "/api/now/table/cmdb_rel_ci", status=403, json={"error": {"message": "ACL"}})
    adapter = servicenow_cmdb.META.adapter_cls(console_url="https://bank.service-now.com",
                                               credentials={"username": "svc", "password": "pw"}, config={})
    res = sync_runner._dispatch_sync(adapter, _conn("servicenow_cmdb"), db)

    assert res.success, res.errors
    assert db.query(ITAsset).count() == 1                           # matched by serial: no duplicate
    assert res.details["cmdb"]["software_lists"] == 1
    assert res.details["unmatched"] == {"software installs": 1}     # curl names a CI outside the import
    assert res.details["extra_reads"]["software installs (cmdb_sam_sw_install)"] == "2 rows"
    assert res.details["extra_reads"]["relationships (cmdb_rel_ci)"].startswith("not read")
    db.refresh(existing)
    assert [(p["name"], p["version"], p["publisher"]) for p in existing.detected_software_json] == \
        [("OpenSSL", "3.0.13", "OpenSSL Project")]
    sec = existing.platform_properties["connector_servicenow_cmdb"]
    assert sec["data"]["software_installs"] == 1 and "relationships" not in sec["data"]  # refused: not claimed empty
    _, kw = fake.last("GET", "cmdb_sam_sw_install")
    assert kw["params"]["sysparm_query"] == "installed_onINabc" and kw["params"]["sysparm_display_value"] == "all"


def test_lansweeper_cves_go_to_the_register_for_the_matching_asset(monkeypatch, db):
    existing = ITAsset(tenant_id=1, name="ws04", asset_type="workstation", serial_number="SN4")
    db.add(existing)
    db.commit()
    got = []
    monkeypatch.setattr(connector_asset, "write_connector_vulns",
                        lambda db, **kw: got.append(kw) or sum(len(b[2]) for b in kw["batches"]))
    fake = FakeHTTP(monkeypatch)
    base = {"key": "a1", "assetBasicInfo": {"name": "ws04"}, "assetCustom": {"serialNumber": "SN4"}}
    extra = {"key": "a1", "vulnerabilities": [{"cve": "CVE-2024-1234"}], "softwares": []}
    stray = {"key": "zz", "vulnerabilities": [{"cve": "CVE-2024-9999"}]}

    def gql(m, u, kw):
        q = kw["json"]["query"]
        items = [base] if '"assetBasicInfo.name"' in q else [extra, stray] if '"vulnerabilities.cve"' in q else []
        return FakeResp(json={"data": {"site": {"assetResources": {"pagination": {"next": None}, "items": items}}}})
    fake.add("POST", "/graphql", gql)
    adapter = lansweeper.META.adapter_cls(console_url="", credentials={"api_token": "t"}, config={"site_id": "s1"})
    res = sync_runner._dispatch_sync(adapter, _conn("lansweeper"), db)

    assert res.success, res.errors
    assert db.query(ITAsset).count() == 1
    (call,) = got
    (asset, host, cves), = call["batches"]
    assert asset.id == existing.id and cves == [{"cve": "CVE-2024-1234"}] and call["complete"] is True
    assert res.details["cmdb"]["vulnerabilities"] == 1
    assert sum(res.details["unmatched"].values()) == 1  # the stray asset, in the request that asked for CVEs
