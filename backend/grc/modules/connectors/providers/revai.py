"""Rev.ai asynchronous speech-to-text jobs → committee meeting minutes.

Picks up finished jobs (recordings the organisation submitted to Rev.ai) and
their speaker-diarised transcripts. Bearer access token.

  * GET /account                                       (health check)
  * GET /jobs?limit&starting_after                     (newest first)
  * GET /jobs/{id}/transcript   Accept: application/vnd.rev.transcript.v1.0+json

API reference: https://docs.rev.ai/api/asynchronous/reference/
"""
from __future__ import annotations

import logging
import posixpath
from datetime import datetime
from typing import List, Optional
from urllib.parse import urlparse

from ..base import MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, committee_field, http, iso, parse_dt, probe
from ._vtt import speaker_markdown, speakers

logger = logging.getLogger(__name__)

LABEL = "Rev.ai"
DEFAULT_BASE = "https://api.rev.ai/speechtotext/v1"
TRANSCRIPT_JSON = "application/vnd.rev.transcript.v1.0+json"


def media_title(url: Optional[str]) -> Optional[str]:
    """File name of a media URL ("board-2024-05.mp3"), used when a job has no name."""
    name = posixpath.basename(urlparse(url or "").path)
    return name or None


class RevAiAdapter(TranscribeAdapter):
    provider = "revai"

    def _get(self, path: str, action: str, **kw):
        token = self.credentials.get("access_token")
        if not token:
            raise RuntimeError(f"{LABEL}: access token is not configured")
        url = f"{base_url(self.config.get('base_url') or DEFAULT_BASE, LABEL)}{path}"
        headers = {"Authorization": f"Bearer {token}", **kw.pop("headers", {})}
        return check(http("GET", url, label=LABEL, verify=self.verify_ssl, headers=headers, **kw), LABEL, action)

    def test_connection(self):
        def go():
            acct = self._get("/account", "account check").json()
            return {"email": acct.get("email"), "balance_seconds": acct.get("balance_seconds")}
        return probe(LABEL, go, "Authenticated to Rev.ai.")

    def fetch_transcripts(self, *, since: Optional[datetime] = None, limit: int = 50) -> List[MeetingTranscript]:
        floor = parse_dt(iso(since)) if since else None
        params = {"limit": 100}
        out: List[MeetingTranscript] = []
        while len(out) < limit:
            jobs = self._get("/jobs", "list jobs", params=params).json() or []
            for job in jobs:
                created = parse_dt(job.get("created_on"))
                if floor and created and created < floor:
                    return out  # jobs are newest-first; the rest are older
                if job.get("status") != "transcribed" or len(out) >= limit:
                    continue
                try:
                    out.append(self._transcript(job))
                except Exception:  # noqa: BLE001 — one bad job must not kill the pull
                    logger.exception("%s: job %s failed", LABEL, job.get("id"))
            if len(jobs) < params["limit"]:
                break
            params = {**params, "starting_after": jobs[-1]["id"]}
        return out

    def _transcript(self, job: dict) -> MeetingTranscript:
        body = self._get(f"/jobs/{job['id']}/transcript", "download transcript",
                         headers={"Accept": TRANSCRIPT_JSON}).json()
        pairs = []
        for mono in body.get("monologues") or []:
            speaker = mono.get("speaker_name") or f"Speaker {mono.get('speaker', 0)}"
            pairs.append((speaker, "".join(e.get("value") or "" for e in mono.get("elements") or [])))
        seconds = job.get("duration_seconds")
        return MeetingTranscript(
            source_id=str(job["id"]),
            title=job.get("name") or media_title(job.get("media_url")) or f"Rev.ai job {job['id']}",
            started_at=parse_dt(job.get("created_on")),
            ended_at=None,
            duration_minutes=round(seconds / 60) if isinstance(seconds, (int, float)) else None,
            attendees=speakers(pairs),
            transcript_markdown=speaker_markdown(pairs),
            # the Job object minus its media / callback URLs; speaker_count is counted from the transcript
            raw={"job_id": job.get("id"), **{k: v for k, v in job.items() if k not in ("media_url", "callback_url",
                                                                                   "notification_config", "id")},
                 "speaker_count": len(speakers(pairs))},
        )


META = ProviderMeta(
    provider="revai",
    label="Rev.ai",
    category="transcribe",
    description="Pull finished Rev.ai speech-to-text jobs (speaker-diarised) and file them as committee meeting minutes.",
    auth_method="api_key",
    fields=[
        ProviderField(key="access_token", label="Access token", kind="password", required=True,
                      help_text="Rev.ai access token (Settings → Access token)."),
        ProviderField(key="base_url", label="API base URL", kind="url", required=False, is_credential=False,
                      placeholder=DEFAULT_BASE,
                      help_text="Change only for the EU deployment: https://ec1.api.rev.ai/speechtotext/v1."),
        committee_field(),
    ],
    adapter_cls=RevAiAdapter,
    docs_url="https://docs.rev.ai/api/asynchronous/reference/",
)
