"""Trend Micro Vision One adapter — EDR inbound.

Pulls Workbench alerts through the Vision One v3.0 API:

    GET {region_base}/v3.0/workbench/alerts?startDateTime=..&endDateTime=..

Auth: a Vision One API key (Administration → API Keys) sent as a bearer
token; the role needs "Workbench → View" (and "Endpoint Inventory → View" for
devices). Results page via `nextLink` (followed on the configured host only).
Devices: GET {region_base}/v3.0/endpointSecurity/endpoints (top, nextLink) with
edrSensor.connectivity / lastConnectedDateTime and isolationStatus, then
GET /v3.0/endpointSecurity/endpoints/{agentGuid} per endpoint for what only the details carry: interfaces[]
(the only MAC source), os{}, description, recommendedActions, eppAgent engines / features / patterns.
Optional Cyber Risk Exposure Management reads (need CREM credits and the role permission
"Dashboards & Reports > Reports > Configure and download > View"; else noted on the sync):
  * GET /v3.0/asrm/vulnerableDevices (top 200, nextLink): each device's CVE records -> the vulnerability
    register (matched to the endpoint by device name, else IP) + counts;
  * GET /v3.0/asrm/highRiskDevices (top 1000): the device risk score;
  * GET /v3.0/asrm/attackSurfaceLocalApps (top 1000) + /{id}/devices: the installed applications per device.
Reference: the public OpenAPI spec https://automation.trendmicro.com/sp-api-open-v3.0.json. Rate limits are
counted per 60 s and not published; a 429 is retried after Retry-After.
Regional bases: api.xdr.trendmicro.com (US), api.eu.xdr.trendmicro.com,
api.in.xdr.trendmicro.com, api.sg.xdr.trendmicro.com, api.au.xdr.trendmicro.com,
api.xdr.trendmicro.co.jp, api.mea.xdr.trendmicro.com.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter, agent_status_from_last_seen
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._adapter_kit import same_origin
from ._common import find_cves, first, http_error, iso_z, parse_ts, sev_word, since_or_default

logger = logging.getLogger(__name__)

_DEFAULT_BASE = "https://api.xdr.trendmicro.com"
_DEVICE_TOP = 1000  # documented maximum `top` of the endpoint list
_CREM_TOP = 200     # documented maximum `top` of asrm/vulnerableDevices
_APPS_TOP = 1000    # documented maximum `top` of asrm/highRiskDevices and attackSurfaceLocalApps
_CVE_CLOSED = {"closed", "mitigated"}
# shortcut: device app lists are only written by a sync that reads every app's /devices within this time (a partial
# pass would shorten lists); past it the assets keep their lists. Keep app rows between syncs if a tenant outgrows it.
_APPS_SECONDS = 3 * rep.ITEM_SECONDS


class TrendVisionOneAdapter(SiemAdapter):
    provider = "trend_vision_one"

    def _base(self) -> str:
        return self.console_url or _DEFAULT_BASE

    def _headers(self) -> Dict[str, str]:
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError("Trend Vision One is missing api_token")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = requests.get(f"{self._base()}/v3.0/healthcheck/connectivity",
                                headers=self._headers(), verify=self.verify_ssl, timeout=20)
            if resp.status_code == 200:
                return ConnectionTestResult(success=True, message="Connected to Trend Vision One.")
            return ConnectionTestResult(success=False, message=str(http_error("Trend Vision One", resp)))
        except Exception as exc:
            logger.warning("Trend Vision One test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        url: Optional[str] = f"{self._base()}/v3.0/workbench/alerts"
        params: Optional[Dict[str, Any]] = {
            "startDateTime": iso_z(since_or_default(since)),
            "endDateTime": iso_z(datetime.now(timezone.utc)),
            "dateTimeTarget": "createdDateTime",
            "orderBy": "createdDateTime desc",
        }
        return [_alert_to_event(a) for a in self._items(url, params, limit, "workbench alerts")]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        rows = self._items(f"{self._base()}/v3.0/endpointSecurity/endpoints", {"top": _DEVICE_TOP}, limit,
                           "endpoint list")
        rep.start(self)
        devices = [_endpoint_to_device(e) for e in self._with_details(rows)]
        for d in devices:  # details read on a later sync: the asset keeps the detail fields it holds
            d.partial = d.device_id not in self._details_read
        self._crem(devices)
        return devices

    def _with_details(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Each row merged with its endpoint details (a 429 waits and retries), for a bounded share of the
        endpoints per sync (the rest on the next ones; self._details_read = the agentGuids read); a refused call
        (no role, API error) stops further detail calls, so the remaining rows keep the list record only."""
        rot = rep.rotation(self, "endpoint details", rows, key=lambda e: e.get("agentGuid"))
        details: Dict[str, Dict[str, Any]] = {}
        refused = False
        for e in rot:
            detail = self._details(e.get("agentGuid"))
            if detail is None:
                refused = True
                break
            details[str(e.get("agentGuid"))] = detail
        self._details_read = set(details)
        rep.finish(self, rot)
        if refused:
            self.read_notes["endpoint details"] = (f"stopped after {len(details)} of {len(rows)}: the API refused "
                                                   "endpoint details; the assets keep the detail fields they hold")
        return [_merge(details.get(str(e.get("agentGuid"))) or {}, e) for e in rows]

    # ─── Cyber Risk Exposure Management (optional) ───────────────────

    def _crem(self, devices: List[EndpointDevice]) -> None:
        base = f"{self._base()}/v3.0/asrm"
        def unique(pairs) -> Dict[str, Any]:  # a name / IP two devices share (NAT, VDI, DHCP) matches neither
            seen: Dict[str, Any] = {}
            for k, v in pairs:
                seen[k] = None if k in seen and seen[k] != v else v
            return {k: v for k, v in seen.items() if v is not None}
        names = unique((str(d.host_name).lower(), d.device_id) for d in devices if d.host_name)
        ips = unique((str(d.ip_address), d.device_id) for d in devices if d.ip_address)

        def match(name: Any, addrs: Any) -> Any:
            hit = names.get(str(name or "").lower()) or names.get(str(name or "").lower().split(".")[0])
            return hit or next((ips[a] for a in (addrs if isinstance(addrs, list) else [addrs]) if a in ips), None)

        vuln = rep.optional_report(self, "vulnerable devices", lambda: self._items(
            f"{base}/vulnerableDevices", {"top": _CREM_TOP}, SYNC_LIMITS["devices"], "vulnerable devices"),
            empty_is_unknown=False)
        risky = rep.optional_report(self, "high-risk devices", lambda: self._items(
            f"{base}/highRiskDevices", {"top": _APPS_TOP}, SYNC_LIMITS["devices"], "high-risk devices"),
            empty_is_unknown=False)
        self._apps_cut = None
        apps = rep.optional_report(self, "local applications", lambda: self._local_apps(base), kind="software")
        if self._apps_cut:
            self.read_notes["local applications"] = self._apps_cut
        unmatched: Dict[str, int] = {}

        def by_device(rows: Optional[List[Dict[str, Any]]], what: str, name_key: str, ip_key: str) -> Dict[str, Any]:
            out: Dict[str, List[Dict[str, Any]]] = {}
            for r in rows or []:
                dev = match(r.get(name_key), r.get(ip_key))
                if dev is None:
                    unmatched[what] = unmatched.get(what, 0) + 1
                else:
                    out.setdefault(dev, []).append(r)
            return out
        cves = by_device(vuln, "vulnerable devices", "deviceName", "ip")
        scores = by_device(risky, "high-risk devices", "deviceName", "ip")
        progs = by_device(apps, "local applications", "name", "ipAddresses")
        self.unmatched.update(unmatched)
        cut_apps = rep.truncated(self, "local applications") or bool(self._apps_cut)
        # cut off, or a row we could not place (its device may be one of ours): never read as "fixed"
        cut_vulns = vuln is not None and (len(vuln) >= SYNC_LIMITS["devices"] or bool(unmatched.get("vulnerable devices")))
        if cut_vulns:
            self.read_notes["vulnerable devices"] = "truncated"
        for d in devices:
            _attach(d, [c for row in cves.get(d.device_id, []) for c in row.get("cveRecords") or []]
                    if vuln is not None else None,
                    (scores.get(d.device_id) or [None])[0], None if cut_apps or apps is None else progs.get(d.device_id))
            d.vulnerabilities_complete = not cut_vulns  # a cut-off list never closes the CVEs it did not reach
            d.partial = d.partial or bool(self._apps_cut)  # the app count read earlier stays on the asset

    def _local_apps(self, base: str) -> List[Dict[str, Any]]:
        """attackSurfaceLocalApps lists apps, not devices: each app's /devices rows, tagged with the app."""
        out: List[Dict[str, Any]] = []
        apps = self._items(f"{base}/attackSurfaceLocalApps", {"top": _APPS_TOP}, SYNC_LIMITS["software"],
                           "local applications")
        deadline = time.monotonic() + _APPS_SECONDS
        for n, app in enumerate(apps):
            if n and time.monotonic() >= deadline:
                self._apps_cut = (f"cut short: the devices of {n} of {len(apps)} applications were read in this sync's "
                                  "time; the assets keep their software lists")
                break
            for dev in self._items(f"{base}/attackSurfaceLocalApps/{quote(str(app.get('id')), safe='')}/devices",
                                   None, SYNC_LIMITS["software"], "local application devices"):
                out.append({**dev, "_app": app})
            if len(out) >= SYNC_LIMITS["software"]:
                break
        return out[:SYNC_LIMITS["software"]]

    def _details(self, guid: Any) -> Optional[Dict[str, Any]]:
        """GET /v3.0/endpointSecurity/endpoints/{agentGuid} (Endpoint Inventory view); None stops further
        detail calls for this sync (no role / API error), so a bad key never costs one call per endpoint."""
        # https://automation.trendmicro.com/xdr/api-v3/#tag/Endpoint-Security/paths/~1v3.0~1endpointSecurity~1endpoints~1%7BendpointId%7D/get
        if not guid:
            return {}
        try:
            resp = rep.with_retry(lambda: requests.get(
                f"{self._base()}/v3.0/endpointSecurity/endpoints/{quote(str(guid), safe='')}",
                headers=self._headers(), verify=self.verify_ssl, timeout=60))
        except Exception as exc:  # noqa: BLE001 - the list record is still written
            logger.warning("Trend Vision One endpoint details failed: %s", exc)
            return None
        if resp.status_code != 200:
            logger.warning("Trend Vision One endpoint details returned %s; using list records only", resp.status_code)
            return None
        try:
            body = resp.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else {}

    def _items(self, url: Optional[str], params: Optional[Dict[str, Any]], limit: int,
               action: str) -> List[Dict[str, Any]]:
        """Follow nextLink (it carries the query) on the same host only, so the key never leaves."""
        base, items = self._base(), []
        while url and len(items) < limit:
            resp = rep.with_retry(lambda: requests.get(url, headers=self._headers(), params=params,
                                                       verify=self.verify_ssl, timeout=60))
            if resp.status_code != 200:
                raise http_error(f"Trend Vision One {action}", resp)
            body = resp.json() or {}
            items.extend(body.get("items") or [])
            nxt = body.get("nextLink")
            url, params = (nxt if nxt and same_origin(nxt, base) else None), None
        return items[:limit]


def _attach(d: EndpointDevice, cve_records: Optional[List[Dict[str, Any]]], risky: Optional[Dict[str, Any]],
            apps: Optional[List[Dict[str, Any]]]) -> None:
    """The CREM reads onto the device: its own record (Vision One page) + the agent's shapes."""
    if cve_records is not None:
        open_ = [c for c in cve_records if str(c.get("mitigationStatus") or "").lower() not in _CVE_CLOSED]
        d.vulnerabilities = [_crem_cve(c) for c in open_]
        d.raw["crem"] = {**(rep.cve_summary(d.vulnerabilities) or {}),
                         "exploit_attempts": sum(int(c.get("exploitAttemptCount") or 0) for c in open_),
                         "high_exploit_activity": sum(1 for c in open_ if str(c.get("globalExploitActivityLevel") or "").lower() == "high"),
                         "cves": sorted({c["cve"] for c in d.vulnerabilities if c["cve"]})}
    if risky:
        d.raw.setdefault("crem", {})["risk_score"] = risky.get("riskScore")
    if apps is not None:
        d.software = [rep.program(a["_app"].get("name"), a["_app"].get("version"), a["_app"].get("vendor"),
                                  "trend_vision_one", install_date=a.get("installedDateTime"),
                                  path=a.get("installedFilePath")) for a in apps if (a.get("_app") or {}).get("name")]
        d.raw.setdefault("crem", {})["applications"] = len(d.software)


def _crem_cve(c: Dict[str, Any]) -> Dict[str, Any]:
    kbs = ((c.get("mitigationOption") or {}).get("windowsRemediations") or {}).get("minimalKbs") or []
    fix = ", ".join(str(k.get("kbId")) for k in kbs if isinstance(k, dict) and k.get("kbId")) or None
    comps = c.get("affectedComponents") or []
    return rep.cve(c.get("id"), software=", ".join(str(x) for x in comps[:3]), cvss=c.get("cvssScore"),
                   severity=c.get("eventRiskLevel"), exploitability=c.get("globalExploitActivityLevel"), fix=fix,
                   first_seen=c.get("publishedDateTime"))


def _merge(detail: Dict[str, Any], listed: Dict[str, Any]) -> Dict[str, Any]:
    """Details + list record; the list wins on a clash, nested objects (eppAgent, edrSensor) merged one level."""
    out = dict(detail)
    for k, v in listed.items():
        out[k] = {**out[k], **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _endpoint_to_device(e: Dict[str, Any]) -> EndpointDevice:
    sensor = e.get("edrSensor") or {}
    agent = e.get("eppAgent") or {}
    seen_raw = sensor.get("lastConnectedDateTime") or agent.get("lastConnectedDateTime")
    seen = parse_ts(seen_raw) if seen_raw else None
    conn = str(sensor.get("connectivity") or "").lower()
    iso = str(e.get("isolationStatus") or "").lower()
    return EndpointDevice(
        device_id=str(e.get("agentGuid")),
        host_name=e.get("endpointName"),
        ip_address=e.get("lastUsedIp") or first(e.get("ipAddresses")),
        mac_address=next((n.get("macAddress") for n in e.get("interfaces") or []
                          if isinstance(n, dict) and n.get("macAddress")), None),
        serial_number=e.get("serialNumber"),
        os_name=e.get("osName") or (e["os"].get("name") if isinstance(e.get("os"), dict) else None),
        agent_status=("online" if conn == "connected" else "disconnected") if conn else agent_status_from_last_seen(seen),
        isolated=(iso in ("on", "isolated")) if iso else None,
        last_seen=seen,
        raw=e,
    )


def _first_host(alert: Dict[str, Any]) -> Dict[str, Any]:
    for ent in (alert.get("impactScope") or {}).get("entities") or []:
        if ent.get("entityType") == "host" and isinstance(ent.get("entityValue"), dict):
            return ent["entityValue"]
    return {}


def _alert_to_event(a: Dict[str, Any]) -> SecurityEvent:
    host = _first_host(a)
    model = a.get("model")
    return SecurityEvent(
        source_event_id=str(a.get("id")),
        timestamp=parse_ts(a.get("createdDateTime")),
        severity=sev_word(a.get("severity")),
        rule_name=model or "vision_one_alert",
        cve_ids=find_cves(model, a.get("description"), a.get("matchedRules")),
        affected_host=host.get("name"),
        affected_ip=first(host.get("ips")),
        message=a.get("description"),
        raw=a,
    )


META = ProviderMeta(
    provider="trend_vision_one",
    label="Trend Micro Vision One",
    category="edr",
    description="Pull Workbench alerts and the endpoint inventory (sensor connectivity, isolation) from Trend Micro Vision One (XDR). High-severity alerts on hosts in the asset register surface as active-threat signals.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Regional API base URL", kind="url", required=False,
                      is_credential=False, placeholder=_DEFAULT_BASE,
                      help_text="US default. EU https://api.eu.xdr.trendmicro.com, IN/SG/AU/JP/MEA have their own hosts."),
        ProviderField(key="api_token", label="API key", kind="password",
                      help_text="Administration → API Keys. Role needs Workbench view and Endpoint Inventory view."),
    ],
    adapter_cls=TrendVisionOneAdapter,
    docs_url="https://automation.trendmicro.com/xdr/api-v3/",
)
