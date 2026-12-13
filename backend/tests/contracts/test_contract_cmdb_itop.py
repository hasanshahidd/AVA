"""Contract: Combodo iTop REST/JSON API (itophub.io, "REST/JSON services"). Every call is
POST /webservices/rest.php?version=1.3 with form fields auth_user / auth_pwd / json_data; the reply is HTTP 200
with {"code": 0, ...} on success, code 1 = unauthorized, code 100 = bad OQL; core/get pages with limit/page
(iTop 3.0+) and returns {"objects": {"<class>::<key>": {"class", "key", "fields"}}}."""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.providers.itop import ItopAdapter
from grc.modules.connectors.asset_fields import ASSET_FIELDS
from grc.services.connector_asset import flatten_record, pick_fields
from tests.vendor_mock import VendorMock

USER, PASSWORD = "rest-caiva", "itop-pass-1"
SERVER_FIELDS = {"name", "status", "org_name", "business_criticity", "serialnumber", "brand_name", "model_name",
                 "location_name", "osfamily_name", "osversion_name", "managementip", "finalclass",
                 "asset_number", "purchase_date", "end_of_warranty", "move2production", "cpu", "ram"}


def _srv(i):
    return {"name": f"srv{i:03d}.corp.local", "status": "obsolete" if i == 4 else "production",
            "org_name": "Retail Banking", "business_criticity": "high" if i % 3 == 0 else "medium",
            "serialnumber": f"IT-{i}", "brand_name": "Dell", "model_name": "PowerEdge R760", "location_name": "Lyon DC",
            "osfamily_name": "Linux", "osversion_name": "RHEL 9", "managementip": f"10.9.0.{i}", "finalclass": "Server",
            # "*+" also brings the rest: rack placement, licences and the linked-set lists (contacts are people)
            "rack_name": "LYN-R07", "nb_u": "2", "oslicence_name": "RHEL Premium",
            "contacts_list": [{"contact_id": "7", "contact_id_friendlyname": "Paul Martin"}],
            "physicalinterface_list": [{"name": "eth0", "ipaddress": f"10.9.0.{i}", "macaddress": "00:50:56:01:02:03"}]}


@pytest.fixture()
def itop(monkeypatch):
    servers = {i: _srv(i) for i in range(1, 451)}
    m = VendorMock()

    def rest(r):
        if r.query.get("version") != "1.3":
            return {"code": 3, "message": "Missing or unsupported version"}
        if (r.form.get("auth_user"), r.form.get("auth_pwd")) != (USER, PASSWORD):
            return {"code": 1, "message": "Error: Invalid login"}
        op = json.loads(r.form["json_data"])
        if op["operation"] == "list_operations":
            return {"code": 0, "message": "Operations: 9", "version": "1.3",
                    "operations": [{"verb": "core/get"}, {"verb": "core/create"}]}
        if op["operation"] != "core/get" or op.get("class") != "Server":
            return {"code": 100, "message": "Unknown operation or class"}
        if op["key"] != "SELECT Server WHERE status != 'obsolete'":
            return {"code": 100, "message": "OQL syntax error"}
        # "*" / "*+" = every attribute; a named attribute the data model lacks is rejected.
        if op["output_fields"] not in ("*", "*+") and set(op["output_fields"].split(",")) - SERVER_FIELDS:
            return {"code": 100, "message": "Invalid attribute code in output_fields"}
        rows = [(k, v) for k, v in servers.items() if v["status"] != "obsolete"]
        lim, page = int(op.get("limit", 0)), int(op.get("page", 1))
        if lim:
            rows = rows[(page - 1) * lim:page * lim]
        return {"code": 0, "message": f"Found: {len(rows)}",
                "objects": {f"Server::{k}": {"code": 0, "message": "", "class": "Server", "key": str(k), "fields": v}
                            for k, v in rows}}

    m.route("POST", "/webservices/rest.php", query={"version"},
            form={"auth_user": None, "auth_pwd": None, "json_data": None}, reply=rest)
    m.start(monkeypatch)
    yield m, servers
    m.stop()


def _a(base, pwd=PASSWORD):
    return ItopAdapter(console_url=base, credentials={"username": USER, "password": pwd}, config={})


def test_test_connection_ok_and_bad_password(itop):
    m, _ = itop
    ok = _a(m.base).test_connection()
    assert ok.success and ok.details["operations"] == 2
    bad = _a(m.base, "bad-pass").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-pass" not in bad.message


def test_page_paged_import_with_telemetry(itop):
    m, _ = itop
    cis = _a(m.base).fetch_cis()
    assert len(cis) == 449 and len(m.requests_to("/webservices/rest.php")) == 3  # 200 + 200 + 49
    c = next(x for x in cis if x.source_id == "Server::3")
    assert (c.name, c.fqdn, c.ip_address, c.serial_number, c.manufacturer, c.model, c.os_name, c.location) == \
        ("srv003.corp.local", "srv003.corp.local", "10.9.0.3", "IT-3", "Dell", "PowerEdge R760", "Linux RHEL 9", "Lyon DC")
    assert (c.status, c.owner, c.criticality, c.environment, c.ci_type) == \
        ("production", "Retail Banking", "high", None, "Server")
    # every attribute iTop holds for the CI, but contacts_list: it names people (owner rule)
    assert c.raw["fields"] == {k: v for k, v in _srv(3).items() if k != "contacts_list"}
    assert "Paul Martin" not in str(flatten_record(c.raw))
    assert {json.loads(q.form["json_data"])["output_fields"] for q in m.requests_to("/webservices/rest.php")} == {"*+"}
    data = pick_fields(ASSET_FIELDS["itop"], c.raw)
    assert (data["rack"], data["rack_units"], data["os_licence"], data["organization"]) == \
        ("LYN-R07", "2", "RHEL Premium", "Retail Banking")
    allf = flatten_record(c.raw)
    assert allf["fields.physicalinterface_list.0.macaddress"] == "00:50:56:01:02:03" and "Paul" not in str(allf)


def test_pre_3_0_server_ignoring_paging_is_read_once(itop, monkeypatch):
    m, servers = itop
    for i in range(451, 461):
        servers[i] = _srv(i)
    monkeypatch.setattr("grc.modules.connectors.providers.itop._PAGE", 10)
    real = m.routes[0].reply  # same strict mock, minus limit/page handling

    def unpaged(r):
        op = json.loads(r.form["json_data"])
        op.pop("limit", None)
        r.form["json_data"] = json.dumps(op)
        return real(r)

    m.routes[0].reply = unpaged
    assert len(_a(m.base).fetch_cis(limit=10000)) == 459 and len(m.requests_to("/webservices/rest.php")) == 1


def test_api_error_is_clean(itop):
    m, _ = itop
    a = ItopAdapter(console_url=m.base, credentials={"username": USER, "password": PASSWORD},
                    config={"ci_oql": "SELECT Server WHERE"})
    with pytest.raises(RuntimeError, match=r"CI read failed \(code 100\): OQL syntax error"):
        a.fetch_cis()
