"""Small helpers shared by the identity, directory, pen-test and EASM adapters.

Kept deliberately thin: URL validation, a uniform HTTP-error message that never
echoes a request (credentials live in headers/bodies we send, not in the vendor's
reply), a same-origin guard for vendor pagination links, a cached bearer token
for client-credentials flows, and timestamp / CVE parsing.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from ..base import ConnectionTestResult

logger = logging.getLogger(__name__)

TEST_TIMEOUT = 20
FETCH_TIMEOUT = 60
TOKEN_SKEW_SECONDS = 60
_CVE_RE = re.compile(r"CVE-\d{4}-\d{4,7}", re.IGNORECASE)


def require_http_url(url: Optional[str], what: str = "URL") -> str:
    """Return `url` without a trailing slash, or raise if it is not http(s)."""
    u = (url or "").strip().rstrip("/")
    p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError(f"{what} must be an http:// or https:// URL")
    return u


def same_origin(url: str, base: str) -> bool:
    """True when a vendor-supplied pagination link points at the same scheme+host
    we were configured for, so a crafted `next` link can't redirect our
    credentials elsewhere."""
    a, b = urlparse(url), urlparse(base)
    return (a.scheme, a.netloc.lower()) == (b.scheme, b.netloc.lower())


def http_error(vendor: str, resp: Any, action: str) -> RuntimeError:
    code = resp.status_code
    if code == 401:
        return RuntimeError(f"{vendor} rejected the credentials (401) during {action}.")
    if code == 403:
        return RuntimeError(f"{vendor} credentials lack the permission needed for {action} (403).")
    return RuntimeError(f"{vendor} {action} failed ({code}): {(resp.text or '')[:200]}")


def ok(vendor: str, resp: Any, action: str) -> Any:
    """Raise a clean error for any 4xx/5xx; return the response otherwise."""
    if resp.status_code >= 400:
        raise http_error(vendor, resp, action)
    return resp


def probe(vendor: str, check: Callable[[], Any]) -> ConnectionTestResult:
    """Run `check` (which raises on failure) and wrap it as a ConnectionTestResult.
    A dict returned by `check` becomes the result details; anything else is ignored."""
    try:
        out = check()
        details = out if isinstance(out, dict) else {}
        return ConnectionTestResult(success=True, message=f"Connected to {vendor}.", details=details)
    except Exception as exc:
        logger.warning("%s test_connection failed: %s", vendor, exc)
        return ConnectionTestResult(success=False, message=str(exc))


def parse_ts(value: Any) -> datetime:
    """ISO-8601 (with Z), epoch seconds or epoch millis -> aware datetime."""
    if value in (None, ""):
        return datetime.now(timezone.utc)
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        num = float(value)
        return datetime.fromtimestamp(num / 1000.0 if num > 1e11 else num, tz=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)


def aware(dt: Optional[datetime]) -> Optional[datetime]:
    """`last_sync_at` is stored naive-UTC (datetime.utcnow()); vendor timestamps
    parse aware. Normalise so comparisons can't raise and epochs aren't shifted
    by the server's local zone."""
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def iso_z(dt: datetime) -> str:
    return aware(dt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cves_in(*texts: Any) -> List[str]:
    """Unique CVE ids found in any of the given strings / lists, upper-cased."""
    found: List[str] = []
    for t in texts:
        for s in (t if isinstance(t, (list, tuple)) else [t]):
            for m in _CVE_RE.findall(str(s or "")):
                c = m.upper()
                if c not in found:
                    found.append(c)
    return found


_FINDING_SEVERITIES = {"critical": "critical", "high": "high", "medium": "medium", "low": "low",
                       "info": "info", "informational": "info", "information": "info", "none": "info",
                       "bestpractice": "info"}


def finding_severity(value: Any, scale: Optional[Dict[Any, str]] = None) -> Optional[str]:
    """A vendor's finding severity -> critical | high | medium | low | info, through the vendor's own
    documented `scale` for numeric levels (Acunetix 0-4, Bugcrowd P1-P5); None when not one of them."""
    if value is None or isinstance(value, bool):
        return None
    if scale is not None:
        try:
            return scale.get(int(value))
        except (TypeError, ValueError):
            return None
    return _FINDING_SEVERITIES.get(str(value).strip().lower())


def host_of(target: Any) -> Optional[str]:
    """Bare host from a URL / host:port / plain host string."""
    s = str(target or "").strip()
    if not s:
        return None
    if "://" not in s:
        s = "//" + s
    return urlparse(s).hostname or None


class CachedToken:
    """Bearer-token cache for client-credentials flows. `fetch` returns
    (access_token, expires_in_seconds); a token is reused until a minute before
    it expires, or re-fetched when `force=True` (after a 401)."""

    def __init__(self, fetch: Callable[[], Tuple[str, float]]):
        self._fetch = fetch
        self._token: Optional[str] = None
        self._expiry = 0.0

    def get(self, *, force: bool = False) -> str:
        if force or not self._token or time.time() >= self._expiry:
            token, ttl = self._fetch()
            if not token:
                raise RuntimeError("token response had no access_token")
            self._token = token
            self._expiry = time.time() + float(ttl or 3600) - TOKEN_SKEW_SECONDS
        return self._token


def first_page_items(body: Any, *keys: str) -> List[Dict[str, Any]]:
    """Walk `keys` into a JSON body and return the list found there ([] if absent)."""
    cur = body
    for k in keys:
        cur = cur.get(k) if isinstance(cur, dict) else None
    return [x for x in cur if isinstance(x, dict)] if isinstance(cur, list) else []


# ─── Pen-test findings: extra reads + the register's columns ────────────────────────────────────

_CWE_RE = re.compile(r"CWE[-_ ]?(\d{1,5})", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


def note_read(adapter: Any, what: str, text: str) -> None:
    """Record on the adapter which optional read was refused / cut short (sync history extra_reads)."""
    notes = adapter.__dict__.setdefault("read_notes", {})
    notes[what] = str(text)[:300]


def extra_read(adapter: Any, what: str, fn: Callable[[], Any], default: Any = None) -> Any:
    """An optional per-finding read (details, evidence, target): its failure never loses the finding."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - noted, never fatal
        note_read(adapter, what, f"not read: {exc}")
        return default


def cwe_in(*texts: Any) -> Optional[str]:
    """The first CWE id named in the given strings / lists, as CWE-<n>."""
    for t in texts:
        for s in (t if isinstance(t, (list, tuple)) else [t]):
            m = _CWE_RE.search(str(s or ""))
            if m:
                return f"CWE-{m.group(1)}"
    return None


def plain_text(html: Any, limit: int = 4000) -> Optional[str]:
    """Vendor HTML (description_html, remediation_html...) as plain text for the register."""
    if not html:
        return None
    import html as _html
    text = _html.unescape(_TAG_RE.sub(" ", str(html)))
    return re.sub(r"\s+", " ", text).strip()[:limit] or None


def finding_of(**cols: Any) -> Dict[str, Any]:
    """ExploitConfirmation.finding: the register's columns the vendor sent (empty values left out)."""
    return {k: v for k, v in cols.items() if v not in (None, "", [], {})}
