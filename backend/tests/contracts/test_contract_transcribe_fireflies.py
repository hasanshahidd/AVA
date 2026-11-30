"""Contract: Fireflies.ai GraphQL API (docs.fireflies.ai/graphql-api). POST https://api.fireflies.ai/graphql,
`Authorization: Bearer <api key>`. `user { user_id email }`; `transcripts(limit, skip, fromDate)` with limit
at most 50, `skip` paging older ones. Transcript: date (epoch ms), duration (minutes), participants,
summary.action_items (ONE newline-separated String), sentences. A bad key answers a GraphQL error with
code auth_failed; outages answer 5xx."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.fireflies import FirefliesAdapter
from tests.vendor_mock import VendorMock

KEY = "ff-SECRET"


def _t(i):
    return {"id": f"ff{i}", "title": f"Risk committee {i}", "date": 1732780800000 + i * 60000, "duration": 47.6,
            "participants": ["cro@bank.example", "ciso@bank.example"],
            "summary": {"overview": f"Overview {i}", "bullet_gist": None, "keywords": ["risk"],
                        "action_items": "**Ana Lee**\nSend the patch plan (05:12)\n\n**Bob**\nClose CVE-2026-1 (11:40)"},
            "sentences": [{"speaker_name": "Ana Lee", "text": "Opening.", "start_time": 0.0},
                          {"speaker_name": "Ana Lee", "text": "Item one.", "start_time": 2.0},
                          {"speaker_name": "Bob", "text": "Agreed.", "start_time": 4.0}]}


ALL = [_t(i) for i in range(60)]


@pytest.fixture()
def ff(monkeypatch):
    st = {"fail": False}
    m = VendorMock("api.fireflies.ai")

    def graphql(r):
        if st["fail"]:
            return 503, b"upstream unavailable"
        if r.headers.get("authorization") != f"Bearer {KEY}":
            return {"data": None, "errors": [{"message": "Invalid API key", "code": "auth_failed",
                                              "extensions": {"code": "auth_failed", "status": 401}}]}
        q, v = r.json["query"], r.json.get("variables") or {}
        if "user {" in q:
            return {"data": {"user": {"user_id": "u1", "email": "sec@bank.example"}}}
        if (v.get("limit") or 0) > 50:
            return {"data": None, "errors": [{"message": "limit must be <= 50", "code": "invalid_arguments"}]}
        if v.get("fromDate") and not v["fromDate"].endswith("Z"):
            return {"data": None, "errors": [{"message": "fromDate must be ISO 8601", "code": "invalid_arguments"}]}
        skip, limit = v.get("skip") or 0, v.get("limit") or 50
        return {"data": {"transcripts": ALL[skip:skip + limit]}}

    m.route("POST", "/graphql", json={"query"}, reply=graphql)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(key=KEY):
    return FirefliesAdapter(console_url=None, credentials={"api_key": key}, config={})


def test_test_connection_and_bad_key(ff):
    assert _a().test_connection().details == {"user_email": "sec@bank.example"}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (auth_failed)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_pages_with_skip_and_maps(ff):
    m, _ = ff
    out = _a().fetch_transcripts(since=datetime(2026, 11, 1, tzinfo=timezone.utc), limit=55)
    assert len(out) == 55 and [t.source_id for t in out[49:51]] == ["ff49", "ff50"]
    calls = [c.json["variables"] for c in m.requests_to("/graphql")]
    assert [(v["limit"], v["skip"]) for v in calls] == [(50, 0), (50, 50)] and calls[0]["fromDate"] == "2026-11-01T00:00:00Z"
    t = out[0]
    assert t.started_at == datetime(2024, 11, 28, 8, 0, tzinfo=timezone.utc) and t.duration_minutes == 48
    assert t.attendees == ["cro@bank.example", "ciso@bank.example"] and t.summary == "Overview 0"
    assert t.action_items == ["Ana Lee: Send the patch plan (05:12)", "Bob: Close CVE-2026-1 (11:40)"]
    assert t.transcript_markdown == "**Ana Lee:**\nOpening.\nItem one.\n\n**Bob:**\nAgreed."


def test_server_error_is_clean(ff):
    _, st = ff
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"GraphQL query failed \(503\)"):
        _a().fetch_transcripts()
