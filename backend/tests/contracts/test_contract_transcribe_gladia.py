"""Contract: Gladia v2 pre-recorded API (docs.gladia.io/api-reference/v2/pre-recorded). Header `x-gladia-key`.
GET /v2/pre-recorded?offset&limit[&status][&after_date] -> {first, current, next, items}; `next` is the
absolute URL of the following page (null on the last). GET /v2/pre-recorded/{id} -> the job with
result.transcription.utterances, result.summarization.results, result.metadata.audio_duration. 401 for a bad key."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timedelta, timezone

import pytest

from grc.modules.connectors.providers.gladia import GladiaAdapter
from tests.vendor_mock import VendorMock, header

KEY = "gladia-SECRET"
API = "https://api.gladia.io"
T0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
RESULT = {"metadata": {"audio_duration": 2950.2},
          "transcription": {"full_transcript": "Quorum confirmed. Agreed.", "utterances": [
              {"speaker": 0, "text": "Quorum confirmed.", "start": 0.1, "end": 1.4, "channel": 0},
              {"speaker": 1, "text": "Agreed.", "start": 1.6, "end": 2.0, "channel": 0}]},
          "summarization": {"success": True, "is_empty": False, "results": "Quorum confirmed; motion agreed."}}


def _job(i, status="done"):
    created = T0 - timedelta(days=i)
    return {"id": f"gl-{i}", "status": status, "kind": "pre-recorded",
            "created_at": created.isoformat().replace("+00:00", "Z"),
            "completed_at": (created + timedelta(minutes=3)).isoformat().replace("+00:00", "Z"),
            "file": {"filename": f"board-{i}.mp3", "audio_duration": 2950.2},
            "custom_metadata": {"committee": "risk"}, "result": RESULT if i != 1 else None}


JOBS = [_job(0), _job(1), _job(2, status="error"), _job(3), _job(9)]


@pytest.fixture()
def gladia(monkeypatch):
    st = {"fail": False}
    m = VendorMock("api.gladia.io")
    auth = header("x-gladia-key", KEY)

    def listing(r):
        if st["fail"]:
            return 500, {"statusCode": 500, "message": "Internal server error"}
        offset, limit = int(r.query.get("offset") or 0), int(r.query.get("limit") or 20)
        if limit > 100 or r.query.get("status") not in (None, "queued", "processing", "done", "error"):
            return 400, {"statusCode": 400, "message": "Invalid query"}
        rows = [j for j in JOBS if (not r.query.get("status") or j["status"] == r.query["status"])
                and (not r.query.get("after_date") or j["created_at"][:10] >= r.query["after_date"])]
        size = 2  # small pages so the adapter must follow `next`
        page = rows[offset:offset + size]
        qs = lambda o: f"{API}/v2/pre-recorded?offset={o}&limit={limit}&status={r.query.get('status', '')}" + (
            f"&after_date={r.query['after_date']}" if r.query.get("after_date") else "")
        return {"first": qs(0), "current": qs(offset), "next": qs(offset + size) if offset + size < len(rows) else None,
                "items": page}

    m.route("GET", "/v2/pre-recorded", auth=auth, query={"offset", "limit", "status", "after_date", "before_date", "date"},
            reply=listing)
    m.route("GET", r"/v2/pre-recorded/gl-(\d)", auth=auth,
            reply=lambda r: {**_job(int(r.match.group(1))), "result": RESULT})
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(key=KEY):
    return GladiaAdapter(console_url=None, credentials={"api_key": key}, config={})


def test_test_connection_and_bad_key(gladia):
    assert _a().test_connection().details == {"has_jobs": True}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_follows_next_and_maps(gladia):
    m, _ = gladia
    out = _a().fetch_transcripts(since=T0 - timedelta(days=5))
    assert [t.source_id for t in out] == ["gl-0", "gl-1", "gl-3"]  # gl-9 is older than since; gl-2 failed
    assert len(m.requests_to("/v2/pre-recorded")) == 2 and len(m.requests_to(r"/v2/pre-recorded/gl-\d")) == 1
    assert m.requests_to("/v2/pre-recorded")[0].query["after_date"] == "2026-11-23"
    t = out[0]
    assert t.title == "board-0.mp3" and t.duration_minutes == 49 and t.summary == "Quorum confirmed; motion agreed."
    assert t.attendees == ["Speaker 0", "Speaker 1"]
    assert t.transcript_markdown == "**Speaker 0:**\nQuorum confirmed.\n\n**Speaker 1:**\nAgreed."
    assert t.ended_at == T0 + timedelta(minutes=3)


def test_next_link_to_another_host_is_refused(gladia, monkeypatch):
    m, _ = gladia
    monkeypatch.setattr(GladiaAdapter, "_base", lambda self: "https://eu.api.gladia.io")
    with pytest.raises(RuntimeError, match="refusing a pagination link"):
        _a()._get(f"{API}/v2/pre-recorded?offset=2", "list jobs")


def test_server_error_is_clean(gladia):
    _, st = gladia
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list jobs failed \(500\)"):
        _a().fetch_transcripts()
