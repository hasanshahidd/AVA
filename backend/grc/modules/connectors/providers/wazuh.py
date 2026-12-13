"""Wazuh adapter — SIEM inbound.

Wazuh 4.x splits two APIs:
  * the manager API (:55000, JWT from /security/user/authenticate), used by
    test_connection to prove the manager credentials;
  * the Wazuh indexer (OpenSearch, :9200, HTTP basic), where alerts actually
    live in the `wazuh-alerts-*` indices. The manager API has NO alerts
    endpoint, so events are pulled with an indexer `_search`.

Only alerts at or above `min_rule_level` (default 7) are pulled, newest first, paged
with search_after (from/size stops at OpenSearch's 10,000-hit window); vulnerability detector alerts carry their
CVE in `data.vulnerability.cve`, network alerts their source address in `data.srcip`.

Per agent (manager API, spec v4.14): the whole GET /agents record, EVERY SCA policy result (GET /sca/{id}; the
worst one stays the scored "sca"), and the syscollector inventory: hardware, os, packages, hotfixes, ports,
processes, netiface, netaddr. The inventory is read in bulk from GET /experimental/syscollector/{kind} (needs
`experimental_features: true` in the API config) and else per agent from GET /syscollector/{id}/{kind}. The
syscollector users / groups lists are not read (people: owner rule).
Vulnerabilities (Wazuh 4.8+): the indexer's `wazuh-states-vulnerabilities-*` state index (scroll); before 4.8,
GET /vulnerability/{agent_id}. The open CVEs go to the vulnerability register.
Rate limit: the manager API allows `max_request_per_minute` (300 by default) across ALL users, so manager calls
are spaced to 250 a minute and a 429 is retried.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from itertools import islice
from typing import Any, Dict, List, Optional, Set

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._common import find_cves, http_error, iso_z, parse_ts

logger = logging.getLogger(__name__)

_PAGE = 500
_INV_PAGE = 10_000      # syscollector page size (the API accepts up to 100,000)
_VULN_PAGE = 10_000     # indexer scroll page
_THROTTLE = rep.Throttle(per_minute=250)  # under the manager's default 300 requests a minute (all users)
_INVENTORY = ("hardware", "os", "packages", "hotfixes", "ports", "processes", "netiface", "netaddr")


class WazuhAdapter(SiemAdapter):
    provider = "wazuh"

    def _token(self) -> str:
        token = self.oauth_tokens.get("jwt")
        if token:
            return token
        user = self.credentials.get("username") or "wazuh"
        pwd = self.credentials.get("password")
        if not pwd:
            raise RuntimeError("Wazuh credentials missing password")
        resp = requests.post(
            f"{self.console_url}/security/user/authenticate",
            auth=(user, pwd),
            verify=self.verify_ssl,
            timeout=20,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Wazuh auth failed ({resp.status_code}): {resp.text[:200]}"
            )
        token = resp.json().get("data", {}).get("token")
        if not token:
            raise RuntimeError("Wazuh auth returned no token")
        self.oauth_tokens["jwt"] = token
        return token

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self._token()}"}

    def test_connection(self) -> ConnectionTestResult:
        self.oauth_tokens.pop("jwt", None)  # manager JWTs expire in 15 min; never reuse a stored one
        try:
            resp = requests.get(
                f"{self.console_url}/",
                headers=self._headers(),
                verify=self.verify_ssl,
                timeout=20,
            )
            if resp.status_code == 200:
                api_version = (resp.json().get("data") or {}).get("api_version")
                # Alerts come from the indexer, so prove that login too.
                url, auth = self._indexer()
                idx = requests.get(f"{url}/", auth=auth, verify=self.verify_ssl, timeout=20)
                if idx.status_code != 200:
                    return ConnectionTestResult(
                        success=False,
                        message=f"Wazuh manager OK, but the indexer returned {idx.status_code}.",
                    )
                return ConnectionTestResult(
                    success=True,
                    message="Wazuh manager and indexer reachable.",
                    server_version=str(api_version) if api_version else None,
                )
            return ConnectionTestResult(
                success=False,
                message=f"Wazuh returned {resp.status_code}: {resp.text[:200]}",
            )
        except Exception as exc:
            return ConnectionTestResult(success=False, message=str(exc))

    def _indexer(self):
        url = (self.config.get("indexer_url") or "").rstrip("/")
        pwd = self.credentials.get("indexer_password")
        if not url or not pwd:
            raise RuntimeError("Wazuh indexer URL and password are required to pull alerts")
        return url, (self.credentials.get("indexer_username") or "admin", pwd)

    def fetch_events(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[SecurityEvent]:
        url, auth = self._indexer()
        try:
            min_level = int(self.config.get("min_rule_level") or 7)
        except (TypeError, ValueError):
            min_level = 7
        filters: List[Dict[str, Any]] = [{"range": {"rule.level": {"gte": min_level}}}]
        if since:
            filters.append({"range": {"timestamp": {"gt": iso_z(since)}}})
        limit = max(1, limit)
        hits: List[Dict[str, Any]] = []
        after: Optional[List[Any]] = None
        while len(hits) < limit:  # search_after paging: from/size cannot pass 10,000 hits
            size = min(_PAGE, limit - len(hits))
            body: Dict[str, Any] = {"from": 0, "size": size, "query": {"bool": {"filter": filters}},
                                    # `id` (keyword in the wazuh-alerts template) breaks timestamp ties
                                    "sort": [{"timestamp": {"order": "desc"}},
                                             {"id": {"order": "asc", "unmapped_type": "keyword"}}]}
            if after:
                body["search_after"] = after
            resp = requests.post(f"{url}/wazuh-alerts-*/_search", auth=auth, json=body,
                                 verify=self.verify_ssl, timeout=60)
            if resp.status_code != 200:
                raise http_error("Wazuh indexer search", resp)
            batch = ((resp.json() or {}).get("hits") or {}).get("hits") or []
            hits.extend(batch)
            after = batch[-1].get("sort") if batch else None
            if len(batch) < size or not after:
                break
        return [_hit_to_event(h) for h in hits[:limit]]

    # ─── device list: manager API agents + their SCA (CIS) score ──────
    devices_optional = True  # the indexer alerts still sync when the manager user cannot list agents

    def _mget(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Manager API GET; one re-login on 401 (JWTs live 15 minutes)."""
        for attempt in (0, 1):
            def get():
                _THROTTLE.wait()
                return requests.get(f"{self.console_url}{path}", headers=self._headers(), params=params,
                                    verify=self.verify_ssl, timeout=60)
            resp = rep.with_retry(get)
            if resp.status_code == 401 and attempt == 0:
                self.oauth_tokens.pop("jwt", None)
                continue
            if resp.status_code != 200:
                raise http_error(f"Wazuh GET {path}", resp)
            return resp.json() or {}
        return {}

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        agents: List[Dict[str, Any]] = []
        while len(agents) < limit:
            data = self._mget("/agents", {"limit": _PAGE, "offset": len(agents)}).get("data") or {}
            batch = [a for a in data.get("affected_items") or [] if isinstance(a, dict)]
            agents.extend(batch)
            if len(batch) < _PAGE:
                break
        endpoints = [a for a in agents[:limit] if str(a.get("id")) != "000"]  # 000 = the manager itself
        rep.start(self)
        # SCA is one call per agent: a bounded share per sync (the rest follow next sync); the shared throttle
        # keeps the threads under the manager's rate limit.
        rot = rep.rotation(self, "sca per agent", endpoints, key=lambda a: a.get("id"))
        sca: Dict[str, Optional[List[Dict[str, Any]]]] = {}
        it = iter(rot)
        with ThreadPoolExecutor(max_workers=_SCA_WORKERS) as pool:
            while batch := [str(a.get("id")) for a in islice(it, _SCA_WORKERS)]:
                sca.update(zip(batch, pool.map(self._sca, batch)))
        rep.finish(self, rot)
        devices = []
        for a in endpoints:
            aid = str(a.get("id"))
            d = _agent_to_device({**a, **_sca_fields(sca[aid])} if aid in sca else a)
            d.partial = aid not in sca  # SCA read on a later sync: the asset keeps its earlier SCA fields
            devices.append(d)
        self._extra_reads(devices)
        return devices

    def _sca(self, agent_id: str) -> Optional[List[Dict[str, Any]]]:
        """Every SCA policy result of the agent; None when it could not be read."""
        try:
            items = (self._mget(f"/sca/{agent_id}").get("data") or {}).get("affected_items") or []
        except Exception:  # noqa: BLE001 - a missing SCA result must not drop the agent
            return None
        return [p for p in items if isinstance(p, dict)]

    # ─── syscollector inventory + vulnerabilities (optional) ─────────

    def _extra_reads(self, devices: List[EndpointDevice]) -> None:
        ids = [d.device_id for d in devices]
        inv: Dict[str, Optional[Dict[str, List[Dict[str, Any]]]]] = {}
        per_agent: List[str] = []
        for kind in _INVENTORY:
            what = f"syscollector {kind}"
            rows = rep.optional_report(self, what, lambda k=kind: self._pages(f"/experimental/syscollector/{k}",
                                                                              SYNC_LIMITS["software"]), kind="software")
            if rows is None and self.read_notes[what].startswith("not read"):
                per_agent.append(kind)  # bulk needs `experimental_features: true`; else read per agent below
                continue
            inv[kind] = None if rows is None or rep.truncated(self, what) else \
                rep.group(rows, lambda r: r.get("agent_id"))
            rep.count_unmatched(self, what, inv[kind], ids)
        read_inv = self._inventory_per_agent(per_agent, ids, inv) if per_agent else None
        self._vuln_read: Optional[Set[str]] = None
        vulns = rep.optional_report(self, "vulnerabilities", lambda: self._vulnerabilities(ids), kind="vulns",
                                    empty_is_unknown=False)
        by_agent = rep.group(vulns, lambda r: r.get("agent_id"))
        rep.count_unmatched(self, "vulnerabilities", by_agent, ids)
        complete = not rep.truncated(self, "vulnerabilities")
        for d in devices:
            read_vulns = vulns is not None and (self._vuln_read is None or d.device_id in self._vuln_read)
            _attach(d, {k: (None if rows is None else rows.get(d.device_id)) for k, rows in inv.items()},
                    by_agent.get(d.device_id, []) if read_vulns else None, complete)
            d.partial = d.partial or (read_inv is not None and d.device_id not in read_inv) or (
                vulns is not None and not read_vulns)

    def _pages(self, path: str, limit: int) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if path.endswith(("/hardware", "/os")) and not path.startswith("/experimental"):
            # the per-agent hardware / os calls take no paging parameters (one row each)
            return [r for r in (self._mget(path).get("data") or {}).get("affected_items") or [] if isinstance(r, dict)]
        while len(out) < limit:
            data = self._mget(path, {"offset": len(out), "limit": _INV_PAGE}).get("data") or {}
            batch = [r for r in data.get("affected_items") or [] if isinstance(r, dict)]
            out.extend(batch)
            if len(batch) < _INV_PAGE or len(out) >= int(data.get("total_affected_items") or 0):
                break
        return out[:limit]

    def _inventory_per_agent(self, kinds: List[str], ids: List[str], inv: Dict[str, Any]) -> Set[str]:
        """The syscollector kinds the bulk read refused, per agent (GET /syscollector/{id}/{kind}): every kind for a
        bounded share of the agents each sync, the rest on the next ones. A kind refused for an agent is not read
        for any (noted). Fills inv[kind] = {agent_id: rows}; returns the agents read."""
        rot = rep.rotation(self, "syscollector per agent", ids, key=str)
        got: Dict[str, Dict[str, List[Dict[str, Any]]]] = {k: {} for k in kinds}
        failed: Dict[str, str] = {}
        for agent_id in rot:
            for kind in kinds:
                if kind in failed:
                    continue
                try:
                    rows = self._pages(f"/syscollector/{agent_id}/{kind}", SYNC_LIMITS["software"])
                except Exception as exc:  # noqa: BLE001 - an optional report never fails the device sync
                    failed[kind] = str(exc)[:200]
                    continue
                if rows:  # an empty answer is "not measured", never "nothing installed"
                    got[kind][agent_id] = [{**r, "agent_id": r.get("agent_id") or agent_id} for r in rows]
        read = rot.read_keys
        rep.finish(self, rot)
        for kind in kinds:
            what = f"syscollector {kind}"
            if kind in failed:
                self.read_notes[what], inv[kind] = f"not read: {failed[kind]}", None
            else:
                self.read_notes[what] = f"{sum(map(len, got[kind].values()))} rows (per agent)"
                inv[kind] = {a: rows for a, rows in got[kind].items() if a in read}
        return read

    def _vulnerabilities(self, ids: List[str]) -> List[Dict[str, Any]]:
        """Open CVEs per agent: the 4.8+ state index, else the pre-4.8 manager endpoint (a bounded share of the
        agents per sync; self._vuln_read = the agents read)."""
        try:
            return self._scroll("wazuh-states-vulnerabilities-*")
        except LookupError:  # no state index: a manager before 4.8
            rot = rep.rotation(self, "vulnerabilities per agent", ids, key=str)
            out: List[Dict[str, Any]] = []
            for agent_id in rot:
                out += [{**_legacy_vuln(r), "agent_id": agent_id}
                        for r in self._pages(f"/vulnerability/{agent_id}", SYNC_LIMITS["vulns"] - len(out))]
                if len(out) >= SYNC_LIMITS["vulns"]:
                    break  # this agent counts as not read: its rows are dropped below and read next sync
            self._vuln_read = rot.read_keys
            rep.finish(self, rot)
            return [r for r in out if r["agent_id"] in self._vuln_read]

    def _scroll(self, index: str) -> List[Dict[str, Any]]:
        """Every vulnerability state document, each page converted as it arrives (raw hits are not kept)."""
        url, auth = self._indexer()
        resp = requests.post(f"{url}/{index}/_search", params={"scroll": "2m"}, auth=auth, verify=self.verify_ssl,
                             json={"size": _VULN_PAGE, "query": {"match_all": {}}}, timeout=120)
        if resp.status_code == 404 or (resp.status_code == 200 and
                                       ((resp.json() or {}).get("_shards") or {}).get("total") == 0):
            raise LookupError(index)  # no such index (a wildcard matching nothing answers 0 shards)
        hits: List[Dict[str, Any]] = []
        sid = None
        try:
            while True:
                if resp.status_code != 200:
                    raise http_error("Wazuh indexer vulnerability search", resp)
                body = resp.json() or {}
                sid, batch = body.get("_scroll_id"), (body.get("hits") or {}).get("hits") or []
                hits.extend(_state_vuln(h.get("_source") or {}) for h in batch)
                del body
                if not batch or not sid or len(hits) >= SYNC_LIMITS["vulns"]:
                    break
                resp = requests.post(f"{url}/_search/scroll", auth=auth, verify=self.verify_ssl, timeout=120,
                                     json={"scroll": "2m", "scroll_id": sid})
        finally:
            if sid:  # free the scroll context; a failure here only lets it time out
                try:
                    requests.delete(f"{url}/_search/scroll", auth=auth, verify=self.verify_ssl, timeout=20,
                                    json={"scroll_id": sid})
                except Exception:  # noqa: BLE001
                    pass
        return hits[:SYNC_LIMITS["vulns"]]


_SCA_WORKERS = 8


def _sca_fields(policies: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Every SCA policy result on the record; the worst (lowest score) stays the scored `sca`."""
    if policies is None:
        return {"sca": None}
    scored = [p for p in policies if p.get("score") is not None]
    worst = dict(min(scored, key=lambda p: float(p.get("score") or 0))) if scored else None
    return {"sca": worst, "sca_policies": policies,
            "sca_summary": {"policies": len(policies),
                            "failed_checks": sum(int(p.get("fail") or 0) for p in policies),
                            "below_50": sum(1 for p in scored if float(p.get("score") or 0) < 50)}}


def _state_vuln(doc: Dict[str, Any]) -> Dict[str, Any]:
    """One wazuh-states-vulnerabilities document (Wazuh 4.8+ vulnerability detection)."""
    v, pkg = doc.get("vulnerability") or {}, doc.get("package") or {}
    return {"agent_id": str((doc.get("agent") or {}).get("id") or ""),
            **rep.cve(v.get("id"), software=pkg.get("name"), version=pkg.get("version"), severity=v.get("severity"),
                      cvss=(v.get("score") or {}).get("base"),
                      exploitability="under evaluation" if v.get("under_evaluation") else None,
                      first_seen=v.get("detected_at"))}


def _legacy_vuln(r: Dict[str, Any]) -> Dict[str, Any]:
    """One GET /vulnerability/{agent_id} row (Wazuh before 4.8)."""
    return rep.cve(r.get("cve"), software=r.get("name"), version=r.get("version"), severity=r.get("severity"),
                   cvss=r.get("cvss3_score") or r.get("cvss2_score"), first_seen=r.get("detection_time"))


def _attach(d: EndpointDevice, inv: Dict[str, Optional[List[Dict[str, Any]]]],
            vulns: Optional[List[Dict[str, Any]]], complete: bool) -> None:
    """Syscollector + vulnerabilities onto the device: its own record (Wazuh page) + the agent's shapes."""
    reads: Dict[str, Any] = {}
    hw = (inv.get("hardware") or [None])[0]
    if hw:
        cpu, ram = hw.get("cpu") or {}, hw.get("ram") or {}
        if hw.get("board_serial"):
            reads["firmware"] = {"motherboard": {"serial": hw["board_serial"]}}
        if cpu:
            reads["cpu"] = {"model": cpu.get("name"), "logical_processors": cpu.get("cores"), "clock_mhz": cpu.get("mhz")}
        if ram.get("total"):
            reads["memory"] = {"total_gb": round(float(ram["total"]) / 1024 / 1024, 1)}  # syscollector reports KB
        d.raw["hardware"] = hw
    os_ = (inv.get("os") or [None])[0]
    if os_:
        o = os_.get("os") or {}
        reads["os"] = {"version": o.get("version"), "build": o.get("build"), "architecture": os_.get("architecture"),
                       "edition": o.get("name")}
        if os_.get("hostname"):
            reads["identity"] = {"hostname": os_["hostname"]}
        d.raw["syscollector_os"] = {k: v for k, v in os_.items() if k != "agent_id"}
    pkgs = inv.get("packages")
    if pkgs is not None:
        d.software = [rep.program(r.get("name"), r.get("version"), r.get("vendor"), "wazuh",
                                  architecture=r.get("architecture"), format=r.get("format"),
                                  install_date=r.get("install_time"), location=r.get("location"))
                      for r in pkgs if r.get("name")]
        d.raw["packages"] = len(d.software)
    kbs = inv.get("hotfixes")
    if kbs:
        reads["windows_update"] = rep.hotfixes(r.get("hotfix") for r in kbs)
    nets = _network(inv.get("netiface"), inv.get("netaddr"))
    if nets:
        reads["network"] = nets
        d.mac_address = d.mac_address or next((n["mac"] for n in nets if n.get("mac") and n.get("ipv4")), None)
    ports = inv.get("ports")
    if ports is not None:
        listening = [p for p in ports if str(p.get("state") or "").lower() == "listening" or
                     str(p.get("protocol") or "").startswith("udp")]
        d.raw["ports"] = {"listening": len(listening), "list": sorted({
            f"{p.get('protocol')}/{(p.get('local') or {}).get('port')} {p.get('process') or ''}".strip()
            for p in listening})[:500]}
    procs = inv.get("processes")
    if procs is not None:
        d.raw["processes"] = {"running": len(procs), "names": sorted({str(p.get("name")) for p in procs if p.get("name")})[:500]}
    if vulns is not None:
        d.vulnerabilities, d.vulnerabilities_complete = [{k: v for k, v in c.items() if k != "agent_id"}
                                                         for c in vulns if c.get("cve")], complete
        d.raw["vulnerabilities"] = {**(rep.cve_summary(d.vulnerabilities) or {}),
                                    "cves": sorted({c["cve"] for c in d.vulnerabilities})}
    d.host_reads = {k: {x: y for x, y in v.items() if y not in (None, "")} if isinstance(v, dict) else v
                    for k, v in reads.items()} or None


def _network(ifaces: Optional[List[Dict[str, Any]]], addrs: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """netiface + netaddr as the agent's network list ({name, mac, ipv4[], ipv6[], ...})."""
    if not ifaces:
        return []
    by_if: Dict[str, List[Dict[str, Any]]] = {}
    for a in addrs or []:
        by_if.setdefault(str(a.get("iface")), []).append(a)
    out = []
    for i in ifaces:
        mine = by_if.get(str(i.get("name")), [])
        mac = i.get("mac") if str(i.get("mac") or "").strip("0:") else None
        out.append({"name": i.get("name"), "description": i.get("type"), "mac": mac, "state": i.get("state"),
                    "mtu": i.get("mtu"),
                    "ipv4": [a.get("address") for a in mine if str(a.get("proto")).lower() == "ipv4" and a.get("address")],
                    "ipv6": [a.get("address") for a in mine if str(a.get("proto")).lower() == "ipv6" and a.get("address")],
                    "subnet": next((a.get("netmask") for a in mine if str(a.get("proto")).lower() == "ipv4"), None)})
    return out
_AGENT_STATUS = {"active": "online", "disconnected": "offline", "never_connected": "missing", "pending": "pending"}


def _agent_to_device(a: Dict[str, Any]) -> EndpointDevice:
    os_ = a.get("os") if isinstance(a.get("os"), dict) else {}
    ip = a.get("ip") if a.get("ip") not in (None, "", "any") else None
    seen = a.get("lastKeepAlive")
    return EndpointDevice(
        device_id=str(a.get("id")), host_name=a.get("name"), ip_address=ip,
        os_name=" ".join(x for x in (os_.get("name"), os_.get("version")) if x) or None,
        agent_status=_AGENT_STATUS.get(str(a.get("status") or "").lower()),
        last_seen=parse_ts(seen) if seen and not str(seen).startswith("9999") else None,
        raw=a)


def _hit_to_event(hit: Dict[str, Any]) -> SecurityEvent:
    it = hit.get("_source") or {}
    rule = it.get("rule") or {}
    data = it.get("data") or {}
    vuln = data.get("vulnerability") or {}
    agent = it.get("agent") or {}
    return SecurityEvent(
        source_event_id=str(it.get("id") or hit.get("_id")),
        timestamp=parse_ts(it.get("timestamp")),
        severity=_sev_from_level(rule.get("level")),
        rule_name=rule.get("description") or "wazuh_alert",
        cve_ids=find_cves(vuln.get("cve"), rule.get("description")),
        affected_host=agent.get("name"),
        affected_ip=data.get("srcip"),  # decoded source address; agent.ip is the host itself, not the source
        message=it.get("full_log") or rule.get("description"),
        user=data.get("srcuser") or data.get("dstuser"),
        raw=it,
    )


def _sev_from_level(level: Any) -> str:
    try:
        lvl = int(level)
    except Exception:
        return "info"
    if lvl >= 13: return "critical"
    if lvl >= 10: return "high"
    if lvl >= 7:  return "medium"
    if lvl >= 4:  return "low"
    return "info"


META = ProviderMeta(
    provider="wazuh",
    label="Wazuh",
    category="siem",
    description="Open-source XDR/SIEM. Pull alerts and correlate active exploitation against vulnerabilities.",
    auth_method="basic",
    fields=[
        ProviderField(key="console_url", label="Wazuh API URL",
                      kind="url", placeholder="https://wazuh.example.com:55000",
                      is_credential=False),
        ProviderField(key="username", label="Username",
                      kind="text", required=False, placeholder="wazuh"),
        ProviderField(key="password", label="Password",
                      kind="password", required=True),
        ProviderField(key="indexer_url", label="Wazuh indexer URL",
                      kind="url", placeholder="https://wazuh-indexer.example.com:9200",
                      help_text="Alerts are stored in the indexer (wazuh-alerts-*), not the manager API.",
                      is_credential=False),
        ProviderField(key="indexer_username", label="Indexer username",
                      kind="text", required=False, placeholder="admin"),
        ProviderField(key="indexer_password", label="Indexer password",
                      kind="password", required=True),
        ProviderField(key="min_rule_level", label="Minimum rule level",
                      kind="text", required=False, placeholder="7",
                      help_text="Only alerts at or above this Wazuh rule level are pulled.",
                      is_credential=False),
    ],
    adapter_cls=WazuhAdapter,
    docs_url="https://documentation.wazuh.com/current/user-manual/api/reference.html",
)
