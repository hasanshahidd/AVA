"""Phase 2b: pentest confirmations, EASM vendor services and cloud resource details reach the asset.

NodeZero runs over real HTTP against its strict contract mock; EASM and cloud go through the real
resolver / normalized-asset writers on SQLite.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-assets-phase2b")

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.risk_posture import telemetry as tel
from grc.services import normalized_assets as na
from grc.services.connector_asset import reported_by

from tests.contracts.test_contract_pentest_nodezero import _adapter as _nodezero, h3  # noqa: F401 - fixture


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _conn(provider, category, last_sync_at=None):
    return SimpleNamespace(id=7, tenant_id=1, category=category, integration_type=provider,
                           provider_config={}, last_sync_at=last_sync_at)


# ─── Pentest -> asset ─────────────────────────────────────────────────

def test_nodezero_exploits_land_on_the_matched_asset_once(h3, db):
    db.add_all([ITAsset(tenant_id=1, name="app-01", asset_type="infrastructure", ip_address="10.0.0.5"),
                ITAsset(tenant_id=1, name="other", asset_type="infrastructure", ip_address="10.0.0.9")])
    db.commit()

    res = sync_runner._dispatch_sync(_nodezero(), _conn("nodezero", "pentest", datetime(2026, 1, 1)), db)
    assert res.success and res.details["assets"] == {"targets": 1, "matched": 1}
    assert res.details["exploits"][0]["ip"] == "10.0.0.5"  # the IP survives into the sync history

    app = db.query(ITAsset).filter_by(name="app-01").one()
    sec = app.platform_properties["connector_nodezero"]
    assert sec["category"] == "pentest" and sec["data"]["exploit_count"] == 75
    assert "CVE-2021-44228" in sec["data"]["cves"] and "Log4Shell" in sec["data"]["exploits"]
    assert [r["provider"] for r in reported_by(app)] == ["nodezero"]
    assert not (db.query(ITAsset).filter_by(name="other").one().platform_properties or {})

    # An overlapping re-sync brings the same confirmations: nothing is counted twice, nothing created.
    sync_runner._dispatch_sync(_nodezero(), _conn("nodezero", "pentest", datetime(2026, 1, 1)), db)
    db.refresh(app)
    assert app.platform_properties["connector_nodezero"]["data"]["exploit_count"] == 75
    assert db.query(ITAsset).count() == 2


def test_pentest_target_outside_inventory_is_not_created(h3, db):
    res = sync_runner._dispatch_sync(_nodezero(), _conn("nodezero", "pentest", datetime(2026, 1, 1)), db)
    assert res.details["assets"] == {"targets": 1, "matched": 0} and db.query(ITAsset).count() == 0


def test_pentest_counts_are_display_only_severity_scores():
    # Risk Posture already scores confirmed exploits from the sync history: the count must not add a second
    # factor. The worst proven severity is a separate signal, so it is the one pentest field that scores.
    factors = tel.catalog()["pentest"]["factors"]
    assert [k for k in factors if k.startswith("nodezero__")] == ["nodezero__highest_severity"]
    recs = tel.normalise_records("pentest", "nodezero", 7, "NZ", {"exploits": [{"id": "w0", "ip": "10.0.0.5"}]}, None)
    assert recs[0]["ip"] == "10.0.0.5"


# ─── EASM vendor services ─────────────────────────────────────────────

def test_easm_vendor_services_and_cpes_reach_surface():
    from grc.modules.asset_discovery.services.resolver import _apply_surface
    a = ITAsset(tenant_id=1, name="www.bank.com", asset_type="infrastructure")
    _apply_surface(a, {"open_ports": [443], "services": [{"port": 443, "service_name": "https"}],
                       "cpes": ["cpe:2.3:a:f5:nginx"]})
    assert a.platform_properties["surface"]["services"] == [{"port": 443, "service_name": "https"}]
    assert a.platform_properties["surface"]["cpes"] == ["cpe:2.3:a:f5:nginx"]

    # The sweep's own probe (with versions) wins over the vendor's.
    b = ITAsset(tenant_id=1, name="h", asset_type="infrastructure")
    _apply_surface(b, {"services": [{"port": 22}], "fingerprint": {"surface_scan": {"services": [{"port": 22, "version": "9.6"}]}}})
    assert b.platform_properties["surface"]["services"] == [{"port": 22, "version": "9.6"}]


# ─── Cloud resource details ───────────────────────────────────────────

def test_cloud_resource_details_merge_and_render_as_a_section(db):
    from grc.modules.integrations.cloud.aws_inspector import _ec2_meta
    inst = {"InstanceId": "i-1", "InstanceType": "t3.large", "VpcId": "vpc-9", "State": {"Name": "running"},
            "Tags": [{"Key": "Name", "Value": "web"}, {"Key": "env", "Value": "prod"}], "UserData": "secret"}
    a, new = na.upsert_cloud_asset(db, tenant_id=1, source="aws_inspector", cloud_resource_id="aws:ec2:eu-west-1:i-1",
                                   name="web", vendor="aws", location="eu-west-1", metadata=_ec2_meta(inst, "eu-west-1"))
    sec = a.platform_properties["cloud_resource"]
    assert new and sec["status"] == "discovered"
    assert sec["data"]["instance_type"] == "t3.large" and sec["data"]["tags"] == {"Name": "web", "env": "prod"}
    assert "UserData" not in str(sec)

    # A later sync that knows less keeps what the earlier one wrote.
    a2, new2 = na.upsert_cloud_asset(db, tenant_id=1, source="aws_inspector", cloud_resource_id="aws:ec2:eu-west-1:i-1",
                                     name="web", metadata={"state": "stopped", "vpc_id": None})
    data = a2.platform_properties["cloud_resource"]["data"]
    assert not new2 and data["state"] == "stopped" and data["vpc_id"] == "vpc-9"


def test_azure_resource_id_is_parsed():
    from grc.modules.integrations.cloud.azure_defender import _azure_meta
    m = _azure_meta("/subscriptions/sub-1/resourceGroups/rg-pay/providers/Microsoft.Compute/virtualMachines/vm1")
    assert m == {"provider": "azure", "subscription_id": "sub-1", "resource_group": "rg-pay",
                 "resource_type": "Microsoft.Compute/virtualMachines"}


# ─── CMDB: Lansweeper / iTop ask for the fields they keep ─────────────

def test_lansweeper_and_itop_request_every_registered_field():
    from grc.modules.connectors.asset_fields import ASSET_FIELDS
    from grc.modules.connectors.providers.itop import _ALL_FIELDS
    from grc.modules.connectors.providers.lansweeper import _FIELDS, _FULL_FIELDS, _chunks
    derived = {"warranty_end", "softwares_count", "vulnerabilities_count", "quickFixEngineerings_count",
               "processes_count"}
    for f in ASSET_FIELDS["lansweeper"]:  # asked directly, or as the leaves of a list path (index dropped)
        q = f.path.replace(".0.", ".")
        assert f.path in derived or any(p == q or p.startswith(q + ".") for p in _FULL_FIELDS), f.path
    assert len(_FULL_FIELDS) == len(set(_FULL_FIELDS))
    assert len(_FIELDS) <= 30 and all(len(c) <= 30 for c in _chunks())  # the Data API's per-request cap
    assert _ALL_FIELDS == "*+"  # iTop: every attribute of each CI, so every registered field comes back


_CMDB = ("servicenow_cmdb", "bmc_helix_cmdb", "broadcom_cmdb", "device42", "freshservice_assets", "glpi",
         "lansweeper", "snipeit", "itop")


def test_cmdb_templates_are_rich_and_never_clash():
    from grc.modules.connectors.asset_fields import ASSET_FIELDS
    reserved = {"ci_type", "status", "owner", "criticality", "environment", "location"}  # written by _apply_ci
    for p in _CMDB:
        keys = [f.key for f in ASSET_FIELDS[p]]
        assert len(keys) >= 13 and len(keys) == len(set(keys)) and not reserved & set(keys), p


def test_cmdb_person_references_never_reach_all_fields():
    from grc.services.connector_asset import flatten_record
    rec = {"assigned_to": "Jo", "owned_by": "Jo", "managed_by": "Jo", "sys_created_by": "jo", "last_mod_by": "Jo",
           "Submitter": "jo", "LastModifiedBy": "jo", "Last Modified By": "jo", "users_id_tech": "Jo",
           "creation_user": "jo", "created_by": {"id": 1, "name": "Jo"},
           "managed_by_group": "Ops", "assignment_group": "Ops", "managedBy": "Intune", "groups_id_tech": "IT"}
    assert flatten_record(rec) == {"managed_by_group": "Ops", "assignment_group": "Ops", "managedBy": "Intune",
                                   "groups_id_tech": "IT"}


def test_itop_warranty_lands_and_scores():
    from grc.modules.connectors.registry import get_provider_meta
    from grc.services.connector_asset import pick_fields, score_value
    meta = get_provider_meta("itop")
    data = pick_fields(meta.asset_fields, {"fields": {"end_of_warranty": "2024-01-31", "asset_number": "", "cpu": "8"}})
    assert data == {"warranty_end": "2024-01-31", "cpu": "8"}
    warranty = next(f for f in meta.asset_fields if f.key == "warranty_end")
    assert score_value(warranty, data["warranty_end"]) == 0.5


# ─── QRadar asset model ───────────────────────────────────────────────

QR_ASSETS = [
    {"id": 1, "vulnerability_count": 12, "risk_score_sum": 74.5,
     "interfaces": [{"mac_address": "00:50:56:AA:BB:01", "ip_addresses": [{"value": "10.2.0.7", "type": "IPV4"}]}],
     "hostnames": [{"name": "db01.bank.local", "type": "DNS"}],
     "properties": [{"name": "Unified Name", "value": "db01"}, {"name": "Asset Type", "value": "Server"},
                    {"name": "Business Owner", "value": "Jane Doe"}]},
    {"id": 2, "interfaces": [{"ip_addresses": [{"value": "10.2.0.8"}]}], "hostnames": [], "properties": []},
    {"id": 3, "interfaces": [], "hostnames": [{"name": "kiosk-3"}], "properties": []},
]


def test_qradar_asset_model_lands_on_assets(db, monkeypatch):
    from grc.modules.connectors.providers import qradar
    from grc.modules.connectors.providers.qradar import QRadarAdapter
    from tests.vendor_mock import VendorMock
    monkeypatch.setattr(qradar, "_PAGE", 2)
    auth = lambda r: r.headers.get("sec") == "tok" and r.headers.get("version") == "16.0"  # noqa: E731

    def ranged(rows):
        def reply(r):
            lo, hi = (int(x) for x in r.headers["range"][6:].split("-"))
            page = rows[lo:hi + 1]
            return 200, page, {"Content-Range": f"items {lo}-{lo + len(page) - 1}/{len(rows)}"}
        return reply

    m = VendorMock()
    m.route("GET", "/api/siem/offenses", auth=auth, query={"filter", "sort"}, required={"filter"}, reply=ranged([]))
    m.route("GET", "/api/asset_model/assets", auth=auth, reply=ranged(QR_ASSETS))
    m.start(monkeypatch)
    try:
        db.add(ITAsset(tenant_id=1, name="db01", asset_type="infrastructure", host_name="db01.bank.local"))
        db.commit()
        res = sync_runner._dispatch_sync(QRadarAdapter(console_url=m.base, credentials={"sec_token": "tok"}),
                                         _conn("qradar", "siem"), db)
    finally:
        m.stop()
    assert res.success and res.details["assets"] == {"devices": 3, "created": 2, "updated": 1}
    db01 = db.query(ITAsset).filter_by(name="db01").one()
    sec = db01.platform_properties["connector_qradar"]
    assert sec["data"] == {"asset_id": 1, "vulnerability_count": 12, "risk_score_sum": 74.5, "unified_name": "db01", "asset_type": "Server",
                           "hostnames": ["db01.bank.local"], "ip_addresses": ["10.2.0.7"],
                           "mac_addresses": ["00:50:56:AA:BB:01"]}
    assert db01.ip_address == "10.2.0.7" and db01.primary_mac == "00:50:56:aa:bb:01"
    assert "Jane" not in str(db01.platform_properties)  # owner names are personal data: never kept
    assert len(m.requests_to("/api/asset_model/assets")) == 2  # paged by the Range header


def test_itop_without_the_extra_attributes_still_imports(monkeypatch):
    from tests.contracts import test_contract_cmdb_itop as c
    monkeypatch.setattr(c, "SERVER_FIELDS", {"name", "status", "serialnumber"})  # a trimmed iTop data model
    gen = c.itop.__wrapped__(monkeypatch)
    m, _ = next(gen)
    try:
        cis = c._a(m.base).fetch_cis()
    finally:
        m.stop()
    assert len(cis) == 449 and cis[0].serial_number == "IT-1"
