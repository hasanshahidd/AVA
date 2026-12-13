"""Palo Alto Networks Cortex XDR adapter — EDR inbound.

Pulls alerts through the Cortex XDR public API:

    POST {api_url}/public_api/v1/alerts/get_alerts
         {"request_data": {"filters": [...], "search_from": n, "search_to": m, "sort": {...}}}

and the endpoint inventory through POST {api_url}/public_api/v1/endpoints/get_endpoint
(same search_from / search_to paging, 100 per call): endpoint_status CONNECTED /
DISCONNECTED / LOST / UNINSTALLED and is_isolated AGENT_ISOLATED / AGENT_UNISOLATED / ...

Auth: an API key + its numeric key ID (Settings → Configurations → API Keys).
  * standard key: `Authorization: <key>`, `x-xdr-auth-id: <id>`
  * advanced key: `Authorization: sha256(key + nonce + timestamp_ms)` plus
    `x-xdr-nonce` / `x-xdr-timestamp` headers (replay-protected; recommended).
get_endpoint returns the whole documented endpoint record (cortex-docs .../endpoint-management.md).
Installed applications and per-host CVEs exist only as XQL datasets behind the Host Insights add-on, read through
the XQL API (cortex-docs .../cortex-platform/xql-query): start_xql_query -> get_query_results (polled, at most
1,000 rows) -> get_query_results_stream for the rest. Each query costs query units from a daily quota, so
get_quota is asked first and the reads are skipped (noted) when it is used up; three queries a sync, one at a time
(the API allows four in parallel):
  * `dataset = host_inventory`, the newest scan per agent_id (applications[]) -> the software list;
  * `dataset = va_endpoints` (one row per endpoint_id with its cves[]) + `dataset = va_cves` (severity, score,
    affected products per CVE) -> the vulnerability register.
The official XQL schema reference for these datasets is not public; the field names follow the product's
documented presets / dataset names and are read leniently (any casing, CVE ids found in any shape). Without Host
Insights the query is refused and the sync notes it. A 429 is retried after Retry-After.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import string
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import epoch, find_cves, first, http_error, parse_ts, require, sev_word

logger = logging.getLogger(__name__)

_PAGE = 100  # API maximum per request


class CortexXdrAdapter(SiemAdapter):
    provider = "cortex_xdr"

    def _headers(self) -> Dict[str, str]:
        key_id, key = require(self.credentials, "Cortex XDR", "api_key_id", "api_key")
        headers = {"x-xdr-auth-id": str(key_id), "Content-Type": "application/json",
                   "Accept": "application/json"}
        if (self.config.get("key_type") or "advanced") == "standard":
            return {**headers, "Authorization": key}
        nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(64))
        ts = str(int(time.time() * 1000))
        digest = hashlib.sha256(f"{key}{nonce}{ts}".encode()).hexdigest()
        return {**headers, "x-xdr-nonce": nonce, "x-xdr-timestamp": ts, "Authorization": digest}

    def _alerts(self, request_data: Dict[str, Any]) -> Dict[str, Any]:
        return self._call("alerts/get_alerts", request_data)

    def _call(self, path: str, request_data: Dict[str, Any]) -> Dict[str, Any]:
        resp = rep.with_retry(lambda: requests.post(f"{self.console_url}/public_api/v1/{path}",
                                                    headers=self._headers(), json={"request_data": request_data},
                                                    verify=self.verify_ssl, timeout=60))
        if resp.status_code != 200:
            raise http_error(f"Cortex XDR {path.rsplit('/', 1)[-1]}", resp)
        return (resp.json() or {}).get("reply") or {}

    def test_connection(self) -> ConnectionTestResult:
        try:
            reply = self._alerts({"search_from": 0, "search_to": 1})
            return ConnectionTestResult(success=True, message="Connected to Cortex XDR.",
                                        details={"total_alerts": reply.get("total_count")})
        except Exception as exc:
            logger.warning("Cortex XDR test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        filters = []
        if since:
            filters.append({"field": "creation_time", "operator": "gte",
                            "value": int(epoch(since) * 1000)})
        events: List[SecurityEvent] = []
        offset = 0
        while len(events) < limit:
            reply = self._alerts({"filters": filters, "search_from": offset,
                                  "search_to": offset + _PAGE,
                                  "sort": {"field": "creation_time", "keyword": "desc"}})
            alerts = reply.get("alerts") or []
            events.extend(_alert_to_event(a) for a in alerts)
            offset += _PAGE
            if len(alerts) < _PAGE or offset >= int(reply.get("total_count") or 0):
                break
        return events[:limit]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        devices: List[EndpointDevice] = []
        offset = 0
        while len(devices) < limit:
            reply = self._call("endpoints/get_endpoint", {"filters": [], "search_from": offset,
                                                          "search_to": offset + _PAGE})
            rows = reply.get("endpoints") or []
            devices.extend(_endpoint_to_device(e) for e in rows)
            offset += _PAGE
            if len(rows) < _PAGE or offset >= int(reply.get("total_count") or 0):
                break
        devices = devices[:limit]
        self._host_insights(devices)
        return devices

    # ─── Host Insights through XQL (optional, quota-metered) ─────────

    def _host_insights(self, devices: List[EndpointDevice]) -> None:
        rep.start(self)
        ids = [d.device_id for d in devices]
        try:
            self._check_quota()
        except RuntimeError as exc:
            for what in ("installed applications", "vulnerabilities"):
                self.read_notes[what] = f"not read: {exc}"
            return
        inv = rep.optional_report(self, "installed applications", lambda: self._xql(_APPS_XQL, _INVENTORY_WINDOW_MS),
                                  empty_is_unknown=True)
        apps = rep.group(inv, lambda r: _pick(r, "agent_id", "endpoint_id"))
        rep.count_unmatched(self, "installed applications", apps, ids)
        va = rep.optional_report(self, "vulnerabilities", lambda: self._xql(_VA_ENDPOINTS_XQL), empty_is_unknown=False)
        by_ep = rep.group(va, lambda r: _pick(r, "endpoint_id", "agent_id"))
        rep.count_unmatched(self, "vulnerabilities", by_ep, ids)
        cve_info: Dict[str, Dict[str, Any]] = {}
        if va:  # severity / score / products per CVE; without it the CVEs still land (severity unknown)
            for row in rep.optional_report(self, "CVE details", lambda: self._xql(_VA_CVES_XQL)) or []:
                for c in find_cves(_pick(row, "cve_id", "name")):
                    cve_info[c] = row
        for d in devices:
            _attach(d, (apps.get(d.device_id) or [None])[0] if inv is not None else None,
                    by_ep.get(d.device_id, []) if va is not None else None, cve_info)

    def _check_quota(self) -> None:
        """Skip the paid queries when today's XQL quota is used up (a refused quota call does not block them)."""
        try:
            q = self._call("xql/get_quota", {})
        except RuntimeError:
            return
        if not isinstance(q, dict) or q.get("used_quota") is None:
            return
        total = sum(float(q.get(k) or 0) for k in ("license_quota", "additional_purchased_quota", "eval_quota"))
        if total and float(q["used_quota"]) >= total:
            raise RuntimeError(f"today's XQL query quota is used up ({q['used_quota']} of {total:g} units)")

    def _xql(self, query: str, relative_ms: Optional[int] = None) -> List[Dict[str, Any]]:
        req: Dict[str, Any] = {"query": query}
        if relative_ms:
            req["timeframe"] = {"relativeTime": relative_ms}
        qid = self._call("xql/start_xql_query", req)
        if not isinstance(qid, str) or not qid:
            raise RuntimeError(f"XQL start_xql_query returned no execution id: {str(qid)[:200]}")
        deadline = time.monotonic() + _XQL_MAX_WAIT
        while True:
            reply = self._call("xql/get_query_results", {"query_id": qid, "pending_flag": True,
                                                         "limit": _XQL_PAGE, "format": "json"})
            status = str(reply.get("status") or "").upper()
            if status != "PENDING":
                break
            if time.monotonic() > deadline:
                raise RuntimeError(f"XQL query still pending after {_XQL_MAX_WAIT}s")
            time.sleep(_XQL_POLL)
        if status != "SUCCESS":  # PARTIAL_SUCCESS = some rows only: read as "not read", never as the full list
            raise RuntimeError(f"XQL query ended {status or 'without a status'}")
        results = reply.get("results") or {}
        rows = self._stream(results["stream_id"]) if results.get("stream_id") else results.get("data") or []
        return [r for r in rows if isinstance(r, dict)]

    def _stream(self, stream_id: str) -> List[Dict[str, Any]]:
        """Results past the first 1,000: get_query_results_stream (chunked; JSON lines or one JSON array)."""
        resp = rep.with_retry(lambda: requests.post(
            f"{self.console_url}/public_api/v1/xql/get_query_results_stream", headers=self._headers(),
            json={"request_data": {"stream_id": stream_id, "is_gzip_compressed": False}},
            verify=self.verify_ssl, timeout=300))
        if resp.status_code != 200:
            raise http_error("Cortex XDR get_query_results_stream", resp)
        text = resp.text.strip()
        if text.startswith("["):
            return json.loads(text)
        return [json.loads(line) for line in text.splitlines() if line.strip()]


_XQL_PAGE = 1000            # get_query_results maximum; more rows come from the stream
_XQL_POLL = 3               # seconds between result polls
_XQL_MAX_WAIT = 600         # give a query ten minutes, then note it
_INVENTORY_WINDOW_MS = 7 * 86_400_000  # the agent rescans every 24 h: a week holds every agent's newest scan
_APPS_XQL = "dataset = host_inventory | dedup agent_id by desc _time"
_VA_ENDPOINTS_XQL = "dataset = va_endpoints"
_VA_CVES_XQL = "dataset = va_cves"


def _pick(row: Any, *names: str) -> Any:
    """A field by any of its names, in any casing / snake or camel spelling."""
    if not isinstance(row, dict):
        return None
    norm = {str(k).lower().replace("_", ""): v for k, v in row.items()}
    return next((norm[n.replace("_", "")] for n in names if norm.get(n.replace("_", "")) not in (None, "")), None)


def _json_list(v: Any) -> List[Any]:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return [v]
    return v if isinstance(v, list) else [v] if v else []


def _attach(d: EndpointDevice, inv: Optional[Dict[str, Any]], va: Optional[List[Dict[str, Any]]],
            cve_info: Dict[str, Dict[str, Any]]) -> None:
    """Host Insights onto the endpoint: its own record (Cortex page) + the agent's software list / the register."""
    if inv is not None:
        apps = [a if isinstance(a, dict) else (_json_list(a) or [{}])[0] for a in _json_list(_pick(inv, "applications"))]
        d.software = [rep.program(_pick(a, "application_name", "name"), _pick(a, "version", "raw_version"),
                                  _pick(a, "vendor"), "cortex_xdr", install_date=_pick(a, "install_date"))
                      for a in apps if isinstance(a, dict) and _pick(a, "application_name", "name")]
        d.raw["host_inventory"] = {"applications": len(d.software), "scanned": _pick(inv, "_time")}
    if va is not None:
        rows = []
        for cid in find_cves([_pick(r, "cves") for r in va]):
            info = cve_info.get(cid, {})
            products = _json_list(_pick(info, "affected_products"))
            rows.append(rep.cve(cid, software=", ".join(str(p) for p in products[:3]), severity=_pick(info, "severity"),
                                cvss=_pick(info, "severity_score"),
                                exploitability=_pick(info, "exploitability_score")))
        d.vulnerabilities = rows
        d.raw["vulnerability_assessment"] = {**(rep.cve_summary(rows) or {}), "cves": sorted({r["cve"] for r in rows}),
                                             "severity": _pick(va[0], "severity") if va else None,
                                             "severity_score": _pick(va[0], "severity_score") if va else None}


_ENDPOINT_STATUS = {"connected": "online", "disconnected": "offline", "lost": "stale", "uninstalled": "uninstalled"}


def _endpoint_to_device(e: Dict[str, Any]) -> EndpointDevice:
    status = str(e.get("endpoint_status") or "").lower()
    iso = str(e.get("is_isolated") or "").upper()
    return EndpointDevice(
        device_id=str(e.get("endpoint_id")),
        host_name=e.get("endpoint_name") or e.get("host_name"),
        ip_address=first(e.get("ip")),
        mac_address=first(e.get("mac_address")),
        os_name=e.get("os_version") or e.get("os_type"),
        agent_status=_ENDPOINT_STATUS.get(status, status or None),
        # AGENT_ISOLATED, or a pending lift (still isolated until it completes)
        isolated=iso in ("AGENT_ISOLATED", "AGENT_PENDING_ISOLATION_CANCELLATION") if iso else None,
        last_seen=parse_ts(e["last_seen"]) if e.get("last_seen") else None,
        raw=e,
    )


def _alert_to_event(a: Dict[str, Any]) -> SecurityEvent:
    name = a.get("name")
    desc = a.get("description")
    return SecurityEvent(
        source_event_id=str(a.get("alert_id")),
        timestamp=parse_ts(a.get("detection_timestamp") or a.get("creation_time")),
        severity=sev_word(a.get("severity")),
        rule_name=name or a.get("category") or "cortex_xdr_alert",
        cve_ids=find_cves(name, desc),
        affected_host=a.get("host_name"),
        affected_ip=first(a.get("host_ip")),
        message=desc or a.get("action_pretty"),
        raw=a,
    )


META = ProviderMeta(
    provider="cortex_xdr",
    label="Palo Alto Cortex XDR",
    category="edr",
    description="Pull alerts and the endpoint inventory (agent connection, isolation) from Palo Alto Networks Cortex XDR. High-severity alerts on hosts in the asset register surface as active-threat signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="API URL", kind="url", is_credential=False,
                      placeholder="https://api-<tenant>.xdr.<region>.paloaltonetworks.com",
                      help_text="Settings → Configurations → API Keys → Copy API URL."),
        ProviderField(key="api_key_id", label="API key ID", kind="text"),
        ProviderField(key="api_key", label="API key", kind="password"),
        ProviderField(key="key_type", label="Key security level", kind="select", required=False,
                      is_credential=False,
                      options=[{"value": "advanced", "label": "Advanced"},
                               {"value": "standard", "label": "Standard"}]),
    ],
    adapter_cls=CortexXdrAdapter,
    docs_url="https://docs-cortex.paloaltonetworks.com/r/Cortex-XDR-REST-API/Get-all-Alerts",
)
