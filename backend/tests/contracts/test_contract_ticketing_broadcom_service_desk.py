"""Contract: CA Service Desk Manager REST Web Services (/caisd-rest), via the strict CA SDM mock in
tests/ca_sdm_mock.py (X-AccessKey from POST /rest_access with Basic auth, X-Obj-Attrs validated,
collections paged by start/size, keys expire -> re-login). The deeper end-to-end proofs live in
tests/test_broadcom_connectors.py; this file holds the contract minimum for the ticketing side."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.broadcom_service_desk import BroadcomServiceDeskAdapter
from tests import ca_sdm_mock as mock


@pytest.fixture()
def sdm(monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", "127.0.0.1")
    srv, state, url = mock.serve()
    yield state, url
    srv.shutdown()


def _a(url, pwd=mock.PASSWORD, **cfg):
    return BroadcomServiceDeskAdapter(console_url=url, credentials={"username": mock.USER, "password": pwd},
                                      config=cfg)


def test_test_connection_ok_and_bad_password(sdm):
    _, url = sdm
    assert _a(url).test_connection().success
    bad = _a(url, "Wrong-Pass-9").test_connection()
    assert not bad.success and "(401)" in bad.message and "Wrong-Pass-9" not in bad.message


def test_push_batched_status_sync_close_and_relogin(sdm):
    state, url = sdm
    a = _a(url, default_group="Security Operations")
    refs = [a.create_ticket(TicketRequest(kind="vulnerability", summary=f"CVE-2026-{i}", description="Patch",
                                          severity="critical", external_id=str(i))) for i in range(30)]
    row = next(r for r in state.objs["in"] if r["ref_num"] == refs[0])
    assert row["priority"] == {"@COMMON_NAME": "1"} and row["group"] == {"@COMMON_NAME": "Security Operations"}
    logins = state.logins
    state.expire_keys()
    before = state.requests.count("GET in")
    st = a.fetch_statuses(refs)
    assert len(st) == 30 and {s.normalised_status for s in st} == {"new"}
    assert state.requests.count("GET in") - before >= 2 and state.logins == logins + 1  # 25-ref batches, re-login
    assert a.close_ticket(refs[0], "patched")
    assert a.fetch_statuses([refs[0]])[0].normalised_status == "resolved"


def test_rejected_request_is_clean(sdm):
    _, url = sdm
    with pytest.raises(RuntimeError, match=r"\(400\)"):
        _a(url, status_field="no_such_attr").fetch_statuses(["1001"])
