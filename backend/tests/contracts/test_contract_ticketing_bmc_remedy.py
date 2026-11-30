"""Contract: BMC Helix ITSM / AR System REST API (docs.bmc.com, "REST API overview").
POST /api/jwt/login (form username, password) -> AR-JWT token as text; `Authorization: AR-JWT <tok>`;
POST /api/arsys/v1/entry/HPD:IncidentInterface_Create?fields=values(Incident Number) {"values": {...}}
(unknown field names -> 400 AR error list); GET /api/arsys/v1/entry/HPD:IncidentInterface?q=&offset=&limit=
-> {"entries": [{"values", "_links": {"self": [{"href"}]}}]}; PUT .../{entryId} -> 204. A join form's entry
id is not the Incident Number, so updates must use the self link."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import re
from urllib.parse import unquote

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.bmc_remedy import BmcRemedyAdapter
from tests.vendor_mock import VendorMock, no_auth

USER, PASSWORD = "caiva_svc", "ar-pass-1"
CREATE_FIELDS = {"z1D_Action", "Description", "Detailed_Decription", "Impact", "Urgency", "Status",
                 "Reported Source", "Service_Type", "First_Name", "Last_Name", "Company", "Assigned Group"}
REQUIRED = {"z1D_Action", "Description", "Impact", "Urgency", "Status", "Reported Source", "Service_Type",
            "First_Name", "Last_Name"}


@pytest.fixture()
def ar(monkeypatch):
    st = {"tokens": set(), "logins": 0, "inc": {}}
    m = VendorMock()

    def login(r):
        if (r.form.get("username"), r.form.get("password")) != (USER, PASSWORD):
            return 401, [{"messageType": "ERROR", "messageNumber": 623, "messageText": "Authentication failed"}]
        st["logins"] += 1
        tok = f"jwt-{st['logins']}"
        st["tokens"].add(tok)
        return 200, tok.encode()

    authed = lambda r: r.headers.get("authorization", "").startswith("AR-JWT ") and \
        r.headers["authorization"][7:] in st["tokens"]  # noqa: E731

    def create(r):
        vals = (r.json or {}).get("values") or {}
        unknown = set(vals) - CREATE_FIELDS
        if unknown or REQUIRED - set(vals) or r.query.get("fields") != "values(Incident Number)":
            return 400, [{"messageType": "ERROR", "messageText": f"Field error {sorted(unknown or REQUIRED - set(vals))}"}]
        num = f"INC{len(st['inc']) + 1:012d}"
        st["inc"][num] = {"Incident Number": num, "Status": vals["Status"], "Resolution": None, **vals}
        return 201, {"values": {"Incident Number": num}}

    def query(r):
        nums = re.findall(r"'Incident Number' = \"([^\"]+)\"", r.query.get("q", ""))
        hits = [v for k, v in st["inc"].items() if k in nums]
        off, lim = int(r.query.get("offset", 0)), int(r.query.get("limit", 1000))
        return {"entries": [{"values": {k: v[k] for k in ("Incident Number", "Status", "Resolution")},
                             "_links": {"self": [{"href": f"{m.base}/api/arsys/v1/entry/HPD:IncidentInterface/"
                                                          f"{v['Incident Number']}|{v['Incident Number']}"}]}}
                            for v in hits[off:off + lim]]}

    def put(r):
        num, _, again = unquote(r.match.group(1)).partition("|")
        if num not in st["inc"] or again != num:
            return 404, [{"messageType": "ERROR", "messageText": "Entry does not exist"}]
        st["inc"][num].update(r.json["values"])
        return 204, None

    m.route("POST", "/api/jwt/login", auth=no_auth, form={"username": None, "password": None}, reply=login)
    m.route("POST", "/api/jwt/logout", auth=authed, reply=lambda r: (204, None))
    m.route("POST", "/api/arsys/v1/entry/HPD:IncidentInterface_Create", auth=authed, json={"values"},
            required={"fields"}, reply=create)
    m.route("GET", "/api/arsys/v1/entry/HPD:IncidentInterface", auth=authed, required={"q"},
            query={"offset", "limit", "fields"}, reply=query)
    m.route("PUT", r"/api/arsys/v1/entry/HPD:IncidentInterface/(.+)", auth=authed, json={"values"}, reply=put)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(base, password=PASSWORD):
    return BmcRemedyAdapter(console_url=base, credentials={"username": USER, "password": password},
                            config={"customer_first_name": "Sec", "customer_last_name": "Ops"})


def test_test_connection_ok_and_bad_password(ar):
    m, _ = ar
    assert _a(m.base).test_connection().success
    assert len(m.requests_to("/api/jwt/logout")) == 1  # test token released
    bad = _a(m.base, "wrong-pw").test_connection()
    assert not bad.success and "login failed (401)" in bad.message and "wrong-pw" not in bad.message


def test_push_paged_status_sync_close_and_relogin(ar):
    m, st = ar
    a = _a(m.base)
    num = a.create_ticket(TicketRequest(kind="vulnerability", summary="CVE-2026-3 on app01", description="Patch",
                                        severity="critical", external_id="9", extra_fields={"cve_id": "CVE-2026-3"}))
    inc = st["inc"][num]
    assert inc["Impact"] == "1-Extensive/Widespread" and inc["Urgency"] == "1-Critical"
    assert inc["Description"] == "CVE-2026-3 on app01" and "CAIVA vulnerability #9" in inc["Detailed_Decription"]
    nums = [num] + [a.create_ticket(TicketRequest(kind="vulnerability", summary=f"s{i}", description="d",
                                                  severity="low", external_id=str(i))) for i in range(149)]
    st["tokens"].clear()  # AR-JWT expired -> one re-login
    s = a.fetch_statuses(nums)
    assert len(s) == 150 and {x.normalised_status for x in s} == {"new"} and st["logins"] == 2
    assert a.close_ticket(num, "patched")
    assert st["inc"][num]["Status"] == "Resolved" and st["inc"][num]["Resolution"] == "patched"
    assert next(x for x in a.fetch_statuses([num])).normalised_status == "resolved"
    assert a.update_ticket("INC999999999999", {"Status": "Closed"}) is False  # unknown incident


def test_server_error_is_clean(ar):
    m, _ = ar
    m.route("POST", "/api/arsys/v1/entry/HPD:IncidentInterface_Create",
            reply=(500, [{"messageType": "ERROR", "messageText": "ARERR 9351 server busy"}]))
    m.routes.insert(0, m.routes.pop())
    st_a = _a(m.base)
    st_a.oauth_tokens["ar_jwt"] = "x"
    with pytest.raises(RuntimeError, match=r"create_ticket failed \(500\): ARERR 9351"):
        st_a.create_ticket(TicketRequest(kind="vulnerability", summary="s", description="d", severity="low",
                                         external_id="1"))
