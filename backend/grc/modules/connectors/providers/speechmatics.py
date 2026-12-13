"""Speechmatics batch transcription jobs → committee meeting minutes.

Picks up finished batch jobs (recordings the organisation submitted with
speaker diarization) and their transcripts. Bearer API key.

  * GET /v2/jobs?limit&created_before             (newest first)
  * GET /v2/jobs/{id}/transcript?format=json-v2   (results: words/punctuation + speaker)

API reference: https://docs.speechmatics.com/api-ref/batch/
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional, Tuple

from ..base import MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, committee_field, http, iso, parse_dt, probe
from ._vtt import speaker_markdown, speakers

logger = logging.getLogger(__name__)

LABEL = "Speechmatics"
DEFAULT_BASE = "https://asr.api.speechmatics.com/v2"
_PAGE = 100


def results_to_pairs(results: List[dict]) -> List[Tuple[str, str]]:
    """json-v2 `results` → [(speaker, text)]; punctuation attaches to the
    previous word, a speaker change starts a new pair. "UU" = unknown."""
    pairs: List[Tuple[str, str]] = []
    for r in results:
        alt = (r.get("alternatives") or [{}])[0]
        word, spk = alt.get("content") or "", alt.get("speaker") or "UU"
        speaker = "Speaker" if spk == "UU" else f"Speaker {spk}"
        if pairs and (r.get("type") == "punctuation" or pairs[-1][0] == speaker):
            sep = "" if r.get("type") == "punctuation" else " "
            pairs[-1] = (pairs[-1][0], pairs[-1][1] + sep + word)
        else:
            pairs.append((speaker, word))
    return pairs


class SpeechmaticsAdapter(TranscribeAdapter):
    provider = "speechmatics"

    def _get(self, path: str, action: str, **kw):
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: API key is not configured")
        url = f"{base_url(self.config.get('base_url') or DEFAULT_BASE, LABEL)}{path}"
        return check(http("GET", url, label=LABEL, verify=self.verify_ssl,
                          headers={"Authorization": f"Bearer {key}"}, **kw), LABEL, action).json()

    def test_connection(self):
        def go():
            jobs = self._get("/jobs", "list jobs", params={"limit": 1}).get("jobs") or []
            return {"has_jobs": bool(jobs)}
        return probe(LABEL, go, "Authenticated to Speechmatics.")

    def fetch_transcripts(self, *, since: Optional[datetime] = None, limit: int = 50) -> List[MeetingTranscript]:
        floor = parse_dt(iso(since)) if since else None
        params = {"limit": _PAGE}
        out: List[MeetingTranscript] = []
        while len(out) < limit:
            jobs = self._get("/jobs", "list jobs", params=params).get("jobs") or []
            for job in jobs:
                created = parse_dt(job.get("created_at"))
                if floor and created and created < floor:
                    return out  # newest-first; the rest are older
                if job.get("status") != "done" or len(out) >= limit:
                    continue
                try:
                    out.append(self._transcript(job))
                except Exception:  # noqa: BLE001 — one bad job must not kill the pull
                    logger.exception("%s: job %s failed", LABEL, job.get("id"))
            if len(jobs) < _PAGE:
                break
            params = {"limit": _PAGE, "created_before": jobs[-1]["created_at"]}
        return out

    def _transcript(self, job: dict) -> MeetingTranscript:
        body = self._get(f"/jobs/{job['id']}/transcript", "download transcript", params={"format": "json-v2"})
        pairs = results_to_pairs(body.get("results") or [])
        seconds = job.get("duration")
        return MeetingTranscript(
            source_id=str(job["id"]),
            title=job.get("data_name") or f"Speechmatics job {job['id']}",
            started_at=parse_dt(job.get("created_at")),
            ended_at=None,
            duration_minutes=round(seconds / 60) if isinstance(seconds, (int, float)) else None,
            attendees=speakers(pairs),
            transcript_markdown=speaker_markdown(pairs),
            raw={"job_id": job.get("id"), **_job_metadata(job, body), "speaker_count": len(speakers(pairs))},
        )


def _job_metadata(job: dict, body: dict) -> dict:
    """JobDetails and the json-v2 `metadata` block (language pack, language identification, orchestrator,
    feature errors), without the fetch / notification URLs and their auth headers."""
    config = dict(job.get("config") or {})
    for k in ("fetch_data", "fetch_text", "notification_config"):
        config.pop(k, None)
    meta = {k: v for k, v in (body.get("metadata") or {}).items() if k != "transcription_config"}
    return {**{k: v for k, v in job.items() if k not in ("config", "id")}, "config": config,
            **({"transcript_metadata": meta} if meta else {}),
            **({"tracking": (body.get("job") or {}).get("tracking")} if (body.get("job") or {}).get("tracking") else {})}


META = ProviderMeta(
    provider="speechmatics",
    label="Speechmatics",
    category="transcribe",
    description="Pull finished Speechmatics batch transcripts (speaker diarization) and file them as committee meeting minutes.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key", kind="password", required=True),
        ProviderField(key="base_url", label="API base URL", kind="url", required=False, is_credential=False,
                      placeholder=DEFAULT_BASE,
                      help_text="Regional endpoint, e.g. https://eu1.asr.api.speechmatics.com/v2 or https://us1.asr.api.speechmatics.com/v2."),
        committee_field(),
    ],
    adapter_cls=SpeechmaticsAdapter,
    docs_url="https://docs.speechmatics.com/api-ref/batch/",
)
