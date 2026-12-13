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
# The identity fields of the CIs open tickets name, read from cmdb_ci by sys_id: matching keys only (the CI's
# whole record is the ServiceNow CMDB connector's read).
_CI_FIELDS = ("name", "serial_number", "ip_address", "mac_address", "fqdn")
_PAGE = 500
_TICKET_KEYS = ("number", "priority", "state", "category", "short_description", "opened_at")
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

    def _table_rows(self, table: str, query: str, fields: Optional[str] = None,
                    display: str = "all", limit: Optional[int] = None, convert=None) -> List[Any]:
        """Every row of a Table API read (at most `limit`), paged by offset. No sysparm_fields unless asked: the whole
        record (custom u_ fields included); sysparm_display_value=all gives each field as {value, display_value}.
        `convert` turns each row into what the caller keeps as its page arrives (raw pages are not held)."""
        rows: List[Any] = []
        while limit is None or len(rows) < limit:
            size = _PAGE if limit is None else min(_PAGE, limit - len(rows))
            params = {"sysparm_query": query, "sysparm_display_value": display, "sysparm_exclude_reference_link": "true",
                      "sysparm_limit": str(size), "sysparm_offset": str(len(rows))}
            if fields:
                params["sysparm_fields"] = fields
            resp = self._request("GET", f"/api/now/table/{table}", params=params)
            if resp.status_code != 200:
                raise RuntimeError(f"ServiceNow {table} read failed ({resp.status_code})")
            page = resp.json().get("result") or []
            rows.extend(map(convert, page) if convert else page)
            if len(page) < size:
                return rows
        return rows

    def fetch_asset_tickets(self, *, limit: int = 5000) -> List[AssetTicket]:
        """Active incidents and change requests that name a CI, whole records (at most `limit`), each listed once
        per CI it names: its configuration item (task.cmdb_ci) and its affected CIs (task_ci); a ticket naming no CI
        is no asset's ticket. The CIs' name / serial / IP / MAC / FQDN come from one batched cmdb_ci read; the
        task's SLAs (task_sla) ride along in raw["task_sla"]."""
        self.read_notes: Dict[str, str] = {}
        tables = (("incident", "incident"), ("change_request", "change"))
        tasks: List[tuple] = []  # (kind, sys_id, cmdb_ci, {_TICKET_KEYS: stored value}, flattened record)
        for table, kind in tables:
            if len(tasks) < limit:
                tasks += self._table_rows(table, "active=true^cmdb_ciISNOTEMPTY", limit=limit - len(tasks),
                                          convert=_small(kind))
        affected = self._optional("affected CIs (task_ci)", limit, lambda: self._table_rows(
            "task_ci", "task.active=true", fields="task,ci_item", display="false", limit=limit))
        extra: Dict[str, List[str]] = {}
        for link in affected or []:
            if link.get("task") and link.get("ci_item"):
                extra.setdefault(str(link["task"]), []).append(str(link["ci_item"]))
        # tickets whose only CIs are affected CIs (no task.cmdb_ci): read by sys_id, within the limit
        only_affected = sorted(set(extra) - {t[1] for t in tasks})
        for i in range(0, len(only_affected), _STATUS_BATCH):
            for table, kind in tables:
                if len(tasks) < limit:
                    tasks += self._table_rows(table, "active=true^sys_idIN" + ",".join(only_affected[i:i + _STATUS_BATCH]),
                                              limit=limit - len(tasks), convert=_small(kind))
        if len(tasks) >= limit:
            self.read_notes["open tickets"] = f"truncated at {limit} tickets"
        slas = self._optional("task SLAs (task_sla)", limit, lambda: self._table_rows(
            "task_sla", "task.active=true^active=true", limit=limit, convert=lambda s: (_value(s.get("task")), _flat(s))))
        per_task: Dict[str, List[Dict[str, Any]]] = {}
        for task, sla in slas or []:
            per_task.setdefault(task, []).append(sla)
        links = {}
        for _, sid, primary, _, _ in tasks:
            links[sid] = list(dict.fromkeys(([primary] if primary else []) + extra.get(sid, [])))
        cis = self._cis({c for ids in links.values() for c in ids})
        out: List[AssetTicket] = []
        for kind, sid, _, r, raw in tasks:
            if slas is not None:
                raw["task_sla"] = per_task.get(sid, [])
            raw["affected_cis"] = [(cis.get(c) or {}).get("name") or c for c in links[sid]]
            # task_sla.has_breached: the Task SLA engine's flag (task.made_sla is legacy and no longer kept up)
            overdue = None if slas is None else any(str(_value(x.get("has_breached"))).lower() == "true"
                                                    for x in per_task.get(sid, []))
            for ci_id in links[sid]:
                ci = cis.get(ci_id) or {}
                out.append(AssetTicket(
                    ticket_id=r["number"], kind=kind, priority=r["priority"] or None,
                    state=r["state"] or None, category=r["category"] or None,
                    title=r["short_description"] or None, opened_at=_parse_sn_dt(r["opened_at"]),
                    ci_id=ci_id, name=ci.get("name") or None, host_name=ci.get("fqdn") or None,
                    ip_address=ci.get("ip_address") or None, serial_number=ci.get("serial_number") or None,
                    mac_address=ci.get("mac_address") or None, raw=raw, overdue=overdue))
        return out[:limit]

    def _optional(self, what: str, limit: int, read):
        """An extra table the account may lack the role / ACL for: None and a note, never a failed sync."""
        try:
            rows = read()
        except Exception as exc:  # noqa: BLE001
            logger.info("ServiceNow %s not read: %s", what, exc)
            self.read_notes[what] = f"not read: {str(exc)[:200]}"
            return None
        self.read_notes[what] = f"truncated at {limit} rows" if len(rows) >= limit else f"{len(rows)} rows"
        return rows

    def _cis(self, ids: set) -> Dict[str, Dict[str, Any]]:
        """sys_id -> the identity fields of each CI the tickets name (cmdb_ci by sys_id, 100 per read)."""
        out: Dict[str, Dict[str, Any]] = {}
        ordered = sorted(ids)
        for i in range(0, len(ordered), _STATUS_BATCH):
            for row in self._table_rows("cmdb_ci", "sys_idIN" + ",".join(ordered[i:i + _STATUS_BATCH]),
                                        fields="sys_id," + ",".join(_CI_FIELDS), display="false"):
                out[str(row.get("sys_id"))] = row
        return out


def _value(v: Any) -> str:
    """The stored value of a sysparm_display_value=all field ({value, display_value}) or of a plain one."""
    v = v.get("value") if isinstance(v, dict) else v
    return str(v).strip() if v not in (None, "") else ""


def _small(kind: str):
    """A task row as the small tuple fetch_asset_tickets keeps, made as its page arrives."""
    return lambda r: (kind, _value(r.get("sys_id")), _value(r.get("cmdb_ci")),
                      {k: _value(r.get(k)) for k in _TICKET_KEYS}, _flat(r))


def _flat(row: Dict[str, Any]) -> Dict[str, Any]:
    """A display_value=all record as {field: what ServiceNow shows}, the stored value when nothing is shown."""
    out = {}
    for k, v in row.items():
        if isinstance(v, dict) and ("display_value" in v or "value" in v):
            v = v.get("display_value") if v.get("display_value") not in (None, "") else v.get("value")
        if v not in (None, ""):
            out[k] = v
    return out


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
