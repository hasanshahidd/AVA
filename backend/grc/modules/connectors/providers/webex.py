"""Cisco Webex adapter: messages, meetings and recordings via the Webex REST API.

Auth is `Authorization: Bearer <token>`: a bot token (messages only), or an
integration / service-app access token with `spark:messages_write`,
`meeting:schedules_write` and `meeting:recordings_read` for meetings and
recordings. Device inventory (Control Hub room / desk devices) needs an
admin integration or service-app token with `spark-admin:devices_read`; bot
tokens cannot list devices, and the collab sync just notes it.

  * test_connection:        GET  /v1/people/me
  * send_message:           POST /v1/messages  {roomId, markdown}
  * schedule_meeting:       POST /v1/meetings  {title, start, end, agenda, invitees}
  * list_recent_recordings: GET  /v1/recordings?from&to&max (Link: rel="next" paging, 30-day window)
  * fetch_devices:          GET  /v1/devices?max (Link: rel="next" paging)

API reference: https://developer.webex.com/docs/api/getting-started
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, EndpointDevice, MeetingRequest
from ..registry import ProviderField, ProviderMeta
from ._saas_http import check, http, iso, parse_dt, probe
from .webex_transcripts import _NEXT

WEBEX_API = "https://webexapis.com/v1"
LABEL = "Webex"
MAX_WINDOW_DAYS = 30
_MAX_PAGES = 20  # shortcut: a recording sweep stops after 20 pages of 100; raise if hosts record more
_DEVICE_PAGE = 100  # the reference's own `max` example; pages follow the Link header up to `limit`


class WebexAdapter(CollabAdapter):
    provider = "webex"

    def _request(self, method: str, path: str, **kwargs):
        token = self.credentials.get("access_token")
        if not token:
            raise RuntimeError(f"{LABEL}: access token is missing")
        url = path if path.startswith("http") else f"{WEBEX_API}{path}"
        return http(method, url, label=LABEL, verify=self.verify_ssl,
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
        now = datetime.now(timezone.utc)
        # Webex refuses a from..to interval longer than 30 days
        start = max(parse_dt(iso(since)) if since else now - timedelta(days=7), now - timedelta(days=MAX_WINDOW_DAYS))
        url: Optional[str] = "/recordings"
        params: Optional[dict] = {"from": iso(start), "to": iso(now), "max": 100}
        out: List[Dict[str, Any]] = []
        for _ in range(_MAX_PAGES):
            resp = check(self._request("GET", url, params=params), LABEL, "list recordings")
            out.extend(_recording(r) for r in resp.json().get("items") or [])
            nxt = _NEXT.search(resp.headers.get("Link") or resp.headers.get("link") or "")
            if not nxt:
                break
            url, params = nxt.group(1), None  # the next link carries the query
        return out

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        url: Optional[str] = "/devices"
        params: Optional[dict] = {"max": _DEVICE_PAGE}
        rows: List[Dict[str, Any]] = []
        while url and len(rows) < limit:
            resp = check(self._request("GET", url, params=params), LABEL, "list devices")
            rows.extend(d for d in resp.json().get("items") or [] if isinstance(d, dict))
            nxt = _NEXT.search(resp.headers.get("Link") or resp.headers.get("link") or "")
            # the bearer token only ever follows a next link on the Webex API itself
            url, params = (nxt.group(1), None) if nxt and nxt.group(1).startswith(WEBEX_API + "/") else (None, None)
        return [_device(d) for d in rows[:limit]]


def _device(d: Dict[str, Any]) -> EndpointDevice:
    # last_seen left empty on purpose: connectionStatus is read now, so an offline device's old
    # lastSeen must not make its status "stale" in Risk Posture (lastSeen is kept as a field).
    status = d.get("connectionStatus")
    return EndpointDevice(device_id=str(d.get("id")), host_name=d.get("displayName") or None,
                          ip_address=d.get("ip") or None, mac_address=d.get("mac") or None,
                          serial_number=d.get("serial") or None, os_name=d.get("software") or None,
                          agent_status=str(status).lower() if status else None, raw=d)


def _recording(r: Dict[str, Any]) -> Dict[str, Any]:
    began = parse_dt(r.get("timeRecorded") or r.get("createTime"))
    secs = r.get("durationSeconds")
    links = r.get("temporaryDirectDownloadLinks") or {}
    return {
        "recording_id": r.get("id"),
        "subject": r.get("topic"),
        "started_at": began.isoformat() if began else None,
        "ended_at": (began + timedelta(seconds=secs)).isoformat() if began and isinstance(secs, (int, float)) else None,
        "download_url": links.get("recordingDownloadLink") or r.get("downloadUrl") or r.get("playbackUrl"),
        "meeting_id": r.get("meetingId"),
    }


META = ProviderMeta(
    provider="webex",
    label="Cisco Webex",
    category="collab",
    description="Post alerts to Webex spaces, schedule committee meetings, and list meeting recordings through the Webex REST API.",
    auth_method="token",
    fields=[
        ProviderField(key="access_token", label="Access token", kind="password", required=True,
                      help_text="Bot token (messages only) or integration / service-app token with messages, meeting schedule and recording scopes. Add spark-admin:devices_read (admin token) to bring Control Hub devices into the inventory."),
        ProviderField(key="default_room_id", label="Default space (room) id", kind="text", required=False,
                      is_credential=False, help_text="Space used when an alert does not name one."),
        ProviderField(key="host_email", label="Meeting host email", kind="text", required=False,
                      is_credential=False, help_text="Host for scheduled meetings when using an admin or service-app token. Defaults to the token's user."),
    ],
    adapter_cls=WebexAdapter,
    docs_url="https://developer.webex.com/docs/api/v1/meetings",
)
