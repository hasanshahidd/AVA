"""Contract: Rev.ai Asynchronous API v1 (docs.rev.ai/api/asynchronous/reference). Bearer access token.
GET /speechtotext/v1/account; GET /speechtotext/v1/jobs?limit&starting_after (newest first, limit at most
1000, a JSON array); GET /jobs/{id}/transcript with Accept: application/vnd.rev.transcript.v1.0+json
(406 otherwise). 401 for a bad token."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timedelta, timezone

import pytest

from grc.modules.connectors.providers.revai import RevAiAdapter
from tests.vendor_mock import VendorMock, bearer

TOKEN = "rev-SECRET"
T0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def _job(i):  # newest first; every 40th job is a finished transcription, the rest are in flight / failed
    status = "transcribed" if i % 40 == 0 else ("in_progress" if i % 2 else "failed")
    return {"id": f"j{i:03d}", "status": status, "created_on": (T0 - timedelta(hours=i)).isoformat().replace("+00:00", "Z"),
            "duration_seconds": 1830.5, "name": f"board-{i}.mp3" if i != 40 else None,
            "media_url": "https://media.bank.example/rec/audit-2026-11.mp3", "type": "async"}


JOBS = [_job(i) for i in range(130)]


@pytest.fixture()
def rev(monkeypatch):
    st = {"fail": False}
    m = VendorMock("api.rev.ai")
    auth = bearer(TOKEN)

    def jobs(r):
        if st["fail"]:
            return 500, {"title": "Internal Server Error", "status": 500}
        limit = int(r.query.get("limit") or 100)
        if limit > 1000:
            return 400, {"title": "Invalid limit"}
        after = r.query.get("starting_after")
        start = next(i for i, j in enumerate(JOBS) if j["id"] == after) + 1 if after else 0
        return JOBS[start:start + limit]

    def transcript(r):
        if r.headers.get("accept") != "application/vnd.rev.transcript.v1.0+json":
            return 406, {"title": "Not Acceptable"}
        return {"monologues": [
            {"speaker": 0, "elements": [{"type": "text", "value": "Quorum"}, {"type": "punct", "value": " "},
                                        {"type": "text", "value": "confirmed"}, {"type": "punct", "value": "."}]},
            {"speaker": 1, "speaker_name": "Bob", "elements": [{"type": "text", "value": "Agreed"},
                                                               {"type": "punct", "value": "."}]}]}

    m.route("GET", "/speechtotext/v1/account", auth=auth, reply={"email": "sec@bank.example", "balance_seconds": 36000})
    m.route("GET", "/speechtotext/v1/jobs", auth=auth, query={"limit", "starting_after"}, reply=jobs)
    m.route("GET", r"/speechtotext/v1/jobs/j\d+/transcript", auth=auth, reply=transcript)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(token=TOKEN):
    return RevAiAdapter(console_url=None, credentials={"access_token": token}, config={})


def test_test_connection_and_bad_token(rev):
    assert _a().test_connection().details == {"email": "sec@bank.example", "balance_seconds": 36000}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_pages_with_starting_after_until_since(rev):
    m, _ = rev
    out = _a().fetch_transcripts(since=T0 - timedelta(hours=125))
    assert [t.source_id for t in out] == ["j000", "j040", "j080", "j120"]
    assert [c.query.get("starting_after") for c in m.requests_to("/speechtotext/v1/jobs")] == [None, "j099"]
    t = out[1]
    assert t.title == "audit-2026-11.mp3" and t.duration_minutes == 31 and t.attendees == ["Speaker 0", "Bob"]
    assert t.transcript_markdown == "**Speaker 0:**\nQuorum confirmed.\n\n**Bob:**\nAgreed."
    assert t.started_at == T0 - timedelta(hours=40)


def test_server_error_is_clean(rev):
    _, st = rev
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list jobs failed \(500\)"):
        _a().fetch_transcripts()
