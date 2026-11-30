"""Small helpers shared by the SIEM / EDR pull adapters.

Every adapter here maps a vendor alert onto `SecurityEvent`; these helpers
keep the timestamp / severity / CVE / OAuth plumbing in one place.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .. import guarded_http as requests

_CVE_RE = re.compile(r"CVE-\d{4}-\d{4,7}", re.IGNORECASE)
_TOKEN_SKEW_SECONDS = 60

SEV_WORDS = {
    "critical": "critical", "fatal": "critical", "severe": "critical",
    "high": "high", "major": "high",
    "medium": "medium", "moderate": "medium", "normal": "medium",
    "low": "low", "minor": "low",
    "informational": "info", "information": "info", "info": "info", "none": "info",
    "unspecified": "info",
}


def sev_word(value: Any, default: str = "info") -> str:
    """Map a vendor severity word (any case, e.g. 'High', 'SEV_040_HIGH') to our band."""
    word = str(value or "").strip().lower()
    if word in SEV_WORDS:
        return SEV_WORDS[word]
    for key in ("critical", "high", "medium", "low", "info"):
        if key in word:
            return SEV_WORDS[key]
    return default


def sev_from_score(value: Any, bands: Tuple[Tuple[float, str], ...]) -> str:
    """Numeric score → band. `bands` is ((min, band), ...) highest first."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "info"
    for floor, band in bands:
        if n >= floor:
            return band
    return "info"


def parse_ts(value: Any) -> datetime:
    """ISO-8601 string, epoch seconds or epoch millis → aware UTC datetime."""
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        n = float(value)
        if n > 1e11:  # millis
            n /= 1000.0
        try:
            return datetime.fromtimestamp(n, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return datetime.now(timezone.utc)
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def iso_z(dt: datetime) -> str:
    """Aware/naive datetime → 'YYYY-MM-DDTHH:MM:SSZ' (naive treated as UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch(dt: datetime) -> float:
    """Epoch seconds; a naive datetime (e.g. last_sync_at = utcnow()) is UTC, not local."""
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def since_or_default(since: Optional[datetime], days: int = 7) -> datetime:
    """First sync has no cursor: look back `days`."""
    if since is None:
        return datetime.now(timezone.utc) - timedelta(days=days)
    return since if since.tzinfo else since.replace(tzinfo=timezone.utc)


def find_cves(*values: Any) -> List[str]:
    """Collect distinct CVE ids from any mix of strings / lists / dicts."""
    found: List[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            for m in _CVE_RE.findall(v):
                c = m.upper()
                if c not in found:
                    found.append(c)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple, set)):
            for x in v:
                walk(x)

    for value in values:
        walk(value)
    return found


def first(values: Any) -> Optional[str]:
    """First element of a list, or the value itself when it's a scalar."""
    if isinstance(values, (list, tuple)):
        return str(values[0]) if values else None
    return str(values) if values not in (None, "") else None


def http_error(label: str, resp: requests.Response) -> RuntimeError:
    """Uniform error. Only the RESPONSE body is echoed — never request headers/body,
    which carry the credential."""
    if resp.status_code in (401, 403):
        return RuntimeError(f"{label} rejected the credentials ({resp.status_code}).")
    return RuntimeError(f"{label} returned {resp.status_code}: {resp.text[:200]}")


class BearerTokenMixin:
    """Caches a short-lived bearer token and retries once on 401.

    Subclasses implement `_fetch_token() -> (token, expires_in_seconds)`."""

    _token: Optional[str] = None
    _token_expiry: float = 0.0
    verify_ssl: bool = True

    def _fetch_token(self) -> Tuple[str, float]:  # pragma: no cover - abstract
        raise NotImplementedError

    def _get_token(self, *, force: bool = False) -> str:
        if not force and self._token and time.time() < self._token_expiry:
            return self._token
        token, expires_in = self._fetch_token()
        self._token = token
        self._token_expiry = time.time() + float(expires_in or 1800) - _TOKEN_SKEW_SECONDS
        return token

    def _bearer_headers(self, token: str) -> Dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def _authed(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """requests.<method> with the bearer header; one forced refresh on 401."""
        extra = kwargs.pop("headers", None) or {}
        kwargs.setdefault("timeout", 60)
        kwargs.setdefault("verify", self.verify_ssl)
        call: Callable[..., requests.Response] = getattr(requests, method)
        resp = call(url, headers={**self._bearer_headers(self._get_token()), **extra}, **kwargs)
        if resp.status_code == 401:
            resp = call(url, headers={**self._bearer_headers(self._get_token(force=True)), **extra}, **kwargs)
        return resp


def client_credentials_token(
    url: str,
    *,
    data: Dict[str, Any],
    label: str,
    verify: bool = True,
    auth: Any = None,
    ok: Iterable[int] = (200, 201),
) -> Tuple[str, float]:
    """OAuth2 client-credentials POST → (access_token, expires_in)."""
    resp = requests.post(url, data=data, auth=auth, verify=verify, timeout=20,
                         headers={"Content-Type": "application/x-www-form-urlencoded",
                                  "Accept": "application/json"})
    if resp.status_code not in tuple(ok):
        raise http_error(f"{label} token endpoint", resp)
    body = resp.json() or {}
    token = body.get("access_token")
    if not token:
        raise RuntimeError(f"{label} token response had no access_token")
    return token, float(body.get("expires_in") or 1800)


def require(creds: Dict[str, Any], label: str, *keys: str) -> List[Any]:
    """Return the values for `keys`, raising a clean error naming any missing one."""
    missing = [k for k in keys if not creds.get(k)]
    if missing:
        raise RuntimeError(f"{label} is missing {', '.join(missing)}")
    return [creds[k] for k in keys]
