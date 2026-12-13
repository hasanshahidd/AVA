"""Ticketing connectors -> assets: the open tickets that name an asset (its CI / asset / object link) become a
summary on that asset (enrich only, never created), and a tool's own asset module (Halo assets, Jira Assets)
lands like CMDB CIs. Each adapter runs over real HTTP against a strict mock of its vendor API
(tests/vendor_mock.py: an unexpected path, query parameter or body key fails the request), through the real
sync runner on SQLite, and the scored fields are checked in the real Risk Posture telemetry scorer.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-ticketing-asset-fields")

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers.bmc_remedy import BmcRemedyAdapter
from grc.modules.connectors.providers.broadcom_service_desk import BroadcomServiceDeskAdapter
from grc.modules.connectors.providers.freshservice import FreshserviceAdapter
from grc.modules.connectors.providers.halo_itsm import HaloAdapter
from grc.modules.connectors.providers.jira_service_management import JiraServiceManagementAdapter
from grc.modules.connectors.providers.manageengine_sdp import ManageEngineSdpAdapter
from grc.modules.connectors.providers.servicenow import ServiceNowAdapter
from grc.modules.connectors.providers.topdesk import TopdeskAdapter
from grc.modules.connectors.providers.zendesk import ZendeskAdapter
from grc.modules.connectors.registry import get_provider_meta
from grc.modules.risk_posture import telemetry as tel
from grc.services import itsm_service

from tests.vendor_mock import VendorMock, basic, bearer, header

OPENED = "2026-11-01 08:00:00"


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    # the status pull-back is not under test here: it reads the Help Desk link tables
    monkeypatch.setattr(itsm_service, "sync_ticket_statuses", lambda db, conn: {"synced": 0})
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add_all([
        ITAsset(id=1, tenant_id=1, name="SRV01", host_name="srv01", serial_number="SN-1", ip_address="10.0.0.5",
                asset_type="server"),
        ITAsset(id=2, tenant_id=1, name="web", host_name="web", ip_address="10.0.0.7", asset_type="server"),
        ITAsset(id=3, tenant_id=2, name="SRV01", host_name="srv01", asset_type="server"),   # another tenant
    ])
    s.commit()
    yield s
    s.close()


def _conn(provider):
    return SimpleNamespace(id=9, tenant_id=1, category="ticketing", integration_type=provider,
                           provider_config={}, last_sync_at=None, connection_name=provider)


def _sec(db, asset_id, provider):
    a = db.get(ITAsset, asset_id)
    db.refresh(a)
    return (a.platform_properties or {}).get(f"connector_{provider}")


def _sync(adapter, provider, db):
    return sync_runner._dispatch_sync(adapter, _conn(provider), db)


def _factor(db, asset_id, key):
    cat = tel.catalog()
    t = tel.asset_telemetry(db.get(ITAsset, asset_id), {"now": datetime.utcnow(), "by_asset": {}},
                            tel.default_config(cat), cat=cat)
    return {f["factor"]: f for f in t["factors"]}[key]


# ─── ServiceNow: incident / change_request whole records + cmdb_ci identity + task_ci + task_sla (Table API) ───

def _dv(row):
    """A record as the Table API answers sysparm_display_value=all: every field {value, display_value}."""
    return {k: {"value": v, "display_value": {"1": "1 - Critical", "2": "2 - High"}.get(v, v) if k == "priority" else v}
            for k, v in row.items()}


SN_ROWS = {
    "incident": [
        {"sys_id": "t1", "number": "INC1", "priority": "1", "state": "2", "category": "hardware",
         "short_description": "Disk failing", "opened_at": OPENED, "cmdb_ci": "ci1", "caller_id": "u-1",
         "description": "free text that must never be kept", "u_business_impact": "Payments halted",
         "assignment_group": "Server Ops"},
        {"sys_id": "t2", "number": "INC2", "priority": "3", "state": "1", "category": "software",
         "short_description": "Slow", "opened_at": "2026-12-01 08:00:00", "cmdb_ci": "ci1"},
        {"sys_id": "t3", "number": "INC3", "priority": "2", "state": "2", "category": "network",
         "short_description": "Port down", "opened_at": OPENED, "cmdb_ci": "ci2"},
        {"sys_id": "t4", "number": "INC4", "priority": "1", "state": "1", "category": "hardware",
         "short_description": "Unknown box", "opened_at": OPENED, "cmdb_ci": "ci9"},
        {"sys_id": "t5", "number": "INC5", "priority": "4", "state": "1", "category": "inquiry",
         "short_description": "No CI at all", "opened_at": OPENED, "cmdb_ci": ""},
    ],
    "change_request": [
        {"sys_id": "c1", "number": "CHG1", "priority": "4", "state": "-1", "category": "Software",
         "short_description": "Patch", "opened_at": OPENED, "cmdb_ci": "ci1"},
    ],
}
SN_CIS = {"ci1": {"name": "srv01", "serial_number": "SN-1"}, "ci2": {"name": "web-01", "ip_address": "10.0.0.7"},
          "ci9": {"name": "not-in-inventory"}}


@pytest.fixture()
def sn(monkeypatch):
    m = VendorMock("bank.service-now.com")
    state = {"rows": SN_ROWS, "sla_status": 200}
    params = {"sysparm_query", "sysparm_display_value", "sysparm_exclude_reference_link", "sysparm_limit",
              "sysparm_offset"}

    def page(r, rows):
        off, lim = int(r.query["sysparm_offset"]), int(r.query["sysparm_limit"])
        return {"result": rows[off:off + lim]}

    def table(r):
        q, rows = r.query["sysparm_query"], state["rows"].get(r.match.group(1), [])
        assert r.query["sysparm_display_value"] == "all"
        assert "sysparm_fields" not in r.query                    # the whole record, custom fields included
        if q == "active=true^cmdb_ciISNOTEMPTY":                  # a ticket naming no CI is no asset's ticket
            rows = [x for x in rows if x["cmdb_ci"]]
        else:                                                     # tickets naming CIs only through task_ci
            assert q.startswith("active=true^sys_idIN"), q
            rows = [x for x in rows if x["sys_id"] in q.removeprefix("active=true^sys_idIN").split(",")]
        return page(r, [_dv(x) for x in rows])
    m.route("GET", r"/api/now/table/(incident|change_request)", auth=basic("svc", "pw"), required=params, reply=table)

    def task_ci(r):  # affected CIs: INC3 also affects srv01 (ci1)
        assert (r.query["sysparm_query"], r.query["sysparm_display_value"], r.query["sysparm_fields"]) == (
            "task.active=true", "false", "task,ci_item")
        return page(r, [{"task": "t3", "ci_item": "ci1"}] if state["rows"] else [])
    m.route("GET", "/api/now/table/task_ci", auth=basic("svc", "pw"), required=params | {"sysparm_fields"},
            reply=task_ci)

    def sla(r):  # Task SLA engine: INC1's resolution SLA is breached, INC3's is running
        assert r.query["sysparm_query"] == "task.active=true^active=true"
        if state["sla_status"] != 200:
            return state["sla_status"], {"error": {"message": "User Not Authorized"}}
        return page(r, [_dv({"sys_id": "s1", "task": "t1", "sla": "P1 resolution (4 hours)", "has_breached": "true",
                             "stage": "in_progress", "planned_end_time": "2026-11-01 12:00:00"}),
                        _dv({"sys_id": "s2", "task": "t3", "sla": "P2 resolution", "has_breached": "false",
                             "stage": "in_progress"})])
    m.route("GET", "/api/now/table/task_sla", auth=basic("svc", "pw"), required=params, reply=sla)

    def cis(r):
        assert r.query["sysparm_fields"] == "sys_id,name,serial_number,ip_address,mac_address,fqdn"
        ids = r.query["sysparm_query"].removeprefix("sys_idIN").split(",")
        return page(r, [{"sys_id": i, **SN_CIS[i]} for i in ids if i in SN_CIS])
    m.route("GET", "/api/now/table/cmdb_ci", auth=basic("svc", "pw"), required=params | {"sysparm_fields"}, reply=cis)
    m.start(monkeypatch)
    m.state = state
    yield m
    m.stop()


def _sn():
    return ServiceNowAdapter(console_url="https://bank.service-now.com", credentials={"username": "svc", "password": "pw"})


def test_servicenow_ticket_summary_lands_on_the_matched_assets_only(sn, db):
    res = _sync(_sn(), "servicenow", db)
    assert res.success and not res.errors, res.errors
    assert res.details["asset_tickets"] == {"tickets": 6, "matched": 2}   # INC3 names web-01 and (task_ci) srv01
    assert res.details["extra_reads"] == {"affected CIs (task_ci)": "1 rows", "task SLAs (task_sla)": "2 rows"}
    assert db.query(ITAsset).count() == 3                        # a ticket never creates an asset
    assert res.details["unmatched"] == {"tickets": 1}            # INC4 names ci9, in no inventory: counted

    sec = _sec(db, 1, "servicenow")
    d = sec["data"]
    assert (sec["category"], sec["record_id"], d["open_incidents"], d["open_changes"], d["highest_priority"]) == (
        "ticketing", "ci1", 3, 1, "critical")
    assert d["last_ticket"].startswith("2026-12-01") and d["oldest_open_days"] >= 30
    assert [t["number"] for t in d["tickets"]] == ["INC2", "INC1", "INC3", "CHG1"]   # newest first
    assert d["tickets"][1] == {"number": "INC1", "kind": "incident", "priority": "1", "state": "2", "category": "hardware",
                               "opened_at": "2026-11-01T08:00:00+00:00", "title": "Disk failing", "overdue": True}
    assert (d["open_critical"], d["open_high"], d["overdue_tickets"]) == (1, 1, 1)
    assert sec["all_fields"]["open_incidents"] == 3 and sec["all_fields"]["tickets.0.number"] == "INC2"
    # the whole ticket record lands in all_fields: custom u_ fields, display values, the task's SLAs, its CIs
    af = sec["all_fields"]
    assert af["tickets.1.fields.u_business_impact"] == "Payments halted"
    assert af["tickets.1.fields.priority"] == "1 - Critical" and af["tickets.1.fields.assignment_group"] == "Server Ops"
    assert af["tickets.1.fields.task_sla.0.has_breached"] == "true"
    assert af["tickets.1.fields.task_sla.0.planned_end_time"] == "2026-11-01 12:00:00"
    assert af["tickets.2.fields.affected_cis"] == ["web-01", "srv01"]
    assert "fields" not in d["tickets"][0]                                     # the card keeps the ticket lines
    assert "free text" not in json.dumps(sec) and "u-1" not in json.dumps(sec)   # no ticket text, no requester

    web = _sec(db, 2, "servicenow")["data"]
    assert (web["open_incidents"], web["open_changes"], web["highest_priority"]) == (1, 0, "high")
    assert (web["open_critical"], web["open_high"], web["overdue_tickets"]) == (0, 1, 0)
    assert not (db.get(ITAsset, 3).platform_properties or {})   # other tenant untouched

    # Risk Posture: an open P1 is a factor in the ticketing category, a lone "high" is shown, not scored
    assert _factor(db, 1, "servicenow__highest_priority")["score"] == 1.0
    assert _factor(db, 2, "servicenow__highest_priority")["state"] == "not_measured"
    assert _factor(db, 1, "servicenow__open_incidents")["score"] == pytest.approx(1 / 8)   # 3 open
    assert _factor(db, 1, "servicenow__open_critical")["score"] == 0.5 and _factor(db, 2, "servicenow__open_high")["score"] == 0.2
    assert _factor(db, 1, "servicenow__overdue_tickets")["score"] == pytest.approx(1 / 3, abs=1e-3)
    assert _factor(db, 2, "servicenow__overdue_tickets")["score"] == 0.0


def test_servicenow_summary_goes_to_zero_when_nothing_is_open(sn, db):
    _sync(_sn(), "servicenow", db)
    sn.state["rows"] = {}
    res = _sync(_sn(), "servicenow", db)
    assert res.success and res.details["asset_tickets"] == {"tickets": 0, "matched": 0}
    d = _sec(db, 1, "servicenow")["data"]
    assert (d["open_incidents"], d["open_changes"]) == (0, 0) and "highest_priority" not in d and "tickets" not in d
    assert d["last_ticket"].startswith("2026-12-01")                    # kept
    assert _factor(db, 1, "servicenow__highest_priority")["state"] == "not_measured"


def test_a_failing_asset_read_never_fails_the_ticket_sync(sn, db):
    _sync(_sn(), "servicenow", db)
    sn.routes.insert(0, sn.routes[0].__class__("GET", __import__("re").compile(r"/api/now/table/incident"),
                                               lambda r: True, lambda r: (500, {"error": "boom"}), None, set(), None, None))
    res = _sync(_sn(), "servicenow", db)
    assert res.success and any(e.startswith("asset tickets:") for e in res.errors)
    assert _sec(db, 1, "servicenow")["data"]["open_incidents"] == 3   # the last good summary is left alone


def test_servicenow_task_sla_unreadable_is_not_measured_and_noted(sn, db):
    sn.state["sla_status"] = 403
    res = _sync(_sn(), "servicenow", db)
    assert res.success and not res.errors, res.errors
    assert res.details["extra_reads"]["task SLAs (task_sla)"].startswith("not read:")
    d = _sec(db, 1, "servicenow")["data"]
    assert "overdue_tickets" not in d and d["open_incidents"] == 3          # not measured, never "on time"


# ─── BMC Helix: HPD:IncidentInterface HPD_CI ─────────────────────────────────────

@pytest.fixture()
def bmc(monkeypatch):
    m = VendorMock("helix.bank.example")
    m.route("POST", "/api/jwt/login", form={"username": "svc", "password": "pw"}, reply=lambda r: (200, b"jwt-1"))

    def entries(r):
        assert r.query["q"] == "'Status' < \"Resolved\" AND 'HPD_CI' != $NULL$"
        return {"entries": [{"values": {"Incident Number": "INC000000000101", "Priority": "Critical", "Status": "Assigned",
                                        "Categorization Tier 1": "Hardware", "Description": "Server down",
                                        "Submit Date": "2026-11-20T10:00:00.000+0000", "HPD_CI": "SRV01",
                                        "HPD_CI_ReconID": "RE0001", "First_Name": "Ann", "Last_Name": "Lee",
                                        "SLM Status": "Service Targets Breached", "Impact": "1-Extensive/Widespread",
                                        "z1D_Custom_Region": "EMEA"},
                             "_links": {"self": [{"href": "https://helix.bank.example/api/arsys/v1/entry/x/1"}]}}],
                "_links": {}}

    m.route("GET", "/api/arsys/v1/entry/HPD:IncidentInterface", auth=header("authorization", "AR-JWT jwt-1"),
            required={"q", "offset", "limit"}, reply=entries)
    m.start(monkeypatch)
    yield m
    m.stop()


def test_bmc_helix_incident_ci_summary(bmc, db):
    res = _sync(BmcRemedyAdapter(console_url="https://helix.bank.example", credentials={"username": "svc", "password": "pw"}),
                "bmc_remedy", db)
    assert res.success, res.errors
    sec = _sec(db, 1, "bmc_remedy")
    assert (sec["record_id"], sec["data"]["open_incidents"], sec["data"]["highest_priority"]) == ("RE0001", 1, "critical")
    assert sec["data"]["tickets"][0]["title"] == "Server down" and "Ann" not in json.dumps(sec)
    af = sec["all_fields"]   # every field of the interface form, custom and SLM ones included
    assert (af["tickets.0.fields.SLM Status"], af["tickets.0.fields.z1D_Custom_Region"]) == ("Service Targets Breached", "EMEA")
    assert "open_changes" not in sec["data"]                             # Helix changes are not read
    assert db.query(ITAsset).count() == 3


# ─── Broadcom Service Desk: in.affected_resource ─────────────────────────────────

@pytest.fixture()
def sdm(monkeypatch):
    m = VendorMock("sdm.bank.example")
    m.route("POST", "/caisd-rest/rest_access", auth=basic("svc", "pw"), json={"rest_access"},
            reply=lambda r: (201, {"rest_access": {"@id": "1", "access_key": 1534147117}}))

    def coll(r):
        assert r.headers.get("x-obj-attrs") == "*"          # every attribute (SREL, BREL and plain)
        assert r.query["WC"] == "active=1 AND affected_resource IS NOT NULL"
        rows = [{"@id": "400001", "@COMMON_NAME": "1001", "ref_num": "1001", "status": {"@COMMON_NAME": "Open"},
                 "priority": {"@COMMON_NAME": "1"}, "category": {"@COMMON_NAME": "Hardware.Server"},
                 "summary": "CPU alarm", "open_date": "1764576000", "sla_violation": 1, "zbank_region": "EMEA",
                 "customer": {"@id": "cnt:1", "@COMMON_NAME": "Lee, Ann"}, "description": "Ann says CPU is hot",
                 "affected_resource": {"@id": "nr:AB12", "@REL_ATTR": "U'AB12'", "@COMMON_NAME": "web"}}]
        return {"collection_in": {"@COUNT": 1, "@START": 1, "@TOTAL_COUNT": 1, "in": rows[0]}}   # one row = an object

    m.route("GET", "/caisd-rest/in", auth=header("x-accesskey", "1534147117"), required={"WC", "start", "size"}, reply=coll)
    m.start(monkeypatch)
    yield m
    m.stop()


def test_broadcom_service_desk_affected_resource_summary(sdm, db):
    a = BroadcomServiceDeskAdapter(console_url="https://sdm.bank.example", credentials={"username": "svc", "password": "pw"})
    res = _sync(a, "broadcom_service_desk", db)
    assert res.success, res.errors
    sec = _sec(db, 2, "broadcom_service_desk")
    assert (sec["record_id"], sec["data"]["highest_priority"], sec["data"]["last_ticket"]) == (
        "nr:AB12", "critical", "2025-12-01T08:00:00+00:00")
    assert (sec["data"]["overdue_tickets"], sec["data"]["open_critical"]) == (1, 1)
    assert sec["all_fields"]["tickets.0.fields.zbank_region"] == "EMEA" and "Ann" not in json.dumps(sec)
    assert not _sec(db, 1, "broadcom_service_desk")


# ─── Halo: asset module + open tickets per asset ─────────────────────────────────

HALO_ASSETS = [
    {"id": 1, "inventory_number": "A-0001", "key_field": "srv01", "assettype_name": "Server", "client_name": "Bank",
     "site_name": "HQ", "inactive": False, "warranty_end": "1900-01-01T00:00:00", "open_ticket_count": 1,
     "total_ticket_count": 7, "username": "ann.lee", "dlastupdate": "2026-12-01T09:00:00"},
    {"id": 2, "inventory_number": "A-0002", "key_field": "NEWBOX", "assettype_name": "Laptop", "client_name": "Bank",
     "site_name": "Branch 4", "inactive": False, "warranty_end": "2024-06-30T00:00:00", "open_ticket_count": 0,
     "manufacturer_name": "Dell"},
    {"id": 3, "inventory_number": "A-0003", "key_field": "OLDBOX", "inactive": True, "open_ticket_count": 0},
]


@pytest.fixture()
def halo(monkeypatch):
    m = VendorMock("bank.haloitsm.com")
    m.route("POST", "/auth/token", form={"grant_type": "client_credentials", "client_id": "cid", "client_secret": "cs",
                                         "scope": "all"},
            reply=lambda r: {"access_token": "tok", "token_type": "Bearer", "expires_in": 3600})
    m.route("GET", "/api/Asset", auth=bearer("tok"), required={"pageinate", "page_size", "page_no", "includeassetfields"},
            reply=lambda r: {"record_count": 3, "assets": HALO_ASSETS})

    def tickets(r):
        assert (r.query["asset_id"], r.query["open_only"]) == ("1", "true")
        return {"record_count": 1, "tickets": [{"id": 55, "summary": "Fan noise", "priority_id": 1, "status_id": 2,
                                                "status_name": "In Progress", "category_1": "Hardware",
                                                "dateoccurred": "2026-11-30T10:00:00", "agent_name": "Bob"}]}

    m.route("GET", "/api/Tickets", auth=bearer("tok"), required={
        "asset_id", "open_only", "pageinate", "page_size", "page_no", "includeslaactiondate", "includeslatimer"},
        reply=tickets)
    # the whole ticket (Halo Ticket schema): custom fields, fix-by / respond-by SLA dates, linked assets
    m.route("GET", "/api/Tickets/55", auth=bearer("tok"), required={"includedetails"}, reply=lambda r: {
        "id": 55, "summary": "Fan noise", "details": "<p>Ann reports noise</p>", "priority_id": 1,
        "status_name": "In Progress", "dateoccurred": "2026-11-30T10:00:00", "fixbydate": "2026-12-01T10:00:00",
        "respondbydate": "2026-11-30T11:00:00", "slastate": "O", "user_name": "Ann Lee", "agent_id": 4,
        "customfields": [{"id": 140, "name": "CFRegion", "label": "Region", "value": "EMEA", "display": "EMEA"}],
        "assets": [{"id": 1, "inventory_number": "A-0001", "key_field": "srv01", "is_primary_asset": True}]})
    m.start(monkeypatch)
    yield m
    m.stop()


def test_halo_assets_land_like_cmdb_cis_and_carry_their_open_tickets(halo, db):
    a = HaloAdapter(console_url="https://bank.haloitsm.com", credentials={"client_id": "cid", "client_secret": "cs"})
    res = _sync(a, "halo_itsm", db)
    assert res.success, res.errors
    assert res.details["assets"] == {"fetched": 2, "created": 1, "updated": 1}   # the inactive asset is not imported
    assert len(halo.requests_to("/api/Tickets")) == 1                         # only the asset with open tickets

    sec = _sec(db, 1, "halo_itsm")
    d = sec["data"]
    assert (d["inventory_number"], d["asset_type"], d["site"], d["open_incidents"], d["highest_priority"]) == (
        "A-0001", "Server", "HQ", 1, "critical")
    assert "warranty_end" not in d                                    # Halo's 1900-01-01 means "no date"
    assert sec["all_fields"]["total_ticket_count"] == 7 and "username" not in sec["all_fields"]
    assert "Bob" not in json.dumps(sec) and "Ann" not in json.dumps(sec)
    af = sec["all_fields"]
    assert (af["tickets.0.fields.customfields.0.value"], af["tickets.0.fields.fixbydate"]) == ("EMEA", "2026-12-01T10:00:00")
    assert d["overdue_tickets"] == 1                                  # fixbydate has passed
    assert res.details["extra_reads"] == {"full tickets": "1 tickets"}

    new = db.query(ITAsset).filter(ITAsset.name == "NEWBOX").one()
    assert (new.origin_source, new.manufacturer, new.last_seen_source) == ("connector", "Dell", "ticketing:halo_itsm")
    nd = new.platform_properties["connector_halo_itsm"]["data"]
    assert nd["warranty_end"].startswith("2024-06-30") and "open_incidents" not in nd
    assert _factor(db, new.id, "halo_itsm__warranty_end")["score"] == 0.5
    assert not db.query(ITAsset).filter(ITAsset.name == "OLDBOX").count()

    _sync(HaloAdapter(console_url="https://bank.haloitsm.com", credentials={"client_id": "cid", "client_secret": "cs"}),
          "halo_itsm", db)                                                 # re-sync: no duplicates, summary kept
    assert db.query(ITAsset).count() == 4 and _sec(db, 1, "halo_itsm")["data"]["open_incidents"] == 1


def test_a_failing_halo_asset_list_never_fails_the_ticket_sync(monkeypatch, db):
    m = VendorMock("bank.haloitsm.com")
    m.route("POST", "/auth/token", reply=lambda r: {"access_token": "tok", "expires_in": 3600})
    m.route("GET", "/api/Asset", reply=lambda r: (500, {"error": "down"}))
    m.start(monkeypatch)
    try:
        res = _sync(HaloAdapter(console_url="https://bank.haloitsm.com", credentials={"client_id": "c", "client_secret": "s"}),
                    "halo_itsm", db)
    finally:
        m.stop()
    assert res.success and any(e.startswith("asset tickets:") for e in res.errors)
    assert any(e.startswith("assets:") for e in res.errors) and db.query(ITAsset).count() == 3


# ─── Jira Service Management: Assets objects field + AQL import ──────────────────

def _obj(oid, label, otype, attrs):
    return {"workspaceId": "ws-1", "globalId": f"ws-1:{oid}", "id": oid, "label": label, "objectKey": f"ITSM-{oid}",
            "avatar": {"url16": "x"}, "objectType": {"id": "23", "name": otype}, "created": "2025-01-02T10:00:00.000Z",
            "updated": "2026-11-02T10:00:00.000Z", "hasAvatar": False, "extendedInfo": {"openIssuesExists": True},
            "_links": {"self": "x"}, "name": label,
            "attributes": [{"id": f"{oid}{i}", "objectTypeAttributeId": str(i), "objectId": oid,
                            "objectTypeAttribute": {"id": str(i), "name": n},
                            "objectAttributeValues": [{"value": v, "displayValue": v, "searchValue": v, "referencedType": False}]}
                           for i, (n, v) in enumerate(attrs)]}


OBJ88 = _obj("88", "SRV01", "Servers", [("IP Address", "10.0.0.5"), ("Owner", "ann.lee"), ("Environment", "Prod")])
OBJ89 = _obj("89", "db-02", "Servers", [("Serial Number", "SN-DB2"), ("Hostname", "db-02.bank.local")])


@pytest.fixture()
def jira(monkeypatch):
    m = VendorMock("bank.atlassian.net", "api.atlassian.com")
    auth = basic("it@bank.example", "tok")
    m.route("GET", "/rest/servicedeskapi/assets/workspace", auth=auth,
            reply={"size": 1, "start": 0, "limit": 50, "isLastPage": True, "values": [{"workspaceId": "ws-1"}]})

    def search(r):
        assert r.json["jql"] == "cf[10050] is not EMPTY AND statusCategory != Done"
        assert r.json["fields"] == ["*all", "-comment", "-worklog", "-description", "-attachment", "-watches", "-votes"]
        assert r.json["expand"] == "names"
        f = {"customfield_10050": [{"workspaceId": "ws-1", "id": "ws-1:88", "objectId": "88"}],
             "customfield_10020": {"id": "2", "name": "Time to resolution", "completedCycles": [],
                                   "ongoingCycle": {"breached": True, "paused": False, "withinCalendarHours": True,
                                                    "breachTime": {"iso8601": "2026-11-28T13:00:00+0000"}}},
             "customfield_10030": "EMEA", "reporter": {"accountId": "a-1", "displayName": "Ann Lee"},
             "priority": {"name": "Highest", "id": "1"}, "status": {"name": "Waiting for support"},
             "issuetype": {"name": "Incident"}, "summary": "VPN down", "created": "2026-11-28T09:00:00.000+0000"}
        return {"issues": [{"id": "10001", "key": "ITSM-7", "fields": f}], "isLast": True,
                "names": {"customfield_10020": "Time to resolution", "customfield_10030": "Region"}}

    m.route("POST", "/rest/api/3/search/jql", auth=auth, json={"jql", "fields", "maxResults", "expand"}, reply=search)
    m.route("GET", "/jsm/assets/workspace/ws-1/v1/object/88", auth=auth, reply=OBJ88)
    m.route("POST", "/jsm/assets/workspace/ws-1/v1/object/aql", auth=auth, json={"qlQuery"},
            query={"startAt", "maxResults", "includeAttributes"},
            reply=lambda r: {"startAt": 0, "maxResults": 100, "total": 2, "isLast": True, "values": [OBJ88, OBJ89]})
    m.start(monkeypatch)
    yield m
    m.stop()


def _jira(**cfg):
    return JiraServiceManagementAdapter(console_url="https://bank.atlassian.net",
                                        credentials={"email": "it@bank.example", "api_token": "tok"}, config=cfg)


def test_jira_assets_import_and_issue_summary(jira, db):
    res = _sync(_jira(assets_field="customfield_10050", assets_aql='objectType = "Servers"'), "jira_service_management", db)
    assert res.success, res.errors
    assert res.details["assets"] == {"fetched": 2, "created": 1, "updated": 1}
    sec = _sec(db, 1, "jira_service_management")
    d = sec["data"]
    assert (d["object_key"], d["object_type"], d["open_issues"], d["open_incidents"], d["highest_priority"]) == (
        "ITSM-88", "Servers", True, 1, "critical")
    assert sec["all_fields"]["attributes.Environment"] == "Prod" and "attributes.Owner" not in sec["all_fields"]
    assert d["tickets"][0]["number"] == "ITSM-7" and d["tickets"][0]["state"] == "Waiting for support"
    af = sec["all_fields"]   # every issue field, custom fields under their display name; the JSM SLA drives overdue
    assert af["tickets.0.fields.Region (customfield_10030)"] == "EMEA" and d["overdue_tickets"] == 1
    assert af["tickets.0.fields.Time to resolution (customfield_10020).ongoingCycle.breached"] is True
    assert "Ann" not in json.dumps(sec)

    new = db.query(ITAsset).filter(ITAsset.name == "db-02").one()
    assert (new.serial_number, new.host_name, new.origin_source) == ("SN-DB2", "db-02.bank.local", "connector")
    assert len(jira.requests_to("/jsm/assets/workspace/ws-1/v1/object/88")) == 1   # each object read once


def test_jira_without_assets_config_reads_nothing(jira, db):
    res = _sync(_jira(), "jira_service_management", db)
    assert res.success and not res.errors and "asset_tickets" not in res.details
    assert not jira.calls and not _sec(db, 1, "jira_service_management")


# ─── Freshservice: open incidents with include=assets ────────────────────────────

@pytest.fixture()
def fs(monkeypatch):
    m = VendorMock("bank.freshservice.com")
    auth = basic("fs-key", "X")

    def filt(r):
        assert r.query["query"] == '"status:2 OR status:3"'
        return {"tickets": [{"id": 11, "type": "Incident", "status": 2, "priority": 4},
                            {"id": 12, "type": "Service Request", "status": 2, "priority": 1}]}

    m.route("GET", "/api/v2/tickets/filter", auth=auth, required={"query", "page"}, reply=filt)
    def view(r):
        assert r.query["include"] == "assets,stats,tags,impacted_services"
        return {"ticket": {
        "id": 11, "subject": "Laptop overheating", "type": "Incident", "status": 2, "priority": 4,
        "category": "Hardware", "created_at": "2026-11-29T10:00:00Z", "requester_id": 5, "description_text": "secret",
        "due_by": "2026-11-30T10:00:00Z", "fr_due_by": "2026-11-29T12:00:00Z", "fr_escalated": True,
        "custom_fields": {"business_unit": "Retail"}, "stats": {"first_responded_at": "2026-11-29T11:00:00Z"},
        "tags": ["vip"], "impacted_services": [{"display_id": 4, "name": "Payments"}],
        "assets": [{"display_id": 31, "name": "web", "asset_tag": "ASSET-31"}]}}
    m.route("GET", "/api/v2/tickets/11", auth=auth, required={"include"}, reply=view)
    m.start(monkeypatch)
    yield m
    m.stop()


def test_freshservice_incident_assets_summary(fs, db):
    res = _sync(FreshserviceAdapter(console_url="https://bank.freshservice.com", credentials={"api_key": "fs-key"},
                                    config={"requester_email": "sec@bank.example"}), "freshservice", db)
    assert res.success, res.errors
    d = _sec(db, 2, "freshservice")["data"]
    assert (d["open_incidents"], d["highest_priority"], d["tickets"][0]["state"]) == (1, "critical", "Open")
    assert d["overdue_tickets"] == 1 and d["tickets"][0]["overdue"] is True   # due_by has passed
    assert not fs.requests_to("/api/v2/tickets/12")                   # service requests are not incidents
    assert "secret" not in json.dumps(_sec(db, 2, "freshservice"))
    af = _sec(db, 2, "freshservice")["all_fields"]
    assert (af["tickets.0.fields.custom_fields.business_unit"], af["tickets.0.fields.fr_escalated"]) == ("Retail", True)
    assert af["tickets.0.fields.impacted_services.0.name"] == "Payments" and af["tickets.0.fields.tags"] == ["vip"]


# ─── ManageEngine SDP: open requests and their assets ────────────────────────────

@pytest.fixture()
def sdp(monkeypatch):
    m = VendorMock("sdp.bank.example")
    auth = header("authtoken", "sdp-key")

    def listing(r):
        li = json.loads(r.query["input_data"])["list_info"]
        assert li["search_criteria"] == [{"field": "status.in_progress", "condition": "is", "values": [True]}]
        return {"response_status": [{"status_code": 2000, "status": "success"}],
                "list_info": {"has_more_rows": False, "row_count": 1}, "requests": [{"id": "101", "subject": "x"}]}

    m.route("GET", "/api/v3/requests", auth=auth, required={"input_data"}, reply=listing)
    m.route("GET", "/api/v3/requests/101", auth=auth, query=set(), reply={
        "response_status": {"status_code": 2000, "status": "success"},
        "request": {"id": "101", "subject": "Printer jam", "status": {"id": "2", "name": "Open", "in_progress": True},
                    "priority": {"id": "4", "name": "High"}, "category": {"name": "Hardware"},
                    "created_time": {"value": "1764576000000", "display_value": "Dec 1, 2025"},
                    "due_by_time": {"value": "1764662400000", "display_value": "Dec 2, 2025"}, "is_overdue": False,
                    "requester": {"email_id": "ann@bank.example"}, "udf_fields": {"udf_sline_301": "EMEA"},
                    "sla": {"id": "5", "name": "High SLA"},
                    "assets": [{"id": "7", "name": "SRV01"}]}})
    m.start(monkeypatch)
    yield m
    m.stop()


def test_manageengine_request_assets_summary(sdp, db):
    res = _sync(ManageEngineSdpAdapter(console_url="https://sdp.bank.example", credentials={"api_key": "sdp-key"}),
                "manageengine_sdp", db)
    assert res.success, res.errors
    d = _sec(db, 1, "manageengine_sdp")["data"]
    assert (d["open_incidents"], d["highest_priority"], d["last_ticket"]) == (1, "critical", "2025-12-01T08:00:00+00:00")
    assert d["overdue_tickets"] == 0   # SDP's own is_overdue wins over a passed due_by_time (on hold, paused SLA)
    assert "ann@" not in json.dumps(_sec(db, 1, "manageengine_sdp"))
    af = _sec(db, 1, "manageengine_sdp")["all_fields"]
    assert (af["tickets.0.fields.udf_fields.udf_sline_301"], af["tickets.0.fields.sla.name"]) == ("EMEA", "High SLA")


# ─── TOPdesk: open incidents with an object ──────────────────────────────────────

@pytest.fixture()
def td(monkeypatch):
    m = VendorMock("bank.topdesk.net")

    def incidents(r):
        assert r.query["query"] == "completed==false;closed==false"
        return [{"id": "u1", "number": "I 2611 001", "briefDescription": "Screen flicker", "callDate": "2026-11-25T08:00:00.000+0000",
                 "priority": {"id": "p1", "name": "P1"}, "processingStatus": {"name": "In progress"},
                 "category": {"name": "Hardware"}, "object": {"id": "o1", "name": "SRV01"}, "caller": {"dynamicName": "Ann"},
                 "targetDate": "2099-01-01T08:00:00.000+0000", "request": "Ann: my screen flickers",
                 "optionalFields1": {"text1": "EMEA"}, "sla": {"id": "s1", "name": "Gold", "targetDate": "2099-01-01T08:00:00.000+0000"},
                 "asset": {"id": "a-1"}},
                {"id": "u2", "number": "I 2611 002", "priority": {"name": "P3"}, "object": None}]

    m.route("GET", "/tas/api/incidents", auth=basic("op", "app-pw"), required={"query", "pageStart", "pageSize"},
            reply=incidents)
    m.start(monkeypatch)
    yield m
    m.stop()


def test_topdesk_incident_object_summary(td, db):
    res = _sync(TopdeskAdapter(console_url="https://bank.topdesk.net", credentials={"username": "op", "app_password": "app-pw"}),
                "topdesk", db)
    assert res.success, res.errors
    sec = _sec(db, 1, "topdesk")
    assert (sec["record_id"], sec["data"]["open_incidents"], sec["data"]["highest_priority"]) == ("o1", 1, "critical")
    assert sec["data"]["overdue_tickets"] == 0   # targetDate still ahead
    assert "Ann" not in json.dumps(sec)
    af = sec["all_fields"]   # every incident field (no `fields` parameter): optional fields, SLA, asset link
    assert (af["tickets.0.fields.sla.name"], af["tickets.0.fields.asset.id"], af["tickets.0.fields.optionalFields1.text1"]) == (
        "Gold", "a-1", "EMEA")


# ─── Zendesk: no CI / asset link on tickets ───────────────────────────────────────

def test_zendesk_has_no_asset_template():
    assert get_provider_meta("zendesk").asset_fields == []
    assert ZendeskAdapter(console_url="https://bank.zendesk.com", credentials={}).fetch_asset_tickets() is None


def test_only_ticketing_fields_score_never_the_sync_history():
    cat = tel.catalog()
    keys = set(cat["ticketing"]["factors"])
    assert {"servicenow__highest_priority", "servicenow__open_incidents", "halo_itsm__warranty_end"} <= keys
    assert "alerts" not in keys and not any(k.startswith("zendesk__") for k in keys)
    assert cat["ticketing"]["factors"]["topdesk__highest_priority"]["weight"] == 30.0
