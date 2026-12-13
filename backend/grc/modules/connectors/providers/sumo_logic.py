"""Sumo Logic adapter — SIEM inbound.

Runs a log search through the Search Job API and maps each message to a
SecurityEvent:

    POST   /api/v1/search/jobs                      create job
    GET    /api/v1/search/jobs/{id}                 poll until DONE GATHERING RESULTS
    GET    /api/v1/search/jobs/{id}/messages        read results (offset/limit pages)
    DELETE /api/v1/search/jobs/{id}                 free the job

The Search Job API is cookie-bound, so every call goes through one
`requests.Session`. Auth: Access ID + Access Key (HTTP basic). The default
query reads Cloud SIEM signals (`_index=sec_signal`); override it per tenant.

Device list: the Installed Collectors, GET /api/v1/collectors?filter=installed (offset/limit
pages), each one a host with its OS, collector version and heartbeat (`alive` turns false
after 30 minutes without one). Needs the Manage or View Collectors capability.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import (find_cves, http_error, iso_z, parse_ts, require, sev_from_score,
                      sev_word, since_or_default)

logger = logging.getLogger(__name__)

_DEFAULT_QUERY = "_index=sec_signal"
_POLL_SECONDS = 2
_MAX_WAIT_SECONDS = 120
_DONE = "DONE GATHERING RESULTS"
_FAILED = ("CANCELLED", "FORCE PAUSED")
_PAGE = 10000  # documented per-request maximum for /messages
_JOB_MAX = 100_000  # documented ceiling of messages one search job returns (the sync limit is lower)


class SumoLogicAdapter(SiemAdapter):
    provider = "sumo_logic"

    def _session(self) -> requests.Session:
        access_id, access_key = require(self.credentials, "Sumo Logic", "access_id", "access_key")
        s = requests.Session()
        s.auth = (access_id, access_key)
        s.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
        s.verify = self.verify_ssl
        return s

    def _run_job(self, s: requests.Session, query: str, start: datetime, limit: int) -> List[Dict[str, Any]]:
        base = f"{self.console_url}/api/v1/search/jobs"
        resp = s.post(base, json={"query": query, "from": iso_z(start),
                                  "to": iso_z(datetime.now(timezone.utc)), "timeZone": "UTC"}, timeout=30)
        if resp.status_code not in (200, 202):
            raise http_error("Sumo Logic search job", resp)
        job = (resp.json() or {}).get("id")
        if not job:
            raise RuntimeError("Sumo Logic search job response had no id")
        try:
            deadline = time.time() + _MAX_WAIT_SECONDS
            while True:
                st = s.get(f"{base}/{job}", timeout=30)
                if st.status_code != 200:
                    raise http_error("Sumo Logic search job status", st)
                status = st.json() or {}
                state = status.get("state")
                if state == _DONE:
                    break
                if state in _FAILED:
                    raise RuntimeError(f"Sumo Logic search job ended in state {state}")
                if time.time() > deadline:
                    raise RuntimeError("Sumo Logic search job timed out")
                time.sleep(_POLL_SECONDS)
            try:
                total = min(limit, int(status.get("messageCount")))
            except (TypeError, ValueError):
                total = limit
            rows: List[Dict[str, Any]] = []
            while len(rows) < total:  # offset/limit paging, at most _PAGE per request
                count = min(_PAGE, total - len(rows))
                msgs = s.get(f"{base}/{job}/messages", params={"offset": len(rows), "limit": count}, timeout=60)
                if msgs.status_code != 200:
                    raise http_error("Sumo Logic search messages", msgs)
                batch = [m.get("map") or {} for m in (msgs.json() or {}).get("messages") or []]
                rows.extend(batch)
                if len(batch) < count:
                    break
            return rows
        finally:
            try:
                s.delete(f"{base}/{job}", timeout=15)
            except Exception:  # noqa: BLE001 — jobs expire on their own
                logger.debug("Sumo Logic job delete failed")

    def test_connection(self) -> ConnectionTestResult:
        # A one-minute search proves both the key and the search capability.
        try:
            self._run_job(self._session(), "_index=sumologic_volume | limit 1",
                          datetime.now(timezone.utc) - timedelta(minutes=1), 1)
            return ConnectionTestResult(success=True, message="Connected to Sumo Logic (search job ran).")
        except Exception as exc:
            logger.warning("Sumo Logic test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        query = self.config.get("query") or _DEFAULT_QUERY
        rows = self._run_job(self._session(), query, since_or_default(since), max(1, min(limit, _JOB_MAX)))
        return [_row_to_event(r) for r in rows]

    devices_optional = True  # needs the View Collectors capability; the search still syncs without it

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        s = self._session()
        collectors: List[Dict[str, Any]] = []
        while len(collectors) < limit:
            count = min(_COLLECTOR_PAGE, limit - len(collectors))
            resp = s.get(f"{self.console_url}/api/v1/collectors", timeout=60,
                         params={"filter": "installed", "limit": count, "offset": len(collectors)})
            if resp.status_code != 200:
                raise http_error("Sumo Logic collectors", resp)
            batch = [c for c in (resp.json() or {}).get("collectors") or [] if isinstance(c, dict)]
            collectors.extend(batch)
            if len(batch) < count:
                break
        rep.start(self)
        self.read_notes["installed software / CVEs"] = "not offered: collectors carry no host inventory"
        return [_collector_to_device(c) for c in collectors[:limit]]


_COLLECTOR_PAGE = 1000  # the documented default `limit`


def _collector_to_device(c: Dict[str, Any]) -> EndpointDevice:
    seen = c.get("lastSeenAlive")
    return EndpointDevice(
        device_id=str(c.get("id")), host_name=c.get("hostName") or c.get("name"),
        os_name=" ".join(str(x) for x in (c.get("osName"), c.get("osVersion")) if x) or None,
        agent_status={True: "online", False: "offline"}.get(c.get("alive")),
        last_seen=parse_ts(seen) if seen else None,
        raw={**c, "last_seen_alive": parse_ts(seen).isoformat() if seen else None})  # epoch ms as a date


def _row_to_event(row: Dict[str, Any]) -> SecurityEvent:
    sev = row.get("severity")
    severity = (sev_from_score(sev, ((9, "critical"), (7, "high"), (4, "medium"), (1, "low")))
                if str(sev or "").replace(".", "", 1).isdigit() else sev_word(sev))
    name = row.get("name") or row.get("rule_name") or row.get("_sourcecategory")
    raw_text = row.get("_raw") or row.get("description")
    return SecurityEvent(
        source_event_id=str(row.get("_messageid") or row.get("id") or row.get("_messagetime")),
        timestamp=parse_ts(row.get("_messagetime") or row.get("timestamp")),
        severity=severity,
        rule_name=name or "sumo_event",
        cve_ids=find_cves(row.get("cve"), name, raw_text),
        affected_host=row.get("entity") or row.get("host") or row.get("_sourcehost"),
        affected_ip=row.get("src_ip") or row.get("srcdevice_ip"),  # the source address, never the destination
        user=row.get("user") or row.get("src_user"),
        message=raw_text,
        raw=row,
    )


META = ProviderMeta(
    provider="sumo_logic",
    label="Sumo Logic",
    category="siem",
    description="Run a Sumo Logic search (default: Cloud SIEM signals) and ingest the results. CVE-tagged and high-severity signals surface as active-exploitation signals.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="API endpoint", kind="url", is_credential=False,
                      placeholder="https://api.us2.sumologic.com",
                      help_text="Deployment API endpoint (api.sumologic.com, api.us2…, api.eu…, api.au…)."),
        ProviderField(key="access_id", label="Access ID", kind="text"),
        ProviderField(key="access_key", label="Access Key", kind="password"),
        ProviderField(key="query", label="Search query", kind="textarea", required=False,
                      is_credential=False, placeholder=_DEFAULT_QUERY,
                      help_text="Each result message becomes one event. Fields read: name, severity, entity/host, src_ip, cve, _raw."),
    ],
    adapter_cls=SumoLogicAdapter,
    docs_url="https://help.sumologic.com/docs/api/search-job/",
)
