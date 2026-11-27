"""Freshservice adapter — two-way ticketing (Freshservice API v2).

Pushes findings as tickets (`POST /api/v2/tickets`) raised on behalf of the
configured requester email; pulls status back per ticket
(`GET /api/v2/tickets/{id}?include=stats`); closes by adding a note and setting
status Resolved.

Auth: HTTP Basic with the agent API key as username and "X" as password.
API reference: https://api.freshservice.com/v2/
"""
from __future__ import annotations

import html
import logging
from typing import Any, Dict, List

from ..base import ConnectionTestResult, TicketingAdapter, TicketRequest, TicketStatus
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, parse_dt, probe, ticket_text

logger = logging.getLogger(__name__)

LABEL = "Freshservice"
_OPEN, _PENDING, _RESOLVED, _CLOSED = 2, 3, 4, 5
_STATUS = {_OPEN: "new", _PENDING: "on_hold", _RESOLVED: "resolved", _CLOSED: "closed"}
_STATUS_NAME = {_OPEN: "Open", _PENDING: "Pending", _RESOLVED: "Resolved", _CLOSED: "Closed"}
# Freshservice priority: 1 Low, 2 Medium, 3 High, 4 Urgent.
_PRIORITY = {"critical": 4, "high": 3, "medium": 2, "low": 1}


class FreshserviceAdapter(TicketingAdapter):
    provider = "freshservice"

    def _call(self, method: str, path: str, action: str, ok=(200, 201, 204), **kw):
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: API key is missing")
        resp = http(method, f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, auth=(key, "X"),
                    headers={"Accept": "application/json", "Content-Type": "application/json"}, **kw)
        return check(resp, LABEL, action, ok=ok)

    def test_connection(self) -> ConnectionTestResult:
        def run():
            self._call("GET", "/api/v2/tickets", "test", params={"per_page": 1})
            return {"endpoint": "/api/v2/tickets"}
        return probe(LABEL, run, "Authenticated to Freshservice.")

    def create_ticket(self, request: TicketRequest) -> str:
        email = (self.config.get("requester_email") or "").strip()
        if not email:
            raise RuntimeError(f"{LABEL}: requester email is not configured")
        ticket: Dict[str, Any] = {
            "subject": (request.summary or "")[:255],
            "description": html.escape(ticket_text(request)).replace("\n", "<br>"),
            "email": email,
            "priority": _PRIORITY.get((request.severity or "").lower(), 2),
            "status": _OPEN,
        }
        group = str(self.config.get("group_id") or "").strip()
        if group.isdigit():
            ticket["group_id"] = int(group)
        body = self._call("POST", "/api/v2/tickets", "create_ticket", json=ticket).json()
        tid = (body.get("ticket") or {}).get("id")
        if not tid:
            raise RuntimeError(f"{LABEL}: create returned no ticket id")
        return str(tid)

    def update_ticket(self, external_id: str, fields: Dict[str, Any]) -> bool:
        self._call("PUT", f"/api/v2/tickets/{external_id}", "update_ticket", json=fields)
        return True

    def close_ticket(self, external_id: str, resolution_note: str) -> bool:
        if resolution_note:
            self._call("POST", f"/api/v2/tickets/{external_id}/notes", "add note",
                       json={"body": resolution_note, "private": False})
        return self.update_ticket(external_id, {"status": _RESOLVED})

    def fetch_statuses(self, external_ids: List[str]) -> List[TicketStatus]:
        # shortcut: one GET per ticket (v2 has no fetch-by-id-list); fine at itsm_service's 500-link cap.
        out: List[TicketStatus] = []
        for ext in external_ids:
            resp = self._call("GET", f"/api/v2/tickets/{ext}", "fetch_status", ok=(200, 404),
                              params={"include": "stats"})
            if resp.status_code == 404:
                continue
            t = resp.json().get("ticket") or {}
            code = t.get("status")
            out.append(TicketStatus(
                external_id=str(t.get("id") or ext),
                status=_STATUS_NAME.get(code, str(code)),
                normalised_status=_STATUS.get(code, "in_progress"),  # custom statuses are active work
                last_updated_at=parse_dt(t.get("updated_at")),
                resolved_at=parse_dt((t.get("stats") or {}).get("resolved_at")),
                extra={"freshservice_status": code},
            ))
        return out


META = ProviderMeta(
    provider="freshservice",
    label="Freshservice",
    category="ticketing",
    description="Two-way ticket sync with Freshservice. Push vulnerabilities as tickets; resolutions sync back.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Helpdesk URL", kind="url", is_credential=False,
                      placeholder="https://yourcompany.freshservice.com"),
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="Agent API key (Profile settings → API key)."),
        ProviderField(key="requester_email", label="Requester email", kind="text", required=True,
                      is_credential=False,
                      help_text="Email the tickets are raised on behalf of, e.g. a security-team mailbox."),
        ProviderField(key="group_id", label="Default group id", kind="text", required=False,
                      is_credential=False, help_text="Numeric Freshservice agent-group id for new tickets."),
    ],
    adapter_cls=FreshserviceAdapter,
    docs_url="https://api.freshservice.com/v2/",
)
