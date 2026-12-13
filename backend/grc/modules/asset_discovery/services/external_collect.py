"""External attack-surface discovery — the outside-in collector (EASM).

Everything else in asset_discovery is inside-out: you hand it a CIDR you already
own and it sweeps hosts you can already reach. This is the inverse. It starts
from nothing but a domain you own and finds the internet-facing names and
addresses that carry it — including the ones nobody put on a list.

Keyless baseline source: Certificate Transparency (crt.sh). Every TLS certificate
issued for a subdomain is logged publicly and permanently; querying that log is
the single richest zero-credential way to enumerate a domain's public names. No
API key, no packet sent to the target.

Stage 4 adds keyed passive sources (Shodan / Censys / SecurityTrails), each
gated behind a connector-managed API key and UNIONed in on top of crt.sh with
port/service/CPE enrichment. They run only when creds are supplied, so the
keyless crt.sh path stays byte-identical when none are configured. Still to
come: an active httpx/nuclei probe.

The split below is deliberate and load-bearing for testing:
  * parse_crtsh_names()  — PURE: crt.sh JSON -> clean in-scope hostname set. No I/O.
  * fetch_crtsh()        — thin HTTP wrapper around crt.sh.
  * resolve_a()          — thin DNS wrapper (A records).
  * collect_domain()     — orchestrates the three into observation-shaped dicts.
Only the pure function can be wrong without a network, so only it needs a test
(see _selfcheck at the bottom — run this file directly to exercise it).

What collect_domain returns is NOT written here. Each dict is shaped to become a
DiscoveryObservation; the executor wiring + the resolver carve-out that turns
these into internet_facing, evidence-only ITAssets land in Stage 2.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Set

import requests

from grc.modules.connectors import guarded_http as _ghttp

logger = logging.getLogger(__name__)

CRTSH_URL = "https://crt.sh/"
# crt.sh can be slow under load; a network sweep already tolerates minute-scale
# waits, so a generous read timeout is fine. Retry/backoff is a Stage 2 concern.
DEFAULT_TIMEOUT = 30
# Cap names processed per run so one very large domain can't write unbounded
# observation rows or hold the executor's DB transaction open through a long
# sequential DNS pass. Not silent — collect_domain logs when it truncates.
DEFAULT_MAX_NAMES = 2000
_HEADERS = {"User-Agent": "complywerse-easm/1.0 (+asset-discovery)"}


def _norm_domain(domain: str) -> str:
    """Reduce whatever was passed to a bare registrable name: no scheme, no path,
    no leading wildcard or dot. The router already validates saved scopes, but
    this function is also called directly (CLI/tests), so it defends itself."""
    d = (domain or "").strip().lower()
    if "://" in d:
        d = d.split("://", 1)[1]
    d = d.split("/", 1)[0].lstrip(".")
    if d.startswith("*."):
        d = d[2:]
    return d


def _norm_name(name: str) -> str:
    """Normalize one candidate hostname the way crt.sh names are normalized:
    lowercase, strip surrounding whitespace, drop a trailing dot and a leading
    wildcard label. Returns "" for junk. Shared by every source so a name from
    Shodan/Censys/SecurityTrails is folded on the same key as its crt.sh twin."""
    n = (name or "").strip().lower().rstrip(".")
    if n.startswith("*."):
        n = n[2:]
    return n


def _in_scope(name: str, domain: str) -> bool:
    """True if `name` is the apex `domain` itself or a true subdomain of it.
    The dotted-suffix check stops "notexample.com" matching "example.com". This
    is the hard scope boundary applied to EVERY source's names, so no passive
    source (which may return names for co-hosted or shared-cert domains) can
    ever widen the surface past the seed."""
    return name == domain or name.endswith("." + domain)


def parse_crtsh_names(rows: List[Dict[str, Any]], domain: str) -> Set[str]:
    """crt.sh JSON rows -> the set of hostnames at or under `domain`.

    Handles the three shapes crt.sh actually emits: `common_name` (one name) and
    `name_value` (newline-separated SANs), wildcards (`*.api.x` -> `api.x`, a real
    zone that exists), and trailing dots / mixed case. Anything outside the seed
    domain — a SAN for an unrelated org sharing a cert — is dropped, so the seed
    is a hard scope boundary, not a hint."""
    domain = _norm_domain(domain)
    out: Set[str] = set()
    for row in rows or []:
        candidates: List[str] = []
        cn = row.get("common_name")
        if cn:
            candidates.append(cn)
        nv = row.get("name_value")
        if nv:
            candidates.extend(nv.split("\n"))
        for name in candidates:
            n = _norm_name(name)
            if not n:
                continue
            if _in_scope(n, domain):
                out.add(n)
    return out


def fetch_crtsh(domain: str, *, timeout: int = DEFAULT_TIMEOUT,
                retries: int = 2) -> List[Dict[str, Any]]:
    """Query crt.sh for every certificate naming a subdomain of `domain`.
    Returns the raw JSON rows (parse them with parse_crtsh_names).

    crt.sh is frequently overloaded and 502/503s on a perfectly valid query, so
    retry a couple of times with a short backoff before giving up — otherwise a
    transient blip fails an entire keyless run. A hard failure still raises, which
    collect_domain turns into an honest job failure, not a silent empty result."""
    domain = _norm_domain(domain)
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            resp = requests.get(
                CRTSH_URL,
                params={"q": f"%.{domain}", "output": "json"},
                headers=_HEADERS,
                timeout=timeout,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # 502/503/timeout/malformed JSON — all retryable
            last_exc = exc
            if attempt < retries:
                time.sleep(2 * (attempt + 1))  # 2s, then 4s
    raise last_exc


def fetch_certspotter(domain: str, *, timeout: int = DEFAULT_TIMEOUT) -> List[str]:
    """KEYLESS fallback for crt.sh (which 502s constantly). Returns a flat list of
    FULL FQDNs pooled across every issuance — already qualified, no label-join
    needed (unlike SecurityTrails); scope/normalize happens downstream in
    _merge_names like every other source.

    `GET /v1/issuances?domain=…&include_subdomains=true&expand=dns_names`. Keyless,
    so the free tier is rate-limited to ~tens/hour — one page only, no paging.
    Raises on a hard failure, same contract as fetch_crtsh, so collect_domain can
    fall through to an honest failure when both keyless CT sources are down."""
    domain = _norm_domain(domain)
    resp = requests.get(
        "https://api.certspotter.com/v1/issuances",
        params={"domain": domain, "include_subdomains": "true", "expand": "dns_names"},
        headers=_HEADERS,
        timeout=timeout,
    )
    resp.raise_for_status()
    return [name for issuance in (resp.json() or [])
            for name in (issuance.get("dns_names") or [])]


# ─── Keyed passive sources (Stage 4) ────────────────────────────────
# Each returns a flat list of candidate records shaped for _merge_names:
#   {"name": str, "ips": [...], "open_ports": [...], "services": [...], "cpes": [...],
#    "vendor": {...}, "vendor_raw": {...}}
# Only "name" is required; enrichment keys are optional. "vendor_raw" is everything the vendor sent
# about the name; "vendor" is the record its registered asset fields (connectors/asset_fields.py) are
# read from (the same record unless the fetcher folds several, e.g. Shodan banners per host). The
# resolver writes both as the asset's connector_<provider> card. Whois text is never kept.
# No scoping/normalizing here — _merge_names applies _norm_name + _in_scope uniformly to every source.
# They go through the connectors' guarded HTTP layer (URL check + pinned socket)
# and raise a clean RuntimeError on a hard failure; collect_domain isolates each
# call so one dead provider can't sink the others.

_MAX_SOURCE_PAGES = 10  # per-source paging cap; DEFAULT_MAX_NAMES still bounds the merged set


def _vendor_call(vendor: str, method: str, url: str, *, timeout: int, **kw) -> Any:
    """One keyed-source request -> parsed JSON. Errors carry the vendor and status
    only: the request (whose URL may hold the key, e.g. Shodan/FOFA `?key=`) is
    never echoed into the message or a chained traceback in the logs."""
    kw["headers"] = {**_HEADERS, **(kw.get("headers") or {})}
    try:
        resp = _ghttp.request(method, url, timeout=timeout, allow_redirects=False, **kw)
    except _ghttp.RequestException as exc:
        raise RuntimeError(f"{vendor}: request failed ({type(exc).__name__})") from None
    if resp.status_code >= 400:
        raise RuntimeError(f"{vendor} returned HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise RuntimeError(f"{vendor} returned a non-JSON body") from None


def _no_whois(rec: Any) -> Dict[str, Any]:
    """The vendor record minus its whois block (registrant names / e-mails are personal data)."""
    return {k: v for k, v in rec.items() if k != "whois"} if isinstance(rec, dict) else {}


def fetch_shodan(domain: str, api_key: Optional[str], *,
                 timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """Shodan passive DNS (subdomains) + host-search enrichment.

    `GET /dns/domain/{domain}?page=n` yields the name list (`subdomains[]` bare
    labels and `data[].subdomain`), 100 records a page while `more` is true;
    `GET /shodan/host/search?query=hostname:{domain}&page=n` (100 matches a page,
    `total` overall) adds open ports / product / CPE per match that carries an
    in-scope hostname. The enrichment is isolated so its failure never loses the names."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("Shodan API key missing")
    records: List[Dict[str, Any]] = []

    for page in range(1, _MAX_SOURCE_PAGES + 1):
        body = _vendor_call("Shodan", "GET", f"https://api.shodan.io/dns/domain/{domain}",
                            params={"key": api_key, "page": page}, timeout=timeout) or {}
        for label in body.get("subdomains") or []:
            records.append({"name": f"{label}.{domain}" if label else domain})
        for entry in body.get("data") or []:
            sub = (entry.get("subdomain") or "").strip()
            rec: Dict[str, Any] = {"name": f"{sub}.{domain}" if sub else domain}
            if entry.get("type") in ("A", "AAAA") and entry.get("value"):
                rec["ips"] = [entry["value"]]
            records.append(rec)
        if not body.get("more"):
            break

    hosts: Dict[str, Dict[str, Any]] = {}
    try:
        for page in range(1, _MAX_SOURCE_PAGES + 1):
            body = _vendor_call("Shodan", "GET", "https://api.shodan.io/shodan/host/search",
                                params={"key": api_key, "query": f"hostname:{domain}", "page": page,
                                        "minify": "false"},  # full banners (the default truncates)
                                timeout=timeout) or {}
            matches = body.get("matches") or []
            for m in matches:
                svc = {k: m.get(k) for k in ("port", "transport", "product", "version")
                       if m.get(k) is not None}
                for h in m.get("hostnames") or []:  # can't key enrichment without a name
                    records.append({
                        "name": h,
                        "ips": [m["ip_str"]] if m.get("ip_str") else [],
                        "open_ports": [m["port"]] if m.get("port") is not None else [],
                        "services": [svc] if svc else [],
                        "cpes": list(m.get("cpe23") or m.get("cpe") or []),
                    })
                    _shodan_host(hosts.setdefault(h, {}), m)
            if len(matches) < 100 or page * 100 >= int(body.get("total") or 0):
                break
    except Exception:
        logger.warning("external_collect: shodan host/search enrichment failed for %s",
                       domain, exc_info=True)
    records.extend({"name": h, "vendor": {k: v for k, v in agg.items() if k != "matches"},
                    "vendor_raw": {"matches": agg["matches"]}} for h, agg in hosts.items())
    return records


def _svc_text(port: Any, *parts: Any) -> str:
    return " ".join(str(p) for p in (port, *parts) if p not in (None, ""))


def _shodan_host(agg: Dict[str, Any], m: Dict[str, Any]) -> None:
    """Fold one Shodan banner (search match) into a per-name summary keyed like Shodan's own
    host object (/shodan/host/{ip}): ports, services, vulns, org, ASN, ISP, country, tags."""
    agg.setdefault("matches", []).append(m)
    for k in ("ip_str", "org", "isp", "asn", "os", "location"):
        if m.get(k) and not agg.get(k):
            agg[k] = m[k]
    if m.get("port") is not None:
        agg["ports"] = sorted(set(agg.get("ports") or []) | {m["port"]})
        svc = _svc_text(f'{m["port"]}/{m.get("transport") or "tcp"}', m.get("product"), m.get("version"))
        if svc not in agg.setdefault("services", []):
            agg["services"].append(svc)
    for k in ("hostnames", "domains", "tags", "vulns", "cpe23"):  # vulns: {CVE: {...}} -> its CVE ids
        if m.get(k):
            agg[k] = sorted(set(agg.get(k) or []) | set(m[k]))
    if agg.get("vulns"):  # only when Shodan names CVEs: no key is "not measured", never "none"
        agg["vuln_count"] = len(agg["vulns"])
    if m.get("timestamp") and str(m["timestamp"]) > str(agg.get("last_update") or ""):
        agg["last_update"] = m["timestamp"]
    cert = (m.get("ssl") or {}).get("cert") or {}
    if "expired" in cert:
        c = agg.setdefault("ssl", {"cert": {"expired": False}})["cert"]
        c["expired"] = bool(c["expired"] or cert["expired"])
        if cert.get("expires") and (not c.get("expires") or str(cert["expires"]) < str(c["expires"])):
            c["expires"] = cert["expires"]
            c["issuer"] = cert.get("issuer")


CENSYS_API = "https://api.platform.censys.io/v3"


def fetch_censys(domain: str, token: Optional[str], organization_id: Optional[str] = None, *,
                 timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """Censys Platform API v3 global search (the legacy search.censys.io v2 API
    was retired in 2026): `POST /v3/global/search/query` with a Personal Access
    Token (Bearer) and, for organisation accounts, `?organization_id=`. Body
    `{query, page_size, page_token}`; reply `result.hits[].host_v1.resource`
    ({ip, dns.names[], services[]{port, protocol, software[]{cpe}}}), paged by
    `result.next_page_token`. Every in-scope DNS name on a host gets its ports,
    protocols and software CPEs."""
    domain = _norm_domain(domain)
    if not token:
        raise RuntimeError("Censys Personal Access Token missing")
    params = {"organization_id": organization_id} if organization_id else None
    payload: Dict[str, Any] = {"query": f'host.dns.names: "{domain}"', "page_size": 100}
    records: List[Dict[str, Any]] = []
    for _ in range(_MAX_SOURCE_PAGES):
        body = _vendor_call("Censys", "POST", f"{CENSYS_API}/global/search/query", params=params,
                            json=payload, headers={"Authorization": f"Bearer {token}",
                                                   "Accept": "application/json"},
                            timeout=timeout) or {}
        result = body.get("result") or {}
        for hit in result.get("hits") or []:
            host = ((hit or {}).get("host_v1") or {}).get("resource") or {}
            ports: Set[int] = set()
            services: List[Dict[str, Any]] = []
            cpes: Set[str] = set()
            for s in host.get("services") or []:
                if s.get("port") is not None:
                    ports.add(s["port"])
                services.append({"port": s.get("port"), "service_name": s.get("protocol")})
                cpes.update(sw["cpe"] for sw in s.get("software") or [] if sw.get("cpe"))
            vendor = _censys_host(host)
            for name in (host.get("dns") or {}).get("names") or []:
                records.append({"name": name, "ips": [host["ip"]] if host.get("ip") else [],
                                "open_ports": sorted(ports), "services": services, "cpes": sorted(cpes),
                                "vendor": vendor, "vendor_raw": _no_whois(host)})
        next_token = result.get("next_page_token")
        if not next_token:
            break
        payload = {**payload, "page_token": next_token}
    return records


def _censys_host(host: Dict[str, Any]) -> Dict[str, Any]:
    """A Censys host resource -> what its card keeps: AS, location, labels, ports, services,
    the CVE ids on its services and the soonest certificate expiry (cert.parsed.validity_period)."""
    svcs = [s for s in host.get("services") or [] if isinstance(s, dict)]
    out = {k: host[k] for k in ("ip", "autonomous_system", "location", "labels", "operating_system",
                                "service_count") if host.get(k)}
    out["cpes"] = sorted({sw["cpe"] for s in svcs for sw in s.get("software") or []
                          if isinstance(sw, dict) and sw.get("cpe")})
    out["service_labels"] = sorted({lb["value"] for s in svcs for lb in s.get("labels") or []
                                    if isinstance(lb, dict) and lb.get("value")})
    out["threats"] = sorted({t.get("name") or t.get("id") for s in svcs for t in s.get("threats") or []
                             if isinstance(t, dict) and (t.get("name") or t.get("id"))})
    if out["threats"]:  # only when Censys names a threat: no key is "not measured", never "none"
        out["threat_count"] = len(out["threats"])
    out["ports"] = sorted({s["port"] for s in svcs if s.get("port") is not None})
    out["services"] = [_svc_text(f'{s["port"]}/{s.get("transport_protocol") or "tcp"}', s.get("protocol"),
                                 *[sw.get("product") for sw in (s.get("software") or [])[:1] if isinstance(sw, dict)])
                       for s in svcs if s.get("port") is not None]
    vulns = sorted({v["id"] for s in svcs for v in s.get("vulns") or [] if isinstance(v, dict) and v.get("id")})
    if vulns:  # only when Censys names CVEs: no key is "not measured", never "none"
        out.update(vulns=vulns, vuln_count=len(vulns))
    expiry = sorted(str(na) for s in svcs for na in [
        (((s.get("cert") or {}).get("parsed") or {}).get("validity_period") or {}).get("not_after")] if na)
    if expiry:
        out["cert_not_after"] = expiry[0]
    return out


def fetch_securitytrails(domain: str, api_key: Optional[str], *,
                         timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """SecurityTrails subdomain enumeration (no enrichment, one unpaged reply).

    CRITICAL: `/domain/{domain}/subdomains` returns BARE LABELS ("www",
    "mail.corp"), NOT FQDNs — each must be joined to the seed domain. A label
    can be multi-level, which the join handles as-is."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("SecurityTrails API key missing")
    body = _vendor_call("SecurityTrails", "GET", f"https://api.securitytrails.com/v1/domain/{domain}/subdomains",
                        headers={"APIKEY": api_key}, timeout=timeout) or {}
    return [{"name": f"{label}.{domain}"} for label in body.get("subdomains") or [] if label]


def fetch_virustotal(domain: str, api_key: Optional[str], *,
                     timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """VirusTotal domain relationships: `GET /api/v3/domains/{d}/subdomains`
    (cursor-paged via meta.cursor). Each item's id is the FQDN; its
    last_dns_records A/AAAA values give IPs."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("VirusTotal API key missing")
    records: List[Dict[str, Any]] = []
    params: Dict[str, Any] = {"limit": 40}
    for _ in range(_MAX_SOURCE_PAGES):
        body = _vendor_call("VirusTotal", "GET", f"https://www.virustotal.com/api/v3/domains/{domain}/subdomains",
                            params=params, headers={"x-apikey": api_key}, timeout=timeout) or {}
        for item in body.get("data") or []:
            dns = (item.get("attributes") or {}).get("last_dns_records") or []
            records.append({"name": item.get("id") or "",
                            "ips": [r["value"] for r in dns if r.get("type") in ("A", "AAAA") and r.get("value")],
                            "vendor": _no_whois(item.get("attributes"))})
        cursor = (body.get("meta") or {}).get("cursor")
        if not cursor:
            break
        params = {**params, "cursor": cursor}
    return records


def fetch_otx(domain: str, api_key: Optional[str], *,
              timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """AlienVault OTX passive DNS: `GET /api/v1/indicators/domain/{d}/passive_dns`
    -> passive_dns[] of {hostname, address, record_type} (one unpaged reply)."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("AlienVault OTX API key missing")
    body = _vendor_call("AlienVault OTX", "GET",
                        f"https://otx.alienvault.com/api/v1/indicators/domain/{domain}/passive_dns",
                        headers={"X-OTX-API-KEY": api_key}, timeout=timeout) or {}
    records = [{"name": r.get("hostname") or "",
                "ips": [r["address"]] if r.get("record_type") in ("A", "AAAA") and r.get("address") else [],
                "vendor": r}
               for r in body.get("passive_dns") or [] if isinstance(r, dict)]
    try:  # the seed domain's /general (pulses, validation); its failure never loses the names
        general = _vendor_call("AlienVault OTX", "GET",
                               f"https://otx.alienvault.com/api/v1/indicators/domain/{domain}/general",
                               headers={"X-OTX-API-KEY": api_key}, timeout=timeout) or {}
        if isinstance(general, dict) and general:
            records.insert(0, {"name": domain, "vendor": _no_whois(general)})
    except Exception:
        logger.warning("external_collect: otx general lookup failed for %s", domain, exc_info=True)
    return records


def fetch_fullhunt(domain: str, api_key: Optional[str], *,
                   timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """FullHunt subdomains: `GET /api/v1/domain/{d}/subdomains` -> hosts[] FQDNs (unpaged)."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("FullHunt API key missing")
    body = _vendor_call("FullHunt", "GET", f"https://fullhunt.io/api/v1/domain/{domain}/subdomains",
                        headers={"X-API-KEY": api_key}, timeout=timeout) or {}
    return [{"name": h} for h in body.get("hosts") or [] if isinstance(h, str)]


_FOFA_PAGE = 1000
# host,ip,port,protocol feed the merge; the rest are FOFA fields open to every account tier.
_FOFA_FIELDS = ("host", "ip", "port", "protocol", "country_name", "as_number", "as_organization", "server", "title")


def fetch_fofa(domain: str, api_key: Optional[str], *, email: Optional[str] = None,
               timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """FOFA search `domain="{d}"`: `GET /api/v1/search/all?qbase64=...&fields=<_FOFA_FIELDS>&page=n&size=1000`
    -> results[] rows, `size` = total matches. `host` may carry a scheme and port;
    both are stripped so the name folds onto the same key as the other sources,
    and port/protocol become enrichment. The other (basic-tier) fields become the
    name's vendor record, one per name across its rows."""
    import base64
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("FOFA API key missing")
    params: Dict[str, Any] = {"key": api_key, "size": _FOFA_PAGE, "fields": ",".join(_FOFA_FIELDS),
                              "qbase64": base64.b64encode(f'domain="{domain}"'.encode()).decode()}
    if email:
        params["email"] = email  # legacy accounts authenticate with email+key
    records: List[Dict[str, Any]] = []
    hosts: Dict[str, Dict[str, Any]] = {}
    for page in range(1, _MAX_SOURCE_PAGES + 1):
        body = _vendor_call("FOFA", "GET", "https://fofa.info/api/v1/search/all",
                            params={**params, "page": page}, timeout=timeout) or {}
        if body.get("error"):
            raise RuntimeError(f"FOFA error: {str(body.get('errmsg'))[:200]}")
        for row in body.get("results") or []:
            if not isinstance(row, list) or len(row) < 4:
                continue
            host, ip, port, proto = row[:4]
            name = str(host or "").split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0]
            port_i = int(port) if str(port).isdigit() else None
            records.append({"name": name, "ips": [ip] if ip else [],
                            "open_ports": [port_i] if port_i else [],
                            "services": [{"port": port_i, "service_name": proto}] if port_i and proto else []})
            agg = hosts.setdefault(name, {})
            agg.setdefault("results", []).append(row)
            for k, v in zip(_FOFA_FIELDS[1:], row[1:]):
                if v in (None, ""):
                    continue
                if k in ("port", "protocol"):  # one row per port: collect them all
                    v = port_i if k == "port" else v
                    if v and v not in agg.setdefault(k + "s", []):
                        agg[k + "s"].append(v)
                elif not agg.get(k):
                    agg[k] = v
        if page * _FOFA_PAGE >= int(body.get("size") or 0):
            break
    records.extend({"name": n, "vendor": {k: v for k, v in agg.items() if k != "results"},
                    "vendor_raw": {"fields": list(_FOFA_FIELDS), "results": agg["results"]}}
                   for n, agg in hosts.items())
    return records


_NETLAS_PAGE, _NETLAS_MAX_PAGES = 20, 50  # Netlas serves 20 documents per search call


def fetch_netlas(domain: str, api_key: Optional[str], *,
                 timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """Netlas domains search: `GET https://app.netlas.io/api/domains/?q=...&start=n`
    (API key as Bearer) -> items[].data {domain, a[]}, 20 a call, offset-paged by
    `start` until a short page."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("Netlas API key missing")
    records: List[Dict[str, Any]] = []
    for page in range(_NETLAS_MAX_PAGES):
        body = _vendor_call("Netlas", "GET", "https://app.netlas.io/api/domains/",
                            params={"q": f"domain:*.{domain} OR domain:{domain}", "start": page * _NETLAS_PAGE},
                            headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout) or {}
        items = body.get("items") or []
        for item in items:
            data = (item or {}).get("data") or {}
            a = data.get("a") or []
            records.append({"name": data.get("domain") or "", "ips": [a] if isinstance(a, str) else list(a),
                            "vendor": data, "vendor_raw": item or {}})
        if len(items) < _NETLAS_PAGE:
            break
    return records


_URLSCAN_PAGE = 100


def fetch_urlscan(domain: str, api_key: Optional[str], *,
                  timeout: int = DEFAULT_TIMEOUT) -> List[Dict[str, Any]]:
    """urlscan.io Search API: `GET /api/v1/search?q=page.apexDomain:{d}&size=100`
    (`api-key` header) -> results[].page {domain, ip}; the next, older batch is
    asked for with `search_after` = the last result's `sort` values, until a
    short page."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("urlscan.io API key missing")
    params: Dict[str, Any] = {"q": f"page.apexDomain:{domain}", "size": _URLSCAN_PAGE}
    records: List[Dict[str, Any]] = []
    for _ in range(_MAX_SOURCE_PAGES):
        body = _vendor_call("urlscan.io", "GET", "https://urlscan.io/api/v1/search",
                            params=params, headers={"api-key": api_key}, timeout=timeout) or {}
        results = body.get("results") or []
        for r in results:
            page = (r or {}).get("page") or {}
            records.append({"name": page.get("domain") or "", "ips": [page["ip"]] if page.get("ip") else [],
                            "vendor": r or {}})  # newest scan first, so its values win
        sort = (results[-1] or {}).get("sort") if results else None
        if len(results) < _URLSCAN_PAGE or not sort:
            break
        params = {**params, "search_after": ",".join(str(v) for v in sort)}
    return records


# provider key -> callable(domain, creds, timeout). Adding a keyed source is one
# fetcher above + one row here + its connector adapter (connectors/providers/<key>.py).
KEYED_SOURCES = {
    "shodan": lambda d, c, t: fetch_shodan(d, c.get("api_key"), timeout=t),
    "censys": lambda d, c, t: fetch_censys(d, c.get("personal_access_token"), c.get("organization_id"), timeout=t),
    "securitytrails": lambda d, c, t: fetch_securitytrails(d, c.get("api_key"), timeout=t),
    "virustotal": lambda d, c, t: fetch_virustotal(d, c.get("api_key"), timeout=t),
    "otx": lambda d, c, t: fetch_otx(d, c.get("api_key"), timeout=t),
    "fullhunt": lambda d, c, t: fetch_fullhunt(d, c.get("api_key"), timeout=t),
    "fofa": lambda d, c, t: fetch_fofa(d, c.get("api_key"), email=c.get("email"), timeout=t),
    "netlas": lambda d, c, t: fetch_netlas(d, c.get("api_key"), timeout=t),
    "urlscan": lambda d, c, t: fetch_urlscan(d, c.get("api_key"), timeout=t),
}


def resolve_a(hostname: str, *, timeout: float = 5.0) -> List[str]:
    """A records for a hostname, or [] if it does not resolve. A name that was in
    a cert but no longer resolves is still evidence (it existed) — the caller
    keeps it, flagged unresolved, rather than dropping it. dnspython is already a
    project dependency; imported lazily so the pure parser needs nothing installed."""
    try:
        import dns.resolver  # lazy: keeps parse_crtsh_names import-light for tests
        r = dns.resolver.Resolver()
        r.lifetime = timeout
        return sorted({rdata.address for rdata in r.resolve(hostname, "A")})
    except Exception:
        # NXDOMAIN, timeout, no A record, or dnspython missing — all "no address".
        return []


def _observation(fqdn: str, ips: List[str], *,
                 evidence: Optional[List[str]] = None,
                 open_ports: Optional[List[int]] = None,
                 services: Optional[List[Dict[str, Any]]] = None,
                 cpes: Optional[List[str]] = None,
                 connectors: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Shape one discovered name as a DiscoveryObservation-ready dict. For EASM
    the NAME is the identity (external_id=fqdn): you can't log in to confirm a
    serial or MAC from the outside, so the fqdn is the stable key the resolver
    dedupes on. internet_facing is asserted here because that is the one thing an
    outside-in find proves — we reached it from the public internet.

    `evidence` lists which sources named this host (defaults to crt.sh — the
    keyless Stage-1 baseline). The keyed enrichment keys (open_ports/services/
    cpes) are added to `raw` ONLY when non-empty, so a crt.sh-only row keeps the
    exact Stage-1 shape and nothing downstream sees new keys it didn't before."""
    raw: Dict[str, Any] = {
        "source_system": "external",
        "external_id": fqdn,
        "evidence": evidence or ["crt.sh"],
        "internet_facing": True,
        "ip_addresses": ips,
        "resolved": bool(ips),
    }
    if open_ports:
        raw["open_ports"] = open_ports
    if services:
        raw["services"] = services
    if cpes:
        raw["cpes"] = cpes
    if connectors:
        raw["connectors"] = connectors
    return {
        "source": "external",
        "fqdn": fqdn,
        "host_name": fqdn,
        "ip_address": ips[0] if ips else None,
        "mac_address": None,
        "raw": raw,
    }


def _merge_names(domain: str, sourced: List[Any]) -> Dict[str, Dict[str, Any]]:
    """PURE (no I/O) core of collect_domain: fold every source's candidate
    records into one per-FQDN accumulator. `sourced` is a list of
    (evidence_tag, records), each record `{name, ips?, open_ports?, services?,
    cpes?}`. `_norm_name` + `_in_scope` are applied to EVERY name, so sources
    dedupe onto a shared key and none can widen the scope past the seed.

    Returns `{fqdn: {evidence:set, ips:set, open_ports:set, services:list,
    cpes:set}}`. Kept separate from the network fetch so it can be asserted
    offline (see _selfcheck)."""
    domain = _norm_domain(domain)
    merged: Dict[str, Dict[str, Any]] = {}
    for tag, records in sourced:
        for rec in records or []:
            name = _norm_name(rec.get("name", ""))
            if not name or not _in_scope(name, domain):
                continue
            b = merged.setdefault(name, {
                "evidence": set(), "ips": set(),
                "open_ports": set(), "services": [], "cpes": set(), "vendor": {}, "vendor_raw": {},
            })
            b["evidence"].add(tag)
            b["ips"].update(rec.get("ips") or [])
            b["open_ports"].update(rec.get("open_ports") or [])
            b["services"].extend(rec.get("services") or [])
            b["cpes"].update(rec.get("cpes") or [])
            for slot in ("vendor", "vendor_raw"):  # first value of each vendor key wins
                if isinstance(rec.get(slot), dict):
                    v = b[slot].setdefault(tag, {})
                    for k, x in rec[slot].items():
                        v.setdefault(k, x)
    return merged


def _connector_sections(fqdn: str, vendor: Dict[str, Dict[str, Any]],
                        vendor_raw: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """{provider: {record_id, data, raw}}: each source's registered asset fields for this name
    (data) and everything it sent about the name (raw, whois dropped)."""
    from grc.modules.connectors.registry import get_provider_meta
    from grc.services.connector_asset import pick_fields
    out: Dict[str, Any] = {}
    for provider, rec in (vendor or {}).items():
        meta = get_provider_meta(provider)
        if not meta:
            continue
        data = pick_fields(meta.asset_fields, rec)
        raw = (vendor_raw or {}).get(provider) or rec
        if data or raw:
            out[provider] = {"record_id": fqdn, "data": data, "raw": raw}
    return out


def collect_domain(domain: str, *, resolve: bool = True,
                   timeout: int = DEFAULT_TIMEOUT,
                   max_names: int = DEFAULT_MAX_NAMES,
                   sources: Optional[Dict[str, Dict[str, str]]] = None
                   ) -> List[Dict[str, Any]]:
    """One domain seed -> observation-shaped dicts, one per in-scope name.

    crt.sh always runs (keyless — the Stage-1 baseline). `sources` is
    `{provider: creds}` for the keyed passive sources (KEYED_SOURCES: shodan,
    censys, securitytrails, virustotal, otx, fullhunt, fofa, netlas, urlscan); each named provider is queried and its names are UNIONed in
    while its ports/services/CPEs enrich the matching host. `None`/`{}` →
    crt.sh-only, byte-identical to Stage 1.

    `resolve=False` skips DNS (faster; leaves ip_address None). `max_names`
    bounds the surface, applied once to the merged set (see DEFAULT_MAX_NAMES).

    Error isolation: each source runs in its own try/except and a failure is
    logged and skipped — one dead source never kills the others or the run.
    """
    domain = _norm_domain(domain)
    sources = sources or {}
    sourced: List[Any] = []
    attempted = 0

    # Keyless CT — ONE attempted source, two providers. crt.sh is primary; when it
    # fails (it 502s constantly) fall back to Certspotter before giving up, so a
    # single crt.sh outage no longer sinks the whole keyless run. Either provider
    # succeeding keeps `sourced` non-empty and satisfies the honesty guard below.
    attempted += 1
    try:
        rows = fetch_crtsh(domain, timeout=timeout)
        sourced.append(("crt.sh", [{"name": n} for n in parse_crtsh_names(rows, domain)]))
    except Exception:
        logger.warning("external_collect: crt.sh source failed for %s; trying certspotter",
                       domain, exc_info=True)
        try:
            names = fetch_certspotter(domain, timeout=timeout)
            sourced.append(("certspotter", [{"name": n} for n in names]))
        except Exception:
            logger.warning("external_collect: certspotter fallback failed for %s",
                           domain, exc_info=True)

    # Keyed passive sources — each runs only if its creds were supplied.
    for provider, fetch in KEYED_SOURCES.items():
        if provider not in sources:
            continue
        attempted += 1
        try:
            sourced.append((provider, fetch(domain, sources[provider] or {}, timeout)))
        except Exception:
            logger.warning("external_collect: %s source failed for %s", provider, domain, exc_info=True)

    # Every source we tried errored → this is a scan FAILURE, not an empty
    # surface. Raise so the per-job except in execute_run marks the job failed,
    # rather than reporting a misleading "succeeded, 0 findings" — a false
    # negative that in a security tool reads as "you have no external surface"
    # when really the scanner couldn't reach its data. A source that succeeds
    # with zero names (a genuinely empty result) appends (tag, []), keeping
    # `sourced` non-empty, and does NOT trip this.
    if attempted and not sourced:
        raise RuntimeError(
            f"all {attempted} external source(s) failed for {domain!r}; see logs")

    merged = _merge_names(domain, sourced)
    names = sorted(merged)
    if len(names) > max_names:
        # No silent truncation: cap a very large domain and say so. Deterministic
        # slice (names are sorted) so a re-scan is stable; raise the cap or page
        # through the sources in a later stage if a real domain needs more.
        logger.warning("external_collect: %s returned %d names; capping at %d",
                       domain, len(names), max_names)
        names = names[:max_names]

    observations: List[Dict[str, Any]] = []
    # ponytail: sequential DNS resolve, O(names). Fine for a bounded run; move DNS
    # out of the executor's transaction or parallelize it (ThreadPoolExecutor,
    # like the CIDR sweep) before this runs on a large domain unattended.
    for fqdn in names:
        b = merged[fqdn]
        ips = set(b["ips"])            # IPs a source already gave us…
        if resolve:
            ips.update(resolve_a(fqdn))  # …unioned with a live A-record check.
        observations.append(_observation(
            fqdn, sorted(ips),
            evidence=sorted(b["evidence"]),
            open_ports=sorted(b["open_ports"]) or None,
            services=b["services"] or None,
            cpes=sorted(b["cpes"]) or None,
            connectors=_connector_sections(fqdn, b["vendor"], b["vendor_raw"]) or None,
        ))
    return observations


def _selfcheck() -> None:
    """Offline check of the only logic that can be wrong without a network: crt.sh
    parsing, scope filtering, wildcard/dot/case normalization, dedup. Run with:
        python grc/modules/asset_discovery/services/external_collect.py
    """
    rows = [
        {"common_name": "www.Example.com",
         "name_value": "example.com\nwww.example.com\n*.api.example.com"},
        {"common_name": "mail.example.com.",              # trailing dot
         "name_value": "mail.example.com"},               # dup of common_name
        {"common_name": "evil.attacker.com",              # out of scope -> drop
         "name_value": "cdn.example.com\nnotours.org"},   # keep cdn, drop notours
        {"common_name": "notexample.com"},                # suffix trap -> drop
    ]
    got = parse_crtsh_names(rows, "Example.com")
    expect = {"example.com", "www.example.com", "api.example.com",
              "mail.example.com", "cdn.example.com"}
    assert got == expect, f"crt.sh parse mismatch:\n got={sorted(got)}\n exp={sorted(expect)}"

    # Apex-only cert still yields the apex; junk/empty is safe.
    assert parse_crtsh_names([{"name_value": "example.com"}], "example.com") == {"example.com"}
    assert parse_crtsh_names([], "example.com") == set()
    assert parse_crtsh_names([{"name_value": ""}], "example.com") == set()

    # URL / wildcard paste normalizes to a bare domain.
    assert _norm_domain("https://Sub.Example.com/path") == "sub.example.com"
    assert _norm_domain("*.example.com") == "example.com"

    # The observation shape carries the identity + internet_facing assertion.
    obs = _observation("api.example.com", ["203.0.113.9"])
    assert obs["fqdn"] == "api.example.com"
    assert obs["raw"]["external_id"] == "api.example.com"
    assert obs["raw"]["internet_facing"] is True
    assert obs["ip_address"] == "203.0.113.9"

    print(f"external_collect self-check OK — {len(expect)} in-scope names parsed, "
          "out-of-scope + suffix-trap dropped, observation shape verified.")

    # ── Stage 4: the keyed-source merge is pure; assert it offline. ──────────
    # Three sources naming overlapping + distinct hosts, with enrichment, plus
    # an out-of-scope name that must be dropped whichever source emits it.
    sourced = [
        ("crt.sh", [{"name": "www.example.com"}, {"name": "API.Example.com"}]),
        ("shodan", [
            {"name": "www.example.com", "open_ports": [443], "cpes": ["cpe:/a:nginx:nginx"]},
            {"name": "vpn.example.com", "ips": ["203.0.113.7"], "open_ports": [443]},
            {"name": "evil.attacker.com", "open_ports": [22]},   # out of scope -> drop
        ]),
        ("securitytrails", [{"name": "vpn.example.com"}]),
    ]
    merged = _merge_names("example.com", sourced)
    # Union + dedup + normalization (API.Example.com -> api.example.com).
    assert set(merged) == {"www.example.com", "api.example.com", "vpn.example.com"}, sorted(merged)
    assert "evil.attacker.com" not in merged  # _in_scope filtered a source's out-of-scope name
    # Evidence tags accumulate across sources for a shared name.
    assert merged["www.example.com"]["evidence"] == {"crt.sh", "shodan"}
    assert merged["vpn.example.com"]["evidence"] == {"shodan", "securitytrails"}
    assert merged["api.example.com"]["evidence"] == {"crt.sh"}
    # Enrichment merged onto the right host.
    assert merged["www.example.com"]["open_ports"] == {443}
    assert merged["www.example.com"]["cpes"] == {"cpe:/a:nginx:nginx"}
    assert merged["vpn.example.com"]["ips"] == {"203.0.113.7"}

    # crt.sh-only rows keep the EXACT Stage-1 observation shape — no enrichment
    # keys leak in when a name came from crt.sh alone.
    base_raw = _observation("api.example.com", [], evidence=["crt.sh"])["raw"]
    assert set(base_raw) == {"source_system", "external_id", "evidence",
                             "internet_facing", "ip_addresses", "resolved"}, sorted(base_raw)
    # An enriched row DOES carry the extra keys, but only the non-empty ones.
    rich_raw = _observation("www.example.com", ["203.0.113.9"],
                            evidence=["crt.sh", "shodan"], open_ports=[443],
                            cpes=["cpe:/a:nginx:nginx"])["raw"]
    assert rich_raw["open_ports"] == [443] and rich_raw["cpes"] == ["cpe:/a:nginx:nginx"]
    assert "services" not in rich_raw  # empty enrichment stays absent

    print("external_collect Stage-4 self-check OK — multi-source merge, scope "
          "filtering, evidence union, and crt.sh-only shape verified.")


if __name__ == "__main__":
    _selfcheck()
