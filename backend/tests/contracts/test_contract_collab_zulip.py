"""Contract: Zulip REST API (zulip.com/api). HTTP Basic bot-email:api-key.
GET /api/v1/users/me; POST /api/v1/messages form {type=stream, to, topic, content} -> {"result": "success", "id"}.
Zulip answers 401 {"result": "error", "code": "UNAUTHORIZED"} for a bad key and 400
{"code": "STREAM_DOES_NOT_EXIST"} for an unknown channel. No paginated path (push only)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import CollabMessage
from grc.modules.connectors.providers.zulip import ZulipAdapter
from tests.vendor_mock import VendorMock, basic

EMAIL, KEY = "caiva-bot@bank.zulipchat.com", "zulip-SECRET"
MSG = CollabMessage(title="Critical CVE", body_markdown="Patch web01", link_url="https://caiva.example/v/7")


@pytest.fixture()
def zulip(monkeypatch):
    st = {"fail": False}
    m = VendorMock()
    auth = basic(EMAIL, KEY)

    def guard(r):
        return None if auth(r) else (401, {"result": "error", "msg": "Invalid API key", "code": "UNAUTHORIZED"})

    def me(r):
        return guard(r) or {"result": "success", "msg": "", "user_id": 9, "email": EMAIL, "is_bot": True}

    def send(r):
        if guard(r):
            return guard(r)
        if st["fail"]:
            return 502, b"<html>Bad Gateway</html>"
        if r.form["type"] not in ("stream", "channel", "direct", "private"):
            return 400, {"result": "error", "msg": "Invalid message type", "code": "BAD_REQUEST"}
        if r.form["to"] != "security-alerts":
            return 400, {"result": "error", "msg": f"Channel '{r.form['to']}' does not exist",
                         "code": "STREAM_DOES_NOT_EXIST", "stream": r.form["to"]}
        return {"result": "success", "msg": "", "id": 4242}

    m.route("GET", "/api/v1/users/me", reply=me)
    m.route("POST", "/api/v1/messages", form={"type": None, "to": None, "topic": None, "content": None}, reply=send)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(base, key=KEY, **cfg):
    return ZulipAdapter(console_url=base, credentials={"bot_email": EMAIL, "api_key": key},
                        config={"default_channel": "security-alerts", **cfg})


def test_test_connection_and_bad_key(zulip):
    m, _ = zulip
    assert _a(m.base).test_connection().details == {"user_id": 9, "email": EMAIL, "is_bot": True}
    bad = _a(m.base, "wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_send_to_channel_topic_and_unknown_channel(zulip):
    m, _ = zulip
    assert _a(m.base, topic="Vuln alerts").send_message("", MSG) == "4242"
    form = m.requests_to("/api/v1/messages")[0].form
    assert form["type"] == "stream" and form["to"] == "security-alerts" and form["topic"] == "Vuln alerts"
    assert form["content"] == "**Critical CVE**\nPatch web01\n[View in CAIVA](https://caiva.example/v/7)"
    with pytest.raises(RuntimeError, match="send message failed: STREAM_DOES_NOT_EXIST"):
        _a(m.base).send_message("nope", MSG)
    with pytest.raises(RuntimeError, match="no meeting-scheduling API"):
        _a(m.base).schedule_meeting(None)


def test_server_error_is_clean(zulip):
    m, st = zulip
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"send message failed \(502\)"):
        _a(m.base).send_message("security-alerts", MSG)
