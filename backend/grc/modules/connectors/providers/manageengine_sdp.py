"""ManageEngine ServiceDesk Plus adapter — two-way ticketing (REST API v3).

Pushes findings as requests (`POST /api/v3/requests`); pulls status back per
request (`GET /api/v3/requests/{id}`); closes by setting status Resolved with
the resolution text. Every v3 call carries its JSON as the `input_data`
parameter (form field on POST/PUT, query string on GET).

Auth: on-premises technician API key in the `authtoken` header.
API reference: https://www.manageengine.com/products/service-desk/sdpop-v3-api/
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from ..base import (
    AssetTicket, ConnectionTestResult, ExternalComment, ExternalRecord, TicketingAdapter, TicketRequest, TicketStatus,
)
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, parse_dt, probe, ticket_text

logger = logging.getLogger(__name__)

LABEL = "ManageEngine ServiceDesk Plus"
_ACCEPT = "application/vnd.manageengine.sdp.v3+json"
_STATUS = {"open": "new", "in progress": "in_progress", "onhold": "on_hold", "on hold": "on_hold",
           "resolved": "resolved", "closed": "closed", "cancelled": "cancelled", "canceled": "cancelled"}
# SDP's default priority names.
_PRIORITY = {"critical": "High", "high": "High", "medium": "Medium", "low": "Low"}
_PAGE = 100           # v3 list maximum
_REQUEST_READS = 500  # shortcut: open requests read for their assets per sync; raise when a client needs more


class ManageEngineSdpAdapter(TicketingAdapter):
    provider = "manageengine_sdp"
    readable = writable = frozenset({"status", "priority", "assignee", "group", "resolution"})
    status_defaults = {"new": "Open", "in_progress": "In Progress", "on_hold": "Onhold", "resolved": "Resolved"}
    priority_defaults = dict(_PRIORITY)

    def _call(self, method: str, path: str, action: str, input_data: Optional[Dict[str, Any]] = None,
              ok=(200, 201)):
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: technician API key is missing")
        kw: Dict[str, Any] = {}
        if input_data is not None:
            kw["params" if method == "GET" else "data"] = {"input_data": json.dumps(input_data)}
        resp = http(method, f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, headers={"authtoken": key, "Accept": _ACCEPT}, **kw)
        check(resp, LABEL, action, ok=ok)
        if resp.status_code == 200 or resp.status_code == 201:
            rs = (resp.json() or {}).get("response_status") or {}
            if isinstance(rs, dict) and str(rs.get("status", "")).lower() == "failed":
                raise RuntimeError(f"{LABEL} {action} failed: {json.dumps(rs.get('messages') or rs)[:200]}")
        return resp

    def test_connection(self) -> ConnectionTestResult:
        def run():
            self._call("GET", "/api/v3/requests", "test", {"list_info": {"row_count": 1}})
            return {"endpoint": "/api/v3/requests"}
        return probe(LABEL, run, "Authenticated to ManageEngine ServiceDesk Plus.")

    def create_ticket(self, request: TicketRequest) -> str:
        req: Dict[str, Any] = {
            "subject": (request.summary or "")[:250],
            "description": ticket_text(request),
            "priority": {"name": _PRIORITY.get((request.severity or "").lower(), "Medium")},
            "status": {"name": "Open"},
        }
        requester = (self.config.get("requester_email") or "").strip()
        if requester:
            req["requester"] = {"email_id": requester}
        group = request.assignment_group or self.config.get("group")
        if group:
            req["group"] = {"name": group}
        body = self._call("POST", "/api/v3/requests", "create_ticket", {"request": req}).json()
        rid = (body.get("request") or {}).get("id")
        if not rid:
            raise RuntimeError(f"{LABEL}: create returned no request id")
        return str(rid)

    def update_ticket(self, external_id: str, fields: Dict[str, Any]) -> bool:
        self._call("PUT", f"/api/v3/requests/{external_id}", "update_ticket", {"request": fields})
        return True

    def close_ticket(self, external_id: str, resolution_note: str) -> bool:
        fields: Dict[str, Any] = {"status": {"name": "Resolved"}}
        if resolution_note:
            fields["resolution"] = {"content": resolution_note}
        return self.update_ticket(external_id, fields)

    def fetch_statuses(self, external_ids: List[str]) -> List[TicketStatus]:
        # shortcut: one GET per request; fine at itsm_service's 500-link cap.
        out: List[TicketStatus] = []
        for ext in external_ids:
            resp = self._call("GET", f"/api/v3/requests/{ext}", "fetch_status", ok=(200, 404))
            if resp.status_code == 404:
                continue
            r = resp.json().get("request") or {}
            name = ((r.get("status") or {}).get("name") or "").strip()
            out.append(TicketStatus(
                external_id=str(r.get("id") or ext), status=name,
                normalised_status=_STATUS.get(name.lower(), "in_progress"),  # custom statuses are active work
                last_updated_at=parse_dt(_ms(r.get("last_updated_time"))),
                resolved_at=parse_dt(_ms(r.get("resolved_time"))),
                resolution_note=(r.get("resolution") or {}).get("content"),
                extra={"sdp_status": name},
            ))
        return out

    # ── two-way sync ──

    def get_record(self, external_id: str):
        resp = self._call("GET", f"/api/v3/requests/{external_id}", "read", ok=(200, 404))
        if resp.status_code == 404:
            return None
        r = resp.json().get("request") or {}
        notes = self._call("GET", f"/api/v3/requests/{external_id}/notes", "read notes",
                           {"list_info": {"row_count": 100}}).json().get("notes") or []
        name = ((r.get("status") or {}).get("name") or "").strip()
        return ExternalRecord(
            external_id=external_id, status=name or None, normalised_status=_STATUS.get(name.lower(), "in_progress"),
            priority=(r.get("priority") or {}).get("name"), assignee=(r.get("technician") or {}).get("email_id"),
            group=(r.get("group") or {}).get("name"), resolution=(r.get("resolution") or {}).get("content") or None,
            updated_at=parse_dt(_ms(r.get("last_updated_time"))),
            comments=[ExternalComment(id=str(n.get("id")), body=(n.get("description") or "").strip(),
                                      public=bool(n.get("show_to_requester")),
                                      author=(n.get("created_by") or {}).get("email_id"),
                                      created_at=parse_dt(_ms(n.get("created_time")))) for n in notes],
        )

    def push_changes(self, external_id: str, changes: Dict[str, Any]) -> None:
        fields: Dict[str, Any] = {k: {"name": changes[k]} for k in ("status", "priority", "group") if k in changes}
        if "assignee" in changes:
            fields["technician"] = {"email_id": changes["assignee"]}
        if "resolution" in changes:
            fields["resolution"] = {"content": changes["resolution"]}
        if fields:
            self.update_ticket(external_id, fields)

    def add_comment(self, external_id: str, text: str, public: bool) -> None:
        self._call("POST", f"/api/v3/requests/{external_id}/notes", "add note",
                   {"note": {"description": text, "show_to_requester": public}})

    def record_url(self, external_id: str):
        return f"{(self.console_url or '').rstrip('/')}/WorkOrder.do?woMode=viewWO&woID={external_id}"

    def fetch_asset_tickets(self, *, limit: int = 5000) -> List[AssetTicket]:
        """Open requests (status.in_progress), each read for its linked `assets`: the list does not
        carry them, so one GET per request (capped)."""
        ids: List[str] = []
        start = 1
        while len(ids) < _REQUEST_READS:
            body = self._call("GET", "/api/v3/requests", "list open requests", {"list_info": {
                "row_count": _PAGE, "start_index": start,
                "search_criteria": [{"field": "status.in_progress", "condition": "is", "values": [True]}]}}).json()
            rows = body.get("requests") or []
            ids.extend(str(r["id"]) for r in rows if r.get("id"))
            if not rows or str((body.get("list_info") or {}).get("has_more_rows")).lower() != "true":
                break
            start += len(rows)
        out: List[AssetTicket] = []
        for rid in ids[:_REQUEST_READS]:
            resp = self._call("GET", f"/api/v3/requests/{rid}", "read request assets", ok=(200, 404))
            r = (resp.json().get("request") or {}) if resp.status_code == 200 else {}
            out.extend(AssetTicket(
                ticket_id=rid, priority=(r.get("priority") or {}).get("name"), state=(r.get("status") or {}).get("name"),
                category=(r.get("category") or {}).get("name"), title=r.get("subject") or None,
                opened_at=parse_dt(_ms(r.get("created_time"))), ci_id=str(a.get("id") or "") or None, name=a.get("name") or None,
                overdue=r["is_overdue"] if isinstance(r.get("is_overdue"), bool) else None,
                due_at=parse_dt(_ms(r.get("due_by_time"))))
                for a in r.get("assets") or [])
        return out[:limit]


def _ms(v: Any) -> Any:
    """SDP datetimes are {"value": "<epoch ms>", "display_value": ...}."""
    raw = (v or {}).get("value") if isinstance(v, dict) else v
    return int(raw) if str(raw or "").isdigit() else raw


META = ProviderMeta(
    provider="manageengine_sdp",
    label="ManageEngine ServiceDesk Plus",
    category="ticketing",
    description="Two-way ticket sync with ManageEngine ServiceDesk Plus. Push vulnerabilities as requests; resolutions sync back.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="ServiceDesk Plus URL", kind="url", is_credential=False,
                      placeholder="https://servicedesk.example.com:8080"),
        ProviderField(key="api_key", label="Technician API key", kind="password", required=True,
                      help_text="Generated under the technician's profile → Generate API key."),
        ProviderField(key="requester_email", label="Requester email", kind="text", required=False,
                      is_credential=False, help_text="Requester the requests are raised for. Defaults to the API key's technician."),
        ProviderField(key="group", label="Default group", kind="text", required=False,
                      is_credential=False, help_text="Support group name for new requests."),
    ],
    adapter_cls=ManageEngineSdpAdapter,
    docs_url="https://www.manageengine.com/products/service-desk/sdpop-v3-api/",
)
