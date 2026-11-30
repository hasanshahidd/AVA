"""Zendesk Support adapter — two-way ticketing.

Pushes findings as tickets (`POST /api/v2/tickets.json`); pulls status back in
batches of 100 (`GET /api/v2/tickets/show_many.json?ids=`); closes by setting
status `solved` with an internal note.

Auth: HTTP Basic API-token auth — username `{email}/token`, password the token.
API reference: https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from ..base import ConnectionTestResult, ExternalComment, ExternalRecord, TicketingAdapter, TicketRequest, TicketStatus
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, parse_dt, probe, ticket_text

logger = logging.getLogger(__name__)

LABEL = "Zendesk"
_BATCH = 100  # show_many limit
_STATUS = {"new": "new", "open": "in_progress", "pending": "on_hold", "hold": "on_hold",
           "solved": "resolved", "closed": "closed"}
_PRIORITY = {"critical": "urgent", "high": "high", "medium": "normal", "low": "low"}


class ZendeskAdapter(TicketingAdapter):
    provider = "zendesk"
    # Zendesk has no resolution field: resolution notes go out as a comment.
    readable = writable = frozenset({"status", "priority", "assignee", "group"})
    supports_attachments = True
    webhook_mode = "zendesk"
    status_defaults = {"new": "new", "in_progress": "open", "on_hold": "pending", "resolved": "solved"}
    priority_defaults = dict(_PRIORITY)

    def _call(self, method: str, path: str, action: str, ok=(200, 201, 202, 204), headers=None, **kw):
        email, token = self.credentials.get("email"), self.credentials.get("api_token")
        if not (email and token):
            raise RuntimeError(f"{LABEL}: credentials missing email/API token")
        resp = http(method, f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, auth=(f"{email}/token", token),
                    headers=headers or {"Accept": "application/json", "Content-Type": "application/json"}, **kw)
        return check(resp, LABEL, action, ok=ok)

    # ── two-way sync ──

    def get_record(self, external_id: str):
        resp = self._call("GET", f"/api/v2/tickets/{external_id}.json", "read", ok=(200, 404),
                          params={"include": "users"})
        if resp.status_code == 404:
            return None
        body = resp.json()
        t = body.get("ticket") or {}
        emails = {u.get("id"): u.get("email") for u in body.get("users") or []}
        comments = self._call("GET", f"/api/v2/tickets/{external_id}/comments.json", "read comments").json()
        raw = (t.get("status") or "").lower()
        return ExternalRecord(
            external_id=external_id, status=raw or None, normalised_status=_STATUS.get(raw),
            priority=t.get("priority"), assignee=emails.get(t.get("assignee_id")),
            group=str(t["group_id"]) if t.get("group_id") else None, updated_at=parse_dt(t.get("updated_at")),
            comments=[ExternalComment(id=str(c.get("id")), body=(c.get("plain_body") or c.get("body") or "").strip(),
                                      public=bool(c.get("public")), author=str(c.get("author_id") or ""),
                                      created_at=parse_dt(c.get("created_at")))
                      for c in comments.get("comments") or []],
        )

    def push_changes(self, external_id: str, changes: Dict[str, Any]) -> None:
        fields: Dict[str, Any] = {k: changes[k] for k in ("status", "priority") if k in changes}
        if "assignee" in changes:
            fields["assignee_email"] = changes["assignee"]
        if "group" in changes:
            fields["group_id"] = int(changes["group"])
        if fields:
            self.update_ticket(external_id, fields)

    def add_comment(self, external_id: str, text: str, public: bool) -> None:
        self.update_ticket(external_id, {"comment": {"body": text, "public": public}})

    def add_attachment(self, external_id: str, filename: str, content: bytes, content_type: str) -> None:
        up = self._call("POST", "/api/v2/uploads.json", "upload", params={"filename": filename}, data=content,
                        headers={"Accept": "application/json", "Content-Type": content_type or "application/binary"}).json()
        token = (up.get("upload") or {}).get("token")
        if not token:
            raise RuntimeError(f"{LABEL}: upload returned no token")
        self.update_ticket(external_id, {"comment": {"body": f"Attachment from the CAIVA Help Desk: {filename}",
                                                     "uploads": [token], "public": False}})

    def record_url(self, external_id: str):
        return f"{(self.console_url or '').rstrip('/')}/agent/tickets/{external_id}"

    def test_connection(self) -> ConnectionTestResult:
        def run():
            user = self._call("GET", "/api/v2/users/me.json", "test").json().get("user") or {}
            if not user.get("id"):  # Zendesk answers anonymous callers with an id-less user
                raise RuntimeError(f"{LABEL}: authentication rejected — check the email and API token")
            return {"user": user.get("email"), "role": user.get("role")}
        return probe(LABEL, run, "Authenticated to Zendesk.")

    def create_ticket(self, request: TicketRequest) -> str:
        ticket: Dict[str, Any] = {
            "subject": (request.summary or "")[:255],
            "comment": {"body": ticket_text(request)},
            "priority": _PRIORITY.get((request.severity or "").lower(), "normal"),
            "type": "incident",
        }
        group = str(request.assignment_group or self.config.get("group_id") or "").strip()
        if group.isdigit():
            ticket["group_id"] = int(group)
        body = self._call("POST", "/api/v2/tickets.json", "create_ticket", json={"ticket": ticket}).json()
        tid = (body.get("ticket") or {}).get("id")
        if not tid:
            raise RuntimeError(f"{LABEL}: create returned no ticket id")
        return str(tid)

    def update_ticket(self, external_id: str, fields: Dict[str, Any]) -> bool:
        self._call("PUT", f"/api/v2/tickets/{external_id}.json", "update_ticket", json={"ticket": fields})
        return True

    def close_ticket(self, external_id: str, resolution_note: str) -> bool:
        fields: Dict[str, Any] = {"status": "solved"}
        if resolution_note:
            fields["comment"] = {"body": resolution_note, "public": False}
        return self.update_ticket(external_id, fields)

    def fetch_statuses(self, external_ids: List[str]) -> List[TicketStatus]:
        out: List[TicketStatus] = []
        for i in range(0, len(external_ids), _BATCH):
            ids = ",".join(external_ids[i:i + _BATCH])
            # Deleted tickets are simply absent from show_many's result.
            for t in self._call("GET", "/api/v2/tickets/show_many.json", "fetch_statuses",
                                params={"ids": ids}).json().get("tickets") or []:
                raw = (t.get("status") or "").lower()
                out.append(TicketStatus(
                    external_id=str(t.get("id")), status=raw,
                    normalised_status=_STATUS.get(raw, "new"),
                    last_updated_at=parse_dt(t.get("updated_at")),
                    extra={"zendesk_status": raw},
                ))
        return out


META = ProviderMeta(
    provider="zendesk",
    label="Zendesk",
    category="ticketing",
    description="Two-way ticket sync with Zendesk Support. Push vulnerabilities as tickets; solved/closed status syncs back.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Zendesk URL", kind="url", is_credential=False,
                      placeholder="https://yourcompany.zendesk.com"),
        ProviderField(key="email", label="Agent email", kind="text", required=True),
        ProviderField(key="api_token", label="API token", kind="password", required=True,
                      help_text="Admin Center → Apps and integrations → Zendesk API → API token."),
        ProviderField(key="group_id", label="Default group id", kind="text", required=False,
                      is_credential=False, help_text="Numeric Zendesk group id for new tickets."),
    ],
    adapter_cls=ZendeskAdapter,
    docs_url="https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/",
)
