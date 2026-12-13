"""AssemblyAI transcripts → committee meeting minutes.

Picks up completed transcripts (recordings the organisation submitted to
AssemblyAI) with speaker labels and, when requested at submit time, the
summary. Auth header: `authorization: <api key>`.

  * GET /v2/transcript?status=completed&limit     (newest first; page_details.prev_url → older)
  * GET /v2/transcript/{id}                        (text, utterances, audio_duration, summary)

API reference: https://www.assemblyai.com/docs/api-reference/transcripts/list
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional

from ..base import MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, committee_field, http, iso, parse_dt, probe
from ._collab_reads import without
from ._vtt import speaker_markdown, speakers
from .revai import media_title

logger = logging.getLogger(__name__)

LABEL = "AssemblyAI"
DEFAULT_BASE = "https://api.assemblyai.com"
# The Transcript object minus its text (already in the minutes, and spoken words name people), the media /
# webhook URLs (signed links, webhook secrets) and the deprecated summary copies: every other documented
# field (language, confidence, speech model, durations, feature switches, warnings ...) is kept as metadata.
_NOT_METADATA = ("text", "words", "utterances", "unredacted_text", "unredacted_words", "unredacted_utterances",
                 "chapters", "summary", "auto_highlights_result", "entities", "sentiment_analysis_results",
                 "content_safety_labels", "iab_categories_result", "translated_texts", "speech_understanding",
                 "prompt", "keyterms_prompt", "word_boost", "custom_spelling", "audio_url", "webhook_url",
                 "webhook_auth_header_name", "webhook_auth_header_value")


class AssemblyAiAdapter(TranscribeAdapter):
    provider = "assemblyai"

    def _get(self, url: str, action: str, **kw):
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: API key is not configured")
        if not url.startswith("http"):
            url = f"{base_url(self.config.get('base_url') or DEFAULT_BASE, LABEL)}{url}"
        return check(http("GET", url, label=LABEL, verify=self.verify_ssl,
                          headers={"authorization": key}, **kw), LABEL, action).json()

    def test_connection(self):
        def go():
            body = self._get("/v2/transcript", "list transcripts", params={"limit": 1})
            return {"has_transcripts": bool(body.get("transcripts"))}
        return probe(LABEL, go, "Authenticated to AssemblyAI.")

    def fetch_transcripts(self, *, since: Optional[datetime] = None, limit: int = 50) -> List[MeetingTranscript]:
        floor = parse_dt(iso(since)) if since else None
        url: Optional[str] = "/v2/transcript"
        params: Optional[dict] = {"status": "completed", "limit": min(limit, 200)}
        out: List[MeetingTranscript] = []
        while url and len(out) < limit:
            body = self._get(url, "list transcripts", params=params)
            for item in body.get("transcripts") or []:
                created = parse_dt(item.get("created"))
                if floor and created and created < floor:
                    return out  # newest-first; the rest are older
                if len(out) >= limit:
                    break
                try:
                    out.append(self._transcript(item))
                except Exception:  # noqa: BLE001 — one bad transcript must not kill the pull
                    logger.exception("%s: transcript %s failed", LABEL, item.get("id"))
            url, params = (body.get("page_details") or {}).get("prev_url"), None
        return out

    def _transcript(self, item: dict) -> MeetingTranscript:
        t = self._get(f"/v2/transcript/{item['id']}", "get transcript")
        pairs = [(f"Speaker {u.get('speaker')}", u.get("text") or "") for u in t.get("utterances") or []]
        seconds = t.get("audio_duration")
        return MeetingTranscript(
            source_id=str(t.get("id") or item["id"]),
            title=media_title(t.get("audio_url")) or f"AssemblyAI transcript {item['id']}",
            started_at=parse_dt(item.get("created")),
            ended_at=parse_dt(item.get("completed")),
            duration_minutes=round(seconds / 60) if isinstance(seconds, (int, float)) else None,
            attendees=speakers(pairs),
            transcript_markdown=speaker_markdown(pairs) or (t.get("text") or ""),
            summary=t.get("summary") or None,
            raw={**without(t, _NOT_METADATA), "speaker_count": len(speakers(pairs))},
        )


META = ProviderMeta(
    provider="assemblyai",
    label="AssemblyAI",
    category="transcribe",
    description="Pull completed AssemblyAI transcripts (speaker labels, summary) and file them as committee meeting minutes.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key", kind="password", required=True),
        ProviderField(key="base_url", label="API base URL", kind="url", required=False, is_credential=False,
                      placeholder=DEFAULT_BASE,
                      help_text="Use https://api.eu.assemblyai.com for the EU data region."),
        committee_field(),
    ],
    adapter_cls=AssemblyAiAdapter,
    docs_url="https://www.assemblyai.com/docs/api-reference/transcripts/list",
)
