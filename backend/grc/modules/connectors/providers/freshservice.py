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

from ..base import (
    AssetTicket, ConnectionTestResult, ExternalComment, ExternalRecord, TicketingAdapter, TicketRequest, TicketStatus,
)
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._saas_http import base_url, check, http, parse_dt, probe, ticket_text

logger = logging.getLogger(__name__)

LABEL = "Freshservice"
_OPEN, _PENDING, _RESOLVED, _CLOSED = 2, 3, 4, 5
_STATUS = {_OPEN: "new", _PENDING: "on_hold", _RESOLVED: "resolved", _CLOSED: "closed"}
_STATUS_NAME = {_OPEN: "Open", _PENDING: "Pending", _RESOLVED: "Resolved", _CLOSED: "Closed"}
# Freshservice priority: 1 Low, 2 Medium, 3 High, 4 Urgent.
_PRIORITY = {"critical": 4, "high": 3, "medium": 2, "low": 1}
_FILTER_PAGE = 30     # the filter endpoint answers 30 tickets a page
# View a Ticket embeds (api.freshservice.com "View a Ticket"): its assets, timestamps (stats), tags and the
# services it impacts; each costs one API credit. A plan that rejects one falls back to assets only.
_INCLUDE = "assets,stats,tags,impacted_services"


class FreshserviceAdapter(TicketingAdapter):
    provider = "freshservice"
    # Freshservice has no resolution field by default: resolution notes go out as a comment.
    readable = writable = frozenset({"status", "priority", "assignee", "group"})
    supports_attachments = True
    status_defaults = {"new": str(_OPEN), "in_progress": str(_OPEN), "on_hold": str(_PENDING), "resolved": str(_RESOLVED)}
    priority_defaults = {k: str(v) for k, v in _PRIORITY.items()}

    def _call(self, method: str, path: str, action: str, ok=(200, 201, 204), headers=None, **kw):
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: API key is missing")
        url = f"{base_url(self.console_url, LABEL)}{path}"
        resp = rep.with_retry(lambda: http(  # a 429 waits for Retry-After (per-minute plan rate limits)
            method, url, label=LABEL, verify=self.verify_ssl, auth=(key, "X"),
            headers=headers or {"Accept": "application/json", "Content-Type": "application/json"}, **kw))
        return check(resp, LABEL, action, ok=ok)

    # ── two-way sync ──

    def get_record(self, external_id: str):
        resp = self._call("GET", f"/api/v2/tickets/{external_id}", "read", ok=(200, 404))
        if resp.status_code == 404:
            return None
        t = resp.json().get("ticket") or {}
        convs = self._call("GET", f"/api/v2/tickets/{external_id}/conversations", "read conversations",
                           params={"per_page": 100}).json().get("conversations") or []
        email = None
        if t.get("responder_id"):
            email = (self._call("GET", f"/api/v2/agents/{t['responder_id']}", "read agent").json()
                     .get("agent") or {}).get("email")
        code = t.get("status")
        return ExternalRecord(
            external_id=external_id, status=str(code) if code is not None else None,
            normalised_status=_STATUS.get(code, "in_progress"),
            priority=str(t["priority"]) if t.get("priority") is not None else None, assignee=email,
            group=str(t["group_id"]) if t.get("group_id") else None, updated_at=parse_dt(t.get("updated_at")),
            comments=[ExternalComment(id=str(c.get("id")), body=(c.get("body_text") or "").strip(),
                                      public=not c.get("private"), author=c.get("from_email") or str(c.get("user_id") or ""),
                                      created_at=parse_dt(c.get("created_at"))) for c in convs],
        )

    def push_changes(self, external_id: str, changes: Dict[str, Any]) -> None:
        fields: Dict[str, Any] = {k: int(changes[k]) for k in ("status", "priority") if k in changes}
        if "group" in changes:
            fields["group_id"] = int(changes["group"])
        if "assignee" in changes:
            agents = self._call("GET", "/api/v2/agents", "find agent", params={"email": changes["assignee"]}).json().get("agents") or []
            if not agents:
                raise RuntimeError(f"{LABEL}: no agent with that email")
            fields["responder_id"] = agents[0]["id"]
        if fields:
            self.update_ticket(external_id, fields)

    def add_comment(self, external_id: str, text: str, public: bool) -> None:
        self._call("POST", f"/api/v2/tickets/{external_id}/notes", "add note",
                   json={"body": html.escape(text).replace("\n", "<br>"), "private": not public})

    def add_attachment(self, external_id: str, filename: str, content: bytes, content_type: str) -> None:
        self._call("POST", f"/api/v2/tickets/{external_id}/notes", "attach", headers={"Accept": "application/json"},
                   data={"body": f"Attachment from the CAIVA Help Desk: {html.escape(filename)}", "private": "true"},
                   files={"attachments[]": (filename, content, content_type or "application/octet-stream")})

    def record_url(self, external_id: str):
        return f"{(self.console_url or '').rstrip('/')}/a/tickets/{external_id}"

    def fetch_asset_tickets(self, *, limit: int = 5000) -> List[AssetTicket]:
        """Open and pending incidents (GET /api/v2/tickets/filter), each viewed whole with its assets, stats,
        tags and impacted services: the list has no asset link, so one view per ticket. The viewed ticket
        (custom_fields, due_by / fr_due_by / is_escalated SLA fields included) is kept as raw.
        Views go round over syncs (rep.Rotation "ticket views", ITEM_SECONDS a sync): when this sync viewed only
        part, open_ticket_ids (every listed open ticket) lets the summaries keep the tickets not viewed."""
        self.read_notes: Dict[str, str] = {}
        self.__dict__.pop("open_ticket_ids", None)
        include = _INCLUDE
        found: List[Dict[str, Any]] = []
        page = 1
        while len(found) < limit:
            rows = self._call("GET", "/api/v2/tickets/filter", "list open tickets",
                              params={"query": f'"status:{_OPEN} OR status:{_PENDING}"', "page": page}).json().get("tickets") or []
            found.extend(t for t in rows if t.get("id") and (t.get("type") or "Incident") == "Incident")
            if len(rows) < _FILTER_PAGE:
                break
            page += 1
        out: List[AssetTicket] = []
        found = found[:limit]
        rot = rep.rotation(self, "ticket views", found, key=lambda t: t["id"])
        for t in rot:
            resp = self._call("GET", f"/api/v2/tickets/{t['id']}", "read ticket assets", ok=(200, 400, 404),
                              params={"include": include})
            if resp.status_code == 400 and include != "assets":
                self.read_notes["ticket stats, tags, impacted services"] = "not read: the account or plan rejected these embeds (400)"
                include = "assets"
                resp = self._call("GET", f"/api/v2/tickets/{t['id']}", "read ticket assets", ok=(200, 404),
                                  params={"include": include})
            elif resp.status_code == 400:
                check(resp, LABEL, "read ticket assets")
            tk = (resp.json().get("ticket") or {}) if resp.status_code == 200 else {}
            out.extend(AssetTicket(
                ticket_id=str(tk.get("id")), priority=str(tk["priority"]) if tk.get("priority") is not None else None,
                state=_STATUS_NAME.get(tk.get("status"), str(tk.get("status") or "")) or None,
                category=tk.get("category") or None, title=tk.get("subject") or None, opened_at=parse_dt(tk.get("created_at")),
                due_at=parse_dt(tk.get("due_by")), ci_id=str(a.get("display_id") or "") or None, name=a.get("name") or None,
                raw=tk)
                for a in tk.get("assets") or [])
        if not rep.finish(self, rot):
            self.open_ticket_ids = {str(t["id"]) for t in found}
        return out[:limit]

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
