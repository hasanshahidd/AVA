"""TOPdesk adapter — two-way ticketing (TOPdesk REST API, /tas/api).

Pushes findings as incidents (`POST /tas/api/incidents`) for the configured caller
(a registered person looked up by email, or an unregistered caller name); pulls
status back in batches with a FIQL query (`GET /tas/api/incidents?query=id=in=(...)`,
paged by pageStart / pageSize: 206 Partial Content means more pages follow, 204 no
match); closes by writing the resolution as an action and setting completed + closed
(`PUT /tas/api/incidents/id/{id}`).

Two-way Help Desk sync: reads the incident (`GET /tas/api/incidents/id/{id}`) and its
actions (`.../actions`); writes processingStatus / priority / operator / operatorGroup by
id (looked up by name or email: `/incidents/statuses`, `/incidents/priorities`,
`/operators?query=email==...`, `/operatorgroups?query=groupName==...`), adds actions
(`action` + `actionInvisibleForCaller`) and uploads files (`.../attachments`, multipart).
TOPdesk has no free-text resolution field, so a resolution goes out as an action.

Auth: HTTP Basic with an operator login name and an application password
(TOPdesk → My settings → Application passwords).
API reference: https://developers.topdesk.com/explorer/?page=incident
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from ..base import (
    AssetTicket, ConnectionTestResult, ExternalComment, ExternalRecord, TicketingAdapter, TicketRequest, TicketStatus,
)
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, parse_dt, probe, ticket_text

logger = logging.getLogger(__name__)

LABEL = "TOPdesk"
_BATCH = 100        # ids per FIQL query, and the page size
_BRIEF_MAX = 80     # briefDescription limit
_NEW_STATUSES = ("logged", "registered", "new", "open")


class TopdeskAdapter(TicketingAdapter):
    provider = "topdesk"
    # status / priority / group are TOPdesk names (resolved to ids on write); assignee is the operator's email
    readable = writable = frozenset({"status", "priority", "assignee", "group"})
    supports_attachments = True
    status_defaults = {"new": "Logged", "in_progress": "In progress", "on_hold": "Waiting for user",
                       "resolved": "Completed"}
    priority_defaults = {"critical": "P1", "high": "P2", "medium": "P3", "low": "P4"}

    def _call(self, method: str, path: str, action: str, ok=(200, 201), headers=None, **kw):
        user, pwd = self.credentials.get("username"), self.credentials.get("app_password")
        if not (user and pwd):
            raise RuntimeError(f"{LABEL}: credentials missing login name/application password")
        resp = http(method, f"{base_url(self.console_url, LABEL)}/tas/api{path}", label=LABEL,
                    verify=self.verify_ssl, auth=(user, pwd),
                    headers=headers or {"Accept": "application/json", "Content-Type": "application/json"}, **kw)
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

    def fetch_asset_tickets(self, *, limit: int = 5000) -> List[AssetTicket]:
        """Open incidents (FIQL completed==false;closed==false) with an `object`: the asset / configuration
        item the incident is about, read by its name. No `fields` parameter: TOPdesk then returns every field
        (optionalFields1/2, sla, targetDate, responseDate, onHold, asset...), kept as raw."""
        out: List[AssetTicket] = []
        start = 0
        while len(out) < limit:
            resp = self._call("GET", "/incidents", "list open incidents", ok=(200, 204, 206), params={
                "query": "completed==false;closed==false", "pageStart": start, "pageSize": _BATCH})
            rows = (resp.json() if resp.status_code != 204 else []) or []
            for inc in rows:
                obj = inc.get("object") or {}
                if obj.get("name"):
                    out.append(AssetTicket(
                        ticket_id=str(inc.get("number") or inc.get("id") or ""), priority=(inc.get("priority") or {}).get("name"),
                        state=(inc.get("processingStatus") or {}).get("name"), category=(inc.get("category") or {}).get("name"),
                        title=inc.get("briefDescription") or None, opened_at=parse_dt(inc.get("callDate")),
                        due_at=parse_dt(inc.get("targetDate")),
                        ci_id=obj.get("id") or None, name=obj["name"], raw=inc))
            if resp.status_code != 206 or not rows:
                break
            start += len(rows)
        return out[:limit]

    # ── two-way sync ──

    def get_record(self, external_id: str) -> Optional[ExternalRecord]:
        resp = self._call("GET", f"/incidents/id/{external_id}", "read", ok=(200, 404))
        if resp.status_code == 404:
            return None
        inc = resp.json() or {}
        op, group = inc.get("operator") or {}, inc.get("operatorGroup") or {}
        email = None
        if op.get("id") and op.get("id") != group.get("id"):  # an incident with only a group has operator == group
            email = (self._call("GET", f"/operators/id/{op['id']}", "read operator").json() or {}).get("email")
        st = _status(inc)
        return ExternalRecord(
            external_id=external_id, status=(inc.get("processingStatus") or {}).get("name") or None,
            normalised_status=st.normalised_status, priority=(inc.get("priority") or {}).get("name") or None,
            assignee=email, group=group.get("name") or None, updated_at=st.last_updated_at,
            comments=[ExternalComment(id=str(a["id"]), body=_plain(a), public=not a.get("invisibleForCaller"),
                                      author=(a.get("operator") or a.get("person") or {}).get("name"),
                                      created_at=parse_dt(a.get("entryDate")))
                      for a in self._actions(external_id) if a.get("id") and _plain(a)],
        )

    def _actions(self, external_id: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        while True:  # 206 Partial Content: more pages follow
            resp = self._call("GET", f"/incidents/id/{external_id}/actions", "read actions", ok=(200, 204, 206),
                              params={"start": len(out), "page_size": _BATCH})
            rows = resp.json() if resp.status_code != 204 else []
            out.extend(rows or [])
            if resp.status_code != 206 or not rows:
                return out

    def _lookup_id(self, path: str, name: str, what: str, key: str = "name", **params) -> str:
        resp = self._call("GET", path, f"find {what}", ok=(200, 204, 206), params=params or None)
        rows = resp.json() if resp.status_code != 204 else []
        hit = next((r for r in rows or [] if (r.get(key) or "").strip().lower() == name.strip().lower()), None)
        if not hit or not hit.get("id"):
            raise RuntimeError(f"{LABEL}: no {what} named '{name}'")
        return hit["id"]

    def push_changes(self, external_id: str, changes: Dict[str, Any]) -> None:
        fields: Dict[str, Any] = {}
        if "status" in changes:
            fields["processingStatus"] = {"id": self._lookup_id("/incidents/statuses", changes["status"], "processing status")}
        if "priority" in changes:
            fields["priority"] = {"id": self._lookup_id("/incidents/priorities", changes["priority"], "priority")}
        if "group" in changes:
            fields["operatorGroup"] = {"id": self._lookup_id(
                "/operatorgroups", changes["group"], "operator group", key="groupName",
                query=f'groupName=="{_fiql(changes["group"])}"')}
        if "assignee" in changes:
            fields["operator"] = {"id": self._lookup_id(
                "/operators", changes["assignee"], "operator", key="email",
                query=f'email=="{_fiql(changes["assignee"])}"')}
        if fields:
            self.update_ticket(external_id, fields)

    def add_comment(self, external_id: str, text: str, public: bool) -> None:
        self.update_ticket(external_id, {"action": text, "actionInvisibleForCaller": not public})

    def add_attachment(self, external_id: str, filename: str, content: bytes, content_type: str) -> None:
        self._call("POST", f"/incidents/id/{external_id}/attachments", "attach", headers={"Accept": "application/json"},
                   files={"file": (filename, content, content_type or "application/octet-stream")})

    def record_url(self, external_id: str) -> Optional[str]:
        return f"{(self.console_url or '').rstrip('/')}/tas/secure/incident?unid={external_id}"


def _plain(action: Dict[str, Any]) -> str:
    """An action's text: plainText, else memoText without its markup."""
    text = action.get("plainText") or re.sub(r"<[^>]+>", " ", action.get("memoText") or "")
    return text.replace("\r\n", "\n").strip()


def _fiql(value: str) -> str:
    """A value inside a double-quoted FIQL string."""
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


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
