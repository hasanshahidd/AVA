"""Zoom adapter: Team Chat alerts, meeting scheduling and cloud-recording pickup.

Uses Zoom Server-to-Server OAuth (`POST https://zoom.us/oauth/token`,
grant_type=account_credentials). S2S apps are account-level and cannot use
the `me` user alias, so every user-scoped call targets the configured
organiser (a Zoom user id or email):

  * test_connection:        GET  /v2/users/{organiser}
  * send_message:           POST /v2/chat/users/{organiser}/messages  {message, to_channel}
  * schedule_meeting:       POST /v2/users/{organiser}/meetings  (type 2, cloud auto-recording)
  * list_recent_recordings: GET  /v2/users/{organiser}/recordings?from&to&page_size (next_page_token paging)
  * fetch_devices:          GET  /v2/rooms (next_page_token paging), then GET /v2/rooms/{roomId}/devices,
                            the room profile GET /v2/rooms/{roomId} and its meeting-security and alert settings
                            GET /v2/rooms/{roomId}/settings?setting_type=meeting|alert
  * fetch_workspace:        GET  /v2/accounts/me/settings (all sections, then option=security; account:read:admin);
                            reports: GET /v2/report/operationlogs, last 30 days (report:read:admin; operator e-mails
                            not kept). A scope the app lacks is a note in read_notes.

Scopes: user:read:admin, chat_message:write:admin, meeting:write:admin,
recording:read:admin (or their granular equivalents). Zoom Rooms devices
(optional, needs a Zoom Rooms licence): room:read:admin, or granular
zoom_rooms:read:list_rooms:admin + zoom_rooms:read:list_devices:admin (+ zoom_rooms:read:room:admin and
zoom_rooms:read:room_settings:admin for the profile / settings). Account settings: account:read:admin;
operation logs: report:read:admin.

API reference: https://developers.zoom.us/docs/api/
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from .. import guarded_http as requests

from ..base import (
    CollabAdapter,
    CollabMessage,
    ConnectionTestResult,
    EndpointDevice,
    MeetingRequest,
)
from ..registry import ProviderField, ProviderMeta
from ._collab_reads import optional, pages, without
from ._saas_http import check, http, iso

logger = logging.getLogger(__name__)

ZOOM_BASE = "https://api.zoom.us/v2"
ZOOM_OAUTH_URL = "https://zoom.us/oauth/token"
LABEL = "Zoom"
MAX_WINDOW_DAYS = 30  # Zoom caps a recordings / operation-log query at one month
_ROOM_SECRETS = ("activation_code", "room_passcode", "support_email", "support_phone")  # setup secrets, contacts
_RECORDING_SECRETS = ("recording_play_passcode", "share_url", "download_url", "play_url")  # access to the media


class ZoomAdapter(CollabAdapter):
    provider = "zoom"

    def _access_token(self, *, force: bool = False) -> str:
        token = self.oauth_tokens.get("access_token")
        expires_at = self.oauth_tokens.get("expires_at")
        if not force and token and (expires_at is None or expires_at > _now_ts() + 60):
            return token
        account_id = self.config.get("zoom_account_id")
        client_id = self.credentials.get("client_id")
        client_secret = self.credentials.get("client_secret")
        if not (account_id and client_id and client_secret):
            raise RuntimeError("Zoom: account id, client id or client secret is missing")
        resp = http("POST", ZOOM_OAUTH_URL, label="Zoom OAuth", verify=self.verify_ssl,
                    params={"grant_type": "account_credentials", "account_id": account_id},
                    auth=(client_id, client_secret))
        if resp.status_code != 200:
            raise RuntimeError(f"Zoom OAuth token request failed ({resp.status_code})"
                               " — check the account id, client id and client secret")
        body = resp.json()
        access = body["access_token"]
        expires_in = int(body.get("expires_in", 3600))
        self.oauth_tokens["access_token"] = access
        self.oauth_tokens["expires_at"] = _now_ts() + expires_in
        return access

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        """Zoom call with the S2S bearer token; one re-issued token on a 401 (tokens last an hour)."""
        headers = kwargs.pop("headers", {}) or {}
        headers.setdefault("Content-Type", "application/json")
        url = path if path.startswith("http") else f"{ZOOM_BASE}{path}"
        for force in (False, True):
            headers["Authorization"] = f"Bearer {self._access_token(force=force)}"
            # redirects followed: transcript/recording download_url answers 302 to Zoom's signed CDN URL
            resp = http(method, url, label="Zoom", verify=self.verify_ssl, headers=headers,
                        allow_redirects=True, **kwargs)
            if resp.status_code != 401 or not self.credentials.get("client_secret"):
                break
        return resp

    def _organiser(self) -> str:
        organiser = (self.config.get("organiser_email") or "").strip()
        if not organiser:
            raise RuntimeError("Zoom: organiser user (email or id) is not configured")
        return quote(organiser, safe="@")

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = self._request("GET", f"/users/{self._organiser()}")
            if resp.status_code == 200:
                return ConnectionTestResult(
                    success=True,
                    message="Zoom Server-to-Server OAuth OK; organiser user found.",
                    details={"account_id": resp.json().get("account_id")},
                )
            check(resp, LABEL, "user lookup")
            return ConnectionTestResult(success=False, message=f"Zoom user lookup returned {resp.status_code}")
        except Exception as exc:
            return ConnectionTestResult(success=False, message=str(exc))

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        """Zoom Team Chat — send a message to a channel."""
        resp = self._request(
            "POST",
            f"/chat/users/{self._organiser()}/messages",
            json={"message": f"**{message.title}**\n\n{message.body_markdown}",
                  "to_channel": channel_id},
        )
        return check(resp, LABEL, "chat send").json().get("id", "")

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        resp = self._request(
            "POST",
            f"/users/{self._organiser()}/meetings",
            json={
                "topic": request.subject,
                "type": 2,  # scheduled
                "start_time": iso(request.start_at),  # Zoom wants yyyy-MM-ddTHH:mm:ssZ for UTC
                "duration": request.duration_minutes,
                "agenda": request.body,
                "settings": {
                    "auto_recording": "cloud",
                    "meeting_invitees": [
                        {"email": e} for e in (request.attendee_emails or [])
                    ],
                },
            },
        )
        body = check(resp, LABEL, "create meeting").json()
        return {
            "join_url": body.get("join_url"),
            "meeting_id": body.get("id"),
            "raw": body,
        }

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        now = datetime.now(timezone.utc)
        # Zoom serves at most one month per query and defaults `from` to today, so the window is explicit.
        start = max(since.replace(tzinfo=since.tzinfo or timezone.utc) if since else now - timedelta(days=7),
                    now - timedelta(days=MAX_WINDOW_DAYS))
        params = {"from": start.strftime("%Y-%m-%d"), "to": now.strftime("%Y-%m-%d"), "page_size": 300}
        out = []
        while True:  # every page (next_page_token); the window is at most one month
            body = check(self._request("GET", f"/users/{self._organiser()}/recordings", params=params),
                         LABEL, "list recordings").json()
            for m in body.get("meetings") or []:
                out.append({
                    "recording_id": m.get("uuid") or m.get("id"),
                    "subject": m.get("topic"),
                    "started_at": m.get("start_time"),
                    "ended_at": _recording_end(m),
                    "download_url": (m.get("recording_files") or [{}])[0].get("download_url"),
                    # the rest of the meetings[] record and its files, minus passcodes and media links
                    "raw": {**without(m, _RECORDING_SECRETS + ("recording_files",)),
                            "recording_files": [without(f, _RECORDING_SECRETS) for f in m.get("recording_files") or []]},
                })
            if not body.get("next_page_token") or body["next_page_token"] == params.get("next_page_token"):
                break
            params = {**params, "next_page_token": body["next_page_token"]}
        return out

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """Every Zoom Rooms device (room computer, controller, scheduling display, ...).
        shortcut: one devices call per room; switch to a bulk device API if room counts outgrow the rate limit."""
        out: List[EndpointDevice] = []
        params: Dict[str, Any] = {}
        self.read_notes: Dict[str, str] = {}
        while len(out) < limit:
            body = check(self._request("GET", "/rooms", params=params), LABEL, "list rooms").json()
            for room in body.get("rooms") or []:
                if len(out) >= limit:
                    break
                rid = quote(str(room.get("id") or ""), safe="")
                devs = check(self._request("GET", f"/rooms/{rid}/devices"), LABEL, "list room devices").json()
                devs = [d for d in devs.get("devices") or [] if isinstance(d, dict) and d.get("id")]
                if devs:
                    room = {**room, **self._room_detail(rid)}
                out.extend(_room_device(d, room) for d in devs)
            if not body.get("next_page_token"):
                break
            params = {"next_page_token": body["next_page_token"]}
        return out[:limit]


    def _room_detail(self, rid: str) -> Dict[str, Any]:
        """The room's profile and its meeting-security / alert settings (each optional: a note when refused)."""
        get = lambda path, what, **kw: check(self._request("GET", path, **kw), LABEL, what).json()  # noqa: E731
        out: Dict[str, Any] = {}
        prof = optional(self.read_notes, "room profile", lambda: get(f"/rooms/{rid}", "room profile"))
        if isinstance(prof, dict):
            out["profile"] = {**prof, "basic": without(prof.get("basic"), _ROOM_SECRETS)}
        for kind in ("meeting", "alert"):
            got = optional(self.read_notes, f"room {kind} settings", lambda k=kind: get(
                f"/rooms/{rid}/settings", f"room {k} settings", params={"setting_type": k}))
            if isinstance(got, dict):
                out.setdefault("settings", {}).update(got)
        return out

    def fetch_workspace(self) -> Tuple[Optional[str], Dict[str, Any]]:
        """The Zoom account's settings (no host name: kept on the sync history) and its operation logs."""
        self.read_notes = getattr(self, "read_notes", None) or {}
        get = lambda path, what, **kw: check(self._request("GET", path, **kw), LABEL, what).json()  # noqa: E731
        raw: Dict[str, Any] = {"account_settings": get("/accounts/me/settings", "account settings")}
        sec = optional(self.read_notes, "account security settings",
                       lambda: get("/accounts/me/settings", "account security settings", params={"option": "security"}))
        if sec:
            raw["account_security"] = sec
        now = datetime.now(timezone.utc)
        window = {"from": (now - timedelta(days=MAX_WINDOW_DAYS)).strftime("%Y-%m-%d"), "to": now.strftime("%Y-%m-%d"),
                  "page_size": 300}

        def page(cursor):
            body = get("/report/operationlogs", "operation logs", params={**window, **({"next_page_token": cursor} if cursor else {})})
            return [without(r, ("operator",)) for r in body.get("operation_logs") or []], body.get("next_page_token")
        logs = optional(self.read_notes, "operation logs", lambda: pages(page))
        self.reports = {"operation_logs": logs} if logs is not None else {}
        return None, raw


def _room_device(d: Dict[str, Any], room: Optional[Dict[str, Any]] = None) -> EndpointDevice:
    macs = [m for m in d.get("device_mac_addresses") or [] if m]
    status = d.get("status")
    # the List Zoom Rooms record rides along (room status, location, tags); its activation code is a setup secret
    room = without(room or {}, ("activation_code",))
    return EndpointDevice(device_id=str(d["id"]), host_name=d.get("device_hostname") or None,
                          ip_address=d.get("ip_address") or None, mac_address=macs[0] if macs else None,
                          serial_number=d.get("serial_number") or None, os_name=d.get("device_system") or None,
                          agent_status=str(status).lower() if status else None, raw={**d, "room": room} if room else d)


def _recording_end(meeting: Dict[str, Any]) -> Optional[str]:
    ends = [f.get("recording_end") for f in (meeting.get("recording_files") or []) if f.get("recording_end")]
    return max(ends) if ends else None


def _now_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


META = ProviderMeta(
    provider="zoom",
    label="Zoom",
    category="collab",
    description="Schedule committee meetings, post Team Chat notifications, and list cloud recordings (Server-to-Server OAuth app).",
    auth_method="oauth2",
    fields=[
        ProviderField(key="zoom_account_id", label="Account id",
                      kind="text", required=True, is_credential=False),
        ProviderField(key="client_id", label="App client id",
                      kind="text", required=True,
                      help_text="Server-to-Server OAuth app. Add scope room:read:admin to bring Zoom Rooms devices into the inventory."),
        ProviderField(key="client_secret", label="App client secret",
                      kind="password", required=True),
        ProviderField(key="organiser_email", label="Organiser user (email or id)",
                      kind="text", required=True,
                      help_text="Zoom user who organises meetings, posts chat messages and owns the recordings. Server-to-Server apps cannot act as 'me'.",
                      is_credential=False),
    ],
    adapter_cls=ZoomAdapter,
    docs_url="https://developers.zoom.us/docs/api/",
)
