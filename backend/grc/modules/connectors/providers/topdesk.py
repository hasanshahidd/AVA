"""TOPdesk adapter — two-way ticketing (TOPdesk REST API, /tas/api).

Pushes findings as incidents (`POST /tas/api/incidents`) for the configured caller
(a registered person looked up by email, or an unregistered caller name); pulls
status back in batches with a FIQL query (`GET /tas/api/incidents?query=id=in=(...)`,
paged by pageStart / pageSize: 206 Partial Content means more pages follow, 204 no
match); closes by writing the resolution as an action and setting completed + closed
(`PUT /tas/api/incidents/id/{id}`).

Auth: HTTP Basic with an operator login name and an application password
(TOPdesk → My settings → Application passwords).
API reference: https://developers.topdesk.com/explorer/?page=incident
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from ..base import ConnectionTestResult, TicketingAdapter, TicketRequest, TicketStatus
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, parse_dt, probe, ticket_text

logger = logging.getLogger(__name__)

LABEL = "TOPdesk"
_BATCH = 100        # ids per FIQL query, and the page size
_BRIEF_MAX = 80     # briefDescription limit
_NEW_STATUSES = ("logged", "registered", "new", "open")


class TopdeskAdapter(TicketingAdapter):
    provider = "topdesk"

    def _call(self, method: str, path: str, action: str, ok=(200, 201), **kw):
        user, pwd = self.credentials.get("username"), self.credentials.get("app_password")
        if not (user and pwd):
            raise RuntimeError(f"{LABEL}: credentials missing login name/application password")
        resp = http(method, f"{base_url(self.console_url, LABEL)}/tas/api{path}", label=LABEL,
                    verify=self.verify_ssl, auth=(user, pwd),
                    headers={"Accept": "application/json", "Content-Type": "application/json"}, **kw)
        return check(resp, LABEL, action, ok=ok)

    def test_connection(self) -> ConnectionTestResult:
        def run():
            self._call("GET", "/incidents", "test", ok=(200, 204, 206), params={"pageSize": 1})
            return {"endpoint": "/tas/api/incidents"}
        return probe(LABEL, run, "Authenticated to TOPdesk.")

    def create_ticket(self, request: TicketRequest) -> str:
        sev = (request.severity or "").lower()
        body: Dict[str, Any] = {
            "briefDescription": (request.summary or "")[:_BRIEF_MAX],
            "request": f"Severity: {sev or 'unknown'}\n\n{ticket_text(request)}",
        }
        email = (self.config.get("caller_email") or "").strip()
        body["callerLookup" if email else "caller"] = (
            {"email": email} if email else {"dynamicName": (self.config.get("caller_name") or "CAIVA").strip()})
        group = (request.assignment_group or self.config.get("operator_group_id") or "").strip()
        if group:
            body["operatorGroup"] = {"id": group}
        for key in ("category", "subcategory"):
            if (self.config.get(key) or "").strip():
                body[key] = {"name": self.config[key].strip()}
        inc = self._call("POST", "/incidents", "create_ticket", json=body).json() or {}
        if not inc.get("id"):
            raise RuntimeError(f"{LABEL}: create returned no incident id")
        return str(inc["id"])

    def update_ticket(self, external_id: str, fields: Dict[str, Any]) -> bool:
        self._call("PUT", f"/incidents/id/{external_id}", "update_ticket", json=fields)
        return True

    def close_ticket(self, external_id: str, resolution_note: str) -> bool:
        fields: Dict[str, Any] = {"completed": True, "closed": True}
        if resolution_note:
            fields.update(action=resolution_note, actionInvisibleForCaller=True)
        return self.update_ticket(external_id, fields)

    def fetch_statuses(self, external_ids: List[str]) -> List[TicketStatus]:
        out: List[TicketStatus] = []
        for i in range(0, len(external_ids), _BATCH):
            query = f"id=in=({','.join(external_ids[i:i + _BATCH])})"
            start = 0
            while True:
                resp = self._call("GET", "/incidents", "fetch_statuses", ok=(200, 204, 206),
                                  params={"query": query, "pageStart": start, "pageSize": _BATCH})
                rows = resp.json() if resp.status_code != 204 else []
                out.extend(_status(x) for x in rows or [])
                if resp.status_code != 206 or not rows:
                    break
                start += len(rows)
        return out


def _status(inc: Dict[str, Any]) -> TicketStatus:
    name = ((inc.get("processingStatus") or {}).get("name") or "").strip()
    if inc.get("closed"):
        norm = "closed"
    elif inc.get("completed"):
        norm = "resolved"
    elif inc.get("onHold"):
        norm = "on_hold"
    else:
        norm = "new" if name.lower() in _NEW_STATUSES else "in_progress"
    return TicketStatus(
        external_id=str(inc.get("id") or ""), status=name or norm, normalised_status=norm,
        last_updated_at=parse_dt(inc.get("modificationDate")),
        resolved_at=parse_dt(inc.get("closedDate") or inc.get("completedDate")),
        extra={"number": inc.get("number")},
    )


def _cfg(key, label, **kw) -> ProviderField:
    kw.setdefault("required", False)
    return ProviderField(key=key, label=label, is_credential=False, **kw)


META = ProviderMeta(
    provider="topdesk",
    label="TOPdesk",
    category="ticketing",
    description="Two-way ticket sync with TOPdesk. Push vulnerabilities as incidents; completed/closed status syncs back.",
    auth_method="basic",
    fields=[
        _cfg("console_url", "TOPdesk URL", kind="url", required=True, placeholder="https://yourcompany.topdesk.net"),
        ProviderField(key="username", label="Operator login name", kind="text", required=True),
        ProviderField(key="app_password", label="Application password", kind="password", required=True,
                      help_text="TOPdesk → My settings → Application passwords. The operator needs incident write rights."),
        _cfg("caller_email", "Caller email",
             help_text="Registered person the incidents are raised for. Leave blank to use an unregistered caller name."),
        _cfg("caller_name", "Unregistered caller name", placeholder="CAIVA",
             help_text="Used when no caller email is set. Default: CAIVA."),
        _cfg("operator_group_id", "Operator group id",
             help_text="TOPdesk operator group (id) new incidents are assigned to."),
        _cfg("category", "Category", help_text="Incident category name, e.g. Security."),
        _cfg("subcategory", "Subcategory", help_text="Incident subcategory name within that category."),
    ],
    adapter_cls=TopdeskAdapter,
    docs_url="https://developers.topdesk.com/explorer/?page=incident",
)
