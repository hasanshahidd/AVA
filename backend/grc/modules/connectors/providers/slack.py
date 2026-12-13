"""Slack adapter: post alerts to channels via the Slack Web API.

Auth is a bot token (`xoxb-…`, scope `chat:write`, plus the bot invited to the
target channel). Every call is `Authorization: Bearer <token>`. Slack answers
HTTP 200 with `{"ok": false, "error": "..."}` on failures, so `ok` is checked
on every response.

  * test_connection: POST https://slack.com/api/auth.test
  * send_message:    POST https://slack.com/api/chat.postMessage (blocks + text fallback)
  * fetch_workspace: the workspace record, read-only (form-encoded: these read methods take no JSON body):
      auth.test (no scope), team.info (team:read), team.preferences.list (team.preferences:read),
      team.profile.get (users.profile:read: the profile field definitions, never a person's values),
      bots.info (users:read), and with an admin user token (scope `admin`, an Admin's xoxp token):
      team.billableInfo (counted, never per person), team.integrationLogs and team.accessLogs (paid plans)
      into the sync history; admin.teams.settings.info (Enterprise Grid, admin.teams:read).
    A scope / plan the token lacks is a note in read_notes, never a failed sync. The Audit Logs API
    (api.slack.com/audit/v1) needs an Enterprise Grid org-level token (auditlogs:read): not read.

Slack has no public meeting-scheduling or recording API (huddles are not
exposed), so schedule_meeting raises a clear error and list_recent_recordings
returns []. Use Teams, Zoom, Webex or Email for meetings.

API reference: https://api.slack.com/methods
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, MeetingRequest
from ..registry import ProviderField, ProviderMeta
from ._collab_reads import optional, pages
from ._saas_http import check, http, probe

SLACK_API = "https://slack.com/api"
LABEL = "Slack"
_AUTH_ERRORS = {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired"}
_LOG_PAGE = 1000      # team.accessLogs `count` maximum; team.integrationLogs states none
_LOG_MAX_PAGE = 100   # team.accessLogs `page` maximum: older rows are reached with `before`


class SlackAdapter(CollabAdapter):
    provider = "slack"

    def _call(self, method: str, payload: Dict[str, Any], *, form: bool = False, admin: bool = False) -> Dict[str, Any]:
        """A Web API method. `form`: arguments form-encoded (read methods that take no JSON body);
        `admin`: with the optional admin user token when one is set."""
        token = (admin and self.credentials.get("admin_token")) or self.credentials.get("bot_token")
        if not token:
            raise RuntimeError(f"{LABEL}: bot token is missing")
        headers = {"Authorization": f"Bearer {token}"}
        if form:
            resp = http("POST", f"{SLACK_API}/{method}", label=LABEL, data=payload, headers=headers)
        else:
            resp = http("POST", f"{SLACK_API}/{method}", label=LABEL, json=payload,
                        headers={**headers, "Content-Type": "application/json; charset=utf-8"})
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

    def fetch_workspace(self) -> Tuple[Optional[str], Dict[str, Any]]:
        """(workspace host, workspace record). The host (<domain>.slack.com) links the record only to an
        asset that already carries it; admin logs go to `self.reports` (the sync history)."""
        self.read_notes: Dict[str, str] = {}
        self.reports: Dict[str, List[Dict[str, Any]]] = {}
        notes = self.read_notes
        auth = {k: v for k, v in self._call("auth.test", {}).items() if k not in ("ok", "user")}  # user: a name
        raw: Dict[str, Any] = {"auth": auth}
        raw["team"] = optional(notes, "team.info", lambda: self._call("team.info", {}, form=True).get("team"))
        raw["preferences"] = optional(notes, "team.preferences.list", lambda: _body(
            self._call("team.preferences.list", {}, form=True)))
        raw["profile_fields"] = optional(notes, "team.profile.get", lambda: (
            self._call("team.profile.get", {}, form=True).get("profile") or {}).get("fields"))
        if auth.get("bot_id"):
            raw["bot"] = optional(notes, "bots.info", lambda: self._call(
                "bots.info", {"bot": auth["bot_id"]}, form=True).get("bot"))
        billable = optional(notes, "team.billableInfo", self._billable)
        if billable is not None:
            raw["billable"] = billable
        if auth.get("enterprise_id") and auth.get("team_id"):
            raw["admin_settings"] = optional(notes, "admin.teams.settings.info", lambda: self._call(
                "admin.teams.settings.info", {"team_id": auth["team_id"]}, admin=True).get("team"))
        else:
            notes["admin.teams.settings.info"] = "not read: Enterprise Grid only (this workspace is not in an org)"
        for method, key in (("team.integrationLogs", "integration_logs"), ("team.accessLogs", "access_logs")):
            rows = optional(notes, method, lambda m=method: self._logs(m))
            if rows is not None:  # who: user ids / names stay out (people); what, when, from where stays
                self.reports[key] = [{k: v for k, v in r.items() if k not in ("user_id", "username", "user_name")}
                                     if isinstance(r, dict) else r for r in rows]
        notes["audit logs"] = "not read: the Audit Logs API needs an Enterprise Grid org-level token (auditlogs:read)"
        raw = {k: v for k, v in raw.items() if v not in (None, {}, [])}
        host = (urlparse(auth.get("url") or "").hostname or "").lower() or None
        return host, raw

    def _billable(self) -> Dict[str, int]:
        """team.billableInfo is keyed by person: only the counts are kept."""
        def page(cursor):
            body = self._call("team.billableInfo", {"limit": 1000, **({"cursor": cursor} if cursor else {})},
                              form=True, admin=True)
            info = body.get("billable_info") or {}
            return [{"billing_active": bool((v or {}).get("billing_active"))} for v in info.values()], \
                (body.get("response_metadata") or {}).get("next_cursor")
        rows = pages(page, limit=10**9)
        return {"members": len(rows), "billing_active": sum(r["billing_active"] for r in rows)}

    def _logs(self, method: str) -> List[Dict[str, Any]]:
        """Every page of team.integrationLogs / team.accessLogs (page / pages; accessLogs past page 100
        continues with `before` = the oldest row's date_first)."""
        state = {"page": 1, "before": None}

        def page(_cursor):
            args = {"count": _LOG_PAGE, "page": state["page"], **({"before": state["before"]} if state["before"] else {})}
            body = self._call(method, args, form=True, admin=True)
            rows = [r for r in body.get("logs") or body.get("logins") or [] if isinstance(r, dict)]
            paging = body.get("paging") or {}
            if not rows or state["page"] >= int(paging.get("pages") or 0):
                return rows, None
            if state["page"] >= _LOG_MAX_PAGE and method == "team.accessLogs":
                state["page"], state["before"] = 1, min(int(r.get("date_first") or 0) for r in rows) - 1
            else:
                state["page"] += 1
            return rows, f"{state['before']}:{state['page']}"
        return pages(page)


def _body(body: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in body.items() if k not in ("ok", "response_metadata", "warning")}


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
        ProviderField(key="admin_token", label="Admin user token (xoxp-…, optional)", kind="password", required=False,
                      help_text="A workspace Admin's user token with the admin scope adds the integration and access logs "
                                "(paid plans) and billable-seat counts to each sync. Add team:read, team.preferences:read, "
                                "users.profile:read and users:read to the bot for the workspace record."),
    ],
    adapter_cls=SlackAdapter,
    docs_url="https://api.slack.com/methods/chat.postMessage",
)
