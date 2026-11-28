"""Offline unit tests for the TOPdesk adapter (FakeHTTP, no network). Wire contract:
tests/contracts/test_contract_ticketing_topdesk.py."""
import pytest

from grc.modules.connectors.providers import topdesk
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests._connector_fakes import FakeHTTP

SECRET = "s3cr3t-value"


@pytest.fixture()
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def test_registered_real_not_beta(key="topdesk", cat="ticketing"):
    meta = PROVIDER_REGISTRY[key]
    assert meta.category == cat and meta.beta is False and not meta.internal and meta.docs_url
    for f in meta.fields:
        assert f.is_credential == (f.kind == "password" or f.key == "username")


@pytest.mark.parametrize("inc,norm", [
    ({"closed": True, "completed": True}, "closed"), ({"completed": True}, "resolved"),
    ({"onHold": True}, "on_hold"), ({"processingStatus": {"name": "Logged"}}, "new"),
    ({"processingStatus": {"name": "In progress"}}, "in_progress"),
])
def test_topdesk_status_normalisation(inc, norm):
    assert topdesk._status({"id": "x", **inc}).normalised_status == norm


def test_topdesk_auth_failure_is_clean(fake):
    fake.add("GET", "/tas/api/incidents", status=401, text="Unauthorized")
    a = topdesk.TopdeskAdapter(console_url="https://bank.topdesk.net",
                               credentials={"username": "op", "app_password": SECRET}, config={})
    r = a.test_connection()
    assert not r.success and "authentication rejected" in r.message and SECRET not in r.message
    assert fake.calls[-1][2]["auth"] == ("op", SECRET) and fake.calls[-1][2]["verify"] is True


