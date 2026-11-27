"""Cisco Webex adapter: messages, meetings and recordings via the Webex REST API.

Auth is `Authorization: Bearer <token>`: a bot token (messages only), or an
integration / service-app access token with `spark:messages_write`,
`meeting:schedules_write` and `meeting:recordings_read` for meetings and
recordings.

  * test_connection:        GET  /v1/people/me
  * send_message:           POST /v1/messages  {roomId, markdown}
  * schedule_meeting:       POST /v1/meetings  {title, start, end, agenda, invitees}
  * list_recent_recordings: GET  /v1/recordings?from=

API reference: https://developer.webex.com/docs/api/getting-started
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, MeetingRequest
from ..registry import ProviderField, ProviderMeta
from ._saas_http import check, http, iso, parse_dt, probe

WEBEX_API = "https://webexapis.com/v1"
LABEL = "Webex"


class WebexAdapter(CollabAdapter):
    provider = "webex"

    def _request(self, method: str, path: str, **kwargs):
        token = self.credentials.get("access_token")
        if not token:
            raise RuntimeError(f"{LABEL}: access token is missing")
        return http(method, f"{WEBEX_API}{path}", label=LABEL,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}, **kwargs)

    def test_connection(self) -> ConnectionTestResult:
        def run():
            me = check(self._request("GET", "/people/me"), LABEL, "people/me").json()
            return me.get("displayName"), {"person_id": me.get("id"), "org_id": me.get("orgId")}
        return probe(LABEL, run, "Authenticated to Webex.")

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        room = channel_id or self.config.get("default_room_id")
        if not room:
            raise RuntimeError(f"{LABEL}: no room given and no default room configured")
        md = f"**{message.title}**\n\n{message.body_markdown}"
        if message.link_url:
            md += f"\n\n[View in CAIVA]({message.link_url})"
        resp = self._request("POST", "/messages", json={"roomId": room, "markdown": md})
        return str(check(resp, LABEL, "send message").json().get("id") or "")

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        end = request.start_at + timedelta(minutes=request.duration_minutes)
        payload: Dict[str, Any] = {
            "title": request.subject[:128],
            "agenda": request.body or "",
            "start": iso(request.start_at),
            "end": iso(end),
            "invitees": [{"email": e} for e in (request.attendee_emails or [])],
        }
        host = self.config.get("host_email")
        if host:
            payload["hostEmail"] = host  # service-app / admin token scheduling on behalf of a host
        body = check(self._request("POST", "/meetings", json=payload), LABEL, "create meeting").json()
        return {"join_url": body.get("webLink"), "meeting_id": body.get("id"), "raw": body}

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        start = since or (datetime.now(timezone.utc) - timedelta(days=7))
        resp = self._request("GET", "/recordings", params={"from": iso(start), "max": 100})
        out = []
        for r in check(resp, LABEL, "list recordings").json().get("items") or []:
            began = parse_dt(r.get("timeRecorded") or r.get("createTime"))
            secs = r.get("durationSeconds")
            links = r.get("temporaryDirectDownloadLinks") or {}
            out.append({
                "recording_id": r.get("id"),
                "subject": r.get("topic"),
                "started_at": began.isoformat() if began else None,
                "ended_at": (began + timedelta(seconds=secs)).isoformat() if began and isinstance(secs, (int, float)) else None,
                "download_url": links.get("recordingDownloadLink") or r.get("downloadUrl") or r.get("playbackUrl"),
                "meeting_id": r.get("meetingId"),
            })
        return out


META = ProviderMeta(
    provider="webex",
    label="Cisco Webex",
    category="collab",
    description="Post alerts to Webex spaces, schedule committee meetings, and list meeting recordings through the Webex REST API.",
    auth_method="token",
    fields=[
        ProviderField(key="access_token", label="Access token", kind="password", required=True,
                      help_text="Bot token (messages only) or integration / service-app token with messages, meeting schedule and recording scopes."),
        ProviderField(key="default_room_id", label="Default space (room) id", kind="text", required=False,
                      is_credential=False, help_text="Space used when an alert does not name one."),
        ProviderField(key="host_email", label="Meeting host email", kind="text", required=False,
                      is_credential=False, help_text="Host for scheduled meetings when using an admin or service-app token. Defaults to the token's user."),
    ],
    adapter_cls=WebexAdapter,
    docs_url="https://developer.webex.com/docs/api/v1/meetings",
)
