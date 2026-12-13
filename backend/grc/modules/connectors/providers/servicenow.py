"""ServiceNow adapter — two-way vulnerability ticketing.

Pushes:
  * Vulnerabilities  → incident (table: `incident`)

Pulls back:
  * `state`, `assigned_to`, `assignment_group`, `closed_at`,
    `close_notes` for known external_ids → normalises into our
    status taxonomy.

ServiceNow auth is Basic (user + password) or OAuth2. This adapter
supports both — `auth_method='basic'` uses HTTP Basic; `auth_method='oauth2'`
expects an access_token in `oauth_tokens['access_token']` and refreshes
via the standard ServiceNow OAuth refresh flow when 401s come back.

API reference: https://developer.servicenow.com/dev.do#!/reference/api/rome/rest/c_TableAPI
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .. import guarded_http as requests

from ..url_guard import check_url

from ..base import (
    AssetTicket,
    ConnectionTestResult,
    ExternalComment,
    ExternalRecord,
    TicketingAdapter,
    TicketRequest,
    TicketStatus,
)
from ..registry import ProviderField, ProviderMeta

logger = logging.getLogger(__name__)


# ── Severity / status mapping ──────────────────────────────────────
# ServiceNow `impact`/`urgency`/`priority` are 1-5 (1 = highest).
_OUR_SEV_TO_SN_PRIORITY = {
    "critical": 1,
    "high": 2,
    "medium": 3,
    "low": 4,
}

# `state` values vary by instance customisation; the defaults here
# follow the out-of-the-box Incident table.
_SN_STATE_NORMALISED = {
    "1": "new",        # New
    "2": "in_progress",  # In Progress
    "3": "on_hold",      # On Hold
    "6": "resolved",     # Resolved
    "7": "closed",       # Closed
    "8": "cancelled",    # Canceled
}
_STATUS_BATCH = 100


_SYNC_FIELDS = "sys_id,number,state,priority,assigned_to.email,assignment_group.name,close_notes,sys_updated_on"
# Open tickets per CI: the CI's identity is only readable by dot-walking, which needs sysparm_fields.
_CI_FIELDS = ("name", "serial_number", "ip_address", "mac_address", "fqdn")
_ASSET_TICKET_FIELDS = ",".join(["number", "priority", "state", "category", "short_description", "opened_at", "cmdb_ci"]
                                + [f"cmdb_ci.{f}" for f in _CI_FIELDS])
_PAGE = 500
_TWO_WAY = frozenset({"status", "priority", "assignee", "group", "resolution"})


class ServiceNowAdapter(TicketingAdapter):
    provider = "servicenow"
    readable = writable = _TWO_WAY
    supports_attachments = True
    status_defaults = {"new": "1", "in_progress": "2", "on_hold": "3", "resolved": "6"}
    priority_defaults = {k: str(v) for k, v in _OUR_SEV_TO_SN_PRIORITY.items()}

    # ─── Helpers ────────────────────────────────────────────────────

    def _auth(self):
        """Return the right requests.auth tuple or Authorization header."""
        if self.oauth_tokens.get("access_token"):
            return None, {"Authorization": f"Bearer {self.oauth_tokens['access_token']}"}
        user = self.credentials.get("username")
        pwd = self.credentials.get("password")
        if not user or not pwd:
            raise RuntimeError("ServiceNow credentials missing username/password")
        return (user, pwd), {}

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        auth, hdrs = self._auth()
        url = check_url(f"{self.console_url}{path}", "ServiceNow")  # SSRF guard (on-prem: allow-list the host)
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        headers.update(hdrs)
        if "headers" in kwargs:
            headers.update(kwargs.pop("headers"))
        resp = requests.request(
            method, url, auth=auth, headers=headers,
            verify=self.verify_ssl, timeout=30, allow_redirects=False, **kwargs,
        )
        return resp

    def _vuln_table(self) -> str:
        return self.config.get("vuln_table", "incident")

    def _assignment_group(self, override: Optional[str]) -> Optional[str]:
        return override or self.config.get("assignment_group")

    # ─── BaseConnectorAdapter ───────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = self._request("GET", "/api/now/table/sys_user?sysparm_limit=1")
            if resp.status_code == 200:
                body = resp.json()
                version = resp.headers.get("X-ServiceNow-Build-Tag") or "unknown"
                return ConnectionTestResult(
                    success=True,
                    message="Authenticated to ServiceNow successfully.",
                    server_version=version,
                    details={"user_visible": bool(body.get("result"))},
                )
            if resp.status_code in (401, 403):
                return ConnectionTestResult(
                    success=False,
                    message=f"ServiceNow authentication rejected ({resp.status_code}) — check the credentials and roles",
                )
            return ConnectionTestResult(success=False, message=f"ServiceNow returned {resp.status_code}")
        except Exception as exc:
            logger.exception("ServiceNow test_connection failed")
            return ConnectionTestResult(success=False, message=str(exc))

    # ─── TicketingAdapter ───────────────────────────────────────────

    def create_ticket(self, request: TicketRequest) -> str:
        table = self._vuln_table()
        payload: Dict[str, Any] = {
            "short_description": request.summary[:160],
            "description": request.description,
            "priority": str(_OUR_SEV_TO_SN_PRIORITY.get(request.severity.lower(), 3)),
            "u_grc_external_id": request.external_id,    # custom field on the target table
            "u_grc_record_kind": request.kind,
        }
        ag = self._assignment_group(request.assignment_group)
        if ag:
            payload["assignment_group"] = ag
        payload.update(request.extra_fields or {})

        resp = self._request("POST", f"/api/now/table/{table}", json=payload)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"ServiceNow create_ticket failed ({resp.status_code})")
        sysid_record = resp.json().get("result", {})
        number = sysid_record.get("number") or sysid_record.get("sys_id")
        if not number:
            raise RuntimeError("ServiceNow returned no ticket number")
        return number

    def update_ticket(self, external_id: str, fields: Dict[str, Any]) -> bool:
        table = self._vuln_table()
        row = self._row(external_id)  # the Table API updates by sys_id; we hold the number
        if not row:
            return False
        resp = self._request(
            "PATCH",
            f"/api/now/table/{table}/{row['sys_id']}",
            json=fields,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"ServiceNow update_ticket failed ({resp.status_code})")
        return True

    def close_ticket(self, external_id: str, resolution_note: str) -> bool:
        return self.update_ticket(external_id, {
            "state": "6",  # Resolved
            "close_code": "Solved (Permanently)",
            "close_notes": resolution_note,
        })

    def fetch_statuses(self, external_ids: List[str]) -> List[TicketStatus]:
        if not external_ids:
            return []
        results: List[TicketStatus] = []
        table = self._vuln_table()
        rows: List[Dict[str, Any]] = []
        # Batch-query by `number` (100 per call keeps the URL bounded).
        for i in range(0, len(external_ids), _STATUS_BATCH):
            chunk = external_ids[i:i + _STATUS_BATCH]
            resp = self._request(
                "GET",
                f"/api/now/table/{table}",
                params={
                    "sysparm_query": f"numberIN{','.join(chunk)}",
                    "sysparm_fields": "number,state,closed_at,close_notes,sys_updated_on",
                    "sysparm_limit": str(len(chunk)),
                },
            )
            if resp.status_code != 200:
                raise RuntimeError(f"ServiceNow fetch_statuses failed ({resp.status_code})")
            rows.extend(resp.json().get("result", []))
        for row in rows:
            ext = row.get("number") or ""
            state = str(row.get("state") or "1")
            normalised = _SN_STATE_NORMALISED.get(state, "new")
            results.append(TicketStatus(
                external_id=ext,
                status=state,
                normalised_status=normalised,
                last_updated_at=_parse_sn_dt(row.get("sys_updated_on")),
                resolved_at=_parse_sn_dt(row.get("closed_at")),
                resolution_note=row.get("close_notes"),
                extra={"sn_state_raw": state},
            ))
        return results

    # ─── Two-way sync ───────────────────────────────────────────────

    def _row(self, number: str) -> Optional[Dict[str, Any]]:
        resp = self._request("GET", f"/api/now/table/{self._vuln_table()}", params={
            "sysparm_query": f"number={number}", "sysparm_fields": _SYNC_FIELDS, "sysparm_limit": "1"})
        if resp.status_code != 200:
            raise RuntimeError(f"ServiceNow read failed ({resp.status_code})")
        rows = resp.json().get("result") or []
        return rows[0] if rows else None

    def _sys_id(self, table: str, query: str, what: str) -> str:
        resp = self._request("GET", f"/api/now/table/{table}", params={
            "sysparm_query": query, "sysparm_fields": "sys_id", "sysparm_limit": "1"})
        rows = (resp.json().get("result") or []) if resp.status_code == 200 else []
        if not rows:
            raise RuntimeError(f"ServiceNow has no {what} matching that value")
        return rows[0]["sys_id"]

    def get_record(self, external_id: str) -> Optional[ExternalRecord]:
        row = self._row(external_id)
        if not row:
            return None
        resp = self._request("GET", "/api/now/table/sys_journal_field", params={
            "sysparm_query": f"element_id={row['sys_id']}^elementINcomments,work_notes^ORDERBYsys_created_on",
            "sysparm_fields": "sys_id,element,value,sys_created_by,sys_created_on", "sysparm_limit": "500"})
        if resp.status_code != 200:
            raise RuntimeError(f"ServiceNow journal read failed ({resp.status_code})")
        state = str(row.get("state") or "")
        return ExternalRecord(
            external_id=external_id, status=state, normalised_status=_SN_STATE_NORMALISED.get(state),
            priority=str(row.get("priority") or "") or None, assignee=row.get("assigned_to.email") or None,
            group=row.get("assignment_group.name") or None, resolution=row.get("close_notes") or None,
            updated_at=_parse_sn_dt(row.get("sys_updated_on")),
            comments=[ExternalComment(id=j["sys_id"], body=j.get("value") or "", public=j.get("element") == "comments",
                                      author=j.get("sys_created_by"), created_at=_parse_sn_dt(j.get("sys_created_on")))
                      for j in resp.json().get("result") or []],
        )

    def _patch(self, external_id: str, body: Dict[str, Any]) -> None:
        row = self._row(external_id)
        if not row:
            raise RuntimeError(f"ServiceNow record {external_id} no longer exists")
        resp = self._request("PATCH", f"/api/now/table/{self._vuln_table()}/{row['sys_id']}", json=body)
        if resp.status_code != 200:
            raise RuntimeError(f"ServiceNow update failed ({resp.status_code})")

    def push_changes(self, external_id: str, changes: Dict[str, Any]) -> None:
        body: Dict[str, Any] = {}
        if "status" in changes:
            body["state"] = changes["status"]
            if changes["status"] in ("6", "7"):  # Resolved / Closed need a close code + notes
                body["close_code"] = self.config.get("close_code") or "Solved (Permanently)"
                body["close_notes"] = changes.get("resolution") or "Resolved in the CAIVA Help Desk."
        if "resolution" in changes:
            body["close_notes"] = changes["resolution"]
        if "priority" in changes:
            body["priority"] = changes["priority"]
        if "assignee" in changes:
            body["assigned_to"] = self._sys_id("sys_user", f"email={changes['assignee']}", "user")
        if "group" in changes:
            body["assignment_group"] = self._sys_id("sys_user_group", f"name={changes['group']}", "group")
        if body:
            self._patch(external_id, body)

    def add_comment(self, external_id: str, text: str, public: bool) -> None:
        self._patch(external_id, {"comments" if public else "work_notes": text})

    def add_attachment(self, external_id: str, filename: str, content: bytes, content_type: str) -> None:
        row = self._row(external_id)
        if not row:
            raise RuntimeError(f"ServiceNow record {external_id} no longer exists")
        resp = self._request("POST", "/api/now/attachment/file", data=content,
                             headers={"Content-Type": content_type or "application/octet-stream"},
                             params={"table_name": self._vuln_table(), "table_sys_id": row["sys_id"],
                                     "file_name": filename})
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"ServiceNow attachment upload failed ({resp.status_code})")

    def record_url(self, external_id: str) -> Optional[str]:
        target = f"{self._vuln_table()}.do?sysparm_query=number={external_id}"
        return f"{self.console_url}/nav_to.do?uri={quote(target, safe='')}"

    # ─── Open tickets per configuration item ────────────────────────

    asset_ticket_kinds = frozenset({"incident", "change"})

    def fetch_asset_tickets(self, *, limit: int = 5000) -> List[AssetTicket]:
        """Active incidents and change requests with a configuration item (task.cmdb_ci), the CI's
        name / serial / IP / MAC / FQDN dot-walked in the same Table API read."""
        out: List[AssetTicket] = []
        for table, kind in (("incident", "incident"), ("change_request", "change")):
            offset = 0
            while len(out) < limit:
                resp = self._request("GET", f"/api/now/table/{table}", params={
                    "sysparm_query": "active=true^cmdb_ciISNOTEMPTY", "sysparm_fields": _ASSET_TICKET_FIELDS,
                    "sysparm_exclude_reference_link": "true", "sysparm_limit": str(_PAGE), "sysparm_offset": str(offset)})
                if resp.status_code != 200:
                    raise RuntimeError(f"ServiceNow {table} read failed ({resp.status_code})")
                rows = resp.json().get("result") or []
                out.extend(AssetTicket(
                    ticket_id=r.get("number") or "", kind=kind, priority=str(r.get("priority") or "") or None,
                    state=str(r.get("state") or "") or None, category=r.get("category") or None,
                    title=r.get("short_description") or None, opened_at=_parse_sn_dt(r.get("opened_at")),
                    ci_id=r.get("cmdb_ci") or None, name=r.get("cmdb_ci.name") or None,
                    host_name=r.get("cmdb_ci.fqdn") or None, ip_address=r.get("cmdb_ci.ip_address") or None,
                    serial_number=r.get("cmdb_ci.serial_number") or None, mac_address=r.get("cmdb_ci.mac_address") or None)
                    for r in rows)
                if len(rows) < _PAGE:
                    break
                offset += len(rows)
        try:
            breached = self._breached_tasks()
        except Exception:  # noqa: BLE001 - the open tickets above still land; the SLA is left unmeasured
            logger.warning("ServiceNow task_sla read failed", exc_info=True)
            breached = None
        if breached is not None:
            for t in out:
                t.overdue = t.ticket_id in breached
        return out[:limit]

    def _breached_tasks(self) -> Optional[set]:
        """Numbers of active tasks with a breached SLA (task_sla.has_breached: the Task SLA engine's flag;
        task.made_sla is legacy and no longer kept up). None when task_sla cannot be read (ACL)."""
        found: set = set()
        offset = 0
        while True:
            resp = self._request("GET", "/api/now/table/task_sla", params={
                "sysparm_query": "active=true^has_breached=true^task.active=true", "sysparm_fields": "task.number",
                "sysparm_exclude_reference_link": "true", "sysparm_limit": str(_PAGE), "sysparm_offset": str(offset)})
            if resp.status_code != 200:
                logger.info("ServiceNow task_sla not readable (%s): SLA breach not measured", resp.status_code)
                return None
            rows = resp.json().get("result") or []
            found.update(r["task.number"] for r in rows if r.get("task.number"))
            if len(rows) < _PAGE:
                return found
            offset += len(rows)


def _parse_sn_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


META = ProviderMeta(
    provider="servicenow",
    label="ServiceNow",
    category="ticketing",
    description="Two-way ticket sync. Push vulnerabilities as ServiceNow tickets; resolutions sync back.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Instance URL", kind="url",
                      placeholder="https://your-instance.service-now.com",
                      help_text="Your ServiceNow instance base URL.",
                      is_credential=False),
        ProviderField(key="username", label="Service account username",
                      kind="text", required=True),
        ProviderField(key="password", label="Service account password",
                      kind="password", required=True),
        ProviderField(key="vuln_table", label="Vulnerability ticket table",
                      kind="text", required=False, placeholder="incident",
                      help_text="ServiceNow table for vulnerability tickets. Default: incident.",
                      is_credential=False),
        ProviderField(key="assignment_group", label="Default assignment group",
                      kind="text", required=False,
                      help_text="Tickets without a per-request group fall back to this.",
                      is_credential=False),
    ],
    adapter_cls=ServiceNowAdapter,
    docs_url="https://developer.servicenow.com/dev.do#!/reference/api/rome/rest/c_TableAPI",
)
