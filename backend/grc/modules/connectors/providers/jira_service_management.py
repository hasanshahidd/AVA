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
from typing import Any, Dict, List

from ..base import ConnectionTestResult, TicketingAdapter, TicketRequest, TicketStatus
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, parse_dt, probe, ticket_text

logger = logging.getLogger(__name__)

LABEL = "Jira Service Management"
_BATCH = 50
_FIELDS = ["status", "resolution", "resolutiondate", "updated"]
# Jira's default priority scheme names.
_PRIORITY = {"critical": "Highest", "high": "High", "medium": "Medium", "low": "Low"}


def _adf(text: str) -> Dict[str, Any]:
    """Plain text → minimal ADF document (one paragraph per non-empty line)."""
    paras = [{"type": "paragraph", "content": [{"type": "text", "text": line}]}
             for line in (text or "").splitlines() if line.strip()]
    return {"type": "doc", "version": 1, "content": paras or [{"type": "paragraph", "content": []}]}


def _truthy(v: Any) -> bool:
    return v is True or str(v or "").strip().lower() in ("1", "true", "yes", "on")


class JiraServiceManagementAdapter(TicketingAdapter):
    provider = "jira_service_management"

    def _call(self, method: str, path: str, action: str, ok=(200, 201, 204), **kw):
        email, token = self.credentials.get("email"), self.credentials.get("api_token")
        if not (email and token):
            raise RuntimeError(f"{LABEL}: credentials missing email/API token")
        resp = http(method, f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, auth=(email, token),
                    headers={"Accept": "application/json", "Content-Type": "application/json"}, **kw)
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

    def _search(self, jql: str) -> List[Dict[str, Any]]:
        """Enhanced JQL search; pages may hold fewer than maxResults, so follow nextPageToken."""
        issues: List[Dict[str, Any]] = []
        body: Dict[str, Any] = {"jql": jql, "fields": _FIELDS, "maxResults": _BATCH}
        while True:
            page = self._call("POST", "/rest/api/3/search/jql", "fetch_statuses", json=body).json()
            issues.extend(page.get("issues") or [])
            token = page.get("nextPageToken")
            if not token or page.get("isLast"):
                return issues
            body = {**body, "nextPageToken": token}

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
    ],
    adapter_cls=JiraServiceManagementAdapter,
    docs_url="https://developer.atlassian.com/cloud/jira/platform/rest/v3/intro/",
)
