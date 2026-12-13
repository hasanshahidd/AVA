"""Microsoft Defender for Endpoint adapter — EDR inbound.

Pulls recent alerts from Microsoft Defender for Endpoint (MDE, the
endpoint EDR — NOT Defender for Cloud) and maps them to normalised
SecurityEvents so active-endpoint-threat signals enrich vuln priority,
the same way the SIEM adapters and the CrowdStrike adapter do.

Auth: Azure AD OAuth2 client-credentials. POST
    https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token
with grant_type=client_credentials, client_id, client_secret and
scope=https://api.securitycenter.microsoft.com/.default returns a bearer
access_token that expires in ~1h; we cache it and refresh on expiry (or
on a 401).

API base defaults to https://api.securitycenter.microsoft.com (the MDE
API). The Azure AD app registration must have the **Alert.Read.All**
application permission (admin-consented), otherwise /api/alerts returns 403,
and **Machine.Read.All** for the device inventory: GET /api/machines
(healthStatus, lastSeen) plus GET /api/machineactions (the newest successful
Isolate vs Unisolate per machine = network isolation) and GET /api/deviceavinfo
(antivirus health). Optional, read when admin-consented: **Software.Read.All**
(GET /api/machines/SoftwareInventoryByMachine -> the host's programs) and
**Vulnerability.Read.All** (GET /api/machines/SoftwareVulnerabilitiesByMachine ->
its open CVEs, a current snapshot). A report the app may not read is skipped and
noted on the sync; what the asset holds from it stays. Lists page via
@odata.nextLink.
More per-device exports (same pageSize / nextLink paging, 30 calls a minute):
  * Software.Read.All: SoftwareInventoryNoProductCodeByMachine (programs without a CPE, added to the list),
    HardwareFirmwareInventoryByMachine (manufacturer / model / BIOS), BrowserExtensionsInventoryByMachine;
  * Vulnerability.Read.All: SecureConfigurationsAssessmentByMachine (misconfigurations),
    certificateAssessmentByMachine (expired certificates).
Not read: /machines/{id}/logonusers (people: owner rule), per-machine recommendations / missing KBs (one call
per machine at 100 a minute; the CVE export already carries the fixes).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import same_origin
from ._common import iso_z

logger = logging.getLogger(__name__)

_DEFAULT_API_BASE = "https://api.securitycenter.microsoft.com"
_SCOPE = "https://api.securitycenter.microsoft.com/.default"
_TOKEN_SKEW_SECONDS = 60  # refresh a minute before the real expiry
_EXPORT_PAGE = 200_000    # page-size ceiling of the software / vulnerability exports
_AV_ACTIVE = "0"          # deviceavinfo avMode: 0 active, 1 passive, 4 EDR block mode

# MDE alert.severity is a string; map to our bands.
_SEV_WORDS = {
    "informational": "info",
    "information": "info",
    "info": "info",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "critical": "critical",
}


class DefenderAdapter(SiemAdapter):
    provider = "defender"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._token: Optional[str] = None
        self._token_expiry: float = 0.0  # epoch seconds

    # ─── base url + auth ────────────────────────────────────────────

    def _base_url(self) -> str:
        base = (self.config.get("api_base") or self.console_url or _DEFAULT_API_BASE)
        return base.rstrip("/")

    def _get_token(self, *, force: bool = False) -> str:
        if not force and self._token and time.time() < self._token_expiry:
            return self._token

        tenant_id = self.config.get("tenant_id") or self.credentials.get("tenant_id")
        client_id = self.credentials.get("client_id")
        client_secret = self.credentials.get("client_secret")
        if not tenant_id or not client_id or not client_secret:
            raise RuntimeError(
                "Microsoft Defender credentials missing tenant_id / client_id / client_secret"
            )

        resp = requests.post(
            f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": _SCOPE,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            verify=self.verify_ssl,
            timeout=20,
        )
        if resp.status_code != 200:
            # Never echo the request body — it carries the client secret.
            raise RuntimeError(
                f"Microsoft Defender OAuth token request failed ({resp.status_code}): "
                f"{resp.text[:200]}"
            )
        body = resp.json()
        token = body.get("access_token")
        if not token:
            raise RuntimeError("Microsoft Defender OAuth response had no access_token")
        self._token = token
        self._token_expiry = time.time() + float(body.get("expires_in", 3600)) - _TOKEN_SKEW_SECONDS
        return token

    def _auth_headers(self, *, force_refresh: bool = False) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._get_token(force=force_refresh)}",
            "Accept": "application/json",
        }

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
        """GET with a single token-refresh retry on 401."""
        url = f"{self._base_url()}{path}"
        resp = requests.get(url, headers=self._auth_headers(), params=params,
                            verify=self.verify_ssl, timeout=60)
        if resp.status_code == 401:
            resp = requests.get(url, headers=self._auth_headers(force_refresh=True),
                                params=params, verify=self.verify_ssl, timeout=60)
        return resp

    # ─── test_connection ────────────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        try:
            self._get_token(force=True)  # proves the OAuth creds work
        except Exception as exc:
            logger.exception("Microsoft Defender token request failed")
            return ConnectionTestResult(success=False, message=str(exc))

        try:
            resp = self._get("/api/alerts", params={"$top": 1})
            if resp.status_code == 200:
                return ConnectionTestResult(
                    success=True,
                    message="Connected to Microsoft Defender for Endpoint.",
                )
            if resp.status_code == 403:
                return ConnectionTestResult(
                    success=False,
                    message=("Authenticated, but the Azure AD app is missing the "
                             "Alert.Read.All application permission (403). Add it and "
                             "grant admin consent in the Azure portal → App registrations "
                             "→ API permissions."),
                )
            return ConnectionTestResult(
                success=False,
                message=f"Microsoft Defender /api/alerts returned "
                        f"{resp.status_code}: {resp.text[:200]}",
            )
        except Exception as exc:
            logger.exception("Microsoft Defender test_connection failed")
            return ConnectionTestResult(success=False, message=str(exc))

    # ─── fetch_events ───────────────────────────────────────────────

    def fetch_events(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[SecurityEvent]:
        params: Dict[str, Any] = {
            "$top": max(1, min(limit, 500)),
            "$orderby": "alertCreationTime desc",
        }
        if since:
            # OData: alertCreationTime is an ISO-8601 timestamp (last_sync_at is naive UTC).
            params["$filter"] = f"alertCreationTime gt {iso_z(since)}"
        alerts = self._list("/api/alerts", params, limit, "alerts query")
        return [e for e in (_alert_to_event(a) for a in alerts) if e]

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        machines = self._list("/api/machines", {"$top": min(limit, 10000)}, limit, "machines query")
        isolated = self._isolation_state()
        self.read_notes: Dict[str, str] = {}
        av = self._by_machine("/api/deviceavinfo", {"$top": 10000}, limit, "antivirus health", "machineId")
        sw = self._by_machine("/api/machines/SoftwareInventoryByMachine", {"pageSize": _EXPORT_PAGE},
                              SYNC_LIMITS["software"], "software inventory", "deviceId")
        cves = self._by_machine("/api/machines/SoftwareVulnerabilitiesByMachine", {"pageSize": _EXPORT_PAGE},
                                SYNC_LIMITS["vulns"], "vulnerabilities", "deviceId")
        extra = {what: self._by_machine(f"/api/machines/{path}", {"pageSize": _EXPORT_PAGE}, SYNC_LIMITS[kind], what, key)
                 for what, path, kind, key in _EXTRA_EXPORTS}
        if self.read_notes.get("software inventory") == "truncated":
            sw = None  # a cut-off export would shorten the last machine's list: keep every list as it is
        if sw is not None and extra.get("software without a product code") and \
                self.read_notes.get("software without a product code") != "truncated":
            more = extra["software without a product code"]
            sw = {mid: sw.get(mid, []) + [{k[:1].lower() + k[1:]: v for k, v in r.items()} for r in more.get(mid, [])]
                  for mid in {*sw, *more}}
        complete = self.read_notes.get("vulnerabilities") != "truncated"
        ids = {str(m.get("id")) for m in machines}
        self.unmatched = {what: n for what, rows in (("software inventory", sw), ("vulnerabilities", cves), *extra.items())
                          if rows and (n := sum(1 for k in rows if k not in ids))}
        return [_machine_to_device(m, isolated.get(m.get("id")), av, sw, cves, complete, extra) for m in machines]

    def _by_machine(self, path: str, params: Dict[str, Any], limit: int, what: str,
                    key: str) -> Optional[Dict[str, List[Dict[str, Any]]]]:
        """machine id -> rows of an extra Defender report; None when it could not be read (most often the app
        lacks that permission), so the asset keeps what it has instead of being wiped."""
        try:
            rows = self._list(path, params, limit, what)
        except Exception as exc:  # noqa: BLE001 - an optional report never fails the device sync
            logger.warning("Microsoft Defender %s not read: %s", what, exc)
            self.read_notes[what] = f"not read: {str(exc)[:200]}"
            return None
        if not rows and path != "/api/deviceavinfo":  # an unlicensed / not-yet-computed export answers empty:
            self.read_notes[what] = "empty: kept what the assets hold"  # never read that as "nothing installed / open"
            return None
        self.read_notes[what] = "truncated" if len(rows) >= limit else f"{len(rows)} rows"
        out: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(str(_f(r, key)), []).append(r)
        return out

    def _isolation_state(self) -> Dict[str, bool]:
        """machineId -> isolated, from the newest SUCCEEDED Isolate / Unisolate action."""
        latest: Dict[str, tuple] = {}
        for kind in ("Isolate", "Unisolate"):
            actions = self._list("/api/machineactions",
                                 {"$filter": f"type eq '{kind}' and status eq 'Succeeded'"}, 100000,
                                 "machine actions query")
            for a in actions:
                when, mid = str(a.get("lastUpdateDateTimeUtc") or a.get("creationDateTimeUtc") or ""), a.get("machineId")
                if mid and (mid not in latest or when > latest[mid][0]):
                    latest[mid] = (when, kind == "Isolate")
        return {mid: iso for mid, (_, iso) in latest.items()}

    def _list(self, path: str, params: Optional[Dict[str, Any]], limit: int, action: str) -> List[Dict[str, Any]]:
        """OData list: follow @odata.nextLink (same host only, so the bearer never leaves) up to `limit`."""
        base = self._base_url()
        url, rows = f"{base}{path}", []
        while url and len(rows) < limit:
            resp = requests.get(url, headers=self._auth_headers(), params=params, verify=self.verify_ssl, timeout=60)
            if resp.status_code == 401:
                resp = requests.get(url, headers=self._auth_headers(force_refresh=True), params=params,
                                    verify=self.verify_ssl, timeout=60)
            if resp.status_code != 200:
                raise RuntimeError(f"Microsoft Defender {action} failed ({resp.status_code}): {resp.text[:300]}")
            body = resp.json() or {}
            rows.extend(body.get("value") or [])
            nxt = body.get("@odata.nextLink")
            url, params = (nxt, None) if nxt and same_origin(nxt, base) else (None, None)
        return rows[:limit]


# (what, export path, SYNC_LIMITS kind, the export's device-id key)
# The docs' tables spell fields PascalCase, their JSON examples camelCase (as the existing exports): read both.
_EXTRA_EXPORTS = (("software without a product code", "SoftwareInventoryNoProductCodeByMachine", "software", "deviceId"),
                  ("hardware and firmware", "HardwareFirmwareInventoryByMachine", "software", "deviceId"),
                  ("browser extensions", "BrowserExtensionsInventoryByMachine", "software", "deviceId"),
                  ("secure configuration", "SecureConfigurationsAssessmentByMachine", "vulns", "deviceId"),
                  ("certificates", "certificateAssessmentByMachine", "software", "deviceId"))


def _f(r: Dict[str, Any], name: str) -> Any:
    """A field by its camelCase name, else its PascalCase spelling."""
    return r.get(name) if r.get(name) is not None else r.get(name[:1].upper() + name[1:])

_HEALTH = {"active": "online", "inactive": "inactive", "impairedcommunication": "unhealthy",
           "nosensordata": "unhealthy", "nosensordataimpairedcommunication": "unhealthy"}


def _machine_to_device(m: Dict[str, Any], isolated: Optional[bool], av=None, sw=None, cves=None,
                       complete: bool = True, extra=None) -> EndpointDevice:
    mid = str(m.get("id"))
    av_row = (av or {}).get(mid, [None])[0]
    programs = [_program(r) for r in sw[mid]] if sw is not None and mid in sw else None
    open_cves = [_cve(r) for r in cves.get(mid, [])] if cves is not None else None
    raw = dict(m)
    if av_row:
        raw["avHealth"] = {k: v for k, v in av_row.items() if k not in _AV_IDS}
    if programs is not None or open_cves is not None:
        raw["tvm"] = {k: v for k, v in {
            "programs": len(programs) if programs is not None else None,
            "end_of_support": sum(1 for p in programs or [] if p.get("end_of_support")) if programs is not None else None,
            "open_cves": len(open_cves) if open_cves is not None else None,
            "critical_cves": sum(1 for c in open_cves or [] if c["severity"] == "critical") if open_cves is not None else None,
        }.items() if v is not None}
    reads = _extra_blocks(mid, extra or {}, raw)
    dev = _device(m, isolated, raw)
    dev.software, dev.vulnerabilities, dev.vulnerabilities_complete = programs, open_cves, complete
    dev.host_reads = {**(_av_block(av_row) if av is not None else {}), **reads} or None
    return dev


def _extra_blocks(mid: str, extra: Dict[str, Any], raw: Dict[str, Any]) -> Dict[str, Any]:
    """The extra exports onto the machine record (Defender page) and the agent's firmware block."""
    def rows(what: str) -> Optional[List[Dict[str, Any]]]:
        got = extra.get(what)
        return None if got is None else got.get(mid, [])
    reads: Dict[str, Any] = {}
    hw = rows("hardware and firmware")
    if hw:
        kind = lambda r: str(_f(r, "componentType") or "").lower()  # noqa: E731
        system = next((r for r in hw if kind(r) in ("hardware", "system")), {})
        bios = next((r for r in hw if kind(r) in ("bios", "firmware")), {})
        raw["hardware"] = {"manufacturer": _f(system, "manufacturer"), "model": _f(system, "componentName"),
                           "bios_vendor": _f(bios, "manufacturer"), "bios_version": _f(bios, "componentVersion"),
                           "components": [f"{_f(r, 'componentType')}: {_f(r, 'manufacturer') or ''} "
                                          f"{_f(r, 'componentName') or ''} {_f(r, 'componentVersion') or ''}".strip()
                                          for r in hw]}
        if bios:
            reads["firmware"] = {"bios": {"vendor": _f(bios, "manufacturer") or "",
                                          "version": _f(bios, "componentVersion") or ""}}
    ext = rows("browser extensions")
    if ext is not None:
        raw["browser_extensions"] = {"total": len(ext), "high_risk": sum(
            1 for r in ext if str(_f(r, "extensionRisk") or "").lower() in ("high", "critical"))}
    cfg = rows("secure configuration")
    if cfg is not None:
        applicable = [r for r in cfg if _f(r, "isApplicable") is not False]
        failed = [r for r in applicable if _f(r, "isCompliant") is False]
        raw["secure_config"] = {"assessed": len(applicable), "failed": len(failed),
                                "high_impact_failed": sum(1 for r in failed if _num(_f(r, "configurationImpact")) >= 7),
                                "failed_names": sorted({str(_f(r, "configurationName")) for r in failed
                                                        if _f(r, "configurationName")})[:200]}
    certs = rows("certificates")
    if certs is not None:
        now = datetime.now(timezone.utc)
        exp = [_f(r, "expirationDate") or _f(r, "notAfter") for r in certs]
        raw["certificates"] = {"total": len(certs),
                               "expired": sum(1 for e in exp if e and _aware(_parse_ts(str(e))) < now)}
    return reads


_AV_IDS = ("id", "machineId", "computerDnsName", "osKind", "osPlatform", "osVersion", "rbacGroupId", "rbacGroupName")


def _program(r: Dict[str, Any]) -> Dict[str, Any]:
    """An export row as the agent's inventory item: Defender names are lower_snake ('google', 'chrome')."""
    vendor, name = str(r.get("softwareVendor") or "").strip(), str(r.get("softwareName") or "").strip()
    label = " ".join(w.capitalize() for w in f"{vendor} {name}".replace("_", " ").split())
    eos = str(r.get("endOfSupportStatus") or "").strip()
    return {"name": label or name, "version": r.get("softwareVersion") or None, "vendor": vendor or None,
            "source": "defender", **({"end_of_support": eos} if eos and eos.lower() not in ("none", "") else {})}


def _cve(r: Dict[str, Any]) -> Dict[str, Any]:
    """An open-CVE export row. Severity follows the register's rule (CVSS score first, then Defender's label)
    so the Defender tab's counts match the vulnerability register."""
    from grc.modules.pentest.dedup_tables import severity_from_cvss
    vendor, name = str(r.get("softwareVendor") or ""), str(r.get("softwareName") or "")
    label = _SEV_WORDS.get(str(r.get("vulnerabilitySeverityLevel") or "").lower(), "info")
    return {"cve": str(r.get("cveId") or "").strip(), "software": name, "vendor": vendor,
            "version": str(r.get("softwareVersion") or ""),
            "severity": (severity_from_cvss(r["cvssScore"]) if r.get("cvssScore") is not None else None) or label,
            "cvss": r.get("cvssScore"), "exploitability": r.get("exploitabilityLevel"),
            "fix": r.get("recommendedSecurityUpdate") or r.get("recommendedSecurityUpdateId"),
            "first_seen": r.get("firstSeenTimestamp")}


def _av_block(av: Optional[Dict[str, Any]]) -> Dict[str, Optional[Dict[str, Any]]]:
    """Antivirus health in the agent's platform_properties.defender shape. Only an ACTIVE Defender is written:
    in passive mode (another antivirus is primary, which Defender's report cannot name) or with no row, the
    block is {"defender": None} = drop the one this connector wrote before (an agent's own read stays)."""
    if not av or str(av.get("avMode")) != _AV_ACTIVE:
        return {"defender": None}
    data: Dict[str, Any] = {"antivirus_enabled": True, "engine_version": str(av.get("avEngineVersion") or ""),
                            "signature_version": str(av.get("avSignatureVersion") or ""),
                            "source": "Microsoft Defender for Endpoint"}
    if av.get("avSignaturePublishTime"):
        utc = lambda d: d if d.tzinfo else d.replace(tzinfo=timezone.utc)  # noqa: E731
        ref = _parse_ts(av["dataRefreshTimestamp"]) if av.get("dataRefreshTimestamp") else datetime.now(timezone.utc)
        data["signature_age_days"] = max(0, (utc(ref) - utc(_parse_ts(av["avSignaturePublishTime"]))).days)
    return {"defender": data}


def _device(m: Dict[str, Any], isolated: Optional[bool], raw: Dict[str, Any]) -> EndpointDevice:
    nics = [n for n in m.get("ipAddresses") or [] if isinstance(n, dict)]
    mac = next((n.get("macAddress") for n in nics if n.get("ipAddress") == m.get("lastIpAddress")), None)
    health = str(m.get("healthStatus") or "")
    return EndpointDevice(
        device_id=str(m.get("id")),
        host_name=m.get("computerDnsName"),
        ip_address=m.get("lastIpAddress") or m.get("lastExternalIpAddress"),
        mac_address=mac or (nics[0].get("macAddress") if nics else None),
        os_name=m.get("osPlatform"),
        agent_status=_HEALTH.get(health.lower(), health.lower() or None),
        isolated=bool(isolated),  # no successful Isolate on record = not isolated
        last_seen=_parse_ts(m["lastSeen"]) if m.get("lastSeen") else None,
        raw=raw,
    )


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            pass
    return datetime.now(timezone.utc)


def _severity(alert: Dict[str, Any]) -> str:
    word = alert.get("severity")
    if isinstance(word, str) and word.lower() in _SEV_WORDS:
        return _SEV_WORDS[word.lower()]
    return "info"


def _first_entity_ip(alert: Dict[str, Any]) -> Optional[str]:
    for entity in alert.get("entities") or []:
        if isinstance(entity, dict):
            ip = entity.get("ip") or entity.get("ipAddress")
            if ip:
                return ip
    return None


def _alert_to_event(alert: Dict[str, Any]) -> Optional[SecurityEvent]:
    alert_id = alert.get("id")
    return SecurityEvent(
        source_event_id=str(alert_id or _parse_ts(alert.get("alertCreationTime")).isoformat()),
        timestamp=_parse_ts(alert.get("alertCreationTime")),
        severity=_severity(alert),
        rule_name=alert.get("title") or "defender_alert",
        cve_ids=[],  # MDE alerts are detection-based; no CVE on the alert
        affected_host=alert.get("computerDnsName"),
        affected_ip=_first_entity_ip(alert),
        message=alert.get("description"),
        raw=alert,
    )


META = ProviderMeta(
    provider="defender",
    label="Microsoft Defender for Endpoint",
    category="edr",
    description="Pull recent endpoint alerts and the device inventory (sensor health, network isolation) from Microsoft Defender for Endpoint (MDE). High-severity alerts on hosts in the asset register surface as active-threat signals.",
    auth_method="client_credentials",
    fields=[
        ProviderField(key="api_base", label="MDE API Base URL", kind="url",
                      placeholder="https://api.securitycenter.microsoft.com",
                      help_text="Defender for Endpoint API base URL. Leave as the "
                                "default unless your tenant uses a regional endpoint.",
                      required=False,
                      is_credential=False),
        ProviderField(key="tenant_id", label="Azure AD Tenant ID",
                      kind="text", required=True, is_credential=False,
                      help_text="Directory (tenant) ID of the Azure AD app registration."),
        ProviderField(key="client_id", label="Application (Client) ID",
                      kind="text", required=True,
                      help_text="Application (client) ID of the Azure AD app registration."),
        ProviderField(key="client_secret", label="Client Secret",
                      kind="password", required=True,
                      help_text="Client secret value for the app registration (shown once on creation)."),
    ],
    adapter_cls=DefenderAdapter,
    oauth_scopes=["Alert.Read.All", "Machine.Read.All", "Software.Read.All", "Vulnerability.Read.All"],
    docs_url="https://learn.microsoft.com/en-us/defender-endpoint/api/exposed-apis-list",
)
