"""Small shared HTTP helpers for the REST/SaaS connector adapters.

Every call goes through `requests.request` with a timeout and the adapter's
`verify_ssl`, transport errors become a clean RuntimeError (never a stack trace
or a secret in the message), and 401/403 become an "authentication rejected"
error. URLs are validated as http/https with a public (or allow-listed on-prem)
host before use, redirects are not followed, and error messages carry the status
code only, never the response body.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import requests

from ..base import ConnectionTestResult, TicketRequest
from ..registry import ProviderField
from ..url_guard import check_url

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = 30


def base_url(url: Optional[str], label: str) -> str:
    """Validate an operator-supplied base URL (http/https + a host that is not
    internal, see url_guard) and strip the trailing slash."""
    text = (url or "").strip().rstrip("/")
    if not text:
        raise RuntimeError(f"{label}: base URL is not configured")
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError(f"{label}: base URL must be an http(s) URL")
    return check_url(text, label)


def http(method: str, url: str, *, label: str, verify: bool = True,
         timeout: int = HTTP_TIMEOUT, **kwargs) -> requests.Response:
    """`requests.request` with a timeout and no redirects (a 3xx could bounce to an
    internal host); transport failures → RuntimeError."""
    kwargs.setdefault("allow_redirects", False)
    try:
        return requests.request(method, url, verify=verify, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        host = urlparse(url).netloc or url
        raise RuntimeError(f"{label}: cannot reach {host} ({type(exc).__name__})") from exc


def check(resp: requests.Response, label: str, action: str, ok=(200, 201, 202, 204)) -> requests.Response:
    """Raise a clean error for a non-success response; return it otherwise."""
    if resp.status_code in ok:
        return resp
    if resp.status_code in (401, 403):
        raise RuntimeError(f"{label}: authentication rejected ({resp.status_code}) — check the credentials and permissions")
    raise RuntimeError(f"{label} {action} failed ({resp.status_code})")  # never echo the body


def probe(label: str, fn: Callable[[], Any], message: str) -> ConnectionTestResult:
    """Run a cheap authenticated call; any failure → unsuccessful result.
    `fn` may return a dict of details or a (server_version, details) tuple."""
    try:
        out = fn()
        version, details = (out if isinstance(out, tuple) else (None, out or {}))
        return ConnectionTestResult(success=True, message=message, server_version=version, details=details or {})
    except Exception as exc:  # noqa: BLE001 — test must report, never raise
        logger.warning("%s test_connection failed: %s", label, exc)
        return ConnectionTestResult(success=False, message=str(exc))


def ticket_text(request: TicketRequest) -> str:
    """Ticket body: the description plus a CAIVA reference footer (record id,
    finding id, CVE) so a resolver can trace the ticket back."""
    extra = request.extra_fields or {}
    refs = [f"CAIVA {request.kind} #{request.external_id}"]
    if extra.get("vuln_id"):
        refs.append(f"Finding {extra['vuln_id']}")
    if extra.get("cve_id"):
        refs.append(str(extra["cve_id"]))
    return f"{request.description or ''}\n\n— {' · '.join(refs)}".strip()


def parse_dt(value: Any) -> Optional[datetime]:
    """ISO-8601 / epoch (s or ms) → aware datetime; None when unparseable."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e12 else value, tz=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text[:19], fmt)
                break
            except ValueError:
                continue
        else:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt: Optional[datetime]) -> Optional[str]:
    """Aware-UTC ISO string (naive datetimes are treated as UTC)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def committee_field() -> ProviderField:
    """Shared optional field for transcription connectors: which governance
    committee imported transcripts are filed under (sync_runner._persist_transcripts)."""
    return ProviderField(
        key="committee_id", label="File minutes under committee (id)", kind="text",
        required=False, is_credential=False,
        help_text="Governance committee id. Each pulled transcript becomes a completed meeting with draft minutes under it. Leave blank to only record sync stats.",
    )
