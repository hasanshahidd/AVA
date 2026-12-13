"""Bitdefender GravityZone adapter — EDR inbound.

GravityZone's public API is JSON-RPC 2.0 over HTTPS:

    POST {access_url}/api/{version}/jsonrpc/{service}
         {"jsonrpc": "2.0", "method": "<method>", "params": {...}, "id": "<n>"}

Auth: HTTP Basic with the API key as the user name and an empty password
(Control Center → My Account → API keys; enable the Incidents, Network and
Companies APIs). The Access URL is shown next to the key (cloud default
https://cloud.gravityzone.bitdefender.com/api).

Methods used:
  * companies v1.0 getCompanyDetails           (test_connection; the inventory root id)
  * incidents v1.2 getIncidentsList            (EDR/XDR incidents, page/perPage paging)
  * network   v1.1 getNetworkInventoryItems    (managed computers + VMs, page/perPage)
  * network   v1.0 getManagedEndpointDetails   (state, lastSeen, isIsolated, agent, malwareStatus, policy,
                                                modules, riskScore; includeScanLogs adds lastSuccessfulScan)

  * patchManagement v1.0 getInstalledPatches / getMissingPatches (added April 2025; read when the key has the
                                                Patch Management API and the licence): installed KBs -> the
                                                host's Windows updates; missing patches with their CVEs -> the
                                                vulnerability register (one read per patch severity, which the
                                                patch rows do not carry)
A JSON-RPC failure comes back as HTTP 200 with an `error` member; it is raised
as a clean RuntimeError. includeLastLoggedUsers is never asked for (personal data).
Rate limit (support article 77209-394430): 10 requests a second per API key; calls are spaced to stay under
it and a 429 is retried.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import find_cves, http_error, parse_ts, require, sev_from_score, since_or_default

logger = logging.getLogger(__name__)

VENDOR = "Bitdefender GravityZone"
_DEFAULT_URL = "https://cloud.gravityzone.bitdefender.com"
_PER_PAGE = 100  # getIncidentsList / patch methods page size (patch methods: max 100)
# patch severity filter: 0 None, 1 Low, 2 Moderate, 3 Important, 4 Critical, 5 Unassigned
_PATCH_SEV = {0: "info", 1: "low", 2: "medium", 3: "high", 4: "critical", 5: "info"}
_THROTTLE = rep.Throttle(per_minute=540)  # under the 10 requests a second per key
_BANDS = ((80, "critical"), (60, "high"), (30, "medium"), (1, "low"))
_STATE = {1: "online", 2: "offline", 3: "inactive"}  # 3 = suspended


def _gz_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")


class GravityZoneAdapter(SiemAdapter):
    provider = "bitdefender_gravityzone"

    def _base(self) -> str:
        base = (self.console_url or _DEFAULT_URL).rstrip("/")
        return base[:-4] if base.endswith("/api") else base

    def _call(self, path: str, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        (key,) = require(self.credentials, VENDOR, "api_key")

        def post():
            _THROTTLE.wait()
            return requests.post(f"{self._base()}/api/{path}", auth=(key, ""), verify=self.verify_ssl, timeout=60,
                                 json={"jsonrpc": "2.0", "method": method, "params": params or {}, "id": "1"},
                                 headers={"Accept": "application/json"})
        resp = rep.with_retry(post)
        if resp.status_code != 200:
            raise http_error(f"{VENDOR} {method}", resp)
        body = resp.json() or {}
        if body.get("error"):
            err = body["error"]
            raise RuntimeError(f"{VENDOR} {method} error {err.get('code')}: {str(err.get('message'))[:200]}")
        return body.get("result")

    def _company(self) -> Dict[str, Any]:
        return self._call("v1.0/jsonrpc/companies", "getCompanyDetails") or {}

    def _pages(self, path: str, method: str, params: Dict[str, Any], limit: int,
               per_page: int = _PER_PAGE) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        page = pages = 1
        while True:  # every page: pagesCount (some methods send it on page 1 only) or hasMoreRecords
            result = self._call(path, method, {**params, "page": page, "perPage": per_page}) or {}
            batch = result.get("items") or []
            items.extend(batch)
            pages = int(result.get("pagesCount") or pages)
            if not batch or len(items) >= limit or (page >= pages and not result.get("hasMoreRecords")):
                break
            page += 1
        return items[:limit]

    def test_connection(self) -> ConnectionTestResult:
        try:
            company = self._company()
            return ConnectionTestResult(success=True, message=f"Connected to {VENDOR}.",
                                        details={"company": company.get("name")})
        except Exception as exc:
            logger.warning("GravityZone test_connection failed: %s", exc)
            return ConnectionTestResult(success=False, message=str(exc))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        params = {"filters": {"startDate": _gz_time(since_or_default(since)),
                              "endDate": _gz_time(datetime.now(timezone.utc))},
                  "options": {"includeChildCompanies": True}}
        rows = self._pages("v1.2/jsonrpc/incidents", "getIncidentsList", params, limit)
        return [_incident_to_event(i) for i in rows]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        root = self._company().get("id")
        params = {"parentId": root, "filters": {
            "type": {"computers": True, "virtualMachines": True},
            "depth": {"allItemsRecursively": True},
            "security": {"management": {"managedWithBest": True}}}}
        out: List[EndpointDevice] = []
        for item in self._pages("v1.1/jsonrpc/network", "getNetworkInventoryItems", params, limit):
            # state + lastSeen live only on the per-endpoint details call
            # https://www.bitdefender.com/business/support/en/77211-128484-getmanagedendpointdetails.html
            detail = self._call("v1.0/jsonrpc/network", "getManagedEndpointDetails",
                                {"endpointId": item.get("id"), "options": {"includeScanLogs": True}}) or {}
            out.append(_device(item, detail))
        self._patches(out, root)
        return out

    def _patches(self, devices: List[EndpointDevice], company: Any) -> None:
        """Installed and missing patches per endpoint (patchManagement service), joined on endpointId."""
        rep.start(self)
        path = "v1.0/jsonrpc/patchManagement"
        installed = rep.group(rep.optional_report(self, "installed patches", lambda: self._pages(
            path, "getInstalledPatches", {}, SYNC_LIMITS["software"]), kind="software"), lambda r: r.get("endpointId"))

        def missing() -> List[Dict[str, Any]]:
            rows: List[Dict[str, Any]] = []
            for code, word in _PATCH_SEV.items():
                rows += [{**r, "_severity": word} for r in self._pages(
                    path, "getMissingPatches", {"companyId": company, "filters": {"severity": code}},
                    SYNC_LIMITS["vulns"] - len(rows))]
                if len(rows) >= SYNC_LIMITS["vulns"]:
                    break
            return rows
        gaps = rep.optional_report(self, "missing patches", missing, kind="vulns", empty_is_unknown=False)
        by_ep = rep.group(gaps, lambda r: r.get("endpointId"))
        ids = [d.device_id for d in devices]
        rep.count_unmatched(self, "installed patches", installed, ids)
        rep.count_unmatched(self, "missing patches", by_ep, ids)
        complete = not rep.truncated(self, "missing patches")
        cut = rep.truncated(self, "installed patches")
        for d in devices:
            _attach_patches(d, None if cut or d.device_id not in installed else installed[d.device_id],
                            by_ep.get(d.device_id, []) if gaps is not None else None, complete)


def _incident_to_event(i: Dict[str, Any]) -> SecurityEvent:
    d = i.get("details") or {}
    name = d.get("detectionName") or ", ".join(i.get("attackTypes") or []) or i.get("incidentType")
    return SecurityEvent(
        source_event_id=str(i.get("incidentId")),
        timestamp=parse_ts(i.get("created")),
        severity=sev_from_score(i.get("severityScore"), _BANDS),
        rule_name=name or "gravityzone_incident",
        cve_ids=find_cves(name),
        affected_host=d.get("computerName") or d.get("computerFqdn"),
        affected_ip=d.get("computerIp"),
        message=f"{i.get('status') or ''} / action {i.get('mainAction') or 'n/a'}".strip(" /"),
        raw=i,
    )


def _attach_patches(d: EndpointDevice, installed: Optional[List[Dict[str, Any]]],
                    missing: Optional[List[Dict[str, Any]]], complete: bool) -> None:
    if installed is not None:
        d.raw["patches_installed"] = len(installed)
        kbs = [r.get("kbNumber") for r in installed if r.get("operatingSystem") == 1 and r.get("kbNumber")]
        if kbs:  # Windows KBs: the agent's windows_update block
            d.host_reads = {**(d.host_reads or {}), "windows_update": rep.hotfixes(kbs)}
    if missing is not None:
        d.vulnerabilities, d.vulnerabilities_complete = [
            rep.cve(c, software=r.get("name"), vendor=", ".join(r.get("vendorNames") or []),
                    severity=r.get("_severity"), fix=r.get("kbNumber") or r.get("name"),
                    first_seen=r.get("releaseDate"))
            for r in missing for c in r.get("cves") or []], complete
        d.raw["missing_patches"] = {
            "total": len(missing), "security": sum(1 for r in missing if r.get("type") == 0),
            "critical": sum(1 for r in missing if r.get("_severity") == "critical"),
            "cves": len({c["cve"] for c in d.vulnerabilities}),
            "kbs": sorted({str(r.get("kbNumber")) for r in missing if r.get("kbNumber")})}


def _device(item: Dict[str, Any], detail: Dict[str, Any]) -> EndpointDevice:
    d = item.get("details") or {}
    macs = d.get("macs") or detail.get("macs") or []
    return EndpointDevice(
        device_id=str(item.get("id")),
        host_name=item.get("name") or d.get("fqdn"),
        ip_address=d.get("ip") or detail.get("ip"),
        mac_address=macs[0] if macs else None,
        os_name=d.get("operatingSystemVersion") or detail.get("operatingSystem"),
        agent_status=_STATE.get(detail.get("state")),
        isolated=detail["isIsolated"] if isinstance(detail.get("isIsolated"), bool) else None,
        last_seen=parse_ts(detail["lastSeen"]) if detail.get("lastSeen") else None,
        raw={**item, **detail},
        # the agent's security_products.antivirus entry: the antimalware module and its signatures
        host_reads=rep.antivirus("Bitdefender Endpoint Security Tools", (detail.get("modules") or {}).get("antimalware"),
                                 None if (detail.get("agent") or {}).get("signatureOutdated") is None
                                 else not detail["agent"]["signatureOutdated"]),
    )


META = ProviderMeta(
    provider="bitdefender_gravityzone",
    label="Bitdefender GravityZone",
    category="edr",
    description="Pull EDR/XDR incidents and the managed-endpoint inventory (online state, last seen) from "
                "Bitdefender GravityZone. High-severity incidents on hosts in the asset register surface as "
                "active-threat signals.",
    auth_method="api_key",
    fields=[
        ProviderField(key="console_url", label="API access URL", kind="url", required=False, is_credential=False,
                      placeholder="https://cloud.gravityzone.bitdefender.com/api",
                      help_text="Shown beside the key in Control Center → My Account → API keys. "
                                "Leave blank for the GravityZone cloud."),
        ProviderField(key="api_key", label="API key", kind="password",
                      help_text="Enable the Companies, Network and Incidents APIs for this key."),
    ],
    adapter_cls=GravityZoneAdapter,
    docs_url="https://www.bitdefender.com/business/support/en/77209-125277-public-api.html",
)
