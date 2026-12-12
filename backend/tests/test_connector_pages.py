"""A connector's page on an asset (its whole field template) and its Risk Posture fields exist
only while the connector is connected."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-pages")

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import grc.modules.connectors.providers  # noqa: F401 - registers every provider
from grc.models import IntegrationConnection, ITAsset, SyncHistory, Tenant
from grc.modules.connectors.registry import PROVIDER_REGISTRY
from grc.modules.risk_posture import telemetry as tel
from grc.services.connector_pages import RISK_GROUP, asset_pages, field_group

NOW = datetime.now(timezone.utc).isoformat()


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, IntegrationConnection.__table__,
                                                       Tenant.__table__, SyncHistory.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _asset(db):
    a = ITAsset(tenant_id=1, name="ws1", asset_type="infrastructure", platform_properties={
        "connector_defender": {"status": "discovered", "provider": "defender", "label": "Microsoft Defender",
                               "category": "edr", "last_seen": NOW, "synced_at": NOW,
                               "data": {"risk_score": "High", "os_version": "10.0.22631", "first_seen": NOW}}})
    db.add(a)
    db.commit()
    return a


def _connect(db, provider, category, status="connected", active=True):
    c = IntegrationConnection(tenant_id=1, integration_type=provider, category=category, connection_name=provider,
                              console_url="https://x", status=status, is_active=active)
    db.add(c)
    db.commit()
    return c


def test_page_lists_the_whole_template_grouped_while_connected(db):
    a = _asset(db)
    _connect(db, "defender", "edr")
    _connect(db, "crowdstrike", "edr")
    out = asset_pages(db, a)
    [page] = out["pages"]
    assert page["provider"] == "defender" and page["connection"]["status"] == "connected"
    assert page["connection"]["auto_sync"]["interval_minutes"] == 60                # the tab header's timer
    tmpl = PROVIDER_REGISTRY["defender"].asset_fields
    assert page["fields_total"] == len(tmpl) and page["fields_reported"] == 3
    risk = next(g for g in page["groups"] if g["title"] == RISK_GROUP)
    rs = next(f for f in risk["fields"] if f["key"] == "risk_score")
    assert rs["scored"] and rs["risk"] == 1.0 and rs["weight"] == 30
    labels = [f["label"] for f in risk["fields"]]
    assert labels == sorted(labels, key=str.lower)                       # A-Z inside a group
    assert any(not f["reported"] for g in page["groups"] for f in g["fields"])   # unreported fields stay listed
    assert out["not_reporting"] == [{"provider": "crowdstrike", "label": PROVIDER_REGISTRY["crowdstrike"].label,
                                     "category": "edr"}]


@pytest.mark.parametrize("status,active", [("error", True), ("deactivated", True), ("connected", False)])
def test_no_page_and_no_risk_when_not_connected(db, status, active):
    a = _asset(db)
    _connect(db, "defender", "edr", status=status, active=active)
    assert asset_pages(db, a)["pages"] == []
    cat = tel.catalog()
    idx = {"now": datetime.utcnow(), "by_asset": {}, "connections": [
        {"provider": "defender", "status": status, "is_active": active}]}
    facs = tel.asset_telemetry(a, idx, tel.default_config(cat), cat=cat)["factors"]
    assert not any(f["factor"].startswith("defender__") for f in facs)


def test_risk_counts_while_connected(db):
    a = _asset(db)
    cat = tel.catalog()
    idx = {"now": datetime.utcnow(), "by_asset": {}, "connections": [
        {"provider": "defender", "status": "connected", "is_active": True}]}
    by = {f["factor"]: f for f in tel.asset_telemetry(a, idx, tel.default_config(cat), cat=cat)["factors"]}
    assert by["defender__risk_score"]["state"] == "measured"


def test_deleted_connection_hides_the_page(db):
    a = _asset(db)
    assert asset_pages(db, a)["pages"] == []


def test_every_template_field_gets_a_group():
    for meta in PROVIDER_REGISTRY.values():
        for f in meta.asset_fields:
            assert field_group(f)


def test_whole_vendor_record_is_kept_without_personal_data(db):
    from grc.services.connector_asset import write_section
    a = ITAsset(tenant_id=1, name="ws9", asset_type="infrastructure", platform_properties={})
    raw = {"id": "m9", "osPlatform": "Windows11", "vmMetadata": {"cloudProvider": "Azure", "vmId": "v1"},
           "ipAddresses": [{"ipAddress": "10.0.0.9", "macAddress": "AA"}], "machineTags": ["pci", "prod"],
           "loggedOnUsers": [{"accountName": "bob"}], "userPrincipalName": "bob@corp", "lastSeen": NOW,
           "userDisplayName": "Bob", "imei": "35", "personId": "p1", "primarySipUrl": "bob@x", "phoneNumber": "1"}
    write_section(a, provider="defender", label="Microsoft Defender", category="edr", connection_id=1,
                  record_id="m9", data={}, raw=raw)
    db.add(a)
    db.commit()
    allf = a.platform_properties["connector_defender"]["all_fields"]
    assert allf["vmMetadata.cloudProvider"] == "Azure" and allf["ipAddresses.0.macAddress"] == "AA"
    assert allf["machineTags"] == ["pci", "prod"]
    assert not any(w in k.lower() for k in allf for w in ("user", "logged", "imei", "person", "sip", "phone"))
    _connect(db, "defender", "edr")
    [page] = asset_pages(db, a)["pages"]
    paths = [r["path"] for r in page["all_fields"]]
    assert paths == sorted(paths, key=str.lower) and "osPlatform" in paths


def test_pentest_records_accumulate_across_syncs_without_researcher_names():
    from grc.modules.connectors.base import ExploitConfirmation
    from grc.modules.connectors.sync_runner import _merge_exploit_fields

    def conf(i, **raw):
        return ExploitConfirmation(source_id=i, timestamp=datetime.now(timezone.utc), cve_ids=[], raw=raw)

    first = _merge_exploit_fields(None, [conf("1", title="SQLi", attributes={"state": "triaged"},
                                              relationships={"reporter": {"name": "alice"}})])
    both = _merge_exploit_fields(first, [conf("2", title="XSS")])
    assert both["exploit.1.title"] == "SQLi" and both["exploit.1.attributes.state"] == "triaged"
    assert both["exploit.2.title"] == "XSS"
    assert not any("reporter" in k for k in both)
