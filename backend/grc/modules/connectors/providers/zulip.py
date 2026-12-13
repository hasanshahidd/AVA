"""Zulip adapter: post alerts to a channel (stream) topic via the Zulip REST API.

Works with self-hosted Zulip and Zulip Cloud (`https://<org>.zulipchat.com`).
Auth is HTTP Basic with a bot's email address and API key (Settings → Bots).

  * test_connection: GET  /api/v1/users/me
  * send_message:    POST /api/v1/messages  (form: type=stream, to=<channel>, topic, content)
  * fetch_devices:   GET  /api/v1/server_settings (read-only): a self-hosted server onto the
    inventory with its version and sign-in settings (Zulip Cloud is skipped: Zulip's hosts), plus the
    organisation's settings from POST /api/v1/register (fetch_event_types=["realm"]: realm_* keys only;
    this opens a short-lived event queue the server expires itself)

Zulip answers `{"result": "error", "msg": ..., "code": ...}` on failures (401
for a bad key, 400 for an unknown channel), so `result` is checked on every
response. Zulip has no meeting-scheduling or recording API (calls are links to
an external video provider), so schedule_meeting raises a clear error and
list_recent_recordings returns [].

API reference: https://zulip.com/api/send-message
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, EndpointDevice, MeetingRequest
from ..registry import ProviderField, ProviderMeta
from ._collab_reads import optional
from ._saas_http import base_url, check, http, probe

LABEL = "Zulip"
_CLOUD = (".zulipchat.com",)  # Zulip Cloud organisations run on Zulip's hosts, not the bank's
DEFAULT_TOPIC = "CAIVA alerts"
_TOPIC_MAX = 60        # Zulip's topic length limit (max_topic_length)
_CONTENT_MAX = 10000   # Zulip's message length limit in bytes (max_message_length)


class ZulipAdapter(CollabAdapter):
    provider = "zulip"

    def _call(self, method: str, path: str, action: str, **kwargs) -> Dict[str, Any]:
        email, key = self.credentials.get("bot_email"), self.credentials.get("api_key")
        if not (email and key):
            raise RuntimeError(f"{LABEL}: bot email or API key is missing")
        url = f"{base_url(self.console_url, LABEL)}/api/v1{path}"
        resp = http(method, url, label=LABEL, verify=self.verify_ssl, auth=(email, key), **kwargs)
        if resp.status_code == 400:  # a Zulip validation error: its code says why, the key never appears in it
            raise RuntimeError(f"{LABEL} {action} failed: {_error_code(resp)}")
        body = check(resp, LABEL, action, ok=(200,)).json() or {}
        if body.get("result") != "success":
            raise RuntimeError(f"{LABEL} {action} failed: {body.get('code') or 'error'}")
        return body

    def test_connection(self) -> ConnectionTestResult:
        def run():
            me = self._call("GET", "/users/me", "users/me")
            return None, {"user_id": me.get("user_id"), "email": me.get("email"), "is_bot": me.get("is_bot")}
        return probe(LABEL, run, "Authenticated to Zulip.")

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        channel = (channel_id or self.config.get("default_channel") or "").strip()
        if not channel:
            raise RuntimeError(f"{LABEL}: no channel given and no default channel configured")
        topic = (self.config.get("topic") or DEFAULT_TOPIC).strip()[:_TOPIC_MAX]
        text = f"**{message.title}**\n{message.body_markdown}"
        if message.link_url:
            text += f"\n[View in CAIVA]({message.link_url})"
        body = self._call("POST", "/messages", "send message", data={
            "type": "stream", "to": channel, "topic": topic,
            "content": text.encode("utf-8")[:_CONTENT_MAX].decode("utf-8", "ignore"),
        })
        return str(body.get("id") or "")

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        raise RuntimeError("Zulip has no meeting-scheduling API; schedule meetings through Teams, Zoom, Webex or Email.")

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return []  # no recordings API

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """The self-hosted Zulip server (server_settings has no host name: the server URL names it)."""
        host = (urlparse(base_url(self.console_url, LABEL)).hostname or "").lower()
        if not host or host.endswith(_CLOUD):
            return []
        settings = {k: v for k, v in self._call("GET", "/server_settings", "server settings").items()
                    if k not in ("result", "msg")}
        self.read_notes: Dict[str, str] = {}
        realm = optional(self.read_notes, "realm settings", lambda: self._call(
            "POST", "/register", "register", data={"fetch_event_types": '["realm"]', "event_types": '["realm"]',
                                                   "apply_markdown": "false"}))
        if isinstance(realm, dict):  # the organisation's settings only (no queue id, no users)
            settings["realm"] = {k: v for k, v in realm.items() if k.startswith("realm_")}
        return [EndpointDevice(device_id=host, host_name=host, raw=settings)]


def _error_code(resp) -> str:
    try:
        return str((resp.json() or {}).get("code") or "BAD_REQUEST")[:60]
    except ValueError:
        return "BAD_REQUEST"


META = ProviderMeta(
    provider="zulip",
    label="Zulip",
    category="collab",
    description="Post alerts and findings to a Zulip channel topic (self-hosted or Zulip Cloud) with a bot's API key.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Server URL", kind="url", required=True,
                      placeholder="https://bank.zulipchat.com", is_credential=False),
        ProviderField(key="bot_email", label="Bot email", kind="text", required=True,
                      help_text="Email address of a Zulip bot (Settings → Personal settings → Bots) subscribed to the target channels."),
        ProviderField(key="api_key", label="Bot API key", kind="password", required=True),
        ProviderField(key="default_channel", label="Default channel", kind="text", required=False,
                      placeholder="security-alerts", is_credential=False,
                      help_text="Channel (stream) name used when an alert does not name one."),
        ProviderField(key="topic", label="Topic", kind="text", required=False,
                      placeholder=DEFAULT_TOPIC, is_credential=False,
                      help_text="Topic the alerts are posted under (60 characters max)."),
    ],
    adapter_cls=ZulipAdapter,
    docs_url="https://zulip.com/api/send-message",
)
