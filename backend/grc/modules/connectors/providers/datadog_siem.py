"""Datadog Cloud SIEM adapter — SIEM inbound.

Pulls security signals through the Security Monitoring API:

    POST https://api.{site}/api/v2/security_monitoring/signals/search
         {"filter": {"from", "to", "query"}, "page": {"limit", "cursor"}, "sort": "-timestamp"}

Pages follow `meta.page.after` (sent back as `page.cursor`) until no cursor is returned.
Auth: `DD-API-KEY` + `DD-APPLICATION-KEY` headers; the application key's user (or its
scopes) needs `security_monitoring_signals_read`.
Docs: https://docs.datadoghq.com/api/latest/security-monitoring/#get-a-list-of-security-signals

Device list: GET https://api.{site}/api/v1/hosts (start/count paging, at most 1000 a page),
the hosts seen in the last 7 days with their Agent metadata. Needs `hosts_read`.
Docs: https://docs.datadoghq.com/api/latest/hosts/#get-all-hosts
Optional per-host reads (Cloud Security Vulnerabilities; else noted on the sync):
  * GET /api/v2/security/sboms?filter[asset_type]=Host (`security_monitoring_findings_read`): each host's
    CycloneDX bill of materials -> its installed packages;
  * GET /api/v2/security/vulnerabilities?filter[asset.type]=Host&filter[asset.name]=<host> (`appsec_vm_read`;
    marked deprecated by Datadog, still served): the host's open / in-progress CVEs -> the vulnerability register.
Both page through links.next. Host retention is 7 days on Datadog's side (the window below is that retention).
Docs: https://docs.datadoghq.com/api/latest/security-monitoring/#list-vulnerabilities and #list-assets-sboms
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._adapter_kit import same_origin
from ._common import find_cves, first, http_error, iso_z, parse_ts, require, sev_word, since_or_default

logger = logging.getLogger(__name__)

VENDOR = "Datadog"
SITES = ["datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com", "datadoghq.eu",
         "ap1.datadoghq.com", "ap2.datadoghq.com", "ddog-gov.com"]
_PAGE = 1000  # documented page[limit] maximum
_HOSTS_PAGE = 1000  # documented `count` maximum of GET /api/v1/hosts
_HOSTS_LOOKBACK = timedelta(days=7)  # host retention; the 3-hour default would hide hosts that stopped reporting


class DatadogSiemAdapter(SiemAdapter):
    provider = "datadog_siem"

    def _url(self, path: str = "/api/v2/security_monitoring/signals/search") -> str:
        site = (self.config.get("site") or "datadoghq.com").strip().lower()
        if site not in SITES:
            raise RuntimeError(f"Unknown Datadog site {site!r}")
        return f"https://api.{site}{path}"

    def _headers(self) -> Dict[str, str]:
        api_key, app_key = require(self.credentials, VENDOR, "api_key", "application_key")
        return {"DD-API-KEY": api_key, "DD-APPLICATION-KEY": app_key,
                "Accept": "application/json", "Content-Type": "application/json"}

    def _search(self, start: datetime, limit: int, cursor: Optional[str]) -> Dict[str, Any]:
        flt: Dict[str, Any] = {"from": iso_z(start), "to": iso_z(datetime.now(timezone.utc))}
        query = (self.config.get("query") or "").strip()
        if query:
            flt["query"] = query
        page: Dict[str, Any] = {"limit": limit}
        if cursor:
            page["cursor"] = cursor
        resp = requests.post(self._url(), headers=self._headers(), verify=self.verify_ssl, timeout=60,
                             json={"filter": flt, "page": page, "sort": "-timestamp"})
        if resp.status_code != 200:
            raise http_error(f"{VENDOR} signals search", resp)
        return resp.json() or {}

    def test_connection(self) -> ConnectionTestResult:
        try:
            self._search(datetime.now(timezone.utc) - timedelta(hours=1), 1, None)
            return ConnectionTestResult(success=True, message="Connected to Datadog Cloud SIEM.")
        except Exception as exc:
            logger.warning("Datadog test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        start, limit = since_or_default(since), max(1, limit)
        rows: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        while len(rows) < limit:
            body = self._search(start, min(_PAGE, limit - len(rows)), cursor)
            batch = [d for d in body.get("data") or [] if isinstance(d, dict)]
            rows.extend(batch)
            cursor = ((body.get("meta") or {}).get("page") or {}).get("after")
            if not batch or not cursor:
                break
        return [_signal_to_event(r) for r in rows[:limit]]

    devices_optional = True  # needs hosts_read; the signals still sync without it

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        since = int((datetime.now(timezone.utc) - _HOSTS_LOOKBACK).timestamp())
        hosts: List[Dict[str, Any]] = []
        while len(hosts) < limit:
            count = min(_HOSTS_PAGE, limit - len(hosts))
            resp = requests.get(self._url("/api/v1/hosts"), headers=self._headers(), verify=self.verify_ssl,
                                timeout=60, params={"start": len(hosts), "count": count, "from": since,
                                                    "include_hosts_metadata": "true",  # the full host record
                                                    "include_muted_hosts_data": "true"})
            if resp.status_code != 200:
                raise http_error(f"{VENDOR} hosts", resp)
            batch = [h for h in (resp.json() or {}).get("host_list") or [] if isinstance(h, dict)]
            hosts.extend(batch)
            if len(batch) < count:
                break
        devices = [_host_to_device(h) for h in hosts[:limit]]
        self._extra_reads(devices)
        return devices

    def _linked(self, path: str, params: Dict[str, Any], limit: int, what: str) -> List[Dict[str, Any]]:
        """Every page of a v2 security list, following links.next (same Datadog site only)."""
        url: Optional[str] = self._url(path)
        out: List[Dict[str, Any]] = []
        while url and len(out) < limit:
            resp = rep.with_retry(lambda u=url, p=params: requests.get(u, headers=self._headers(), params=p,
                                                                      verify=self.verify_ssl, timeout=60))
            if resp.status_code != 200:
                raise http_error(f"{VENDOR} {what}", resp)
            body = resp.json() or {}
            out.extend(d for d in body.get("data") or [] if isinstance(d, dict))
            nxt = (body.get("links") or {}).get("next")
            url, params = (nxt, None) if nxt and same_origin(nxt, self._url("/")) else (None, None)
        return out[:limit]

    def _extra_reads(self, devices: List[EndpointDevice]) -> None:
        rep.start(self)
        names = {str(d.host_name or "").lower(): d.device_id for d in devices if d.host_name}
        boms = rep.optional_report(self, "host SBOMs", lambda: self._linked(
            "/api/v2/security/sboms", {"filter[asset_type]": "Host"}, SYNC_LIMITS["devices"], "SBOMs"))
        by_host: Dict[str, List[Dict[str, Any]]] = {}
        for b in boms or []:
            dev = names.get(_bom_host(b).lower())
            if dev is None:
                self.unmatched["host SBOMs"] = self.unmatched.get("host SBOMs", 0) + 1
            else:
                by_host[dev] = _bom_components(b)
        vulns = rep.optional_report(self, "vulnerabilities", lambda: self._host_vulns(devices), kind="vulns",
                                    empty_is_unknown=False)
        by_dev = rep.group(vulns, lambda r: r.get("_device"))
        complete = not rep.truncated(self, "vulnerabilities")
        for d in devices:
            _attach(d, by_host.get(d.device_id) if boms is not None else None,
                    by_dev.get(d.device_id, []) if vulns is not None else None, complete)

    def _host_vulns(self, devices: List[EndpointDevice]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for d in devices:
            if not d.host_name:
                continue
            out += [{**v, "_device": d.device_id} for v in self._linked(
                "/api/v2/security/vulnerabilities", {"filter[asset.type]": "Host", "filter[asset.name]": d.host_name},
                SYNC_LIMITS["vulns"] - len(out), "vulnerabilities")]
            if len(out) >= SYNC_LIMITS["vulns"]:
                break
        return out


_OPEN = {"open", "inprogress"}  # Muted is an analyst decision; Remediated / AutoClosed are gone


def _bom_host(b: Dict[str, Any]) -> str:
    a = b.get("attributes") or {}
    return str(a.get("asset_name") or ((((a.get("bom") or {}).get("metadata") or {}).get("component") or {})
                                      .get("name")) or b.get("id") or "")


def _bom_components(b: Dict[str, Any]) -> List[Dict[str, Any]]:
    comps = (((b.get("attributes") or {}).get("bom") or {}).get("components")) or []
    return [rep.program(c.get("name"), c.get("version"), (c.get("supplier") or {}).get("name"), "datadog_siem",
                        purl=c.get("purl"), type=c.get("type")) for c in comps if isinstance(c, dict) and c.get("name")]


def _attach(d: EndpointDevice, software: Optional[List[Dict[str, Any]]], vulns: Optional[List[Dict[str, Any]]],
            complete: bool) -> None:
    if software is not None:
        d.software = software
        d.raw["sbom_packages"] = len(software)
    if vulns is not None:
        rows = []
        for v in vulns:
            a = v.get("attributes") or {}
            if str(a.get("status") or "").lower().replace(" ", "") not in _OPEN:
                continue
            base, lib, risks = (a.get("cvss") or {}).get("base") or {}, a.get("library") or {}, a.get("risks") or {}
            rows += [rep.cve(c, software=lib.get("name"), version=lib.get("version"), severity=base.get("severity"),
                             cvss=base.get("score"),
                             exploitability="exploit available" if risks.get("exploit_available") else None,
                             fix="fix available" if a.get("fix_available") else None,
                             first_seen=a.get("first_detection")) for c in a.get("cve_list") or []]
        d.vulnerabilities, d.vulnerabilities_complete = rows, complete
        d.raw["vulnerabilities"] = {**(rep.cve_summary(rows) or {}), "cves": sorted({r["cve"] for r in rows}),
                                    "exploit_available": sum(1 for r in rows if r["exploitability"])}


def _host_to_device(h: Dict[str, Any]) -> EndpointDevice:
    meta = h.get("meta") if isinstance(h.get("meta"), dict) else {}
    try:  # gohai = the Agent's system facts as a JSON string (network.ipaddress / macaddress)
        net = json.loads(meta.get("gohai") or "{}").get("network") or {}
    except (TypeError, ValueError, AttributeError):
        net = {}
    os_parts = [x for x in (meta.get("winV") or meta.get("nixV") or []) if isinstance(x, str) and x]
    seen = h.get("last_reported_time")
    return EndpointDevice(
        # `name` is Datadog's canonical host name; `host_name` can be the cloud instance id
        device_id=str(h.get("id") or h.get("name")), host_name=h.get("name") or h.get("host_name"),
        ip_address=net.get("ipaddress") or None, mac_address=net.get("macaddress") or None,
        os_name=" ".join(os_parts) or None,
        agent_status={True: "online", False: "offline"}.get(h.get("up")),
        last_seen=parse_ts(seen) if seen else None,
        raw={**h, "last_reported": parse_ts(seen).isoformat() if seen else None})  # epoch seconds as a date


def _tag(tags: List[Any], key: str) -> Optional[str]:
    for t in tags:
        if isinstance(t, str) and t.startswith(f"{key}:"):
            return t.split(":", 1)[1]
    return None


def _signal_to_event(sig: Dict[str, Any]) -> SecurityEvent:
    attrs = sig.get("attributes") or {}
    custom = attrs.get("custom") or attrs.get("attributes") or {}  # schema name `custom`; some payloads nest `attributes`
    tags = attrs.get("tags") or []
    rule = ((custom.get("workflow") or {}).get("rule") or {}).get("name")
    title = custom.get("title") or rule or attrs.get("message")
    usr = custom.get("usr") or {}
    return SecurityEvent(
        source_event_id=str(sig.get("id")),
        timestamp=parse_ts(attrs.get("timestamp")),
        severity=sev_word(custom.get("status") or _tag(tags, "status")),
        rule_name=title or "datadog_signal",
        cve_ids=find_cves(title, attrs.get("message"), tags),
        affected_host=first(custom.get("host") or _tag(tags, "host")),
        affected_ip=first(((custom.get("network") or {}).get("client") or {}).get("ip")),
        user=(usr.get("email") or usr.get("name") or usr.get("id")) if isinstance(usr, dict) else None,
        message=attrs.get("message"),
        raw=sig,
    )


META = ProviderMeta(
    provider="datadog_siem",
    label="Datadog Cloud SIEM",
    category="siem",
    description="Pull Datadog Cloud SIEM security signals. CVE-tagged and high-severity signals surface as active-exploitation signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="site", label="Datadog site", kind="select", is_credential=False,
                      options=[{"value": s, "label": s} for s in SITES],
                      help_text="The site your organisation is on (the host you sign in to, without app.)."),
        ProviderField(key="api_key", label="API key", kind="password",
                      help_text="Organization Settings → API Keys."),
        ProviderField(key="application_key", label="Application key", kind="password",
                      help_text="Organization Settings → Application Keys. Needs security_monitoring_signals_read (and hosts_read for the host list)."),
        ProviderField(key="query", label="Signal query", kind="text", required=False, is_credential=False,
                      placeholder="status:(high OR critical)",
                      help_text="Optional Datadog search query to narrow the signals pulled."),
    ],
    adapter_cls=DatadogSiemAdapter,
    docs_url="https://docs.datadoghq.com/api/latest/security-monitoring/#get-a-list-of-security-signals",
)
