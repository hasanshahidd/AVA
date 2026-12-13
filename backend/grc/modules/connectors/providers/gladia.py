"""Gladia pre-recorded transcription jobs → committee meeting minutes.

Picks up finished pre-recorded jobs (recordings the organisation submitted to
Gladia with diarization, and optionally summarization) and their speaker-labelled
utterances. Auth header: `x-gladia-key: <api key>`.

  * GET /v2/pre-recorded?offset&limit&status=done[&after_date]   (`next` URL paging)
  * GET /v2/pre-recorded/{id}       (only for a list item that carries no `result`)

API reference: https://docs.gladia.io/api-reference/v2/pre-recorded/list
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, committee_field, http, iso, parse_dt, probe
from ._collab_reads import without
from ._vtt import speaker_markdown, speakers

logger = logging.getLogger(__name__)

LABEL = "Gladia"
DEFAULT_BASE = "https://api.gladia.io"
_PAGE = 50
# Result blocks holding spoken text (in the minutes already) and the media / callback URLs; the job's other
# documented fields (status, version, kind, timings, file metadata, request switches, languages ...) are kept.
_RESULT_TEXT = ("transcription", "translation", "summarization", "named_entity_recognition", "name_consistency",
                "sentiment_analysis", "audio_to_llm", "sentences", "display_mode", "diarization", "chapterization")
_REQUEST_PRIVATE = ("audio_url", "callback_url", "callback_config", "custom_vocabulary_config", "custom_spelling_config",
                    "audio_to_llm_config", "custom_vocabulary", "custom_spelling")


class GladiaAdapter(TranscribeAdapter):
    provider = "gladia"

    def _base(self) -> str:
        return base_url(self.config.get("base_url") or DEFAULT_BASE, LABEL)

    def _get(self, url: str, action: str, **kw) -> Dict[str, Any]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: API key is not configured")
        if not url.startswith("http"):
            url = f"{self._base()}{url}"
        elif not url.startswith(self._base() + "/"):
            raise RuntimeError(f"{LABEL}: refusing a pagination link to another host")  # never send the key elsewhere
        return check(http("GET", url, label=LABEL, verify=self.verify_ssl,
                          headers={"x-gladia-key": key, "Accept": "application/json"}, **kw), LABEL, action).json()

    def test_connection(self):
        def go():
            body = self._get("/v2/pre-recorded", "list jobs", params={"offset": 0, "limit": 1})
            return {"has_jobs": bool(body.get("items"))}
        return probe(LABEL, go, "Authenticated to Gladia.")

    def fetch_transcripts(self, *, since: Optional[datetime] = None, limit: int = 50) -> List[MeetingTranscript]:
        floor = parse_dt(iso(since)) if since else None
        params: Optional[Dict[str, Any]] = {"offset": 0, "limit": _PAGE, "status": "done"}
        if floor:
            params["after_date"] = floor.strftime("%Y-%m-%d")  # day granularity; the exact cut is applied below
        url: Optional[str] = "/v2/pre-recorded"
        out: List[MeetingTranscript] = []
        seen = set()
        while url and len(out) < limit and url not in seen:  # every `next` page, up to the sync's limit
            seen.add(url)
            body = self._get(url, "list jobs", params=params)
            for job in body.get("items") or []:
                created = parse_dt(job.get("created_at"))
                if len(out) >= limit or job.get("status") != "done" or (floor and created and created < floor):
                    continue
                try:
                    out.append(self._transcript(job))
                except Exception:  # noqa: BLE001 — one bad job must not kill the pull
                    logger.exception("%s: job %s failed", LABEL, job.get("id"))
            url, params = body.get("next"), None  # `next` carries offset/limit/filters
        return out

    def _transcript(self, job: Dict[str, Any]) -> MeetingTranscript:
        if not job.get("result"):
            job = self._get(f"/v2/pre-recorded/{job['id']}", "get job")
        result = job.get("result") or {}
        transcription = result.get("transcription") or {}
        pairs = [(f"Speaker {u.get('speaker')}" if u.get("speaker") is not None else None, u.get("text") or "")
                 for u in transcription.get("utterances") or []]
        seconds = (result.get("metadata") or {}).get("audio_duration") or (job.get("file") or {}).get("audio_duration")
        summary = (result.get("summarization") or {}).get("results")
        return MeetingTranscript(
            source_id=str(job["id"]),
            title=(job.get("file") or {}).get("filename") or f"Gladia job {job['id']}",
            started_at=parse_dt(job.get("created_at")),
            ended_at=parse_dt(job.get("completed_at")),
            duration_minutes=round(seconds / 60) if isinstance(seconds, (int, float)) else None,
            attendees=speakers(pairs),
            transcript_markdown=speaker_markdown(pairs) or (transcription.get("full_transcript") or ""),
            summary=summary if isinstance(summary, str) and summary.strip() else None,
            raw=_job_metadata(job, transcription, len(speakers(pairs))),
        )


def _job_metadata(job: Dict[str, Any], transcription: Dict[str, Any], speaker_count: int) -> Dict[str, Any]:
    result = job.get("result") or {}
    return {**without(job, ("result", "request_params", "file")), "job_id": job.get("id"),
            "file": without(job.get("file"), ("source", "filename")),  # the media link; the title carries the name
            "request_params": without(job.get("request_params"), _REQUEST_PRIVATE),
            "result": {**without(result, _RESULT_TEXT),
                       "transcription": {"languages": transcription.get("languages")},
                       # each feature's outcome, never its output text
                       **{k: without(v, ("results",)) for k, v in result.items()
                          if k in _RESULT_TEXT and k != "transcription" and isinstance(v, dict)}},
            "speaker_count": speaker_count}


META = ProviderMeta(
    provider="gladia",
    label="Gladia",
    category="transcribe",
    description="Pull finished Gladia pre-recorded transcriptions (speaker diarization, summary) and file them as committee meeting minutes.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="Gladia API key (app.gladia.io → API keys)."),
        ProviderField(key="base_url", label="API base URL", kind="url", required=False, is_credential=False,
                      placeholder=DEFAULT_BASE, help_text="Change only if Gladia gave you a dedicated endpoint."),
        committee_field(),
    ],
    adapter_cls=GladiaAdapter,
    docs_url="https://docs.gladia.io/api-reference/v2/pre-recorded/list",
)
