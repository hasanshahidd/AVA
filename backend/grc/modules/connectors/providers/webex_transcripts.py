"""Webex Meetings transcripts → committee meeting minutes.

Bearer access token (Webex integration or service app) with scope
`meeting:transcripts_read` (+ `spark:people_read` for the health check).

  * GET /v1/people/me                                 (health check)
  * GET /v1/meetingTranscripts?from&to&max            (Link: rel="next" paging)
  * GET /v1/meetingTranscripts/{id}/download?format=vtt

API reference: https://developer.webex.com/docs/api/v1/meeting-transcripts
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from ..base import MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._saas_http import check, committee_field, http, iso, parse_dt, probe
from ._vtt import parse_vtt, speaker_markdown, speakers

logger = logging.getLogger(__name__)

LABEL = "Webex transcripts"
WEBEX_BASE = "https://webexapis.com/v1"
_FIRST_SYNC_DAYS = 30
_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


class WebexTranscriptsAdapter(TranscribeAdapter):
    provider = "webex_transcripts"

    def _get(self, url: str, action: str, **kw):
        token = self.credentials.get("access_token")
        if not token:
            raise RuntimeError(f"{LABEL}: access token is not configured")
        url = url if url.startswith("http") else f"{WEBEX_BASE}{url}"
        return check(http("GET", url, label=LABEL, verify=self.verify_ssl,
                          headers={"Authorization": f"Bearer {token}"}, **kw),
                     LABEL, action)

    def test_connection(self):
        def go():
            me = self._get("/people/me", "identity check").json()
            return {"user": (me.get("emails") or [None])[0], "display_name": me.get("displayName")}
        return probe(LABEL, go, "Authenticated to Webex.")

    def fetch_transcripts(self, *, since: Optional[datetime] = None, limit: int = 50) -> List[MeetingTranscript]:
        now = datetime.now(timezone.utc)
        start = parse_dt(iso(since)) if since else now - timedelta(days=_FIRST_SYNC_DAYS)
        out: List[MeetingTranscript] = []
        # Webex refuses a from..to interval longer than 30 days: a longer sync gap is read window by window
        while start < now and len(out) < limit:
            end = min(start + timedelta(days=_FIRST_SYNC_DAYS), now)
            self._window(start, end, limit, out)
            start = end
        return out

    def _window(self, start: datetime, end: datetime, limit: int, out: List[MeetingTranscript]) -> None:
        params = {"from": iso(start), "to": iso(end), "max": min(limit, 100)}
        url: Optional[str] = "/meetingTranscripts"
        while url and len(out) < limit:
            resp = self._get(url, "list transcripts", params=params)
            for item in resp.json().get("items") or []:
                if len(out) >= limit:
                    break
                if item.get("status") not in (None, "available") or any(t.source_id == str(item.get("id")) for t in out):
                    continue  # a meeting on a window edge is listed twice
                try:
                    out.append(self._transcript(item))
                except Exception:  # noqa: BLE001 — one bad transcript must not kill the pull
                    logger.exception("%s: transcript %s failed", LABEL, item.get("id"))
            nxt = _NEXT.search(resp.headers.get("Link") or resp.headers.get("link") or "")
            url, params = (nxt.group(1), None) if nxt else (None, None)

    def _transcript(self, item: dict) -> MeetingTranscript:
        vtt = self._get(f"/meetingTranscripts/{item['id']}/download", "download transcript",
                        params={"format": "vtt"}).text
        pairs = parse_vtt(vtt)
        started, ended = parse_dt(item.get("startTime")), parse_dt(item.get("endTime"))
        return MeetingTranscript(
            source_id=str(item["id"]),
            title=item.get("meetingTopic") or "(untitled Webex meeting)",
            started_at=started,
            ended_at=ended,
            duration_minutes=round((ended - started).total_seconds() / 60) if started and ended else None,
            attendees=speakers(pairs),
            transcript_markdown=speaker_markdown(pairs),
            # the transcript record minus the host's e-mail and the download links
            raw={"meeting_id": item.get("meetingId"), "site_url": item.get("siteUrl"),
                 **{k: v for k, v in item.items() if k not in ("hostEmail", "vttDownloadLink", "txtDownloadLink",
                                                               "meetingId", "siteUrl")},
                 "speaker_count": len(speakers(pairs))},
        )


META = ProviderMeta(
    provider="webex_transcripts",
    label="Webex transcripts",
    category="transcribe",
    description="Pull Webex Meetings transcripts and file them as committee meeting minutes.",
    auth_method="token",
    fields=[
        ProviderField(key="access_token", label="Access token", kind="password", required=True,
                      help_text="Webex integration / service-app token with scope meeting:transcripts_read."),
        committee_field(),
    ],
    adapter_cls=WebexTranscriptsAdapter,
    docs_url="https://developer.webex.com/docs/api/v1/meeting-transcripts",
)
