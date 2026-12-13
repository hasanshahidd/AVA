"""Contract: CA CMDB `nr` object over CA SDM REST (/caisd-rest), via the strict mock in tests/ca_sdm_mock.py
(unknown X-Obj-Attrs -> 400, collections paged by start/size with @TOTAL_COUNT, key expiry -> re-login).
End-to-end import / push-back proofs live in tests/test_broadcom_connectors.py."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.providers.broadcom_cmdb import BroadcomCmdbAdapter
from grc.modules.connectors.asset_fields import ASSET_FIELDS
from grc.services.connector_asset import flatten_record, pick_fields
from tests import ca_sdm_mock as mock


@pytest.fixture()
def sdm(monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", "127.0.0.1")
    srv, state, url = mock.serve()
    owner = state.add("cnt", {"userid": "jdoe", "last_name": "Doe", "first_name": "Jane"}, cn="Doe, Jane")
    state.add("nr", {"name": "DB-PROD-01", "serial_number": "SN-123", "system_name": "dbprod01",
                     "alarm_id": "10.0.0.5", "delete_flag": 0, "is_ci": 1, "class": {"@COMMON_NAME": "Server"},
                     "status": {"@COMMON_NAME": "Active"}, "resp_contact": {"@COMMON_NAME": owner["@COMMON_NAME"]},
                     "asset_num": "A-0042", "acquire_date": 1609459200, "warranty_end": 1735603200,
                     "product_version": "Gen10", "loc_room": "DC1-R3", "is_asset": 1,
                     "creation_user": "jdoe", "last_mod_by": {"@COMMON_NAME": owner["@COMMON_NAME"]}})
    for i in range(130):  # forces a second page (size=100)
        state.add("nr", {"name": f"vm-{i:03d}", "system_name": f"vm{i:03d}", "delete_flag": 0, "is_ci": 1})
    state.add("nr", {"name": "retired", "delete_flag": 1})
    yield state, url
    srv.shutdown()


def _a(url, pwd=mock.PASSWORD, **cfg):
    return BroadcomCmdbAdapter(console_url=url, credentials={"username": mock.USER, "password": pwd}, config=cfg)


def test_test_connection_ok_and_bad_password(sdm):
    _, url = sdm
    ok = _a(url).test_connection()
    assert ok.success and ok.details["total_records"] == 132  # unfiltered count
    bad = _a(url, "Wrong-Pass-9").test_connection()
    assert not bad.success and "(401)" in bad.message and "Wrong-Pass-9" not in bad.message


def test_paged_import_maps_fields_and_telemetry(sdm):
    state, url = sdm
    state.expire_keys()
    cis = _a(url, owner_attr="resp_contact").fetch_cis()
    assert len(cis) == 131 and "retired" not in {c.name for c in cis}
    db = next(c for c in cis if c.name == "DB-PROD-01")
    assert (db.serial_number, db.host_name, db.ip_address, db.ci_type) == ("SN-123", "dbprod01", "10.0.0.5", "Server")
    # resp_contact names a person: never put on the asset (owner rule), even when an old config maps it
    assert (db.status, db.owner, db.criticality, db.environment) == ("Active", None, None, None)
    data = pick_fields(ASSET_FIELDS["broadcom_cmdb"], db.raw)  # X-Obj-Attrs "*" brings every attribute
    assert (data["asset_num"], data["acquired"], data["warranty_end"], data["product_version"], data["loc_room"]) == \
        ("A-0042", 1609459200, 1735603200, "Gen10", "DC1-R3")
    allf = flatten_record(db.raw)
    assert allf["serial_number"] == "SN-123" and "Doe" not in str(allf) and "jdoe" not in str(allf)


def test_rejected_request_is_clean(sdm):
    _, url = sdm
    with pytest.raises(RuntimeError, match=r"\(400\)"):
        _a(url, ci_filter="delete_flag LIKE 0").fetch_cis()  # X-Obj-Attrs is "*" now; a bad WC still gets 400
