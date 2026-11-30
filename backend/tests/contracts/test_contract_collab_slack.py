"""Contract: Slack Web API (api.slack.com/methods). Bearer bot token. POST /api/auth.test;
POST /api/chat.postMessage {channel, text, blocks}. Slack answers HTTP 200 {"ok": false, "error": ...}
for a bad token (invalid_auth) or an unknown channel (channel_not_found); 5xx on outages.
No paginated path: this adapter only pushes."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import CollabMessage
from grc.modules.connectors.providers.slack import SlackAdapter
from tests.vendor_mock import VendorMock

TOKEN = "xoxb-SECRET-1"
MSG = CollabMessage(title="Critical CVE", body_markdown="Patch web01", severity="critical",
                    link_url="https://caiva.example/vulns/7")


@pytest.fixture()
def slack(monkeypatch):
    st = {"fail": False, "posts": []}
    m = VendorMock("slack.com")

    def authed(r):
        return r.headers.get("authorization") == f"Bearer {TOKEN}"

    def auth_test(r):
        if not authed(r):
            return {"ok": False, "error": "invalid_auth"}
        return {"ok": True, "url": "https://bank.slack.com/", "team": "Bank", "user": "caiva", "team_id": "T1"}

    def post(r):
        if st["fail"]:
            return 503, b"Service Unavailable"
        if not authed(r):
            return {"ok": False, "error": "invalid_auth"}
        if r.json["channel"] != "C0SEC":
            return {"ok": False, "error": "channel_not_found"}
        st["posts"].append(r.json)
        return {"ok": True, "channel": "C0SEC", "ts": "1732780800.000100", "message": {"text": r.json["text"]}}

    m.route("POST", "/api/auth.test", reply=auth_test)
    m.route("POST", "/api/chat.postMessage", json={"channel", "text"}, reply=post)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(token=TOKEN):
    return SlackAdapter(console_url=None, credentials={"bot_token": token}, config={"default_channel": "C0SEC"})


def test_test_connection_and_bad_token(slack):
    ok = _a().test_connection()
    assert ok.success and ok.server_version == "Bank" and ok.details["bot_user"] == "caiva"
    bad = _a("xoxb-wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (invalid_auth)" in bad.message and "wrong-SECRET" not in bad.message


def test_post_message_blocks_and_unknown_channel(slack):
    _, st = slack
    assert _a().send_message("", MSG) == "1732780800.000100"
    block = st["posts"][0]["blocks"][0]["text"]
    assert block["type"] == "mrkdwn" and "<https://caiva.example/vulns/7|View in CAIVA>" in block["text"]
    with pytest.raises(RuntimeError, match="chat.postMessage failed: channel_not_found"):
        _a().send_message("C0OTHER", MSG)


def test_server_error_is_clean(slack):
    _, st = slack
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"chat.postMessage failed \(503\)"):
        _a().send_message("C0SEC", MSG)
