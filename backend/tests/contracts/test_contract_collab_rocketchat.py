"""Contract: Rocket.Chat REST API v1 (developer.rocket.chat/apidocs). Personal access token in the
X-Auth-Token + X-User-Id headers. GET /api/v1/me; POST /api/v1/chat.postMessage {roomId | channel, text}
-> {"success": true, "message": {...}}. Rocket.Chat answers 401 {"status": "error"} for bad tokens and 400
{"success": false, "error": "error-invalid-channel"} for an unknown room. No paginated path (push only)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import CollabMessage
from grc.modules.connectors.providers.rocketchat import RocketChatAdapter
from tests.vendor_mock import VendorMock

USER, TOKEN = "uid-1", "rc-SECRET"
MSG = CollabMessage(title="Critical CVE", body_markdown="Patch web01")


@pytest.fixture()
def rc(monkeypatch):
    st = {"fail": False}
    m = VendorMock()

    def authed(r):
        return r.headers.get("x-auth-token") == TOKEN and r.headers.get("x-user-id") == USER

    def me(r):
        if not authed(r):
            return 401, {"status": "error", "message": "You must be logged in to do this."}
        return {"_id": USER, "username": "caiva", "success": True}

    def post(r):
        if not authed(r):
            return 401, {"status": "error", "message": "You must be logged in to do this."}
        if st["fail"]:
            return 500, {"success": False, "error": "Internal server error"}
        target = r.json.get("roomId") or r.json.get("channel")
        if target not in ("GENERAL", "#security"):
            return 400, {"success": False, "error": "error-invalid-channel"}
        return {"success": True, "channel": target, "message": {"_id": "msg-1", "msg": r.json["text"]}}

    m.route("GET", "/api/v1/me", reply=me)
    m.route("POST", "/api/v1/chat.postMessage", json={"text"}, reply=post)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(base, token=TOKEN):
    return RocketChatAdapter(console_url=base, credentials={"auth_token": token, "user_id": USER}, config={})


def test_test_connection_and_bad_token(rc):
    m, _ = rc
    assert _a(m.base).test_connection().details == {"user_id": USER, "username": "caiva"}
    bad = _a(m.base, "wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_post_by_channel_name_and_room_id(rc):
    m, _ = rc
    assert _a(m.base).send_message("#security", MSG) == "msg-1"
    assert _a(m.base).send_message("GENERAL", MSG) == "msg-1"
    sent = [c.json for c in m.requests_to("/api/v1/chat.postMessage")]
    assert sent[0]["channel"] == "#security" and sent[1]["roomId"] == "GENERAL"
    with pytest.raises(RuntimeError, match=r"chat.postMessage failed \(400\)"):
        _a(m.base).send_message("NOPE", MSG)


def test_server_error_is_clean(rc):
    m, st = rc
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"chat.postMessage failed \(500\)"):
        _a(m.base).send_message("GENERAL", MSG)
