"""Zulip collab connector: catalogue entry + offline behaviour (wire contract: tests/contracts/test_contract_collab_zulip.py)."""
import pytest

from grc.modules.connectors.base import CollabMessage
from grc.modules.connectors.providers import zulip
from grc.modules.connectors.registry import get_provider_meta

from tests._connector_fakes import FakeHTTP, FakeResp

SECRET = "zulip-key-SECRET"


def _a(**cfg):
    return zulip.ZulipAdapter(console_url="https://bank.zulipchat.com",
                              credentials={"bot_email": "bot@bank.zulipchat.com", "api_key": SECRET},
                              config={"default_channel": "security", **cfg})


def test_registered_collab_not_beta_with_secret_key():
    meta = get_provider_meta("zulip")
    assert meta is zulip.META and meta.category == "collab" and meta.beta is False and meta.docs_url
    fields = {f.key: f for f in meta.fields}
    assert fields["api_key"].kind == "password" and fields["api_key"].is_credential
    assert not fields["default_channel"].is_credential and not fields["topic"].is_credential


def test_send_uses_basic_auth_form_and_caps_topic(monkeypatch):
    fake = FakeHTTP(monkeypatch)
    fake.add("POST", "/api/v1/messages", json={"result": "success", "msg": "", "id": 7})
    assert _a(topic="t" * 80).send_message("", CollabMessage(title="T", body_markdown="B")) == "7"
    url, kw = fake.last("POST", "/api/v1/messages")
    assert url == "https://bank.zulipchat.com/api/v1/messages" and kw["auth"] == ("bot@bank.zulipchat.com", SECRET)
    assert kw["data"]["topic"] == "t" * 60 and kw["data"]["to"] == "security" and kw["verify"] is True


def test_result_error_and_missing_config_are_clean(monkeypatch):
    fake = FakeHTTP(monkeypatch)
    fake.add("GET", "/users/me", json={"result": "error", "code": "BAD_EVENT_QUEUE_ID"})
    r = _a().test_connection()
    assert not r.success and "BAD_EVENT_QUEUE_ID" in r.message and SECRET not in r.message
    with pytest.raises(RuntimeError, match="no channel"):
        _a(default_channel="").send_message("", CollabMessage(title="T", body_markdown="B"))
    assert _a().list_recent_recordings() == []
    assert not zulip.ZulipAdapter(console_url="", credentials={}, config={}).test_connection().success
