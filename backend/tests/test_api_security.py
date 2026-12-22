"""API Security phase 1: spec parser, API asset creation + probe, finding mapping, safety guards, and the
API lane run end to end with a recorded (fake) container run — no network, no docker."""
import asyncio
import io
import ipaddress
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AssetRelationship, AuditLog, Base, CredentialProfile, ITAsset, PentestScanJob, Vulnerability,
                        VulnerabilityAssetLink)
from grc.modules.api_security import router as R, runner, service as S
from grc.modules.api_security.models import ApiSpec, ApiTestUser
from grc.modules.api_security.spec_parser import SpecError, graphql_read_only, parse_spec, safe_view
from grc.modules.pentest import api_scan_tools as T
from grc.modules.pentest import service as svc

TID = 1
PUBLIC_IP, OWN_IP = "203.0.113.10", "198.51.100.7"
DNS = {"loop.bank.test": "127.0.0.1"}     # anything else resolves to PUBLIC_IP


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """No real DNS in tests: names resolve through DNS (default a public TEST-NET address)."""
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", (DNS.get(host, PUBLIC_IP), 0))])
    monkeypatch.setattr(S, "_own_addresses", lambda: {ipaddress.ip_address(OWN_IP)})
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200 if headers else 401, ""))   # no real login check
CANARY = "CANARY-tok-5f1e9c2b7a04d3e6"

OPENAPI = {
    "openapi": "3.0.3", "info": {"title": "Payments API", "version": "2.1"},
    "servers": [{"url": "https://api.bank.test/v2"}, {"url": "https://other.example.com"}],
    "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"},
                                       "key": {"type": "apiKey", "in": "header", "name": "X-API-Key"}}},
    "paths": {
        "/accounts": {"get": {"responses": {"200": {"description": "ok"}}},
                      "post": {"responses": {"201": {"description": "made"}}}},
        "/accounts/{id}": {"parameters": [{"name": "id", "in": "path", "required": True}],
                           "get": {"responses": {"200": {"description": "ok"}}},
                           "delete": {"responses": {"204": {"description": "gone"}}}},
        "/transfers": {"post": {"responses": {"201": {"description": "made"}}}},
    },
}
SWAGGER_YAML = """
swagger: "2.0"
info: {title: Legacy, version: "1"}
host: legacy.bank.test
basePath: /api
schemes: [https]
securityDefinitions: {basic: {type: basic}}
paths:
  /users:
    get: {responses: {"200": {description: ok}}}
"""
POSTMAN = {
    "info": {"_postman_id": "x", "name": "Cards", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/"},
    "item": [{"name": "folder", "item": [
        {"name": "List cards", "request": {"method": "GET", "url": {
            "raw": "https://cards.bank.test/cards?limit=10", "host": ["cards", "bank", "test"],
            "path": ["cards"], "query": [{"key": "limit", "value": "10"}]}}},
        {"name": "One card", "request": {"method": "GET", "url": "https://cards.bank.test/cards/:cardId"}},
        {"name": "Block", "request": {"method": "POST", "url": "{{base}}/cards/:cardId/block"}},
    ]}],
}
SDL = """
type Query { account(id: ID!): Account  accounts: [Account] }
type Mutation { transfer(to: ID!, amount: Int!): Boolean }
type Account { id: ID! balance: Int }
schema { query: Query mutation: Mutation }
"""


# ── spec parser ─────────────────────────────────────────────────────────────────────────────────

def test_openapi_json_parsed():
    p = parse_spec(json.dumps(OPENAPI), "payments.json")
    assert p["format"] == "openapi3" and p["title"] == "Payments API" and p["version"] == "2.1"
    assert p["base_urls"][0] == "https://api.bank.test/v2"
    assert {(o["method"], o["path"]) for o in p["operations"]} == {
        ("GET", "/accounts"), ("POST", "/accounts"), ("GET", "/accounts/{id}"), ("DELETE", "/accounts/{id}"),
        ("POST", "/transfers")}
    assert set(p["auth_types"]) == {"bearer", "api-key"}


def test_swagger_yaml_parsed():
    p = parse_spec(SWAGGER_YAML, "legacy.yaml")
    assert p["format"] == "swagger2" and p["base_urls"] == ["https://legacy.bank.test/api"]
    assert p["operations"] == [{"method": "GET", "path": "/users"}] and p["auth_types"] == ["basic"]


def test_postman_converted_to_openapi():
    p = parse_spec(json.dumps(POSTMAN), "cards.postman_collection.json")
    assert p["format"] == "postman" and p["base_urls"] == ["https://cards.bank.test"]
    ops = {(o["method"], o["path"]) for o in p["operations"]}
    assert ops == {("GET", "/cards"), ("GET", "/cards/{cardId}"), ("POST", "/cards/{cardId}/block")}
    assert p["document"]["paths"]["/cards"]["get"]["parameters"][0]["name"] == "limit"


def test_graphql_sdl_parsed_and_made_read_only():
    p = parse_spec(SDL, "schema.graphql")
    assert p["format"] == "graphql"
    assert {"method": "MUTATION", "path": "transfer"} in p["operations"]
    ro = graphql_read_only(SDL)
    assert "Mutation" not in ro.split("schema")[0] and "transfer" not in ro and "type Query" in ro
    assert "mutation:" not in ro


@pytest.mark.parametrize("text,name", [
    ("", "x.json"), ("{not json", "x.json"), ('{"hello": 1}', "x.json"),
    (json.dumps({"openapi": "3.0.0", "info": {}, "paths": {"/a": {"get": {"$ref": "https://evil.test/x.yaml"}}}}), "x.json"),
])
def test_bad_or_external_specs_refused(text, name):
    with pytest.raises(SpecError):
        parse_spec(text, name)


# ── safety guards ───────────────────────────────────────────────────────────────────────────────

def test_production_spec_keeps_only_read_operations():
    doc = T.scan_document(OPENAPI, "https://api.bank.test/v2", test_environment=False)
    methods = {m for item in doc["paths"].values() for m in item if m in ("get", "post", "delete", "put")}
    assert methods == {"get"} and "/transfers" not in doc["paths"]
    assert doc["servers"] == [{"url": "https://api.bank.test/v2"}]       # only the catalogue host
    assert "parameters" in doc["paths"]["/accounts/{id}"]                # path-level params kept
    full = T.scan_document(OPENAPI, "https://api.bank.test/v2", test_environment=True)
    assert "post" in full["paths"]["/transfers"] and "delete" in full["paths"]["/accounts/{id}"]
    assert safe_view(OPENAPI, allow_write=True) is OPENAPI


@pytest.mark.parametrize("method,url,test_env,ok", [
    ("GET", "https://api.bank.test/v2/accounts", False, True),
    ("HEAD", "https://api.bank.test/x", False, True),
    ("POST", "https://api.bank.test/v2/transfers", False, False),
    ("DELETE", "https://api.bank.test/v2/accounts/1", False, False),
    ("POST", "https://api.bank.test/v2/transfers", True, True),
    ("GET", "https://other.example.com/v2/accounts", False, False),       # not the catalogue host
    ("GET", "https://api.bank.test.evil.com/", True, False),
])
def test_allowed_method_and_host(method, url, test_env, ok):
    assert T.allowed(method, url, "https://api.bank.test/v2", test_environment=test_env)[0] is ok


def test_rate_limit_clamped_and_used_by_every_tool():
    assert (T.clamp_rps(0), T.clamp_rps(9999), T.clamp_rps("x"), T.clamp_rps(7)) == (1, T.MAX_RPS, T.DEFAULT_RPS, 7)
    ctx = {"base_url": "https://api.bank.test/v2", "kind": "openapi", "rps": 3, "test_environment": False}
    with T.bind(ctx):
        nuc = T._nuclei_argv("t", "u")[-1]
        st = T._schemathesis_argv("t", "u")[-1]
    assert "-rl 3 -c 1" in nuc and " -ni " in nuc                         # no out-of-band callback hosts
    assert "--rate-limit 3/s" in st and "-M GET -M HEAD -M OPTIONS" in st
    plan = T.zap_plan(ctx)
    scan = next(j for j in plan["jobs"] if j["type"] == "activeScan")
    assert scan["parameters"]["delayInMs"] == 333 and scan["parameters"]["threadPerHost"] == 1
    pol = scan["policyDefinition"]
    assert pol["defaultThreshold"] == "off" and {r["id"] for r in pol["rules"]} == set(T._ZAP_READ_ONLY_RULES)
    # out on a production API: Billion Laughs, Log4Shell, SSRF, Text4Shell, OS command, time-based SQLi, other methods
    assert not {40044, 40043, 40046, 40047, 90020, 90037, 40019, 40020, 40021, 40022, 40027, 90028, 40025,
                40045} & set(T._ZAP_READ_ONLY_RULES)
    test_pol = T.zap_plan({**ctx, "test_environment": True})["jobs"][2]["policyDefinition"]
    assert test_pol["defaultThreshold"] == "medium" and {r["id"] for r in test_pol["rules"]} == set(T._ZAP_OOB_RULES)
    assert plan["env"]["contexts"][0]["includePaths"] == [r"https://api\.bank\.test.*"]


def test_without_bound_context_tools_do_nothing():
    for spec in T.API_SCAN_TOOLS:
        assert spec["argv"]("https://x", "https://x") == ["sh", "-c", "true"]


def test_login_value_only_referenced_as_env_var():
    ctx = {"base_url": "https://api.bank.test/v2", "kind": "openapi", "rps": 5, "has_token": True,
           "auth_header": "X-API-Key", "auth_scheme": "raw"}
    with T.bind(ctx):
        by_name = {s["name"]: s["argv"]("t", "u") for s in T.API_SCAN_TOOLS}
    argvs = list(by_name.values())
    joined = " ".join(" ".join(a) for a in argvs)
    assert "$AVA_API_TOKEN" in joined and "ZAP_AUTH_HEADER_VALUE" in joined and "X-API-Key" in joined
    assert "GH_TOKEN" not in joined and "GITHUB_TOKEN" not in joined and "SNYK_TOKEN" not in joined
    nuc, st = by_name["nuclei"][-1], by_name["schemathesis"][-1]
    assert " -H " not in nuc and " -H " not in st                      # the token is in no tool's argv
    assert "-secret-file /tmp/ava-nuclei-secrets.yaml" in nuc and "python3 -c" in nuc and " -duc -dr " in nuc
    assert "cd /work && SCHEMATHESIS_HOOKS=ava_st_hooks schemathesis run" in st and "os.environ" in T.SCHEMATHESIS_HOOKS


def test_redact_removes_secrets_and_auth_headers():
    s = (f"GET /a HTTP/1.1\nAuthorization: Bearer {CANARY}\nX-API-Key: k-123456789\nCookie: s=1\n"
         f'{{"authorization": "Bearer abcdefghijk"}} token {CANARY}')
    out = T.redact(s, [CANARY])
    assert CANARY not in out and "k-123456789" not in out and "abcdefghijk" not in out and "s=1" not in out


# ── finding mapping ─────────────────────────────────────────────────────────────────────────────

ZAP_REPORT = {"site": [{"@name": "https://api.bank.test", "alerts": [
    {"pluginid": "40018", "alert": "SQL Injection", "riskcode": "3", "cweid": "89", "count": "2",
     "desc": "<p>SQL injection may be possible.</p>", "solution": "<p>Use prepared statements.</p>",
     "instances": [{"uri": "https://api.bank.test/v2/accounts?id=1", "method": "GET", "param": "id",
                    "evidence": f"Authorization: Bearer {CANARY}"}]},
    {"pluginid": "10021", "alert": "X-Content-Type-Options Header Missing", "riskcode": "1", "cweid": "693",
     "instances": [{"uri": "https://api.bank.test/v2/accounts", "method": "GET"}]},
    {"pluginid": "40046", "alert": "Server Side Request Forgery", "riskcode": "3", "cweid": "918",
     "instances": [{"uri": "https://api.bank.test/v2/fetch?url=x", "method": "GET"}]},
]}]}


def test_zap_rows_mapped():
    with T.bind({"secrets": [CANARY]}):
        rows = T.parse_tool("zap", json.dumps(ZAP_REPORT), "https://api.bank.test/v2", 7, "https://api.bank.test/v2")
    assert len(rows) == 3
    sqli = rows[0]
    f = sqli["fields"]
    assert sqli["kind"] == "web" and sqli["source_slug"] == "api-zap" and sqli["vid"].startswith("AIPT-API-7-api-zap-")
    assert f["plugin_family"] == "API Security" and f["source"] == "ai-pentest:api-zap"
    assert f["severity"] == "high" and f["cwe_id"] == "CWE-89" and f["affected_url"].endswith("?id=1")
    assert f["description"].startswith("OWASP API Security Top 10: API8:2023 Security Misconfiguration")
    assert (f["exploit_class"], f["exploit_status"]) == ("web-injection", "exploitable-unarmed")
    assert CANARY not in json.dumps(rows)
    assert rows[2]["fields"]["description"].startswith("OWASP API Security Top 10: API7:2023 Server Side Request Forgery")
    assert rows[1]["fields"]["exploit_status"] == "not-exploitable"


def test_nuclei_rows_mapped():
    line = json.dumps({"template-id": "sqli-error-based", "matched-at": "https://api.bank.test/v2/accounts?id=1'",
                       "fuzzing_parameter": "id", "info": {"name": "Error based SQLi", "severity": "critical",
                                                          "classification": {"cwe-id": ["cwe-89"]}}})
    rows = T.parse_tool("nuclei", line + "\nnot json\n" + line, "t", 3, "u")
    assert len(rows) == 1
    assert rows[0]["fields"]["cwe_id"] == "CWE-89" and rows[0]["fields"]["severity"] == "critical"
    assert rows[0]["affected_component"] == "id" and rows[0]["fields"]["source"] == "ai-pentest:api-nuclei"


ST_XML = """<?xml version="1.0"?><testsuites><testsuite name="schemathesis">
<testcase name="GET /accounts"><failure message="1. Server error&#10;2. Response violates schema">500</failure></testcase>
<testcase name="GET /accounts/{id}"><failure message="Authentication declared but not enforced">200</failure></testcase>
<testcase name="GET /health"/></testsuite></testsuites>"""


def test_schemathesis_rows_mapped():
    rows = T.parse_tool("schemathesis", ST_XML, "t", 3, "https://api.bank.test/v2")
    by = {r["title"]: r["fields"] for r in rows}
    assert by["API: API accepts requests without authentication"]["description"].startswith(
        "OWASP API Security Top 10: API2:2023 Broken Authentication")
    assert by["API: API returns server errors (HTTP 5xx) on generated input"]["cwe_id"] == "CWE-755"
    assert "API: API response does not match its spec (extra or wrong fields)" in by
    assert T.parse_tool("schemathesis", "<<garbage", "t", 3, "u") == []


def test_api_findings_never_armed_for_exploitation():
    f = {"source": "ai-pentest:api-zap+api-nuclei", "exploit_class": "web-injection", "exploit_status": "exploitable",
         "severity": "high", "title": "API: SQL Injection", "affected_url": "https://api.bank.test/v2/a?id=1",
         "cve_id": "CVE-2021-44228"}
    cls, status, ex, tool, avail = svc._decide_exploitability(f, svc._exploit_tool_for(f))
    assert (cls, status, tool, avail) == ("web-injection", "exploitable-unarmed", None, False)
    info = svc._decide_exploitability({**f, "exploit_class": None, "exploit_status": None}, None)
    assert info[:2] == ("info-only", "not-exploitable")


def test_engine_registration_routes_api_to_its_module(monkeypatch):
    assert svc._SCAN_ARSENAL_KEY[("web", "api")] == "api"
    monkeypatch.setattr(svc, "_image_built", lambda image: True)
    assert svc._lane_image("web", "scan", "api") == "ava-web-scan"
    seen = []
    monkeypatch.setattr(svc, "_lane_container_run", lambda lane, argv, **kw: seen.append(argv) or {"stdout": ""})
    # the generic dispatcher reaches api_scan_tools, but without the API runner's context nothing is sent
    assert svc._lane_scan_arsenal_rows("web", "api", "https://api.bank.test", 1, "https://api.bank.test") == []
    assert seen and all(a == ["sh", "-c", "true"] for a in seen)


# ── catalogue (SQLite) ──────────────────────────────────────────────────────────────────────────

@pytest.fixture()
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng, tables=[ITAsset.__table__, ApiSpec.__table__, AssetRelationship.__table__,
                                          Vulnerability.__table__, VulnerabilityAssetLink.__table__,
                                          PentestScanJob.__table__, CredentialProfile.__table__, AuditLog.__table__,
                                          ApiTestUser.__table__])
    return eng


@pytest.fixture()
def db(engine):
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()


def _host(db, name="api.bank.test", asset_type="web"):
    h = ITAsset(tenant_id=TID, name=name, asset_type=asset_type, host_name=name)
    db.add(h)
    db.commit()
    return h


def test_create_api_asset_with_spec_and_runs_on(db):
    host = _host(db)
    a = S.create_api(db, TID, text=json.dumps(OPENAPI), filename="payments.json", internet_facing=True,
                     rate_limit_rps=4)
    assert (a.asset_type, a.platform_kind, a.name) == ("api", "api", "Payments API")
    p = a.platform_properties
    assert p["base_url"] == "https://api.bank.test/v2" and p["spec_format"] == "openapi3" and p["version"] == "2.1"
    assert p["internet_facing"] is True and a.internet_facing is True and p["test_environment"] is False
    assert (p["operation_count"], p["read_operations"], p["write_operations"], p["rate_limit_rps"]) == (5, 2, 3, 4)
    assert p["auth_type"] == "api-key,bearer" and a.host_name == "api.bank.test"
    spec = db.query(ApiSpec).filter_by(asset_id=a.id).one()
    assert json.loads(spec.document)["info"]["title"] == "Payments API"
    rel = db.query(AssetRelationship).one()
    assert (rel.source_asset_id, rel.target_asset_id, rel.relationship_type) == (a.id, host.id, "runs_on")
    with pytest.raises(S.CatalogueError):       # same base URL twice
        S.create_api(db, TID, text=json.dumps(OPENAPI))
    row = S.list_apis(db, TID)[0]
    assert row["runs_on"] == {"id": host.id, "name": "api.bank.test"} and row["open_finding_ids"] == []


def test_one_base_url_rule_and_one_found_by_list():
    from grc.modules.integrations.cloud import api_gateway_base as gw
    assert gw.normalise_base_url is S.normalise_base_url          # one shared rule, not two copies
    assert S.normalise_base_url("https://h:notaport/x") == ""      # a bad port is "not a URL", never a crash
    assert S.found_by({"source": "upload"}) == ["Spec upload"]
    assert S.found_by({"source": "code", "found_by": ["Kong"]}) == ["Code", "Kong"]   # a merge kept both
    assert S.found_by({"source": "har", "found_by": ["HAR file"]}) == ["HAR file"]    # a source's own label only
    assert S.found_by({}) == ["Catalogue"]
    from grc.modules.api_security.api_merge import found_by_labels
    assert found_by_labels({"kong": {"label": "Kong"}, "har": {}, "x": {"label": "Kong"}}) == ["Kong", "har"]


def test_ensure_edge_adds_one_relationship_and_skips_a_missing_target(db):
    api = ITAsset(tenant_id=TID, name="payments", asset_type="api")
    host = ITAsset(tenant_id=TID, name="api.bank.test", asset_type="server")
    db.add_all([api, host])
    db.flush()
    for _ in range(2):
        S.ensure_edge(db, TID, api, host, "runs_on", "API catalogue", None)
        db.flush()
    S.ensure_edge(db, TID, api, None, "runs_on", "API catalogue", None)
    rels = db.query(AssetRelationship).filter_by(source_asset_id=api.id).all()
    assert [(r.target_asset_id, r.relationship_type, r.notes) for r in rels] == [(host.id, "runs_on", "API catalogue")]


def test_spec_upload_joins_the_gateway_read_api_with_the_same_base_url(db):
    assert S.normalise_base_url("HTTPS://API.Bank.test:443/v2/") == "https://api.bank.test/v2"
    assert S.normalise_base_url("http://api.bank.test:8080/v2") == "http://api.bank.test:8080/v2"
    gw = ITAsset(tenant_id=TID, name="payments (Kong)", asset_type="api", platform_kind="api",
                 cloud_resource_id="kong:svc-1", host_name="api.bank.test",
                 platform_properties={"gateway": "Kong", "base_url": "https://API.bank.test:443/v2/",
                                      "version": "v2", "auth_type": "key-auth", "internet_facing": True,
                                      "routes": [{"path": "/accounts"}]})
    db.add(gw)
    db.commit()
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    assert a.id == gw.id and db.query(ITAsset).filter_by(asset_type="api").count() == 1
    p = a.platform_properties
    assert (p["gateway"], p["version"], p["auth_type"], p["internet_facing"]) == ("Kong", "v2", "key-auth", True)
    assert p["spec_format"] == "openapi3" and p["operation_count"] == 5 and p["routes"] == [{"path": "/accounts"}]
    assert db.query(ApiSpec).filter_by(asset_id=gw.id).count() == 1
    with pytest.raises(S.CatalogueError):
        S.create_api(db, TID, text=json.dumps(OPENAPI))


@pytest.mark.parametrize("bad", ["http://127.1", "http://2130706433", "http://0x7f.1", "http://[::ffff:127.0.0.1]",
                                 "http://[::1]/", "https://loop.bank.test/v1", "http://100.100.100.200/",
                                 f"http://{OWN_IP}:8000", "http://127.0.0.1:8080", "http://localhost/api", "ftp://x", "https://169.254.169.254/"])
def test_create_api_refuses_unsafe_base_url(db, bad):
    with pytest.raises(S.CatalogueError):
        S.create_api(db, TID, text=json.dumps(OPENAPI), base_url=bad)


def test_update_login_is_encrypted_and_never_listed(db):
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    S.update_api(db, TID, a.id, auth_header="X-API-Key", auth_scheme="raw", auth_value=CANARY, test_environment=True)
    spec = db.query(ApiSpec).filter_by(asset_id=a.id).one()
    assert spec.auth_secret_encrypted and CANARY not in spec.auth_secret_encrypted
    detail = S.api_detail(db, TID, a.id)
    assert detail["has_login"] is True and detail["test_environment"] is True and CANARY not in json.dumps(detail)
    S.update_api(db, TID, a.id, auth_value="")
    assert S.api_detail(db, TID, a.id)["has_login"] is False


def test_probe_catalogues_published_spec_on_web_asset(db):
    web = _host(db, "portal.bank.test")
    _host(db, "db01.bank.test", asset_type="infrastructure")       # not a web asset: never probed
    _host(db, "169.254.169.254")                                       # cloud metadata address: never probed
    calls, pins = [], set()
    doc = {**OPENAPI, "servers": [{"url": "https://portal.bank.test/api"}, {"url": "https://other.example.com"}]}

    def fake_fetch(url, pin=None):
        calls.append(url)
        pins.add(pin)
        return json.dumps(doc) if url == "https://portal.bank.test/v3/api-docs" else None

    out = S.probe_web_assets(db, TID, fetch=fake_fetch)
    assert out["checked"] == 1 and len(out["found"]) == 1
    assert all("portal.bank.test" in u for u in calls)                   # only the asset's own host
    assert pins == {("portal.bank.test", "203.0.113.10")}                 # every GET to the address checked
    a = db.get(ITAsset, out["found"][0]["api_asset_id"])
    assert a.platform_properties["base_url"] == "https://portal.bank.test/api"
    assert a.platform_properties["source_url"] == "https://portal.bank.test/v3/api-docs"
    assert db.query(AssetRelationship).filter_by(source_asset_id=a.id, target_asset_id=web.id).count() == 1
    again = S.probe_web_assets(db, TID, fetch=fake_fetch)                 # second probe: no duplicate
    assert "skipped" in again["found"][0]


# ── the API lane end to end (fake container run) ────────────────────────────────────────────────

def test_api_scan_run_stores_findings_without_the_login(engine, db, monkeypatch, tmp_path):
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    S.update_api(db, TID, a.id, auth_value=CANARY)
    job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="https://api.bank.test/v2", lane="api",
                         find_mcp="api-lane", status="queued")
    db.add(job)
    db.commit()
    seen = {"argv": [], "files": {}}
    nuclei_line = json.dumps({"template-id": "cors-misconfig", "matched-at": f"https://api.bank.test/v2/accounts?k={CANARY}",
                              "info": {"name": "CORS misconfiguration", "severity": "medium",
                                       "classification": {"cwe-id": ["cwe-942"]}},
                              "request": f"GET / HTTP/1.1\nAuthorization: Bearer {CANARY}"})

    def fake_run(lane, argv, *, timeout, phase, subtype, workdir, cred=None, add_hosts=()):
        assert (lane, phase, subtype) == ("web", "scan", "api")
        assert cred == {"type": "api-token", "token": CANARY, "user_tokens": []}
        seen["argv"].append(argv)
        import os
        for n in os.listdir(workdir):
            seen["files"][n] = open(os.path.join(workdir, n), encoding="utf-8").read()
        script = argv[-1]
        if "zaproxy" in script:
            return {"stdout": json.dumps(ZAP_REPORT)}
        if "nuclei" in script:
            return {"stdout": nuclei_line}
        return {"stdout": ST_XML}

    runner.run_api_scan(engine, job.id, container_run=fake_run)
    db.expire_all()
    job = db.get(PentestScanJob, job.id)
    assert job.status == "done" and job.findings_count >= 5, job.error
    vulns = db.query(Vulnerability).all()
    assert {v.plugin_family for v in vulns} == {"API Security"}
    assert all(v.source.startswith("ai-pentest:api-") for v in vulns)
    assert all(v.exploit_status in ("not-exploitable", "exploitable-unarmed") for v in vulns)
    stored = json.dumps([{c.name: str(getattr(v, c.name)) for c in Vulnerability.__table__.columns} for v in vulns])
    assert CANARY not in stored                                           # the canary is nowhere we store
    assert CANARY not in json.dumps(seen["argv"]) and CANARY not in json.dumps(seen["files"])
    spec = json.loads(seen["files"]["spec.json"])                         # production API: read-only spec
    assert {m for item in spec["paths"].values() for m in item if m != "parameters"} == {"get"}
    assert db.query(VulnerabilityAssetLink).filter_by(asset_id=a.id).count() == len(vulns)


def test_start_scan_refuses_non_api_asset(db):
    h = _host(db)
    with pytest.raises(S.CatalogueError):
        runner.start_api_scan(db, TID, h.id)


@pytest.mark.parametrize("source", ["ai-pentest:zap+api-zap", "api-zap+zap", "ai-pentest:api-nuclei"])
def test_merged_and_display_api_sources_stay_unarmed(source):
    assert svc._is_api_source(source)
    f = {"source": source, "exploit_class": "web-injection", "exploit_status": "exploitable", "severity": "high",
         "title": "SQL Injection", "affected_url": "https://api.bank.test/v2/a?id=1"}
    _, status, _, tool, avail = svc._decide_exploitability(f, None)
    assert (status, tool, avail) == ("exploitable-unarmed", None, False)
    assert not svc._is_api_source("ai-pentest:zap+nuclei") and not svc._is_api_source(None)


def test_api_slug_survives_the_50_char_source_cut():
    keeper = {"_slugs": ["zap-active-scan-long", "nuclei-dast-templates", "nikto-legacy"], "fields": {"source": "x"}}
    svc._merge_into(keeper, {"source_slug": "api-schemathesis", "fields": {}})
    src = keeper["fields"]["source"]
    assert len(src) <= 50 and src.startswith("ai-pentest:api-schemathesis+") and svc._is_api_source(src)


def test_info_web_injection_on_an_api_is_not_exploitable():
    f = {"source": "ai-pentest:api-zap", "exploit_class": "web-injection", "exploit_status": "exploitable-unarmed",
         "severity": "info", "title": "API: SQL Injection hint"}
    assert svc._decide_exploitability(f, None)[:3] == ("info-only", "not-exploitable", False)


def test_cred_env_api_token_has_its_own_name():
    env, flags, secrets, _ = svc._cred_env({"type": "api-token", "token": CANARY})
    assert env == {"AVA_API_TOKEN": CANARY} and secrets == [CANARY] and CANARY not in json.dumps(flags)


@pytest.mark.parametrize("test_env,present,absent", [
    (False, " -c ignored_auth", ("--checks all", "unsupported_method", "use_after_free", "ensure_resource_availability")),
    (True, " --checks all", (" -M GET",)),
])
def test_schemathesis_checks_named_on_production(test_env, present, absent):
    with T.bind({"base_url": "https://api.bank.test", "kind": "openapi", "rps": 5, "test_environment": test_env}):
        st = T._schemathesis_argv("t", "u")[-1]
    assert present in st and not any(a in st for a in absent)


def test_redaction_happens_before_the_evidence_cut():
    zap = {"site": [{"alerts": [{"pluginid": "1", "alert": "Leak", "riskcode": "1", "instances": [
        {"uri": "https://api.bank.test/a", "method": "GET", "evidence": "x" * 190 + CANARY}]}]}]}
    st = ('<testsuites><testcase name="GET /a"><failure message="Server error">' + "y" * 590 + CANARY
          + "</failure></testcase></testsuites>")
    with T.bind({"secrets": [CANARY]}):
        rows = T.parse_tool("zap", json.dumps(zap), "t", 1, "u") + T.parse_tool("schemathesis", st, "t", 1, "u")
    assert len(rows) == 2 and CANARY[:6] not in json.dumps(rows)       # not even the half before the cut


def test_yaml_alias_bomb_refused():
    bomb = "openapi: 3.0.0\ninfo: {title: x, version: '1'}\na: &a [x, x, x]\nb: &b [*a, *a, *a]\npaths: {}\n"
    with pytest.raises(SpecError, match="aliases"):
        parse_spec(bomb, "bomb.yaml")


def test_scan_stops_when_the_name_now_resolves_to_loopback(engine, db, monkeypatch):
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="x", lane="api", find_mcp="api-lane", status="queued")
    db.add(job)
    db.commit()
    monkeypatch.setitem(DNS, "api.bank.test", "127.0.0.1")              # DNS changed after the API was added
    calls = []
    runner.run_api_scan(engine, job.id, container_run=lambda *a, **k: calls.append(a) or {"stdout": ""})
    db.expire_all()
    job = db.get(PentestScanJob, job.id)
    assert job.status == "failed" and "127.0.0.1" in job.error and calls == []


def test_probe_capped_per_call_and_by_deadline(db):
    for i in range(S.PROBE_MAX_ASSETS + 5):
        _host(db, f"web{i}.bank.test")
    out = S.probe_web_assets(db, TID, fetch=lambda url, pin=None: None)
    assert out["checked"] == S.PROBE_MAX_ASSETS and len(out["not_checked"]) == 5
    nxt = S.probe_web_assets(db, TID, asset_ids=out["not_checked"], fetch=lambda url, pin=None: None)
    assert nxt["checked"] == 5 and nxt["not_checked"] == []
    assert S.probe_web_assets(db, TID, fetch=lambda url, pin=None: None, deadline_s=0)["checked"] == 0


class _User:
    id, email = 42, "analyst@bank.test"


def _request():
    from starlette.requests import Request
    return Request({"type": "http", "method": "PATCH", "path": "/", "headers": [], "client": ("10.0.0.5", 1)})


@pytest.fixture()
def no_scan_permission(monkeypatch):
    from fastapi import HTTPException

    def deny(**kw):
        raise HTTPException(403, "pentest:scan:execute required")
    monkeypatch.setattr(R, "_require_scan", deny)
    monkeypatch.setattr(R, "_tid", lambda db, user: TID)


def test_test_environment_needs_the_scan_permission(db, no_scan_permission):
    from fastapi import HTTPException
    from starlette.datastructures import UploadFile
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    with pytest.raises(HTTPException) as e:
        R.update_api(a.id, R.ApiSettingsIn(test_environment=True), _request(), db=db, user=_User())
    assert e.value.status_code == 403 and db.get(ITAsset, a.id).platform_properties["test_environment"] is False
    up = UploadFile(io.BytesIO(json.dumps({**OPENAPI, "servers": [{"url": "https://b.bank.test"}]}).encode()),
                    filename="b.json")
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.upload_api(_request(), file=up, base_url=None, name=None, internet_facing=False,
                                 test_environment=True, rate_limit_rps=None, host_asset_id=None, db=db, user=_User()))
    assert e.value.status_code == 403 and db.query(ITAsset).filter_by(asset_type="api").count() == 1


def test_settings_and_login_changes_audited_without_the_value(db, no_scan_permission):
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    R.update_api(a.id, R.ApiSettingsIn(rate_limit_rps=9, auth_value=CANARY), _request(), db=db, user=_User())
    rows = db.query(AuditLog).filter_by(action="api_security.settings_changed").all()
    assert len(rows) == 1 and rows[0].user_id == 42 and rows[0].resource_id == a.id
    assert CANARY not in json.dumps(rows[0].changes, default=str)
    assert rows[0].changes["snapshot"]["after"] == {"rate_limit_rps": 9, "auth_value": "set"}


def test_register_scan_of_an_api_uses_the_asset_tenant(db):
    from grc.modules.vuln_management.routers.scan import _api_asset_tenant
    other = ITAsset(tenant_id=2, name="api2", asset_type="api")
    db.add(other)
    db.commit()
    assert _api_asset_tenant(db, other.id, [1, 2]) == 2 and _api_asset_tenant(db, other.id, [1]) is None


@pytest.mark.parametrize("token", ['ab"cd\\ef', "line1\nline2", "plain.jwt-ish_TOKEN=="])
def test_nuclei_secret_file_keeps_any_token_exact(token, tmp_path, monkeypatch):
    import shutil
    import subprocess

    import yaml
    ctx = {"base_url": "https://api.bank.test/v2", "has_token": True, "auth_header": "X-API-Key", "auth_scheme": "bearer"}
    code = T._nuclei_secret_code(ctx)
    assert token not in code and "os.environ['AVA_API_TOKEN']" in code
    out = tmp_path / "secrets.yaml"
    monkeypatch.setenv("AVA_API_TOKEN", token)
    exec(code.replace(T._NUCLEI_SECRETS, out.as_posix()), {})           # what python3 -c runs in the container
    doc = yaml.safe_load(out.read_text())
    assert doc == {"static": [{"type": "header", "domains": ["api.bank.test"],
                               "headers": [{"key": "X-API-Key", "value": "Bearer " + token}]}]}
    if shutil.which("sh"):                                               # the shell hands python the code unchanged
        quoted = T._nuclei_secret_file(ctx).split("python3 -c ", 1)[1].rsplit(";", 1)[0]
        assert subprocess.run(["sh", "-c", "printf %s " + quoted], capture_output=True, text=True).stdout == code


# recorded from the real nuclei v3.11.1 run against OWASP VAmPI (lab, 2026-12-21): DAST templates carry no CWE
NUCLEI_VAMPI = (
    '{"template-id": "sqli-error-based", "matched-at": "http://apilab-vampi:5000/books/v1", "fuzzing_parameter": '
    '"User-Agent", "fuzzing_method": "GET", "type": "http", "host": "apilab-vampi", "info": {"name": "Error based '
    'SQL Injection", "severity": "critical", "tags": ["sqli", "error", "dast", "vuln"]}}')


def test_nuclei_dast_finding_without_cwe_gets_it_from_tags():
    row = T.parse_tool("nuclei", NUCLEI_VAMPI, "t", 1, "u")[0]["fields"]
    assert row["cwe_id"] == "CWE-89" and row["severity"] == "critical"
    assert (row["exploit_class"], row["exploit_status"]) == ("web-injection", "exploitable-unarmed")


def test_the_probe_reads_a_found_spec_once(db, monkeypatch):
    _host(db, "once.bank.test")
    real, reads = S.parse_spec, []
    monkeypatch.setattr(S, "parse_spec", lambda text, name="": reads.append(name) or real(text, name))
    doc = {**OPENAPI, "servers": [{"url": "https://once.bank.test/api"}]}
    out = S.probe_web_assets(db, TID, fetch=lambda url, pin=None: json.dumps(doc) if url.endswith("/openapi.json") else None)
    assert out["found"][0]["api_asset_id"] and reads == ["/openapi.json"]


def test_an_api_asset_is_never_made_by_hand_only_by_the_catalogue(db, monkeypatch):
    from fastapi import HTTPException
    import importlib
    AR = importlib.import_module("grc.routers.assets_router")
    from grc.schemas import ITAssetUpdate
    S.refuse_hand_made_api("web")
    S.refuse_hand_made_api("api", "api")                      # an API stays an API
    with pytest.raises(S.CatalogueError):
        S.refuse_hand_made_api(" API ")
    web = _host(db, "plain.bank.test")
    monkeypatch.setattr(AR, "get_user_tenants", lambda user, db: [TID])
    with pytest.raises(HTTPException) as e:
        AR.update_asset(web.id, ITAssetUpdate(asset_type="api"), db, object())
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        AR.bulk_update_assets(AR._BulkUpdatePayload(asset_ids=[web.id], patch={"type": "api"}), db, object())
    db.expire_all()
    assert db.get(ITAsset, web.id).asset_type == "web"
