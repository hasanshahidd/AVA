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


def test_snipeit_licence_seats_land_on_their_asset_and_user_seats_are_skipped(monkeypatch):
    from grc.modules.connectors.providers import snipeit
    fake = FakeHTTP(monkeypatch)
    fake.add("GET", "/api/v1/hardware", json={"total": 1, "rows": [{"id": 9, "name": "ws09", "serial": "SN9"}]})
    fake.add("GET", "/api/v1/licenses/3/seats", json={"total": 3, "rows": [
        {"id": 1, "license_id": 3, "assigned_asset": {"id": 9, "name": "ws09"}, "assigned_user": None},
        {"id": 2, "license_id": 3, "assigned_asset": None, "assigned_user": {"id": 4, "name": "Jo Bloggs"}},
        {"id": 3, "license_id": 3, "assigned_asset": {"id": 77, "name": "gone"}, "assigned_user": None}]})
    fake.add("GET", "/api/v1/licenses", json={"total": 1, "rows": [
        {"id": 3, "name": "Office 365", "seats": 3, "product_key": "XXXX-SECRET", "license_email": "jo@bank.com",
         "manufacturer": {"id": 1, "name": "Microsoft"}, "expiration_date": {"date": "2027-06-30"}}]})
    ad = snipeit.META.adapter_cls(console_url="https://snipe.bank.local", credentials={"api_token": "t"}, config={})
    (ci,) = ad.fetch_cis()
    assert ci.raw["licenses"] == [{"license_id": 3, "name": "Office 365", "manufacturer": "Microsoft",
                                   "expiration_date": "2027-06-30", "seats": 3}]
    assert ci.raw["license_first_expiry"] == "2027-06-30" and "SECRET" not in str(ci.raw) and "Jo" not in str(ci.raw)
    assert ad.unmatched == {"licence seats": 1}                     # the seat on asset 77, outside the import


def test_broadcom_hier_rows_hang_off_the_ci_they_name():
    from grc.modules.connectors.providers import broadcom_cmdb
    ad = SimpleNamespace()
    rows = [{"@id": "7", "hier_parent": {"@id": "U'1'", "@COMMON_NAME": "srv01"},
             "hier_child": {"@id": "U'2'", "@COMMON_NAME": "app01"}, "hier_log_date": 1735603200,
             "hier_license_num": "LIC-SECRET", "last_mod_by": {"@id": "U'9'", "@COMMON_NAME": "Doe, Jane"}},
            {"@id": "8", "hier_parent": {"@id": "U'5'"}, "hier_child": {"@id": "U'6'"}}]
    out = broadcom_cmdb._relations(rows, {"U'1'"}, ad)
    assert out == {"U'1'": [{"hier_parent": "srv01", "hier_child": "app01", "hier_log_date": 1735603200,
                             "role": "hier_parent", "with": "app01", "with_id": "U'2'"}]}
    assert ad.unmatched == {"relationships": 1}
