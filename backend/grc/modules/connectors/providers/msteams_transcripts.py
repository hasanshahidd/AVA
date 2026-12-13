"""Microsoft Teams meeting transcripts (Microsoft Graph) → committee minutes.

Client-credentials token, shared with `msteams.MsTeamsAdapter`.

  * GET /users/{organiser}/onlineMeetings/getAllTranscripts(
        meetingOrganizerUserId='{organiser}',startDateTime={iso})   (@odata.nextLink paging)
  * GET /users/{organiser}/onlineMeetings/{meetingId}                (subject, best-effort)
  * GET /users/{organiser}/onlineMeetings/{meetingId}/transcripts/{id}/content?$format=text/vtt

Prerequisites: application permission OnlineMeetingTranscript.Read.All (and
OnlineMeetings.Read.All for the subject) with admin consent, plus a Teams
application access policy granting the app access to the organiser
(New-CsApplicationAccessPolicy / Grant-CsApplicationAccessPolicy).

API reference: https://learn.microsoft.com/en-us/graph/api/onlinemeeting-getalltranscripts
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import quote

from ..base import MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._collab_reads import without
from ._saas_http import check, committee_field, iso, parse_dt, probe
from ._vtt import parse_vtt, speaker_markdown, speakers
from .msteams import MsTeamsAdapter

logger = logging.getLogger(__name__)

LABEL = "Teams transcripts"
_FIRST_SYNC_DAYS = 30
# onlineMeeting keys that are people, join / dial-in details or passcodes; its settings (recording,
# transcription, lobby, presenters, encryption, meeting type ...) are kept as the transcript's metadata
_MEETING_PRIVATE = ("participants", "joinInformation", "joinWebUrl", "joinUrl", "chatInfo", "audioConferencing",
                    "videoTeleconferenceId", "joinMeetingIdSettings", "cloudVideoInteropInfo", "attendeeReport",
                    "subject", "@odata.context", "externalId", "meetingOptionsWebUrl")


class MsTeamsTranscriptsAdapter(TranscribeAdapter):
    provider = "msteams_transcripts"

    # Same client-credentials token + Graph request plumbing as the Teams adapter.
    _access_token = MsTeamsAdapter._access_token
    _request = MsTeamsAdapter._request

    def _organiser(self) -> str:
        org = (self.config.get("organiser_user_id") or "").strip()
        if not org:
            raise RuntimeError(f"{LABEL}: meeting organiser (user id or UPN) is not configured")
        return org

    def _list_path(self, since: datetime) -> str:
        org = self._organiser()
        return (f"/users/{quote(org, safe='@')}/onlineMeetings/getAllTranscripts("
                f"meetingOrganizerUserId='{org}',startDateTime={iso(since)})")

    def test_connection(self):
        def go():
            body = check(self._request("GET", self._list_path(datetime.now(timezone.utc) - timedelta(days=1))),
                         LABEL, "list transcripts").json()
            return {"recent_transcripts": len(body.get("value") or [])}
        return probe(LABEL, go, "Authenticated to Microsoft Graph; transcript access granted.")

    def fetch_transcripts(self, *, since: Optional[datetime] = None, limit: int = 50) -> List[MeetingTranscript]:
        since = since or datetime.now(timezone.utc) - timedelta(days=_FIRST_SYNC_DAYS)
        url: Optional[str] = self._list_path(since)
        out: List[MeetingTranscript] = []
        while url and len(out) < limit:
            body = check(self._request("GET", url), LABEL, "list transcripts").json()
            for item in body.get("value") or []:
                if len(out) >= limit:
                    break
                try:
                    out.append(self._transcript(item))
                except Exception:  # noqa: BLE001 — one bad transcript must not kill the pull
                    logger.exception("%s: transcript %s failed", LABEL, item.get("id"))
            url = body.get("@odata.nextLink")
        return out

    def _transcript(self, item: dict) -> MeetingTranscript:
        meeting_path = f"/users/{quote(self._organiser(), safe='@')}/onlineMeetings/{item['meetingId']}"
        vtt = check(self._request("GET", f"{meeting_path}/transcripts/{item['id']}/content",
                                  params={"$format": "text/vtt"}), LABEL, "download transcript").text
        subject, settings = None, {}
        try:
            meeting = self._request("GET", meeting_path)
            if meeting.status_code == 200:
                body = meeting.json()
                subject = body.get("subject")
                settings = without(body, _MEETING_PRIVATE)
        except Exception:  # noqa: BLE001 — subject and settings are metadata only
            logger.debug("%s: meeting lookup failed", LABEL, exc_info=True)
        pairs = parse_vtt(vtt)
        started, ended = parse_dt(item.get("createdDateTime")), parse_dt(item.get("endDateTime"))
        return MeetingTranscript(
            source_id=str(item["id"]),
            title=subject or "Teams meeting",
            started_at=started,
            ended_at=ended,
            duration_minutes=round((ended - started).total_seconds() / 60) if started and ended else None,
            attendees=speakers(pairs),
            transcript_markdown=speaker_markdown(pairs),
            raw={"meeting_id": item.get("meetingId"), "transcript_id": item.get("id"),
                 # callTranscript: callId, contentCorrelationId, created / end times, content URLs (organizer kept out)
                 **without(item, ("meetingOrganizer", "content", "metadataContent", "id", "meetingId")),
                 **({"meeting": settings} if settings else {}), "speaker_count": len(speakers(pairs))},
        )


META = ProviderMeta(
    provider="msteams_transcripts",
    label="Microsoft Teams transcripts",
    category="transcribe",
    description="Pull Teams meeting transcripts via Microsoft Graph and file them as committee meeting minutes.",
    auth_method="oauth2",
    fields=[
        ProviderField(key="ms_tenant_id", label="Azure AD tenant id", kind="text", required=True,
                      is_credential=False),
        ProviderField(key="client_id", label="App registration client id", kind="text", required=True),
        ProviderField(key="client_secret", label="App registration client secret", kind="password", required=True),
        ProviderField(key="organiser_user_id", label="Meeting organiser (user id or UPN)", kind="text",
                      required=True, is_credential=False,
                      help_text="Organiser of the committee meetings. The app needs OnlineMeetingTranscript.Read.All + OnlineMeetings.Read.All (admin consent) and a Teams application access policy covering this user."),
        committee_field(),
    ],
    adapter_cls=MsTeamsTranscriptsAdapter,
    oauth_scopes=["https://graph.microsoft.com/.default"],
    docs_url="https://learn.microsoft.com/en-us/graph/api/onlinemeeting-getalltranscripts",
)
