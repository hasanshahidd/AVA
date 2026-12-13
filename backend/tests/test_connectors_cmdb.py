"""Offline tests for the CMDB (CI import) connectors. Every HTTP call is faked
(tests/_connector_fakes.FakeHTTP) with the vendor's documented response shape.

Per connector: registered non-beta, test_connection success + failure, a
two-page fetch_cis mapped into ConfigurationItem, and a 401 that surfaces as a
clean error without the secret. One end-to-end run pushes Device42 CIs through
sync_runner._dispatch_sync onto a real SQLAlchemy session.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import (
    bmc_helix_cmdb, device42, freshservice_assets, glpi, lansweeper, servicenow_cmdb, snipeit,
)
from grc.modules.connectors.registry import ProviderMeta

from tests._connector_fakes import FakeHTTP, FakeResp

SECRET = "s3cr3t-value"
URL = "https://cmdb.example.com"


@pytest.fixture()
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def _adapter(mod, creds, cfg=None, url=URL):
    return mod.META.adapter_cls(console_url=url, credentials=creds, config=cfg or {})


def _pages(pages, key=None):
    """Callable route returning successive pages (a list wrapped in `key`)."""
    it = iter(pages)

    def route(method, url, kw):
        rows = next(it)
        return FakeResp(json={key: rows} if key else rows)
    return route


@pytest.mark.parametrize("mod", [servicenow_cmdb, bmc_helix_cmdb, device42, lansweeper, glpi, snipeit,
                                 freshservice_assets])
def test_registered_as_real_cmdb_connector(mod):
    meta: ProviderMeta = mod.META
    assert meta.category == "cmdb" and meta.beta is False and not meta.internal and meta.docs_url
    for f in meta.fields:
        if f.kind == "password":
            assert f.is_credential
        if f.key in ("console_url", "site_id", "ci_table", "ci_query", "ci_form", "ci_filter"):
            assert not f.is_credential


def test_bad_url_is_rejected_cleanly():
    r = _adapter(snipeit, {"api_token": SECRET}, url="ftp://cmdb").test_connection()
    assert not r.success and "http(s)" in r.message


# ── ServiceNow CMDB ──────────────────────────────────────────────────

SN_CREDS = {"username": "svc", "password": SECRET}


def test_servicenow_cmdb_connection(fake):
    fake.add("GET", "/api/now/table/cmdb_ci_computer", headers={"X-Total-Count": "42"}, json={"result": [{}]})
    r = _adapter(servicenow_cmdb, SN_CREDS).test_connection()
    assert r.success and r.details["total_records"] == "42"
    _, kw = fake.last("GET")
    assert kw["auth"] == ("svc", SECRET) and kw["verify"] is True


def test_servicenow_cmdb_fetch_two_pages(fake, monkeypatch):
    monkeypatch.setattr(servicenow_cmdb, "_PAGE", 1)
    row = {"sys_id": "abc", "name": "web01", "host_name": "web01", "fqdn": "web01.corp.local",
           "ip_address": "10.0.0.10", "mac_address": "00:11:22:33:44:55", "serial_number": "SN1",
           "manufacturer": "Dell Inc.", "model_id": "PowerEdge R650", "os": "Linux Red Hat",
           "os_version": "9.2", "location": "London DC1", "operational_status": "Operational",
           "sys_class_name": "Linux Server"}
    fake.add("GET", "/api/now/table/cmdb_ci_computer", _pages([[row], [], []], "result"))
    cis = _adapter(servicenow_cmdb, SN_CREDS).fetch_cis()  # the install / relationship reports 404 here: noted
    assert len(cis) == 1
    ci = cis[0]
    assert (ci.source_id, ci.name, ci.fqdn, ci.ip_address, ci.mac_address, ci.serial_number) == \
        ("abc", "web01", "web01.corp.local", "10.0.0.10", "00:11:22:33:44:55", "SN1")
    assert (ci.manufacturer, ci.model, ci.os_name, ci.location, ci.status, ci.ci_type) == \
        ("Dell Inc.", "PowerEdge R650", "Linux Red Hat 9.2", "London DC1", "Operational", "Linux Server")
    _, kw = fake.last("GET", "cmdb_ci_computer")
    p = kw["params"]
    assert p["sysparm_query"] == "operational_status=1" and p["sysparm_offset"] == "1"
    assert p["sysparm_display_value"] == "true"


def test_servicenow_cmdb_401(fake):
    fake.add("GET", "/api/now/table/", status=401, json={"error": {"message": "User Not Authenticated"}})
    assert not _adapter(servicenow_cmdb, SN_CREDS).test_connection().success
    with pytest.raises(RuntimeError) as ei:
        _adapter(servicenow_cmdb, SN_CREDS).fetch_cis()
    assert "authentication rejected (401)" in str(ei.value) and SECRET not in str(ei.value)


# ── BMC Helix CMDB ───────────────────────────────────────────────────

BMC_CREDS = {"username": "svc", "password": SECRET}


def _bmc_login(fake, status=200):
    fake.add("POST", "/api/jwt/login", status=status, text="TOKEN123" if status == 200 else "ERROR (623): Authentication failed")
    fake.add("POST", "/api/jwt/logout", status=204, text="")


def test_bmc_helix_cmdb_connection_and_logout(fake):
    _bmc_login(fake)
    fake.add("GET", "/api/arsys/v1/entry/BMC.CORE:BMC_ComputerSystem", json={"entries": []})
    r = _adapter(bmc_helix_cmdb, BMC_CREDS).test_connection()
    assert r.success, r.message
    _, kw = fake.last("GET")
    assert kw["headers"]["Authorization"] == "AR-JWT TOKEN123"
    assert "'DatasetId' = \"BMC.ASSET\"" in kw["params"]["q"]
    fake.last("POST", "/api/jwt/logout")  # token released


def test_bmc_helix_cmdb_fetch_two_pages(fake, monkeypatch):
    monkeypatch.setattr(bmc_helix_cmdb, "_PAGE", 1)
    _bmc_login(fake)
    vals = {"InstanceId": "OI-1", "Name": "dbprod01", "HostName": "dbprod01", "Domain": "corp.local",
            "SerialNumber": "SN-9", "ManufacturerName": "HPE", "Model": "ProLiant DL380",
            "ClassId": "BMC_COMPUTERSYSTEM", "AssetLifecycleStatus": "Deployed", "Site": "Frankfurt"}
    fake.add("GET", "/api/arsys/v1/entry/BMC.CORE:BMC_ComputerSystem",
             _pages([{"entries": [{"values": vals}]}, {"entries": []}]))
    fake.add("GET", "/api/arsys/v1/entry/", json={"entries": []})  # no relationships
    cis = _adapter(bmc_helix_cmdb, BMC_CREDS).fetch_cis()
    assert len(cis) == 1
    ci = cis[0]
    assert (ci.source_id, ci.host_name, ci.fqdn, ci.serial_number, ci.manufacturer, ci.model) == \
        ("OI-1", "dbprod01", "dbprod01.corp.local", "SN-9", "HPE", "ProLiant DL380")
    assert (ci.status, ci.location, ci.ci_type) == ("Deployed", "Frankfurt", "BMC_COMPUTERSYSTEM")
    assert fake.last("GET", "BMC_ComputerSystem")[1]["params"]["offset"] == "1"


def test_bmc_helix_cmdb_login_rejected(fake):
    _bmc_login(fake, status=401)
    r = _adapter(bmc_helix_cmdb, BMC_CREDS).test_connection()
    assert not r.success and "login failed (401)" in r.message and SECRET not in r.message


# ── Device42 ─────────────────────────────────────────────────────────

D42_CREDS = {"username": "api", "password": SECRET}
D42_DEVICE = {"device_id": 17, "name": "esx01.corp.local", "serial_no": "SN-D42", "hw_model": "UCS B200",
              "manufacturer": "Cisco", "os": "VMware ESXi", "osver": "8.0", "type": "physical",
              "service_level": "Production", "building": "DC North", "in_service": True, "customer": "Treasury",
              "ip_addresses": [{"ip": "10.1.1.5", "label": "mgmt"}], "mac_addresses": [{"mac": "aa:bb:cc:dd:ee:01"}]}


def _d42_route(devices, per_call):
    def route(method, url, kw):
        off, lim = kw["params"]["offset"], kw["params"]["limit"]
        return FakeResp(json={"Devices": devices[off:off + min(lim, per_call)], "total_count": len(devices),
                              "offset": off, "limit": lim})
    return route


def test_device42_connection(fake):
    fake.add("GET", "/api/1.0/devices/all/", _d42_route([D42_DEVICE], 1))
    r = _adapter(device42, D42_CREDS).test_connection()
    assert r.success and r.details["total_records"] == 1


def test_device42_fetch_two_pages(fake):
    other = {"device_id": 18, "name": "app02", "ip_addresses": [], "mac_addresses": []}
    fake.add("GET", "/api/1.0/devices/all/", _d42_route([D42_DEVICE, other], 1))  # server returns 1 per page
    cis = _adapter(device42, D42_CREDS).fetch_cis()
    assert [c.source_id for c in cis] == ["17", "18"]
    ci = cis[0]
    assert (ci.ip_address, ci.mac_address, ci.serial_number, ci.manufacturer, ci.model, ci.os_name) == \
        ("10.1.1.5", "aa:bb:cc:dd:ee:01", "SN-D42", "Cisco", "UCS B200", "VMware ESXi 8.0")
    assert (ci.fqdn, ci.status, ci.location, ci.ci_type) == ("esx01.corp.local", "in service", "DC North", "physical")
    assert (ci.owner, ci.environment, ci.criticality) == ("Treasury", "Production", None)
    assert cis[1].ip_address is None and cis[1].fqdn is None


def test_device42_401(fake):
    fake.add("GET", "/api/1.0/devices/all/", status=401, text="Unauthorized")
    assert not _adapter(device42, D42_CREDS).test_connection().success
    with pytest.raises(RuntimeError, match="authentication rejected") as ei:
        _adapter(device42, D42_CREDS).fetch_cis()
    assert SECRET not in str(ei.value)


# ── Lansweeper ───────────────────────────────────────────────────────

LS_CREDS = {"api_token": SECRET}
LS_CFG = {"site_id": "site-1"}


def test_lansweeper_connection(fake):
    fake.add("POST", "api.lansweeper.com", json={"data": {"authorizedSites": {"sites": [{"id": "site-1", "name": "HQ"}]}}})
    r = _adapter(lansweeper, LS_CREDS, LS_CFG, url="").test_connection()
    assert r.success, r.message
    url, kw = fake.last("POST")
    assert url == "https://api.lansweeper.com/api/v2/graphql" and kw["headers"]["Authorization"] == f"Token {SECRET}"


def test_lansweeper_connection_wrong_site(fake):
    fake.add("POST", "/graphql", json={"data": {"authorizedSites": {"sites": [{"id": "other"}]}}})
    r = _adapter(lansweeper, LS_CREDS, LS_CFG, url="").test_connection()
    assert not r.success and "no access to site" in r.message


def test_lansweeper_fetch_cursor_pages(fake):
    item = {"key": "k-1", "assetBasicInfo": {"name": "LAPTOP-7", "type": "Windows", "ipAddress": "10.2.0.7",
                                             "mac": "00:AA:BB:CC:DD:EE", "fqdn": "laptop-7.corp.local"},
            "assetCustom": {"serialNumber": "5CG123", "manufacturer": "HP", "model": "EliteBook 840",
                            "location": "Floor 2", "stateName": "Active"},
            "operatingSystem": {"caption": "Microsoft Windows 11 Enterprise"}}
    pages = iter([
        {"total": 2, "pagination": {"next": "CUR2"}, "items": [item]},
        {"total": 2, "pagination": {"next": None}, "items": [{"key": "k-2", "assetBasicInfo": {"name": "srv9"}}]},
    ])
    base = '"assetBasicInfo.name"'  # only the base request asks it; the further requests come back empty here
    fake.add("POST", "/graphql", lambda m, u, kw: FakeResp(json={"data": {"site": {"assetResources": next(pages)
             if base in kw["json"]["query"] else {"items": []}}}}))
    cis = _adapter(lansweeper, LS_CREDS, LS_CFG, url="").fetch_cis()
    assert [c.source_id for c in cis] == ["k-1", "k-2"]
    ci = cis[0]
    assert (ci.name, ci.ip_address, ci.mac_address, ci.fqdn, ci.serial_number, ci.manufacturer, ci.model) == \
        ("LAPTOP-7", "10.2.0.7", "00:AA:BB:CC:DD:EE", "laptop-7.corp.local", "5CG123", "HP", "EliteBook 840")
    assert (ci.os_name, ci.location, ci.status, ci.ci_type) == \
        ("Microsoft Windows 11 Enterprise", "Floor 2", "Active", "Windows")
    first, second = [c[2]["json"]["query"] for c in fake.calls if base in c[2]["json"]["query"]]
    assert "page: FIRST" in first and 'page: NEXT, cursor: "CUR2"' in second and 'site(id: "site-1")' in first


def test_lansweeper_401_and_graphql_error(fake):
    fake.add("POST", "/graphql", status=401, json={"errors": [{"message": "Unauthorized"}]})
    with pytest.raises(RuntimeError, match="authentication rejected") as ei:
        _adapter(lansweeper, LS_CREDS, LS_CFG, url="").fetch_cis()
    assert SECRET not in str(ei.value)


# ── GLPI ─────────────────────────────────────────────────────────────

GLPI_CREDS = {"user_token": SECRET, "app_token": "APPTOK"}
GLPI_URL = "https://glpi.example.com/apirest.php"


def _glpi_session(fake, status=200):
    fake.add("GET", "/initSession", status=status,
             json={"session_token": "SESS"} if status == 200 else ["ERROR_GLPI_LOGIN_USER_TOKEN", "invalid user token"])
    fake.add("GET", "/killSession", json=True)


def test_glpi_connection(fake):
    _glpi_session(fake)
    fake.add("GET", "/Computer", status=206, json=[{"id": 1}], headers={"Content-Range": "0-0/250"})
    r = _adapter(glpi, GLPI_CREDS, url=GLPI_URL).test_connection()
    assert r.success and r.details["total_records"] == 250
    _, init_kw = fake.last("GET", "/initSession")
    assert init_kw["headers"]["Authorization"] == f"user_token {SECRET}" and init_kw["headers"]["App-Token"] == "APPTOK"
    _, kw = fake.last("GET", "/Computer")
    assert kw["headers"]["Session-Token"] == "SESS"
    fake.last("GET", "/killSession")


def test_glpi_fetch_two_pages(fake, monkeypatch):
    monkeypatch.setattr(glpi, "_PAGE", 1)
    _glpi_session(fake)
    pc = {"id": 5, "name": "PC-0042", "serial": "CZC123", "manufacturers_id": "Lenovo",
          "computermodels_id": "ThinkCentre M70q", "locations_id": "Paris > Floor 3",
          "states_id": "In use", "computertypes_id": "Desktop"}
    rows = iter([[pc], [{"id": 6, "name": "PC-0043", "serial": "", "manufacturers_id": 0}]])
    fake.add("GET", "/Computer", lambda m, u, kw: FakeResp(status=206, json=next(rows), headers={"Content-Range": "x/2"}))
    cis = _adapter(glpi, GLPI_CREDS, url=GLPI_URL).fetch_cis()
    assert [c.source_id for c in cis] == ["5", "6"]
    ci = cis[0]
    assert (ci.name, ci.serial_number, ci.manufacturer, ci.model, ci.location, ci.status, ci.ci_type) == \
        ("PC-0042", "CZC123", "Lenovo", "ThinkCentre M70q", "Paris > Floor 3", "In use", "Desktop")
    assert cis[1].serial_number is None and cis[1].manufacturer is None
    ranges = [kw["params"]["range"] for m, u, kw in fake.calls if "/Computer" in u]
    assert ranges == ["0-0", "1-1"]  # stopped at the Content-Range total
    fake.last("GET", "/killSession")


def test_glpi_bad_token(fake):
    _glpi_session(fake, status=401)
    r = _adapter(glpi, GLPI_CREDS, url=GLPI_URL).test_connection()
    assert not r.success and "authentication rejected (401)" in r.message and SECRET not in r.message


# ── Snipe-IT ─────────────────────────────────────────────────────────

SNIPE_CREDS = {"api_token": SECRET}
SNIPE_ROW = {"id": 31, "name": "LT-ACC-07", "asset_tag": "A0007", "serial": "PF3XYZ",
             "model": {"id": 2, "name": "ThinkPad T14"}, "manufacturer": {"id": 1, "name": "AT&amp;T Lenovo"},
             "category": {"id": 3, "name": "Laptops"}, "status_label": {"id": 1, "name": "Deployed", "status_meta": "deployed"},
             "location": {"id": 4, "name": "Head Office"}, "rtd_location": None,
             "custom_fields": {"MAC Address": {"field": "_snipeit_mac_address_1", "value": "a4:5e:60:00:00:01"},
                               "IP Address": {"field": "_snipeit_ip_2", "value": "10.9.0.7"}}}


def test_snipeit_connection(fake):
    fake.add("GET", "/api/v1/hardware", json={"total": 12, "rows": [SNIPE_ROW]})
    r = _adapter(snipeit, SNIPE_CREDS).test_connection()
    assert r.success and r.details["total_records"] == 12
    assert fake.last("GET")[1]["headers"]["Authorization"] == f"Bearer {SECRET}"


def test_snipeit_fetch_two_pages(fake):
    second = {"id": 32, "name": None, "asset_tag": "A0008", "serial": "Q1", "custom_fields": []}
    fake.add("GET", "/api/v1/hardware",
             lambda m, u, kw: FakeResp(json={"total": 2, "rows": [[SNIPE_ROW], [second]][kw["params"]["offset"]]}))
    cis = _adapter(snipeit, SNIPE_CREDS).fetch_cis()
    assert [c.source_id for c in cis] == ["31", "32"]
    ci = cis[0]
    assert (ci.name, ci.serial_number, ci.model, ci.manufacturer, ci.ci_type, ci.status, ci.location) == \
        ("LT-ACC-07", "PF3XYZ", "ThinkPad T14", "AT&T Lenovo", "Laptops", "Deployed", "Head Office")
    assert (ci.mac_address, ci.ip_address) == ("a4:5e:60:00:00:01", "10.9.0.7")
    assert cis[1].name == "A0008"


def test_snipeit_401_and_soft_error(fake):
    fake.add("GET", "/api/v1/hardware", status=401, json={"message": "Unauthenticated."})
    r = _adapter(snipeit, SNIPE_CREDS).test_connection()
    assert not r.success and "authentication rejected" in r.message and SECRET not in r.message


def test_snipeit_200_error_body(fake):
    fake.add("GET", "/api/v1/hardware", json={"status": "error", "messages": "Forbidden"})
    assert "Forbidden" in _adapter(snipeit, SNIPE_CREDS).test_connection().message


# ── Freshservice CMDB ────────────────────────────────────────────────

FS_CREDS = {"api_key": SECRET}


def test_freshservice_connection(fake):
    fake.add("GET", "/api/v2/assets", json={"assets": []})
    r = _adapter(freshservice_assets, FS_CREDS, url="https://acme.freshservice.com").test_connection()
    assert r.success
    _, kw = fake.last("GET")
    assert kw["auth"] == (SECRET, "X") and "include" not in kw["params"]


def test_freshservice_fetch_until_empty_page(fake):
    asset = {"id": 900, "display_id": 14, "name": "FS-LAPTOP-14", "asset_type_id": 21000123,
             "type_fields": {"hostname_21000123": "fs-laptop-14", "domain_21000123": "corp.local",
                             "serial_number_21000123": "SN-FS", "computer_ip_address_21000123": "10.3.3.3",
                             "mac_address_21000123": "11:22:33:44:55:66", "os_21000123": "Windows",
                             "os_version_21000123": "11", "asset_state_21000123": "In Use",
                             "vendor_21000123": 21000555}}
    fake.add("GET", "/api/v2/assets", _pages([[asset], [{"id": 901, "display_id": 15, "name": "Printer"}], []], "assets"))
    cis = _adapter(freshservice_assets, FS_CREDS, url="https://acme.freshservice.com").fetch_cis()
    assert [c.source_id for c in cis] == ["14", "15"]
    ci = cis[0]
    assert (ci.host_name, ci.fqdn, ci.serial_number, ci.ip_address, ci.mac_address, ci.os_name, ci.status) == \
        ("fs-laptop-14", "fs-laptop-14.corp.local", "SN-FS", "10.3.3.3", "11:22:33:44:55:66", "Windows 11", "In Use")
    assert ci.manufacturer is None  # numeric vendor reference is not guessed
    pages = [kw["params"]["page"] for m, u, kw in fake.calls if u.endswith("/api/v2/assets")]
    assert pages == [1, 2, 3] and fake.calls[0][2]["params"]["include"] == "type_fields"


def test_freshservice_401(fake):
    fake.add("GET", "/api/v2/assets", status=401, json={"code": "invalid_credentials"})
    with pytest.raises(RuntimeError, match="authentication rejected") as ei:
        _adapter(freshservice_assets, FS_CREDS, url="https://acme.freshservice.com").fetch_cis()
    assert SECRET not in str(ei.value)


# ── End-to-end: Device42 CIs → sync runner → ITAsset upsert ──────────

@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def test_device42_import_through_sync_runner(fake, db):
    existing = ITAsset(tenant_id=1, name="esx01", asset_type="server", serial_number="SN-D42")
    db.add(existing)
    db.commit()
    other = {"device_id": 18, "name": "app02", "ip_addresses": [{"ip": "10.1.1.9"}], "mac_addresses": []}
    fake.add("GET", "/api/1.0/devices/all/", _d42_route([D42_DEVICE, other], 500))
    conn = SimpleNamespace(id=1, tenant_id=1, category="cmdb", integration_type="device42",
                           provider_config={}, last_sync_at=None)

    res = sync_runner._dispatch_sync(_adapter(device42, D42_CREDS), conn, db)
    assert res.success, res.errors
    assert res.details["cmdb"] == {"fetched": 2, "created": 1, "updated": 1}
    db.refresh(existing)
    assert (existing.ip_address, existing.manufacturer, existing.model, existing.primary_mac) == \
        ("10.1.1.5", "Cisco", "UCS B200", "aa:bb:cc:dd:ee:01")
    assert existing.platform_properties["cmdb"]["device42"]["ci_id"] == "17"
    new = db.query(ITAsset).filter(ITAsset.host_name == "app02").one()
    assert new.ip_address == "10.1.1.9" and new.last_seen_source == "cmdb:device42"


def test_cmdb_fills_gaps_but_never_overwrites_what_the_agent_read(fake, db):
    """Owner rule: the same host reads the same whichever path filled it. The CMDB only fills empty columns on a
    host it did not create, writes MAC in the agent's form, and does not mark an old record 'seen now'."""
    from datetime import datetime
    seen = datetime(2026, 1, 2, 3, 4, 5)
    agent = ITAsset(tenant_id=1, name="esx01", asset_type="server", serial_number="SN-D42", ip_address="10.9.9.9",
                    origin_source="agent", last_seen_at=seen, last_seen_source="agent")
    db.add(agent)
    db.commit()
    fake.add("GET", "/api/1.0/devices/all/", _d42_route([D42_DEVICE], 500))
    conn = SimpleNamespace(id=1, tenant_id=1, category="cmdb", integration_type="device42",
                           provider_config={}, last_sync_at=None)
    assert sync_runner._dispatch_sync(_adapter(device42, D42_CREDS), conn, db).success
    db.refresh(agent)
    assert agent.ip_address == "10.9.9.9"                                   # the agent's value stays
    assert (agent.manufacturer, agent.primary_mac) == ("Cisco", "aa:bb:cc:dd:ee:01")  # gaps filled, agent form
    assert (agent.last_seen_at, agent.last_seen_source) == (seen, "agent")
