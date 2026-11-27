"""Slack adapter: post alerts to channels via the Slack Web API.

Auth is a bot token (`xoxb-…`, scope `chat:write`, plus the bot invited to the
target channel). Every call is `Authorization: Bearer <token>`. Slack answers
HTTP 200 with `{"ok": false, "error": "..."}` on failures, so `ok` is checked
on every response.

  * test_connection: POST https://slack.com/api/auth.test
  * send_message:    POST https://slack.com/api/chat.postMessage (blocks + text fallback)

Slack has no public meeting-scheduling or recording API (huddles are not
exposed), so schedule_meeting raises a clear error and list_recent_recordings
returns []. Use Teams, Zoom, Webex or Email for meetings.

API reference: https://api.slack.com/methods
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, MeetingRequest
from ..registry import ProviderField, ProviderMeta
from ._saas_http import check, http, probe

SLACK_API = "https://slack.com/api"
LABEL = "Slack"
_AUTH_ERRORS = {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired"}


class SlackAdapter(CollabAdapter):
    provider = "slack"

    def _call(self, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        token = self.credentials.get("bot_token")
        if not token:
            raise RuntimeError(f"{LABEL}: bot token is missing")
        resp = http("POST", f"{SLACK_API}/{method}", label=LABEL, json=payload,
                    headers={"Authorization": f"Bearer {token}",
                             "Content-Type": "application/json; charset=utf-8"})
        body = check(resp, LABEL, method).json()
        if not body.get("ok"):
            err = body.get("error") or "unknown_error"
            if err in _AUTH_ERRORS:
                raise RuntimeError(f"{LABEL}: authentication rejected ({err}) — check the bot token")
            raise RuntimeError(f"{LABEL} {method} failed: {err}")
        return body

    def test_connection(self) -> ConnectionTestResult:
        def run():
            b = self._call("auth.test", {})
            return b.get("team"), {"team": b.get("team"), "bot_user": b.get("user"), "url": b.get("url")}
        return probe(LABEL, run, "Authenticated to Slack.")

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        channel = channel_id or self.config.get("default_channel")
        if not channel:
            raise RuntimeError(f"{LABEL}: no channel given and no default channel configured")
        text = f"*{message.title}*\n{message.body_markdown}"
        if message.link_url:
            text += f"\n<{message.link_url}|View in CAIVA>"
        body = self._call("chat.postMessage", {
            "channel": channel,
            "text": f"{message.title}: {message.body_markdown}"[:3000],  # notification fallback
            "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text[:3000]}}],
        })
        return str(body.get("ts") or "")

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        raise RuntimeError("Slack has no meeting-scheduling API; schedule meetings through Teams, Zoom, Webex or Email.")

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return []  # Slack exposes no meeting recordings


META = ProviderMeta(
    provider="slack",
    label="Slack",
    category="collab",
    description="Post alerts and findings to Slack channels through a Slack app bot token (chat:write). Meetings are not supported by Slack's API.",
    auth_method="token",
    fields=[
        ProviderField(key="bot_token", label="Bot token (xoxb-…)", kind="password", required=True,
                      help_text="Bot User OAuth Token of your Slack app with the chat:write scope. Invite the bot to the target channels."),
        ProviderField(key="default_channel", label="Default channel id", kind="text", required=False,
                      placeholder="C0123456789", is_credential=False,
                      help_text="Channel used when an alert does not name one."),
    ],
    adapter_cls=SlackAdapter,
    docs_url="https://api.slack.com/methods/chat.postMessage",
)
