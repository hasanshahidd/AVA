"""Contract: GLPI REST API (apirest.php, github.com/glpi-project/glpi/blob/main/apirest.md).
GET /initSession with `Authorization: user_token <t>` + `App-Token` -> {"session_token"}; every call carries
Session-Token + App-Token; GET /Computer?expand_dropdowns=true&range=a-b -> 206 + Content-Range a-b/total
(200 when complete); a range past the total -> 400 ERROR_RANGE_EXCEED_TOTAL; GET /killSession."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.providers.glpi import GlpiAdapter
from grc.modules.connectors.asset_fields import ASSET_FIELDS
from grc.services.connector_asset import flatten_record, pick_fields
from tests.vendor_mock import VendorMock

USER_TOKEN, APP_TOKEN = "glpi-user-token-1", "glpi-app-token-1"
API = "/apirest.php"


def _pc(i):
    return {"id": i, "name": f"pc{i:03d}", "serial": f"GL-{i}", "computertypes_id": "Laptop",
            "manufacturers_id": "Dell Inc.", "computermodels_id": "Latitude 7440", "locations_id": "Paris > HQ",
            "states_id": "In use", "users_id_tech": "Marie Martin", "groups_id_tech": "IT Paris",
            # rest of the documented Computer record (apirest.md, expand_dropdowns)
            "otherserial": f"INV-{i}", "contact": "mmartin", "users_id": "Luc Bernard", "groups_id": "Finance",
            "autoupdatesystems_id": "GLPI Native Inventory", "uuid": f"4201F465-{i:04d}", "ticket_tco": "120.5000",
            "date_mod": "2026-11-02 09:00:00", "is_dynamic": 1}


@pytest.fixture()
def glpi(monkeypatch):
    pcs = [_pc(i) for i in range(1, 251)]
    st = {"sessions": set(), "killed": 0}
    m = VendorMock()

    def app_ok(r):
        return r.headers.get("app-token") == APP_TOKEN

    def init(r):
        if not app_ok(r):
            return 400, ["ERROR_WRONG_APP_TOKEN_PARAMETER", "parameter app_token seems wrong"]
        if r.headers.get("authorization") != f"user_token {USER_TOKEN}":
            return 401, ["ERROR_GLPI_LOGIN_USER_TOKEN", "parameter user_token seems invalid"]
        tok = f"sess-{len(st['sessions']) + 1}"
        st["sessions"].add(tok)
        return {"session_token": tok}

    def session_ok(r):
        return app_ok(r) and r.headers.get("session-token") in st["sessions"]

    def computers(r):
        if r.query.get("expand_dropdowns") != "true":
            return 400, ["ERROR", "expand_dropdowns expected"]
        a, b = (int(x) for x in r.query["range"].split("-"))
        if a >= len(pcs):
            return 400, ["ERROR_RANGE_EXCEED_TOTAL", "Provided range exceed total count of data"]
        rows = pcs[a:b + 1]
        if r.query.get("with_networkports") == "true":  # the ports ride along on each computer
            rows = [{**x, "_networkports": {"NetworkPortEthernet": [
                {"netport_id": x["id"], "name": "eth0", "mac": f"00:50:56:00:00:{x['id'] % 256:02x}"}]}} for x in rows]
        end = a + len(rows) - 1
        code = 200 if a == 0 and end == len(pcs) - 1 else 206
        return code, rows, {"Content-Range": f"{a}-{end}/{len(pcs)}", "Accept-Range": "Computer 1000"}

    def kill(r):
        st["sessions"].discard(r.headers.get("session-token"))
        st["killed"] += 1
        return {}

    m.route("GET", f"{API}/initSession", reply=init)
    m.route("GET", f"{API}/Computer", auth=session_ok, query={"expand_dropdowns", "with_networkports", "range"},
            required={"range"},
            reply=computers)
    m.route("GET", f"{API}/killSession", auth=session_ok, reply=kill)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(base, user_token=USER_TOKEN):
    return GlpiAdapter(console_url=base + API, credentials={"user_token": user_token, "app_token": APP_TOKEN},
                       config={})


def test_test_connection_ok_and_bad_token(glpi):
    m, st = glpi
    ok = _a(m.base).test_connection()
    assert ok.success and ok.details["total_records"] == 250 and st["killed"] == 1
    bad = _a(m.base, "bad-user-token").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-user-token" not in bad.message


def test_range_paged_import_with_telemetry(glpi):
    m, st = glpi
    cis = _a(m.base).fetch_cis()
    assert len(cis) == 250 and len(m.requests_to(f"{API}/Computer")) == 3 and not st["sessions"]  # session released
    c = cis[9]
    assert (c.source_id, c.name, c.serial_number, c.manufacturer, c.model, c.location, c.ci_type) == \
        ("10", "pc010", "GL-10", "Dell Inc.", "Latitude 7440", "Paris > HQ", "Laptop")
    # users_id_tech is a person (owner rule): the group in charge is the owner
    assert (c.status, c.owner, c.criticality, c.environment) == ("In use", "IT Paris", None, None)
    assert c.raw["serial"] == "GL-10" and c.raw["_networkports"]["NetworkPortEthernet"][0]["name"] == "eth0"
    data = pick_fields(ASSET_FIELDS["glpi"], c.raw)
    assert (data["inventory_source"], data["group"], data["tech_group"], data["uuid"], data["tco"]) == \
        ("GLPI Native Inventory", "Finance", "IT Paris", "4201F465-0010", "120.5000")
    allf = flatten_record(c.raw)
    assert allf["_networkports.NetworkPortEthernet.0.mac"] == "00:50:56:00:00:0a"
    assert "Marie" not in str(allf) and "Luc" not in str(allf) and "mmartin" not in str(allf)  # people dropped


def test_server_error_is_clean(glpi):
    m, _ = glpi
    m.route("GET", f"{API}/Computer", reply=(500, ["ERROR", "SQL error"]))
    m.routes.insert(0, m.routes.pop())
    with pytest.raises(RuntimeError, match=r"Computer read failed \(500\)"):
        _a(m.base).fetch_cis()
