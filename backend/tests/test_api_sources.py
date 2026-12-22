"""API discovery sources: mobile app file (APK/IPA + zip guards), web front-end (127.0.0.1 fixture, GET only,
guards), traffic files (HAR + each log format, secret stripping, path templating), candidates, portal, manual +
CSV, and every source landing on one asset per normalised base URL."""
import http.server
import io
import ipaddress
import json
import threading
import zipfile

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AssetRelationship, AuditLog, Base, ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.api_security import classify as C, service as S
from grc.modules.api_security.models import ApiSpec
from grc.modules.api_security.sources import candidates, manual, mobile_app, portal, traffic, web_frontend
from grc.modules.api_security.sources.extract import template_path
from grc.modules.api_security.sources.upsert import add_many

TID = 1
PUBLIC_IP = "203.0.113.10"
FAKE_KEY = "AIza" + "S" * 35          # shaped like a Google API key; never a real one


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    real = S._addresses

    def resolve(host, port):
        return [(2, 1, 6, "", (PUBLIC_IP, 0))]
    monkeypatch.setattr(S, "_resolve", resolve)
    monkeypatch.setattr(S, "_own_addresses", lambda: {ipaddress.ip_address("198.51.100.7")})
    return real


@pytest.fixture()
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng, tables=[ITAsset.__table__, ApiSpec.__table__, AssetRelationship.__table__,
                                          Vulnerability.__table__, VulnerabilityAssetLink.__table__,
                                          AuditLog.__table__])
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    yield s
    s.close()


def _asset(db, host, asset_type="web", **kw):
    a = ITAsset(tenant_id=TID, name=host, asset_type=asset_type, host_name=host, **kw)
    db.add(a)
    db.commit()
    return a


def _apis(db):
    return db.query(ITAsset).filter(ITAsset.asset_type == "api").all()


# ── mobile app file ────────────────────────────────────────────────────────────────────────────

def _zip(entries: dict, method=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


DEX = (b"dex\n035\x00" + b"\x00" * 40 + b"\x22https://mapi.bank.test/v1/accounts?type=x\x00"
       b"\x00\x41/api/v1/transfers/{id}\x00\x00http://schemas.android.com/apk/res/android\x00"
       b"\x00\x10/v2/cards/:cardId/block\x00https://www.google-analytics.com/collect\x00")


def test_apk_extracts_hosts_paths_and_secret_kind_only(db):
    apk = _zip({"AndroidManifest.xml": b"\x03\x00\x08\x00binary-xml", "classes.dex": DEX,
                "assets/config.json": json.dumps({"apiKey": FAKE_KEY, "base": "https://mapi.bank.test/v1"}),
                "res/drawable/logo.png": b"\x89PNG https://evil.example.net/api/x"})
    r = mobile_app.extract(apk)
    assert r["kind"] == "apk"
    routes = r["found"].routes()
    assert list(routes) == ["https://mapi.bank.test"]                  # android schema / analytics ignored, png skipped
    paths = {x["path"] for x in routes["https://mapi.bank.test"]}
    assert {"/v1/accounts", "/api/v1/transfers/{id}", "/v2/cards/{cardId}/block"} <= paths
    assert {"kind": "Google API key", "location": "assets/config.json", "count": 1} in r["secrets"]
    out = add_many(db, TID, routes, source="mobile_app", label="Mobile app file", channel="mobile",
                   detail={"secrets": r["secrets"]})
    a = db.get(ITAsset, out["added"][0]["id"])
    stored = json.dumps(a.platform_properties)
    assert FAKE_KEY not in stored and FAKE_KEY not in json.dumps(r["secrets"])
    assert a.platform_properties["found_by"] == ["Mobile app file"]
    eff = C.effective(a.platform_properties)
    assert eff["channels"] == ["mobile"] and eff["exposure"] == "internet"


def test_ipa_binary_and_plist_read():
    ipa = _zip({"Payload/Bank.app/Info.plist": b"<key>CFBundleIdentifier</key><string>pk.bank.app</string>",
                "Payload/Bank.app/Bank": b"\xcf\xfa\xed\xfe....https://api.bank.test/mobile/v3/login\x00",
                "Payload/Bank.app/Assets.car": b"https://never.read.test/api/x"})
    r = mobile_app.extract(ipa)
    assert r["kind"] == "ipa" and r["app_id"] == "pk.bank.app"
    assert list(r["found"].routes()) == ["https://api.bank.test"]


@pytest.mark.parametrize("name", ["../evil.txt", "/etc/passwd", "assets/../../x.js", "C:/win.ini"])
def test_zip_slip_refused(name):
    with pytest.raises(mobile_app.AppFileError, match="outside its own folder"):
        mobile_app.extract(_zip({"AndroidManifest.xml": b"x", name: b"x"}))


def test_zip_bomb_refused():
    with pytest.raises(mobile_app.AppFileError, match="zip bomb"):
        mobile_app.extract(_zip({"AndroidManifest.xml": b"x", "classes.dex": b"\x00" * (30 * 1024 * 1024)}))


def test_not_an_app_refused():
    with pytest.raises(mobile_app.AppFileError):
        mobile_app.extract(b"PK not really")
    with pytest.raises(mobile_app.AppFileError, match="Not an APK or IPA"):
        mobile_app.extract(_zip({"readme.txt": b"hello"}))
    with pytest.raises(mobile_app.AppFileError, match="200 MB"):
        mobile_app.open_package(b"x" * (mobile_app.MAX_APP_BYTES + 1))


# ── web front-end ──────────────────────────────────────────────────────────────────────────────

INDEX = b"""<html><head>
<script src="/static/app.js"></script><script src="https://cdn.other.test/lib.js"></script>
<link rel="modulepreload" href="/static/chunk.mjs"></head><body>web banking</body></html>"""
APP_JS = b"""
const api = axios.create({ baseURL: 'https://api.bank.test/v2' });
api.get('/accounts/' + id); axios.post('/transfers', body);
fetch(`${base}/cards/${id}/block`, { method: 'POST' });
const x = new XMLHttpRequest(); x.open('GET', '/statements?from=1');
fetch("https://gql.bank.test/graphql", { method: "POST" });
const logo = { url: '/static/logo.png' };
"""


class _Server:
    def __init__(self):
        seen = self.seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def _rec(self):
                seen.append((self.command, self.path))

            def do_GET(self):
                self._rec()
                body = {"/": INDEX, "/static/app.js": APP_JS, "/static/chunk.mjs": b"fetch('/api/v1/session')",
                        "/docs/": b'<a href="/docs/openapi.json">spec</a> <a href="https://other.test/spec.json">x</a>',
                        "/docs/openapi.json": json.dumps({"openapi": "3.0.0", "info": {"title": "Portal API"},
                                                          "servers": [{"url": "https://partner.bank.test/v1"}],
                                                          "paths": {"/consents": {"get": {}}}}).encode()}.get(self.path)
                self.send_response(200 if body is not None else 404)
                self.end_headers()
                self.wfile.write(body or b"")

            def _deny(self):
                self._rec()
                self.send_response(405)
                self.end_headers()
            do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _deny

            def log_message(self, *a):
                pass
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def server():
    s = _Server()
    yield s
    s.close()


@pytest.fixture()
def loopback_allowed(monkeypatch):
    """The real guard refuses loopback (tested below); the fixture server is on 127.0.0.1, so only these
    tests let 127.0.0.1 through, everything else still goes through the real check."""
    real, real_pin = S.check_base_url, S.pin_base_url

    def check(url):
        return url.rstrip("/") if "://127.0.0.1:" in url else real(url)
    monkeypatch.setattr(S, "check_base_url", check)
    monkeypatch.setattr(S, "pin_base_url", lambda url: (check(url), None) if "://127.0.0.1:" in url else real_pin(url))


def test_web_frontend_reads_api_calls_with_get_only(db, server, loopback_allowed):
    _asset(db, "127.0.0.1")
    r = web_frontend.crawl(db, TID, server.url + "/")
    assert server.seen and {m for m, _ in server.seen} == {"GET"}
    assert {p for _, p in server.seen} == {"/", "/static/app.js", "/static/chunk.mjs"}     # never the CDN host
    routes = r["found"].routes()
    api = {x["path"]: x["methods"] for x in routes["https://api.bank.test"]}
    # relative calls go to the configured axios baseURL; template literal pieces become {param}
    assert api["/transfers"] == ["POST"] and api["/cards/{param}/block"] == ["POST"]
    assert "/statements" in api and "/api/v1/session" in api and "/static/logo.png" not in api
    assert routes["https://gql.bank.test"][0]["path"] == "/graphql"
    assert any(s["url"].startswith("https://cdn.other.test") for s in r["skipped"])
    out = add_many(db, TID, routes, source="web_frontend", label="Web front-end", channel="web")
    assert len(out["added"]) == 2
    a = next(x for x in _apis(db) if x.host_name == "api.bank.test")
    assert C.effective(a.platform_properties)["channels"] == ["web"]


def test_web_frontend_guards(db, server):
    _asset(db, "127.0.0.1")
    with pytest.raises(S.CatalogueError, match="loopback"):            # the real base-URL guard
        web_frontend.crawl(db, TID, server.url + "/")
    with pytest.raises(S.CatalogueError, match="metadata|link-local"):
        web_frontend.crawl(db, TID, "http://169.254.169.254/latest/")
    with pytest.raises(S.CatalogueError, match="not in the IT asset inventory"):
        web_frontend.crawl(db, TID, "https://www.not-ours.test/", fetch=lambda u: pytest.fail("fetched"))
    with pytest.raises(S.CatalogueError, match="http"):
        web_frontend.crawl(db, TID, "file:///etc/passwd")
    assert server.seen == []


def test_web_frontend_caps(db, monkeypatch):
    _asset(db, "www.bank.test")
    html = "".join(f'<script src="/s{i}.js"></script>' for i in range(40))
    calls = []

    def fetch(u):
        calls.append(u)
        return html if u.endswith("/") else "fetch('/api/x')"
    monkeypatch.setattr(web_frontend, "MAX_SCRIPTS", 5)
    r = web_frontend.crawl(db, TID, "https://www.bank.test/", fetch=fetch)
    assert len(calls) == 6 and sum(1 for s in r["skipped"] if "scripts" in s["reason"]) == 35
    t = iter([0, 0, 100, 100, 100, 100, 100, 100])
    r = web_frontend.crawl(db, TID, "https://www.bank.test/", fetch=fetch, clock=lambda: next(t, 100))
    assert any("cap" in s["reason"] for s in r["skipped"])


def test_web_frontend_and_portal_send_every_get_to_the_checked_address(db, monkeypatch):
    """DNS pin: the address checked before the read is the one every GET goes to (no rebinding mid-read)."""
    _asset(db, "www.bank.test")
    pins = []
    monkeypatch.setattr(S, "_fetch", lambda u, pin=None: pins.append(pin) or None)
    with pytest.raises(web_frontend.FrontendError):
        web_frontend.crawl(db, TID, "https://www.bank.test/")
    with pytest.raises(S.CatalogueError):
        portal.read_portal(db, TID, "https://www.bank.test/docs/")
    assert len(pins) == 2 and pins[0] and pins[0] == pins[1] and pins[0][0] == "www.bank.test"


# ── developer portal ───────────────────────────────────────────────────────────────────────────

def test_portal_follows_same_origin_spec_links(db, server, loopback_allowed):
    _asset(db, "127.0.0.1")
    out = portal.read_portal(db, TID, server.url + "/docs/")
    assert {m for m, _ in server.seen} == {"GET"}
    assert [s["name"] for s in out["specs"] if s.get("api_asset_id")] == ["Portal API"]
    assert out["not_fetched"][0]["url"] == "https://other.test/spec.json"
    a = _apis(db)[0]
    assert a.platform_properties["base_url"] == "https://partner.bank.test/v1"
    assert set(a.platform_properties["found_by"]) == {"Spec probe", "Developer portal"}
    assert C.effective(a.platform_properties)["domain"] == "partner"


def test_portal_guard(db):
    with pytest.raises(S.CatalogueError, match="not in the IT asset inventory"):
        portal.read_portal(db, TID, "https://developer.partner.test/", fetch=lambda u: pytest.fail("fetched"))


# ── traffic files ──────────────────────────────────────────────────────────────────────────────

def test_path_templating():
    assert template_path("/accounts/123/cards/4111111111111111") == "/accounts/{id}/cards/{id}"
    assert template_path("/kyc/35202-1234567-1") == "/kyc/{id}"
    assert template_path("/u/550e8400-e29b-41d4-a716-446655440000?x=1") == "/u/{uuid}"
    assert template_path("/reset/aGVsbG8gd29ybGQgdG9rZW4xMjM0NTY3") == "/reset/{token}"
    assert template_path("/iban/PK36SCBL0000001123456702") == "/iban/{iban}"
    assert template_path("/v1/accounts") == "/v1/accounts"


HAR = {"log": {"entries": [
    {"startedDateTime": "2026-12-20T10:00:00Z", "_resourceType": "xhr",
     "request": {"method": "GET", "url": "https://ib.bank.test/api/accounts/1234567890?account=PK36SECRET&token=tok-SECRET-1",
                 "headers": [{"name": "Authorization", "value": "Bearer HDR-SECRET"}],
                 "cookies": [{"name": "sid", "value": "COOKIE-SECRET"}]},
     "response": {"status": 200, "content": {"mimeType": "application/json", "text": "{\"balance\": \"BODY-SECRET\"}"}}},
    {"startedDateTime": "2026-12-20T11:00:00Z", "_resourceType": "fetch",
     "request": {"method": "POST", "url": "https://ib.bank.test/api/login",
                 "postData": {"text": "{\"password\": \"PW-SECRET\"}"}},
     "response": {"status": 401, "content": {"mimeType": "application/json"}}},
    {"startedDateTime": "2026-12-20T11:05:00Z", "_resourceType": "xhr",
     "request": {"method": "GET", "url": "https://ib.bank.test/api/accounts/99"}, "response": {"status": 200}},
    {"startedDateTime": "2026-12-20T11:06:00Z", "_resourceType": "script",
     "request": {"method": "GET", "url": "https://ib.bank.test/static/main.js"}, "response": {"status": 200}},
    {"startedDateTime": "2026-12-20T11:07:00Z", "_resourceType": "xhr",
     "request": {"method": "GET", "url": "https://www.google-analytics.com/collect?v=1"}, "response": {"status": 200}},
]}}


def test_har_endpoints_counts_and_secrets_stripped(db):
    raw = json.dumps(HAR).encode()
    r = traffic.parse(raw)
    assert r["format"] == "har" and list(r["routes"]) == ["https://ib.bank.test"]
    acc = {x["path"]: x for x in r["routes"]["https://ib.bank.test"]}
    assert set(acc) == {"/api/accounts/{id}", "/api/login"}
    a = acc["/api/accounts/{id}"]
    assert (a["calls"], a["statuses"], a["query_params"]) == (2, {"200": 2}, ["account", "token"])
    assert (a["first_seen"], a["last_seen"]) == ("2026-12-20T10:00:00", "2026-12-20T11:05:00")
    out = add_many(db, TID, r["routes"], source="har", label="HAR file", channel="web",
                   detail={"file_sha256": r["file_sha256"]})
    stored = json.dumps(db.get(ITAsset, out["added"][0]["id"]).platform_properties)
    for secret in ("SECRET", "Bearer", "1234567890"):
        assert secret not in stored
    # the same file again does not double the counts
    add_many(db, TID, r["routes"], source="har", label="HAR file", channel="web", detail={"file_sha256": r["file_sha256"]})
    routes = {x["path"]: x for x in db.get(ITAsset, out["added"][0]["id"]).platform_properties["routes"]}
    assert routes["/api/accounts/{id}"]["calls"] == 2


COMBINED = (b'10.0.0.1 - - [20/Dec/2026:10:00:00 +0500] "GET /api/accounts/123?pin=4321 HTTP/1.1" 200 51 "-" "okhttp"\n'
            b'10.0.0.2 - bob [20/Dec/2026:10:05:00 +0500] "POST /api/transfers HTTP/1.1" 201 12 "-" "okhttp"\n'
            b'10.0.0.3 - - [20/Dec/2026:10:06:00 +0500] "GET /api/accounts/456 HTTP/1.1" 404 0\n'
            b'garbage line\n')
VHOST = b'ib.bank.test:443 10.0.0.1 - - [20/Dec/2026:10:00:00 +0000] "GET /api/v1/cards/4111111111111111 HTTP/2.0" 200 5 "-" "x"\n'
W3C = (b"#Software: Microsoft Internet Information Services 10.0\n#Version: 1.0\n"
       b"#Fields: date time s-ip cs-method cs-uri-stem cs-uri-query s-port cs-username c-ip cs(User-Agent) cs-host sc-status\n"
       b"2026-12-20 10:00:00 10.1.1.1 GET /api/loans/77 token=abc 443 - 10.2.2.2 Mozilla loans.bank.test 200\n"
       b"2026-12-20 10:01:00 10.1.1.1 POST /api/loans 80 443 - 10.2.2.2 Mozilla loans.bank.test 500\n")
HAPROXY = (b'Dec 20 10:00:00 lb1 haproxy[123]: 10.0.0.1:5000 [20/Dec/2026:10:00:00.123] fe_https be_api/srv1 '
           b'0/0/1/2/3 200 512 - - ---- 1/1/0/0/0 0/0 {gw.bank.test|okhttp} "GET /v1/customers/35202-1234567-1 HTTP/1.1"\n')
CSV = b"method,path,host,status,count,time\nGET,/api/rates,treasury.bank.test,200,40,2026-12-20T09:00:00\nPOST,/api/deals/9,treasury.bank.test,201,3,2026-12-20T09:30:00\n"


@pytest.mark.parametrize("raw,base,fmt,origin,path,calls", [
    (COMBINED, "https://api.bank.test", "lines", "https://api.bank.test", "/api/accounts/{id}", 2),
    (VHOST, None, "lines", "https://ib.bank.test:443", "/api/v1/cards/{id}", 1),
    (W3C, None, "w3c", "https://loans.bank.test", "/api/loans/{id}", 1),
    (HAPROXY, "https://unused.bank.test", "lines", "https://gw.bank.test", "/v1/customers/{id}", 1),
    (CSV, None, "csv", "https://treasury.bank.test", "/api/rates", 40),
])
def test_log_formats(raw, base, fmt, origin, path, calls):
    r = traffic.parse(raw, base)
    assert r["format"] == fmt
    route = next(x for x in r["routes"][origin] if x["path"] == path)
    assert route["calls"] == calls
    assert "4321" not in json.dumps(r["routes"]) and "abc" not in json.dumps(r["routes"])


def test_combined_log_details_and_host_needed():
    r = traffic.parse(COMBINED, "https://api.bank.test")
    acc = next(x for x in r["routes"]["https://api.bank.test"] if x["path"] == "/api/accounts/{id}")
    assert acc["statuses"] == {"200": 1, "404": 1} and acc["query_params"] == ["pin"]
    assert (acc["first_seen"], acc["last_seen"]) == ("2026-12-20T05:00:00", "2026-12-20T05:06:00")   # UTC
    with pytest.raises(traffic.TrafficError, match="give the API's host"):
        traffic.parse(COMBINED)
    with pytest.raises(traffic.TrafficError):
        traffic.parse(b"{not json")


# ── candidates ─────────────────────────────────────────────────────────────────────────────────

def test_candidates_from_existing_inventory(db):
    _asset(db, "api.bank.test", asset_type="server", origin_source="easm")
    _asset(db, "gateway-prod.bank.test", asset_type="server")
    _asset(db, "mail.bank.test", asset_type="server")
    _asset(db, "www.bank.test", asset_type="web")
    _asset(db, "svc.bank.test", asset_type="server", fqdn="svc.bank.test", dns_aliases=["openapi.bank.test"])
    _asset(db, "legacy.bank.test", asset_type="server", status="decommissioned")
    _asset(db, "apis-done.bank.test", asset_type="server")
    add_many(db, TID, {"https://apis-done.bank.test": [{"path": "/x", "methods": ["GET"]}]}, source="manual",
             label="Manual entry", channel=None)
    got = {c["host"]: c["reason"] for c in candidates.list_candidates(db, TID)}
    assert set(got) == {"api.bank.test", "gateway-prod.bank.test", "www.bank.test", "svc.bank.test"}
    assert got["www.bank.test"] == "web asset (web)" and "openapi" in got["svc.bank.test"]


# ── manual + CSV ───────────────────────────────────────────────────────────────────────────────

def test_manual_entry_is_a_manual_classification(db):
    a, created = manual.add_manual(db, TID, {"name": "Raast P2P", "base_url": "https://raast.bank.test/v1",
                                             "domain": "payments", "channel": "partner, mobile", "owner": "Payments IT",
                                             "exposure": "partner", "auth_type": "mtls", "notes": "via 1Link"})
    db.commit()
    eff = C.effective(a.platform_properties)
    assert created and eff["domain"] == "payments" and eff["channels"] == ["mobile", "partner"]
    assert eff["exposure"] == "partner" and set(eff["manual_fields"]) == {"domain", "channels", "exposure"}
    assert a.owner_name == "Payments IT" and a.platform_properties["auth_type"] == "mtls"
    with pytest.raises(ValueError, match="Unknown domain"):
        manual.add_manual(db, TID, {"base_url": "https://x.bank.test", "domain": "casino"})
    with pytest.raises(S.CatalogueError):
        manual.add_manual(db, TID, {"base_url": "http://127.0.0.1:8080"})


def test_manual_csv(db):
    raw = ("Name,Base URL,Domain,Channel,Owner,Exposure,Auth type,Notes\n"
           "Cards,https://cards.bank.test,cards,mobile,Cards team,internet,oauth2,\n"
           "Bad,https://bad.bank.test,casino,,,,,\n"
           "No URL,,accounts,,,,,\n"
           "Cards again,https://CARDS.bank.test:443/,,,,,,\n").encode()
    out = manual.add_csv(db, TID, raw)
    assert [x["name"] for x in out["added"]] == ["Cards"] and len(out["updated"]) == 1
    assert [e["line"] for e in out["errors"]] == [3, 4]
    with pytest.raises(S.CatalogueError, match="base_url"):
        manual.add_csv(db, TID, b"name,url\nx,y\n")


# ── one asset per base URL ─────────────────────────────────────────────────────────────────────

def test_every_source_lands_on_one_asset(db):
    spec = {"openapi": "3.0.0", "info": {"title": "Accounts"}, "servers": [{"url": "https://api.bank.test/v2"}],
            "paths": {"/accounts/{id}": {"get": {}}}}
    a = S.create_api(db, TID, text=json.dumps(spec))
    har = {"log": {"entries": [{"startedDateTime": "2026-12-20T10:00:00Z", "_resourceType": "xhr",
                                "request": {"method": "GET", "url": "https://api.bank.test/v2/accounts/42"},
                                "response": {"status": 200}}]}}
    r = traffic.parse(json.dumps(har).encode())
    add_many(db, TID, r["routes"], source="har", label="HAR file", channel="web")
    manual.add_manual(db, TID, {"base_url": "https://API.bank.test:443/v2/", "owner": "Core"})
    db.commit()
    apis = _apis(db)
    assert [x.id for x in apis] == [a.id]
    p = apis[0].platform_properties
    assert set(p["found_by"]) == {"Spec upload", "HAR file", "Manual entry"}
    assert [x["path"] for x in p["routes"]] == ["/accounts/{id}"] and p["operation_count"] == 1   # the spec's count
    assert apis[0].owner_name == "Core"


def test_nothing_is_scanned(db, monkeypatch):
    from grc.modules.api_security import runner, scheduling
    monkeypatch.setattr(runner, "start_api_scan", lambda *a, **k: pytest.fail("scan started"))
    monkeypatch.setattr(scheduling, "enqueue", lambda *a, **k: pytest.fail("scan queued"))
    add_many(db, TID, {"https://api.bank.test": [{"path": "/v1/x", "methods": ["GET"]}]}, source="har",
             label="HAR file", channel="web")
    assert not any(k.startswith("scan_") for k in _apis(db)[0].platform_properties)
