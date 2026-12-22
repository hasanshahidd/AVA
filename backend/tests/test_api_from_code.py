"""API list from the code: routes per framework, outbound calls + API10 signs, committed specs, the catalogue merge,
shadow / documented-but-not-in-code findings, closing what a re-read no longer sees, no secret value stored, and
the after-repo-scan hook. Fixture repo: tests/fixtures/api_code_repo (one file per framework). No network, no git."""
import ipaddress
import json
import os
import shutil

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AssetRelationship, AuditLog, Base, CredentialProfile, ITAsset, PentestRunAsset, PentestScanJob,
                        Vulnerability, VulnerabilityAssetLink)
from grc.modules.api_security import service as S
from grc.modules.api_security.code_discovery import catalogue as C, hook, reader
from grc.modules.api_security.code_discovery.extract import extract, key, to_template
from grc.modules.api_security.code_discovery.models import ApiCodeRead
from grc.modules.api_security.models import ApiSpec, ApiTestUser

TID = 1
REPO = os.path.join(os.path.dirname(__file__), "fixtures", "api_code_repo")
SECRETS = ("fake_payment_key_not_real_0000", "hunter2pass", "token=abc123")


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", ("203.0.113.10", 0))])
    monkeypatch.setattr(S, "_own_addresses", lambda: {ipaddress.ip_address("198.51.100.7")})


@pytest.fixture(scope="module")
def read():
    return extract(REPO)


def _routes(result, framework):
    return {(r["method"], r["path"]): r for r in result["routes"] if r["framework"] == framework}


# ── inbound routes, one framework per case ───────────────────────────────────────────────────────

CASES = [
    ("spring", "GET", "/payments/v2/accounts", "isAuthenticated", ["page:query"]),
    ("spring", "POST", "/payments/v2/accounts/{id}/close", "hasRole('ADMIN')", ["id:path", "body:body"]),
    ("spring", "GET", "/payments/v2/accounts/internal/dump", "isAuthenticated", []),
    ("jax-rs", "GET", "/cards/{cardId}", 'RolesAllowed("customer")', ["cardId:path", "expand:query"]),
    ("jax-rs", "POST", "/cards/{cardId}/block", 'RolesAllowed("teller")', ["cardId:path"]),
    ("aspnet-core", "GET", "/api/Transfers/{id}", "Authorize", ["id:path", "currency:query"]),
    ("aspnet-core", "POST", "/api/Transfers", "AllowAnonymous", ["dto:body"]),
    ("aspnet-minimal", "GET", "/admin/users", "AdminPolicy", []),
    ("aspnet-minimal", "POST", "/webhooks/payment", None, []),
    ("express", "POST", "/api/loans", "requireAuth", []),
    ("express", "GET", "/api/users/{userId}", "authenticate", ["userId:path"]),
    ("express", "PUT", "/api/users/{userId}/limits", "authenticate", ["userId:path"]),
    ("nestjs", "DELETE", "/api/beneficiaries/{id}", "AuthGuard('jwt')", ["id:path"]),
    ("fastapi", "GET", "/api/v1/statements/{account_id}", "get_current_user", ["account_id:path", "month:query"]),
    ("fastapi", "GET", "/ping", None, []),
    ("flask", "DELETE", "/api/loans/{loan_id}", "login_required", ["loan_id:path"]),
    ("flask", "GET", "/public/branches", None, []),
    ("django-rest-framework", "PATCH", "/api/payments/{pk}", "IsAuthenticated", ["pk:path"]),
    ("django-rest-framework", "POST", "/api/payments/{pk}/refund", "IsAuthenticated", ["pk:path"]),
    ("django", "GET", "/health", None, []),
    ("gin", "GET", "/v1/fx/quotes/{pair}", "AuthRequired", ["pair:path"]),
    ("net/http", "GET", "/metrics/{name}", None, ["name:path"]),
    ("laravel", "PATCH", "/api/v1/mandates/{id}", "auth:sanctum", ["id:path"]),
    ("laravel", "POST", "/api/v1/mandates/{id}/approve", "auth:sanctum", ["id:path"]),
    ("laravel", "GET", "/api/rates", None, []),
]


@pytest.mark.parametrize("framework,method,path,auth,params", CASES)
def test_route_found_with_auth_params_and_location(read, framework, method, path, auth, params):
    r = _routes(read[0], framework).get((method, path))
    assert r is not None, sorted(_routes(read[0], framework))
    assert (auth in (r["auth"] or "")) if auth else r["auth"] is None
    assert [f"{p['name']}:{p['in']}" for p in r["params"]] == params
    assert r["line"] > 0 and os.path.isfile(os.path.join(REPO, r["file"]))


def test_every_framework_seen_and_test_code_skipped(read):
    result = read[0]
    assert set(result["frameworks"]) >= {"spring", "jax-rs", "aspnet-core", "aspnet-minimal", "express", "nestjs",
                                         "fastapi", "flask", "django", "django-rest-framework", "gin", "net/http",
                                         "laravel"}
    assert not [r for r in result["routes"] if "only-in-tests" in r["path"]]
    assert result["app_names"] == ["payments-service"]


def test_placeholders_normalised():
    assert to_template("/a/<int:id>/b/:name/{x:int}/{opt?}") == "/a/{id}/b/{name}/{x}/{opt}"
    assert key("/users/{id}/") == key("/users/:userId") == "/users/{}"
    assert to_template(r"^api/(?P<pk>\d+)/$") == "/api/{pk}"


# ── specs in the repo ────────────────────────────────────────────────────────────────────────────

def test_committed_specs_parsed_and_broken_one_reported(read):
    specs = {s["file"]: s for s in read[0]["specs"]}
    ok = specs["docs/openapi.yaml"]
    assert ok["format"] == "openapi3" and ok["base_urls"] == ["https://payments.bank.test/payments"]
    assert len(ok["operations"]) == 4 and "docs/openapi.yaml" in read[1]
    bad = specs["docs/broken-swagger.yaml"]
    assert bad["error"] and bad["operations"] == [] and "docs/broken-swagger.yaml" not in read[1]


# ── outbound calls + API10 ───────────────────────────────────────────────────────────────────────

def _out(result, host):
    return [o for o in result["outbound"] if o["host"] == host]


def test_outbound_calls_hosts_clients_and_issues(read):
    r = read[0]
    assert _out(r, "kyc.partner-bank.example.co")[0]["client"] == "RestTemplate"
    assert _out(r, "swift-gateway.example-swift.net")[0]["client"] == "HttpClient"
    assert _out(r, "sms.example-sms.com")[0]["client"] == "laravel-http"
    assert set(_out(r, "legacy-switch.example-switch.com")[0]["issues"]) == {"plain-http", "no-timeout"}
    assert set(_out(r, "risk.example-risk.com")[0]["issues"]) == {"plain-http", "unsafe-sink"}   # has a timeout
    assert _out(r, "credit-bureau.example-bureau.com")[0]["issues"] == ["no-timeout"]
    assert set(_out(r, "branches.example-branch.com")[0]["issues"]) == {"no-timeout", "unsafe-sink"}
    assert _out(r, "settlement.example-clearing.com")[0]["issues"] == ["no-timeout"]          # Go DefaultClient
    assert set(_out(r, "ledger.example-ledger.com")[0]["issues"]) == {"no-timeout", "tls-verify-off"}
    cbs = _out(r, "cbs.internal:8080")[0]
    assert cbs["kind"] == "internal" and cbs["client"].startswith("config") and cbs["issues"] == ["plain-http"]
    assert _out(r, "api.fxrates.example-provider.io")[0]["kind"] == "third-party"
    tls = {(u["file"], u["line"]) for u in r["unsafe"]}
    assert {("dotnet/Program.cs", 4), ("go/main.go", 16), ("jaxrs/CardResource.java", 18),
            ("node/routes/users.js", 12), ("php/routes/api.php", 15), ("py/app/routers/statements.py", 12)} == tls


def test_secret_next_to_call_recorded_as_present_never_its_value(read):
    r = read[0]
    ledger = _out(r, "ledger.example-ledger.com")[0]
    assert ledger["secret_present"] and ledger["secret_line"] == 7          # API_KEY = "sk_live_..." it sends
    export = _out(r, "export.example-export.com")[0]
    assert export["secret_present"] and export["url"] == "https://export.example-export.com/jobs"
    rates = _out(r, "rates.example-rates.org")[0]
    assert not rates["secret_present"]          # ?apikey=${process.env.KEY}: from the environment, not hard-coded
    dumped = json.dumps(r)
    assert not [s for s in SECRETS if s in dumped]


# ── catalogue + register (SQLite) ────────────────────────────────────────────────────────────────

@pytest.fixture()
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng, tables=[ITAsset.__table__, ApiSpec.__table__, AssetRelationship.__table__,
                                          Vulnerability.__table__, VulnerabilityAssetLink.__table__,
                                          PentestScanJob.__table__, PentestRunAsset.__table__,
                                          CredentialProfile.__table__, AuditLog.__table__, ApiTestUser.__table__,
                                          ApiCodeRead.__table__])
    return eng


@pytest.fixture()
def db(engine):
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()


PAYMENTS_SPEC = {
    "openapi": "3.0.3", "info": {"title": "Payments", "version": "2"},
    "servers": [{"url": "https://payments.bank.test/payments"}],
    "paths": {"/v2/accounts": {"get": {"responses": {"200": {"description": "ok"}}}},
              "/v2/accounts/{id}": {"get": {"responses": {"200": {"description": "ok"}}}},
              "/v2/accounts/{id}/close": {"post": {"responses": {"200": {"description": "ok"}}}},
              "/v2/accounts/{id}/statements": {"get": {"responses": {"200": {"description": "ok"}}}}},
}


def _repo(db, url="https://github.com/bank/payments-service.git"):
    a = ITAsset(tenant_id=TID, name="payments-service", asset_type="repository", host_name=url)
    db.add(a)
    db.commit()
    return a


def _run(engine, repo_id, path=REPO, **kw):
    cleaned = []
    out = reader.run_read(engine, TID, repo_id, clone=lambda url, cred: path, cleanup=cleaned.append, **kw)
    assert cleaned == [path]          # the checkout is always handed back for removal
    return out


def _findings(db, asset_id):
    return (db.query(Vulnerability).join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
            .filter(VulnerabilityAssetLink.asset_id == asset_id).all())


def test_code_routes_join_the_existing_api_and_shadow_routes_are_flagged(engine, db):
    api = S.create_api(db, TID, text=json.dumps(PAYMENTS_SPEC), filename="payments.json")
    repo = _repo(db)
    counts = _run(engine, repo.id)
    assert counts and counts["apis"] == 1
    assert db.query(ITAsset).filter_by(asset_type="api").count() == 1       # the repo's spec matched, nothing new
    row = db.query(ApiCodeRead).filter_by(asset_id=repo.id).one()
    assert row.status == "done" and row.trigger == "manual"
    routes = {(r["method"], r["path"]): r for r in json.loads(row.result)["routes"]}
    for k in [("GET", "/payments/v2/accounts"), ("GET", "/payments/v2/accounts/{id}"),
              ("POST", "/payments/v2/accounts/{id}/close")]:
        assert routes[k]["documented"] and routes[k]["api_asset_id"] == api.id
    shadow = routes[("GET", "/payments/v2/accounts/debug/dump")]
    assert not shadow["documented"] and shadow["api_asset_id"] == api.id
    # another service of the monorepo, documented nowhere: repo-level, not pinned on the payments API
    assert routes[("POST", "/api/loans")]["api_asset_id"] is None
    on_api = {v.title: v for v in _findings(db, api.id)}
    dump = on_api["API route in code but in no spec or gateway: GET /payments/v2/accounts/debug/dump"]
    assert dump.severity == "medium" and dump.source == C.SOURCE and "AccountController.java:25" in dump.evidence
    assert "API9:2023" in dump.description
    missing = on_api["Documented API operations not found in code (1)"]
    assert missing.severity == "info" and "GET /v2/accounts/{id}/statements" in missing.evidence
    on_repo = {v.title: v for v in _findings(db, repo.id)}
    loose = next(v for t, v in on_repo.items() if t.startswith("API routes in code that no spec or gateway lists"))
    assert "POST /api/loans  (node/app.js:10)" in loose.evidence
    assert db.query(AssetRelationship).filter_by(source_asset_id=api.id, target_asset_id=repo.id,
                                                 relationship_type="runs_in").count() == 1


def test_nul_in_a_spec_and_in_a_code_route_is_saved_clean(engine, db, monkeypatch):
    """PostgreSQL refuses NUL in text: what a spec or a repo says is stored without NUL / control characters."""
    spec = {**PAYMENTS_SPEC, "info": {"title": "Pay\u0000ments", "version": "2"},
            "paths": {**PAYMENTS_SPEC["paths"],
                      "/v2/accounts": {"get": {"summary": "List\u0000 accounts", "responses": {}}}}}
    api = S.create_api(db, TID, text=json.dumps(spec), filename="payments.json")
    assert api.name == "Payments" and api.platform_properties["title"] == "Payments"
    doc = db.query(ApiSpec).filter_by(asset_id=api.id).one().document
    assert "List accounts" in doc and "\\u0000" not in doc and "\x00" not in doc
    from grc.modules.api_security.code_discovery import extract as X
    real = X.extract

    def with_nul(root):
        result, specs = real(root)
        shadow = next(r for r in result["routes"] if r["path"].endswith("/debug/dump"))
        shadow["path"] += "\x00\x01"
        return result, specs
    monkeypatch.setattr(X, "extract", with_nul)
    repo = _repo(db)
    assert _run(engine, repo.id)
    row = db.query(ApiCodeRead).filter_by(asset_id=repo.id).one()
    assert "\\u0000" not in row.result and "\\u0001" not in row.result and "/debug/dump" in row.result
    assert all("\x00" not in (v.title + (v.evidence or "")) for v in _findings(db, api.id))
    assert any(v.title.endswith("GET /payments/v2/accounts/debug/dump") for v in _findings(db, api.id))


def test_outbound_issues_become_api10_findings_on_the_repo(engine, db):
    repo = _repo(db)
    _run(engine, repo.id)
    by_title = {v.title: v for v in _findings(db, repo.id)}
    plain = by_title["Outbound API call over plain http (jaxrs/CardResource.java:17)"]
    assert plain.severity == "medium" and plain.cwe_id == "CWE-319" and "API10:2023" in plain.description
    assert plain.affected_url == "http://legacy-switch.example-switch.com/block"
    assert by_title["TLS certificate check switched off for outbound calls (go/main.go:16)"].severity == "high"
    assert by_title["Outbound API response used without validation (node/app.js:13)"].severity == "high"
    assert by_title["Outbound API call without a timeout (go/main.go:18)"].severity == "low"


def test_no_secret_value_stored_anywhere(engine, db):
    repo = _repo(db)
    _run(engine, repo.id)
    stored = json.dumps([db.query(ApiCodeRead).one().result] + [
        {c: getattr(v, c) for c in ("title", "evidence", "description", "affected_url", "affected_component")}
        for v in db.query(Vulnerability).all()], default=str)
    assert not [s for s in SECRETS if s in stored]


def test_spec_in_repo_not_in_catalogue_is_added_with_source_code(engine, db, tmp_path):
    os.makedirs(tmp_path / "svc")
    (tmp_path / "svc" / "openapi.json").write_text(json.dumps({**PAYMENTS_SPEC, "servers": [{"url": "https://cards.bank.test"}],
                                                               "paths": {"/cards": {"get": {"responses": {}}}}}))
    (tmp_path / "svc" / "app.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/cards')\ndef c():\n    pass\n\n"
                                             "@app.post('/cards/{id}/unblock')\ndef u(id: int):\n    pass\n")
    repo = _repo(db, "https://github.com/bank/cards.git")
    _run(engine, repo.id, path=str(tmp_path))
    api = db.query(ITAsset).filter_by(asset_type="api").one()
    assert api.platform_properties["base_url"] == "https://cards.bank.test"
    assert api.platform_properties["source"] == "code" and "svc/openapi.json" in api.platform_properties["source_url"]
    assert [v.title for v in _findings(db, api.id)] == ["API route in code but in no spec or gateway: POST /cards/{id}/unblock"]


def test_gateway_routes_count_as_documented_and_manual_link_is_kept(engine, db, tmp_path):
    api = ITAsset(tenant_id=TID, name="Loans (Kong)", asset_type="api", platform_kind="api",
                  platform_properties={"base_url": "https://gw.bank.test/loans", "gateway": "kong",
                                       "routes": [{"path": "/loans/api/loans", "methods": ["POST"], "auth_type": "jwt"}]})
    db.add(api)
    db.commit()
    shutil.copytree(os.path.join(REPO, "node"), tmp_path / "node")
    repo = _repo(db, "https://github.com/bank/loans.git")
    _run(engine, repo.id, path=str(tmp_path), api_asset_id=api.id)
    routes = {(r["method"], r["path"]): r for r in json.loads(db.query(ApiCodeRead).one().result)["routes"]}
    assert routes[("POST", "/api/loans")]["documented"]                       # gateway prefix /loans in front
    assert not routes[("GET", "/status")]["documented"] and routes[("GET", "/status")]["api_asset_id"] == api.id
    assert db.query(AssetRelationship).filter_by(relationship_type="runs_in").count() == 1
    db.expire_all()
    assert "Code" in db.get(ITAsset, api.id).platform_properties["found_by"]   # the API list shows the code as a source
    _run(engine, repo.id, path=str(tmp_path))                                  # no api_asset_id: the link stays
    assert json.loads(db.query(ApiCodeRead).one().result)["linked_apis"][0]["id"] == api.id


def test_reread_closes_what_the_code_no_longer_has_and_keeps_the_rest(engine, db, tmp_path):
    api = S.create_api(db, TID, text=json.dumps(PAYMENTS_SPEC), filename="payments.json")
    work = tmp_path / "repo"
    shutil.copytree(REPO, work)
    repo = _repo(db)
    _run(engine, repo.id, path=str(work))
    title = "API route in code but in no spec or gateway: GET /payments/v2/accounts/debug/dump"
    assert next(v for v in _findings(db, api.id) if v.title == title).status == "open"
    ctl = work / "java" / "src" / "main" / "java" / "bank" / "AccountController.java"
    ctl.write_text(ctl.read_text().replace('{"/debug/dump", "/internal/dump"}', '"/internal/dump"'))
    counts = _run(engine, repo.id, path=str(work))
    assert counts["closed"] == 1
    by = {v.title: v for v in _findings(db, api.id)}
    assert by[title].status == "auto_closed_fixed" and by[title].closed_by == "API_CODE_READ"
    assert by[title.replace("debug/dump", "internal/dump")].status == "open"


def test_failed_clone_is_recorded_and_closes_nothing(engine, db):
    repo = _repo(db)
    _run(engine, repo.id)
    open_before = sum(1 for v in db.query(Vulnerability).all() if v.status == "open")
    assert reader.run_read(engine, TID, repo.id, clone=lambda url, cred: None, cleanup=lambda p: None) is None
    row = db.query(ApiCodeRead).one()
    db.refresh(row)
    assert row.status == "failed" and "could not be cloned" in row.error
    assert sum(1 for v in db.query(Vulnerability).all() if v.status == "open") == open_before
    assert json.loads(row.result)["routes"]          # the last good read is still shown


def test_non_repo_asset_is_ignored(engine, db):
    web = ITAsset(tenant_id=TID, name="www", asset_type="web", host_name="www.bank.test")
    db.add(web)
    db.commit()
    assert reader.run_read(engine, TID, web.id, clone=lambda u, c: pytest.fail("no clone")) is None
    assert db.query(ApiCodeRead).count() == 0


def test_path_matching_rules():
    assert C.path_matches("/payments/v2/accounts/{id}", "/v2/accounts/{accountId}", "/payments")
    assert C.path_matches("/api/loans", "/loans/api/loans")                  # gateway prefix, 2+ segments
    assert not C.path_matches("/{id}", "/users/{id}")                         # one segment never suffix-matches
    assert not C.path_matches("/v2/accounts", "/v2/cards")


# ── after-repo-scan hook ─────────────────────────────────────────────────────────────────────────

def test_finished_repo_scan_starts_a_read_after_commit(db, monkeypatch):
    started = []
    monkeypatch.setattr(reader, "start_read", lambda eng, tid, aid, **kw: started.append((tid, aid, kw["trigger"])))
    job = PentestScanJob(tenant_id=TID, asset_id=7, lane="internal", status="running", stage="arsenal")
    api_job = PentestScanJob(tenant_id=TID, asset_id=8, lane="api", status="running", stage="api-zap")
    ra = PentestRunAsset(tenant_id=TID, run_id=1, asset_id=9, lane="repo", scan_status="scanning")
    db.add_all([job, api_job, ra])
    db.commit()
    assert started == []
    job.stage, api_job.stage, ra.scan_status = "done", "done", "scanned"
    db.flush()
    assert started == []                     # nothing before the commit
    db.commit()
    assert sorted(started) == [(TID, 7, "after-scan"), (TID, 9, "after-scan")]
    job.progress = 100
    db.commit()
    db.expire_all()
    job.stage, ra.scan_status = "done", "scanned"     # the engine writing "done" again on an expired object
    db.commit()
    assert len(started) == 2                 # once per finish, not per commit


def test_rolled_back_finish_starts_nothing(db, monkeypatch):
    started = []
    monkeypatch.setattr(reader, "start_read", lambda *a, **kw: started.append(a))
    job = PentestScanJob(tenant_id=TID, asset_id=7, lane="internal", status="running", stage="arsenal")
    db.add(job)
    db.commit()
    job.stage = "done"
    db.rollback()
    db.commit()
    assert started == [] and hook._DUE not in db.info


# ── endpoints ────────────────────────────────────────────────────────────────────────────────────

class _User:
    id, email = 42, "sec@bank.test"


def _request():
    from starlette.requests import Request
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [], "client": ("10.0.0.5", 1)})


@pytest.fixture()
def endpoints(monkeypatch):
    from grc.modules.api_security.code_discovery import router as CR
    monkeypatch.setattr(CR, "_tid", lambda db, user: TID)
    return CR


def test_manual_read_starts_once_audited_and_refuses_non_repos(engine, db, endpoints, monkeypatch):
    from fastapi import HTTPException
    started = []
    monkeypatch.setattr(reader, "start_read", lambda eng, tid, aid, **kw: started.append((aid, kw)) or True)
    repo = _repo(db)
    web = ITAsset(tenant_id=TID, name="www", asset_type="web", host_name="www.bank.test")
    db.add(web)
    db.commit()
    assert endpoints.read_repo(repo.id, _request(), None, db=db, user=_User()) == {"status": "running"}
    assert started == [(repo.id, {"trigger": "manual", "api_asset_id": None, "user_id": 42})]
    assert db.query(AuditLog).filter_by(action="api_security.code_read_started", resource_id=repo.id).count() == 1
    with pytest.raises(HTTPException) as e:
        endpoints.read_repo(web.id, _request(), None, db=db, user=_User())
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        endpoints.read_repo(repo.id, _request(), endpoints.ReadIn(api_asset_id=999), db=db, user=_User())
    assert e.value.status_code == 404
    db.add(ApiCodeRead(tenant_id=TID, asset_id=repo.id, status="running"))
    db.commit()
    assert endpoints.read_repo(repo.id, _request(), None, db=db, user=_User())["already_running"]
    assert len(started) == 1


def test_repo_views_and_api_operations_by_source(engine, db, endpoints):
    api = S.create_api(db, TID, text=json.dumps(PAYMENTS_SPEC), filename="payments.json")
    repo = _repo(db)
    _run(engine, repo.id)
    listed = endpoints.list_repos(db=db, user=_User())["repos"]
    assert [r["id"] for r in listed] == [repo.id]
    s = listed[0]["read"]
    assert s["status"] == "done" and s["routes"] > 40 and s["undocumented"] > 0 and s["outbound"] >= 13
    one = endpoints.get_repo(repo.id, db=db, user=_User())
    assert one["linked_apis"][0]["id"] == api.id and one["specs"] and one["unsafe"]
    ops = endpoints.api_operations(api.id, db=db, user=_User())
    doc = {(o["method"], o["path"]): o["in_code"] for o in ops["documented"]}
    assert doc[("GET", "/v2/accounts")] and not doc[("GET", "/v2/accounts/{id}/statements")]
    assert {(o["method"], o["path"]) for o in ops["code"]} >= {("GET", "/payments/v2/accounts/debug/dump")}
    assert all(o["source"] == "code" and o["repo"] == "payments-service" for o in ops["code"])


def test_client_spec_of_a_vendor_api_is_never_added_to_the_catalogue(engine, db, tmp_path):
    (tmp_path / "vendor-openapi.yaml").write_text(
        "openapi: 3.0.3\ninfo: {title: Card Network, version: '1'}\nservers: [{url: 'https://api.cardnetwork.test'}]\n"
        "paths:\n  /v1/authorisations:\n    post: {responses: {'200': {description: ok}}}\n")
    (tmp_path / "client.py").write_text("import requests\n\ndef auth():\n"
                                        "    return requests.post('https://api.cardnetwork.test/v1/authorisations', timeout=5)\n")
    repo = _repo(db, "https://github.com/bank/card-client.git")
    _run(engine, repo.id, path=str(tmp_path))
    assert db.query(ITAsset).filter_by(asset_type="api").count() == 0
    spec = json.loads(db.query(ApiCodeRead).one().result)["specs"][0]
    assert "not linked" in spec["catalogue"] and "api_asset_id" not in spec


def test_crafted_files_cannot_stall_the_read(tmp_path):
    import time
    near = "a" * 990
    bodies = {
        "long.py": "a" * 400_000 + "requests.get(\n",                      # one huge line: blanked
        "many.js": (near + "axios.get(\n") * 300,                           # many lines just under the cap
        "q.java": ('@GetMapping("' + "x" * 990 + "\n") * 300,               # unclosed strings
        "c.cs": ("[HttpGet(\"" + "{" * 980 + "\n") * 300,
        "r.php": ("Route::get('" + "/(" * 490 + "\n") * 300,
        "go.go": ('r.GET("' + "a" * 990 + "\n") * 300,
        "application.yml": ("url" * 330 + ": https://x\n") * 300,
        "nul.py": "from fastapi import FastAPI\napp = FastAPI()\n@app.get('/a\x00b')\ndef f():\n    pass\n",
    }
    for name, body in bodies.items():
        (tmp_path / name).write_text(body)
    t0 = time.monotonic()
    result, _ = extract(str(tmp_path))
    assert time.monotonic() - t0 < 30
    assert "\x00" not in json.dumps(result)
