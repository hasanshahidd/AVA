"""Contract: Mattermost API v4 (developers.mattermost.com/api-documentation). Bearer bot / personal
access token. GET /api/v4/users/me (X-Version-Id response header); POST /api/v4/posts {channel_id, message}
-> 201. Mattermost answers 401 for a bad token, 403 when the bot is not in the channel.
No paginated path: this adapter only pushes."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import CollabMessage
from grc.modules.connectors.providers.mattermost import MattermostAdapter
from tests.vendor_mock import VendorMock, bearer

TOKEN = "mm-SECRET"
MSG = CollabMessage(title="Critical CVE", body_markdown="Patch web01", link_url="https://caiva.example/v/7")


@pytest.fixture()
def mm(monkeypatch):
    st = {"fail": False}
    m = VendorMock()

    def post(r):
        if st["fail"]:
            return 500, {"id": "app.post.save.app_error", "status_code": 500}
        if r.json["channel_id"] != "ch1":
            return 403, {"id": "api.context.permissions.app_error", "status_code": 403}
        return 201, {"id": "post1", "channel_id": "ch1", "message": r.json["message"]}

    m.route("GET", "/api/v4/users/me", auth=bearer(TOKEN),
            reply=lambda r: (200, {"id": "u1", "username": "caiva-bot"}, {"X-Version-Id": "9.11.0.1234"}))
    m.route("POST", "/api/v4/posts", auth=bearer(TOKEN), json={"channel_id", "message"}, reply=post)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(base, token=TOKEN):
    return MattermostAdapter(console_url=base, credentials={"access_token": token}, config={"default_channel_id": "ch1"})


def test_test_connection_and_bad_token(mm):
    m, _ = mm
    ok = _a(m.base).test_connection()
    assert ok.success and ok.server_version == "9.11.0.1234" and ok.details["username"] == "caiva-bot"
    bad = _a(m.base, "wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_create_post_and_forbidden_channel(mm):
    m, _ = mm
    assert _a(m.base).send_message("", MSG) == "post1"
    assert m.requests_to("/api/v4/posts")[0].json["message"] == (
        "#### Critical CVE\nPatch web01\n[View in CAIVA](https://caiva.example/v/7)")
    with pytest.raises(RuntimeError, match="authentication rejected \\(403\\)"):
        _a(m.base).send_message("other", MSG)


def test_server_error_is_clean(mm):
    m, st = mm
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"create post failed \(500\)"):
        _a(m.base).send_message("ch1", MSG)
