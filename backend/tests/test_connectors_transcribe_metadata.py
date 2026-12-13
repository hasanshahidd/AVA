"""Transcription connectors keep each transcript's documented metadata (language, confidence, models,
durations, feature switches, speaker count) on the sync history, never its text or people's e-mails.
Offline (FakeHTTP); payloads follow AssemblyAI's Transcript object and Fireflies' Transcript type."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import assemblyai, fireflies
from tests._connector_fakes import FakeHTTP, FakeResp


@pytest.fixture()
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def _conn(provider, **cfg):
    return SimpleNamespace(id=3, tenant_id=1, category="transcribe", integration_type=provider,
                           provider_config=cfg, last_sync_at=datetime(2026, 11, 1))


AAI = {"id": "a1", "status": "completed", "audio_url": "https://cdn.bank.example/alco.m4a?sig=SIGNED",
       "audio_duration": 1800, "language_code": "en_us", "language_confidence": 0.97, "confidence": 0.91,
       "speech_model_used": "universal", "speaker_labels": True, "speakers_expected": 3, "punctuate": True,
       "format_text": True, "redact_pii": False, "metadata": {"warnings": [{"message": "low volume"}]},
       "webhook_url": "https://hooks.bank.example/x?token=HOOK", "text": "Rates held. Noted.",
       "words": [{"text": "Rates"}], "summary": "- Rates held",
       "utterances": [{"speaker": "A", "text": "Rates held."}, {"speaker": "B", "text": "Noted."}]}


def test_assemblyai_metadata_reaches_the_sync_history_without_text(fake):
    fake.add("GET", "/v2/transcript/a1", FakeResp(json=AAI))
    fake.add("GET", "/v2/transcript", FakeResp(json={"transcripts": [
        {"id": "a1", "status": "completed", "created": "2026-11-24T09:00:00", "completed": "2026-11-24T09:05:00"}],
        "page_details": {}}))
    a = assemblyai.META.adapter_cls(console_url=None, credentials={"api_key": "k"}, config={})
    res = sync_runner._sync_transcribe(a, _conn("assemblyai"), None)
    assert res.success, res.errors
    fields = res.details["transcripts"][0]["fields"]
    assert fields["language_code"] == "en_us" and fields["confidence"] == 0.91 and fields["speech_model_used"] == "universal"
    assert fields["speaker_count"] == 2 and fields["metadata.warnings.0.message"] == "low volume"
    for leak in ("Rates held", "SIGNED", "HOOK"):                          # text, signed media and webhook URLs
        assert leak not in str(res.details)
    assert res.details["unmatched"] == {"transcripts": 1}                 # no committee configured: counted


def _ff_routes(fake, *, plan_allows_metadata=True):
    def graphql(m, u, kw):
        q = kw["json"]["query"]
        if "analytics" in q and not plan_allows_metadata:
            return FakeResp(json={"errors": [{"code": "require_business_plan", "message": "Upgrade"}]})
        t = {"id": "f1", "title": "ALCO", "date": 1764000000000, "duration": 42.5, "participants": ["jane@bank.example"],
             "summary": {"overview": "Rates held", "action_items": "", "keywords": ["rates"], "meeting_type": "Board"},
             "sentences": [{"speaker_name": "Jane", "text": "Rates held.", "start_time": 0}]}
        if "analytics" in q:
            t.update({"privacy": "team", "calendar_type": "google", "is_live": False, "speakers": [{"id": "s1"}],
                      "meeting_info": {"fred_joined": True, "silent_meeting": False, "summary_status": "processed"},
                      "analytics": {"sentiments": {"positive_pct": 60}, "speakers": [{"speaker_id": "s1", "word_count": 120}]}})
        return FakeResp(json={"data": {"transcripts": [t]}})
    fake.add("POST", "api.fireflies.ai/graphql", graphql)


def test_fireflies_metadata_kept_and_a_plan_gated_field_is_a_note(fake):
    _ff_routes(fake)
    a = fireflies.META.adapter_cls(console_url=None, credentials={"api_key": "k"}, config={})
    res = sync_runner._sync_transcribe(a, _conn("fireflies"), None)
    fields = res.details["transcripts"][0]["fields"]
    assert fields["meeting_info.summary_status"] == "processed" and fields["analytics.sentiments.positive_pct"] == 60
    assert fields["summary.meeting_type"] == "Board" and fields["speaker_count"] == 1 and fields["privacy"] == "team"
    assert "jane@" not in str(res.details) and "Rates held" not in str(res.details)

    fake.routes.clear()
    _ff_routes(fake, plan_allows_metadata=False)
    res = sync_runner._sync_transcribe(a, _conn("fireflies"), None)
    assert res.success and res.items_pulled == 1                          # the transcripts still come in
    assert res.details["extra_reads"]["transcript metadata"].startswith("not read: ")
