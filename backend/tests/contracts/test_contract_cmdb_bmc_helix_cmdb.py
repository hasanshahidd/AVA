"""Contract: BMC Helix CMDB through the AR System REST API (docs.bmc.com, "REST API overview").
POST /api/jwt/login (form) -> AR-JWT token text; GET /api/arsys/v1/entry/BMC.CORE:BMC_ComputerSystem
?q=<qualification>&offset=&limit= -> {"entries": [{"values": {...}}]}; POST /api/jwt/logout releases it."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.providers.bmc_helix_cmdb import BmcHelixCmdbAdapter
from grc.modules.connectors.asset_fields import ASSET_FIELDS
from grc.services.connector_asset import flatten_record, pick_fields
from tests.vendor_mock import VendorMock, no_auth

USER, PASSWORD = "cmdb_ro", "ar-cmdb-pass"
FORM = "/api/arsys/v1/entry/BMC.CORE:BMC_ComputerSystem"


def _cs(i):
    return {"InstanceId": f"OI-{i:06d}", "Name": f"app{i:03d}", "HostName": f"app{i:03d}", "Domain": "corp.local",
            "SerialNumber": f"BMC-{i}", "ManufacturerName": "HPE", "Model": "ProLiant DL380", "Site": "Frankfurt",
            "ClassId": "BMC_COMPUTERSYSTEM", "AssetLifecycleStatus": "Deployed", "OwnerName": "Payments IT",
            "DatasetId": "BMC.ASSET", "Category": "Hardware", "Type": "Processing Unit", "Item": "Server",
            "Region": "EMEA", "SiteGroup": "Germany", "TotalPhysicalMemory": 268435456, "Impact": "2-Significant/Large",
            "Submitter": "jdoe", "LastModifiedBy": "asmith", "OwnerContact": "jane@corp.example"}


@pytest.fixture()
def ar(monkeypatch):
    st = {"tokens": set(), "logins": 0, "logouts": 0}
    rows = [_cs(i) for i in range(230)]
    m = VendorMock()

    def login(r):
        if (r.form.get("username"), r.form.get("password")) != (USER, PASSWORD):
            return 401, [{"messageType": "ERROR", "messageNumber": 623, "messageText": "Authentication failed"}]
        st["logins"] += 1
        st["tokens"].add(f"jwt-{st['logins']}")
        return 200, f"jwt-{st['logins']}".encode()

    def authed(r):
        h = r.headers.get("authorization", "")
        return h.startswith("AR-JWT ") and h[7:] in st["tokens"]

    def logout(r):
        st["logouts"] += 1
        st["tokens"].discard(r.headers["authorization"][7:])
        return 204, None

    def page(r):
        if "'DatasetId' = \"BMC.ASSET\"" not in r.query.get("q", ""):
            return 400, [{"messageType": "ERROR", "messageText": "bad qualification"}]
        off, lim = int(r.query["offset"]), int(r.query["limit"])
        return {"entries": [{"values": v, "_links": {"self": [{"href": f"{FORM}/{v['InstanceId']}"}]}}
                            for v in rows[off:off + lim]]}

    m.route("POST", "/api/jwt/login", auth=no_auth, form={"username": None, "password": None}, reply=login)
    m.route("POST", "/api/jwt/logout", auth=authed, reply=logout)
    m.route("GET", FORM, auth=authed, query={"q", "offset", "limit"}, required={"offset", "limit"}, reply=page)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(base, password=PASSWORD):
    return BmcHelixCmdbAdapter(console_url=base, credentials={"username": USER, "password": password}, config={})


def test_test_connection_ok_and_bad_password(ar):
    m, st = ar
    assert _a(m.base).test_connection().success and st["logouts"] == 1
    bad = _a(m.base, "bad-pw").test_connection()
    assert not bad.success and "login failed (401)" in bad.message and "bad-pw" not in bad.message


def test_offset_paged_import_relogin_and_telemetry(ar):
    m, st = ar
    a = _a(m.base)
    a.oauth_tokens["ar_jwt"] = "expired-jwt"  # a stale token -> 401 -> one re-login
    cis = a.fetch_cis()
    assert len(cis) == 230 and len(m.requests_to(FORM)) == 4 and st["logins"] == 1 and st["logouts"] == 1
    c = cis[5]
    assert (c.source_id, c.host_name, c.fqdn, c.serial_number, c.manufacturer, c.model, c.location) == \
        ("OI-000005", "app005", "app005.corp.local", "BMC-5", "HPE", "ProLiant DL380", "Frankfurt")
    # OwnerName may name a person: never put on the asset (owner rule)
    assert (c.status, c.owner, c.criticality, c.environment) == ("Deployed", None, None, None)
    data = pick_fields(ASSET_FIELDS["bmc_helix_cmdb"], c.raw)  # every form field comes back (no `fields` param)
    assert (data["type"], data["item"], data["region"], data["memory_kb"], data["dataset"]) == \
        ("Processing Unit", "Server", "EMEA", 268435456, "BMC.ASSET")
    allf = flatten_record(c.raw)
    assert allf["SiteGroup"] == "Germany" and not {"Submitter", "LastModifiedBy", "OwnerContact", "OwnerName"} & set(allf)
    assert all("fields" not in q.query for q in m.requests_to(FORM))


def test_server_error_is_clean(ar):
    m, _ = ar
    m.route("GET", FORM, reply=(500, [{"messageType": "ERROR", "messageText": "ARERR 8760"}]))
    m.routes.insert(0, m.routes.pop())
    a = _a(m.base)
    a.oauth_tokens["ar_jwt"] = "x"
    with pytest.raises(RuntimeError, match=r"CI read failed \(500\)"):
        a.fetch_cis()
