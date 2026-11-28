"""Contract: AssemblyAI v2 (assemblyai.com/docs/api-reference/transcripts). Header `authorization: <key>`.
GET /v2/transcript?limit&status[&before_id] (limit at most 200, newest first) -> {page_details: {prev_url ...},
transcripts: [...]}; prev_url points at OLDER transcripts. GET /v2/transcript/{id} -> text, utterances,
audio_duration, summary. 401 for a bad key."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timedelta, timezone

import pytest

from grc.modules.connectors.providers.assemblyai import AssemblyAiAdapter
from tests.vendor_mock import VendorMock, header

KEY = "aai-SECRET"
API = "https://api.assemblyai.com"
T0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
ITEMS = [{"id": f"tx{i}", "status": "completed", "audio_url": f"https://media.bank.example/board-{i}.m4a",
          "created": (T0 - timedelta(days=i)).isoformat().replace("+00:00", "Z"),
          "completed": (T0 - timedelta(days=i) + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
          "resource_url": f"{API}/v2/transcript/tx{i}"} for i in range(5)]


@pytest.fixture()
def aai(monkeypatch):
    st = {"fail": False}
    m = VendorMock("api.assemblyai.com")
    auth = header("authorization", KEY)

    def listing(r):
        if st["fail"]:
            return 500, {"error": "Internal server error"}
        limit = int(r.query.get("limit") or 10)
        if limit > 200 or r.query.get("status") not in (None, "queued", "processing", "completed", "error"):
            return 400, {"error": "Invalid query"}
        start = next(i for i, t in enumerate(ITEMS) if t["id"] == r.query["before_id"]) + 1 if r.query.get("before_id") else 0
        page = ITEMS[start:start + 2]  # the API pages small here so the adapter must follow prev_url
        prev = f"{API}/v2/transcript?limit={limit}&status=completed&before_id={page[-1]['id']}" if page else None
        return {"page_details": {"limit": limit, "result_count": len(page), "current_url": "", "prev_url": prev,
                                 "next_url": None}, "transcripts": page}

    def one(r):
        n = int(r.match.group(1))
        return {"id": f"tx{n}", "status": "completed", "audio_url": ITEMS[n]["audio_url"], "audio_duration": 2712,
                "text": "Quorum confirmed. Agreed.", "summary": "- Quorum confirmed" if n == 0 else None,
                "utterances": [{"speaker": "A", "text": "Quorum confirmed.", "start": 0, "end": 1500},
                               {"speaker": "B", "text": "Agreed.", "start": 1600, "end": 2100}]}

    m.route("GET", "/v2/transcript", auth=auth, query={"limit", "status", "before_id", "after_id", "created_on"}, reply=listing)
    m.route("GET", r"/v2/transcript/tx(\d)", auth=auth, reply=one)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(key=KEY):
    return AssemblyAiAdapter(console_url=None, credentials={"api_key": key}, config={})


def test_test_connection_and_bad_key(aai):
    assert _a().test_connection().details == {"has_transcripts": True}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_follows_prev_url_until_since(aai):
    m, _ = aai
    out = _a().fetch_transcripts(since=T0 - timedelta(days=2, hours=12))
    assert [t.source_id for t in out] == ["tx0", "tx1", "tx2"]
    assert [c.query.get("before_id") for c in m.requests_to("/v2/transcript")] == [None, "tx1"]
    t = out[0]
    assert t.title == "board-0.m4a" and t.duration_minutes == 45 and t.summary == "- Quorum confirmed"
    assert t.attendees == ["Speaker A", "Speaker B"]
    assert t.transcript_markdown == "**Speaker A:**\nQuorum confirmed.\n\n**Speaker B:**\nAgreed."
    assert t.ended_at == T0 + timedelta(minutes=5)


def test_server_error_is_clean(aai):
    _, st = aai
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list transcripts failed \(500\)"):
        _a().fetch_transcripts()
