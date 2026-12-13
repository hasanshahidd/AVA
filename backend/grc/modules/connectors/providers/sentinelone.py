"""SentinelOne Singularity adapter — EDR inbound.

Pulls recent threats from the SentinelOne Management console and maps
them to normalised SecurityEvents so active-endpoint-threat signals
enrich vuln priority, the same way the other EDR / SIEM adapters do.

Auth: a static API token. Every request carries
`Authorization: ApiToken <api_token>` — there is no token-exchange step
(unlike CrowdStrike's OAuth client-credentials flow).

console_url is the tenant management console, e.g.
    https://<your-tenant>.sentinelone.net
It is a config field, not a credential.

Threats: GET {console_url}/web/api/v2.1/threats returns a page of threat
objects (newest-first, filtered by createdAt__gte when `since` is given);
pages follow pagination.nextCursor. Devices: GET /web/api/v2.1/agents (same
cursor paging): networkStatus "disconnected" = the agent is network-quarantined.

Optional per-agent reports (read when the token's role has them; else noted on the sync and the assets keep
what they hold), from the official v2.1 swagger (x-s1-required-permissions):
  * GET /installed-applications (Applications Page.view; cursor, 1000 a page): every application, KB / patch and
    browser extension with its agentId -> the agent's software list and installed KBs. The swagger marks it
    deprecated, so when it is gone GET /agents/applications?ids=<agent> (Endpoints.view) is read per agent.
  * GET /application-management/risks (Applications Page.viewRisks; cursor, 1000 a page): the application CVEs
    -> the vulnerability register (joined on endpointId = the agent id, else the endpoint name) + counts.
Rate limits: none published for these; 429 is retried after Retry-After.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import first

logger = logging.getLogger(__name__)

_API_PREFIX = "/web/api/v2.1"
_PAGE = 1000  # API maximum page size

# SentinelOne grades a threat on two axes:
#   threatInfo.confidenceLevel : suspicious | malicious
#   threatInfo.analystVerdict  : true_positive | suspicious | false_positive | undefined
# Map the strongest signal present to our bands.
_VERDICT_SEV = {
    "true_positive": "critical",
    "suspicious": "medium",
    "false_positive": "info",
}  # "undefined" = not triaged yet: fall through to the engine's confidence level
_CONFIDENCE_SEV = {
    "malicious": "high",
    "suspicious": "medium",
    "n/a": "info",
}


class SentinelOneAdapter(SiemAdapter):
    provider = "sentinelone"

    # ─── auth + request helpers ──────────────────────────────────────

    def _auth_headers(self) -> Dict[str, str]:
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError("SentinelOne credentials missing api_token")
        return {
            "Authorization": f"ApiToken {token}",
            "Accept": "application/json",
        }

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        url = f"{self.console_url}{_API_PREFIX}{path}"
        return rep.with_retry(lambda: requests.get(url, headers=self._auth_headers(), params=params,
                                                   verify=self.verify_ssl, timeout=60))

    # ─── test_connection ─────────────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        try:
            resp = self._get("/system/status")
            if resp.status_code == 200:
                body = resp.json() or {}
                data = body.get("data") or {}
                return ConnectionTestResult(
                    success=True,
                    message="Connected to SentinelOne.",
                    server_version=data.get("health") or data.get("status"),
                )
            if resp.status_code in (401, 403):
                return ConnectionTestResult(
                    success=False,
                    message=("SentinelOne rejected the request "
                             f"({resp.status_code}) — invalid or expired API token."),
                )
            return ConnectionTestResult(
                success=False,
                message=f"SentinelOne /system/status returned "
                        f"{resp.status_code}: {resp.text[:200]}",
            )
        except Exception as exc:
            logger.exception("SentinelOne test_connection failed")
            return ConnectionTestResult(success=False, message=str(exc))

    # ─── fetch_events ────────────────────────────────────────────────

    def fetch_events(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[SecurityEvent]:
        params: Dict[str, Any] = {
            "limit": max(1, min(limit, _PAGE)),
            "sortBy": "createdAt",
            "sortOrder": "desc",
        }
        if since:
            aware = since if since.tzinfo else since.replace(tzinfo=timezone.utc)  # last_sync_at is naive UTC
            params["createdAt__gte"] = aware.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        events: List[SecurityEvent] = []
        for threat in self._paged("/threats", params, limit, "threats query"):
            event = _threat_to_event(threat)
            if event:
                events.append(event)
        return events

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        rows = self._paged("/agents", {"limit": min(limit, _PAGE)}, limit, "agents query")
        devices = [_agent_to_device(a) for a in rows]
        self._extra_reads(devices)
        return devices

    # ─── optional per-agent reports ──────────────────────────────────

    def _extra_reads(self, devices: List[EndpointDevice]) -> None:
        rep.start(self)
        ids = [d.device_id for d in devices]
        self._apps_read = None  # the agents the per-agent fallback read this sync (None = the fleet export: all)
        apps = rep.group(rep.optional_report(self, "installed applications", lambda: self._applications(ids),
                                             kind="software"), lambda r: r.get("agentId"))
        risks = rep.optional_report(self, "application risks", lambda: self._paged(
            "/application-management/risks", {"limit": _PAGE}, SYNC_LIMITS["vulns"], "application risks"),
            kind="vulns", empty_is_unknown=False)
        by_name = {str(d.host_name or "").lower(): d.device_id for d in devices if d.host_name}
        known = set(ids)
        cves = rep.group(risks, lambda r: r.get("endpointId") if str(r.get("endpointId")) in known
                         else by_name.get(str(r.get("endpointName") or "").lower(), r.get("endpointId")))
        rep.count_unmatched(self, "application risks", cves, ids)
        rep.count_unmatched(self, "installed applications", apps, ids)
        cut_apps = rep.truncated(self, "installed applications")
        complete = not rep.truncated(self, "application risks")
        for d in devices:
            _attach(d, None if cut_apps or d.device_id not in apps else apps[d.device_id],
                    cves.get(d.device_id, []) if risks is not None else None, complete)
            d.partial = self._apps_read is not None and d.device_id not in self._apps_read

    def _applications(self, ids: List[str]) -> List[Dict[str, Any]]:
        """The fleet export (deprecated in v2.1, still served); per agent when the server no longer has it."""
        try:
            return self._paged("/installed-applications", {"limit": _PAGE}, SYNC_LIMITS["software"],
                               "installed applications")
        except RuntimeError as exc:
            if "(404)" not in str(exc) and "(410)" not in str(exc):
                raise
        # one call per agent: a bounded share of the agents per sync, the rest on the next ones
        rot = rep.rotation(self, "installed applications per agent", ids, key=str)
        out: List[Dict[str, Any]] = []
        for agent_id in rot:
            resp = self._get("/agents/applications", params={"ids": agent_id})
            if resp.status_code != 200:
                raise RuntimeError(f"SentinelOne agent applications failed ({resp.status_code}): {resp.text[:200]}")
            out.extend({**r, "agentId": agent_id, "type": "app", "installedAt": r.get("installedDate")}
                       for r in (resp.json() or {}).get("data") or [] if isinstance(r, dict))
            if len(out) >= SYNC_LIMITS["software"]:
                break  # this agent counts as not read: its rows are dropped below and read next sync
        self._apps_read = rot.read_keys
        rep.finish(self, rot)
        return [r for r in out if r["agentId"] in self._apps_read]

    def _paged(self, path: str, params: Dict[str, Any], limit: int, action: str) -> List[Dict[str, Any]]:
        """Follow pagination.nextCursor (max 1000 rows per page) up to `limit` rows."""
        rows: List[Dict[str, Any]] = []
        while len(rows) < limit:
            resp = self._get(path, params=params)
            if resp.status_code != 200:
                # Never echo headers — the API token lives there, not in the body.
                raise RuntimeError(f"SentinelOne {action} failed ({resp.status_code}): {resp.text[:300]}")
            body = resp.json() or {}
            rows.extend(body.get("data") or [])
            cursor = (body.get("pagination") or {}).get("nextCursor")
            if not cursor:
                break
            params = {**params, "cursor": cursor}
        return rows[:limit]


_DISABLED_STATES = {"fully_disabled", "partially_disabled", "disabled_error", "db_corruption"}
_KB_TYPES = {"kb", "patch"}


def _attach(d: EndpointDevice, apps: Optional[List[Dict[str, Any]]], risks: Optional[List[Dict[str, Any]]],
            complete: bool) -> None:
    """The per-agent reports onto the device: its own record (SentinelOne page) + the agent's shapes."""
    if apps is not None:
        progs = [r for r in apps if str(r.get("type") or "app").lower() == "app"]
        kbs = [r for r in apps if str(r.get("type") or "").lower() in _KB_TYPES]
        d.software = [rep.program(r.get("name"), r.get("version"), r.get("publisher"), "sentinelone",
                                  install_date=r.get("installedAt"), risk_level=r.get("riskLevel"))
                      for r in progs if r.get("name")]
        d.raw["applications"] = {"programs": len(d.software), "kbs": len(kbs),
                                 "extensions": sum(1 for r in apps if str(r.get("type") or "").lower().endswith("extension")),
                                 "high_risk": sum(1 for r in apps if str(r.get("riskLevel") or "").lower() in ("high", "critical"))}
        if kbs:
            d.host_reads = {**(d.host_reads or {}), "windows_update": rep.hotfixes(r.get("name") for r in kbs)}
    if risks is not None:
        d.vulnerabilities, d.vulnerabilities_complete = [_risk_cve(r) for r in risks], complete
        d.raw["app_risks"] = {**(rep.cve_summary(d.vulnerabilities) or {}),
                              "cves": sorted({c["cve"] for c in d.vulnerabilities if c["cve"]}),
                              "not_mitigated": sum(1 for r in risks if str(r.get("mitigationStatus") or "").lower() == "not mitigated")}
    state = str(d.raw.get("operationalState") or "").lower()
    if state:  # the agent's security_products.antivirus entry (SentinelOne is the host's antivirus)
        av = rep.antivirus("SentinelOne", state not in _DISABLED_STATES, d.raw.get("isUpToDate"))
        d.host_reads = {**(d.host_reads or {}), **(av or {})}


def _risk_cve(r: Dict[str, Any]) -> Dict[str, Any]:
    return rep.cve(r.get("cveId"), software=r.get("applicationName") or r.get("application"),
                   vendor=r.get("applicationVendor"), version=r.get("applicationVersion"), severity=r.get("severity"),
                   cvss=r.get("baseScore") or r.get("nvdBaseScore"), exploitability=r.get("exploitCodeMaturity"),
                   fix=r.get("remediationLevel"), first_seen=r.get("detectionDate"))


# The license key and the last signed-in user's AD groups / tag assigners are not kept (secret / personal data).
_DROP = ("licenseKey",)
_DROP_AD = ("lastUserMemberOf", "lastUserDistinguishedName", "userPrincipalName", "mail")


def _agent_to_device(a: Dict[str, Any]) -> EndpointDevice:
    a = {k: v for k, v in a.items() if k not in _DROP}
    if isinstance(a.get("activeDirectory"), dict):
        a["activeDirectory"] = {k: v for k, v in a["activeDirectory"].items() if k not in _DROP_AD}
    if isinstance(a.get("tags"), dict):
        a["tags"] = {k: [{t: x for t, x in tag.items() if not t.startswith("assignedBy")} if isinstance(tag, dict) else tag
                         for tag in v] if isinstance(v, list) else v for k, v in a["tags"].items()}
    if a.get("isUninstalled") or a.get("isPendingUninstall"):
        status = "uninstalled"
    elif a.get("isDecommissioned"):
        status = "inactive"
    elif a.get("isActive") is not None:
        status = "online" if a["isActive"] else "offline"
    else:
        status = None
    nics = [n for n in a.get("networkInterfaces") or [] if isinstance(n, dict)]
    net = str(a.get("networkStatus") or "").lower()
    return EndpointDevice(
        device_id=str(a.get("id")),
        host_name=a.get("computerName"),
        ip_address=a.get("lastIpToMgmt") or (first(nics[0].get("inet")) if nics else None),
        mac_address=nics[0].get("physical") if nics else None,
        serial_number=a.get("serialNumber"),
        os_name=a.get("osName"),
        agent_status=status,
        isolated=net in ("disconnected", "disconnecting") if net else None,
        last_seen=_parse_ts(a["lastActiveDate"]) if a.get("lastActiveDate") else None,
        raw=a,
    )


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            pass
    return datetime.now(timezone.utc)


def _severity(info: Dict[str, Any]) -> str:
    verdict = str(info.get("analystVerdict") or "").lower()
    if verdict in _VERDICT_SEV:
        return _VERDICT_SEV[verdict]
    confidence = str(info.get("confidenceLevel") or "").lower()
    return _CONFIDENCE_SEV.get(confidence, "low" if verdict == "undefined" else "info")


def _threat_to_event(threat: Dict[str, Any]) -> Optional[SecurityEvent]:
    info = threat.get("threatInfo") or {}
    agent = threat.get("agentRealtimeInfo") or {}

    threat_id = threat.get("id") or info.get("threatId")
    name = (info.get("threatName")
            or info.get("classification")
            or "sentinelone_threat")
    host = agent.get("agentComputerName") or agent.get("agentName")
    ip = agent.get("agentIp") or agent.get("externalIp")

    return SecurityEvent(
        source_event_id=str(
            threat_id or _parse_ts(info.get("createdAt")).isoformat()
        ),
        timestamp=_parse_ts(info.get("createdAt") or threat.get("createdAt")),
        severity=_severity(info),
        rule_name=name,
        cve_ids=[],  # SentinelOne threats are behaviour/signature-based, not CVE-tagged
        affected_host=host,
        affected_ip=ip,
        message=info.get("threatName") or info.get("classification"),
        raw=threat,
    )


META = ProviderMeta(
    provider="sentinelone",
    label="SentinelOne",
    category="edr",
    description="Pull recent endpoint threats and the agent inventory (active state, network quarantine) from the SentinelOne Singularity console. Malicious detections on hosts in the asset register surface as active-threat signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="Management Console URL", kind="url",
                      placeholder="https://<your-tenant>.sentinelone.net",
                      help_text="Your SentinelOne management console base URL.",
                      required=True,
                      is_credential=False),
        ProviderField(key="api_token", label="API Token",
                      kind="password", required=True,
                      help_text="Service-user or console API token. Sent as "
                                "'Authorization: ApiToken <token>'. Needs threats "
                                "and endpoints (agents) view access."),
    ],
    adapter_cls=SentinelOneAdapter,
    docs_url="https://<your-tenant>.sentinelone.net/api-doc/overview",
)
