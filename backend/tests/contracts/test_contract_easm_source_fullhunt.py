"""Contract: FullHunt API v1 (docs.fullhunt.io). `X-API-KEY` header.
GET /api/v1/auth/status; GET /api/v1/domain/{domain}/details -> {domain, hosts: [host objects], metadata}
in one unpaged reply (field names: github.com/fullhunt/fullhunt-skill endpoints.md; docs.fullhunt.io refuses)."""
import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock, header

KEY = "fh-key-1"


@pytest.fixture()
def fh(monkeypatch):
    state = {"fail": False}
    auth = header("X-API-KEY", KEY)
    m = VendorMock("fullhunt.io")

    def subs(r):
        if state["fail"]:
            return 500, {"message": "error", "status": 500}
        return {"domain": "bank.com", "status": 200, "message": "",
                "metadata": {"all_results_count": 3, "available_results_for_user": 3, "domain": "bank.com"},
                "hosts": [{"host": h, "domain": h.split(".", 1)[-1], "ip_address": "203.0.113.70",
                           "network_ports": [443], "is_live": True} for h in ("sso.bank.com", "api.bank.com", "notbank.com")]}

    m.route("GET", "/api/v1/auth/status", auth=auth, reply={"status": 200, "user": {"email": "secops@bank.com"}})
    m.route("GET", "/api/v1/domain/bank.com/details", auth=auth, reply=subs)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def test_test_connection(fh):
    assert_test_connection("fullhunt", {"api_key": KEY}, {"api_key": "wrong-key"}, KEY)


def test_collector_maps_hosts(fh, monkeypatch):
    assert set(collect(monkeypatch, "fullhunt", {"api_key": KEY})) == {"sso.bank.com", "api.bank.com"}


def test_server_error_is_clean(fh):
    _, state = fh
    state["fail"] = True
    assert_server_error("fullhunt", {"api_key": KEY}, KEY)
