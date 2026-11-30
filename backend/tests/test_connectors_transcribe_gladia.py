"""Gladia transcription connector: catalogue entry + offline behaviour (wire contract:
tests/contracts/test_contract_transcribe_gladia.py)."""
from grc.modules.connectors.providers import gladia
from grc.modules.connectors.registry import get_provider_meta

from tests._connector_fakes import FakeHTTP

SECRET = "gladia-key-SECRET"


def _a(**cfg):
    return gladia.GladiaAdapter(console_url=None, credentials={"api_key": SECRET}, config=cfg)


def test_registered_transcribe_not_beta_with_committee_field():
    meta = get_provider_meta("gladia")
    assert meta is gladia.META and meta.category == "transcribe" and meta.beta is False and meta.docs_url
    fields = {f.key: f for f in meta.fields}
    assert fields["api_key"].kind == "password" and fields["api_key"].is_credential
    assert "committee_id" in fields and not fields["base_url"].is_credential


def test_list_call_sends_key_header_and_status_filter(monkeypatch):
    fake = FakeHTTP(monkeypatch)
    fake.add("GET", "/v2/pre-recorded", json={"items": [], "next": None})
    assert _a().fetch_transcripts() == []
    url, kw = fake.last("GET", "/v2/pre-recorded")
    assert url == "https://api.gladia.io/v2/pre-recorded" and kw["headers"]["x-gladia-key"] == SECRET
    assert kw["params"] == {"offset": 0, "limit": 50, "status": "done"} and kw["verify"] is True


def test_utterances_missing_falls_back_to_full_transcript(monkeypatch):
    fake = FakeHTTP(monkeypatch)
    fake.add("GET", "/v2/pre-recorded", json={"next": None, "items": [{
        "id": "g1", "status": "done", "created_at": "2026-11-20T09:00:00Z",
        "result": {"transcription": {"full_transcript": "Plain text only.", "utterances": []}}}]})
    t = _a().fetch_transcripts()[0]
    assert t.transcript_markdown == "Plain text only." and t.title == "Gladia job g1" and t.summary is None
    r = gladia.GladiaAdapter(console_url=None, credentials={}, config={}).test_connection()
    assert not r.success and "API key is not configured" in r.message
