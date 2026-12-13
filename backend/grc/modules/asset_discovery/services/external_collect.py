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
import re
import time
from typing import Any, Dict, List, Optional, Set

import requests

from grc.modules.connectors import guarded_http as _ghttp
from grc.modules.connectors.base import SYNC_LIMITS

logger = logging.getLogger(__name__)

CRTSH_URL = "https://crt.sh/"
# crt.sh can be slow under load; a network sweep already tolerates minute-scale
# waits, so a generous read timeout is fine. Retry/backoff is a Stage 2 concern.
DEFAULT_TIMEOUT = 30
# Cap names processed per run so one very large domain can't write unbounded
# observation rows or hold the executor's DB transaction open through a long
# sequential DNS pass. Not a cut: over it, each run reads the next window (_name_window).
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

# Read limit per source: the connectors' central record limit (owner rule: no silent early stop). A source
# that reaches it, or that the vendor stops (rate limit, quota, plan), says so in its read notes.
_SOURCE_LIMIT = SYNC_LIMITS["assets"]
_RATE_WAIT_S = 15.0   # one 429: wait, then try again (VirusTotal public keys allow 4 calls a minute)
_RATE_RETRIES = 4     # ...for about a minute; then the read stops and is noted


class _RateLimited(RuntimeError):
    """The vendor answered 429 (rate limit / quota)."""


def _vendor_call(vendor: str, method: str, url: str, *, timeout: int, **kw) -> Any:
    """One keyed-source request -> parsed JSON. Errors carry the vendor and status
    only: the request (whose URL may hold the key, e.g. Shodan/FOFA `?key=`) is
    never echoed into the message or a chained traceback in the logs."""
    kw["headers"] = {**_HEADERS, **(kw.get("headers") or {})}
    for attempt in range(_RATE_RETRIES + 1):
        try:
            resp = _ghttp.request(method, url, timeout=timeout, allow_redirects=False, **kw)
        except _ghttp.RequestException as exc:
            raise RuntimeError(f"{vendor}: request failed ({type(exc).__name__})") from None
        if resp.status_code != 429 or attempt == _RATE_RETRIES:
            break
        time.sleep(_RATE_WAIT_S)
    if resp.status_code == 429:
        raise _RateLimited(f"{vendor} returned HTTP 429 (rate limit or quota)")
    if resp.status_code >= 400:
        raise RuntimeError(f"{vendor} returned HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise RuntimeError(f"{vendor} returned a non-JSON body") from None


def _note(notes: Optional[List[str]], text: str) -> None:
    """A read that was refused, cut short or not available: kept for the connector's sync history."""
    logger.info("external_collect: %s", text)
    if notes is not None and text not in notes:
        notes.append(text)


def _extra(notes: Optional[List[str]], what: str, fn, default: Any = None) -> Any:
    """An extra read whose failure never loses the names: 'not read: <what> (<why>)'."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - recorded, never fatal
        _note(notes, f"not read: {what} ({exc})")
        return default


def _paged_failed(notes: Optional[List[str]], what: str, page: int, exc: Exception) -> None:
    """Page 1 failing fails the source (raise); a later page keeps what was read and says where it stopped."""
    if page <= 1:
        raise exc
    _note(notes, f"cut short: {what} stopped at page {page} ({exc})")


def _at_limit(notes: Optional[List[str]], what: str, n: int) -> bool:
    if n >= _SOURCE_LIMIT:
        _note(notes, f"cut short: {what} reached the {_SOURCE_LIMIT}-record limit")
        return True
    return False


_NAME_SECONDS = 300.0  # per-name reads one source may spend in one run (the connectors' ITEM_SECONDS)


def _rotate(cursor: Optional[Dict[str, Any]], what: str, items) -> Any:
    """One run's share of a per-name / per-address read (connectors' Rotation): it starts where the last run
    stopped (`cursor`, this source's cursors, kept on its sync history) and stops at the per-source time budget."""
    from grc.modules.connectors.providers._device_reports import Rotation
    return Rotation({} if cursor is None else cursor, what, items, key=lambda i: i, seconds=_NAME_SECONDS)


def _rotated(notes: Optional[List[str]], rot: Any, read: Set[str], names_of) -> List[Dict[str, Any]]:
    """Store where the next run continues, note a partial read ("partial: ...", not a cut: the names it did read
    are complete) and mark each name whose per-name read did not happen this run: its card keeps the fields it
    holds and its CVEs are not closed (easm_sync)."""
    note = rot.finish()
    if note:
        _note(notes, f"partial: {rot.what}: {note.replace('sync', 'run')}")
    return [{"name": n, "partial": True} for item in rot.order if item not in read for n in names_of(item)]


def _no_whois(rec: Any) -> Dict[str, Any]:
    """The vendor record minus its whois block (registrant names / e-mails are personal data)."""
    return {k: v for k, v in rec.items() if k not in ("whois", "whois_data")} if isinstance(rec, dict) else {}


def _cve_row(cve: Any, *, software: Any = None, vendor: Any = None, version: Any = None, cvss: Any = None,
             severity: Any = None, exploitability: Any = None) -> Optional[Dict[str, Any]]:
    """One CVE a source names on a name's service, in the register writer's row shape (write_connector_vulns)."""
    cve = str(cve or "").strip().upper()
    if not cve.startswith("CVE-"):
        return None
    row = {"cve": cve, "software": software, "vendor": vendor, "version": version, "cvss": cvss,
           "severity": str(severity).lower() if severity else None, "exploitability": exploitability}
    return {k: v for k, v in row.items() if v not in (None, "")}


def fetch_shodan(domain: str, api_key: Optional[str], *, timeout: int = DEFAULT_TIMEOUT,
                 notes: Optional[List[str]] = None, cursor: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Shodan passive DNS (subdomains) + host-search banners + each address's full host record.

    `GET /dns/domain/{domain}?page=n` yields the name list (`subdomains[]` bare labels and
    `data[]` {subdomain, type, value, last_seen}), 100 a page while `more` is true; the domain's `tags`
    land on the seed name and each name keeps its DNS records. `GET /shodan/host/search?query=hostname:{d}`
    (100 matches a page, `total` overall, full banners with minify=false) adds ports / products / CPEs /
    CVEs per in-scope hostname, and `GET /shodan/host/{ip}` (no query credits, 1 request a second) adds
    every other banner Shodan holds for that address. The enrichment is isolated so its failure never
    loses the names."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("Shodan API key missing")
    records: List[Dict[str, Any]] = []
    dns: Dict[str, List[Dict[str, Any]]] = {}

    page = 1
    while True:
        try:
            body = _vendor_call("Shodan", "GET", f"https://api.shodan.io/dns/domain/{domain}",
                                params={"key": api_key, "page": page}, timeout=timeout) or {}
        except Exception as exc:
            _paged_failed(notes, "DNS domain records", page, exc)
            break
        if page == 1 and body.get("tags"):
            records.append({"name": domain, "vendor": {"domain_tags": body["tags"]}})
        for label in body.get("subdomains") or []:
            records.append({"name": f"{label}.{domain}" if label else domain})
        for entry in body.get("data") or []:
            sub = (entry.get("subdomain") or "").strip()
            name = f"{sub}.{domain}" if sub else domain
            rec: Dict[str, Any] = {"name": name}
            if entry.get("type") in ("A", "AAAA") and entry.get("value"):
                rec["ips"] = [entry["value"]]
            records.append(rec)
            dns.setdefault(name, []).append(entry)
        if not body.get("more") or _at_limit(notes, "DNS domain records", len(records)):
            break
        page += 1
    records.extend({"name": n, "vendor": {"dns_records": rows}} for n, rows in dns.items())

    hosts: Dict[str, Dict[str, Any]] = {}
    names_by_ip: Dict[str, Set[str]] = {}
    page = 1
    while True:
        try:
            body = _vendor_call("Shodan", "GET", "https://api.shodan.io/shodan/host/search",
                                params={"key": api_key, "query": f"hostname:{domain}", "page": page,
                                        "minify": "false"},  # full banners (the default truncates)
                                timeout=timeout) or {}
        except Exception as exc:  # noqa: BLE001 - the names above stand
            _note(notes, f"{'not read' if page == 1 else 'cut short'}: host search page {page} ({exc})")
            break
        matches = body.get("matches") or []
        for m in matches:
            svc = {k: m.get(k) for k in ("port", "transport", "product", "version") if m.get(k) is not None}
            for h in m.get("hostnames") or []:  # can't key enrichment without a name
                records.append({
                    "name": h,
                    "ips": [m["ip_str"]] if m.get("ip_str") else [],
                    "open_ports": [m["port"]] if m.get("port") is not None else [],
                    "services": [svc] if svc else [],
                    "cpes": list(m.get("cpe23") or m.get("cpe") or []),
                    "cve_rows": _shodan_cves(m),
                })
                _shodan_host(hosts.setdefault(h, {}), m)
                if m.get("ip_str"):
                    names_by_ip.setdefault(m["ip_str"], set()).add(h)
        if len(matches) < 100 or page * 100 >= int(body.get("total") or 0) \
                or _at_limit(notes, "host search", page * 100):
            break
        page += 1

    rot, read = _rotate(cursor, f"{domain} host records", names_by_ip), set()
    for i, ip in enumerate(rot):
        names = names_by_ip[ip]
        if i:
            time.sleep(_SHODAN_HOST_SPACING_S)  # Shodan's documented 1 request a second
        try:
            host = _vendor_call("Shodan", "GET", f"https://api.shodan.io/shodan/host/{ip}",
                                params={"key": api_key}, timeout=timeout)
        except _RateLimited as exc:
            _note(notes, f"cut short: host records stopped after {i} of {len(names_by_ip)} addresses ({exc})")
            break
        except Exception as exc:  # noqa: BLE001 - the banners from the search stand
            _note(notes, f"not read: host record of {ip} ({exc})")
            continue
        read.add(ip)
        if not isinstance(host, dict):
            continue
        for h in names:
            agg = hosts.setdefault(h, {})
            agg.setdefault("hosts", {})[ip] = {k: v for k, v in host.items() if k != "data"}
            seen = {(b.get("ip_str"), b.get("port"), b.get("transport")) for b in agg.get("matches") or []}
            for b in host.get("data") or []:
                if isinstance(b, dict) and (b.get("ip_str"), b.get("port"), b.get("transport")) not in seen:
                    _shodan_host(agg, b)
                    records.append({"name": h, "open_ports": [b["port"]] if b.get("port") is not None else [],
                                    "cpes": list(b.get("cpe23") or b.get("cpe") or []), "cve_rows": _shodan_cves(b)})
            if host.get("last_update") and str(host["last_update"]) > str(agg.get("last_update") or ""):
                agg["last_update"] = host["last_update"]
    records.extend(_rotated(notes, rot, read, lambda ip: names_by_ip[ip]))
    for h, agg in hosts.items():
        raw = {"matches": agg["matches"], **({"hosts": agg["hosts"]} if agg.get("hosts") else {})}
        records.append({"name": h, "vendor": {k: v for k, v in agg.items() if k not in ("matches", "hosts")},
                        "vendor_raw": raw})
    return records


_SHODAN_HOST_SPACING_S = 1.0


def _shodan_cves(m: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A banner's `vulns` ({CVE: {cvss, epss, kev, verified, summary, references}}) as register rows."""
    vulns = m.get("vulns") if isinstance(m.get("vulns"), dict) else {}
    rows = [_cve_row(cve, software=m.get("product"), version=m.get("version"), cvss=(v or {}).get("cvss"),
                     exploitability=("on CISA KEV" if (v or {}).get("kev") else
                                     "verified by Shodan" if (v or {}).get("verified") else None))
            for cve, v in vulns.items()]
    return [r for r in rows if r]


def _svc_text(port: Any, *parts: Any) -> str:
    return " ".join(str(p) for p in (port, *parts) if p not in (None, ""))


def _add(agg: Dict[str, Any], key: str, *values: Any) -> None:
    """Append distinct non-empty values to a list in the folded record."""
    for v in values:
        if v not in (None, "", [], {}) and v not in agg.setdefault(key, []):
            agg[key].append(v)


def _shodan_host(agg: Dict[str, Any], m: Dict[str, Any]) -> None:
    """Fold one Shodan banner (search match / host data[]) into a per-name summary keyed like Shodan's own
    host object (/shodan/host/{ip}): ports, services, vulns, org, ASN, ISP, country, tags, plus the
    banner's HTTP / TLS facts (datapedia.shodan.io property names)."""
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
    vulns = m.get("vulns") if isinstance(m.get("vulns"), dict) else {}
    for cve, v in vulns.items():
        v = v if isinstance(v, dict) else {}
        if v.get("kev"):
            _add(agg, "kev_vulns", cve)
        if v.get("verified"):
            _add(agg, "verified_vulns", cve)
        for k, top in (("cvss", "max_cvss"), ("epss", "max_epss")):
            if isinstance(v.get(k), (int, float)) and v[k] > (agg.get(top) or 0):
                agg[top] = v[k]
    if agg.get("vulns"):  # only when Shodan names CVEs: no key is "not measured", never "none"
        agg["vuln_count"] = len(agg["vulns"])
        agg["kev_count"] = len(agg.get("kev_vulns") or [])
    _add(agg, "products", m.get("product"))
    _add(agg, "device_types", m.get("devicetype"))
    http = m.get("http") if isinstance(m.get("http"), dict) else {}
    _add(agg, "http_titles", http.get("title"))
    _add(agg, "http_servers", http.get("server"))
    _add(agg, "waf", http.get("waf"))
    _add(agg, "http_status", http.get("status"))
    _add(agg, "technologies", *sorted((http.get("components") or {}).keys()))
    ssl = m.get("ssl") if isinstance(m.get("ssl"), dict) else {}
    _add(agg, "ssl_versions", *(ssl.get("versions") or []))
    _add(agg, "jarm", ssl.get("jarm"))
    if m.get("timestamp") and str(m["timestamp"]) > str(agg.get("last_update") or ""):
        agg["last_update"] = m["timestamp"]
    cert = ssl.get("cert") or {}
    if "expired" in cert:
        c = agg.setdefault("ssl", {"cert": {"expired": False}})["cert"]
        c["expired"] = bool(c["expired"] or cert["expired"])
        if cert.get("expires") and (not c.get("expires") or str(cert["expires"]) < str(c["expires"])):
            c["expires"] = cert["expires"]
            c["issuer"] = cert.get("issuer")


CENSYS_API = "https://api.platform.censys.io/v3"


def fetch_censys(domain: str, token: Optional[str], organization_id: Optional[str] = None, *,
                 timeout: int = DEFAULT_TIMEOUT, notes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Censys Platform API v3 global search (the legacy search.censys.io v2 API
    was retired in 2026): `POST /v3/global/search/query` with a Personal Access
    Token (Bearer) and, for organisation accounts, `?organization_id=`. Body
    `{query, page_size (max 100), page_token}`, no `fields`, so each hit is the whole Host resource
    ({ip, dns, autonomous_system, location, services[]{port, protocol, software[], vulns[], threats[],
    exposures[], misconfigs[], compromises[], cert, ...}}), paged by `result.next_page_token`. Every
    in-scope DNS name on a host gets its ports, protocols, CPEs and CVEs.

    Then the same search for the domain's web properties (`web.hostname`, the name itself or any name under
    it): hits[].webproperty_v1.resource {hostname, port, endpoints, software, vulns, threats, labels, cert,
    exposures, misconfigs, compromises}, one per hostname:port, folded per name. A plan without the web
    property dataset is noted; the hosts stand."""
    domain = _norm_domain(domain)
    if not token:
        raise RuntimeError("Censys Personal Access Token missing")
    records: List[Dict[str, Any]] = []
    for host in _censys_search(f'host.dns.names: "{domain}"', "host", token, organization_id, timeout, notes,
                               lambda: len(records)):
            ports: Set[int] = set()
            services: List[Dict[str, Any]] = []
            cpes: Set[str] = set()
            for s in host.get("services") or []:
                if s.get("port") is not None:
                    ports.add(s["port"])
                services.append({"port": s.get("port"), "service_name": s.get("protocol")})
                cpes.update(sw["cpe"] for sw in s.get("software") or [] if sw.get("cpe"))
            vendor = _censys_host(host)
            raw = _no_whois(host)
            network = ((host.get("whois") or {}).get("network")) if isinstance(host.get("whois"), dict) else None
            if network:  # the network block (allocation, CIDRs, handle); the organisation part can name people
                raw["whois"] = {"network": network}
            for name in (host.get("dns") or {}).get("names") or []:
                records.append({"name": name, "ips": [host["ip"]] if host.get("ip") else [],
                                "open_ports": sorted(ports), "services": services, "cpes": sorted(cpes),
                                "vendor": vendor, "vendor_raw": raw, "cve_rows": _censys_cves(host)})
    webs: Dict[str, List[Dict[str, Any]]] = {}
    wq = f'web.hostname: "{domain}" or web.hostname=~`\\.{re.escape(domain)}$`'
    for wp in _censys_search(wq, "webproperty", token, organization_id, timeout, notes,
                             lambda: sum(len(v) for v in webs.values())):
        if wp.get("hostname"):
            webs.setdefault(_norm_name(wp["hostname"]), []).append(wp)
    for name, props in webs.items():
        records.append({"name": name, "open_ports": sorted({p["port"] for p in props if isinstance(p.get("port"), int)}),
                        "vendor": _censys_web(props), "vendor_raw": {"web_properties": props},
                        "cve_rows": _censys_cves({"services": props})})  # a web property carries software[] + vulns[]
    return records


def _censys_search(query: str, kind: str, token: str, organization_id: Optional[str], timeout: int,
                   notes: Optional[List[str]], count):
    """Every hits[].<kind>_v1.resource of one global search, page by page. A failed first host page raises
    (the source failed); a refused first web-property page is noted (a dataset the plan may not include)."""
    params = {"organization_id": organization_id} if organization_id else None
    payload: Dict[str, Any] = {"query": query, "page_size": 100}
    page = 1
    while True:
        try:
            body = _vendor_call("Censys", "POST", f"{CENSYS_API}/global/search/query", params=params,
                                json=payload, headers={"Authorization": f"Bearer {token}",
                                                       "Accept": "application/json"},
                                timeout=timeout) or {}
        except Exception as exc:
            if kind == "host":
                _paged_failed(notes, f"{kind} search", page, exc)
            else:
                _note(notes, f"{'not read' if page == 1 else 'cut short'}: web properties page {page} ({exc})")
            return
        result = body.get("result") or {}
        for hit in result.get("hits") or []:
            res = ((hit or {}).get(f"{kind}_v1") or {}).get("resource")
            if isinstance(res, dict):
                yield res
        next_token = result.get("next_page_token")
        if not next_token or _at_limit(notes, f"{kind} search", count()):
            return
        payload = {**payload, "page_token": next_token}
        page += 1


def _censys_web(props: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A name's web properties (WebProperty model) -> its card keys (web_*: kept apart from the host's own)."""
    out: Dict[str, Any] = {}
    for wp in props:
        _add(out, "web_ports", wp.get("port"))
        _add(out, "web_labels", *[lb.get("value") for lb in wp.get("labels") or [] if isinstance(lb, dict)])
        _add(out, "web_software", *[_svc_text(sw.get("vendor"), sw.get("product"), sw.get("version"))
                                    for sw in wp.get("software") or [] if isinstance(sw, dict) and sw.get("product")])
        _add(out, "web_vulns", *[v.get("id") for v in wp.get("vulns") or [] if isinstance(v, dict)])
        _add(out, "web_threats", *[t.get("name") or t.get("id") for t in wp.get("threats") or [] if isinstance(t, dict)])
        for kind in ("exposures", "misconfigs", "compromises"):
            _add(out, "web_risks", *[r.get("name") or r.get("id") for r in wp.get(kind) or [] if isinstance(r, dict)])
        na = ((((wp.get("cert") or {}).get("parsed") or {}).get("validity_period") or {}).get("not_after"))
        if na and (not out.get("web_cert_not_after") or str(na) < str(out["web_cert_not_after"])):
            out["web_cert_not_after"] = na
    if out.get("web_vulns"):  # only when Censys names CVEs: no key is "not measured", never "none"
        out["web_vuln_count"] = len(out["web_vulns"])
    return out


def _censys_cvss(v: Dict[str, Any]) -> Any:
    m = v.get("metrics") or {}
    for k in ("cvss_v31", "cvss_v30", "cvss_v40"):
        if isinstance(m.get(k), dict) and m[k].get("score") is not None:
            return m[k]["score"]
    return None


def _censys_cves(host: Dict[str, Any]) -> List[Dict[str, Any]]:
    """services[].vulns[] ({id, severity, kev[], metrics.cvss_v31.score, ...}) as register rows."""
    rows = []
    for s in host.get("services") or []:
        if not isinstance(s, dict):
            continue
        sw = next((x for x in s.get("software") or [] if isinstance(x, dict)), {})
        for v in s.get("vulns") or []:
            if isinstance(v, dict):
                rows.append(_cve_row(v.get("id"), software=sw.get("product"), vendor=sw.get("vendor"),
                                     version=sw.get("version"), cvss=_censys_cvss(v),
                                     severity=v.get("severity") if str(v.get("severity")).lower() != "unknown" else None,
                                     exploitability="on CISA KEV" if v.get("kev") else None))
    return [r for r in rows if r]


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
    for kind in ("exposures", "misconfigs", "compromises"):  # the Risk model: {id, name, severity, ...}
        names = sorted({r.get("name") or r.get("id") for s in svcs for r in s.get(kind) or []
                        if isinstance(r, dict) and (r.get("name") or r.get("id"))})
        if names:
            out.update({kind: names, f"{kind}_count": len(names)})
    out["software"] = sorted({_svc_text(sw.get("vendor"), sw.get("product"), sw.get("version")) for s in svcs
                              for sw in s.get("software") or [] if isinstance(sw, dict) and sw.get("product")})
    out["ports"] = sorted({s["port"] for s in svcs if s.get("port") is not None})
    out["services"] = [_svc_text(f'{s["port"]}/{s.get("transport_protocol") or "tcp"}', s.get("protocol"),
                                 *[sw.get("product") for sw in (s.get("software") or [])[:1] if isinstance(sw, dict)])
                       for s in svcs if s.get("port") is not None]
    vulns = [v for s in svcs for v in s.get("vulns") or [] if isinstance(v, dict) and v.get("id")]
    if vulns:  # only when Censys names CVEs: no key is "not measured", never "none"
        ids = sorted({v["id"] for v in vulns})
        kev = sorted({v["id"] for v in vulns if v.get("kev")})
        out.update(vulns=ids, vuln_count=len(ids), kev_vulns=kev, kev_count=len(kev))
        scores = [s for s in (_censys_cvss(v) for v in vulns) if isinstance(s, (int, float))]
        if scores:
            out["max_cvss"] = max(scores)
    network = (host.get("whois") or {}).get("network") if isinstance(host.get("whois"), dict) else None
    if isinstance(network, dict):
        out["network"] = {k: network.get(k) for k in ("name", "handle", "cidrs", "allocation_type") if network.get(k)}
    rdns = (host.get("dns") or {}).get("reverse_dns") if isinstance(host.get("dns"), dict) else None
    if rdns:  # {names[], resolved_at}
        out["reverse_dns"] = rdns.get("names") if isinstance(rdns, dict) else rdns
    expiry = sorted(str(na) for s in svcs for na in [
        (((s.get("cert") or {}).get("parsed") or {}).get("validity_period") or {}).get("not_after")] if na)
    if expiry:
        out["cert_not_after"] = expiry[0]
    return out


_ST_API = "https://api.securitytrails.com/v1"


def fetch_securitytrails(domain: str, api_key: Optional[str], *, timeout: int = DEFAULT_TIMEOUT,
                         notes: Optional[List[str]] = None, cursor: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """SecurityTrails: the subdomain list, then everything the API documents about each name.

    CRITICAL: `/domain/{domain}/subdomains` returns BARE LABELS ("www", "mail.corp"), NOT FQDNs — each
    must be joined to the seed domain. Then `GET /domain/{hostname}` per name (current A/AAAA/MX/NS/SOA/TXT
    records, first_seen, alexa_rank), the seed's `GET /domain/{d}/tags` and `GET /domain/{d}/ssl`
    (certificates incl. subdomains, paged by meta.total_pages), each certificate landing on the names it
    covers. The plan's monthly quota answers 429: the per-name reads then stop and say how far they got."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("SecurityTrails API key missing")
    hdr = {"APIKEY": api_key}

    def get(path: str, **params: Any) -> Any:
        return _vendor_call("SecurityTrails", "GET", f"{_ST_API}{path}", headers=hdr, params=params or None,
                            timeout=timeout) or {}

    body = get(f"/domain/{domain}/subdomains")
    names = [domain] + [f"{label}.{domain}" for label in body.get("subdomains") or [] if label]
    if (body.get("meta") or {}).get("limit_reached"):
        _note(notes, "cut short: the subdomain list reached the plan's limit (meta.limit_reached)")
    records: List[Dict[str, Any]] = [{"name": n} for n in names[1:]]

    tags = _extra(notes, "domain tags", lambda: get(f"/domain/{domain}/tags").get("tags"))
    if tags:
        records.append({"name": domain, "vendor": {"tags": tags}})
    certs: List[Dict[str, Any]] = []
    page = 1
    while True:
        try:
            body = get(f"/domain/{domain}/ssl", include_subdomains="true", status="all", page=page)
        except Exception as exc:  # noqa: BLE001 - recorded, never fatal
            _note(notes, f"{'not read' if page == 1 else 'cut short'}: certificates page {page} ({exc})")
            break
        certs.extend(c for c in body.get("records") or [] if isinstance(c, dict))
        if page >= int((body.get("meta") or {}).get("total_pages") or 1) or _at_limit(notes, "certificates", len(certs)):
            break
        page += 1
    for c in certs:
        for n in {_norm_name(x) for x in c.get("dns_names") or [] if isinstance(x, str)}:
            records.append({"name": n, "vendor": {"certificates": [c]}, "_st_cert": c})

    rot, read = _rotate(cursor, f"{domain} name details", names), set()
    for i, name in enumerate(rot):
        try:
            detail = get(f"/domain/{name}")
        except _RateLimited as exc:
            _note(notes, f"cut short: per-name details stopped after {i} of {len(names)} names ({exc})")
            break
        except Exception as exc:  # noqa: BLE001
            _note(notes, f"not read: details of {name} ({exc})")
            continue
        read.add(name)
        if isinstance(detail, dict) and detail:
            records.append({"name": name, "vendor": _st_fold(detail), "vendor_raw": detail})
    records.extend(_rotated(notes, rot, read, lambda n: [n]))
    return _st_merge_certs(records)


def _st_fold(d: Dict[str, Any]) -> Dict[str, Any]:
    """GET /domain/{hostname} -> its card keys: each current DNS record type's values, plus first_seen."""
    out = {k: d[k] for k in ("hostname", "alexa_rank", "apex_domain", "subdomain_count") if d.get(k) not in (None, "")}
    for rtype, key in (("a", "ip"), ("aaaa", "ip"), ("mx", "host"), ("ns", "nameserver"), ("txt", "value"),
                       ("soa", "email")):
        rec = (d.get("current_dns") or {}).get(rtype) or {}
        vals = [v.get(key) for v in rec.get("values") or [] if isinstance(v, dict) and v.get(key)]
        if rtype == "soa":  # the SOA contact mailbox is a person's / team's address: only its TTL is kept
            vals = [v.get("ttl") for v in rec.get("values") or [] if isinstance(v, dict) and v.get("ttl") is not None]
            rtype = "soa_ttl"
        if vals:
            out[rtype] = vals
        if rec.get("first_seen"):
            out[f"{rtype}_first_seen"] = rec["first_seen"]
    return out


def _st_merge_certs(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Several certificates name one host: one record per name carrying all of them + the soonest expiry."""
    by_name: Dict[str, List[Dict[str, Any]]] = {}
    out = []
    for r in records:
        c = r.pop("_st_cert", None)
        if c is None:
            out.append(r)
        else:
            by_name.setdefault(r["name"], []).append(c)
    for n, certs in by_name.items():
        live = sorted((c for c in certs if c.get("not_after")), key=lambda c: str(c["not_after"]))
        v: Dict[str, Any] = {"certificates": certs}
        if live:
            soonest = live[0]
            v.update(cert_not_after=soonest["not_after"], cert_not_before=soonest.get("not_before"),
                     cert_issuer=(soonest.get("issuer") or {}).get("organization"),
                     cert_serial=soonest.get("serial_number"))
        out.append({"name": n, "vendor": {k: x for k, x in v.items() if x not in (None, "", [])}})
    return out


def fetch_virustotal(domain: str, api_key: Optional[str], *,
                     timeout: int = DEFAULT_TIMEOUT, notes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """VirusTotal: the seed's own domain object (`GET /api/v3/domains/{d}`) and its subdomains relationship
    (`GET /api/v3/domains/{d}/subdomains`, full domain objects, cursor-paged via meta.cursor). Each item's
    id is the FQDN; its last_dns_records A/AAAA values give IPs."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("VirusTotal API key missing")
    hdr = {"x-apikey": api_key}
    records: List[Dict[str, Any]] = []
    params: Dict[str, Any] = {"limit": 40}
    page = 1
    while True:
        try:
            body = _vendor_call("VirusTotal", "GET", f"https://www.virustotal.com/api/v3/domains/{domain}/subdomains",
                                params=params, headers=hdr, timeout=timeout) or {}
        except Exception as exc:
            _paged_failed(notes, "subdomains", page, exc)
            break
        for item in body.get("data") or []:
            dns = (item.get("attributes") or {}).get("last_dns_records") or []
            records.append({"name": item.get("id") or "",
                            "ips": [r["value"] for r in dns if r.get("type") in ("A", "AAAA") and r.get("value")],
                            "vendor": _no_whois(item.get("attributes"))})
        cursor = (body.get("meta") or {}).get("cursor")
        if not cursor or _at_limit(notes, "subdomains", len(records)):
            break
        params = {**params, "cursor": cursor}
        page += 1
    seed = _extra(notes, "the seed domain's own object", lambda: _vendor_call(
        "VirusTotal", "GET", f"https://www.virustotal.com/api/v3/domains/{domain}", headers=hdr, timeout=timeout))
    attrs = ((seed or {}).get("data") or {}).get("attributes") if isinstance(seed, dict) else None
    if isinstance(attrs, dict) and attrs:
        dns = attrs.get("last_dns_records") or []
        records.append({"name": domain, "vendor": _no_whois(attrs),
                        "ips": [r["value"] for r in dns if isinstance(r, dict) and r.get("type") in ("A", "AAAA")
                                and r.get("value")]})
    return records


_OTX = "https://otx.alienvault.com/api/v1/indicators"
# Indicator sections the OTX DirectConnect API documents (whois is left out: registrant data is personal).
_OTX_DOMAIN_SECTIONS = ("geo", "malware", "url_list", "http_scans")
_OTX_HOST_SECTIONS = ("general", "geo", "malware", "url_list", "http_scans")
_OTX_CALL_SPACING_S = 0.4  # OTX allows 10,000 requests an hour per key: about 2.5 a second


def fetch_otx(domain: str, api_key: Optional[str], *, timeout: int = DEFAULT_TIMEOUT,
              notes: Optional[List[str]] = None, cursor: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """AlienVault OTX: `GET /indicators/domain/{d}/passive_dns` -> passive_dns[] of {hostname, address,
    record_type} (one unpaged reply), the seed domain's general / geo / malware / url_list / http_scans
    sections, and every in-scope hostname's own sections (`/indicators/hostname/{h}/{section}`). A section
    the account cannot read is noted; the names always stand."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("AlienVault OTX API key missing")
    hdr = {"X-OTX-API-KEY": api_key}

    def get(kind: str, ind: str, section: str) -> Any:
        return _vendor_call("AlienVault OTX", "GET", f"{_OTX}/{kind}/{ind}/{section}", headers=hdr, timeout=timeout)

    body = get("domain", domain, "passive_dns") or {}
    records = [{"name": r.get("hostname") or "",
                "ips": [r["address"]] if r.get("record_type") in ("A", "AAAA") and r.get("address") else [],
                "vendor": r}
               for r in body.get("passive_dns") or [] if isinstance(r, dict)]
    general = _extra(notes, "seed general section", lambda: get("domain", domain, "general"))
    if isinstance(general, dict) and general:
        records.insert(0, {"name": domain, "vendor": _no_whois(general)})
    seed: Dict[str, Any] = {}
    for section in _OTX_DOMAIN_SECTIONS:
        got = _extra(notes, f"seed {section} section", lambda s=section: get("domain", domain, s))
        if isinstance(got, dict) and got:
            seed[section] = got
    if seed:
        records.append({"name": domain, "vendor": seed})
    hostnames = sorted(h for h in {_norm_name(r["name"]) for r in records if r.get("name")} - {domain}
                       if _in_scope(h, domain))
    rot, read, stopped = _rotate(cursor, f"{domain} hostname sections", hostnames), set(), False
    for i, h in enumerate(rot):
        sections: Dict[str, Any] = {}
        for section in _OTX_HOST_SECTIONS:
            time.sleep(_OTX_CALL_SPACING_S)
            try:
                got = get("hostname", h, section)
            except _RateLimited as exc:
                _note(notes, f"cut short: hostname sections stopped after {i} of {len(hostnames)} names ({exc})")
                stopped = True
                break
            except Exception as exc:  # noqa: BLE001
                _note(notes, f"not read: hostname {section} section ({exc})")
                continue
            if isinstance(got, dict) and got:
                sections[section] = got
        if stopped:
            break
        read.add(h)
        if sections:
            general = sections.pop("general", {})
            records.append({"name": h, "vendor": {**_no_whois(general), **sections}})
    return records + _rotated(notes, rot, read, lambda h: [h])


_FULLHUNT = "https://fullhunt.io/api/v1"


def fetch_fullhunt(domain: str, api_key: Optional[str], *,
                   timeout: int = DEFAULT_TIMEOUT, notes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """FullHunt `GET /api/v1/domain/{d}/details` (unpaged): hosts[] host objects {host, ip_address,
    network_ports, products, tags, dns, ip_metadata, cdn, cloud, http_status_code, http_title,
    cert_object, ...}. The whole host object is kept (the certificate's e-mail addresses and the
    domain whois left out). A plan smaller than the result set is noted (metadata counts)."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("FullHunt API key missing")
    body = _vendor_call("FullHunt", "GET", f"{_FULLHUNT}/domain/{domain}/details",
                        headers={"X-API-KEY": api_key}, timeout=timeout) or {}
    meta = body.get("metadata") or {}
    total, avail = meta.get("all_results_count"), meta.get("available_results_for_user")
    if isinstance(total, int) and isinstance(avail, int) and total > avail:
        _note(notes, f"not read: {total - avail} of {total} hosts beyond the FullHunt plan's result limit")
    records: List[Dict[str, Any]] = []
    for h in body.get("hosts") or []:
        if isinstance(h, str):
            records.append({"name": h})
            continue
        if not isinstance(h, dict) or not h.get("host"):
            continue
        host = dict(h)
        if isinstance(host.get("cert_object"), dict):
            host["cert_object"] = {k: v for k, v in host["cert_object"].items() if k != "email_addresses"}
        ports = [p for p in host.get("network_ports") or [] if isinstance(p, int)]
        records.append({"name": host["host"], "ips": [host["ip_address"]] if host.get("ip_address") else [],
                        "open_ports": ports, "vendor": host})
    return records


_FOFA_PAGE = 10_000
# Every documented search/all field, by the account tier FOFA opens it at (en.fofa.info/api). The first four
# feed the merge. A tier the account lacks is refused (error: true): the read steps down a tier and says so.
_FOFA_TIERS = (
    ("free", ("host", "ip", "port", "protocol", "country", "country_name", "region", "city", "longitude",
              "latitude", "asn", "org", "domain", "os", "server", "icp", "title", "jarm", "header", "banner",
              "cert", "base_protocol", "link", "cert.issuer.org", "cert.issuer.cn", "cert.subject.org",
              "cert.subject.cn", "tls.ja3s", "tls.version", "cert.sn", "cert.not_before", "cert.not_after",
              "cert.domain", "status_code")),
    ("personal", ("header_hash", "banner_hash", "banner_fid")),
    ("professional", ("cname", "lastupdatetime", "product", "product_category")),
    ("business", ("product.version", "icon_hash", "cert.is_valid", "cname_domain", "body", "cert.is_match",
                  "cert.is_equal")),
    ("enterprise", ("icon", "fidv2", "structinfo")),
)
_FOFA_FIELDS = tuple(f for _t, fs in _FOFA_TIERS for f in fs)
_FOFA_LISTED = {"port": "ports", "protocol": "protocols", "product": "products", "base_protocol": "base_protocols",
                "link": "links", "status_code": "status_codes", "title": "titles", "server": "servers"}
_FOFA_HOST_SPACING_S = 1.0  # host aggregation: 1 request a second


def _fofa_size(fields) -> int:
    """FOFA caps a page at 500 rows when `body` is asked for, 2,000 with cert / banner, else 10,000."""
    return 500 if "body" in fields else 2000 if {"cert", "banner"} & set(fields) else _FOFA_PAGE


def fetch_fofa(domain: str, api_key: Optional[str], *, email: Optional[str] = None, timeout: int = DEFAULT_TIMEOUT,
               notes: Optional[List[str]] = None, cursor: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """FOFA search `domain="{d}"`: `GET /api/v1/search/all?qbase64=...&fields=<every field the account's
    tier opens>&page=n&size=<cap>` -> results[] rows, `size` = total matches, then the host aggregation
    `GET /api/v1/host/{name}?detail=true` (ports with products) per name. `host` may carry a scheme and
    port; both are stripped so the name folds onto the same key as the other sources, and port/protocol
    become enrichment. Each name's rows fold into one vendor record (its ports, protocols, products,
    titles... as lists; the rest first value wins)."""
    import base64
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("FOFA API key missing")
    base: Dict[str, Any] = {"key": api_key, "qbase64": base64.b64encode(f'domain="{domain}"'.encode()).decode()}
    if email:
        base["email"] = email  # legacy accounts authenticate with email+key
    tiers = [t for t, _f in _FOFA_TIERS]
    fields: tuple = _FOFA_FIELDS
    records: List[Dict[str, Any]] = []
    hosts: Dict[str, Dict[str, Any]] = {}
    page = 1
    while True:
        size = _fofa_size(fields)
        try:
            body = _vendor_call("FOFA", "GET", "https://fofa.info/api/v1/search/all",
                                params={**base, "fields": ",".join(fields), "size": size, "page": page},
                                timeout=timeout) or {}
        except Exception as exc:
            _paged_failed(notes, "search", page, exc)
            break
        if body.get("error"):
            if page == 1 and len(tiers) > 1:  # this account's tier lacks the top fields: step down one tier
                dropped = dict(_FOFA_TIERS)[tiers.pop()]
                fields = tuple(f for f in fields if f not in dropped)
                _note(notes, f"not read: FOFA fields {', '.join(dropped)} (not in this account's plan: "
                             f"{str(body.get('errmsg'))[:120]})")
                continue
            if page == 1:
                raise RuntimeError(f"FOFA error: {str(body.get('errmsg'))[:200]}")
            _note(notes, f"cut short: search stopped at page {page} ({str(body.get('errmsg'))[:120]})")
            break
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
            for k, v in zip(fields[1:], row[1:]):
                if v in (None, ""):
                    continue
                if k in _FOFA_LISTED:  # one row per port: collect them all
                    _add(agg, _FOFA_LISTED[k], port_i if k == "port" else v)
                    if k in ("server", "title"):  # the card's first-value keys stay as they were
                        agg.setdefault(k, v)
                elif k in ("asn", "org"):  # the card's documented keys (as_number / as_organization)
                    agg.setdefault("as_number" if k == "asn" else "as_organization", v)
                elif not agg.get(k.replace(".", "_")):  # cert.not_after -> cert_not_after: a card path, not a nesting
                    agg[k.replace(".", "_")] = v
        if page * size >= int(body.get("size") or 0) or _at_limit(notes, "search", len(records)):
            break
        page += 1
    rot, read = _rotate(cursor, f"{domain} host aggregation", hosts), set()
    for i, name in enumerate(rot):
        if i:
            time.sleep(_FOFA_HOST_SPACING_S)
        try:
            detail = _vendor_call("FOFA", "GET", f"https://fofa.info/api/v1/host/{name}",
                                  params={**{k: v for k, v in base.items() if k != "qbase64"}, "detail": "true"},
                                  timeout=timeout) or {}
        except Exception as exc:  # noqa: BLE001
            _note(notes, f"not read: host aggregation from {name} on ({exc})")
            break  # a plan without host aggregation (or the rate limit) refuses every name alike
        if detail.get("error"):
            _note(notes, f"not read: host aggregation ({str(detail.get('errmsg'))[:120]})")
            break
        read.add(name)
        agg = hosts[name]
        agg["host_detail"] = detail
        for p in detail.get("ports") or []:
            if isinstance(p, dict):
                _add(agg, "products", *[x.get("product") for x in p.get("products") or [] if isinstance(x, dict)])
                _add(agg, "product_categories",
                     *[x.get("category") for x in p.get("products") or [] if isinstance(x, dict)])
        if detail.get("update_time"):
            agg["update_time"] = detail["update_time"]
    records.extend({"name": n, "vendor": {k: v for k, v in agg.items() if k not in ("results", "host_detail")},
                    "vendor_raw": {"fields": list(fields), "results": agg["results"],
                                   **({"host": agg["host_detail"]} if agg.get("host_detail") else {})}}
                   for n, agg in hosts.items())
    return records + _rotated(notes, rot, read, lambda n: [n])


_NETLAS_PAGE, _NETLAS_MAX_START = 20, 9980  # Netlas serves 20 documents a call; `start` goes to 9,980


def _netlas_search(index: str, q: str, api_key: str, timeout: int, notes: Optional[List[str]]):
    """Every document of one Netlas search index (`GET /api/{index}/`), 20 a call by `start`."""
    start = 0
    while True:
        try:
            body = _vendor_call("Netlas", "GET", f"https://app.netlas.io/api/{index}/", params={"q": q, "start": start},
                                headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout) or {}
        except Exception as exc:
            if index == "domains":
                _paged_failed(notes, f"{index} search", start // _NETLAS_PAGE + 1, exc)
            else:
                _note(notes, f"{'not read' if not start else 'cut short'}: {index} search at {start} ({exc})")
            return
        items = body.get("items") or []
        yield from items
        if len(items) < _NETLAS_PAGE:
            return
        start += _NETLAS_PAGE
        if start > _NETLAS_MAX_START:
            _note(notes, f"cut short: {index} search reached Netlas's 10,000-result paging limit")
            return


def fetch_netlas(domain: str, api_key: Optional[str], *, timeout: int = DEFAULT_TIMEOUT,
                 notes: Optional[List[str]] = None, cursor: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Netlas: domains search `GET /api/domains/?q=...` (DNS records per name) and responses search
    `GET /api/responses/?q=host:...` (every scanned service: port, protocol, http, certificate, cve[],
    tag[], geo, isp, whois.asn), API key as Bearer, 20 a call by `start`. Services fold per host."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("Netlas API key missing")
    records: List[Dict[str, Any]] = []
    for item in _netlas_search("domains", f"domain:*.{domain} OR domain:{domain}", api_key, timeout, notes):
        data = (item or {}).get("data") or {}
        a = data.get("a") or []
        records.append({"name": data.get("domain") or "", "ips": [a] if isinstance(a, str) else list(a),
                        "vendor": data, "vendor_raw": item or {}})
    hosts: Dict[str, Dict[str, Any]] = {}
    for item in _netlas_search("responses", f"host:*.{domain} OR host:{domain}", api_key, timeout, notes):
        data = (item or {}).get("data") or {}
        name = _norm_name(str(data.get("host") or ""))
        if not name:
            continue
        port = data.get("port") if isinstance(data.get("port"), int) else None
        rows = [_cve_row(c.get("name"), software=c.get("match_product"), cvss=c.get("base_score"),
                         severity=c.get("severity"), exploitability="public exploit" if c.get("has_exploit") else None)
                for c in data.get("cve") or [] if isinstance(c, dict)]
        records.append({"name": name, "ips": [data["ip"]] if data.get("ip") else [],
                        "open_ports": [port] if port else [], "cve_rows": [r for r in rows if r],
                        "services": [{"port": port, "service_name": data.get("protocol")}] if port else []})
        _netlas_service(hosts.setdefault(name, {}), data)
    records.extend({"name": n, "vendor": {k: v for k, v in agg.items() if k != "responses"},
                    "vendor_raw": {"responses": agg["responses"]}} for n, agg in hosts.items())
    names = sorted({n for n in (_norm_name(r.get("name") or "") for r in records) if n and _in_scope(n, domain)})
    rot, read = _rotate(cursor, f"{domain} host summaries", names), set()
    for i, name in enumerate(rot):
        if i:
            time.sleep(_NETLAS_HOST_SPACING_S)
        try:
            body = _vendor_call("Netlas", "GET", f"https://app.netlas.io/api/host/{name}/",
                                headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout) or {}
        except Exception as exc:  # noqa: BLE001 - plan, daily quota or rate limit: every name alike
            _note(notes, f"{'not read' if not i else 'cut short'}: host summary from {name} on, "
                         f"{len(names) - i} of {len(names)} names ({exc})")
            break
        read.add(name)
        if isinstance(body, dict) and body:
            records.append({"name": name, "vendor": _netlas_host(body), "vendor_raw": {"host": body}})
    return records + _rotated(notes, rot, read, lambda n: [n])


_NETLAS_HOST_SPACING_S = 1.0  # 60 requests a minute


def _netlas_host(b: Dict[str, Any]) -> Dict[str, Any]:
    """GET /api/host/{name}/ (HostResponseByDomain) -> the card keys its documented examples show: ports[]
    {port, protocol}, software[]{tag[]{fullname}}, ioc[]{tags, fseen, lseen}, related_domains_count."""
    out: Dict[str, Any] = {}
    _add(out, "host_ports", *[p.get("port") for p in b.get("ports") or [] if isinstance(p, dict)])
    _add(out, "host_software", *[t.get("fullname") or t.get("name") for s in b.get("software") or []
                                 if isinstance(s, dict) for t in s.get("tag") or [] if isinstance(t, dict)])
    iocs = [x for x in b.get("ioc") or [] if isinstance(x, dict)]
    if isinstance(b.get("ioc"), list):  # the section answered: 0 IoCs is a measurement
        out["ioc_count"] = len(iocs)
    _add(out, "ioc_tags", *[t for x in iocs for t in x.get("tags") or []])
    seen = sorted(str(x["lseen"]) for x in iocs if x.get("lseen"))
    if seen:
        out["ioc_last_seen"] = seen[-1]
    if b.get("related_domains_count") is not None:
        out["related_domains_count"] = b["related_domains_count"]
    return out


def _netlas_service(agg: Dict[str, Any], d: Dict[str, Any]) -> None:
    """Fold one Netlas response document into the host's card keys (docs.netlas.io field reference)."""
    d = {k: v for k, v in d.items() if k != "whois"} | (
        {"whois": {"asn": d["whois"]["asn"]}} if isinstance(d.get("whois"), dict) and d["whois"].get("asn") else {})
    agg.setdefault("responses", []).append(d)
    _add(agg, "ports", d.get("port"))
    _add(agg, "protocols", d.get("protocol"))
    for c in d.get("cve") or []:
        if isinstance(c, dict) and c.get("name"):
            _add(agg, "cves", c["name"])
            if c.get("has_exploit"):
                _add(agg, "cves_with_exploit", c["name"])
            if isinstance(c.get("base_score"), (int, float)) and c["base_score"] > (agg.get("max_cvss") or 0):
                agg["max_cvss"] = c["base_score"]
    if agg.get("cves"):  # only when Netlas names CVEs: no key is "not measured", never "none"
        agg["cve_count"] = len(agg["cves"])
        agg["exploitable_cve_count"] = len(agg.get("cves_with_exploit") or [])
    _add(agg, "tags", *[t.get("name") for t in d.get("tag") or [] if isinstance(t, dict)])
    mis = d.get("misconfiguration")
    _add(agg, "misconfigurations", *[m.get("name") for m in (mis if isinstance(mis, list) else [mis])
                                     if isinstance(m, dict)])
    if agg.get("misconfigurations"):
        agg["misconfiguration_count"] = len(agg["misconfigurations"])
    http = d.get("http") if isinstance(d.get("http"), dict) else {}
    _add(agg, "http_titles", http.get("title"))
    _add(agg, "http_status", http.get("status_code"))
    for k, v in (("ip", d.get("ip")), ("isp", d.get("isp")), ("jarm", d.get("jarm")),
                 ("country", (d.get("geo") or {}).get("country")), ("city", (d.get("geo") or {}).get("city")),
                 ("asn", ((d.get("whois") or {}).get("asn") or {}).get("number")),
                 ("as_name", ((d.get("whois") or {}).get("asn") or {}).get("name"))):
        if v not in (None, "", []) and not agg.get(k):
            agg[k] = v
    cert = d.get("certificate") if isinstance(d.get("certificate"), dict) else {}
    end = (cert.get("validity") or {}).get("end")
    if end and (not agg.get("cert_not_after") or str(end) < str(agg["cert_not_after"])):
        agg["cert_not_after"] = end
        agg["cert_issuer"] = (cert.get("issuer") or {}).get("organization") if isinstance(cert.get("issuer"), dict) \
            else cert.get("issuer_dn")
    if d.get("@timestamp") and str(d["@timestamp"]) > str(agg.get("last_scanned") or ""):
        agg["last_scanned"] = d["@timestamp"]


_URLSCAN_PAGE = 100


def fetch_urlscan(domain: str, api_key: Optional[str], *,
                  timeout: int = DEFAULT_TIMEOUT, notes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """urlscan.io Search API: `GET /api/v1/search?q=page.apexDomain:{d}&size=100`
    (`api-key` header) -> results[].page {domain, ip}; the next, older batch is
    asked for with `search_after` = the last result's `sort` values, until a
    short page. Then the newest scan of each name in full (`GET /api/v1/result/{uuid}/`: verdicts of
    every engine, lists, processors such as the detected technologies) and a summary of every request
    of its page load (`data.requests[]`: URL without query string, type, status, MIME type, size, IP, ASN).
    Cookies, console lines, headers and query strings are left out: they carry session tokens."""
    domain = _norm_domain(domain)
    if not api_key:
        raise RuntimeError("urlscan.io API key missing")
    hdr = {"api-key": api_key}
    params: Dict[str, Any] = {"q": f"page.apexDomain:{domain}", "size": _URLSCAN_PAGE}
    records: List[Dict[str, Any]] = []
    newest: Dict[str, str] = {}
    page = 1
    while True:
        try:
            body = _vendor_call("urlscan.io", "GET", "https://urlscan.io/api/v1/search",
                                params=params, headers=hdr, timeout=timeout) or {}
        except Exception as exc:
            _paged_failed(notes, "search", page, exc)
            break
        results = body.get("results") or []
        for r in results:
            pg = (r or {}).get("page") or {}
            name = _norm_name(pg.get("domain") or "")
            records.append({"name": pg.get("domain") or "", "ips": [pg["ip"]] if pg.get("ip") else [],
                            "vendor": r or {}})  # newest scan first, so its values win
            if name and (r or {}).get("_id") and name not in newest:
                newest[name] = r["_id"]
        sort = (results[-1] or {}).get("sort") if results else None
        if len(results) < _URLSCAN_PAGE or not sort or _at_limit(notes, "search", len(records)):
            break
        params = {**params, "search_after": ",".join(str(v) for v in sort)}
        page += 1
    for i, (name, uid) in enumerate(sorted(newest.items())):
        try:
            res = _vendor_call("urlscan.io", "GET", f"https://urlscan.io/api/v1/result/{uid}/",
                               headers=hdr, timeout=timeout) or {}
        except _RateLimited as exc:
            _note(notes, f"cut short: scan results stopped after {i} of {len(newest)} names ({exc})")
            break
        except Exception as exc:  # noqa: BLE001
            _note(notes, f"not read: scan result of {name} ({exc})")
            continue
        if isinstance(res, dict) and res:
            detail = {k: v for k, v in res.items() if k != "data"}
            wappa = ((((detail.get("meta") or {}).get("processors") or {}).get("wappa") or {}).get("data")) or []
            reqs = [_urlscan_request(r) for r in ((res.get("data") or {}).get("requests") or []) if isinstance(r, dict)]
            vendor = {"result_detail": detail, "requests": reqs, "request_count": len(reqs),
                      "request_types": sorted({r["type"] for r in reqs if r.get("type")}),
                      "failed_request_count": sum(1 for r in reqs if isinstance(r.get("status"), int)
                                                  and r["status"] >= 400),
                      "technologies": sorted({w.get("app") for w in wappa if isinstance(w, dict) and w.get("app")})}
            records.append({"name": name, "vendor": {k: v for k, v in vendor.items() if v or v == 0}})
    return records


def _urlscan_request(r: Dict[str, Any]) -> Dict[str, Any]:
    """One data.requests[] entry (Chrome DevTools request / response + urlscan's asn / geoip) -> its summary."""
    req = (r.get("request") or {}).get("request") or {}
    resp = r.get("response") or {}
    rr = resp.get("response") or {}
    url = str(req.get("url") or rr.get("url") or "").split("#", 1)[0].split("?", 1)[0]
    asn = resp.get("asn") or {}
    out = {"url": url[:500], "method": req.get("method"), "type": (r.get("request") or {}).get("type") or resp.get("type"),
           "status": rr.get("status"), "mime_type": rr.get("mimeType"), "protocol": rr.get("protocol"),
           "ip": rr.get("remoteIPAddress"), "port": rr.get("remotePort"), "size": resp.get("dataLength"),
           "transfer_size": resp.get("encodedDataLength"), "asn": asn.get("asn"), "asn_name": asn.get("name"),
           "country": (resp.get("geoip") or {}).get("country")}
    return {k: v for k, v in out.items() if v not in (None, "")}


# provider key -> callable(domain, creds, timeout[, notes]). Adding a keyed source is one fetcher above +
# one row here + its connector adapter (connectors/providers/<key>.py). `notes` collects what a source could
# not read (plan, quota, rate limit) for its connector's sync history.
KEYED_SOURCES = {  # (domain, creds, timeout, notes, cursor): cursor = this source's per-name read cursors
    "shodan": lambda d, c, t, n=None, cur=None: fetch_shodan(d, c.get("api_key"), timeout=t, notes=n, cursor=cur),
    "censys": lambda d, c, t, n=None, cur=None: fetch_censys(d, c.get("personal_access_token"), c.get("organization_id"),
                                                             timeout=t, notes=n),
    "securitytrails": lambda d, c, t, n=None, cur=None: fetch_securitytrails(d, c.get("api_key"), timeout=t, notes=n,
                                                                             cursor=cur),
    "virustotal": lambda d, c, t, n=None, cur=None: fetch_virustotal(d, c.get("api_key"), timeout=t, notes=n),
    "otx": lambda d, c, t, n=None, cur=None: fetch_otx(d, c.get("api_key"), timeout=t, notes=n, cursor=cur),
    "fullhunt": lambda d, c, t, n=None, cur=None: fetch_fullhunt(d, c.get("api_key"), timeout=t, notes=n),
    "fofa": lambda d, c, t, n=None, cur=None: fetch_fofa(d, c.get("api_key"), email=c.get("email"), timeout=t, notes=n,
                                                         cursor=cur),
    "netlas": lambda d, c, t, n=None, cur=None: fetch_netlas(d, c.get("api_key"), timeout=t, notes=n, cursor=cur),
    "urlscan": lambda d, c, t, n=None, cur=None: fetch_urlscan(d, c.get("api_key"), timeout=t, notes=n),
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
            if rec.get("partial"):  # this source's per-name read of the name waits for a later run (adds no name)
                if name in merged:
                    merged[name]["partial"].add(tag)
                continue
            b = merged.setdefault(name, {
                "evidence": set(), "ips": set(),
                "open_ports": set(), "services": [], "cpes": set(), "vendor": {}, "vendor_raw": {},
                "cve_rows": {}, "partial": set(),
            })
            b["evidence"].add(tag)
            b["ips"].update(rec.get("ips") or [])
            b["open_ports"].update(rec.get("open_ports") or [])
            b["services"].extend(rec.get("services") or [])
            b["cpes"].update(rec.get("cpes") or [])
            if "cve_rows" in rec:  # present (even empty) = the source measured this name's services for CVEs
                rows = b["cve_rows"].setdefault(tag, [])
                rows.extend(r for r in rec["cve_rows"] or [] if r not in rows)
            for slot in ("vendor", "vendor_raw"):  # first value of each vendor key wins
                if isinstance(rec.get(slot), dict):
                    v = b[slot].setdefault(tag, {})
                    for k, x in rec[slot].items():
                        v.setdefault(k, x)
    return merged


def _connector_sections(fqdn: str, vendor: Dict[str, Dict[str, Any]],
                        vendor_raw: Dict[str, Dict[str, Any]],
                        cve_rows: Optional[Dict[str, List[Dict[str, Any]]]] = None,
                        partial: Optional[Set[str]] = None) -> Dict[str, Any]:
    """{provider: {record_id, data, raw[, cves]}}: each source's registered asset fields for this name
    (data), everything it sent about the name (raw, whois dropped) and, when the source measured the
    name's services, the CVEs it names there (cves, for the vulnerability register)."""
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
    for provider, rows in (cve_rows or {}).items():
        if provider in out:
            out[provider]["cves"] = rows
    for provider in partial or ():  # not fully read this run: the card keeps earlier fields, no CVE is closed
        if provider in out:
            out[provider]["partial"] = True
    return out


def _name_window(domain: str, names: List[str], max_names: int, seen: Optional[Set[str]],
                 cursors: Optional[Dict[str, Dict[str, Any]]]) -> List[str]:
    """This run's `max_names` of a domain's sorted names: names no earlier run wrote first, then the rest
    rotating from where the last run stopped, wrapping round (connectors' Rotation). The position is kept in
    every source's cursors (cursors[provider]["<domain> names"]), so it rides their sync history like the
    per-name reads. `seen` None = unknown: every name rotates."""
    from grc.modules.connectors.providers._device_reports import Rotation
    what = f"{domain} names"
    fresh = [] if seen is None else [n for n in names if n not in seen]
    window = fresh[:max_names]
    pos = next(({what: c[what]} for c in (cursors or {}).values() if what in c), {})
    old = names if seen is None else [n for n in names if n in seen]
    if old and len(window) < max_names:
        rot = Rotation(pos, what, old, key=lambda n: n, seconds=float("inf"), max_items=max_names - len(window))
        window += list(rot)
        rot.finish()
    for c in (cursors or {}).values():
        if what in pos:
            c[what] = pos[what]
        else:
            c.pop(what, None)
    return sorted(window)


def collect_domain(domain: str, *, resolve: bool = True,
                   timeout: int = DEFAULT_TIMEOUT,
                   max_names: int = DEFAULT_MAX_NAMES,
                   sources: Optional[Dict[str, Dict[str, str]]] = None,
                   notes: Optional[Dict[str, List[str]]] = None,
                   cursors: Optional[Dict[str, Dict[str, Any]]] = None,
                   seen: Optional[Set[str]] = None,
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
    `notes` (optional) collects, per provider, what a source could not read (plan, quota, rate limit,
    a failed source) so the caller can put it on the connector's sync history.
    `cursors` (optional) holds, per provider, where its per-name reads stopped; each source continues there and
    stores where the next run continues (the caller keeps them on the connector's sync history).
    `seen` (optional): names earlier runs already wrote; over `max_names` the unseen ones go first (_name_window).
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
            sourced.append((provider, fetch(domain, sources[provider] or {}, timeout,
                                            None if notes is None else notes.setdefault(provider, []),
                                            None if cursors is None else cursors.setdefault(provider, {}))))
        except Exception as exc:
            logger.warning("external_collect: %s source failed for %s", provider, domain, exc_info=True)
            if notes is not None:
                notes.setdefault(provider, []).append(f"failed: {exc}"[:300])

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
        # A very large domain: this run writes a window of max_names and the next runs the rest (never a
        # permanent cut). "cut short" keeps the register from closing CVEs on an asset only part-read here.
        logger.warning("external_collect: %s returned %d names; this run reads %d of them",
                       domain, len(names), max_names)
        names = _name_window(domain, names, max_names, seen, cursors)
        for provider in (notes if notes is not None else {}):
            _note(notes[provider], f"cut short: {domain}: read {len(names)} of {len(merged)} names this run; "
                                   f"the rest follow next run")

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
            connectors=_connector_sections(fqdn, b["vendor"], b["vendor_raw"], b["cve_rows"], b["partial"]) or None,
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
