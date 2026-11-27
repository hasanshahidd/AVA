"""Mattermost adapter: post alerts to channels via the Mattermost API v4.

Works with self-hosted and cloud Mattermost. Auth is
`Authorization: Bearer <token>`, using a personal access token or a bot account
token that is a member of the target channels.

  * test_connection: GET  /api/v4/users/me
  * send_message:    POST /api/v4/posts  {channel_id, message}

Mattermost has no meeting-scheduling or recording REST API (Calls is a plugin
without one), so schedule_meeting raises a clear error and
list_recent_recordings returns [].

API reference: https://developers.mattermost.com/api-documentation/
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, MeetingRequest
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, probe

LABEL = "Mattermost"


class MattermostAdapter(CollabAdapter):
    provider = "mattermost"

    def _request(self, method: str, path: str, **kwargs):
        token = self.credentials.get("access_token")
        if not token:
            raise RuntimeError(f"{LABEL}: access token is missing")
        url = f"{base_url(self.console_url, LABEL)}/api/v4{path}"
        return http(method, url, label=LABEL, verify=self.verify_ssl,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}, **kwargs)

    def test_connection(self) -> ConnectionTestResult:
        def run():
            resp = check(self._request("GET", "/users/me"), LABEL, "users/me")
            me = resp.json()
            return resp.headers.get("X-Version-Id"), {"user_id": me.get("id"), "username": me.get("username")}
        return probe(LABEL, run, "Authenticated to Mattermost.")

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        channel = channel_id or self.config.get("default_channel_id")
        if not channel:
            raise RuntimeError(f"{LABEL}: no channel given and no default channel configured")
        text = f"#### {message.title}\n{message.body_markdown}"
        if message.link_url:
            text += f"\n[View in CAIVA]({message.link_url})"
        resp = self._request("POST", "/posts", json={"channel_id": channel, "message": text})
        return str(check(resp, LABEL, "create post").json().get("id") or "")

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        raise RuntimeError("Mattermost has no meeting-scheduling API; schedule meetings through Teams, Zoom, Webex or Email.")

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return []  # no recordings API


META = ProviderMeta(
    provider="mattermost",
    label="Mattermost",
    category="collab",
    description="Post alerts and findings to Mattermost channels (self-hosted or cloud) with a bot or personal access token.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Server URL", kind="url", required=True,
                      placeholder="https://mattermost.example.com", is_credential=False),
        ProviderField(key="access_token", label="Bot / personal access token", kind="password", required=True),
        ProviderField(key="default_channel_id", label="Default channel id", kind="text", required=False,
                      is_credential=False, help_text="Channel used when an alert does not name one."),
    ],
    adapter_cls=MattermostAdapter,
    docs_url="https://developers.mattermost.com/api-documentation/#/operations/CreatePost",
)
