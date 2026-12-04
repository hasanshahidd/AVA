"""Integration steps: call an outside system from a workflow.

- http.request    any HTTPS API, but only hosts an administrator put on the workspace allowlist,
                  and always through the connector SSRF guard (no internal / metadata addresses,
                  DNS pinned, no redirects, size and time limits).
- notify.slack    a Slack channel, through a configured Slack connection.
- itsm.*          create / comment / close a ticket in ServiceNow, Jira Service Management or any
                  other configured ticketing connection.
- pagerduty.*     trigger / resolve a PagerDuty incident (Events API v2, fixed host).

Secrets: API keys live encrypted in the workspace settings and are referenced as {{secret.name}}.
The engine leaves those references untouched; only these steps fill them in, from the step's raw
params in a single pass (so text arriving in an event can't smuggle in a secret reference), and
every value they return or fail with has the secret values masked.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from .actions import ActionContext, ActionError, P, _require, action, collab_send, connection
from .models import WfSettings

MAX_HOSTS = 50
MAX_SECRETS = 50
MAX_SECRET_LEN = 8192
MAX_BODY = 1_000_000
MAX_RESPONSE = 256 * 1024
TIMEOUT = 15
TOTAL_TIME = 30
MIN_SECRET_LEN = 8          # shorter values could not be masked safely in outputs
MASK = "••••••"
SECRET_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_HOST = re.compile(r"^(\*\.)?(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
PAGERDUTY_URL = "https://events.pagerduty.com/v2/enqueue"


# ── workspace settings ─────────────────────────────────────────────────────

def settings(db: Session, tenant_id: int, create: bool = False) -> Optional[WfSettings]:
    row = db.query(WfSettings).filter(WfSettings.tenant_id == tenant_id).first()
    if row is None and create:
        row = WfSettings(tenant_id=tenant_id, http_allowed_hosts=[])
        db.add(row)
    return row


def secret_values(db: Session, tenant_id: int) -> Dict[str, str]:
    from grc.services.connector_credentials import decrypt_credentials
    row = settings(db, tenant_id)
    data = decrypt_credentials(row.secrets) if row and row.secrets else None
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def store_secrets(row: WfSettings, values: Dict[str, str]) -> None:
    from grc.services.connector_credentials import encrypt_credentials
    row.secrets = encrypt_credentials(values) if values else None


def clean_hosts(hosts: Any) -> List[str]:
    """Validate an allowlist: bare host names or *.domain wildcards, no scheme / port / path."""
    if not isinstance(hosts, list):
        raise ValueError("hosts must be a list")
    out: List[str] = []
    for h in hosts:
        h = str(h or "").strip().lower().rstrip(".")
        if not h:
            continue
        if not _HOST.match(h) or re.fullmatch(r"[\d.]+", h.lstrip("*.")):
            raise ValueError(f"'{h}' is not a host name (write api.example.com or *.example.com; no IP address, https:// or path)")
        if h not in out:
            out.append(h)
    if len(out) > MAX_HOSTS:
        raise ValueError(f"At most {MAX_HOSTS} hosts")
    return out


def host_allowed(host: str, allowed: List[str]) -> bool:
    host = (host or "").lower().rstrip(".")
    for a in allowed:
        if a.startswith("*."):
            if host.endswith(a[1:]) and host != a[2:]:
                return True
        elif host == a:
            return True
    return False


# ── secrets in steps ───────────────────────────────────────────────────────

def _fill(ctx: ActionContext, p: dict) -> tuple[dict, Dict[str, str]]:
    """Params with {{secret.x}} filled in (single pass over the raw params). An unknown secret fails."""
    from .engine import _TPL, resolve
    raw = ctx.raw if ctx.raw is not None else p
    secrets = secret_values(ctx.db, ctx.tenant_id)
    if any(m.group(1) == "secret" for v in _strings(raw) for m in _TPL.finditer(v)):
        raise ActionError("Use one secret at a time: {{secret.name}}")
    missing = sorted({m.group(1)[7:] for v in _strings(raw) for m in _TPL.finditer(v)
                      if m.group(1).startswith("secret.") and m.group(1)[7:] not in secrets})
    if missing:
        raise ActionError(f"Unknown secret: {', '.join(missing)}. Add it under Workflows → Settings → Secrets.")
    return resolve(raw, {**(ctx.scope or {}), "secret": secrets}), secrets


def _strings(v: Any):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def mask(value: Any, secrets: Dict[str, str]) -> Any:
    """Replace every secret value (4+ chars; shorter ones would mask ordinary text) in strings."""
    vals = sorted((s for s in secrets.values() if len(s) >= 4), key=len, reverse=True)
    if not vals:
        return value
    if isinstance(value, str):
        for s in vals:
            value = value.replace(s, MASK)
        return value
    if isinstance(value, dict):
        return {k: mask(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v, secrets) for v in value]
    return value


def _fail(msg: str, secrets: Dict[str, str]) -> ActionError:
    return ActionError(mask(msg, secrets))


# ── HTTP request ───────────────────────────────────────────────────────────

def _headers(v: Any) -> Dict[str, str]:
    if v in (None, "", {}):
        return {}
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            raise ActionError('Headers must be JSON, e.g. {"Authorization": "Bearer {{secret.api_token}}"}')
    if not isinstance(v, dict) or len(v) > 30:
        raise ActionError("Headers must be a JSON object with at most 30 entries")
    out = {}
    for k, val in v.items():
        k, val = str(k).strip(), "" if val is None else str(val)
        if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}", k) or "\r" in val or "\n" in val or len(val) > 8192:
            raise ActionError(f"Header '{k[:40]}' is not valid")
        if k.lower() in ("host", "content-length", "transfer-encoding", "connection"):
            raise ActionError(f"Header '{k}' is set automatically and can't be overridden")
        out[k] = val
    return out


def check_target(url: str, allowed: List[str]) -> str:
    """The host of a URL the HTTP step may call, or ActionError. Both URL parsers must agree on
    the host, so a crafted URL can't pass the allowlist with one host and connect to another."""
    from urllib3.util import parse_url
    url = (url or "").strip()
    if not url or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url) or "\\" in url:
        raise ActionError("URL is empty, too long or contains spaces / control characters")
    u = urlparse(url)
    if u.scheme != "https":
        raise ActionError("Only https:// URLs can be called")
    try:
        port = u.port
    except ValueError:
        raise ActionError("URL port is not valid")
    if port not in (None, 443):
        raise ActionError("Only the standard HTTPS port (443) can be called")
    if "@" in u.netloc:
        raise ActionError("URLs with a user name or password are not allowed; use a header with {{secret.x}}")
    host = (u.hostname or "").lower().rstrip(".")
    try:
        other = (parse_url(url).host or "").lower().rstrip(".")
    except Exception:  # noqa: BLE001
        other = ""
    if not host or host != other:
        raise ActionError("URL host could not be read")
    if not allowed:
        raise ActionError("No hosts are allowed yet. An administrator adds them under Workflows → Settings.")
    if not host_allowed(host, allowed):
        raise ActionError(f"{host} is not on the allowed hosts list (Workflows → Settings)")
    return host


def _send(method: str, url: str, headers: Dict[str, str], body: Optional[str]) -> tuple[int, str, str]:
    """One guarded request: SSRF-checked and DNS-pinned, no redirects, capped read."""
    from grc.modules.connectors import guarded_http
    from grc.modules.connectors.url_guard import UnsafeURL
    with guarded_http.Session() as s:
        s.trust_env = False   # never pick up the server's ~/.netrc credentials or proxy settings
        try:
            r = s.request(method, url, headers=headers, data=body.encode("utf-8") if body is not None else None,
                          timeout=TIMEOUT, allow_redirects=False, stream=True)
        except UnsafeURL as e:
            raise ActionError(f"Blocked: {e}")
        except guarded_http.Timeout:
            raise ActionError(f"No answer within {TIMEOUT} seconds")
        except guarded_http.RequestException as e:
            raise ActionError(f"Request failed: {type(e).__name__}: {e}")
        deadline = time.monotonic() + TOTAL_TIME
        try:
            chunks, size = [], 0
            for chunk in r.iter_content(16384):
                chunks.append(chunk)
                size += len(chunk)
                if size >= MAX_RESPONSE:
                    break
                if time.monotonic() > deadline:   # timeout= is per read; a trickling server can't hold the runtime
                    raise ActionError(f"The answer took longer than {TOTAL_TIME} seconds")
            data = b"".join(chunks)[:MAX_RESPONSE]
        finally:
            r.close()
    return r.status_code, data.decode(r.encoding or "utf-8", errors="replace"), r.headers.get("content-type", "")


@action("http.request", label="Call an HTTP API", module="Integrations",
        description="Call an HTTPS API on a host your administrator allowed (Workflows → Settings). "
                    "Put API keys in Secrets and use {{secret.name}}; they never show in run history.",
        params=[P("method", "Method", "select", True, options=["GET", "POST", "PUT", "PATCH", "DELETE"], default="POST"),
                P("url", "URL", required=True, help="https:// only, host must be on the allowed list"),
                P("headers", "Headers (JSON)", "text", help='e.g. {"Authorization": "Bearer {{secret.api_token}}"}'),
                P("body", "Body", "text", help="Sent as-is; set a Content-Type header for JSON"),
                P("fail_on_error", "Fail the step when the answer is not 2xx", "bool", default=True)],
        outputs=["status", "ok", "body", "json"])
def http_request(ctx: ActionContext, p: dict) -> dict:
    p, secrets = _fill(ctx, p)
    try:
        method = str(p.get("method") or "POST").upper()
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise ActionError("Method must be GET, POST, PUT, PATCH or DELETE")
        url = str(p.get("url") or "")
        row = settings(ctx.db, ctx.tenant_id)
        host = check_target(url, (row.http_allowed_hosts or []) if row else [])
        headers = _headers(p.get("headers"))
        body = p.get("body")
        if body is not None and not isinstance(body, str):
            body = json.dumps(body, default=str)
        if body == "" or method == "GET":
            body = None
        if body is not None and len(body) > MAX_BODY:
            raise ActionError("Body is larger than 1 MB")
        status, text, ctype = _send(method, url, headers, body)
    except ActionError as e:
        raise _fail(str(e), secrets)
    except Exception as e:  # noqa: BLE001 — e.g. a URL parser error that quotes the (secret-filled) URL
        raise _fail(f"{type(e).__name__}: {e}", secrets)
    text = mask(text, secrets)   # mask before any cut, so no prefix of a secret survives
    parsed = None
    if "json" in ctype.lower():
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
    out = mask({"status": status, "ok": 200 <= status < 300, "body": text[:65536], "json": parsed}, secrets)
    if not out["ok"] and p.get("fail_on_error") not in (False, "false", 0, "0"):
        raise _fail(f"{host} answered HTTP {status}: {text[:300]}", secrets)
    return out


# ── Slack ──────────────────────────────────────────────────────────────────

@action("notify.slack", label="Post to Slack", module="Notifications",
        description="Post a message to a Slack channel using a connected Slack integration.",
        params=[P("connection_id", "Slack connection ID", "number", True), P("channel_id", "Channel (ID or #name)", required=True),
                P("title", "Title", required=True), P("message", "Message (markdown)", "text", True),
                P("severity", "Severity", "select", options=["info", "warning", "critical"], default="info"),
                P("link", "Link URL")],
        outputs=["message_id"])
def notify_slack(ctx: ActionContext, p: dict) -> dict:
    return collab_send(ctx, p, "slack", "Slack")


# ── ITSM (ServiceNow, Jira Service Management, ...) ────────────────────────

def _itsm(ctx: ActionContext, cid):
    conn, adapter = connection(ctx, cid, category="ticketing")
    if not conn:
        raise ActionError("Pick a connected ticketing integration (ServiceNow, Jira Service Management, ...)")
    return conn, adapter


@action("itsm.create_ticket", label="Create ticket in ServiceNow / Jira", module="Integrations",
        description="Raise a ticket in an external ITSM tool through a configured ticketing connection.",
        params=[P("connection_id", "Ticketing connection ID", "number", True), P("summary", "Summary", required=True),
                P("description", "Description", "text"),
                P("severity", "Severity", "select", options=["critical", "high", "medium", "low"], default="medium"),
                P("assignment_group", "Assignment group")],
        outputs=["ticket_id", "url"])
def itsm_create(ctx: ActionContext, p: dict) -> dict:
    _require(p, "connection_id", "summary")
    from grc.modules.connectors.base import TicketRequest
    conn, adapter = _itsm(ctx, p["connection_id"])
    sev = str(p.get("severity") or "medium").lower()
    try:
        tid = adapter.create_ticket(TicketRequest(
            kind="vulnerability", summary=str(p["summary"])[:250], description=str(p.get("description") or ""),
            severity=sev if sev in ("critical", "high", "medium", "low") else "medium",
            external_id=f"workflow-run-{ctx.run_id}", assignment_group=p.get("assignment_group") or None))
    except Exception as e:  # noqa: BLE001
        raise ActionError(f"{conn.connection_name} rejected the ticket: {e}")
    try:
        url = adapter.record_url(str(tid))
    except Exception:  # noqa: BLE001
        url = None
    return {"ticket_id": str(tid), "url": url}


@action("itsm.add_comment", label="Comment on ServiceNow / Jira ticket", module="Integrations",
        description="Add a comment (or internal work note) to a ticket in an external ITSM tool.",
        params=[P("connection_id", "Ticketing connection ID", "number", True), P("ticket_id", "Ticket ID / key", required=True),
                P("text", "Comment", "text", True), P("public", "Visible to the requester", "bool", default=False)],
        outputs=["ok"])
def itsm_comment(ctx: ActionContext, p: dict) -> dict:
    _require(p, "connection_id", "ticket_id", "text")
    conn, adapter = _itsm(ctx, p["connection_id"])
    try:
        adapter.add_comment(str(p["ticket_id"]), str(p["text"]), p.get("public") in (True, "true", 1, "1"))
    except NotImplementedError:
        raise ActionError(f"{conn.connection_name} does not support comments from CAIVA")
    except Exception as e:  # noqa: BLE001
        raise ActionError(f"{conn.connection_name} rejected the comment: {e}")
    return {"ok": True}


@action("itsm.close_ticket", label="Close ServiceNow / Jira ticket", module="Integrations",
        description="Resolve / close a ticket in an external ITSM tool.",
        params=[P("connection_id", "Ticketing connection ID", "number", True), P("ticket_id", "Ticket ID / key", required=True),
                P("resolution_note", "Resolution note", "text", True)],
        outputs=["closed"])
def itsm_close(ctx: ActionContext, p: dict) -> dict:
    _require(p, "connection_id", "ticket_id", "resolution_note")
    conn, adapter = _itsm(ctx, p["connection_id"])
    try:
        ok = adapter.close_ticket(str(p["ticket_id"]), str(p["resolution_note"]))
    except Exception as e:  # noqa: BLE001
        raise ActionError(f"{conn.connection_name} could not close the ticket: {e}")
    if not ok:
        raise ActionError(f"{conn.connection_name} did not close the ticket")
    return {"closed": True}


# ── PagerDuty (Events API v2) ──────────────────────────────────────────────

def _pagerduty(ctx: ActionContext, p: dict, event_action: str) -> dict:
    raw = (ctx.raw if ctx.raw is not None else p).get("routing_key")
    if not isinstance(raw, str) or not re.fullmatch(r"\s*\{\{\s*secret\.[a-z0-9_]+\s*\}\}\s*", raw):
        raise ActionError("Routing key must be a secret, e.g. {{secret.pagerduty_key}} (add it under Workflows → Settings)")
    p, secrets = _fill(ctx, p)
    _require(p, "routing_key", "dedup_key")
    msg: Dict[str, Any] = {"routing_key": str(p["routing_key"]).strip(), "event_action": event_action,
                           "dedup_key": str(p["dedup_key"])[:255]}
    if event_action == "trigger":
        _require(p, "summary")
        sev = str(p.get("severity") or "error").lower()
        msg["payload"] = {"summary": str(p["summary"])[:1024], "source": str(p.get("source") or "CAIVA")[:255],
                          "severity": sev if sev in ("critical", "error", "warning", "info") else "error",
                          "timestamp": datetime.utcnow().isoformat() + "Z"}
    try:
        status, text, _ = _send("POST", PAGERDUTY_URL, {"Content-Type": "application/json"}, json.dumps(msg))
    except Exception as e:  # noqa: BLE001
        raise _fail(str(e) if isinstance(e, ActionError) else f"{type(e).__name__}: {e}", secrets)
    text = mask(text, secrets)
    if status != 202:
        raise _fail(f"PagerDuty answered HTTP {status}: {text[:300]}", secrets)
    return {"dedup_key": msg["dedup_key"], "status": "triggered" if event_action == "trigger" else "resolved"}


@action("pagerduty.trigger", label="Page on-call (PagerDuty)", module="Integrations",
        description="Open (or update) a PagerDuty incident. Use the same dedup key to resolve it later.",
        params=[P("routing_key", "Routing key secret", required=True, default="{{secret.pagerduty_key}}",
                  help="Integration key of the PagerDuty service, stored as a secret"),
                P("summary", "Summary", required=True), P("dedup_key", "Dedup key", required=True, default="caiva-{{run.workflow_id}}-{{payload.vulnerability_id}}"),
                P("severity", "Severity", "select", options=["critical", "error", "warning", "info"], default="error"),
                P("source", "Source", default="CAIVA")],
        outputs=["dedup_key", "status"])
def pagerduty_trigger(ctx: ActionContext, p: dict) -> dict:
    return _pagerduty(ctx, p, "trigger")


@action("pagerduty.resolve", label="Resolve PagerDuty incident", module="Integrations",
        description="Resolve the PagerDuty incident opened with this dedup key.",
        params=[P("routing_key", "Routing key secret", required=True, default="{{secret.pagerduty_key}}"),
                P("dedup_key", "Dedup key", required=True)],
        outputs=["dedup_key", "status"])
def pagerduty_resolve(ctx: ActionContext, p: dict) -> dict:
    return _pagerduty(ctx, p, "resolve")
