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

from ..base import ConnectionTestResult, TicketingAdapter, TicketRequest, TicketStatus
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

    def _call(self, method: str, path: str, action: str, **kw):
        email, token = self.credentials.get("email"), self.credentials.get("api_token")
        if not (email and token):
            raise RuntimeError(f"{LABEL}: credentials missing email/API token")
        resp = http(method, f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, auth=(f"{email}/token", token),
                    headers={"Accept": "application/json", "Content-Type": "application/json"}, **kw)
        return check(resp, LABEL, action)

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
