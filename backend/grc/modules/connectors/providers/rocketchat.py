"""Rocket.Chat adapter: post alerts to rooms via the Rocket.Chat REST API.

Auth uses a personal access token: the `X-Auth-Token` and `X-User-Id` headers
on every call.

  * test_connection: GET  /api/v1/me
  * send_message:    POST /api/v1/chat.postMessage  {roomId | channel, text}
    (a target starting with '#' or '@' is sent as `channel`, otherwise as `roomId`)
  * fetch_devices:   GET  /api/v1/statistics (read-only; `view-statistics` permission): the
    self-hosted server onto the inventory with its host OS, Node / MongoDB versions and deployment, plus
    GET /api/info (build and commit; view-statistics) and GET /api/v1/instances.get (each cluster instance's
    host and OS; view-statistics), each a note in read_notes when refused

Rocket.Chat has no meeting-scheduling or recording REST API, so
schedule_meeting raises a clear error and list_recent_recordings returns [].

API reference: https://developer.rocket.chat/apidocs
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, EndpointDevice, MeetingRequest
from ..registry import ProviderField, ProviderMeta
from ._collab_reads import optional
from ._saas_http import base_url, check, http, probe

LABEL = "Rocket.Chat"
_CLOUD = (".rocket.chat",)  # Rocket.Chat Cloud workspaces run on Rocket.Chat's hosts, not the bank's


class RocketChatAdapter(CollabAdapter):
    provider = "rocketchat"

    def _request(self, method: str, path: str, *, api: str = "/api/v1", **kwargs):
        token, user_id = self.credentials.get("auth_token"), self.credentials.get("user_id")
        if not (token and user_id):
            raise RuntimeError(f"{LABEL}: personal access token or user id is missing")
        url = f"{base_url(self.console_url, LABEL)}{api}{path}"
        return http(method, url, label=LABEL, verify=self.verify_ssl,
                    headers={"X-Auth-Token": token, "X-User-Id": user_id, "Accept": "application/json"}, **kwargs)

    def test_connection(self) -> ConnectionTestResult:
        def run():
            me = check(self._request("GET", "/me"), LABEL, "me").json()
            return None, {"user_id": me.get("_id"), "username": me.get("username")}
        return probe(LABEL, run, "Authenticated to Rocket.Chat.")

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        target = channel_id or self.config.get("default_channel")
        if not target:
            raise RuntimeError(f"{LABEL}: no room given and no default room configured")
        text = f"*{message.title}*\n{message.body_markdown}"
        if message.link_url:
            text += f"\n[View in CAIVA]({message.link_url})"
        key = "channel" if target[:1] in ("#", "@") else "roomId"
        body = check(self._request("POST", "/chat.postMessage", json={key: target, "text": text}),
                     LABEL, "chat.postMessage").json()
        if not body.get("success"):
            raise RuntimeError(f"{LABEL} chat.postMessage failed: {body.get('error') or 'unknown error'}")
        return str((body.get("message") or {}).get("_id") or "")

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        raise RuntimeError("Rocket.Chat has no meeting-scheduling API; schedule meetings through Teams, Zoom, Webex or Email.")

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return []  # no recordings API

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """The self-hosted server, from its statistics (the statistics carry no host name: the server URL names it)."""
        host = (urlparse(base_url(self.console_url, LABEL)).hostname or "").lower()
        if not host or host.endswith(_CLOUD):
            return []
        stats = check(self._request("GET", "/statistics"), LABEL, "statistics").json() or {}
        stats.pop("statsToken", None)  # a cloud-registration token, not server data
        self.read_notes: Dict[str, str] = {}
        info = optional(self.read_notes, "server info", lambda: check(
            self._request("GET", "/info", api="/api"), LABEL, "info").json())
        if isinstance(info, dict):  # without view-statistics the build / commit block is simply absent
            stats["server_info"] = {k: v for k, v in info.items() if k not in ("success", "supportedVersions")}
            commit = (stats["server_info"].get("info") or {}).get("commit")
            if isinstance(commit, dict):
                commit.pop("author", None)  # a developer's name
        instances = optional(self.read_notes, "instances", lambda: check(
            self._request("GET", "/instances.get"), LABEL, "instances.get").json().get("instances"))
        if instances:
            stats["instances"] = [{k: v for k, v in i.items() if k != "broadcastAuth"} for i in instances
                                  if isinstance(i, dict)]
        os_ = stats.get("os") or {}
        os_name = " ".join(str(x) for x in (os_.get("type"), os_.get("release")) if x) or None
        return [EndpointDevice(device_id=str(stats.get("uniqueId") or host), host_name=host, os_name=os_name, raw=stats)]


META = ProviderMeta(
    provider="rocketchat",
    label="Rocket.Chat",
    category="collab",
    description="Post alerts and findings to Rocket.Chat rooms (self-hosted or cloud) with a personal access token.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Server URL", kind="url", required=True,
                      placeholder="https://chat.example.com", is_credential=False),
        ProviderField(key="user_id", label="User id", kind="text", required=True,
                      help_text="User id shown when the personal access token was created."),
        ProviderField(key="auth_token", label="Personal access token", kind="password", required=True,
                      help_text="With the view-statistics permission a self-hosted server also lands on the inventory."),
        ProviderField(key="default_channel", label="Default room", kind="text", required=False,
                      placeholder="#security-alerts", is_credential=False,
                      help_text="Room id, #channel or @user used when an alert does not name one."),
    ],
    adapter_cls=RocketChatAdapter,
    docs_url="https://developer.rocket.chat/apidocs/post-message",
)
