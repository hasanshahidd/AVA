"""Jira Service Management (Jira Cloud REST v3) adapter — two-way ticketing.

Pushes findings as issues in the configured project (`POST /rest/api/3/issue`,
description in Atlassian Document Format). Pulls status back in batches via the
enhanced JQL search (`POST /rest/api/3/search/jql`, `key in (...)`) and
normalises on the status category (new / indeterminate / done). Closes by
adding a comment and running the workflow transition named in config, falling
back to any transition into the Done category.

Auth: HTTP Basic with the Atlassian account email + API token.
API reference: https://developer.atlassian.com/cloud/jira/platform/rest/v3/intro/
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from ..base import (
    AssetTicket, ConfigurationItem, ConnectionTestResult, ExternalComment, ExternalRecord, TicketingAdapter,
    TicketRequest, TicketStatus,
)
from ..registry import ProviderField, ProviderMeta
from ..url_guard import check_url
from ._saas_http import base_url, check, http, parse_dt, probe, ticket_text

logger = logging.getLogger(__name__)

LABEL = "Jira Service Management"
_BATCH = 50
_FIELDS = ["status", "resolution", "resolutiondate", "updated"]
# Jira's default priority scheme names.
_PRIORITY = {"critical": "Highest", "high": "High", "medium": "Medium", "low": "Low"}
_ASSETS_API = "https://api.atlassian.com/jsm/assets/workspace/{}/v1"
_AQL_PAGE = 100
# Every issue field (custom fields, the JSM SLA fields) except free text and its people-heavy lists, which are not
# kept on assets anyway (owner rule: no personal data); "-field" excludes one (search/jql `fields`).
_ALL_FIELDS = ["*all", "-comment", "-worklog", "-description", "-attachment", "-watches", "-votes"]
# Assets attribute names (the object schema's own, compared lower-case) that identify the machine.
_ID_ATTRS = {"hostname": "host_name", "host name": "host_name", "fqdn": "host_name", "dns name": "host_name",
             "ip address": "ip_address", "serial number": "serial_number", "mac address": "mac_address"}


def _sla_breached(fields: Dict[str, Any]) -> Optional[bool]:
    """True when any JSM SLA field (SlaInformation: id, name, ongoingCycle {breached, breachTime...}) is breached
    in its running cycle; None when the issue carries no SLA field (not measured)."""
    cycles = [v["ongoingCycle"] for v in fields.values() if isinstance(v, dict) and isinstance(v.get("ongoingCycle"), dict)]
    return any(bool(c.get("breached")) for c in cycles) if cycles else None


def _object_ci(obj: Dict[str, Any]) -> ConfigurationItem:
    """An Assets object -> a CI: label = name, identity from the attributes named in _ID_ATTRS. The kept
    record is the object with its attributes as {attribute name: value(s)} (avatar and links left out)."""
    attrs: Dict[str, Any] = {}
    for a in obj.get("attributes") or []:
        name = ((a.get("objectTypeAttribute") or {}).get("name") or str(a.get("objectTypeAttributeId") or "")).strip()
        vals = [v.get("displayValue") if v.get("displayValue") not in (None, "") else v.get("value")
                for v in a.get("objectAttributeValues") or []]
        vals = [v for v in vals if v not in (None, "")]
        if name and vals:
            attrs[name] = vals[0] if len(vals) == 1 else vals
    ident: Dict[str, Optional[str]] = {}
    for name, v in attrs.items():
        col = _ID_ATTRS.get(name.lower())
        if col and col not in ident and not isinstance(v, list):
            ident[col] = str(v).strip() or None
    raw = {k: v for k, v in obj.items() if k not in ("attributes", "avatar", "_links")}
    return ConfigurationItem(source_id=str(obj.get("id") or ""), name=obj.get("label") or obj.get("name") or "",
                             ci_type=(obj.get("objectType") or {}).get("name"), raw={**raw, "attributes": attrs},
                             **ident)


def _adf(text: str) -> Dict[str, Any]:
    """Plain text → minimal ADF document (one paragraph per non-empty line)."""
    paras = [{"type": "paragraph", "content": [{"type": "text", "text": line}]}
             for line in (text or "").splitlines() if line.strip()]
    return {"type": "doc", "version": 1, "content": paras or [{"type": "paragraph", "content": []}]}


def _adf_text(node: Any) -> str:
    """ADF document (or a plain string) -> text, one line per block."""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return node.get("text") or ""
    inner = "".join(_adf_text(c) for c in node.get("content") or [])
    return inner + "\n" if node.get("type") in ("paragraph", "heading", "listItem") else inner


def _truthy(v: Any) -> bool:
    return v is True or str(v or "").strip().lower() in ("1", "true", "yes", "on")


class JiraServiceManagementAdapter(TicketingAdapter):
    provider = "jira_service_management"
    # Jira has no assignment group; the resolution field is a category, so notes go out as a comment.
    readable = writable = frozenset({"status", "priority", "assignee"})
    supports_attachments = True
    webhook_mode = "hub_sha256"
    status_defaults = {"new": "To Do", "in_progress": "In Progress", "on_hold": "Pending", "resolved": "Done"}
    priority_defaults = dict(_PRIORITY)

    def _call(self, method: str, path: str, action: str, ok=(200, 201, 204), headers=None, **kw):
        email, token = self.credentials.get("email"), self.credentials.get("api_token")
        if not (email and token):
            raise RuntimeError(f"{LABEL}: credentials missing email/API token")
        resp = http(method, f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, auth=(email, token),
                    headers=headers or {"Accept": "application/json", "Content-Type": "application/json"}, **kw)
        return check(resp, LABEL, action, ok=ok)

    def test_connection(self) -> ConnectionTestResult:
        def run():
            me = self._call("GET", "/rest/api/3/myself", "test").json()
            return {"account": me.get("displayName") or me.get("emailAddress")}
        return probe(LABEL, run, "Authenticated to Jira Service Management.")

    def create_ticket(self, request: TicketRequest) -> str:
        project = (self.config.get("project_key") or "").strip()
        if not project:
            raise RuntimeError(f"{LABEL}: project key is not configured")
        fields: Dict[str, Any] = {
            "project": {"key": project},
            "issuetype": {"name": (self.config.get("issue_type") or "Task").strip()},
            "summary": (request.summary or "")[:255],
            "description": _adf(ticket_text(request)),
        }
        if _truthy(self.config.get("set_priority")):
            fields["priority"] = {"name": _PRIORITY.get((request.severity or "").lower(), "Medium")}
        key = self._call("POST", "/rest/api/3/issue", "create_ticket", json={"fields": fields}).json().get("key")
        if not key:
            raise RuntimeError(f"{LABEL}: create returned no issue key")
        return key

    def update_ticket(self, external_id: str, fields: Dict[str, Any]) -> bool:
        self._call("PUT", f"/rest/api/3/issue/{external_id}", "update_ticket", json={"fields": fields})
        return True

    def close_ticket(self, external_id: str, resolution_note: str) -> bool:
        if resolution_note:
            self._call("POST", f"/rest/api/3/issue/{external_id}/comment", "comment",
                       json={"body": _adf(resolution_note)})
        transitions = self._call("GET", f"/rest/api/3/issue/{external_id}/transitions",
                                 "transitions").json().get("transitions") or []
        wanted = (self.config.get("close_transition") or "Resolve").strip().lower()
        match = next((t for t in transitions if (t.get("name") or "").lower() == wanted), None) or next(
            (t for t in transitions
             if ((t.get("to") or {}).get("statusCategory") or {}).get("key") == "done"), None)
        if not match:
            raise RuntimeError(f"{LABEL}: no '{wanted}' or Done transition available on {external_id}")
        self._call("POST", f"/rest/api/3/issue/{external_id}/transitions", "transition",
                   json={"transition": {"id": match["id"]}})
        return True

    def fetch_statuses(self, external_ids: List[str]) -> List[TicketStatus]:
        out: List[TicketStatus] = []
        for i in range(0, len(external_ids), _BATCH):
            chunk = external_ids[i:i + _BATCH]
            try:
                issues = self._search(f"key in ({','.join(chunk)})")
            except RuntimeError as exc:
                if "(400)" not in str(exc):
                    raise
                # JQL rejects the whole batch if one key was deleted/moved → go one by one.
                issues = [x for x in (self._one(k) for k in chunk) if x]
            out.extend(self._status(x) for x in issues)
        return out

    def _search(self, jql: str, fields: List[str] = _FIELDS, action: str = "fetch_statuses",
                limit: int = 10 ** 9, names: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
        """Enhanced JQL search; pages may hold fewer than maxResults, so follow nextPageToken. `names`, when
        given, is filled with each field's display name (expand=names)."""
        issues: List[Dict[str, Any]] = []
        body: Dict[str, Any] = {"jql": jql, "fields": fields, "maxResults": _BATCH}
        if names is not None:
            body["expand"] = "names"
        while True:
            page = self._call("POST", "/rest/api/3/search/jql", action, json=body).json()
            issues.extend(page.get("issues") or [])
            if names is not None:
                names.update(page.get("names") or {})
            token = page.get("nextPageToken")
            if not token or page.get("isLast") or len(issues) >= limit:
                return issues[:limit]
            body = {**body, "nextPageToken": token}

    # ── Assets (JSM's asset module): objects as CIs, and the open issues naming them ──

    def _assets_call(self, method: str, path: str, action: str, **kw):
        """Assets REST API on api.atlassian.com, for this site's Assets workspace (same Basic auth)."""
        if not getattr(self, "_assets_base", None):
            ws = self._call("GET", "/rest/servicedeskapi/assets/workspace", "find Assets workspace").json().get("values") or []
            if not ws or not ws[0].get("workspaceId"):
                raise RuntimeError(f"{LABEL}: this site has no Assets workspace")
            self._assets_base = check_url(_ASSETS_API.format(quote(str(ws[0]["workspaceId"]), safe="")), LABEL)
        resp = http(method, f"{self._assets_base}{path}", label=LABEL, verify=self.verify_ssl,
                    auth=(self.credentials.get("email"), self.credentials.get("api_token")),
                    headers={"Accept": "application/json", "Content-Type": "application/json"}, **kw)
        return check(resp, LABEL, action, ok=(200, 404) if method == "GET" else (200,))

    def fetch_assets(self, *, limit: int = 5000) -> List[ConfigurationItem]:
        """Objects matching the AQL in config `assets_aql` (e.g. objectType = "Servers"), POST /object/aql."""
        aql = (self.config.get("assets_aql") or "").strip()
        out: List[ConfigurationItem] = []
        while aql and len(out) < limit:
            page = self._assets_call("POST", "/object/aql", "list Assets objects", json={"qlQuery": aql}, params={
                "startAt": len(out), "maxResults": _AQL_PAGE, "includeAttributes": "true"}).json()
            rows = page.get("values") or []
            out.extend(_object_ci(o) for o in rows)
            if not rows or page.get("isLast") or len(rows) < _AQL_PAGE:
                break
        return out[:limit]

    def fetch_asset_tickets(self, *, limit: int = 5000) -> Optional[List[AssetTicket]]:
        """Unresolved issues whose Assets objects field (config `assets_field`, customfield_NNNNN) is set, every
        field read (custom fields named by their display name, the JSM SLA fields' ongoingCycle.breached = past
        its SLA). The field holds object ids only, so each object is read once (GET /object/{id})."""
        field = (self.config.get("assets_field") or "").strip()
        if not re.fullmatch(r"customfield_\d+", field):
            return None
        names: Dict[str, str] = {}
        issues = self._search(f"cf[{field.split('_', 1)[1]}] is not EMPTY AND statusCategory != Done",
                              fields=_ALL_FIELDS, action="list open issues with assets", limit=limit, names=names)
        objects: Dict[str, Optional[ConfigurationItem]] = {}
        out: List[AssetTicket] = []
        for issue in issues:
            f = issue.get("fields") or {}
            for ref in f.get(field) or []:
                oid = str((ref or {}).get("objectId") or "")
                if oid and oid not in objects:
                    resp = self._assets_call("GET", f"/object/{quote(oid, safe='')}", "read Assets object")
                    objects[oid] = _object_ci(resp.json()) if resp.status_code == 200 else None
                ci = objects.get(oid)
                if ci:
                    out.append(AssetTicket(
                        ticket_id=issue.get("key") or "", priority=(f.get("priority") or {}).get("name"),
                        state=(f.get("status") or {}).get("name"), category=(f.get("issuetype") or {}).get("name"),
                        title=f.get("summary") or None, opened_at=parse_dt(f.get("created")), ci_id=oid, name=ci.name or None,
                        host_name=ci.host_name, ip_address=ci.ip_address, serial_number=ci.serial_number,
                        mac_address=ci.mac_address, overdue=_sla_breached(f),
                        raw={"key": issue.get("key"), "id": issue.get("id"),
                             **{(f"{names[k]} ({k})" if k.startswith("customfield_") and names.get(k) else k): v
                                for k, v in f.items()}}))
        return out[:limit]

    # ── two-way sync ──

    def get_record(self, external_id: str):
        resp = self._call("GET", f"/rest/api/3/issue/{external_id}", "read", ok=(200, 404),
                          params={"fields": "status,priority,assignee,updated,comment"})
        if resp.status_code == 404:
            return None
        issue = resp.json()
        f = issue.get("fields") or {}
        st = self._status(issue)
        return ExternalRecord(
            external_id=external_id, status=st.status or None, normalised_status=st.normalised_status,
            priority=(f.get("priority") or {}).get("name"), assignee=(f.get("assignee") or {}).get("emailAddress"),
            updated_at=st.last_updated_at,
            comments=[ExternalComment(id=str(c.get("id")), body=_adf_text(c.get("body")).strip(),
                                      public=c.get("jsdPublic", True) is not False,
                                      author=(c.get("author") or {}).get("displayName"), created_at=parse_dt(c.get("created")))
                      for c in (f.get("comment") or {}).get("comments") or []],
        )

    def push_changes(self, external_id: str, changes: Dict[str, Any]) -> None:
        if "priority" in changes:
            self.update_ticket(external_id, {"priority": {"name": changes["priority"]}})
        if "assignee" in changes:
            users = self._call("GET", "/rest/api/3/user/search", "find user", params={"query": changes["assignee"]}).json()
            match = next((u for u in users or [] if (u.get("emailAddress") or "").lower() == changes["assignee"].lower()), None)
            match = match or (users[0] if len(users or []) == 1 else None)
            if not match:
                raise RuntimeError(f"{LABEL}: no Jira user with that email")
            self._call("PUT", f"/rest/api/3/issue/{external_id}/assignee", "assign", json={"accountId": match["accountId"]})
        if "status" in changes:
            wanted = str(changes["status"]).strip().lower()
            transitions = self._call("GET", f"/rest/api/3/issue/{external_id}/transitions",
                                     "transitions").json().get("transitions") or []
            t = next((t for t in transitions if ((t.get("to") or {}).get("name") or "").lower() == wanted
                      or (t.get("name") or "").lower() == wanted), None)
            if not t:
                raise RuntimeError(f"{LABEL}: no transition to '{changes['status']}' from the issue's current status")
            self._call("POST", f"/rest/api/3/issue/{external_id}/transitions", "transition",
                       json={"transition": {"id": t["id"]}})

    def add_comment(self, external_id: str, text: str, public: bool) -> None:
        # JSM reads the sd.public.comment property; plain Jira projects ignore it.
        self._call("POST", f"/rest/api/3/issue/{external_id}/comment", "comment", json={
            "body": _adf(text), "properties": [{"key": "sd.public.comment", "value": {"internal": not public}}]})

    def add_attachment(self, external_id: str, filename: str, content: bytes, content_type: str) -> None:
        self._call("POST", f"/rest/api/3/issue/{external_id}/attachments", "attach",
                   headers={"Accept": "application/json", "X-Atlassian-Token": "no-check"},
                   files={"file": (filename, content, content_type or "application/octet-stream")})

    def record_url(self, external_id: str):
        return f"{(self.console_url or '').rstrip('/')}/browse/{external_id}"

    def _one(self, key: str):
        resp = self._call("GET", f"/rest/api/3/issue/{key}", "fetch_status", ok=(200, 404),
                          params={"fields": ",".join(_FIELDS)})
        return None if resp.status_code == 404 else resp.json()

    @staticmethod
    def _status(issue: Dict[str, Any]) -> TicketStatus:
        f = issue.get("fields") or {}
        st = f.get("status") or {}
        name = (st.get("name") or "").strip()
        cat = (st.get("statusCategory") or {}).get("key")
        low = name.lower()
        if any(w in low for w in ("cancel", "declin", "won't", "reject")):
            norm = "cancelled"
        elif cat == "done":
            norm = "closed" if low == "closed" else "resolved"
        elif cat == "indeterminate":
            norm = "on_hold" if any(w in low for w in ("pending", "waiting", "hold")) else "in_progress"
        else:
            norm = "new"
        return TicketStatus(
            external_id=issue.get("key") or "", status=name, normalised_status=norm,
            last_updated_at=parse_dt(f.get("updated")), resolved_at=parse_dt(f.get("resolutiondate")),
            resolution_note=(f.get("resolution") or {}).get("name"), extra={"status_category": cat},
        )


def _cfg(key, label, **kw) -> ProviderField:
    kw.setdefault("required", False)
    return ProviderField(key=key, label=label, is_credential=False, **kw)


META = ProviderMeta(
    provider="jira_service_management",
    label="Jira Service Management",
    category="ticketing",
    description="Two-way ticket sync with Jira Service Management / Jira Cloud. Push vulnerabilities as issues; resolutions sync back.",
    auth_method="basic",
    fields=[
        _cfg("console_url", "Site URL", kind="url", required=True, placeholder="https://your-site.atlassian.net"),
        ProviderField(key="email", label="Atlassian account email", kind="text", required=True),
        ProviderField(key="api_token", label="API token", kind="password", required=True),
        _cfg("project_key", "Project key", required=True, placeholder="SEC",
             help_text="Key of the Jira / JSM project that receives vulnerability tickets."),
        _cfg("issue_type", "Issue type", placeholder="Task",
             help_text="Issue type name for new tickets, e.g. Task, Incident, Service Request. Default: Task."),
        _cfg("close_transition", "Close transition name", placeholder="Resolve",
             help_text="Workflow transition run when CAIVA closes a ticket. Falls back to any transition into Done."),
        _cfg("set_priority", "Set priority from severity", kind="toggle",
             help_text="Sends Highest/High/Medium/Low. Leave off if Priority is not on the project's create screen."),
        _cfg("assets_field", "Assets objects field", placeholder="customfield_10050",
             help_text="Id of the issue field that links Assets objects. Set it to show each asset's open issues on the asset."),
        _cfg("assets_aql", "Assets to import (AQL)", placeholder='objectType = "Servers"',
             help_text="Assets objects matching this AQL are added to the inventory (matched by name, hostname, IP, serial, MAC)."),
    ],
    adapter_cls=JiraServiceManagementAdapter,
    docs_url="https://developer.atlassian.com/cloud/jira/platform/rest/v3/intro/",
)
