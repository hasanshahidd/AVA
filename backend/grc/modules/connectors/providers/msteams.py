"""Microsoft Teams adapter via Microsoft Graph API.

Outbound:
  * Post alerts to a channel. With a `webhook_url` (Teams Workflows "post to a
    channel when a webhook request is received", or a legacy incoming webhook)
    an Adaptive Card is POSTed to it. That is the supported route for a service
    integration, because Graph rejects app-only tokens for channel posts.
    Without a webhook, it uses `POST /teams/{tid}/channels/{cid}/messages` with
    the delegated token from the OAuth connect flow.
  * Schedule committee meetings via `POST /me/onlineMeetings` (or
    `/users/{userId}/onlineMeetings` for service-principal flows).
  * List meeting recordings ready for transcription pickup via
    `GET /users/{organiser}/onlineMeetings/getAllRecordings(meetingOrganizerUserId=...,startDateTime=...)`
    (needs `organiser_user_id` = the organiser's Entra object id, and an
    application access policy granting the app access to that user's meetings).

Auth: OAuth2 client-credentials flow (preferred for service accounts)
or delegated flow. The OAuth router places `access_token` + `refresh_token`
in `oauth_tokens`. We auto-refresh on 401.

App registration prerequisites (Azure AD app):
  * `ChannelMessage.Send` (delegated) or `ChannelMessage.Send.Group`
    (app, requires resource-specific consent)
  * `OnlineMeetings.ReadWrite` (delegated) or `OnlineMeetings.ReadWrite.All`
  * `OnlineMeetingRecording.Read.All` (app)
  * `Organization.Read.All` (app) for the connection test (`GET /organization`)
  * optional, read-only, each a note in read_notes when refused:
      - `Teamwork.Read.All` (app): GET /teamwork (Teams enabled, data region)
      - `TeamworkDevice.Read.All` (app): Teams Rooms / phones / panels from GET beta /teamwork/devices and each
        device's GET beta /teamwork/devices/{id}/health (Microsoft lists these beta APIs as deprecated; when
        Graph no longer answers, the sync notes it)
    teamsAppSettings has no application permission (delegated only): not read.
    The tenant (GET /organization, + GET /teamwork) is the workspace record: it lands only on an asset that
    already carries the tenant's default verified domain, and is always kept on the sync history.
"""
from __future__ import annotations

import logging
from html import escape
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
from ._saas_http import base_url, check, http, iso

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
GRAPH_BETA = "https://graph.microsoft.com/beta"
_DEVICE_PAGE = 50  # teamwork/devices $top maximum
# people and their contact details on the organization record; a device's user / editors / free-text notes
ORG_PERSONAL = ("businessPhones", "marketingNotificationEmails", "securityComplianceNotificationMails",
                "securityComplianceNotificationPhones", "technicalNotificationMails", "privacyProfile")
_DEVICE_PERSONAL = ("currentUser", "createdBy", "lastModifiedBy", "notes")


class MsTeamsAdapter(CollabAdapter):
    provider = "msteams"

    # ─── Auth ───────────────────────────────────────────────────────

    def _access_token(self, *, force: bool = False) -> str:
        token = self.oauth_tokens.get("access_token")
        expires_at = self.oauth_tokens.get("expires_at")
        if not force and token and (expires_at is None or expires_at > _now_ts() + 60):
            return token
        # Client-credentials (re)issue
        tenant_id = self.config.get("ms_tenant_id")
        client_id = self.credentials.get("client_id")
        client_secret = self.credentials.get("client_secret")
        if not (tenant_id and client_id and client_secret):
            raise RuntimeError("Microsoft Graph: tenant id, client id or client secret is missing")
        token_url = f"https://login.microsoftonline.com/{quote(str(tenant_id), safe='')}/oauth2/v2.0/token"
        resp = http("POST", token_url, label="Microsoft Graph token", verify=self.verify_ssl, data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": "https://graph.microsoft.com/.default",
        })
        if resp.status_code != 200:
            raise RuntimeError(f"Microsoft Graph token request failed ({resp.status_code} {_aad_error(resp)})"
                               " — check the tenant id, client id and client secret")
        body = resp.json()
        access = body["access_token"]
        expires_in = int(body.get("expires_in", 3600))
        self.oauth_tokens["access_token"] = access
        self.oauth_tokens["expires_at"] = _now_ts() + expires_in
        return access

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        """Graph call with the bearer token; one re-issued token on a 401 (expired or revoked)."""
        headers = kwargs.pop("headers", {}) or {}
        headers.setdefault("Content-Type", "application/json")
        url = path if path.startswith("http") else f"{GRAPH_BASE}{path}"
        for force in (False, True):
            headers["Authorization"] = f"Bearer {self._access_token(force=force)}"
            resp = http(method, url, label="Microsoft Graph", verify=self.verify_ssl, headers=headers, **kwargs)
            if resp.status_code != 401 or not self.credentials.get("client_secret"):
                break
        return resp

    # ─── BaseConnectorAdapter ───────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = self._request("GET", "/organization")
            if resp.status_code == 200:
                body = resp.json()
                org = (body.get("value") or [{}])[0]
                return ConnectionTestResult(
                    success=True,
                    message="Authenticated to Microsoft Graph.",
                    server_version=org.get("displayName"),
                    details={"tenant_id": org.get("id")},
                )
            check(resp, "Microsoft Graph", "GET /organization")
            return ConnectionTestResult(success=False, message=f"Graph /organization returned {resp.status_code}")
        except Exception as exc:
            logger.warning("MS Teams test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    # ─── CollabAdapter ──────────────────────────────────────────────

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        if self.credentials.get("webhook_url"):
            return self._send_webhook(message)
        team_id = self.config.get("team_id")
        if not team_id:
            raise RuntimeError("MS Teams provider_config missing team_id")

        color = {
            "critical": "Attention",
            "warning": "Warning",
            "info": "Default",
        }.get(message.severity, "Default")

        body_html = f"<h3>{escape(message.title)}</h3><p>{escape(message.body_markdown)}</p>"
        if message.link_url:
            body_html += f'<p><a href="{escape(message.link_url, quote=True)}">View in CAIVA</a></p>'

        resp = self._request(
            "POST",
            f"/teams/{team_id}/channels/{channel_id}/messages",
            json={
                "body": {"contentType": "html", "content": body_html},
                "importance": "high" if message.severity == "critical" else "normal",
                "subject": message.title,
                "attachments": [],
                # color via card tone not directly supported on plain channel
                # messages; we surface severity via the title prefix instead.
                "summary": f"[{color}] {message.title}",
            },
        )
        return check(resp, "Microsoft Teams", "send_message").json().get("id", "")

    def _send_webhook(self, message: CollabMessage) -> str:
        """POST an Adaptive Card to the configured Teams webhook. Webhooks
        return no message id (Workflows answers 202, legacy webhooks 200 "1")."""
        label = "Microsoft Teams webhook"
        url = base_url(self.credentials.get("webhook_url"), label)
        card: Dict[str, Any] = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard", "version": "1.4",
            "body": [
                {"type": "TextBlock", "text": message.title, "weight": "Bolder", "size": "Medium", "wrap": True,
                 "color": {"critical": "Attention", "warning": "Warning"}.get(message.severity, "Default")},
                {"type": "TextBlock", "text": message.body_markdown, "wrap": True},
            ],
        }
        if message.link_url:
            card["actions"] = [{"type": "Action.OpenUrl", "title": "View in CAIVA", "url": message.link_url}]
        resp = http("POST", url, label=label, verify=self.verify_ssl, json={
            "type": "message",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                             "contentUrl": None, "content": card}],
        })
        check(resp, label, "post")
        return "webhook"

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        organiser_id = self.config.get("organiser_user_id")
        path = (
            f"/users/{organiser_id}/onlineMeetings"
            if organiser_id else "/me/onlineMeetings"
        )
        end_at = request.start_at + timedelta(minutes=request.duration_minutes)
        resp = self._request(
            "POST",
            path,
            json={
                "subject": request.subject,
                "startDateTime": request.start_at.isoformat(),
                "endDateTime": end_at.isoformat(),
                "participants": {
                    "attendees": [
                        {"upn": email, "role": "attendee"}
                        for email in (request.attendee_emails or [])
                    ],
                },
            },
        )
        body = check(resp, "Microsoft Teams", "schedule_meeting").json()
        return {
            "join_url": body.get("joinUrl") or body.get("joinWebUrl"),
            "meeting_id": body.get("id"),
            "raw": body,
        }

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        organiser = (self.config.get("organiser_user_id") or "").strip()
        if not organiser:
            logger.warning("MS Teams recordings skipped: organiser_user_id is not configured")
            return []
        start = iso(since or (datetime.now(timezone.utc) - timedelta(days=7)))
        url = (f"/users/{organiser}/onlineMeetings/getAllRecordings("
               f"meetingOrganizerUserId='{organiser}',startDateTime={start})")
        out: List[Dict[str, Any]] = []
        while url:  # every page (@odata.nextLink, Graph only)
            body = check(self._request("GET", url), "Microsoft Teams", "getAllRecordings").json()
            for r in body.get("value") or []:
                out.append({
                    "recording_id": r.get("id"),
                    "subject": None,  # recordings carry the meeting id, not its subject
                    "meeting_id": r.get("meetingId"),
                    "started_at": r.get("createdDateTime"),
                    "ended_at": r.get("endDateTime"),
                    "download_url": r.get("recordingContentUrl"),
                    "raw": without(r, ("meetingOrganizer", "content")),  # callId, contentCorrelationId, ...
                })
            url = _graph_next(body)
        return out

    # ─── Tenant and Teams devices (read-only) ───────────────────────

    def fetch_workspace(self) -> Tuple[Optional[str], Dict[str, Any]]:
        """(the tenant's default verified domain, {organization, teamwork})."""
        self.read_notes = getattr(self, "read_notes", None) or {}
        return tenant_record(self, self.read_notes, teamwork=True)

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """Teams Rooms, phones, panels and displays (beta teamworkDevice) with each one's health."""
        self.read_notes = getattr(self, "read_notes", None) or {}

        def page(cursor):
            body = check(self._request("GET", cursor or f"{GRAPH_BETA}/teamwork/devices",
                                       params=None if cursor else {"$top": _DEVICE_PAGE}),
                         "Microsoft Teams", "teamwork devices").json()
            return body.get("value") or [], _graph_next(body)
        rows = pages(page, limit=limit)
        out = []
        for d in rows:
            did = quote(str(d.get("id") or ""), safe="")
            health = optional(self.read_notes, "device health", lambda: check(
                self._request("GET", f"{GRAPH_BETA}/teamwork/devices/{did}/health"), "Microsoft Teams", "device health").json())
            out.append(_teams_device({**without(d, _DEVICE_PERSONAL),
                                      **({"health": without(health, _DEVICE_PERSONAL + ("@odata.context",))}
                                         if isinstance(health, dict) else {})}))
        return out


def tenant_record(adapter, notes: Dict[str, str], *, teamwork: bool) -> Tuple[Optional[str], Dict[str, Any]]:
    """GET /organization (Organization.Read.All), without people's contact details, and optionally
    GET /teamwork. Shared by the Teams and Office 365 connectors."""
    body = check(adapter._request("GET", "/organization"), "Microsoft Graph", "organization").json()
    org = without((body.get("value") or [{}])[0], ORG_PERSONAL)
    raw: Dict[str, Any] = {"organization": org}
    if teamwork:
        tw = optional(notes, "teamwork", lambda: check(adapter._request("GET", "/teamwork"), "Microsoft Graph",
                                                       "teamwork").json())
        if isinstance(tw, dict):
            raw["teamwork"] = without(tw, ("@odata.context",))
        notes.setdefault("teamsAppSettings", "not read: Graph offers no application permission for it (delegated only)")
    domains = org.get("verifiedDomains") or []
    default = next((d.get("name") for d in domains if isinstance(d, dict) and d.get("isDefault")), None)
    return (str(default).lower() if default else None), raw


def _teams_device(d: Dict[str, Any]) -> EndpointDevice:
    hw = d.get("hardwareDetail") or {}
    macs = [m for m in hw.get("macAddresses") or [] if m]
    status = d.get("healthStatus")
    os_ = (((d.get("health") or {}).get("softwareUpdateHealth") or {}).get("operatingSystemSoftwareUpdateStatus") or {})
    return EndpointDevice(device_id=str(d.get("id")), mac_address=macs[0] if macs else None,
                          serial_number=hw.get("serialNumber") or None, os_name=os_.get("currentVersion") or None,
                          agent_status=str(status).lower() if status else None, raw=d)


def _graph_next(body: Dict[str, Any]) -> Optional[str]:
    """@odata.nextLink, followed only on Graph itself (the bearer token never leaves it)."""
    url = body.get("@odata.nextLink")
    return url if isinstance(url, str) and url.startswith("https://graph.microsoft.com/") else None


def _aad_error(resp) -> str:
    """The Entra error code only (e.g. invalid_client); never the description or the request."""
    try:
        return str((resp.json() or {}).get("error") or "")[:60]
    except ValueError:
        return ""


def _now_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


META = ProviderMeta(
    provider="msteams",
    label="Microsoft Teams",
    category="collab",
    description="Post alerts to Teams channels, schedule committee meetings, and pull meeting recordings via Microsoft Graph.",
    auth_method="oauth2",
    fields=[
        ProviderField(key="ms_tenant_id", label="Azure AD tenant id",
                      kind="text", required=True,
                      help_text="GUID of your Azure AD tenant.",
                      is_credential=False),
        ProviderField(key="client_id", label="App registration client id",
                      kind="text", required=True),
        ProviderField(key="client_secret", label="App registration client secret",
                      kind="password", required=True),
        ProviderField(key="webhook_url", label="Channel webhook URL (recommended)",
                      kind="password", required=False,
                      help_text="Teams Workflows 'post to a channel when a webhook request is received' URL. Alerts post here as Adaptive Cards; Graph does not allow app-only channel posts."),
        ProviderField(key="team_id", label="Default Team id",
                      kind="text", required=False,
                      help_text="Used as the target team for outbound alerts.",
                      is_credential=False),
        ProviderField(key="organiser_user_id", label="Meeting organiser user id (optional)",
                      kind="text", required=False,
                      help_text="Entra object id of the user who organises scheduled meetings and whose recordings are listed (needs an application access policy). Defaults to the OAuth principal for scheduling.",
                      is_credential=False),
    ],
    adapter_cls=MsTeamsAdapter,
    oauth_scopes=[
        "https://graph.microsoft.com/.default",
    ],
    docs_url="https://learn.microsoft.com/en-us/graph/api/overview",
)
