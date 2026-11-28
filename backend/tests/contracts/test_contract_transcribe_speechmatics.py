"""Contract: Speechmatics Batch API v2 (docs.speechmatics.com/api-ref/batch). Bearer API key.
GET /v2/jobs?limit[&created_before][&include_deleted] (newest first, limit 1..100) -> {"jobs": [...]};
GET /v2/jobs/{id}/transcript?format=json-v2 -> results[] of words/punctuation with alternatives[0].speaker.
401 for a bad key."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timedelta, timezone

import pytest

from grc.modules.connectors.providers.speechmatics import SpeechmaticsAdapter
from tests.vendor_mock import VendorMock, bearer

KEY = "sm-SECRET"
T0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def _ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


JOBS = [{"id": f"sm{i:03d}", "created_at": _ts(T0 - timedelta(hours=i)), "data_name": f"board-{i}.wav",
         "duration": 2400, "status": "done" if i % 50 == 0 else "running"} for i in range(150)]


def _w(content, speaker, kind="word"):
    return {"type": kind, "start_time": 0.0, "end_time": 0.5, "alternatives": [{"content": content, "speaker": speaker}]}


@pytest.fixture()
def sm(monkeypatch):
    st = {"fail": False}
    m = VendorMock("asr.api.speechmatics.com")
    auth = bearer(KEY)

    def jobs(r):
        if st["fail"]:
            return 500, {"code": 500, "error": "Internal Server Error"}
        limit = int(r.query.get("limit") or 100)
        if not 1 <= limit <= 100:
            return 400, {"code": 400, "error": "limit must be between 1 and 100"}
        before = r.query.get("created_before")
        rows = [j for j in JOBS if not before or j["created_at"] < before]
        return {"jobs": rows[:limit]}

    def transcript(r):
        if r.query.get("format") not in (None, "json-v2"):
            return 400, {"code": 400, "error": "unsupported format"}
        return {"format": "2.9", "results": [_w("Quorum", "S1"), _w("confirmed", "S1"), _w(".", "S1", "punctuation"),
                                             _w("Agreed", "S2"), _w(".", "S2", "punctuation")]}

    m.route("GET", "/v2/jobs", auth=auth, query={"limit", "created_before", "include_deleted"}, reply=jobs)
    m.route("GET", r"/v2/jobs/sm\d+/transcript", auth=auth, query={"format"}, reply=transcript)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(key=KEY):
    return SpeechmaticsAdapter(console_url=None, credentials={"api_key": key}, config={})


def test_test_connection_and_bad_key(sm):
    assert _a().test_connection().details == {"has_jobs": True}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_pages_with_created_before_until_since(sm):
    m, _ = sm
    out = _a().fetch_transcripts(since=T0 - timedelta(hours=120))
    assert [t.source_id for t in out] == ["sm000", "sm050", "sm100"]
    assert [c.query.get("created_before") for c in m.requests_to("/v2/jobs")] == [None, JOBS[99]["created_at"]]
    t = out[0]
    assert t.title == "board-0.wav" and t.duration_minutes == 40 and t.attendees == ["Speaker S1", "Speaker S2"]
    assert t.transcript_markdown == "**Speaker S1:**\nQuorum confirmed.\n\n**Speaker S2:**\nAgreed."


def test_server_error_is_clean(sm):
    _, st = sm
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list jobs failed \(500\)"):
        _a().fetch_transcripts()
