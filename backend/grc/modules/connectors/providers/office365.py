"""Office 365 / Microsoft 365 adapter — collaboration via Graph.

Targets calendar + Outlook notifications, for tenants that want meeting
invites and email alerts but not Teams channel posts.

Auth: Entra ID app registration, client-credentials flow (same as
`msteams.py`). Application permissions (admin consent):
  * Mail.Send            → POST /users/{sender}/sendMail
  * Calendars.ReadWrite  → POST /users/{organiser}/events (Teams online meeting)
  * DeviceManagementManagedDevices.Read.All (optional) → GET /deviceManagement/managedDevices
    (Intune devices onto the inventory; the collab sync just notes it when missing)
  * Organization.Read.All (optional) → GET /organization: the tenant record (plans, domains, directory
    sync, tenant type; people's contact details left out) plus the organiser calendar's settings. It lands
    only on an asset that already carries the tenant's default verified domain; always on the sync history.
Recordings are not exposed on the calendar/mail surface: use the Microsoft
Teams connector for recording pickup.
"""
from __future__ import annotations

import logging
from html import escape
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from ..base import (
    CollabAdapter,
    CollabMessage,
    ConnectionTestResult,
    EndpointDevice,
    MeetingRequest,
)
from ..registry import ProviderField, ProviderMeta
from ._collab_reads import optional, without
from ._saas_http import check, probe
from .entra import intune_managed_devices
from .msteams import MsTeamsAdapter, tenant_record

logger = logging.getLogger(__name__)

LABEL = "Office 365"
_BATCH_SIZE = 20  # Graph JSON batching ceiling
# Returned only by a single-device GET that $selects them (the list answers null / 0). Never asked for: notes
# (admin free text that can name people), udid / iccid (personal), activationLockBypassCode and
# remoteAssistanceSessionUrl (secrets).
_SINGLE_GET_ONLY = ("ethernetMacAddress", "physicalMemoryInBytes")
_SINGLE_GET_SELECT = ",".join(("id",) + _SINGLE_GET_ONLY)


class Office365Adapter(CollabAdapter):
    provider = "office365"

    # Same client-credentials token (one re-issue on 401) + Graph plumbing as the Teams adapter.
    _access_token = MsTeamsAdapter._access_token
    _request = MsTeamsAdapter._request

    def test_connection(self) -> ConnectionTestResult:
        """Reads the organiser's default calendar: proves the token and the
        Calendars.ReadWrite application permission on that mailbox."""
        def run():
            organiser = self._organiser()
            cal = check(self._request("GET", f"/users/{organiser}/calendar"), LABEL, "calendar check").json()
            return None, {"organiser": self.config.get("organiser_upn"), "calendar": cal.get("name")}
        return probe(LABEL, run, "Office 365 / Graph reachable; organiser calendar accessible.")

    def _organiser(self) -> str:
        organiser = (self.config.get("organiser_upn") or "").strip()
        if not organiser:
            raise RuntimeError(f"{LABEL}: organiser UPN is not configured")
        return quote(organiser, safe="@")

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        """`channel_id` is interpreted as an email recipient for the O365
        adapter. Sends via `/users/<from>/sendMail`."""
        sender = quote((self.config.get("notification_sender_upn") or "").strip(), safe="@")
        if not sender:
            raise RuntimeError("O365 provider_config missing notification_sender_upn")
        resp = self._request(
            "POST",
            f"/users/{sender}/sendMail",
            json={
                "message": {
                    "subject": message.title,
                    "body": {"contentType": "HTML", "content": _format_email_body(message)},
                    "toRecipients": [{"emailAddress": {"address": channel_id}}],
                    "importance": "high" if message.severity == "critical" else "normal",
                },
                "saveToSentItems": True,
            },
        )
        check(resp, LABEL, "sendMail")
        return f"mailto:{channel_id}"

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        organiser = self._organiser()
        end = request.start_at + timedelta(minutes=request.duration_minutes)
        resp = self._request(
            "POST",
            f"/users/{organiser}/events",
            json={
                "subject": request.subject,
                "body": {"contentType": "HTML", "content": request.body},
                "start": {"dateTime": _utc_local(request.start_at), "timeZone": "UTC"},
                "end":   {"dateTime": _utc_local(end),              "timeZone": "UTC"},
                "attendees": [
                    {"emailAddress": {"address": e, "name": e}, "type": "required"}
                    for e in (request.attendee_emails or [])
                ],
                "isOnlineMeeting": True,
                "onlineMeetingProvider": "teamsForBusiness",
            },
        )
        body = check(resp, LABEL, "create event").json()
        return {
            "join_url": (body.get("onlineMeeting") or {}).get("joinUrl"),
            "meeting_id": body.get("id"),
            "raw": body,
        }

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        # O365 doesn't expose recordings via the calendar surface — these
        # land in Stream / Teams. Use the MS Teams adapter for recording
        # pickup instead.
        return []

    def fetch_workspace(self) -> Tuple[Optional[str], Dict[str, Any]]:
        self.read_notes = getattr(self, "read_notes", None) or {}
        host, raw = tenant_record(self, self.read_notes, teamwork=False)
        cal = optional(self.read_notes, "organiser calendar", lambda: check(
            self._request("GET", f"/users/{self._organiser()}/calendar"), LABEL, "calendar").json())
        if isinstance(cal, dict):  # the mailbox owner's name / address are not kept
            raw["organiser_calendar"] = without(cal, ("owner", "@odata.context"))
        return host, raw

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        self.read_notes = getattr(self, "read_notes", None) or {}
        devices = intune_managed_devices(lambda url, params=None: self._request("GET", url, params=params),
                                         LABEL, limit=limit)
        details = self._device_details([d.device_id for d in devices]) or {}
        for d in devices:
            extra = details.get(d.device_id) or {}
            d.raw = {**(d.raw or {}), **extra}
            d.mac_address = d.mac_address or extra.get("ethernetMacAddress")
        return devices

    def _device_details(self, ids: List[str]) -> Optional[Dict[str, Dict[str, Any]]]:
        """Intune properties Graph returns only on a single-device GET that $selects them (the list answers
        null / 0), one GET per device sent through JSON batching (20 per call). None, with a read note, when
        not one could be read."""
        what = "Intune device details"
        urls = {i: f"/deviceManagement/managedDevices/{i}?$select={_SINGLE_GET_SELECT}" for i in ids if i}
        out: Dict[str, Dict[str, Any]] = {}
        failed: Dict[int, int] = {}
        try:
            items = list(urls.items())
            for n in range(0, len(items), _BATCH_SIZE):
                chunk = items[n:n + _BATCH_SIZE]
                body = check(self._request("POST", "/$batch", json={"requests": [
                    {"id": str(k), "method": "GET", "url": u} for k, (_, u) in enumerate(chunk)]}), LABEL, what).json()
                for r in (body or {}).get("responses") or []:
                    status = int(r.get("status") or 0)
                    if status == 200 and isinstance(r.get("body"), dict):
                        out[chunk[int(r["id"])][0]] = {k: v for k, v in r["body"].items()
                                                       if k in _SINGLE_GET_ONLY and v not in (None, "", 0)}
                    else:
                        failed[status] = failed.get(status, 0) + 1
        except Exception as exc:  # noqa: BLE001 - optional detail never fails the device sync
            logger.warning("Office 365 %s not read: %s", what, exc)
            self.read_notes[what] = f"not read: {str(exc)[:200]}"
            return None
        if urls and not out:
            self.read_notes[what] = f"not read: every request answered {sorted(failed)}"
            return None
        self.read_notes[what] = f"{len(out)} of {len(urls)} read" + (f" (failed: {failed})" if failed else "")
        return out


def _utc_local(dt: datetime) -> str:
    """Graph dateTimeTimeZone wants a wall-clock time (no offset) read in `timeZone`."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _format_email_body(message: CollabMessage) -> str:
    body = f"<h2>{escape(message.title)}</h2><p>{escape(message.body_markdown)}</p>"
    if message.link_url:
        body += f'<p><a href="{escape(message.link_url, quote=True)}">View in CAIVA</a></p>'
    return body


META = ProviderMeta(
    provider="office365",
    label="Office 365 / Outlook",
    category="collab",
    description="Send email notifications and create calendar invites (with Teams meeting link). Requires app permissions Calendars.ReadWrite + Mail.Send.",
    auth_method="oauth2",
    fields=[
        ProviderField(key="ms_tenant_id", label="Azure AD tenant id",
                      kind="text", required=True, is_credential=False),
        ProviderField(key="client_id", label="Client id",
                      kind="text", required=True,
                      help_text="App registration. Add application permission DeviceManagementManagedDevices.Read.All to bring Intune devices into the inventory."),
        ProviderField(key="client_secret", label="Client secret",
                      kind="password", required=True),
        ProviderField(key="organiser_upn", label="Organiser UPN",
                      kind="text", required=True,
                      help_text="Email/UPN of the user account that creates calendar invites.",
                      is_credential=False),
        ProviderField(key="notification_sender_upn", label="Notification sender UPN",
                      kind="text", required=False,
                      help_text="Email/UPN of the mailbox used for outbound alert emails.",
                      is_credential=False),
    ],
    adapter_cls=Office365Adapter,
    docs_url="https://learn.microsoft.com/en-us/graph/api/overview",
)
