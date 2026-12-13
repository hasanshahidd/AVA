"""EASM sources write their own connector_<provider> card on the asset a name resolves to.

Each test runs the REAL collector fetcher through the guarded transport against a strict mock of
the vendor's documented reply (tests/vendor_mock.py), then the REAL resolver creates the asset on
SQLite. The card's data must carry the registered fields, write_section must get everything the
vendor sent about the name (raw=, whois dropped), and the existing `surface` evidence stays.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-easm-asset-fields")

import base64

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AssetExternalIdentity, AuditLog, DiscoveryObservation, ITAsset
from grc.modules.asset_discovery.services import external_collect as ec
from grc.modules.asset_discovery.services import resolver
from grc.modules.connectors.registry import get_provider_meta
from grc.modules.risk_posture import telemetry as tel
from grc.services.connector_asset import score_value

from tests.vendor_mock import VendorMock, bearer, header, query_key

KEY = "easm-key-1"


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(
        eng, tables=[ITAsset.__table__, AuditLog.__table__, AssetExternalIdentity.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


SENT = {}  # provider -> {record_id: the raw= vendor record the resolver handed write_section}


@pytest.fixture()
def mock(monkeypatch):
    monkeypatch.setattr(ec, "fetch_crtsh", lambda domain, **kw: [])
    from grc.services import connector_asset
    real = connector_asset.write_section
    SENT.clear()

    def spy(asset, **kw):
        SENT.setdefault(kw["provider"], {})[kw["record_id"]] = kw.get("raw")
        return real(asset, **kw)
    monkeypatch.setattr(connector_asset, "write_section", spy)
    holder = {}

    def start(*hosts):
        holder["m"] = VendorMock(*hosts)
        return holder["m"]
    yield start, monkeypatch
    if "m" in holder:
        holder["m"].stop()


def _assets(db, provider, creds):
    """collect_domain (this source only) -> one asset per name through the real resolver."""
    out = {}
    for d in ec.collect_domain("bank.com", resolve=False, sources={provider: creds}):
        obs = DiscoveryObservation(tenant_id=1, run_id=1, job_id=1, source=d["source"], host_name=d["host_name"],
                                   ip_address=d["ip_address"], fqdn=d["fqdn"], raw=d["raw"], resolution="pending")
        out[d["fqdn"]] = resolver._create_from(db, 1, obs)
    return out


def _card(asset, provider):
    sec = asset.platform_properties[f"connector_{provider}"]
    meta = get_provider_meta(provider)
    assert (sec["provider"], sec["label"], sec["category"], sec["source"]) == (
        provider, meta.label, "easm_source", "connector")
    assert set(sec["data"]) <= {f.key for f in meta.asset_fields}  # registered fields only
    return sec["data"]


# ─── Shodan: GET /dns/domain/{d} + GET /shodan/host/search (banners, one per ip:port) ─────────

def test_shodan_banners_fold_into_one_card_per_host(db, mock):
    start, mp = mock
    auth = query_key("key", KEY)
    m = start("api.shodan.io")
    m.route("GET", "/dns/domain/bank.com", auth=auth, query={"key", "page", "history", "type"},
            reply={"domain": "bank.com", "subdomains": ["www"], "more": False,
                   "data": [{"subdomain": "www", "type": "A", "value": "203.0.113.9", "last_seen": "2026-12-01"}]})
    loc = {"city": "Karachi", "country_code": "PK", "country_name": "Pakistan", "latitude": 24.9, "longitude": 67.0}
    https = {"ip_str": "203.0.113.9", "ip": 3405803785, "port": 443, "transport": "tcp", "product": "nginx",
             "version": "1.24.0", "org": "Bank Ltd", "isp": "Example ISP", "asn": "AS64500", "os": None,
             "hostnames": ["www.bank.com"], "domains": ["bank.com"], "location": loc,
             "timestamp": "2026-12-01T10:00:00.123456", "tags": ["cloud"], "cpe23": ["cpe:2.3:a:f5:nginx:1.24.0"],
             "vulns": {"CVE-2023-44487": {"verified": False, "cvss": 7.5, "summary": "HTTP/2 rapid reset"}},
             "ssl": {"cert": {"expired": True, "expires": "20251201235959Z", "issued": "20250901000000Z",
                              "subject": {"CN": "www.bank.com"}, "issuer": {"C": "US", "O": "Let's Encrypt",
                                                                            "CN": "R3"}}},
             "data": "HTTP/1.1 200 OK\r\nServer: nginx\r\n"}
    ssh = {"ip_str": "203.0.113.9", "port": 22, "transport": "tcp", "product": "OpenSSH", "version": "8.9p1",
           "org": "Bank Ltd", "asn": "AS64500", "hostnames": ["www.bank.com"], "location": loc,
           "timestamp": "2026-11-28T08:00:00.000000", "data": "SSH-2.0-OpenSSH_8.9p1"}
    def search(r):
        assert r.query["minify"] == "false"  # full banners, not the truncated default
        return {"total": 2, "matches": [https, ssh]}
    m.route("GET", "/shodan/host/search", auth=auth, required={"query"}, query={"key", "page", "facets", "minify"},
            reply=search)
    m.start(mp)

    www = _assets(db, "shodan", {"api_key": KEY})["www.bank.com"]
    data = _card(www, "shodan")
    assert data["vuln_count"] == 1 and data["vulns"] == ["CVE-2023-44487"]
    assert data["cert_expired"] is True and data["cert_expires"] == "20251201235959Z"
    assert data["ports"] == [22, 443]
    assert data["services"] == ["443/tcp nginx 1.24.0", "22/tcp OpenSSH 8.9p1"]
    assert (data["org"], data["isp"], data["asn"], data["country"]) == ("Bank Ltd", "Example ISP", "AS64500", "Pakistan")
    assert data["ip"] == "203.0.113.9" and data["tags"] == ["cloud"] and data["hostnames"] == ["www.bank.com"]
    assert data["last_update"] == "2026-12-01T10:00:00.123456"
    assert (data["city"], data["country_code"], data["domains"]) == ("Karachi", "PK", ["bank.com"])
    assert data["cpes"] == ["cpe:2.3:a:f5:nginx:1.24.0"] and data["cert_issuer"] == "Let's Encrypt"
    assert "os" not in data  # an empty vendor value stays out
    assert SENT["shodan"]["www.bank.com"] == {"matches": [https, ssh]}  # every banner, in full
    assert www.platform_properties["surface"]["open_ports"] == [22, 443]  # the surface write is untouched
    assert www.origin_source == "easm"


# ─── Censys Platform v3: POST /v3/global/search/query -> result.hits[].host_v1.resource ─────

def test_censys_host_resource_lands_with_vulns_and_cert_expiry(db, mock):
    start, mp = mock
    m = start("api.platform.censys.io")
    resource = {
        "ip": "203.0.113.10", "dns": {"names": ["vpn.bank.com"]},
        "autonomous_system": {"asn": 64500, "name": "BANK-AS", "bgp_prefix": "203.0.113.0/24",
                              "country_code": "PK", "description": "BANK-AS"},
        "location": {"continent": "Asia", "country": "Pakistan", "country_code": "PK", "city": "Karachi",
                     "timezone": "Asia/Karachi"},
        "labels": [{"value": "REMOTE_ACCESS"}], "service_count": 2,
        "operating_system": {"vendor": "fortinet", "product": "fortios", "version": "7.2.4"},
        "whois": {"organization": {"name": "Bank Ltd"}, "contacts": {"abuse": {"email": "abuse@bank.com"}}},
        "services": [
            {"port": 443, "protocol": "HTTP", "transport_protocol": "tcp",
             "software": [{"vendor": "fortinet", "product": "fortigate", "version": "7.2.4",
                           "cpe": "cpe:2.3:o:fortinet:fortios:7.2.4:*:*:*:*:*:*:*"}],
             "cert": {"fingerprint_sha256": "ab" * 32,
                      "parsed": {"validity_period": {"not_before": "2024-04-28T08:37:58Z",
                                                     "not_after": "2025-04-28T08:37:58Z"}}},
             "labels": [{"value": "LOGIN_PAGE"}],
             "vulns": [{"id": "CVE-2024-21762", "severity": "critical", "kev": True,
                        "metrics": {"cvss_v31": {"score": 9.8}}}]},
            {"port": 22, "protocol": "SSH", "transport_protocol": "tcp"}],
    }
    m.route("POST", "/v3/global/search/query", auth=bearer("pat-1"), json={"query"},
            reply={"result": {"total_hits": 1, "next_page_token": "", "query_duration_millis": 3,
                              "hits": [{"host_v1": {"resource": resource, "matched_services": []}}]}})
    m.start(mp)

    data = _card(_assets(db, "censys", {"personal_access_token": "pat-1"})["vpn.bank.com"], "censys")
    assert data["vulns"] == ["CVE-2024-21762"] and data["vuln_count"] == 1
    assert data["cert_expiry"] == "2025-04-28T08:37:58Z"
    assert data["ports"] == [22, 443] and data["services"] == ["443/tcp HTTP fortigate", "22/tcp SSH"]
    assert (data["asn"], data["as_name"], data["country"], data["city"]) == (64500, "BANK-AS", "Pakistan", "Karachi")
    assert data["labels"] == ["REMOTE_ACCESS"] and data["service_labels"] == ["LOGIN_PAGE"]
    assert (data["os"], data["os_vendor"], data["service_count"], data["bgp_prefix"]) == (
        "fortios", "fortinet", 2, "203.0.113.0/24")
    assert data["cpes"] == ["cpe:2.3:o:fortinet:fortios:7.2.4:*:*:*:*:*:*:*"]
    assert SENT["censys"]["vpn.bank.com"] == {k: v for k, v in resource.items() if k != "whois"}  # the full host, no whois
    cert = next(f for f in get_provider_meta("censys").asset_fields if f.key == "cert_expiry")
    assert score_value(cert, data["cert_expiry"]) == 1.0  # expired certificate = full factor


# ─── VirusTotal: GET /api/v3/domains/{d}/subdomains -> data[].attributes (domain object) ──────

def _vt_attrs(malicious):
    return {"last_analysis_stats": {"harmless": 60, "malicious": malicious, "suspicious": 1, "undetected": 25,
                                    "timeout": 0},
            "last_analysis_results": {"Kaspersky": {"category": "malicious", "result": "phishing"}},
            "last_analysis_date": 1764000000, "reputation": -12, "total_votes": {"harmless": 0, "malicious": 2},
            "registrar": "Example Registrar", "tags": ["dga"], "categories": {"Forcepoint": "phishing"},
            "creation_date": 1100000000, "whois": "Registrant Name: Jane Doe\nRegistrant Email: jane@bank.com",
            "last_https_certificate": {"validity": {"not_after": "2026-08-12 12:07:40",
                                                    "not_before": "2026-05-14 12:07:40"}},
            "last_dns_records": [{"type": "A", "value": "203.0.113.11", "ttl": 300}]}


def test_virustotal_malicious_engines_land_and_score(db, mock):
    start, mp = mock
    m = start("www.virustotal.com")
    m.route("GET", "/api/v3/domains/bank.com/subdomains", auth=header("x-apikey", KEY), query={"limit", "cursor"},
            reply={"data": [{"id": "pay.bank.com", "type": "domain", "attributes": _vt_attrs(3)}],
                   "meta": {"count": 1}, "links": {"self": "https://www.virustotal.com/api/v3/domains/bank.com/subdomains"}})
    m.start(mp)

    asset = _assets(db, "virustotal", {"api_key": KEY})["pay.bank.com"]
    data = _card(asset, "virustotal")
    assert (data["malicious"], data["suspicious"], data["harmless"], data["undetected"]) == (3, 1, 60, 25)
    assert (data["reputation"], data["malicious_votes"], data["registrar"]) == (-12, 2, "Example Registrar")
    assert data["cert_not_after"] == "2026-08-12 12:07:40" and data["tags"] == ["dga"]
    assert data["cert_not_before"] == "2026-05-14 12:07:40" and data["timeout"] == 0
    assert data["categories"] == {"Forcepoint": "phishing"}
    assert SENT["virustotal"]["pay.bank.com"] == {k: v for k, v in _vt_attrs(3).items() if k != "whois"}
    assert "Jane" not in str(asset.platform_properties)  # no registrant personal data anywhere

    # Risk Posture: the scored field is a factor in the EASM category, and its value scores full.
    factor = tel.catalog()["easm_source"]["factors"]["virustotal__malicious"]
    assert factor["kind"] == "field" and factor["weight"] == 40.0
    assert score_value(factor["field"], data["malicious"]) == 1.0
    assert score_value(factor["field"], 0) == 0.0
    assert tel._field_factor(factor, asset)[0] == 1.0


# ─── AlienVault OTX: passive_dns per name + /general pulse_info for the seed ─────────────────

def test_otx_passive_dns_and_seed_pulse_count(db, mock):
    start, mp = mock
    auth = header("X-OTX-API-KEY", KEY)
    m = start("otx.alienvault.com")
    m.route("GET", "/api/v1/indicators/domain/bank.com/passive_dns", auth=auth, reply={"count": 2, "passive_dns": [
        {"address": "198.51.100.2", "first": "2024-01-01T00:00:00", "last": "2026-11-30T00:00:00",
         "hostname": "bank.com", "record_type": "A", "indicator_link": "/indicator/hostname/bank.com",
         "flag_url": "assets/images/flags/pk.png", "flag_title": "Pakistan", "asset_type": "domain", "asn": "AS64500 bank"},
        {"address": "198.51.100.3", "first": "2025-02-01T00:00:00", "last": "2026-11-29T00:00:00",
         "hostname": "mail.bank.com", "record_type": "A", "asset_type": "hostname", "asn": "AS64500 bank"}]})
    m.route("GET", "/api/v1/indicators/domain/bank.com/general", auth=auth, reply={
        "indicator": "bank.com", "type": "domain", "whois": "http://whois.domaintools.com/bank.com",
        "alexa": "", "sections": ["general", "passive_dns"], "false_positive": [],
        "validation": [{"source": "majestic", "message": "rank #4000", "name": "Majestic top domain"}],
        "pulse_info": {"count": 2, "pulses": [{"id": "p1", "name": "Phishing kit"}], "references": [], "related": {}}})
    m.start(mp)

    assets = _assets(db, "otx", {"api_key": KEY})
    apex, mail = _card(assets["bank.com"], "otx"), _card(assets["mail.bank.com"], "otx")
    assert apex["pulse_count"] == 2 and apex["address"] == "198.51.100.2" and apex["asn"] == "AS64500 bank"
    assert (mail["record_type"], mail["first_seen"], mail["last_seen"]) == ("A", "2025-02-01T00:00:00", "2026-11-29T00:00:00")
    assert apex["pulses"] == ["Phishing kit"] and apex["validation"] == ["Majestic top domain"]
    assert apex["country"] == "Pakistan"
    assert "pulse_count" not in mail  # pulses are only asked for the seed domain
    otx = SENT["otx"]["bank.com"]
    assert otx["sections"] == ["general", "passive_dns"] and otx["flag_title"] == "Pakistan"
    assert "whois" not in otx and SENT["otx"]["mail.bank.com"]["hostname"] == "mail.bank.com"
    assert all(f.score is None for f in get_provider_meta("otx").asset_fields)  # not a malicious verdict


def test_otx_general_failure_keeps_the_names(db, mock):
    start, mp = mock
    m = start("otx.alienvault.com")
    m.route("GET", "/api/v1/indicators/domain/bank.com/passive_dns", auth=header("X-OTX-API-KEY", KEY),
            reply={"passive_dns": [{"hostname": "mail.bank.com", "address": "198.51.100.3", "record_type": "A"}]})
    m.start(mp)  # no /general route -> 404
    assert _card(_assets(db, "otx", {"api_key": KEY})["mail.bank.com"], "otx")["address"] == "198.51.100.3"


# ─── FOFA: GET /api/v1/search/all rows (every field the plan opens) + GET /api/v1/host/{name} ─

def test_fofa_rows_fold_into_one_card_per_host(db, mock):
    start, mp = mock
    m = start("fofa.info")
    rows = [{"host": "https://portal.bank.com:8443", "ip": "203.0.113.20", "port": "8443", "protocol": "https",
             "country_name": "Pakistan", "asn": "64500", "org": "BANK-AS", "server": "nginx", "title": "Portal",
             "product": "nginx", "cert.not_after": "2026-01-01 00:00:00", "cert.issuer.org": "DigiCert",
             "lastupdatetime": "2026-12-01 10:00:00"},
            {"host": "portal.bank.com", "ip": "203.0.113.20", "port": "80", "protocol": "http",
             "country_name": "Pakistan", "asn": "64500", "org": "BANK-AS", "server": "nginx", "title": ""}]
    asked = []

    def search(r):
        assert base64.b64decode(r.query["qbase64"]).decode() == 'domain="bank.com"'
        fields = r.query["fields"].split(",")
        asked.append(fields)
        if "structinfo" in fields:  # an account below Enterprise: FOFA refuses the plan's fields
            return {"error": True, "errmsg": "[820001] no permission for field structinfo"}
        assert r.query["size"] == "500"  # `body` asked: FOFA's documented 500-row cap
        return {"error": False, "size": 2, "page": 1, "mode": "extended", "query": 'domain="bank.com"',
                "results": [[row.get(f, "") for f in fields] for row in rows]}
    m.route("GET", "/api/v1/search/all", auth=query_key("key", KEY), required={"key", "qbase64"},
            query={"fields", "page", "size", "full", "email"}, reply=search)
    m.route("GET", "/api/v1/host/portal.bank.com", auth=query_key("key", KEY), query={"key", "detail"},
            reply={"error": False, "host": "portal.bank.com", "update_time": "2026-12-01 10:00:00",
                   "ports": [{"port": 443, "protocol": "https", "products": [
                       {"product": "Microsoft-IIS", "category": "Web Servers", "level": 3}]}]})
    m.start(mp)

    notes = {}
    obs = ec.collect_domain("bank.com", resolve=False, sources={"fofa": {"api_key": KEY}}, notes=notes)
    assert asked[0][:4] == ["host", "ip", "port", "protocol"] and "structinfo" in asked[0]
    assert "structinfo" not in asked[1] and "body" in asked[1]           # one tier down, the rest still read
    assert any("not read: FOFA fields icon, fidv2, structinfo" in n for n in notes["fofa"]), notes
    asset = resolver._create_from(db, 1, DiscoveryObservation(
        tenant_id=1, run_id=1, job_id=1, source="external", fqdn="portal.bank.com", resolution="pending",
        raw=next(o for o in obs if o["fqdn"] == "portal.bank.com")["raw"]))
    data = _card(asset, "fofa")
    assert data["ports"] == [8443, 80] and data["protocols"] == ["https", "http"]
    assert (data["ip"], data["country"], data["as_number"], data["as_organization"], data["server"], data["title"]) == (
        "203.0.113.20", "Pakistan", "64500", "BANK-AS", "nginx", "Portal")
    assert (data["cert_not_after"], data["cert_issuer_org"], data["last_update"]) == (
        "2026-01-01 00:00:00", "DigiCert", "2026-12-01 10:00:00")
    assert data["products"] == ["nginx", "Microsoft-IIS"], notes and data["product_categories"] == ["Web Servers"]
    sent = SENT["fofa"]["portal.bank.com"]
    assert len(sent["results"]) == 2 and sent["fields"][0] == "host" and sent["host"]["ports"][0]["port"] == 443


# ─── Netlas: GET /api/domains/ -> items[].data ──────────────────────────────────────────────

def test_netlas_dns_record_lands(db, mock):
    start, mp = mock
    m = start("app.netlas.io")
    m.route("GET", "/api/domains/", auth=bearer(KEY), required={"q"}, query={"start", "fields", "source_type"},
            reply={"items": [{"data": {"domain": "api.bank.com", "a": ["203.0.113.30"], "level": 3, "zone": "com",
                                       "cname": ["edge.cdn.net"], "ns": ["ns1.bank.com"], "mx": ["mx.bank.com"],
                                       "txt": ["v=spf1 -all"], "@timestamp": "2026-11-20T10:00:00Z"},
                              "highlight": {}}]})
    m.start(mp)

    data = _card(_assets(db, "netlas", {"api_key": KEY})["api.bank.com"], "netlas")
    assert data == {"a": ["203.0.113.30"], "cname": ["edge.cdn.net"], "mx": ["mx.bank.com"], "ns": ["ns1.bank.com"],
                    "txt": ["v=spf1 -all"], "domain": "api.bank.com", "zone": "com", "level": 3,
                    "last_updated": "2026-11-20T10:00:00Z"}
    assert SENT["netlas"]["api.bank.com"]["highlight"] == {} and SENT["netlas"]["api.bank.com"]["data"]["domain"] == "api.bank.com"


# ─── urlscan.io: GET /api/v1/search -> results[] {task, page, stats, verdicts, sort} ─────────

def test_urlscan_newest_scan_lands(db, mock):
    start, mp = mock
    m = start("urlscan.io")

    def scan(uid, when, title, score):
        return {"_id": uid, "sort": [1764000000000, uid], "result": f"https://urlscan.io/api/v1/result/{uid}/",
                "screenshot": f"https://urlscan.io/screenshots/{uid}.png",
                "task": {"visibility": "public", "method": "api", "domain": "promo.bank.com", "apexDomain": "bank.com",
                         "time": when, "uuid": uid, "url": "https://promo.bank.com/?session=abc"},
                "stats": {"uniqIPs": 3, "requests": 20, "dataLength": 1000},
                "page": {"country": "PK", "server": "nginx", "ip": "198.51.100.40", "mimeType": "text/html",
                         "title": title, "url": "https://promo.bank.com/?session=abc", "tlsValidDays": 89,
                         "tlsAgeDays": 10, "tlsIssuer": "R3", "domain": "promo.bank.com", "apexDomain": "bank.com",
                         "asnname": "BANK-AS, PK", "asn": "AS64500", "status": "200", "umbrellaRank": 50000},
                "verdicts": {"malicious": False, "score": score}}
    m.route("GET", "/api/v1/search", auth=header("api-key", KEY), required={"q"}, query={"size", "search_after"},
            reply={"total": 2, "took": 5, "has_more": False, "results": [
                scan("u-new", "2026-11-30T09:00:00.000Z", "Promo", 0),
                scan("u-old", "2026-10-01T09:00:00.000Z", "Old promo", 50)]})
    m.start(mp)

    data = _card(_assets(db, "urlscan", {"api_key": KEY})["promo.bank.com"], "urlscan")
    assert (data["title"], data["last_scan"], data["verdict_score"]) == ("Promo", "2026-11-30T09:00:00.000Z", 0)
    assert data["verdict_malicious"] is False and data["tls_issuer"] == "R3" and data["umbrella_rank"] == 50000
    assert (data["ip"], data["asn"], data["asn_name"], data["status"]) == ("198.51.100.40", "AS64500", "BANK-AS, PK", "200")
    assert (data["mime_type"], data["uniq_ips"], data["visibility"]) == ("text/html", 3, "public")
    assert "session=abc" not in str(data)  # URLs are not card fields...
    assert SENT["urlscan"]["promo.bank.com"]["_id"] == "u-new"  # ...but the full newest result is handed over


# ─── SecurityTrails + FullHunt: their own cards ─────────────────────────────────────────────

def test_securitytrails_card_from_domain_details_and_certificates(db, mock):
    start, mp = mock
    m = start("api.securitytrails.com")
    auth = header("APIKEY", KEY)
    m.route("GET", "/v1/domain/bank.com/subdomains", auth=auth, query={"children_only", "include_inactive"},
            reply={"endpoint": "/v1/domain/bank.com/subdomains", "subdomain_count": 1, "subdomains": ["sso"],
                   "meta": {"limit_reached": True}})
    m.route("GET", "/v1/domain/bank.com/tags", auth=auth, reply={"tags": ["bank"]})
    m.route("GET", "/v1/domain/bank.com/ssl", auth=auth, query={"include_subdomains", "status", "page"},
            reply={"meta": {"total_pages": 1}, "records": [
                {"dns_names": ["sso.bank.com"], "not_after": "2025-06-01T00:00:00Z", "not_before": "2024-06-01T00:00:00Z",
                 "serial_number": "0a", "issuer": {"organization": ["DigiCert"]}, "subject": {"common_name": "sso.bank.com"}}]})
    for name in ("bank.com", "sso.bank.com"):
        m.route("GET", f"/v1/domain/{name}", auth=auth, reply={"hostname": name, "alexa_rank": 9000, "current_dns": {
            "a": {"first_seen": "2020-01-01", "values": [{"ip": "203.0.113.50", "ip_count": 1}]},
            "mx": {"values": [{"priority": 10, "host": "mx.bank.com", "host_count": 1}]},
            "ns": {"values": [{"nameserver": "ns1.bank.com", "nameserver_count": 1}]},
            "soa": {"values": [{"ttl": 3600, "email": "hostmaster@bank.com", "email_count": 1}]},
            "txt": {"values": [{"value": "v=spf1 -all"}]}}})
    m.start(mp)

    notes = {}
    obs = {o["fqdn"]: o for o in ec.collect_domain("bank.com", resolve=False,
                                                    sources={"securitytrails": {"api_key": KEY}}, notes=notes)}
    assert any("limit_reached" in n or "plan" in n for n in notes["securitytrails"])  # the vendor's cap is visible
    asset = resolver._create_from(db, 1, DiscoveryObservation(
        tenant_id=1, run_id=1, job_id=1, source="external", fqdn="sso.bank.com", resolution="pending",
        raw=obs["sso.bank.com"]["raw"]))
    data = _card(asset, "securitytrails")
    assert data["a"] == ["203.0.113.50"] and data["mx"] == ["mx.bank.com"] and data["ns"] == ["ns1.bank.com"]
    assert (data["cert_not_after"], data["cert_serial"]) == ("2025-06-01T00:00:00Z", "0a")
    assert "hostmaster@bank.com" not in str(asset.platform_properties)          # the SOA e-mail is personal data
    f = next(x for x in get_provider_meta("securitytrails").asset_fields if x.key == "cert_not_after")
    assert score_value(f, data["cert_not_after"]) == 1.0                         # an expired certificate scores


def test_fullhunt_card_from_domain_details(db, mock):
    start, mp = mock
    m = start("fullhunt.io")
    m.route("GET", "/api/v1/domain/bank.com/details", auth=header("X-API-KEY", KEY),
            reply={"domain": "bank.com", "metadata": {"all_results_count": 5, "available_results_for_user": 1},
                   "hosts": [{"host": "sso.bank.com", "domain": "bank.com", "ip_address": "203.0.113.60",
                              "network_ports": [443], "products": ["nginx"], "is_live": True, "is_cdn": False,
                              "cloud": {"provider": "AWS", "region": "me-south-1"}, "http_status_code": 200,
                              "http_title": "SSO", "dns": {"a": ["203.0.113.60"], "cname": []},
                              "ip_metadata": {"asn": 64500, "organization": "BANK-AS", "country_code": "PK"},
                              "cert_object": {"not_after": "2026-01-01", "issuer_organization": "DigiCert",
                                              "email_addresses": ["admin@bank.com"]},
                              "tags": ["sso"], "last_seen": "2026-12-01"}]})
    m.start(mp)

    notes = {}
    obs = {o["fqdn"]: o for o in ec.collect_domain("bank.com", resolve=False,
                                                    sources={"fullhunt": {"api_key": KEY}}, notes=notes)}
    assert any("4" in n for n in notes["fullhunt"])                    # 4 of 5 hosts beyond the plan: noted
    asset = resolver._create_from(db, 1, DiscoveryObservation(
        tenant_id=1, run_id=1, job_id=1, source="external", fqdn="sso.bank.com", resolution="pending",
        raw=obs["sso.bank.com"]["raw"]))
    data = _card(asset, "fullhunt")
    assert (data["ip"], data["ports"], data["cloud_provider"], data["http_title"]) == (
        "203.0.113.60", [443], "AWS", "SSO")
    assert "admin@bank.com" not in str(asset.platform_properties)


# ─── Merge path + crt.sh-only shape ─────────────────────────────────────────────────────────

def test_rediscovery_refreshes_the_card_on_the_existing_asset(db):
    asset = ITAsset(tenant_id=1, name="pay.bank.com", asset_type="infrastructure", fqdn="pay.bank.com",
                    platform_properties={"surface": {"open_ports": [443]}, "connector_defender": {"data": {"x": 1}}})
    db.add(asset)
    db.flush()
    raw = {"source_system": "external", "external_id": "pay.bank.com", "connectors": {
        "virustotal": {"record_id": "pay.bank.com", "connection_id": 5, "data": {"malicious": 0}}}}
    resolver._merge_into(db, asset, DiscoveryObservation(tenant_id=1, source="external", fqdn="pay.bank.com", raw=raw))
    pp = asset.platform_properties
    assert pp["connector_virustotal"]["data"] == {"malicious": 0} and pp["connector_virustotal"]["connection_id"] == 5
    assert pp["surface"] == {"open_ports": [443]} and pp["connector_defender"] == {"data": {"x": 1}}


def test_crtsh_only_observation_has_no_connectors_key(monkeypatch):
    monkeypatch.setattr(ec, "fetch_crtsh", lambda domain, **kw: [{"name_value": "www.bank.com"}])
    (obs,) = ec.collect_domain("bank.com", resolve=False)
    assert "connectors" not in obs["raw"]
