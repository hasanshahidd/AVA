"""API Security phase 2 tools: Spectral, CATS, ffuf, own checks, Hadrian, GraphQL tools, offline JWT review,
test users, the runner's budget. No docker, no internet: the own-checks script runs against a local
in-process HTTP server on 127.0.0.1."""
import base64
import importlib.util
import ipaddress
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AssetRelationship, AuditLog, Base, CredentialProfile, ITAsset, PentestScanJob, Vulnerability,
                        VulnerabilityAssetLink)
from grc.modules.api_security import router as R, runner, service as S, test_users as TU
from grc.modules.api_security.models import ApiCatalogueSettings, ApiSpec, ApiTestUser
from grc.modules.pentest import api_scan_tools as T
from grc.modules.pentest import api_scan_tools_extra as X
from grc.modules.pentest import service as svc

TID = 1
CANARY = "CANARY-tok-5f1e9c2b7a04d3e6"
CANARY_B = "CANARY-userB-8d2e61"
CONTAINER = os.path.join(os.path.dirname(runner.__file__), "container")
OPENAPI = {
    "openapi": "3.0.3", "info": {"title": "Payments API", "version": "2.1"},
    "servers": [{"url": "https://api.bank.test/v2"}],
    "paths": {
        "/accounts": {"get": {"responses": {"200": {"description": "ok"}}},
                      "post": {"responses": {"201": {"description": "made"}}}},
        "/accounts/{id}": {"get": {"responses": {"200": {"description": "ok"}}},
                           "delete": {"responses": {"204": {"description": "gone"}}}},
        "/admin/stats": {"get": {"responses": {"200": {"description": "ok"}}}},
    },
}


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(CONTAINER, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _jwt(header, payload, sig="c2ln"):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{enc(header)}.{enc(payload)}.{sig}"


def _ctx(**kw):
    return {"base_url": "https://api.bank.test/v2", "kind": "openapi", "rps": 5, "has_token": True,
            "auth_header": "Authorization", "auth_scheme": "bearer", "test_environment": False, "secrets": [CANARY],
            "users": [], **kw}


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", ("203.0.113.10", 0))])
    monkeypatch.setattr(S, "_own_addresses", lambda: {ipaddress.ip_address("198.51.100.7")})
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200 if headers else 401, ""))   # no real login check


@pytest.fixture()
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng, tables=[ITAsset.__table__, ApiSpec.__table__, AssetRelationship.__table__,
                                          Vulnerability.__table__, VulnerabilityAssetLink.__table__,
                                          PentestScanJob.__table__, CredentialProfile.__table__, AuditLog.__table__,
                                          ApiTestUser.__table__, ApiCatalogueSettings.__table__])
    return eng


@pytest.fixture()
def db(engine):
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()


# ── registry / token handling ───────────────────────────────────────────────────────────────────

def test_every_tool_is_registered_in_run_order():
    names = [t["name"] for t in T.API_SCAN_TOOLS]
    assert names == ["spectral", "checks", "graphw00f", "graphql-cop", "zap", "nuclei", "schemathesis", "cats",
                     "ffuf", "hadrian", "clairvoyance"]


@pytest.mark.parametrize("test_env", [False, True])
def test_no_token_value_in_any_argv(test_env):
    users = [{"role": "customer", "level": 1, "env": "AVA_API_TOKEN_U1"},
             {"role": "admin", "level": 9, "env": "AVA_API_TOKEN_U2"}]
    for kind in ("openapi", "graphql"):
        with T.bind(_ctx(kind=kind, test_environment=test_env, users=users)):
            joined = json.dumps([t["argv"]("t", "u") for t in T.API_SCAN_TOOLS])
        assert CANARY not in joined and " -H " not in joined and "--header " not in joined


def test_cred_env_gives_each_test_user_its_own_env_var():
    env, flags, secrets, _ = svc._cred_env({"type": "api-token", "token": CANARY, "user_tokens": ["a1", "b2"]})
    assert env["AVA_API_TOKEN"] == CANARY and env["AVA_API_TOKEN_U1"] == "a1" and env["AVA_API_TOKEN_U2"] == "b2"
    assert set(secrets) >= {CANARY, "a1", "b2"}
    assert "AVA_API_TOKEN_U2" in flags and not any("=" in f for f in flags)


# ── Spectral (static) ───────────────────────────────────────────────────────────────────────────

SPECTRAL_OUT = json.dumps([
    {"code": "owasp:api2:2023-no-http-basic", "message": "Security scheme uses HTTP Basic.", "severity": 0,
     "path": ["components", "securitySchemes", "basic"]},
    {"code": "owasp:api4:2023-string-limit", "message": "Schema of type string should specify maxLength.",
     "severity": 1, "path": ["paths", "/a", "get"]},
    {"code": "owasp:api4:2023-string-limit", "message": "Schema of type string should specify maxLength.",
     "severity": 1, "path": ["paths", "/b", "get"]},
    {"code": "owasp:api8:2023-define-cors-origin", "message": "Header should define CORS.", "severity": 1,
     "path": ["paths"]},
])


def test_spectral_reads_the_spec_file_only():
    with T.bind(_ctx()):
        argv = X._spectral_argv("t", "u")[-1]
    assert X.ORIG_SPEC_FILE in argv and X.SPECTRAL_RULESET in argv and "http" not in argv
    with T.bind(_ctx(kind="graphql")):
        assert X._spectral_argv("t", "u") == X.NOOP


def test_spectral_rows_one_per_rule_with_owasp_and_cwe():
    rows = {r["fields"]["title"]: r["fields"] for r in T.parse_tool("spectral", SPECTRAL_OUT, "h", 1, "u")}
    assert len(rows) == 3
    basic = next(f for t, f in rows.items() if "Basic" in t)
    assert basic["cwe_id"] == "CWE-287" and "API2:2023" in basic["description"] and basic["severity"] == "medium"
    limit = next(f for t, f in rows.items() if "maxLength" in t)
    assert limit["cwe_id"] == "CWE-770" and "API4:2023" in limit["description"] and "2 place(s)" in limit["evidence"]
    cors = next(f for t, f in rows.items() if "CORS" in t)
    assert cors["cwe_id"] == "CWE-942" and "API8:2023" in cors["description"]
    assert all(f["exploit_status"] == "not-exploitable" for f in rows.values())


# ── CATS ────────────────────────────────────────────────────────────────────────────────────────

def test_cats_is_read_only_on_a_production_api():
    with T.bind(_ctx()):
        prod = X._cats_argv("t", "u")[-1]
    with T.bind(_ctx(test_environment=True)):
        test = X._cats_argv("t", "u")[-1]
    assert " -X GET,HEAD " in prod and "--skipFuzzers=HttpMethod," in prod
    for f in ("Delete", "Create", "Put", "Patch", "Update", "Idempotency"):
        assert f in prod
    assert "-X GET" not in test and "--skipFuzzers" not in test
    assert "--headers=/tmp/cats-headers.yml" in prod and "ava_secret_files.py cats" in prod
    assert "--maxRequestsPerMinute=300" in prod and "--stopAfterTimeInSec=300" in prod


def test_cats_summary_keeps_no_request_headers(tmp_path):
    rep = tmp_path / "rep"
    rep.mkdir()
    (rep / "Test1.json").write_text(json.dumps({
        "fuzzer": "SQLInjectionFuzzer", "result": "error", "resultReason": "Unexpected 500", "contractPath": "/a",
        "scenario": "send sqli", "request": {"httpMethod": "GET", "url": "https://api.bank.test/v2/a",
                                             "headers": [{"key": "Authorization", "value": "Bearer " + CANARY}]},
        "response": {"responseCode": 500, "body": "secret " + CANARY}}))
    (rep / "Test2.json").write_text(json.dumps({"fuzzer": "X", "result": "success"}))
    (rep / "cats-summary-report.json").write_text("{}")
    out = list(_load("ava_cats_summary").summarise(str(rep)))
    assert len(out) == 1 and out[0]["responseCode"] == 500 and out[0]["httpMethod"] == "GET"
    assert CANARY not in json.dumps(out)
    with T.bind(_ctx()):
        row = T.parse_tool("cats", "\n".join(json.dumps(o) for o in out), "h", 1, "u")[0]["fields"]
    assert row["cwe_id"] == "CWE-89" and row["severity"] == "medium" and "API8:2023" in row["description"]


def test_login_files_written_in_the_container_from_the_env(tmp_path, monkeypatch):
    sf = _load("ava_secret_files")
    monkeypatch.setenv("AVA_API_TOKEN", CANARY)
    monkeypatch.setattr(sf, "CATS_HEADERS", str(tmp_path / "h.yml"))
    monkeypatch.setattr(sf, "FFUF_REQUEST", str(tmp_path / "r.txt"))
    assert sf.main(["cats", "https://api.bank.test/v2", "X-Key", ""]) == 0
    assert json.loads((tmp_path / "h.yml").read_text()) == {"all": {"X-Key": CANARY}}
    assert sf.main(["ffuf", "https://api.bank.test/v2", "Authorization", "Bearer "]) == 0
    req = (tmp_path / "r.txt").read_bytes().decode()
    assert req.startswith("GET /v2/FUZZ HTTP/1.1\r\nHost: api.bank.test\r\n") and f"Bearer {CANARY}" in req
    monkeypatch.setenv("AVA_API_TOKEN", "a\r\nX-Evil: 1")              # a line break would inject a header
    sf.main(["ffuf", "https://api.bank.test/v2", "Authorization", "Bearer "])
    assert "X-Evil" not in (tmp_path / "r.txt").read_text()


# ── ffuf ────────────────────────────────────────────────────────────────────────────────────────

def test_ffuf_is_get_only_and_rate_limited():
    with T.bind(_ctx(rps=999)):
        argv = X._ffuf_argv("t", "u")[-1]
    assert "-request /tmp/ffuf-req.txt" in argv and "-rate 50 -t 1" in argv and "-request-proto https" in argv
    assert " -X " not in argv and " -r " not in argv and X.API_WORDLIST in argv     # GET, no redirects


def test_ffuf_reports_only_paths_the_spec_does_not_list():
    out = json.dumps({"results": [{"url": "https://api.bank.test/v2/accounts/7", "status": 200},
                                  {"url": "https://api.bank.test/v2/actuator/env", "status": 200},
                                  {"url": "https://api.bank.test/v2/old", "status": 401}]})
    with T.bind(_ctx(known_paths=["/accounts", "/accounts/{id}"])):
        rows = T.parse_tool("ffuf", out, "h", 1, "u")
    titles = [r["fields"]["title"] for r in rows]
    assert any("/actuator/env" in t for t in titles) and not any("/accounts" in t for t in titles)
    summary = next(r["fields"] for r in rows if "does not list" in r["fields"]["title"])
    assert "/old" in summary["evidence"] and "/accounts" not in summary["evidence"]
    assert summary["cwe_id"] == "CWE-1059" and "API9:2023" in summary["description"]


# ── own checks (real HTTP against 127.0.0.1) ───────────────────────────────────────────────────

class _Api(BaseHTTPRequestHandler):
    """Deliberately weak API: any non-empty login works (so unsigned JWTs pass), objects are shared between
    users, /admin is open, no rate limit, v1 still answers."""
    methods = []
    limit_after = None

    def log_message(self, *a):
        pass

    def do_GET(self):
        _Api.methods.append(self.command)
        if _Api.limit_after is not None and len(_Api.methods) > _Api.limit_after:
            return self._send(429, {})
        path, auth = self.path, self.headers.get("Authorization", "")
        if path.startswith("/v987/"):
            return self._send(404, {})
        if path == "/v2/admin/stats":
            return self._send(200, {"users": 3})
        if not auth.replace("Bearer ", ""):
            return self._send(401, {})
        if path in ("/v2/accounts", "/v1/accounts"):
            return self._send(200, [{"id": 7, "owner": "b"}])
        if path.startswith("/v2/accounts/"):
            return self._send(200, {"id": path.rsplit("/", 1)[1], "balance": 10})
        return self._send(404, {})

    def do_POST(self):          # never expected: recorded so the test can fail on it
        _Api.methods.append("POST")
        self._send(405, {})

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def weak_api():
    _Api.methods, _Api.limit_after = [], None
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v2"
    srv.shutdown()


def _checks_cfg(base, burst=6):
    return {"base_url": base, "rps": 50, "auth_header": "Authorization", "auth_prefix": "Bearer ",
            "main_env": "AVA_API_TOKEN", "burst": burst,
            "users": [{"role": "customer", "level": 1, "label": "A", "env": "AVA_API_TOKEN_U1"},
                      {"role": "customer", "level": 1, "label": "B", "env": "AVA_API_TOKEN_U2"}],
            "get_ops": runner._get_ops(OPENAPI)}


def test_own_checks_find_the_weak_spots_with_get_only(weak_api, monkeypatch):
    chk = _load("ava_api_checks")
    monkeypatch.setenv("AVA_API_TOKEN", _jwt({"alg": "HS256"}, {"sub": "a", "exp": 9999999999}))
    monkeypatch.setenv("AVA_API_TOKEN_U1", "tokA")
    monkeypatch.setenv("AVA_API_TOKEN_U2", "tokB")
    out = chk.run(_checks_cfg(weak_api))
    found = {o["check"]: o for o in out}
    assert {"jwt-unsigned", "id-swap", "function-level", "old-version", "rate-limit"} <= set(found)
    assert (found["id-swap"]["owasp"], found["id-swap"]["cwe"]) == ("API1", 639)
    assert (found["jwt-unsigned"]["owasp"], found["jwt-unsigned"]["cwe"]) == ("API2", 347)
    assert (found["rate-limit"]["owasp"], found["old-version"]["owasp"]) == ("API4", "API9")
    assert set(_Api.methods) == {"GET"}
    assert found["summary"]["requests"] <= chk.MAX_REQUESTS and len(_Api.methods) <= chk.MAX_REQUESTS + 6
    text = json.dumps(out)
    assert "tokA" not in text and "tokB" not in text and os.environ["AVA_API_TOKEN"] not in text
    rows = T.parse_tool("checks", "\n".join(json.dumps(o) for o in out), "h", 1, weak_api)
    assert len(rows) == 5 and all(r["fields"]["source"].startswith("ai-pentest:api-checks") for r in rows)


def test_rate_limited_api_gives_no_rate_limit_finding(weak_api, monkeypatch):
    chk = _load("ava_api_checks")
    monkeypatch.setenv("AVA_API_TOKEN", "plain")
    cfg = {**_checks_cfg(weak_api), "users": []}
    _Api.limit_after = 3
    c = chk.Client(cfg)
    assert chk.check_rate_limit(c, "plain", ["/accounts"], 6) == []


def test_own_checks_refuse_other_hosts_and_cap_the_burst():
    chk = _load("ava_api_checks")
    c = chk.Client({"base_url": "https://api.bank.test/v2", "rps": 5})
    assert c.get("https://evil.example/x") is None and c.sent == 0
    assert chk.BURST_MAX == S.BURST_MAX == 50 and chk.BURST_DEFAULT == S.BURST_DEFAULT


# ── Hadrian (test environment only) ─────────────────────────────────────────────────────────────

def test_hadrian_only_on_test_apis_with_two_roles():
    two = [{"role": "customer", "level": 1, "env": "AVA_API_TOKEN_U1"},
           {"role": "admin", "level": 9, "env": "AVA_API_TOKEN_U2"}]
    with T.bind(_ctx(users=two)):
        assert X._hadrian_argv("t", "u") == X.NOOP                       # production API: never
    with T.bind(_ctx(test_environment=True, users=two[:1])):
        assert X._hadrian_argv("t", "u") == X.NOOP                       # one role: nothing to compare
    with T.bind(_ctx(test_environment=True, users=two)):
        argv = X._hadrian_argv("t", "u")[-1]
    assert "hadrian test rest" in argv and "--rate-limit 5" in argv and "hadrian-auth.yaml" in argv
    assert "--category all" in argv                     # else v1.0.0 loads 0 templates from templates/rest/


def test_hadrian_files_name_env_vars_never_tokens():
    import yaml
    users = [{"role": "customer", "level": 1, "env": "AVA_API_TOKEN_U1"},
             {"role": "admin", "level": 9, "env": "AVA_API_TOKEN_U2"}]
    files = X.hadrian_files(OPENAPI, users, "Authorization", "bearer")
    auth = yaml.safe_load(files["hadrian-auth.yaml"])
    assert auth == {"method": "bearer", "roles": {"customer": {"token": "${AVA_API_TOKEN_U1}"},
                                                  "admin": {"token": "${AVA_API_TOKEN_U2}"}}}
    roles = yaml.safe_load(files["hadrian-roles.yaml"])
    assert {r["name"]: r["permissions"][0] for r in roles["roles"]} == {"customer": "read:*:own", "admin": "*:*:*"}
    assert {"path": "/accounts/{id}", "object": "accounts", "owner_field": "id"} in roles["endpoints"]
    key = yaml.safe_load(X.hadrian_files(OPENAPI, users, "X-Key", "raw")["hadrian-auth.yaml"])
    assert key["method"] == "api_key" and key["key_name"] == "X-Key" and key["roles"]["admin"] == {
        "api_key": "${AVA_API_TOKEN_U2}"}


def test_hadrian_rows_keep_no_response_body():
    out = json.dumps({"findings": [
        {"id": "api1-bola-GET-accounts-id", "category": "API1:2023", "name": "BOLA - Cross-User Resource Access",
         "severity": "HIGH", "endpoint": "/accounts/{id}", "method": "GET", "attacker_role": "customer",
         "victim_role": "admin", "is_vulnerability": True,
         "evidence": {"response": {"status_code": 200, "body": "acct of someone " + CANARY}}},
        {"id": "x", "name": "not a finding", "is_vulnerability": False}]})
    with T.bind(_ctx(test_environment=True)):
        rows = T.parse_tool("hadrian", out, "h", 1, "u")
    assert len(rows) == 1
    f = rows[0]["fields"]
    assert f["cwe_id"] == "CWE-639" and "API1:2023" in f["description"] and f["severity"] == "high"
    assert "HTTP 200" in f["evidence"] and CANARY not in json.dumps(rows)


# ── GraphQL ─────────────────────────────────────────────────────────────────────────────────────

def test_graphql_tools_only_for_graphql_and_clairvoyance_only_on_test():
    with T.bind(_ctx()):
        assert all(f("t", "u") == X.NOOP for f in (X._graphw00f_argv, X._graphql_cop_argv, X._clairvoyance_argv))
    with T.bind(_ctx(kind="graphql", test_api=True)):
        assert " -r " in X._graphw00f_argv("t", "u")[-1]                 # no redirects off the host
    with T.bind(_ctx(kind="graphql")):
        assert X._graphw00f_argv("t", "u") == X.NOOP                     # production API: off
        cop = X._graphql_cop_argv("t", "u")[-1]
        assert X._clairvoyance_argv("t", "u") == X.NOOP
    assert "get_based_mutation" in cop and "circular_query_introspection" in cop
    with T.bind(_ctx(kind="graphql", test_environment=True)):
        assert "get_based_mutation" not in X._graphql_cop_argv("t", "u")[-1]
        assert "clairvoyance" in X._clairvoyance_argv("t", "u")[-1]


def test_graphql_cop_login_comes_from_the_env(monkeypatch, tmp_path):
    code = X._graphql_cop_code(_ctx(kind="graphql", auth_header="X-Key", auth_scheme="raw"), ())
    assert CANARY not in code and "os.environ.get('AVA_API_TOKEN'" in code
    import sys
    import types
    cfg = types.ModuleType("config")
    cfg.HEADERS = {}
    monkeypatch.setitem(sys.modules, "config", cfg)
    monkeypatch.setenv("AVA_API_TOKEN", CANARY)
    (tmp_path / "graphql-cop.py").write_text("import config, sys\nprint(sys.argv[1:])\n")
    monkeypatch.chdir(tmp_path)
    exec(code, {})
    assert cfg.HEADERS == {"X-Key": CANARY}


def test_graphql_rows():
    cop = ("http://x/ does not seem to be running GraphQL.\n" + json.dumps([
        {"result": True, "title": "Introspection", "severity": "HIGH", "impact": "Information Leakage",
         "description": "Introspection Query Enabled", "curl_verify": f"curl -H 'Authorization: Bearer {CANARY}'"},
        {"result": True, "title": "Alias Overloading", "severity": "HIGH", "impact": "Denial of Service"},
        {"result": False, "title": "Trace Mode", "severity": "INFO"}]))
    rows = {r["fields"]["title"]: r["fields"] for r in T.parse_tool("graphql-cop", cop, "h", 1, "u")}
    assert set(rows) == {"API: Introspection", "API: Alias Overloading"} and CANARY not in json.dumps(rows)
    assert rows["API: Alias Overloading"]["cwe_id"] == "CWE-770"
    w00f = "\x1b[92m[*] Discovered GraphQL Engine: (Apollo)\x1b[0m\n[!] Attack Surface Matrix"
    assert "Apollo" in T.parse_tool("graphw00f", w00f, "h", 1, "u")[0]["fields"]["title"]
    cv = json.dumps({"data": {"__schema": {"types": [{"name": "Query"}, {"name": "Account"}, {"name": "__Type"}]}}})
    assert "2 type(s)" in T.parse_tool("clairvoyance", cv, "h", 1, "u")[0]["fields"]["evidence"]


# ── offline JWT review ──────────────────────────────────────────────────────────────────────────

def test_jwt_offline_review_names_claims_never_values():
    tok = _jwt({"alg": "none", "jku": "https://k.example/jwks"}, {"sub": "u1", "card_number": "4111111111111111"})
    rows = {r["fields"]["title"]: r["fields"] for r in X.jwt_offline_rows(tok, "the API login", 1, "h", "u")}
    assert any("alg none" in t for t in rows) and any("never expires" in t for t in rows)
    assert any("key URL" in t for t in rows) and any("sensitive data" in t for t in rows)
    assert "4111111111111111" not in json.dumps(rows) and tok not in json.dumps(rows)
    long_lived = _jwt({"alg": "RS256"}, {"iat": 0, "exp": 3 * 24 * 3600})
    assert [r["fields"]["cwe_id"] for r in X.jwt_offline_rows(long_lived, "x", 1, "h", "u")] == ["CWE-613"]
    assert X.jwt_offline_rows("not-a-jwt", "x", 1, "h", "u") == []


# ── test users ──────────────────────────────────────────────────────────────────────────────────

class _User:
    id, email = 42, "analyst@bank.test"


def _request():
    from starlette.requests import Request
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [], "client": ("10.0.0.5", 1)})


def test_test_users_encrypted_capped_listed_without_token_and_audited(db, monkeypatch):
    from fastapi import HTTPException
    monkeypatch.setattr(R, "_tid", lambda db, user: TID)
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    out = R.add_test_user(a.id, R.TestUserIn(role="customer", role_level=1, label="A", token=CANARY), _request(),
                          db=db, user=_User())
    assert out["test_users"] == [{"id": out["test_users"][0]["id"], "role": "customer", "role_level": 1,
                                  "label": "A"}]
    stored = db.query(ApiTestUser).one()
    assert CANARY not in stored.auth_secret_encrypted and TU.scan_users(db, a.id)[0][1] == CANARY
    for i in range(2):
        TU.add_test_user(db, TID, a.id, role="customer", role_level=1, label=f"x{i}", token=f"t{i}")
    with pytest.raises(HTTPException) as e:
        R.add_test_user(a.id, R.TestUserIn(role="customer", token="t9"), _request(), db=db, user=_User())
    assert e.value.status_code == 422 and "3 test users per role" in e.value.detail
    with pytest.raises(S.CatalogueError):
        TU.add_test_user(db, TID, a.id, role="bad;role", role_level=1, label=None, token="t")
    audit = db.query(AuditLog).filter_by(action="api_security.test_user_added").all()
    assert len(audit) == 1 and CANARY not in json.dumps(audit[0].changes, default=str)
    R.remove_test_user(a.id, stored.id, _request(), db=db, user=_User())
    assert db.query(ApiTestUser).count() == 2
    assert db.query(AuditLog).filter_by(action="api_security.test_user_removed").count() == 1


def test_burst_setting_clamped_by_the_api():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        R.ApiSettingsIn(rate_burst=500)
    assert R.ApiSettingsIn(rate_burst=30).rate_burst == 30


# ── runner ──────────────────────────────────────────────────────────────────────────────────────

def _api_with_users(db, test_env=False):
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    S.update_api(db, TID, a.id, auth_value=_jwt({"alg": "none"}, {"sub": "svc"}), test_environment=test_env,
                 rate_burst=12)
    TU.add_test_user(db, TID, a.id, role="customer", role_level=1, label="A", token=CANARY)
    TU.add_test_user(db, TID, a.id, role="teller", role_level=5, label="T", token=CANARY_B)
    return db.get(ITAsset, a.id)


@pytest.mark.parametrize("test_env", [False, True])
def test_scan_inputs_carry_env_names_not_tokens(db, test_env):
    a = _api_with_users(db, test_env)
    spec = db.query(ApiSpec).filter_by(asset_id=a.id).one()
    ctx, files, cred = runner.build_scan_inputs(a, spec, TU.scan_users(db, a.id), "super" if test_env else "deep")
    assert cred["user_tokens"] == [CANARY, CANARY_B] and {CANARY, CANARY_B} <= set(ctx["secrets"])
    assert [u["env"] for u in ctx["users"]] == ["AVA_API_TOKEN_U1", "AVA_API_TOKEN_U2"]
    assert CANARY not in json.dumps(files) and CANARY_B not in json.dumps(files)
    checks = json.loads(files["checks.json"])
    assert checks["burst"] == 12 and checks["main_env"] == "AVA_API_TOKEN"
    assert {o["path"] for o in checks["get_ops"]} == {"/accounts", "/accounts/{id}", "/admin/stats"}
    assert {"ava_api_checks.py", "ava_secret_files.py", "ava_cats_summary.py", "spec-original.json"} <= set(files)
    assert ("hadrian-auth.yaml" in files) is test_env


def test_scan_runs_jwt_review_skips_idle_tools_and_respects_the_budget(engine, db, monkeypatch):
    a = _api_with_users(db)
    job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="https://api.bank.test/v2", lane="api",
                         find_mcp="api-lane", status="queued")
    db.add(job)
    db.commit()
    clock = iter(range(0, 100000, 900))                                  # each call: 15 more minutes
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(clock))
    ran = []

    def fake_run(lane, argv, *, timeout, phase, subtype, workdir, cred=None, add_hosts=()):
        ran.append((argv[-1], timeout))
        assert cred["user_tokens"] == [CANARY, CANARY_B] and timeout <= runner.SCAN_BUDGET_S
        return {"stdout": SPECTRAL_OUT if "spectral" in argv[-1] else ""}

    runner.run_api_scan(engine, job.id, container_run=fake_run)
    db.expire_all()
    job = db.get(PentestScanJob, job.id)
    assert job.status == "done", job.error
    assert not any("graphw00f" in a or "graphql-cop" in a or "hadrian" in a for a, _ in ran)   # nothing to do
    assert "Not run (scan time limit)" in job.error and "cats" in job.error
    titles = [v.title for v in db.query(Vulnerability).all()]
    assert any("alg none" in t for t in titles) and any("API spec:" in t for t in titles)
    stored = json.dumps([{c.name: str(getattr(v, c.name)) for c in Vulnerability.__table__.columns}
                         for v in db.query(Vulnerability).all()])
    assert CANARY not in stored and CANARY_B not in stored


def test_read_only_run_leaves_out_get_paths_named_for_a_data_change():
    # lab run 2: VAmPI's GET /createdb wipes its database, and ZAP called it from the spec on a read-only run
    from grc.modules.api_security.spec_parser import changes_data, safe_view
    doc = {"paths": {"/createdb": {"get": {}}, "/users/v1": {"get": {}}, "/users/v1/_debug": {"get": {}},
                     "/api/v1/session/logout": {"get": {}}, "/orders/{id}/cancel": {"get": {}},
                     "/reports/created-today": {"get": {}}}}
    assert sorted(safe_view(doc, allow_write=False)["paths"]) == ["/users/v1", "/users/v1/_debug"]
    assert safe_view(doc, allow_write=True) is doc
    assert not changes_data("/v2/accounts/{id}") and changes_data("/screate") and changes_data("/Reset_password")


def test_ffuf_prints_only_results_never_its_config_headers(tmp_path):
    # lab run 2: ffuf's JSON repeats its config, the Authorization header (the login) included
    import subprocess
    import sys
    with T.bind(_ctx()):
        cmd = X._ffuf_argv("https://api.bank.test", "https://api.bank.test")[2]
    code = cmd.rsplit("python3 -c '", 1)[1].rsplit("' 2>/dev/null", 1)[0]
    f = tmp_path / "ffuf.json"
    f.write_text(json.dumps({"config": {"headers": {"Authorization": "Bearer CANARY-ffuf"}},
                             "results": [{"url": "https://api.bank.test/admin", "status": 200}]}))
    out = subprocess.run([sys.executable, "-c", code.replace("/tmp/ffuf.json", f.as_posix())],
                         capture_output=True, text=True, check=True).stdout
    assert "CANARY-ffuf" not in out and json.loads(out) == {"results": [{"url": "https://api.bank.test/admin",
                                                                         "status": 200}]}
    assert "cat /tmp/ffuf.json" not in cmd


def test_data_change_note_names_only_paths_a_read_only_run_would_have_called():
    import types
    from grc.crypto import encrypt_secret
    from grc.modules.api_security import runner
    doc = {"openapi": "3.0.3", "info": {"title": "x", "version": "1"},
           "paths": {"/createdb": {"get": {}}, "/user/reset-password": {"post": {}}, "/users": {"get": {}}}}
    asset = types.SimpleNamespace(platform_properties={"base_url": "https://api.bank.test"})
    spec = types.SimpleNamespace(spec_format="openapi3", document=json.dumps(doc), auth_header="Authorization",
                                 auth_scheme="bearer", auth_secret_encrypted=encrypt_secret("t"))
    ctx, files, _ = runner.build_scan_inputs(asset, spec, (), "medium")
    assert [n for n in ctx["notes"] if "change data" in n] == [
        "Not called on this read-only run (its name or an action parameter says it may change data): GET /createdb"]
    assert list(json.loads(files["spec.json"])["paths"]) == ["/users"]


class _Books(BaseHTTPRequestHandler):
    """VAmPI-shaped (lab run 2): users list is open, any login reads any book; book IDs sit under book_title."""
    def log_message(self, *a):
        pass

    def do_GET(self):
        auth = self.headers.get("Authorization", "").replace("Bearer ", "")
        if self.path == "/api/users":
            return self._send(200, {"users": [{"username": "aa-admin"}, {"username": "ab-bob"}]})
        if self.path.startswith("/api/users/"):
            return self._send(200, {"username": self.path.rsplit("/", 1)[1]})     # public profile: not BOLA
        if not auth:
            return self._send(401, {})
        if self.path == "/api/books":
            return self._send(200, {"Books": [{"book_title": "zz-ledger", "user": "ab-bob"}]})
        if self.path == "/api/books/zz-ledger":
            return self._send(200, {"book_title": "zz-ledger", "secret": "s3"})
        return self._send(404, {})

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_id_swap_takes_ids_from_the_paths_own_list_and_its_parameter_name(monkeypatch):
    # lab run 2: VAmPI's book BOLA was missed: titles sit under "book_title" and the pooled first 3 IDs were usernames
    chk = _load("ava_api_checks")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Books)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("AVA_API_TOKEN_U1", "tokA")
        monkeypatch.setenv("AVA_API_TOKEN_U2", "tokB")
        doc = {"paths": {p: {"get": {}} for p in ("/users", "/users/{username}", "/books", "/books/{book_title}")}}
        cfg = {**_checks_cfg(f"http://127.0.0.1:{srv.server_address[1]}/api"), "main_env": None,
               "get_ops": runner._get_ops(doc), "checks": ["id_swap"]}
        out = [o for o in chk.run(cfg) if o["check"] == "id-swap"]
    finally:
        srv.shutdown()
    assert [o["url"].rsplit("/api", 1)[1] for o in out] == ["/books/zz-ledger"]



# ── pen-test review of 0dbb59c1: change words, ffuf words, rate check opt-in, GraphQL, ZAP on production ─────

_BANK = {"openapi": "3.0.3", "info": {"title": "Bank", "version": "1"},
         "components": {"parameters": {"Act": {"name": "Action", "in": "query", "schema": {"type": "string"}}}},
         "paths": {"/accounts": {"get": {}},
                   "/accounts/{id}": {"get": {}},
                   "/accounts/{id}/doDelete": {"get": {}},
                   "/payments/history": {"get": {}},
                   "/session/logout": {"get": {}},
                   "/accountUpdate": {"get": {}},
                   "/jobs/{id}": {"get": {"parameters": [{"name": "cmd", "in": "query"}]}},
                   "/tasks": {"get": {"parameters": [{"$ref": "#/components/parameters/Act"}]}},
                   "/ops/{op}": {"get": {}},
                   "/statements": {"get": {}, "post": {}}}}


def test_read_only_cut_bank_words_by_substring_and_action_parameters():
    from grc.modules.api_security.spec_parser import CHANGE_WORDS, read_only_cut
    for w in ("transfer", "pay", "send", "submit", "approve", "reject", "update", "set", "add", "edit", "modify",
              "activate", "enable", "disable", "lock", "block", "register", "confirm", "execute", "run", "trigger",
              "import", "sync", "clear", "flush", "archive", "restore", "assign", "create", "logout", "cancel"):
        assert w in CHANGE_WORDS
    paths, left = read_only_cut(_BANK)
    assert sorted(paths) == ["/accounts", "/accounts/{id}", "/statements"]
    assert list(paths["/statements"]) == ["get"]
    assert sorted(left) == ["GET /accountUpdate", "GET /accounts/{id}/doDelete", "GET /jobs/{id}", "GET /ops/{op}",
                            "GET /payments/history", "GET /session/logout", "GET /tasks"]


def test_own_checks_only_get_ops_from_the_cut_spec():
    # check_function_level and the ID swap take plain/param ops from checks.json get_ops = the cut spec
    import types
    from grc.crypto import encrypt_secret
    asset = types.SimpleNamespace(platform_properties={"base_url": "https://api.bank.test"})
    spec = types.SimpleNamespace(spec_format="openapi3", document=json.dumps(_BANK), auth_header="Authorization",
                                 auth_scheme="bearer", auth_secret_encrypted=encrypt_secret("t"))
    users = [({"role": "customer", "role_level": 1, "label": "A"}, "a"), ({"role": "customer", "role_level": 1,
                                                                          "label": "B"}, "b")]
    ctx, files, _ = runner.build_scan_inputs(asset, spec, users, "deep")
    cfg = json.loads(files["checks.json"])
    assert [o["path"] for o in cfg["get_ops"]] == ["/accounts", "/accounts/{id}", "/statements"]
    assert "id_swap" in cfg["checks"] and "function_level" in cfg["checks"]
    assert any("GET /session/logout" in n for n in ctx["notes"])


def test_ffuf_reads_the_cut_wordlist_on_production_and_the_full_one_on_test(tmp_path):
    import subprocess
    import sys
    with T.bind(_ctx()):
        prod = X._ffuf_argv("t", "u")[2]
    with T.bind(_ctx(test_environment=True)):
        test = X._ffuf_argv("t", "u")[2]
    assert f"-w {X.CUT_WORDLIST} " in prod and f"> {X.CUT_WORDLIST}" in prod
    assert f"-w {X.API_WORDLIST} " in test and X.CUT_WORDLIST not in test
    words = tmp_path / "words.txt"
    words.write_text("accounts\nlogout\nv1/deleteUser\nAccountUpdate\nhealth\nstatus?action=x\npayments\n")
    code = X._wordlist_cut_code().replace(X.API_WORDLIST, words.as_posix())
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.split() == ["accounts", "health"]


def test_rate_limit_check_is_opt_in_on_production_and_capped_by_its_rps():
    import types
    from grc.crypto import encrypt_secret
    spec = types.SimpleNamespace(spec_format="openapi3", document=json.dumps(OPENAPI), auth_header="Authorization",
                                 auth_scheme="bearer", auth_secret_encrypted=encrypt_secret("t"))
    users = [({"role": "c", "role_level": 1, "label": "A"}, "a"), ({"role": "c", "role_level": 1, "label": "B"}, "b")]

    def cfg(props, depth="deep"):
        asset = types.SimpleNamespace(platform_properties={"base_url": "https://api.bank.test", **props})
        ctx, files, _ = runner.build_scan_inputs(asset, spec, users, depth)
        return ctx, json.loads(files["checks.json"])
    ctx, off = cfg({"rate_limit_rps": 5})
    assert "rate_limit" not in off["checks"] and any("Rate-limit check not run" in n for n in ctx["notes"])
    _, on = cfg({"rate_limit_rps": 5, "rate_limit_check": True, "rate_burst": 50})
    assert "rate_limit" in on["checks"] and on["burst_cap"] == 7
    _, test = cfg({"rate_limit_rps": 5, "test_environment": True, "rate_burst": 50}, "super")
    assert "rate_limit" in test["checks"] and test["burst_cap"] is None


def test_rate_limit_burst_never_passes_the_cap(weak_api, monkeypatch):
    chk = _load("ava_api_checks")
    cfg = {**_checks_cfg(weak_api, burst=50), "burst_cap": 4}
    chk.check_rate_limit(chk.Client(cfg), "tok", ["/accounts"], 50)
    assert len(_Api.methods) == 1 + 4           # one normal call, then the burst


def test_rate_limit_check_setting_is_saved_and_audited(db):
    a = S.create_api(db, TID, text=json.dumps(OPENAPI), base_url="https://api.bank.test")
    S.update_api(db, TID, a.id, rate_limit_check=True)
    assert S.api_detail(db, TID, a.id)["rate_limit_check"] is True
    assert "rate_limit_check" in R.ApiSettingsIn.model_fields     # PATCH audits every field it changed


def test_cats_skips_size_floods_and_clairvoyance_runs_one_at_a_time():
    assert {"VeryLarge", "LargeNumberOf"} <= set(X.CATS_SKIP_PROD)
    with T.bind(_ctx()):
        assert "--skipFuzzers=" in X._cats_argv("t", "u")[2] and "VeryLarge" in X._cats_argv("t", "u")[2]
    with T.bind(_ctx(kind="graphql", test_environment=True)):
        assert " -c 1 " in X._clairvoyance_argv("t", "u")[2]
    assert "HEADERS" in X.__doc__ and "AVA_API_TOKEN" in X._graphql_cop_code(_ctx(kind="graphql"), ())


def test_production_api_never_gets_zap_write_rules_or_super_steps():
    import types
    from grc.crypto import encrypt_secret
    from grc.modules.api_security import scheduling as SC
    doc = {**_BANK, "paths": {**_BANK["paths"], "/transfers": {"post": {}, "get": {}}}}
    spec = types.SimpleNamespace(spec_format="openapi3", document=json.dumps(doc), auth_header="Authorization",
                                 auth_scheme="bearer", auth_secret_encrypted=encrypt_secret("t"))
    users = [({"role": "c", "role_level": 1, "label": "A"}, "a"), ({"role": "admin", "role_level": 9, "label": "B"},
                                                                     "b")]
    prod = types.SimpleNamespace(platform_properties={"base_url": "https://api.bank.test", "test_environment": False})
    assert SC.depth_refusal(prod, "super")                         # super refused outright on production
    for depth in ("basic", "medium", "deep", "super"):            # even if a super job reached the runner
        ctx, files, _ = runner.build_scan_inputs(prod, spec, users, depth)
        assert ctx["test_environment"] is False
        sent = json.loads(files["spec.json"])
        assert all(m.lower() in ("get", "head", "options", "parameters") for it in sent["paths"].values() for m in it)
        plan = T.zap_plan(ctx)
        active = next(j for j in plan["jobs"] if j["type"] == "activeScan")["policyDefinition"]
        assert active["defaultThreshold"] == "off"
        assert {r["id"] for r in active["rules"]} == set(T._ZAP_READ_ONLY_RULES)
        assert "hadrian-auth.yaml" not in files
        with T.bind(ctx):
            assert X._hadrian_argv("t", "u") == X.NOOP and X._clairvoyance_argv("t", "u") == X.NOOP
            assert "-X GET,HEAD" in X._cats_argv("t", "u")[2]


def test_graphql_read_only_cut_drops_write_roots_by_declared_name_and_change_or_action_query_fields():
    # DVGA (lab 3): mutation type named "Mutations", systemDiagnostics(cmd:) runs a shell command, and
    # deleteAllPastes / systemUpdate are queries
    from grc.modules.api_security.spec_parser import graphql_read_only_cut
    sdl = ("schema { query: Query mutation: Mutations subscription: Subs }\n"
           "type Query {\n  pastes(public: Boolean, limit: Int): [PasteObject]\n"
           "  systemDiagnostics(username: String, password: String,\n    cmd: String): String\n"
           "  systemUpdate: String\n  deleteAllPastes: Boolean\n  search(keyword: String): [SearchResult]\n"
           "  readAndBurn(id: Int): PasteObject\n}\n"
           "type Mutations {\n  createUser(userData: UserInput): CreateUser\n}\n"
           "type Subs {\n  paste(id: Int): PasteObject\n}\n")
    out, left = graphql_read_only_cut(sdl)
    assert "Mutations" not in out and "createUser" not in out and "Subs" not in out and "mutation:" not in out
    assert "pastes(" in out and "search(" in out
    assert sorted(left) == ["Query.deleteAllPastes", "Query.readAndBurn", "Query.systemDiagnostics",
                            "Query.systemUpdate"]


def test_production_graphql_import_skips_zaps_fingerprinter_and_method_checks():
    # ZAP GraphQL add-on 0.35: maxMessages > 0 skips the fingerprinter (POST subscription {__typename}, ...)
    for test_env, method, cap in ((False, "get", T.ZAP_GQL_MAX_MESSAGES), (True, "post_json", None)):
        plan = T.zap_plan(_ctx(kind="graphql", test_environment=test_env))
        imp = next(j for j in plan["jobs"] if j["type"] == "graphql")["parameters"]
        assert imp["requestMethod"] == method and imp.get("maxMessages") == cap


def test_graphql_cop_prints_its_results_without_curl_verify(tmp_path):
    # DVGA lab: graphql-cop's JSON holds "curl_verify": "curl ... -H 'Authorization: Bearer <token>'" per test
    import subprocess
    import sys
    (tmp_path / "config.py").write_text("HEADERS = {}\n")
    (tmp_path / "graphql-cop.py").write_text(
        "import json, sys, config\nprint('banner')\n"
        "print(json.dumps([{'title': 'Alias Overloading', 'result': True, 'severity': 'HIGH',"
        " 'curl_verify': 'curl -H ' + repr(config.HEADERS)}]))\nsys.exit(0)\n")
    code = X._graphql_cop_code(_ctx(kind="graphql"), ())
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True,
                         env={**os.environ, "AVA_API_TOKEN": CANARY}).stdout
    assert CANARY not in out and "curl_verify" not in out
    assert json.loads(out) == [{"title": "Alias Overloading", "result": True, "severity": "HIGH"}]


_DVGA_SDL = ("schema { query: Query mutation: Mutations subscription: Subscription }\n"
             "type Query {\n  pastes(public: Boolean): [PasteObject]\n  deleteAllPastes: Boolean\n}\n"
             "type Mutations {\n  createPaste(title: String): CreatePaste\n}\n"
             "type Subscription {\n  paste(id: Int): PasteObject\n}\n"
             "type CreatePaste {\n  paste: PasteObject\n}\ntype PasteObject {\n  id: ID!\n}\n")


def test_non_test_graphql_run_sends_no_subscription_or_mutation_in_any_tool_at_any_depth():
    import re
    import types
    from grc.crypto import encrypt_secret
    spec = types.SimpleNamespace(spec_format="graphql", document=_DVGA_SDL, auth_header="Authorization",
                                 auth_scheme="bearer", auth_secret_encrypted=encrypt_secret("t"))
    word = re.compile(r"\b(subscription|mutation)\b", re.I)
    for test_api in (False, True):
        asset = types.SimpleNamespace(platform_properties={"base_url": "https://api.bank.test/graphql",
                                                           "test_environment": test_api})
        for depth in ("basic", "medium", "deep"):
            ctx, files, _ = runner.build_scan_inputs(asset, spec, [], depth)
            with T.bind(ctx):
                argvs = {t["name"]: t["argv"]("t", "u") for t in T.API_SCAN_TOOLS
                         if t["name"] in runner.DEPTH_TOOLS[depth]}
            assert (argvs.get("graphw00f", X.NOOP) != X.NOOP) is (test_api and depth != "basic")
            if test_api:
                continue
            assert not word.search(files["schema.graphql"]) and not word.search(json.dumps(T.zap_plan(ctx)))
            for name, argv in argvs.items():   # graphql-cop's exclusion list names the tests it must NOT run
                sent = " ".join(argv).replace(",".join(X.GQL_COP_EXCLUDE_PROD), "")
                assert not word.search(sent), name
            if depth != "basic":
                assert any("Not run on a read-only API: graphw00f" in n for n in ctx["notes"])



# ── cloud test install: API scan image, tools missing from an old image, renamed GraphQL root types ──────

def test_api_scans_use_the_api_sub_lane_image_and_an_install_can_override_its_tag(monkeypatch):
    from grc.modules.pentest import service as svc
    monkeypatch.delenv(svc.API_SCAN_IMAGE_ENV, raising=False)
    monkeypatch.setattr(svc, "_image_built", lambda image: False)
    assert svc._lane_image("web", "scan", "api") == "ava-web-scan"      # never the old ava-web (no API tools)
    assert svc._lane_image("web", "scan") == "ava-web"                  # plain web scans: unchanged
    assert svc._lane_image("web", "scan", "windows") == "ava-web"       # a subtype web does not declare: unchanged
    assert svc._lane_image("windows", "scan") == svc._lane_image("internal", "scan", "windows")
    monkeypatch.setenv(svc.API_SCAN_IMAGE_ENV, "registry.bank.local/ava-web-scan:2026-12-21")
    assert svc._lane_image("web", "scan", "api") == "registry.bank.local/ava-web-scan:2026-12-21"
    assert svc._lane_image("web", "scan") == "ava-web"


def test_tool_missing_from_the_image_or_not_started_is_named_on_the_job(engine, db):
    a = _api_with_users(db)
    job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="https://api.bank.test/v2", lane="api",
                         find_mcp="api-lane", status="queued")
    db.add(job)
    db.commit()

    def fake_run(lane, argv, *, timeout, phase, subtype, workdir, cred=None, add_hosts=()):
        script = argv[-1]
        assert script.startswith("if ! {") and runner.TOOL_MISSING in script
        if "command -v cats;" in script or "command -v zaproxy;" in script:
            return {"stdout": runner.TOOL_MISSING + "\n"}
        if "command -v schemathesis;" in script:
            return {"stdout": "", "error": "lane image ava-web-scan not built"}
        return {"stdout": ""}

    runner.run_api_scan(engine, job.id, container_run=fake_run)
    db.expire_all()
    note = db.get(PentestScanJob, job.id).error
    assert "Tool not in the scan image (rebuild it with the API tools): zap, cats." in note
    assert "Tool did not run: schemathesis (lane image ava-web-scan not built)." in note


def test_tool_probe_prints_only_the_marker_when_the_tool_is_absent(tmp_path):
    import shutil
    import subprocess
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("no sh here")
    gone = runner._probed("no-such-tool-xyz", ["sh", "-c", "echo RAN"])
    here = runner._probed("sh", ["sh", "-c", "echo RAN"])
    assert subprocess.run(gone, capture_output=True, text=True, executable=sh).stdout.strip() == runner.TOOL_MISSING
    assert subprocess.run(here, capture_output=True, text=True, executable=sh).stdout.strip() == "RAN"


def test_graphql_operations_are_counted_by_the_declared_root_type_names():
    from grc.modules.api_security.spec_parser import parse_spec
    ops = parse_spec(_DVGA_SDL, "dvga.graphql")["operations"]
    assert sorted((o["method"], o["path"]) for o in ops) == [
        ("MUTATION", "createPaste"), ("QUERY", "deleteAllPastes"), ("QUERY", "pastes"), ("SUBSCRIPTION", "paste")]



# ── cloud install: each VAmPI rescan added 2 open nuclei findings (random marker in the URL) ─────────────

def _nuclei_line(path, marker, query=""):
    base = f"http://vampi.test:5000{path}"
    return json.dumps({"template-id": "reflected-xss", "info": {"name": "Reflected XSS", "severity": "medium",
                                                               "classification": {"cwe-id": ["cwe-79"]}},
                       "url": base + (f"?{query}=name1" if query else ""),
                       "matched-at": base + (f"?{query}={marker}" if query else marker),
                       "fuzzing_method": "GET", "fuzzing_parameter": query or path.rsplit("/", 1)[-1],
                       "fuzzing_position": "query" if query else "path"})


def test_nuclei_finding_key_ignores_the_random_marker_but_not_the_path():
    with T.bind(_ctx(base_url="http://vampi.test:5000")):
        a = T._parse_nuclei(_nuclei_line("/users/v1/_debug", "%27%22%3E%3C55427%3E"), "t", 7, "u")
        b = T._parse_nuclei(_nuclei_line("/users/v1/_debug", "%27%22%3E%3C52501%3E"), "t", 7, "u")
        q1 = T._parse_nuclei(_nuclei_line("/books/v1", "%3C11111%3E", "q"), "t", 7, "u")
        q2 = T._parse_nuclei(_nuclei_line("/books/v1", "%3C22222%3E", "q"), "t", 7, "u")
        other = T._parse_nuclei(_nuclei_line("/users/v1/name1", "%27%22%3E%3C55427%3E"), "t", 7, "u")
    assert a[0]["vid"] == b[0]["vid"] and q1[0]["vid"] == q2[0]["vid"]
    assert len({a[0]["vid"], q1[0]["vid"], other[0]["vid"]}) == 3
    assert a[0]["affected_url"] == "http://vampi.test:5000/users/v1/_debug"
    assert q1[0]["affected_url"] == "http://vampi.test:5000/books/v1?q"
    assert "55427" in a[0]["fields"]["evidence"]            # the full matched-at stays in the evidence


def test_two_rescans_with_new_random_markers_keep_one_open_finding(engine, db):
    a = _api_with_users(db)
    outs = iter([_nuclei_line("/users/v1/_debug", "%27%22%3E%3C55427%3E"),
                 _nuclei_line("/users/v1/_debug", "%27%22%3E%3C52501%3E"),
                 _nuclei_line("/users/v1/name1", "%27%22%3E%3C52501%3E")])
    seen = []
    for _ in range(3):
        job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="https://api.bank.test/v2", lane="api",
                             find_mcp="api-lane", status="queued")
        db.add(job)
        db.commit()
        out = next(outs)
        runner.run_api_scan(engine, job.id, container_run=lambda lane, argv, **kw: {
            "stdout": out if "nuclei -l" in argv[-1] else ""})
        db.expire_all()
        rows = db.query(Vulnerability).filter(Vulnerability.source == "ai-pentest:api-nuclei").all()
        seen.append(sorted((v.affected_url, v.last_seen) for v in rows))
    assert len(seen[0]) == 1 and len(seen[1]) == 1                   # same finding, new marker: still one
    assert seen[1][0][1] >= seen[0][0][1]                              # last seen moved on
    assert len(seen[2]) == 2                                           # a really different path: two



# ── rescan reconcile: close API findings a clean tool did not see again (same/lower depth, same mode) ───────

def _scan(engine, db, a, depth, result):
    """One API scan at `depth`; nuclei answers `result` (a container-run dict), every other tool nothing."""
    job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="https://api.bank.test/v2", lane="api",
                         find_mcp="api-lane", find_tool=f"api-lane:{depth}", status="queued")
    db.add(job)
    db.commit()
    runner.run_api_scan(engine, job.id, container_run=lambda lane, argv, **kw:
                        result if "nuclei -l" in argv[-1] else {"stdout": ""})
    db.expire_all()
    return {v.affected_url.rsplit("/", 1)[-1]: v for v in
            db.query(Vulnerability).filter(Vulnerability.source == "ai-pentest:api-nuclei").all()}


def _found(*names):
    return {"stdout": "\n".join(_nuclei_line(f"/v2/{n}", "%3C1%3E") for n in names), "rc": 0}


def test_rescan_closes_a_finding_gone_at_the_same_depth_and_keeps_the_one_seen_again(engine, db):
    a = _api_with_users(db)
    _scan(engine, db, a, "medium", _found("gone", "still"))
    v = _scan(engine, db, a, "medium", _found("still"))
    assert v["still"].status == "open"
    assert (v["gone"].status, v["gone"].closed_by, v["gone"].scanner_status) == \
        ("auto_closed_fixed", "SCAN_VERIFIED", "not-detected")
    assert v["gone"].closure_evidence["basis"] == "scan_rescan_not_detected"
    assert v["gone"].last_seen_scan_id.endswith(":medium:ro")
    v = _scan(engine, db, a, "medium", _found("gone", "still"))         # back again: reopened
    assert v["gone"].status == "open"


def test_lower_depth_rescan_leaves_a_finding_only_a_deeper_scan_found(engine, db):
    a = _api_with_users(db)
    _scan(engine, db, a, "deep", _found("deeponly", "still"))
    v = _scan(engine, db, a, "medium", _found("still"))
    assert v["deeponly"].status == "open" and v["still"].last_seen_scan_id.endswith(":medium:ro")
    v = _scan(engine, db, a, "deep", _found("still"))                   # the same depth again: now closed
    assert v["deeponly"].status == "auto_closed_fixed"


def test_a_tool_that_failed_timed_out_or_is_not_in_the_image_closes_nothing(engine, db):
    a = _api_with_users(db)
    _scan(engine, db, a, "medium", _found("one", "two"))
    for result in ({"stdout": runner.TOOL_MISSING}, {"stdout": "", "error": "lane image ava-web-scan not built"},
                   {**_found("two"), "error": "stopped at 600s cap"}, {**_found("two"), "rc": 124},
                   {"stdout": "", "rc": 0}):
        v = _scan(engine, db, a, "medium", result)
        assert v["one"].status == "open", result



# ── reconcile review: JWT findings close per reviewed login; a failed login closes nothing ─────────────────

_CLEAN_JWT = _jwt({"alg": "HS256"}, {"sub": "svc", "iat": 1, "exp": 3600})       # raises no JWT finding


def _jwt_scan(engine, db, a):
    job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="https://api.bank.test/v2", lane="api",
                         find_mcp="api-lane", find_tool="api-lane:medium", status="queued")
    db.add(job)
    db.commit()
    runner.run_api_scan(engine, job.id, container_run=lambda lane, argv, **kw: {"stdout": ""})
    db.expire_all()
    return next(v for v in db.query(Vulnerability).filter(Vulnerability.source == "ai-pentest:api-jwt")
                if "alg none" in v.title)


def test_jwt_finding_closes_only_when_its_own_login_was_reviewed_as_a_jwt(engine, db):
    a = S.create_api(db, TID, text=json.dumps(OPENAPI))
    S.update_api(db, TID, a.id, auth_value=_jwt({"alg": "none"}, {"sub": "svc", "iat": 1, "exp": 3600}))
    v = _jwt_scan(engine, db, a)
    assert v.status == "open" and v.evidence.startswith("the API login: ")
    S.update_api(db, TID, a.id, auth_value="opaque-not-a-jwt")                  # nothing reviewed as a JWT
    assert _jwt_scan(engine, db, a).status == "open"
    TU.add_test_user(db, TID, a.id, role="customer", role_level=1, label="A", token=_CLEAN_JWT)
    assert _jwt_scan(engine, db, a).status == "open"                           # another login reviewed
    S.update_api(db, TID, a.id, auth_value=_CLEAN_JWT)                          # its own login, now fixed
    v = _jwt_scan(engine, db, a)
    assert (v.status, v.closed_by) == ("auto_closed_fixed", "SCAN_VERIFIED")


def test_a_login_that_fails_its_check_closes_nothing_and_says_so(engine, db, monkeypatch):
    a = _api_with_users(db)
    _scan(engine, db, a, "medium", _found("gone", "still"))
    calls = []
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: calls.append((url, headers)) or (401, ""))
    v = _scan(engine, db, a, "medium", _found("still"))
    assert v["gone"].status == "open"
    note = db.query(PentestScanJob).order_by(PentestScanJob.id.desc()).first().error
    assert ("Login check failed (the API login: HTTP 401, test user 'A': HTTP 401, test user 'T': HTTP 401): "
            "nothing was closed as fixed.") in note
    assert calls[0][0] == "https://api.bank.test/v2/accounts" and len(calls) == 3      # one GET per login
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200 if headers else 401, ""))   # login OK
    v = _scan(engine, db, a, "medium", _found("still"))
    assert v["gone"].status == "auto_closed_fixed"



def _login_ctx(kind="openapi"):
    return {"base_url": "https://api.bank.test/v2", "kind": kind, "auth_header": "Authorization", "auth_scheme": "bearer"}


def test_login_check_calls_a_get_the_spec_marks_as_secured_and_compares_it_without_a_login(monkeypatch):
    doc = {"openapi": "3.0.3", "security": [{"bearer": []}], "paths": {
        "/health": {"get": {"security": []}},                                         # public by its own say
        "/search": {"get": {"parameters": [{"name": "q", "in": "query", "required": True}]}},
        "/accounts/{id}": {"get": {}},
        "/me": {"get": {}}}}                                                          # the global login applies
    calls = []
    monkeypatch.setattr(runner, "_login_get",
                        lambda url, headers, query=None, pin=None: calls.append((url, dict(headers))) or (200 if headers else 401, ""))
    assert runner.login_check(_login_ctx(), {"spec.json": json.dumps(doc)}, "tok", []) is None
    assert calls == [("https://api.bank.test/v2/me", {"Authorization": "Bearer tok"}),
                     ("https://api.bank.test/v2/me", {})]
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200, ""))   # the spec says secured; it is not
    assert runner.login_check(_login_ctx(), {"spec.json": json.dumps(doc)}, "tok", []) == runner.LOGIN_UNPROVEN


def test_public_path_and_no_secured_operation_closes_nothing_and_says_so(engine, db, monkeypatch):
    a = _api_with_users(db)
    _scan(engine, db, a, "medium", _found("gone", "still"))
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200, ""))           # answers anyone
    v = _scan(engine, db, a, "medium", _found("still"))
    assert v["gone"].status == "open"
    note = db.query(PentestScanJob).order_by(PentestScanJob.id.desc()).first().error
    assert "Login could not be proven (no secured read-only path): nothing was closed as fixed." in note


def test_refused_without_the_login_and_answered_with_it_proves_the_login(engine, db, monkeypatch):
    a = _api_with_users(db)
    _scan(engine, db, a, "medium", _found("gone", "still"))
    calls = []
    monkeypatch.setattr(runner, "_login_get",
                        lambda url, headers, query=None, pin=None: calls.append(bool(headers)) or (200 if headers else 401, ""))
    v = _scan(engine, db, a, "medium", _found("still"))
    assert calls == [True, True, True, False] * 2              # each login, then once without; before + after
    assert v["gone"].status == "auto_closed_fixed"
    note = db.query(PentestScanJob).order_by(PentestScanJob.id.desc()).first().error or ""
    assert "Login" not in note


def test_graphql_login_check_uses_a_login_only_query_and_compares_the_data(monkeypatch):
    sdl = "type Query {\n  pastes: [Paste]\n  user(id: ID!): User\n  me: User\n}\ntype User {\n  id: ID\n}\n"
    assert runner._graphql_login_query(sdl) == ("{me{__typename}}", "me")
    assert runner._graphql_login_query("type Query {\n  pastes: [Paste]\n}\n") == ("{__typename}", None)
    files = {"schema.graphql": sdl}
    me = '{"data": {"me": {"__typename": "User"}}}'
    nobody = '{"data": {"me": null}, "errors": [{"message": "not logged in"}]}'
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200, me if headers else nobody))
    assert runner.login_check(_login_ctx("graphql"), files, "tok", []) is None                   # proven
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200, nobody))
    assert runner.login_check(_login_ctx("graphql"), files, "tok", []) == \
        "Login check failed (the API login: no data): nothing was closed as fixed."
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200, me))                  # public field
    assert runner.login_check(_login_ctx("graphql"), files, "tok", []) == runner.LOGIN_UNPROVEN


def test_a_spec_that_wrongly_marks_a_public_get_as_secured_closes_nothing(engine, db, monkeypatch):
    a = _api_with_users(db)
    _scan(engine, db, a, "medium", _found("gone", "still"))
    spec = {**OPENAPI, "security": [{"bearer": []}]}           # every GET claims a login; the API answers anyone
    secured = runner._login_path(spec)
    assert secured == "/accounts"
    calls = []
    monkeypatch.setattr(runner, "_login_path", lambda doc: secured)   # the stored spec carries the claim
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: calls.append(url) or (200, ""))
    v = _scan(engine, db, a, "medium", _found("still"))
    assert set(calls) == {"https://api.bank.test/v2/accounts"} and v["gone"].status == "open"
    note = db.query(PentestScanJob).order_by(PentestScanJob.id.desc()).first().error
    assert "Login could not be proven (no secured read-only path): nothing was closed as fixed." in note


def test_login_check_never_calls_a_get_that_changes_state_and_never_falls_back_to_the_root(monkeypatch):
    doc = {"openapi": "3.0.3", "security": [{"bearer": []}], "paths": {
        "/auth/logout": {"get": {}},                                          # first secured GET: ends the login
        "/session/revoke": {"get": {}},
        "/items": {"get": {"parameters": [{"name": "action", "in": "query"}]}},     # ?action=... style
        "/admin/stats": {"get": {}},
        "/accounts": {"get": {"summary": "List accounts"}}}}
    calls = []
    monkeypatch.setattr(runner, "_login_get",
                        lambda url, headers, query=None, pin=None: calls.append(url) or (200 if headers else 401, ""))
    for test_env in (False, True):                                            # a test API's full spec too
        calls.clear()
        assert runner.login_check({**_login_ctx(), "test_api": test_env}, {"spec.json": json.dumps(doc)}, "tok", []) is None
        assert set(calls) == {"https://api.bank.test/v2/accounts"}           # secured AND reads like a read
    only_changes = {"paths": {"/logout": {"get": {}}, "/run": {"get": {}}}}
    calls.clear()
    assert runner.login_check(_login_ctx(), {"spec.json": json.dumps(only_changes)}, "tok", []) == runner.LOGIN_UNPROVEN
    assert calls == []                                                        # no "/" fallback, nothing sent


def test_a_login_needs_a_2xx_not_just_any_answer_that_is_not_401(monkeypatch):
    doc = {"paths": {"/me": {"get": {}}}}
    for status in (302, 404, 500):
        monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None, s=status: (s if headers else 401, ""))
        assert runner.login_check(_login_ctx(), {"spec.json": json.dumps(doc)}, "tok", []) == \
            f"Login check failed (the API login: HTTP {status}): nothing was closed as fixed."
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (None, ""))
    assert "(the API login: no answer)" in runner.login_check(_login_ctx(), {"spec.json": json.dumps(doc)}, "tok", [])


def test_graphql_server_that_refuses_get_is_not_checked_on_prod_and_asked_by_post_on_a_test_api(monkeypatch):
    files = {"schema.graphql": "type Query {\n  me: User\n}\ntype Mutation {\n  logout: Boolean\n}\n"}
    me, nobody = '{"data": {"me": {"__typename": "User"}}}', '{"data": {"me": null}}'
    calls = []

    def api(url, headers, query=None, pin=None):
        calls.append((url, query))
        return (405, "") if query is None else (200, me if headers else nobody)

    monkeypatch.setattr(runner, "_login_get", api)
    assert runner.login_check(_login_ctx("graphql"), files, "tok", []) == runner.LOGIN_GQL_GET
    assert calls == [("https://api.bank.test/v2?query=%7Bme%7B__typename%7D%7D", None)]    # one GET, no POST
    calls.clear()
    assert runner.login_check({**_login_ctx("graphql"), "test_api": True}, files, "tok", []) is None
    assert calls[1:] == [("https://api.bank.test/v2", "{me{__typename}}")] * 2              # with, then without
    assert not any(q and "mutation" in q.lower() for _, q in calls)


def test_a_login_that_stops_working_during_the_scan_closes_nothing(engine, db, monkeypatch):
    a = _api_with_users(db)
    _scan(engine, db, a, "medium", _found("gone", "still"))
    calls = []

    def api(url, headers, query=None, pin=None):          # valid before the tools (3 logins + 1 without), 401 after
        calls.append(url)
        return (200 if headers else 401, "") if len(calls) <= 4 else (401, "")

    monkeypatch.setattr(runner, "_login_get", api)
    v = _scan(engine, db, a, "medium", _found("still"))
    assert v["gone"].status == "open"
    note = db.query(PentestScanJob).order_by(PentestScanJob.id.desc()).first().error
    assert ("Login stopped working during the scan (the API login: HTTP 401, test user 'A': HTTP 401, "
            "test user 'T': HTTP 401): nothing was closed as fixed.") in note


def test_own_checks_never_get_a_logout_or_revoke_path_even_on_a_test_environment_super_run():
    import types
    from grc.crypto import encrypt_secret
    doc = {"openapi": "3.0.3", "info": {"title": "x", "version": "1"}, "paths": {
        "/logout": {"get": {}}, "/session/revoke": {"get": {}}, "/auth/sign-out": {"get": {}},
        "/tokens/{id}": {"get": {"operationId": "revokeToken"}}, "/users": {"get": {}},
        "/users/{id}": {"get": {}, "delete": {}}}}
    asset = types.SimpleNamespace(platform_properties={"base_url": "https://api.bank.test", "test_environment": True})
    spec = types.SimpleNamespace(spec_format="openapi3", document=json.dumps(doc), auth_header="Authorization",
                                 auth_scheme="bearer", auth_secret_encrypted=encrypt_secret("t"))
    ctx, files, _ = runner.build_scan_inputs(asset, spec, (), "super")
    assert ctx["test_environment"] and "/logout" in json.loads(files["spec.json"])["paths"]   # writes stay
    assert [o["path"] for o in json.loads(files["checks.json"])["get_ops"]] == ["/users", "/users/{id}"]


def test_the_scan_address_is_resolved_once_and_pinned(monkeypatch):
    assert S.pin_base_url("https://API.bank.test/v2/") == ("https://API.bank.test/v2", ("api.bank.test", "203.0.113.10"))
    assert S.pin_base_url("https://203.0.113.5:8443/v2") == ("https://203.0.113.5:8443/v2", None)   # literal IP
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", ("203.0.113.20", 0)),
                                                           (2, 1, 6, "", ("203.0.113.21", 0))])
    assert S.pin_base_url("https://api.bank.test")[1] == ("api.bank.test", "203.0.113.20")         # first allowed
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", ("203.0.113.20", 0)),
                                                           (2, 1, 6, "", ("169.254.169.254", 0))])
    with pytest.raises(S.CatalogueError):
        S.pin_base_url("https://api.bank.test")                    # every address must pass, not just the first
    pin = ("api.bank.test", "203.0.113.10")
    assert S.pinned("https://api.bank.test:8443/v2/me?x=1", pin) == (
        "https://203.0.113.10:8443/v2/me?x=1", {"Host": "api.bank.test:8443"}, {"sni_hostname": "api.bank.test"})
    assert S.pinned("https://api.bank.test/v2", ("api.bank.test", "2001:db8::5"))[0] == "https://[2001:db8::5]/v2"
    assert S.pinned("https://other.test/x", pin) == ("https://other.test/x", {}, {})
    assert S.pinned("https://api.bank.test/x", None) == ("https://api.bank.test/x", {}, {})


def test_every_tool_and_login_call_of_a_scan_goes_to_the_pinned_address(engine, db, monkeypatch):
    a = _api_with_users(db)
    hosts, pins = set(), set()
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None:
                        pins.add(pin) or (200 if headers else 401, ""))
    job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="https://api.bank.test/v2", lane="api",
                         find_mcp="api-lane", find_tool="api-lane:medium", status="queued")
    db.add(job)
    db.commit()

    def fake_run(lane, argv, *, add_hosts=(), **kw):
        monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", ("198.51.100.66", 0))])  # rebinds
        hosts.add(add_hosts)
        return {"stdout": ""}

    runner.run_api_scan(engine, job.id, container_run=fake_run)
    assert hosts == {("api.bank.test:203.0.113.10",)}
    assert pins == {("api.bank.test", "203.0.113.10")}            # the after-scan login check too


def test_the_engine_passes_the_pin_to_docker_as_add_host(monkeypatch):
    started = []

    class Proc:
        returncode, stdout, stderr = 0, "ok", ""
    monkeypatch.setattr(svc.subprocess, "run", lambda cmd, *a, **k: (started.append(" ".join(cmd)), Proc())[1])
    svc._lane_container_run("web", ["sh", "-c", "true"], timeout=5, phase="scan", subtype="api",
                            add_hosts=("api.bank.test:203.0.113.10",))
    runs = [c for c in started if "docker run" in c]
    assert runs and all("--add-host=api.bank.test:203.0.113.10" in c for c in runs)
    started.clear()
    svc._lane_container_run("web", ["sh", "-c", "true"], timeout=5, phase="scan")
    assert not any("--add-host" in c for c in started)             # every other caller: unchanged


@pytest.mark.parametrize("v2", [False, True])
def test_ref_parameters_are_resolved_for_the_required_check_and_the_action_cut(v2):
    where = "#/parameters/" if v2 else "#/components/parameters/"
    params = {"Q": {"name": "q", "in": "query", "required": True}, "Act": {"name": "Action", "in": "query"}}
    doc = {"paths": {
        "/accounts": {"get": {"parameters": [{"$ref": where + "Q"}]}},             # required behind a $ref
        "/items": {"get": {"parameters": [{"$ref": where + "Act"}]}},              # ?action= behind a $ref
        "/status": {"get": {}}},
        **({"swagger": "2.0", "parameters": params} if v2 else {"openapi": "3.0.3", "components": {"parameters": params}})}
    from grc.modules.api_security import spec_parser as SP
    cut, left = SP.read_only_cut(doc)
    assert "/items" not in cut and left == ["GET /items"]
    assert runner._login_path(doc) == "/status"                                 # not /accounts: q is required
    assert [p["name"] for p in SP.params_of(doc, doc["paths"]["/accounts"], doc["paths"]["/accounts"]["get"])] == ["q"]


@pytest.mark.parametrize("ip", ["168.63.129.16", "192.0.0.192", "100.100.100.200", "169.254.169.254",
                                "64:ff9b::7f00:1", "2002:7f00:1::", "::ffff:127.0.0.1", "127.0.0.2", "198.51.100.7"])
def test_the_api_address_rule_is_the_connectors_rule_plus_loopback_and_this_server(monkeypatch, ip):
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", (ip, 0))])
    with pytest.raises(S.CatalogueError):
        S.check_base_url("https://api.bank.test")


def test_private_bank_addresses_stay_allowed(monkeypatch):
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", ("10.20.30.40", 0))])
    assert S.check_base_url("https://api.bank.test/") == "https://api.bank.test"


def test_one_looks_like_an_api_vocabulary_is_shared_by_the_probe_ffuf_and_the_estate_overview():
    from grc.modules.api_security import spec_parser as SP
    from grc.modules.estate_overview import service as E
    assert S.PROBE_PATHS is SP.SPEC_PATHS and E._API_LABEL is SP.API_HOST_LABEL
    assert all(X._SENSITIVE_PATH.search(w) for w in SP.API_PATH_WORDS)
    assert X._SENSITIVE_PATH.search("/v3/api-docs") and not X._SENSITIVE_PATH.search("/v2/accounts")
    assert SP.API_HOST_LABEL.match("api-2") and not SP.API_HOST_LABEL.match("rapid")


def test_ipv4_is_pinned_when_the_host_has_both_and_ipv6_only_is_bracketed_for_docker(monkeypatch):
    both = [(10, 1, 6, "", ("2001:db8::7", 0, 0, 0)), (2, 1, 6, "", ("203.0.113.30", 0))]
    monkeypatch.setattr(S, "_resolve", lambda host, port: both)
    pin = S.pin_base_url("https://api.bank.test")[1]
    assert pin == ("api.bank.test", "203.0.113.30") and S.add_host_arg(pin) == "api.bank.test:203.0.113.30"
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(10, 1, 6, "", ("2001:db8::7", 0, 0, 0))])   # AAAA only
    pin = S.pin_base_url("https://api.bank.test")[1]
    assert S.add_host_arg(pin) == "api.bank.test:[2001:db8::7]"


@pytest.mark.parametrize("kind", ["openapi", "graphql"])
def test_no_api_tool_argv_carries_a_resolver_flag_that_would_bypass_the_pinned_hosts_entry(kind):
    import re
    import types
    from grc.crypto import encrypt_secret
    doc = json.dumps(OPENAPI) if kind == "openapi" else _DVGA_SDL
    spec = types.SimpleNamespace(spec_format="openapi3" if kind == "openapi" else "graphql", document=doc,
                                 auth_header="Authorization", auth_scheme="bearer", auth_secret_encrypted=encrypt_secret("t"))
    pd_flag = re.compile(r"(?:^|\s)(-r|-resolvers?|-sr|-system-resolvers?)(?=\s|=|$)")
    seen = 0
    for test_api in (False, True):
        asset = types.SimpleNamespace(platform_properties={"base_url": "https://api.bank.test/v2", "test_environment": test_api})
        for depth in ("basic", "medium", "deep", "super"):
            ctx, _, _ = runner.build_scan_inputs(asset, spec, [], depth)
            with T.bind(ctx):
                for t in T.API_SCAN_TOOLS:
                    sent = " ".join(t["argv"]("t", "u"))
                    assert not re.search(r"(?i)resolver|--?dns\b|nameserver", sent), t["name"]
                    for cmd in re.findall(r"\b(?:nuclei|httpx)\s[^;|&]*", sent):     # projectdiscovery tools
                        seen += 1
                        assert not pd_flag.search(cmd), (t["name"], cmd)
    assert seen or kind == "graphql"


def test_a_nul_in_any_tool_text_is_stripped_before_the_finding_is_written(engine, db):
    assert runner.clean_text("a\x00b\x1b[0m\tc\r\n") == "ab[0m\tc\r\n" and runner.clean_text(5) == 5
    a = _api_with_users(db)
    cats = json.dumps({"fuzzer": "TrailingNullFuzzer", "path": "/users/v1/{username}", "httpMethod": "GET",
                       "result": "error", "responseCode": 500, "resultReason": "Unexpected 500\u0000",
                       "scenario": "Current path: /users/v1/name1\u0000", "url": "https://api.bank.test/v2/users/v1/x\u0000",
                       "resultDetails": "boom\u0000\u0007"})
    assert "\x00" in json.loads(cats)["scenario"]                         # a real NUL after json load
    job = PentestScanJob(tenant_id=TID, asset_id=a.id, target="https://api.bank.test/v2", lane="api",
                         find_mcp="api-lane", find_tool="api-lane:medium", status="queued")
    db.add(job)
    db.commit()
    runner.run_api_scan(engine, job.id, container_run=lambda lane, argv, **kw:
                        {"stdout": cats, "rc": 0} if "command -v cats" in argv[-1] else {"stdout": ""})
    db.expire_all()
    assert db.get(PentestScanJob, job.id).status == "done"
    v = db.query(Vulnerability).filter(Vulnerability.source == "ai-pentest:api-cats").one()
    for col in ("title", "description", "evidence", "affected_url", "vuln_id"):
        assert "\x00" not in (getattr(v, col) or "") and "\x07" not in (getattr(v, col) or ""), col
    assert "Current path: /users/v1/name1" in v.evidence


def test_a_scan_that_raises_leaves_no_running_job_and_no_queue_mark(engine, db, monkeypatch):
    from grc.modules.api_security import scheduling as SC
    a = _api_with_users(db)
    assert SC.enqueue(db, TID, [a.id], "medium")["queued"] == [a.id]
    started = SC.dispatch(engine, TID, lambda job_id: None)

    def boom(*args, **kw):          # a mark set while the scan runs, then the scan dies
        s = runner.sessionmaker(bind=engine)()
        x = s.get(ITAsset, a.id)
        x.platform_properties = {**x.platform_properties, "scan_queued_at": "2026-12-22T00:00:00"}
        s.commit()
        s.close()
        raise RuntimeError("tool crashed")

    monkeypatch.setattr(runner, "build_scan_inputs", boom)
    runner.run_api_scan(engine, started[0])
    db.expire_all()
    assert db.get(PentestScanJob, started[0]).status == "failed"
    assert "scan_queued_at" not in db.get(ITAsset, a.id).platform_properties
    assert SC.enqueue(db, TID, [a.id], "medium")["queued"] == [a.id]           # queued again at once


def test_release_fails_a_job_the_scan_left_running_and_leaves_a_finished_one_alone(engine, db):
    from grc.modules.api_security import scheduling as SC
    a = _api_with_users(db)
    stuck = PentestScanJob(tenant_id=TID, asset_id=a.id, target="t", lane="api", find_mcp="api-lane", status="running")
    ok = PentestScanJob(tenant_id=TID, asset_id=a.id, target="t", lane="api", find_mcp="api-lane", status="done")
    db.add_all([stuck, ok])
    db.commit()
    SC.release(engine, stuck.id)
    SC.release(engine, ok.id)
    db.expire_all()
    assert db.get(PentestScanJob, stuck.id).status == "failed" and db.get(PentestScanJob, ok.id).status == "done"


def test_a_failed_write_stores_no_partial_findings_and_closes_nothing(engine, db, monkeypatch):
    a = _api_with_users(db)
    _scan(engine, db, a, "medium", _found("gone", "still"))
    before = db.query(Vulnerability).count()
    def half_then_fail(d, tid, aid, rows):     # one row staged, then the database refuses the write
        for r in rows[:1]:
            svc._upsert_vuln(d, tid, r["vid"], r["fields"])
        raise ValueError("A string literal cannot contain NUL (0x00) characters.")

    monkeypatch.setattr(svc, "_write_rows", half_then_fail)
    v = _scan(engine, db, a, "medium", _found("still", "new1", "new2"))
    assert v["gone"].status == "open" and db.query(Vulnerability).count() == before
    job = db.query(PentestScanJob).order_by(PentestScanJob.id.desc()).first()
    assert job.status == "failed" and "NUL" in job.error
