"""CrowdStrike Falcon adapter — EDR inbound.

Pulls recent detections from the Falcon platform and maps them to
normalised SecurityEvents so active-endpoint-threat signals enrich vuln
priority, the same way the SIEM adapters do.

Auth: OAuth2 client-credentials. POST {base_url}/oauth2/token with a
form-encoded client_id / client_secret returns a bearer access_token
that expires in ~30 min; we cache it and refresh on expiry (or on a 401).

base_url is region-specific:
    US-1     https://api.crowdstrike.com         (default)
    US-2     https://api.us-2.crowdstrike.com
    EU-1     https://api.eu-1.crowdstrike.com
    US-GOV-1 https://api.laggar.gcw.crowdstrike.com

Alerts are a two-step pull: GET /alerts/queries/alerts/v2 returns a page of
alert composite ids, then POST /alerts/entities/alerts/v2 returns the full
alert objects. (The legacy /detects/* endpoints were decommissioned by
CrowdStrike in favour of the unified Alerts API, so this adapter uses v2.)

The API client (in the Falcon console) must have the **Alerts READ**
scope, otherwise the queries endpoint returns 403, and **Hosts READ** for the
device inventory (GET /devices/queries/devices-scroll/v1 + POST
/devices/entities/devices/v2: last_seen and containment status; GET
/devices/entities/online-state/v1: online / offline now).
Optional, read when the API client has the scope (else noted on the sync, the assets keep what they hold):
  * **Vulnerabilities READ** (Falcon Spotlight): GET /spotlight/combined/vulnerabilities/v1, every open /
    reopened vulnerability with its cve + remediation facets (`after` cursor, 5000 a page) -> the host's
    open CVEs (vulnerability register) and counts on the CrowdStrike section;
  * **Assets READ** (Falcon Discover / Exposure Management): GET /discover/combined/applications/v1 per batch
    of hosts (`after` cursor, 1000 a page) -> the host's installed applications.
Reference: developer.crowdstrike.com/api-reference/collections/{spotlight,discover,hosts}; FalconPy endpoint
modules (_spotlight_vulnerabilities.py, _discover.py, _hosts.py). Rate limits: 429 + X-Ratelimit-* headers,
retried after Retry-After.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter, agent_status_from_last_seen
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import find_cves

logger = logging.getLogger(__name__)

_DEFAULT_BASE_URL = "https://api.crowdstrike.com"
_TOKEN_SKEW_SECONDS = 60  # refresh a minute before the real expiry
_ALERT_PAGE = 1000     # alerts query page size
_ENTITY_BATCH = 1000   # composite ids per alert-entities POST
_DEVICE_PAGE = 5000    # devices-scroll page size and device-entities POST batch

# Falcon detection severity is a 0-100 int (max_severity) or a
# PatternSeverity string on newer schemas; map both to our bands.
_SEV_WORDS = {
    "critical": "critical",
    "high": "high",
    "medium": "medium",
    "low": "low",
    "informational": "info",
    "info": "info",
}


class CrowdStrikeAdapter(SiemAdapter):
    provider = "crowdstrike"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._token: Optional[str] = None
        self._token_expiry: float = 0.0  # epoch seconds

    # ─── base url + auth ────────────────────────────────────────────

    def _base_url(self) -> str:
        # console_url carries the region base URL; fall back to US-1.
        return self.console_url or _DEFAULT_BASE_URL

    def _get_token(self, *, force: bool = False) -> str:
        if not force and self._token and time.time() < self._token_expiry:
            return self._token

        client_id = self.credentials.get("client_id")
        client_secret = self.credentials.get("client_secret")
        if not client_id or not client_secret:
            raise RuntimeError("CrowdStrike credentials missing client_id / client_secret")

        resp = requests.post(
            f"{self._base_url()}/oauth2/token",
            data={"client_id": client_id, "client_secret": client_secret},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            verify=self.verify_ssl,
            timeout=20,
        )
        if resp.status_code != 201 and resp.status_code != 200:
            # Never echo the request body — it carries the client secret.
            raise RuntimeError(
                f"CrowdStrike OAuth token request failed ({resp.status_code}): "
                f"{resp.text[:200]}"
            )
        body = resp.json()
        token = body.get("access_token")
        if not token:
            raise RuntimeError("CrowdStrike OAuth response had no access_token")
        self._token = token
        self._token_expiry = time.time() + float(body.get("expires_in", 1800)) - _TOKEN_SKEW_SECONDS
        return token

    def _auth_headers(self, *, force_refresh: bool = False) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._get_token(force=force_refresh)}",
            "Accept": "application/json",
        }

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        """GET with a single token-refresh retry on 401."""
        url = f"{self._base_url()}{path}"
        resp = rep.with_retry(lambda: requests.get(url, headers=self._auth_headers(), params=params,
                                                   verify=self.verify_ssl, timeout=60))
        if resp.status_code == 401:
            resp = requests.get(url, headers=self._auth_headers(force_refresh=True),
                                params=params, verify=self.verify_ssl, timeout=60)
        return resp

    def _post(self, path: str, json_body: Dict[str, Any]) -> requests.Response:
        url = f"{self._base_url()}{path}"
        resp = rep.with_retry(lambda: requests.post(url, headers=self._auth_headers(), json=json_body,
                                                    verify=self.verify_ssl, timeout=60))
        if resp.status_code == 401:
            resp = requests.post(url, headers=self._auth_headers(force_refresh=True),
                                 json=json_body, verify=self.verify_ssl, timeout=60)
        return resp

    # ─── test_connection ────────────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        try:
            self._get_token(force=True)  # proves the OAuth creds work
        except Exception as exc:
            logger.exception("CrowdStrike token request failed")
            return ConnectionTestResult(success=False, message=str(exc))

        try:
            resp = self._get("/alerts/queries/alerts/v2", params={"limit": 1})
            if resp.status_code == 200:
                return ConnectionTestResult(
                    success=True,
                    message="Connected to CrowdStrike Falcon.",
                )
            if resp.status_code == 403:
                return ConnectionTestResult(
                    success=False,
                    message=("Authenticated, but the API client is missing the "
                             "Alerts READ scope (403). Add it in the Falcon "
                             "console under API Clients & Keys."),
                )
            return ConnectionTestResult(
                success=False,
                message=f"CrowdStrike /alerts/queries/alerts returned "
                        f"{resp.status_code}: {resp.text[:200]}",
            )
        except Exception as exc:
            logger.exception("CrowdStrike test_connection failed")
            return ConnectionTestResult(success=False, message=str(exc))

    # ─── fetch_events ───────────────────────────────────────────────

    def fetch_events(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[SecurityEvent]:
        params: Dict[str, Any] = {"limit": max(1, min(limit, _ALERT_PAGE)), "sort": "created_timestamp|desc"}
        if since:
            # FQL: created_timestamp is ISO-8601; last_sync_at is naive UTC.
            aware = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
            params["filter"] = f"created_timestamp:>'{aware.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}'"

        ids: List[str] = []
        while len(ids) < limit:  # offset paging; meta.pagination.total says when to stop
            q = self._get("/alerts/queries/alerts/v2", params={**params, "offset": len(ids)})
            if q.status_code != 200:
                raise RuntimeError(
                    f"CrowdStrike alerts query failed ({q.status_code}): {q.text[:300]}"
                )
            body = q.json() or {}
            page = body.get("resources") or []
            ids.extend(page)
            total = int(((body.get("meta") or {}).get("pagination") or {}).get("total") or 0)
            if not page or len(ids) >= total:
                break
        ids = ids[:limit]

        events: List[SecurityEvent] = []
        for i in range(0, len(ids), _ENTITY_BATCH):
            summaries = self._post("/alerts/entities/alerts/v2", {"composite_ids": ids[i:i + _ENTITY_BATCH]})
            if summaries.status_code != 200:
                raise RuntimeError(
                    f"CrowdStrike alert entities failed "
                    f"({summaries.status_code}): {summaries.text[:300]}"
                )
            for det in summaries.json().get("resources") or []:
                event = _detection_to_event(det)
                if event:
                    events.append(event)
        return events

    # ─── fetch_devices (Hosts API; needs the Hosts READ scope) ──────

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        ids: List[str] = []
        token: Optional[str] = None
        while len(ids) < limit:  # devices-scroll: meta.pagination.offset is an opaque scroll token
            params: Dict[str, Any] = {"limit": min(_DEVICE_PAGE, limit)}
            if token:
                params["offset"] = token
            resp = self._get("/devices/queries/devices-scroll/v1", params=params)
            if resp.status_code != 200:
                raise RuntimeError(f"CrowdStrike device query failed ({resp.status_code}): {resp.text[:300]}")
            body = resp.json() or {}
            page = body.get("resources") or []
            ids.extend(page)
            pag = (body.get("meta") or {}).get("pagination") or {}
            token = pag.get("offset")
            if not page or not token or len(ids) >= int(pag.get("total") or 0):
                break
        devices: List[EndpointDevice] = []
        ids = ids[:limit]
        for i in range(0, len(ids), _DEVICE_PAGE):
            resp = self._post("/devices/entities/devices/v2", {"ids": ids[i:i + _DEVICE_PAGE]})
            if resp.status_code != 200:
                raise RuntimeError(f"CrowdStrike device details failed ({resp.status_code}): {resp.text[:300]}")
            devices.extend(_host_to_device(h) for h in resp.json().get("resources") or [])
        self._extra_reads(devices)
        return devices

    # ─── optional per-host reports ───────────────────────────────────

    def _extra_reads(self, devices: List[EndpointDevice]) -> None:
        rep.start(self)
        aids = [d.device_id for d in devices]
        state = rep.optional_report(self, "online state", lambda: self._online_state(aids), empty_is_unknown=False)
        vulns = rep.group(rep.optional_report(self, "spotlight vulnerabilities", self._spotlight, kind="vulns",
                                              empty_is_unknown=False), lambda r: r.get("aid"))
        apps = rep.group(rep.optional_report(self, "discover applications", lambda: self._discover(aids),
                                             kind="software"), lambda r: (r.get("host") or {}).get("aid"))
        rep.count_unmatched(self, "spotlight vulnerabilities", vulns, aids)
        cut_apps = rep.truncated(self, "discover applications")  # a cut-off list would shorten a host's programs
        read_vulns = "spotlight vulnerabilities" in self.read_notes and not self.read_notes[
            "spotlight vulnerabilities"].startswith("not read")
        online = {str(r.get("id")): r for r in state or []}
        for d in devices:
            _attach(d, online.get(d.device_id), vulns.get(d.device_id, []) if read_vulns else None,
                    None if cut_apps or d.device_id not in apps else apps[d.device_id],
                    not rep.truncated(self, "spotlight vulnerabilities"))

    def _online_state(self, aids: List[str]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for i in range(0, len(aids), _STATE_BATCH):
            resp = self._get("/devices/entities/online-state/v1", params={"ids": aids[i:i + _STATE_BATCH]})
            if resp.status_code != 200:
                raise RuntimeError(f"online-state {resp.status_code}: {resp.text[:200]}")
            out.extend(resp.json().get("resources") or [])
        return out

    def _cursor(self, path: str, params: Dict[str, Any], limit: int, out: List[Dict[str, Any]],
                convert=lambda r: r) -> None:
        """Follow meta.pagination.after (a combined-API cursor) until it runs out or `out` holds `limit` rows,
        each page converted as it arrives (to the small dicts the device reads need: raw rows are not kept)."""
        after: Optional[str] = None
        while len(out) < limit:
            resp = self._get(path, params={**params, **({"after": after} if after else {})})
            if resp.status_code != 200:
                raise RuntimeError(f"{path} {resp.status_code}: {resp.text[:200]}")
            body = resp.json() or {}
            page = body.get("resources") or []
            out.extend(convert(r) for r in page)
            after = ((body.get("meta") or {}).get("pagination") or {}).get("after")
            if not page or not after:
                break

    def _spotlight(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        self._cursor("/spotlight/combined/vulnerabilities/v1",
                     {"filter": "status:['open','reopen']", "facet": ["cve", "remediation"],
                      "limit": _SPOTLIGHT_PAGE}, SYNC_LIMITS["vulns"], out, _spotlight_row)
        return out[:SYNC_LIMITS["vulns"]]

    def _discover(self, aids: List[str]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for i in range(0, len(aids), _DISCOVER_HOSTS):
            ids = ",".join(f"'{a}'" for a in aids[i:i + _DISCOVER_HOSTS])
            self._cursor("/discover/combined/applications/v1", {"filter": f"host.aid:[{ids}]",
                                                                "limit": _DISCOVER_PAGE}, SYNC_LIMITS["software"], out,
                         _discover_row)
            if len(out) >= SYNC_LIMITS["software"]:
                break
        return out[:SYNC_LIMITS["software"]]


_STATE_BATCH = 100       # ids per online-state call
_SPOTLIGHT_PAGE = 5000   # documented maximum `limit` of the combined vulnerabilities API
_DISCOVER_PAGE = 1000    # documented maximum `limit` of the combined applications API
_DISCOVER_HOSTS = 100    # host aids per Discover filter


def _attach(d: EndpointDevice, state: Optional[Dict[str, Any]], vulns: Optional[List[Dict[str, Any]]],
            apps: Optional[List[Dict[str, Any]]], complete: bool) -> None:
    """The per-host reports onto the device: its own record (CrowdStrike page) + the agent's shapes."""
    if state and str(state.get("state") or "").lower() in ("online", "offline"):
        d.agent_status = str(state["state"]).lower()   # the sensor's live state beats a last-seen guess
        d.raw["online_state"] = state["state"]
    if vulns is not None:  # rows as _spotlight_row made them
        d.vulnerabilities, d.vulnerabilities_complete = [{k: x for k, x in v.items() if k not in _ROW_ONLY}
                                                         for v in vulns], complete
        d.raw["spotlight"] = {**(rep.cve_summary(d.vulnerabilities) or {}),
                              "kev_cves": sum(1 for v in vulns if v["kev"]),
                              "exprt_critical": sum(1 for v in vulns if v["exprt_critical"]),
                              "cves": sorted({c["cve"] for c in d.vulnerabilities if c["cve"]})}
    if apps is not None:
        d.software = [rep.program(a.get("name"), a.get("version"), a.get("vendor"), "crowdstrike",
                                  install_date=a.get("installation_timestamp"), category=a.get("category"),
                                  last_used=a.get("last_used_timestamp")) for a in apps if a.get("name")]
        d.raw["discover"] = {"applications": len(d.software),
                             "suspicious": sum(1 for a in apps if a.get("is_suspicious")),
                             "malicious": sum(1 for a in apps if a.get("is_malicious"))}
    if d.raw.get("bios_manufacturer") or d.raw.get("bios_version"):  # the agent's firmware block
        d.host_reads = {"firmware": {"bios": {"vendor": d.raw.get("bios_manufacturer") or "",
                                              "version": d.raw.get("bios_version") or ""}}}


_ROW_ONLY = ("aid", "exprt_critical")
_APP_KEYS = ("name", "version", "vendor", "installation_timestamp", "category", "last_used_timestamp", "is_suspicious",
             "is_malicious")


def _spotlight_row(v: Dict[str, Any]) -> Dict[str, Any]:
    """One Spotlight vulnerability as the register row + the host it is on + the counts the device record keeps."""
    return {**_spotlight_cve(v), "aid": v.get("aid"),
            "exprt_critical": str((v.get("cve") or {}).get("exprt_rating")).upper() == "CRITICAL"}


def _discover_row(a: Dict[str, Any]) -> Dict[str, Any]:
    """One Discover application: the keys the program list and the device's counts read."""
    return {**{k: a.get(k) for k in _APP_KEYS}, "host": {"aid": (a.get("host") or {}).get("aid")}}


def _spotlight_cve(v: Dict[str, Any]) -> Dict[str, Any]:
    c, app = v.get("cve") or {}, (v.get("apps") or [{}])[0] or v.get("app") or {}
    ents = (v.get("remediation") or {}).get("entities") or []
    fix = next((e.get("action") or e.get("title") for e in ents if isinstance(e, dict)), None)
    return {**rep.cve(c.get("id"), software=app.get("product_name_version") or app.get("product_name_normalized"),
                      vendor=app.get("vendor_normalized"),
                      severity=c.get("severity"), cvss=c.get("base_score"),
                      exploitability=c.get("exprt_rating") or c.get("exploit_status"), fix=fix,
                      first_seen=v.get("created_timestamp")),
            "kev": bool((c.get("cisa_info") or {}).get("is_cisa_kev"))}


def _host_to_device(h: Dict[str, Any]) -> EndpointDevice:
    seen = _parse_ts(h.get("last_seen")) if h.get("last_seen") else None
    # status: normal | containment_pending | contained | lift_containment_pending
    return EndpointDevice(
        device_id=str(h.get("device_id")),
        host_name=h.get("hostname"),
        ip_address=h.get("local_ip") or h.get("external_ip"),
        mac_address=h.get("mac_address"),
        serial_number=h.get("serial_number"),
        os_name=h.get("os_version") or h.get("platform_name"),
        agent_status=agent_status_from_last_seen(seen),
        isolated=h.get("status") in ("contained", "lift_containment_pending") if h.get("status") else None,
        last_seen=seen,
        raw=h,
    )


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            pass
    return datetime.now(timezone.utc)


def _severity(det: Dict[str, Any]) -> str:
    # Alerts v2: severity_name ("High") + numeric severity (1-100).
    word = det.get("severity_name") or det.get("severity")
    if isinstance(word, str) and word.lower() in _SEV_WORDS:
        return _SEV_WORDS[word.lower()]
    num = det.get("severity") if isinstance(det.get("severity"), (int, float)) else det.get("max_severity")
    try:
        n = int(num)
    except (TypeError, ValueError):
        return "info"
    if n >= 90: return "critical"
    if n >= 70: return "high"
    if n >= 40: return "medium"
    if n >= 20: return "low"
    return "info"


def _detection_to_event(det: Dict[str, Any]) -> Optional[SecurityEvent]:
    device = det.get("device") or {}

    det_id = det.get("composite_id") or det.get("id")
    title = (det.get("display_name") or det.get("name") or det.get("technique")
             or "crowdstrike_alert")
    host = device.get("hostname") or device.get("device_id")
    ip = device.get("local_ip") or device.get("external_ip")
    message = det.get("description") or det.get("status")

    return SecurityEvent(
        source_event_id=str(det_id or _parse_ts(det.get("created_timestamp")).isoformat()),
        timestamp=_parse_ts(det.get("created_timestamp") or det.get("timestamp")),
        severity=_severity(det),
        rule_name=title,
        cve_ids=find_cves(det.get("cve"), title, message),
        affected_host=host,
        affected_ip=ip,
        message=message,
        raw=det,
    )


META = ProviderMeta(
    provider="crowdstrike",
    label="CrowdStrike Falcon",
    category="edr",
    description="Pull recent endpoint detections and the host inventory (sensor last-seen, network containment) from CrowdStrike Falcon. High-severity detections on hosts in the asset register surface as active-threat signals.",
    auth_method="client_credentials",
    fields=[
        ProviderField(key="console_url", label="Falcon Base URL", kind="url",
                      placeholder="https://api.crowdstrike.com",
                      help_text="Region API base URL. US-1 https://api.crowdstrike.com, "
                                "US-2 https://api.us-2.crowdstrike.com, "
                                "EU-1 https://api.eu-1.crowdstrike.com, "
                                "US-GOV-1 https://api.laggar.gcw.crowdstrike.com.",
                      required=False,
                      is_credential=False),
        ProviderField(key="client_id", label="API Client ID",
                      kind="text", required=True,
                      help_text="From Falcon console → Support → API Clients & Keys."),
        ProviderField(key="client_secret", label="API Client Secret",
                      kind="password", required=True,
                      help_text="Shown once when the API client is created. Scopes: Alerts READ, Hosts READ; "
                                "optional Vulnerabilities READ (Spotlight CVEs) and Assets READ (installed apps)."),
    ],
    adapter_cls=CrowdStrikeAdapter,
    docs_url="https://falcon.crowdstrike.com/documentation/page/a2a7fc0e/crowdstrike-oauth2-based-apis",
)
