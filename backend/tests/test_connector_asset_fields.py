"""Connector data -> asset fields -> Risk Posture factors, end to end.

Defender and CrowdStrike over real HTTP against strict vendor mocks (tests/vendor_mock.py: an
unexpected path, query param or body key fails the request), Broadcom CMDB against
tests/ca_sdm_mock.py; the real sync runner, a real SQLAlchemy session and the real
Risk Posture telemetry scorer.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-asset-fields")

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers.broadcom_cmdb import BroadcomCmdbAdapter
from grc.modules.connectors.providers.crowdstrike import CrowdStrikeAdapter
from grc.modules.connectors.providers.defender import DefenderAdapter
from grc.modules.connectors.registry import AssetField, PROVIDER_REGISTRY
from grc.modules.risk_posture import telemetry as tel
from grc.services.connector_asset import reported_by, score_value

from tests import ca_sdm_mock as sdm_mock
from tests.vendor_mock import VendorMock

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _conn(provider, category, cid=7):
    return SimpleNamespace(id=cid, tenant_id=1, category=category, integration_type=provider,
                           provider_config={}, last_sync_at=None)


# ─── Defender ─────────────────────────────────────────────────────────

MACHINES = [
    {"id": "m1", "computerDnsName": "ws1.bank.local", "lastIpAddress": "10.0.0.1", "osPlatform": "Windows11",
     "osVersion": "10.0.22631", "healthStatus": "Active", "lastSeen": NOW, "riskScore": "High",
     "exposureLevel": "Medium", "defenderAvStatus": "Disabled", "onboardingStatus": "Onboarded",
     "rbacGroupName": "Finance", "machineTags": ["pci"], "deviceValue": "High",
     "ipAddresses": [{"ipAddress": "10.0.0.1", "macAddress": "00155D010203", "type": "Ethernet"}]},
    {"id": "m2", "computerDnsName": "ws2.bank.local", "lastIpAddress": "10.0.0.2", "osPlatform": "Windows10",
     "healthStatus": "Active", "lastSeen": NOW, "riskScore": "SomethingNew", "ipAddresses": []},
]


@pytest.fixture()
def mde(monkeypatch):
    def token(r):
        return {"token_type": "Bearer", "expires_in": 3599, "access_token": "tok1"}

    def auth(r):
        return r.headers.get("authorization") == "Bearer tok1"

    m = VendorMock("login.microsoftonline.com", "api.securitycenter.microsoft.com")
    m.route("POST", "/ten-1/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "client_id": None, "client_secret": None,
                  "scope": "https://api.securitycenter.microsoft.com/.default"}, reply=token)
    odata = {"$top", "$filter", "$orderby"}
    m.route("GET", "/api/alerts", auth=auth, query=odata, reply=lambda r: {"value": []})
    m.route("GET", "/api/machines", auth=auth, query=odata, reply=lambda r: {"value": MACHINES})
    m.route("GET", "/api/machineactions", auth=auth, query=odata, required={"$filter"}, reply=lambda r: {"value": []})
    m.start(monkeypatch)
    yield m
    m.stop()


def _defender():
    return DefenderAdapter(console_url=None, credentials={"client_id": "app-1", "client_secret": "s"},
                           config={"tenant_id": "ten-1"})


def test_defender_devices_land_on_assets_with_vendor_fields(mde, db):
    # ws1 already known from the agent: its OS / MAC must not be overwritten
    known = ITAsset(tenant_id=1, name="WS1", asset_type="workstation", host_name="ws1.bank.local",
                    os_version="Windows 11 23H2 (agent)", primary_mac=None)
    db.add(known)
    db.commit()

    res = sync_runner._dispatch_sync(_defender(), _conn("defender", "edr"), db)
    assert res.success, res.errors
    assert res.details["assets"] == {"devices": 2, "created": 1, "updated": 1}
    assert db.query(ITAsset).count() == 2

    db.refresh(known)
    sec = known.platform_properties["connector_defender"]
    assert (sec["status"], sec["source"], sec["label"], sec["category"], sec["record_id"]) == (
        "discovered", "connector", "Microsoft Defender for Endpoint", "edr", "m1")
    assert sec["data"]["risk_score"] == "High" and sec["data"]["av_status"] == "Disabled"
    assert sec["data"]["health"] == "Active"
    assert "device_group" not in sec["data"] and "tags" not in sec["data"]   # owner rule 2026-12-22: risk fields only
    assert (sec["agent_status"], sec["isolated"]) == ("online", False)
    assert "ipAddresses" not in sec["data"]                          # only registered fields, never the whole record
    assert known.os_version == "Windows 11 23H2 (agent)"            # agent value wins
    assert known.primary_mac == "00:15:5d:01:02:03"                # empty column filled, in the agent's MAC form
    assert reported_by(known)[0]["provider"] == "defender"

    new = db.query(ITAsset).filter(ITAsset.host_name == "ws2.bank.local").one()
    assert new.origin_source == "connector" and new.last_seen_source == "edr:defender"
    made = db.query(AuditLog).filter(AuditLog.resource_id == new.id).all()
    assert [r.changes["detail"] for r in made] == ["Asset created from Microsoft Defender for Endpoint"]
    assert made[0].changes["source"] == "connector"

    # a second sync updates in place: no duplicates, no second "created"
    sync_runner._dispatch_sync(_defender(), _conn("defender", "edr"), db)
    assert db.query(ITAsset).count() == 2
    assert sum(1 for r in db.query(AuditLog).all() if r.changes["detail"].startswith("Asset created")) == 1


def test_defender_fields_become_risk_posture_factors(mde, db):
    sync_runner._dispatch_sync(_defender(), _conn("defender", "edr"), db)
    cat = tel.catalog()
    assert "defender__risk_score" in cat["edr"]["factors"] and "defender__device_group" not in cat["edr"]["factors"]
    cfg = tel.default_config(cat)
    idx = {"now": datetime.utcnow(), "by_asset": {}}

    ws1 = db.query(ITAsset).filter(ITAsset.host_name == "ws1.bank.local").one()
    t = tel.asset_telemetry(ws1, idx, cfg, cat=cat)
    by = {f["factor"]: f for f in t["factors"]}
    assert (by["defender__risk_score"]["state"], by["defender__risk_score"]["score"], by["defender__risk_score"]["value"]) == (
        "measured", 1.0, "High")
    assert by["defender__exposure_level"]["score"] == 0.5 and by["defender__av_status"]["score"] == 1.0
    assert by["defender__onboarding"]["score"] == 0.0              # measured and healthy
    assert t["score"] > 0 and t["known"]
    assert not any(f["factor"].startswith("crowdstrike__") for f in t["factors"])   # only connectors that report it

    ws2 = db.query(ITAsset).filter(ITAsset.host_name == "ws2.bank.local").one()
    by2 = {f["factor"]: f for f in tel.asset_telemetry(ws2, idx, cfg, cat=cat)["factors"]}
    assert by2["defender__risk_score"]["state"] == "not_measured"   # an unknown vendor value never scores

    # the tenant gives a connector field its share / switches one off like any built-in check
    off = tel.validate_config({"version": 2, "categories": {"edr": {"sources": {"defender": {"items": {
        "defender__risk_score": {"enabled": False, "share": 30}, "defender__av_status": {"share": 80}, "detections": {"share": 20}}}}}}}, cat)
    by3 = {f["factor"]: f for f in tel.asset_telemetry(ws1, idx, off, cat=cat)["factors"]}
    assert by3["defender__risk_score"]["enabled"] is False and by3["defender__av_status"]["share"] == 80
    with pytest.raises(ValueError, match="unknown"):
        tel.validate_config({"version": 2, "categories": {"edr": {"sources": {"defender": {"items": {"defender__nope": {"share": 1}}}}}}}, cat)


def test_stale_connector_section_is_shown_not_counted(db):
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    a = ITAsset(tenant_id=1, name="x", asset_type="workstation", platform_properties={
        "connector_defender": {"status": "discovered", "provider": "defender", "last_seen": old,
                               "data": {"risk_score": "High"}}})
    cat = tel.catalog()
    t = tel.asset_telemetry(a, {"now": datetime.utcnow(), "by_asset": {}}, tel.default_config(cat), cat=cat)
    row = next(f for f in t["factors"] if f["factor"] == "defender__risk_score")
    assert row["state"] == "stale" and t["score"] == 0


# ─── CrowdStrike: nested vendor paths ─────────────────────────────────

HOSTS = {
    "d1": {"device_id": "d1", "hostname": "srv01", "local_ip": "10.1.0.1", "mac_address": "00-50-56-aa-bb-01",
           "serial_number": "SN1", "os_version": "Windows Server 2022", "last_seen": NOW, "status": "normal",
           "reduced_functionality_mode": "yes", "product_type_desc": "Server", "system_manufacturer": "Dell Inc.",
           "system_product_name": "PowerEdge R650", "machine_domain": "bank.local", "agent_version": "7.10.1",
           "device_policies": {"prevention": {"policy_id": "p1", "applied": False},
                               "sensor_update": {"policy_id": "s1", "applied": True}},
           "last_login_user": "alice"},
}


@pytest.fixture()
def cs(monkeypatch):
    def auth(r):
        return r.headers.get("authorization") == "Bearer t"

    m = VendorMock("api.crowdstrike.com")
    m.route("POST", "/oauth2/token", form={"client_id": None, "client_secret": None},
            reply=lambda r: (201, {"access_token": "t", "token_type": "bearer", "expires_in": 1799}))
    m.route("GET", "/alerts/queries/alerts/v2", auth=auth, query={"offset", "sort", "filter", "after"},
            required={"limit"}, reply=lambda r: {"meta": {"pagination": {"total": 0}}, "resources": []})
    m.route("GET", "/devices/queries/devices-scroll/v1", auth=auth, query={"limit", "offset", "sort", "filter"},
            reply=lambda r: {"meta": {"pagination": {"offset": "end", "total": len(HOSTS)}}, "resources": list(HOSTS)})
    m.route("POST", "/devices/entities/devices/v2", auth=auth, json={"ids"},
            reply=lambda r: {"resources": [HOSTS[i] for i in r.json["ids"]]})
    m.start(monkeypatch)
    yield m
    m.stop()


def test_crowdstrike_nested_policy_fields_score_and_fill_hardware(cs, db):
    adapter = CrowdStrikeAdapter(console_url=None, credentials={"client_id": "c", "client_secret": "s"})
    res = sync_runner._dispatch_sync(adapter, _conn("crowdstrike", "edr"), db)
    assert res.success, res.errors
    a = db.query(ITAsset).one()
    d = a.platform_properties["connector_crowdstrike"]["data"]
    assert (d["prevention_applied"], d["rfm"]) == (False, "yes")
    assert "product_type" not in d and "domain" not in d                     # asset details come from CAIVA's own scans
    assert "last_login_user" not in str(d)                                    # personal data is not kept
    assert (a.manufacturer, a.model, a.serial_number) == (None, None, "SN1")   # serial = identity; maker/model from scans
    cat = tel.catalog()
    by = {f["factor"]: f for f in tel.asset_telemetry(a, {"now": datetime.utcnow(), "by_asset": {}},
                                                     tel.default_config(cat), cat=cat)["factors"]}
    assert by["crowdstrike__prevention_applied"]["score"] == 1.0 and by["crowdstrike__rfm"]["score"] == 1.0
    assert by["crowdstrike__sensor_update_applied"]["score"] == 0.0


# ─── Broadcom CMDB: kept beside the push-back marker ──────────────────

@pytest.fixture()
def sdm(monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", "127.0.0.1")
    srv, state, url = sdm_mock.serve()
    yield state, url
    srv.shutdown()


def test_cmdb_writes_its_section_and_keeps_the_marker(sdm, db):
    state, url = sdm
    state.add("nr", {"delete_flag": 0, "is_ci": 1, "name": "DB-PROD-01", "system_name": "dbprod01",
                     "serial_number": "SN-123", "class": {"@COMMON_NAME": "Server"},
                     "status": {"@COMMON_NAME": "Active"}, "family": {"@COMMON_NAME": "Hardware.Server"}})
    adapter = BroadcomCmdbAdapter(console_url=url, credentials={"username": sdm_mock.USER, "password": sdm_mock.PASSWORD},
                                  config={})
    res = sync_runner._dispatch_sync(adapter, _conn("broadcom_cmdb", "cmdb"), db)
    assert res.success, res.errors
    a = db.query(ITAsset).one()
    assert a.platform_properties["cmdb"]["broadcom_cmdb"]["ci_type"] == "Server"      # push-back marker unchanged
    sec = a.platform_properties["connector_broadcom_cmdb"]
    assert sec["category"] == "cmdb" and "family" not in sec["data"]          # only Risk Posture fields are kept
    assert [r.changes["detail"] for r in db.query(AuditLog).all()] == ["Asset created from Broadcom CMDB"]


# ─── Field scoring rules ──────────────────────────────────────────────

def test_score_value_rules():
    enum = AssetField("x", "X", "x", "enum", score={"high": 1.0, "low": 0.2})
    assert (score_value(enum, "HIGH"), score_value(enum, "unknown"), score_value(enum, None)) == (1.0, None, None)
    num = AssetField("n", "N", "n", "number", score={"lo": 0, "hi": 10})
    assert (score_value(num, 5), score_value(num, 50), score_value(num, -1), score_value(num, "x")) == (0.5, 1.0, 0.0, None)
    date = AssetField("d", "D", "d", "date", score={"past": 0.5})
    assert (score_value(date, "2001-01-01"), score_value(date, "2999-01-01T00:00:00Z"), score_value(date, "31/12/2020")) == (
        0.5, 0.0, None)
    flag = AssetField("b", "B", "b", "bool", score={"false": 1.0, "true": 0.0})
    assert (score_value(flag, False), score_value(flag, True)) == (1.0, 0.0)


def test_every_registered_field_is_well_formed():
    """Catalogue guard: unique keys, known types, scores in 0..1 and weights in 0..100 for every connector."""
    for p in PROVIDER_REGISTRY.values():
        keys = [f.key for f in p.asset_fields]
        assert len(keys) == len(set(keys)), p.provider
        for f in p.asset_fields:
            assert f.type in {"text", "enum", "bool", "number", "date", "list"}, (p.provider, f.key)
            assert 0 <= f.weight <= 100, (p.provider, f.key)
            if f.score and f.type == "number":
                assert {"lo", "hi"} <= set(f.score), (p.provider, f.key)
            elif f.score and f.type == "date":  # {"past": r}, {"past": r, "days": n} or {"older_than_days": n}
                assert set(f.score) <= {"past", "days"} or set(f.score) == {"older_than_days"}, (p.provider, f.key)
                assert 0 <= f.score.get("past", 0) <= 1 and f.score.get("days", 0) >= 0, (p.provider, f.key)
                assert int(f.score.get("older_than_days", 1)) > 0, (p.provider, f.key)
            elif f.score:
                assert all(0 <= v <= 1 for v in f.score.values()), (p.provider, f.key)
                assert all(k == k.lower() for k in f.score), (p.provider, f.key)
            if f.column:
                assert hasattr(ITAsset, f.column), (p.provider, f.key)
    edr = [p.provider for p in PROVIDER_REGISTRY.values() if p.category == "edr"]
    assert edr and all(PROVIDER_REGISTRY[k].asset_fields for k in edr)       # every EDR keeps vendor fields


# ─── Inventory counts + filters ───────────────────────────────────────

def test_reported_by_facets_and_field_filter(mde, monkeypatch):
    from grc.models import IntegrationConnection
    from grc.services.connector_asset import facet_counts, field_equals, section_present
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__, IntegrationConnection.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add(IntegrationConnection(tenant_id=1, integration_type="defender", category="edr", connection_name="MDE",
                                console_url="https://api.securitycenter.microsoft.com"))
    s.add(ITAsset(tenant_id=1, name="printer", asset_type="device"))      # reported by nothing
    s.commit()
    sync_runner._dispatch_sync(_defender(), _conn("defender", "edr"), s)

    f = facet_counts(s, [1])
    assert f["reported_by"] == {"defender": {"label": "Microsoft Defender for Endpoint", "category": "edr", "count": 2}}
    assert f["connector_fields"]["defender.risk_score"]["values"] == {"High": 1, "SomethingNew": 1}
    assert f["connector_fields"]["defender.health"]["values"] == {"Active": 2}
    assert s.query(ITAsset).filter(section_present("defender")).count() == 2
    hits = s.query(ITAsset).filter(field_equals("defender", "risk_score", "High")).all()
    assert [a.host_name for a in hits] == ["ws1.bank.local"]
    s.close()


# ─── Which asset a device belongs to (shapes seen on prod) ─────────────

def _ident(**kw):
    base = dict(serial_number=None, mac_address=None, fqdn=None, host_name=None, ip_address=None, name=None)
    return SimpleNamespace(**{**base, **kw})


def test_matcher_rules_for_real_world_host_identities(db):
    from grc.modules.connectors.sync_runner import _match_ci_asset as match
    old, new = datetime(2026, 1, 1), datetime(2026, 12, 1)
    agent = ITAsset(tenant_id=1, name="DESKTOP-CE3EFJB", asset_type="workstation", host_name="desktop-ce3efjb",
                    primary_mac="00:15:5d:01:02:03", ip_address="192.168.1.6", last_seen_at=new)
    stale_dup = ITAsset(tenant_id=1, name="DESKTOP-CE3EFJB", asset_type="workstation", host_name="desktop-ce3efjb",
                        ip_address="192.168.1.6", last_seen_at=old)
    nat_peer = ITAsset(tenant_id=1, name="printer", asset_type="device", ip_address="192.168.1.6")
    twin_a = ITAsset(tenant_id=1, name="ws9 a", asset_type="workstation", host_name="ws9.a.local")
    twin_b = ITAsset(tenant_id=1, name="ws9 b", asset_type="workstation", host_name="ws9.b.local")
    srv = ITAsset(tenant_id=1, name="db", asset_type="server", host_name="dbprod01.bank.local", ip_address="10.0.0.5")
    other_tenant = ITAsset(tenant_id=2, name="x", asset_type="server", host_name="srv77")
    db.add_all([agent, stale_dup, nat_peer, twin_a, twin_b, srv, other_tenant])
    db.commit()

    # Defender: full DNS name + MAC without separators -> the agent's short-named host, newest duplicate
    assert match(db, 1, _ident(host_name="desktop-ce3efjb.corp.local", fqdn="desktop-ce3efjb.corp.local")) is agent
    assert match(db, 1, _ident(mac_address="00155D010203")) is agent
    assert match(db, 1, _ident(mac_address="00-15-5D-01-02-03")) is agent
    assert match(db, 1, _ident(mac_address="00:00:00:00:00:00")) is None      # null MAC is no identity
    # CMDB short name -> the one host stored with a full name
    assert match(db, 1, _ident(host_name="dbprod01")) is srv
    # a short name two domains share is ambiguous -> no match (a new asset, never the wrong one)
    assert match(db, 1, _ident(host_name="ws9")) is None
    assert match(db, 1, _ident(host_name="ws9.c.local")) is None
    # an IP several assets share identifies none of them; a unique IP still matches
    assert match(db, 1, _ident(ip_address="192.168.1.6")) is None
    assert match(db, 1, _ident(ip_address="10.0.0.5")) is srv
    # LIKE wildcards in a host name are literal
    assert match(db, 1, _ident(host_name="ws_")) is None
    # never across tenants
    assert match(db, 1, _ident(host_name="srv77")) is None


def test_last_seen_is_the_devices_own_contact_time_not_the_sync_time(db):
    from grc.modules.connectors.registry import get_provider_meta
    from grc.services.connector_asset import upsert_reported_asset
    meta = get_provider_meta("defender")
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)

    def sync(seen, **ident):
        return upsert_reported_asset(db, tenant_id=1, meta=meta, connection_id=7, record_id="d1",
                                     identity={"host_name": "pc-off", **ident}, columns={}, raw={}, last_seen=seen)[0]

    # an off PC: Defender last heard from it yesterday, so it must not look seen at sync time
    a = sync(yesterday.isoformat().replace("+00:00", "Z"))
    assert abs((a.last_seen_at - yesterday.replace(tzinfo=None)).total_seconds()) < 1
    assert a.last_seen_source == "edr:defender"
    # the connector corrects its own earlier stamp (old rows were stamped with the sync time)
    a.last_seen_at = datetime.utcnow()
    assert sync(yesterday).last_seen_at < datetime.utcnow() - timedelta(hours=23)
    # a fresher agent time is kept
    a.last_seen_at, a.last_seen_source = datetime.utcnow(), "agent"
    assert sync(yesterday).last_seen_source == "agent"
    # no vendor time: the sync time; a vendor time in the future is capped at now
    b = sync(None, host_name="pc-2")
    assert b.last_seen_at > datetime.utcnow() - timedelta(minutes=1)
    assert sync(datetime.now(timezone.utc) + timedelta(days=3), host_name="pc-2").last_seen_at <= datetime.utcnow()


def test_connector_host_lands_in_the_same_shape_as_an_agent_host(db):
    """Owner rule: agent, agentless and connector may read differently, the asset must look the same."""
    from grc.modules.connectors.registry import get_provider_meta
    from grc.services.connector_asset import upsert_reported_asset
    meta = get_provider_meta("defender")
    raw = {"computerDnsName": "pc-a", "osPlatform": "Windows11", "version": "26H2", "osBuild": 26300}

    def sync(**ident):
        return upsert_reported_asset(db, tenant_id=1, meta=meta, connection_id=7, record_id="d1",
                                     identity={"host_name": "pc-a", **ident},
                                     columns={"os_version": "Windows11", "primary_mac": "90CCDF1CC690"}, raw=raw)[0]

    a = sync()
    # the Windows release (Defender's "version") is no longer kept (owner rule 2026-12-22): the build comes from scans
    assert (a.os_version, a.os_family, a.os_normalized, a.os_build) == ("Windows 11", "windows", "windows-11", None)
    assert a.primary_mac == "90:cc:df:1c:c6:90"
    # values this connector stored before it shaped them are corrected in place
    a.os_version, a.primary_mac = "Windows11", "90CCDF1CC690"
    a = sync()
    assert (a.os_version, a.primary_mac) == ("Windows 11", "90:cc:df:1c:c6:90")
    # an OS the agent detected is never replaced
    b = ITAsset(tenant_id=1, name="pc-b", asset_type="workstation", host_name="pc-b",
                os_version="Microsoft Windows 11 Pro", os_family="windows", os_normalized="windows-11-24H2")
    db.add(b)
    db.commit()
    upsert_reported_asset(db, tenant_id=1, meta=meta, connection_id=7, record_id="d2", identity={"host_name": "pc-b"},
                          columns={"os_version": "Windows11"}, raw=raw)
    assert (b.os_version, b.os_normalized) == ("Microsoft Windows 11 Pro", "windows-11-24H2")
