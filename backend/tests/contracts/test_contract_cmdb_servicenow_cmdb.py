"""Contract: ServiceNow Table API on a CMDB class (GET /api/now/table/cmdb_ci_computer). Basic auth;
sysparm_offset / sysparm_limit paging, X-Total-Count header, sysparm_display_value=true turns reference fields
(manufacturer, model_id, location, owned_by) into display names; unknown sysparm_* -> 400 here."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.providers import servicenow_cmdb
from grc.modules.connectors.providers.servicenow_cmdb import ServiceNowCmdbAdapter
from grc.modules.connectors.asset_fields import ASSET_FIELDS
from grc.services.connector_asset import flatten_record, pick_fields
from tests.vendor_mock import VendorMock, basic

USER, PASSWORD = "svc_cmdb", "sn-cmdb-pass"
PARAMS = {"sysparm_query", "sysparm_fields", "sysparm_limit", "sysparm_offset", "sysparm_display_value",
          "sysparm_exclude_reference_link"}


def _row(i):
    return {"sys_id": f"{i:032x}", "name": f"srv{i:03d}", "host_name": f"srv{i:03d}", "fqdn": f"srv{i:03d}.corp.local",
            "ip_address": f"10.1.0.{i % 250}", "mac_address": "00:11:22:33:44:55", "serial_number": f"SN{i}",
            "manufacturer": "Dell Inc.", "model_id": "PowerEdge R650", "os": "Linux Red Hat", "os_version": "9.4",
            "location": "London DC1", "operational_status": "Operational", "sys_class_name": "cmdb_ci_linux_server",
            "owned_by": "Jane Doe", "used_for": "Production", "cpu_count": "16", "ram": "65536",
            "install_status": "Installed", "warranty_expiration": "2027-03-31",
            # the rest of a whole cmdb_ci_computer record, people included (they must not reach the asset)
            "asset_tag": f"P{i:05d}", "cpu_core_count": "32", "discovery_source": "ServiceNow",
            "first_discovered": "2024-01-02 10:00:00", "chassis_type": "Rack Mount Chassis", "u_rack_slot": "R12-U4",
            "assigned_to": "John Smith", "managed_by": "Ann Lee", "managed_by_group": "Linux Ops",
            "sys_created_by": "admin.jsmith", "sys_updated_on": "2026-11-30 08:15:00"}


@pytest.fixture()
def sn(monkeypatch):
    rows = [_row(i) for i in range(250)]
    m = VendorMock()

    def table(r):
        if r.query.get("sysparm_query", "operational_status=1") != "operational_status=1":
            return 400, {"error": {"message": "bad query"}}
        off, lim = int(r.query.get("sysparm_offset", 0)), int(r.query["sysparm_limit"])
        fields = r.query.get("sysparm_fields")  # absent = every field of the record (Table API default)
        if r.query.get("sysparm_display_value") not in (None, "true"):
            return 400, {"error": {"message": "display values expected"}}
        page = [{k: v for k, v in x.items() if not fields or k in fields.split(",")} for x in rows[off:off + lim]]
        return 200, {"result": page}, {"X-Total-Count": str(len(rows))}

    m.route("GET", "/api/now/table/cmdb_ci_computer", auth=basic(USER, PASSWORD), query=PARAMS,
            required={"sysparm_limit"}, reply=table)
    m.start(monkeypatch)
    yield m
    m.stop()


def _a(base, password=PASSWORD):
    return ServiceNowCmdbAdapter(console_url=base, credentials={"username": USER, "password": password}, config={})


def test_test_connection_ok_and_bad_credentials(sn):
    ok = _a(sn.base).test_connection()
    assert ok.success and ok.details["total_records"] == "250"
    bad = _a(sn.base, "wrong-pass").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "wrong-pass" not in bad.message


def test_offset_paged_import_with_telemetry(sn, monkeypatch):
    monkeypatch.setattr(servicenow_cmdb, "_PAGE", 100)
    cis = _a(sn.base).fetch_cis()
    assert len(cis) == 250 and len(sn.requests_to("/api/now/table/cmdb_ci_computer")) == 3
    c = cis[7]
    assert (c.source_id, c.host_name, c.fqdn, c.ip_address, c.serial_number) == \
        (f"{7:032x}", "srv007", "srv007.corp.local", "10.1.0.7", "SN7")
    assert (c.manufacturer, c.model, c.os_name, c.ci_type) == ("Dell Inc.", "PowerEdge R650", "Linux Red Hat 9.4",
                                                               "cmdb_ci_linux_server")
    # owned_by is a person: never put on the asset (owner rule)
    assert (c.status, c.owner, c.environment, c.criticality) == ("Operational", None, "Production", None)
    assert c.raw == _row(7)  # the whole CI record, not a field selection
    data = pick_fields(ASSET_FIELDS["servicenow_cmdb"], c.raw)
    assert (data["asset_tag"], data["cpu_core_count"], data["discovery_source"], data["chassis_type"]) == \
        ("P00007", "32", "ServiceNow", "Rack Mount Chassis")
    allf = flatten_record(c.raw)
    assert allf["u_rack_slot"] == "R12-U4" and allf["managed_by_group"] == "Linux Ops"  # custom + group fields kept
    assert not {"assigned_to", "managed_by", "owned_by", "sys_created_by"} & set(allf)  # people dropped
    assert all("sysparm_fields" not in q.query for q in sn.requests_to("/api/now/table/cmdb_ci_computer"))


def test_server_error_is_clean(sn):
    sn.route("GET", "/api/now/table/cmdb_ci_computer", reply=(500, {"error": {"message": "boom"}}))
    sn.routes.insert(0, sn.routes.pop())
    with pytest.raises(RuntimeError, match=r"CI read failed \(500\)"):
        _a(sn.base).fetch_cis()
