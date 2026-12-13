"""Google Meet transcripts (Meet REST API v2) → committee meeting minutes.

Service account with domain-wide delegation, impersonating the Workspace user
who hosts the committee meetings; scope
`https://www.googleapis.com/auth/meetings.space.readonly`.

  * GET /v2/conferenceRecords?filter=start_time>="{iso}"   (pageToken paging)
  * GET /v2/{conferenceRecord}/participants                 (display names)
  * GET /v2/{conferenceRecord}/transcripts
  * GET /v2/{transcript}/entries                            (pageToken paging)
  * metadata kept per transcript (no text, no names): the conferenceRecord, the transcript (state, times,
    Docs destination), participant count, the record's recordings (GET /v2/{conferenceRecord}/recordings)
    and the space's settings (GET /v2/{space}: access type, moderation, auto recording / transcription);
    each optional read is a note in read_notes when refused

API reference: https://developers.google.com/meet/api/reference/rest/v2
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from .. import guarded_http
from ..base import MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._saas_http import check, committee_field, http, iso, parse_dt, probe
from ._collab_reads import optional
from ._vtt import speaker_markdown, speakers

logger = logging.getLogger(__name__)

LABEL = "Google Meet"
MEET_BASE = "https://meet.googleapis.com/v2"
SCOPES = ["https://www.googleapis.com/auth/meetings.space.readonly"]
_FIRST_SYNC_DAYS = 30


def _build_credentials(info: dict, subject: str):
    """Delegated service-account credentials (tests replace this factory)."""
    from google.oauth2 import service_account
    return service_account.Credentials.from_service_account_info(info, scopes=SCOPES, subject=subject)


class GoogleMeetAdapter(TranscribeAdapter):
    provider = "google_meet"

    def _token(self) -> str:
        creds = getattr(self, "_creds", None)
        if creds is None or not creds.valid:
            raw = self.credentials.get("service_account_json")
            subject = (self.config.get("impersonate_user") or "").strip()
            if not raw or not subject:
                raise RuntimeError(f"{LABEL}: service-account JSON and the user to impersonate are required")
            try:
                info = json.loads(raw)
            except ValueError as exc:
                raise RuntimeError(f"{LABEL}: service-account key is not valid JSON") from exc
            from google.auth.transport.requests import Request
            creds = _build_credentials(info, subject)
            session = guarded_http.Session()  # token_uri comes from the uploaded key: guarded + pinned like every call
            session.verify = self.verify_ssl
            try:
                creds.refresh(Request(session=session))
            except Exception as exc:  # noqa: BLE001 — google-auth errors may echo the key id, not the key
                raise RuntimeError(f"{LABEL}: token request rejected ({type(exc).__name__}) — check domain-wide delegation and scopes") from exc
            self._creds = creds
        return creds.token

    def _get(self, path: str, action: str, **params) -> dict:
        resp = http("GET", f"{MEET_BASE}/{path}", label=LABEL, verify=self.verify_ssl,
                    headers={"Authorization": f"Bearer {self._token()}"}, params=params or None)
        return check(resp, LABEL, action).json()

    def _pages(self, path: str, key: str, action: str, **params):
        while True:
            body = self._get(path, action, **params)
            yield from body.get(key) or []
            if not body.get("nextPageToken"):
                return
            params = {**params, "pageToken": body["nextPageToken"]}

    def test_connection(self):
        def go():
            body = self._get("conferenceRecords", "list conference records", pageSize=1)
            return {"impersonating": self.config.get("impersonate_user"),
                    "has_records": bool(body.get("conferenceRecords"))}
        return probe(LABEL, go, "Authenticated to Google Meet.")

    def fetch_transcripts(self, *, since: Optional[datetime] = None, limit: int = 50) -> List[MeetingTranscript]:
        start = since or datetime.now(timezone.utc) - timedelta(days=_FIRST_SYNC_DAYS)
        out: List[MeetingTranscript] = []
        self.read_notes: Dict[str, str] = {}
        for record in self._pages("conferenceRecords", "conferenceRecords", "list conference records",
                                  filter=f'start_time>="{iso(start)}"', pageSize=100):
            if len(out) >= limit:
                break
            try:
                out.extend(self._record(record)[: limit - len(out)])
            except Exception:  # noqa: BLE001 — one bad record must not kill the pull
                logger.exception("%s: conference record %s failed", LABEL, record.get("name"))
        return out

    def _record(self, record: dict) -> List[MeetingTranscript]:
        name = record["name"]
        transcripts = [t for t in self._pages(f"{name}/transcripts", "transcripts", "list transcripts")
                       if t.get("state") != "STARTED"]  # entries are final once the transcript has ended
        if not transcripts:
            return []
        people: Dict[str, str] = {}
        for p in self._pages(f"{name}/participants", "participants", "list participants", pageSize=250):
            user = p.get("signedinUser") or p.get("anonymousUser") or p.get("phoneUser") or {}
            people[p.get("name")] = user.get("displayName") or "Participant"
        recordings = optional(self.read_notes, "recordings", lambda: [
            {k: v for k, v in r.items() if k != "driveDestination"} | {"in_drive": bool(r.get("driveDestination"))}
            for r in self._pages(f"{name}/recordings", "recordings", "list recordings")])
        space = optional(self.read_notes, "space", lambda: self._get(record["space"], "get space")) \
            if record.get("space") else None
        meta = {"conference_record": name, "space": record.get("space"), **{k: record.get(k) for k in (
                    "startTime", "endTime", "expireTime") if record.get(k)},
                "participant_count": len(people),
                **({"recordings": recordings} if recordings else {}),
                # the space's settings; its meeting code / URI and phone / SIP access are join details
                **({"space_config": space.get("config")} if isinstance(space, dict) and space.get("config") else {})}
        out = []
        for t in transcripts:
            pairs = [(people.get(e.get("participant")), e.get("text") or "")
                     for e in self._pages(f"{t['name']}/entries", "transcriptEntries", "list entries", pageSize=100)]
            started, ended = parse_dt(record.get("startTime")), parse_dt(record.get("endTime"))
            out.append(MeetingTranscript(
                source_id=t["name"],
                title=f"Google Meet {started:%Y-%m-%d %H:%M} UTC" if started else "Google Meet",
                started_at=started,
                ended_at=ended,
                duration_minutes=round((ended - started).total_seconds() / 60) if started and ended else None,
                attendees=speakers(pairs) or sorted(set(people.values())),
                transcript_markdown=speaker_markdown(pairs),
                raw={**meta, "transcript": t["name"], "speaker_count": len(speakers(pairs)),
                     "transcript_meta": {k: v for k, v in t.items() if k != "name"}},  # state, times, Docs file
            ))
        return out


META = ProviderMeta(
    provider="google_meet",
    label="Google Meet transcripts",
    category="transcribe",
    description="Pull Google Meet transcripts (Meet REST API) and file them as committee meeting minutes.",
    auth_method="oauth2",
    fields=[
        ProviderField(key="service_account_json", label="Service-account key (JSON)", kind="textarea", required=True,
                      help_text="Key of a service account with domain-wide delegation for scope meetings.space.readonly."),
        ProviderField(key="impersonate_user", label="Workspace user to impersonate", kind="text", required=True,
                      is_credential=False, placeholder="board-secretary@example.com",
                      help_text="The user who hosts the committee meetings."),
        committee_field(),
    ],
    adapter_cls=GoogleMeetAdapter,
    oauth_scopes=SCOPES,
    docs_url="https://developers.google.com/meet/api/reference/rest/v2",
)
