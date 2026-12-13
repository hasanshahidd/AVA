"""Zoom cloud-recording transcripts → committee meeting minutes.

Server-to-Server OAuth (account_credentials), the same app type as the Zoom
collaboration connector, so the token logic is shared with `zoom.ZoomAdapter`.

  * GET /users/{user}/recordings?from&to&page_size&next_page_token
  * recording_files[file_type == "TRANSCRIPT"] → download_url (WebVTT, needs
    the bearer token) → "**Speaker:** text" markdown.

S2S apps cannot use `me`, so the recording owner (email or user id) is
required. Scopes: cloud_recording:read:list_user_recordings:admin (or the
classic `recording:read:admin`) and user:read:user:admin.

API reference: https://developers.zoom.us/docs/api/meetings/#tag/cloud-recording
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import quote

from ..base import MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._saas_http import check, committee_field, iso, parse_dt, probe
from ._vtt import parse_vtt, speaker_markdown, speakers
from .zoom import _RECORDING_SECRETS, ZoomAdapter

logger = logging.getLogger(__name__)

LABEL = "Zoom transcripts"
_MAX_WINDOW_DAYS = 30  # Zoom caps a recordings query at one month


class ZoomTranscriptsAdapter(TranscribeAdapter):
    provider = "zoom_transcripts"

    # Same S2S token + request plumbing as the Zoom collaboration adapter.
    _access_token = ZoomAdapter._access_token
    _request = ZoomAdapter._request

    def _user(self) -> str:
        user = (self.config.get("recording_user") or "").strip()
        if not user:
            raise RuntimeError(f"{LABEL}: recording owner (email or user id) is not configured")
        return quote(user, safe="@")

    def test_connection(self):
        def go():
            body = check(self._request("GET", f"/users/{self._user()}"), LABEL, "user lookup").json()
            return {"user": body.get("email"), "account_id": body.get("account_id")}
        return probe(LABEL, go, "Authenticated to Zoom; recording owner found.")

    def fetch_transcripts(self, *, since: Optional[datetime] = None, limit: int = 50) -> List[MeetingTranscript]:
        now = datetime.now(timezone.utc)
        start = parse_dt(iso(since)) - timedelta(days=1) if since else now - timedelta(days=_MAX_WINDOW_DAYS)
        out: List[MeetingTranscript] = []
        # Zoom serves at most one month per query: a longer sync gap is read month by month
        while start.date() <= now.date() and len(out) < limit:
            end = min(start + timedelta(days=_MAX_WINDOW_DAYS), now)
            self._window(start, end, limit, out)
            start = end + timedelta(days=1)
        return out[:limit]

    def _window(self, start: datetime, end: datetime, limit: int, out: List[MeetingTranscript]) -> None:
        params = {"from": start.strftime("%Y-%m-%d"), "to": end.strftime("%Y-%m-%d"), "page_size": 300}
        while len(out) < limit:
            body = check(self._request("GET", f"/users/{self._user()}/recordings", params=params),
                         LABEL, "list recordings").json()
            for meeting in body.get("meetings") or []:
                if len(out) >= limit:
                    break
                for f in meeting.get("recording_files") or []:
                    if f.get("file_type") == "TRANSCRIPT" and f.get("download_url"):
                        try:
                            out.append(self._transcript(meeting, f))
                        except Exception:  # noqa: BLE001 — one bad file must not kill the pull
                            logger.exception("%s: transcript %s failed", LABEL, f.get("id"))
                        break
            token = body.get("next_page_token")
            if not token:
                break
            params = {**params, "next_page_token": token}

    def _transcript(self, meeting: dict, f: dict) -> MeetingTranscript:
        vtt = check(self._request("GET", f["download_url"]), LABEL, "download transcript").text
        pairs = parse_vtt(vtt)
        started = parse_dt(meeting.get("start_time")) or parse_dt(f.get("recording_start"))
        duration = meeting.get("duration")
        return MeetingTranscript(
            source_id=str(meeting.get("uuid") or meeting.get("id")),
            title=meeting.get("topic") or "(untitled Zoom meeting)",
            started_at=started,
            ended_at=parse_dt(f.get("recording_end")),
            duration_minutes=int(duration) if isinstance(duration, (int, float)) else None,
            attendees=speakers(pairs),
            transcript_markdown=speaker_markdown(pairs),
            # the meetings[] record and the transcript file, without passcodes, share / media links
            raw={"meeting_id": meeting.get("id"), "uuid": meeting.get("uuid"), "file_id": f.get("id"),
                 **{k: v for k, v in meeting.items() if k not in _RECORDING_SECRETS + ("recording_files", "id", "uuid")},
                 "transcript_file": {k: v for k, v in f.items() if k not in _RECORDING_SECRETS},
                 "speaker_count": len(speakers(pairs))},
        )


META = ProviderMeta(
    provider="zoom_transcripts",
    label="Zoom transcripts",
    category="transcribe",
    description="Pull Zoom cloud-recording transcripts (speaker-labelled) and file them as committee meeting minutes.",
    auth_method="oauth2",
    fields=[
        ProviderField(key="zoom_account_id", label="Account id", kind="text", required=True, is_credential=False,
                      help_text="Server-to-Server OAuth app → Account ID."),
        ProviderField(key="client_id", label="Client id", kind="text", required=True),
        ProviderField(key="client_secret", label="Client secret", kind="password", required=True),
        ProviderField(key="recording_user", label="Recording owner (email or user id)", kind="text",
                      required=True, is_credential=False,
                      help_text="Zoom user whose cloud recordings hold the committee meetings. Needs scope cloud_recording:read:list_user_recordings:admin."),
        committee_field(),
    ],
    adapter_cls=ZoomTranscriptsAdapter,
    docs_url="https://developers.zoom.us/docs/api/meetings/#tag/cloud-recording",
)
