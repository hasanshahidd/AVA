"""Cisco Duo Security adapter — identity telemetry inbound.

Pulls Duo Admin API authentication logs (approved / denied / fraud-reported MFA
attempts) and maps them to SecurityEvents. Modeled as a SiemAdapter.

Auth: Duo Admin API request signing (v2 / HMAC-SHA1). Each request carries a
`Date` header and HTTP basic auth of `integration_key:hex(hmac_sha1(secret_key,
canon))` where canon = date, METHOD, host, path, sorted url-encoded params,
joined by newlines. The Admin API application needs "Grant read log".

Logs API: GET /admin/v2/logs/authentication?mintime=<ms>&maxtime=<ms>&limit=<n>
Docs: https://duo.com/docs/adminapi#authentication-logs

Device inventory (optional, fetch_devices): GET /admin/v1/endpoints?limit=500&offset=n, the endpoints that
accessed Duo with their Duo Desktop health (disk encryption, firewall, OS support). Needs "Grant resource -
Read" on the same Admin API application; without it only the device list is skipped.
Docs: https://duo.com/docs/adminapi#retrieve-endpoints
"""
from __future__ import annotations

import email.utils
import hashlib
import hmac
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter, agent_status_from_last_seen
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import aware, FETCH_TIMEOUT, ok, parse_ts, probe

logger = logging.getLogger(__name__)

VENDOR = "Duo"
_HOST_RE = re.compile(r"^api-[a-z0-9]+\.duosecurity\.com$")
_LOG_DELAY_MS = 2 * 60 * 1000
_MAX_PAGES = 50
# Duo `factor` values where access was allowed without a second factor being performed.
_NO_FACTOR = {"bypass_code", "not_available", "trusted_network", "remembered_device"}  # Duo requires maxtime to be at least two minutes in the past


def duo_canon_params(params: Dict[str, Any]) -> str:
    return "&".join(f"{quote(str(k), '~')}={quote(str(v), '~')}" for k, v in sorted(params.items()))


def duo_signature(skey: str, date: str, method: str, host: str, path: str, params: Dict[str, Any]) -> str:
    canon = "\n".join([date, method.upper(), host.lower(), path, duo_canon_params(params)])
    return hmac.new(skey.encode("utf-8"), canon.encode("utf-8"), hashlib.sha1).hexdigest()


class DuoAdapter(SiemAdapter):
    provider = "duo"

    def _host(self) -> str:
        host = (self.config.get("api_host") or "").strip().lower()
        host = host.split("://", 1)[-1].rstrip("/")
        if not _HOST_RE.match(host):
            raise ValueError("Duo API hostname must look like api-xxxxxxxx.duosecurity.com")
        return host

    def _get(self, path: str, params: Dict[str, Any]) -> requests.Response:
        ikey, skey = self.credentials.get("integration_key"), self.credentials.get("secret_key")
        if not (ikey and skey):
            raise RuntimeError("Duo integration key / secret key missing")
        host = self._host()
        date = email.utils.formatdate()
        sig = duo_signature(skey, date, "GET", host, path, params)
        return requests.get(f"https://{host}{path}", params=params, auth=(ikey, sig),
                            headers={"Date": date, "Accept": "application/json"},
                            verify=self.verify_ssl, timeout=FETCH_TIMEOUT)

    def _authlogs(self, since: datetime, limit: int) -> List[Dict[str, Any]]:
        maxtime = int(time.time() * 1000) - _LOG_DELAY_MS
        mintime = min(int(since.timestamp() * 1000), maxtime - 1)
        params: Dict[str, Any] = {"mintime": mintime, "maxtime": maxtime, "limit": max(1, min(limit, 1000))}
        rows: List[Dict[str, Any]] = []
        for _ in range(_MAX_PAGES):
            body = ((ok(VENDOR, self._get("/admin/v2/logs/authentication", params),
                        "authentication log read").json() or {}).get("response") or {})
            rows.extend(r for r in body.get("authlogs") or [] if isinstance(r, dict))
            nxt = (body.get("metadata") or {}).get("next_offset")
            if not nxt or len(rows) >= limit:
                break
            # next_offset comes back as [timestamp_ms, txid]; it is sent back comma-joined.
            params = {**params, "next_offset": ",".join(str(x) for x in nxt) if isinstance(nxt, list) else str(nxt)}
        return rows

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: self._authlogs(datetime.now(timezone.utc) - timedelta(hours=1), 1))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        since = aware(since) or datetime.now(timezone.utc) - timedelta(days=1)
        return [_to_event(r) for r in self._authlogs(since, limit)[:limit]]

    # ─── device list: Duo endpoints ───────────────────────────────────
    devices_optional = True  # needs "Grant resource - Read"; the log pull needs only "Grant read log"

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        rows: List[Dict[str, Any]] = []
        offset = 0
        for _ in range(_MAX_DEVICE_PAGES):
            body = ok(VENDOR, self._get("/admin/v1/endpoints", {"limit": _ENDPOINT_PAGE, "offset": offset}),
                      "endpoint list (Grant resource - Read)").json() or {}
            rows.extend(r for r in body.get("response") or [] if isinstance(r, dict))
            nxt = (body.get("metadata") or {}).get("next_offset")
            if nxt in (None, "") or len(rows) >= limit:
                break
            offset = int(nxt)
        return [_endpoint(r) for r in rows[:limit]]


_ENDPOINT_PAGE = 500  # the endpoints page ceiling
_MAX_DEVICE_PAGES = 100


def _endpoint(r: Dict[str, Any]) -> EndpointDevice:
    ident, kind = r.get("device_identifier") or None, r.get("device_identifier_type")
    seen = parse_ts(r["last_updated"]) if r.get("last_updated") else None
    return EndpointDevice(
        device_id=str(r.get("epkey")),
        host_name=r.get("device_name") or (ident if kind == "fqdn" else None),
        serial_number=ident if kind == "hardware_serial" else None,
        os_name=" ".join(x for x in (r.get("os_family"), r.get("os_version")) if x) or None,
        agent_status=agent_status_from_last_seen(seen), last_seen=seen, raw=r)


def _to_event(row: Dict[str, Any]) -> SecurityEvent:
    result = str(row.get("result") or "").lower()
    severity = {"fraud": "high", "denied": "low", "error": "low"}.get(result, "info")
    user = (row.get("user") or {}).get("name") or "unknown"
    device = row.get("access_device") or {}
    return SecurityEvent(
        source_event_id=str(row.get("txid") or row.get("timestamp")),
        timestamp=parse_ts(row.get("isotimestamp") or row.get("timestamp")),
        severity=severity,
        rule_name=f"duo_auth_{result or 'event'}",
        affected_host=device.get("hostname"),
        affected_ip=device.get("ip"),
        message=f"{user} — {result or 'unknown'}" + (f" ({row['reason']})" if row.get("reason") else ""),
        raw=row,
        user=None if user == "unknown" else user,
        # A Duo authentication is the second factor: satisfied only on success with a real factor.
        mfa=(result == "success" and str(row.get("factor") or "") not in _NO_FACTOR) if result else None,
    )


META = ProviderMeta(
    provider="duo",
    label="Cisco Duo",
    category="identity",
    description="Pull Duo MFA authentication logs. Denied attempts and user-reported fraud surface "
                "as identity-risk evidence. Optional: give the Admin API application \"Grant resource - Read\" "
                "so the endpoints that use Duo (with their disk encryption, firewall and OS support) land on assets.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_host", label="API hostname", kind="text", required=True,
                      is_credential=False, placeholder="api-xxxxxxxx.duosecurity.com",
                      help_text="From the Admin API application in the Duo Admin Panel."),
        ProviderField(key="integration_key", label="Integration key", kind="text", required=True),
        ProviderField(key="secret_key", label="Secret key", kind="password", required=True,
                      help_text="Admin API secret key. The application needs \"Grant read log\"."),
    ],
    adapter_cls=DuoAdapter,
    docs_url="https://duo.com/docs/adminapi#authentication-logs",
)
