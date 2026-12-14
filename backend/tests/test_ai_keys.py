"""AI keys on PCs: store_sightings (full-set replace, gone, matching to a provider account's key fingerprint, strict
validation that refuses a raw key), the agent push's auth, the key_fp backfill, and the provider usage pull against
httpx.MockTransport (OpenAI Admin API, Anthropic Admin API). No network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-ai-keys-throwaway")

import hashlib
import json
import logging
from datetime import datetime
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.ai_gateway.customer.models import AiGatewayRequest
from grc.models import AuditLog, GRCUser, ITAsset, Permission, Role, RolePermission, Tenant, UserRole, get_db
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.modules.ai_keys import schema, usage, views
from grc.modules.ai_keys.models import AiKeySighting, AiKeyUsageDay
from grc.modules.ai_keys.service import InvalidSightings, fingerprint, store_sightings
from grc.modules.ai_models.models import AiModelConnection
from grc.modules.ai_observability.models import AiObsNetUsage
from grc.routers import agents_router as ar

# not real keys. An unregistered key ending like a placeholder (1234, abcd, qrst ...) is listed as an example, so
# the unregistered ones here end random-looking
BANK_KEY = "sk-proj-made-up-0123456789abcdefWXYZ"
PERSONAL_KEY = "sk-ant-api03-made-up-personal-9876hPq7"
NOW = datetime(2026, 12, 14, 10, 0, 0)


def fp(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def item(key=BANK_KEY, where="OPENAI_API_KEY", kind="env", provider="openai", **kw):
    return {"provider": provider, "fp": fp(key), "hint": key[-4:], "kind": kind, "where": where, "scope": "user",
            "user": "alice", "app": "shell profile", **kw}


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Role, UserRole, Permission, RolePermission, AuditLog, AiModelConnection, ITAsset,
              AiKeySighting, AiKeyUsageDay, ComplianceAgent, AiObsNetUsage, AiGatewayRequest):
        m.__table__.create(engine, checkfirst=True)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a", primary_contact_email="a@bank.local", settings={}))
    s.add_all([ITAsset(id=10, tenant_id=1, name="PC-ALICE", host_name="PC-ALICE", asset_type="infrastructure"),
               ITAsset(id=11, tenant_id=1, name="PC-BOB", host_name="PC-BOB", asset_type="infrastructure")])
    c = AiModelConnection(id=5, tenant_id=1, name="OpenAI prod", provider="openai", base_url="https://api.openai.com/v1")
    c.seal(BANK_KEY)
    s.add(c)
    s.commit()
    yield s
    s.close()


def test_fingerprint_matches_the_contract():
    assert fingerprint(f'  "{BANK_KEY}"\n') == fp(BANK_KEY)
    assert len(fingerprint(BANK_KEY)) == 32


def test_saving_a_key_fingerprints_it(db):
    c = db.get(AiModelConnection, 5)
    assert c.key_fp == fp(BANK_KEY) and BANK_KEY not in json.dumps(views.account(db, 1, c))
    c.seal(None)
    assert c.key_fp is None


def test_full_set_replace_marks_gone_and_matches_the_bank_key(db):
    out = store_sightings(db, 1, 10, [item(), item(PERSONAL_KEY, "~/.anthropic/key", "file", "anthropic")], "agent", NOW)
    assert out == {"stored": 2, "gone": 0, "matched": 1}
    out = store_sightings(db, 1, 10, [item()], "agent", NOW)
    assert out == {"stored": 1, "gone": 1, "matched": 1}
    gone = db.query(AiKeySighting).filter(AiKeySighting.where == "~/.anthropic/key").one()
    assert gone.gone_at is not None                                   # kept, not deleted
    # another origin's push never marks the agent's places gone
    assert store_sightings(db, 1, 10, [], "agentless", NOW)["gone"] == 0
    # seen again: current again
    store_sightings(db, 1, 10, [item(), item(PERSONAL_KEY, "~/.anthropic/key", "file", "anthropic")], "agent", NOW)
    db.refresh(gone)
    assert gone.gone_at is None and db.query(AiKeySighting).count() == 2


def test_views_split_bank_and_other_keys(db):
    store_sightings(db, 1, 10, [item(), item(PERSONAL_KEY, "~/.anthropic/key", "file", "anthropic")], "agent", NOW)
    store_sightings(db, 1, 11, [item(where="~/.codex/auth.json", kind="file", app="Codex")], "agentless", NOW)
    v = views.sightings(db, 1)
    assert v["summary"] == {"bank_keys": {"keys": 1, "pcs": 2}, "other_keys": {"keys": 1, "pcs": 1}}
    bank = v["groups"][0]
    assert bank["bank"] and bank["account"]["name"] == "OpenAI prod" and bank["hint"] == "WXYZ"
    assert {p["host_name"] for p in bank["places"]} == {"PC-ALICE", "PC-BOB"}
    now = datetime.utcnow()
    db.add(AiObsNetUsage(tenant_id=1, host_asset_id=11, day=now.date(), service="openai", user_name="bob",
                         process="python.exe", origin="agent", first_seen=now, last_seen=now, minutes=3))
    db.commit()
    acc = views.account(db, 1, db.get(AiModelConnection, 5))
    assert acc["holders"]["pcs"] == 2 and acc["usage"]["supported"] is True
    assert acc["direct"]["pcs"] == 1 and acc["direct"]["rows"][0]["host_name"] == "PC-BOB"


def _net(host, service, process, user="bob", minutes=3, conns=4, at=None):
    at = at or datetime.utcnow()
    return AiObsNetUsage(tenant_id=1, host_asset_id=host, day=at.date(), service=service, user_name=user, process=process,
                         origin="agent", first_seen=at, last_seen=at, minutes=minutes, connections=conns)


def test_each_key_carries_what_caiva_knows_of_its_use(db):
    """Registered key: provider report + gateway calls through its account + holders' direct traffic. Other key: only
    the holders' direct traffic to its provider (any key), never another PC's or another provider's."""
    store_sightings(db, 1, 10, [item(), item(PERSONAL_KEY, "~/.anthropic/key", "file", "anthropic")], "agent", NOW)
    store_sightings(db, 1, 11, [item(where="~/.codex/auth.json", kind="file", app="Codex")], "agentless", NOW)
    db.add(ITAsset(id=12, tenant_id=1, name="PC-CAROL", host_name="PC-CAROL", asset_type="infrastructure"))
    now = datetime.utcnow()
    db.add_all([_net(11, "openai", "python.exe"), _net(10, "openai", "chrome.exe", user="alice"),
                _net(10, "anthropic", "node.exe", user="alice", minutes=7),
                _net(12, "anthropic", "node.exe", user="carol"),          # holds no key: never shown
                AiKeyUsageDay(tenant_id=1, connection_id=5, day=now.date(), kind="usage", is_account_key=1,
                              requests=9, input_tokens=100, output_tokens=50),
                AiKeyUsageDay(tenant_id=1, connection_id=5, day=now.date(), kind="usage", is_account_key=0,
                              requests=1, input_tokens=10, output_tokens=0),
                AiGatewayRequest(tenant_id=1, request_id="r1", created_at=now, endpoint="chat", connection_id=5,
                                 status_code=200, outcome="ok", tokens_in=20, tokens_out=5, cost_usd=0.01)])
    db.commit()
    groups = {g["provider"]: g for g in views.sightings(db, 1)["groups"]}
    bank, other = groups["openai"], groups["anthropic"]

    report = bank["use"]["provider_report"]
    assert report["supported"] and report["account_key_found"]
    assert report["this_key"] == {"requests": 9, "tokens": 150}
    assert report["account"]["requests"] == 10 and report["account"]["tokens"] == 160
    assert bank["use"]["gateway"]["calls"] == 1 and bank["use"]["gateway"]["tokens"] == 25
    direct = {(r["host_name"], r["process"]): r for r in bank["use"]["direct"]["rows"]}
    assert set(direct) == {("PC-BOB", "python.exe"), ("PC-ALICE", "chrome.exe")}
    assert direct[("PC-ALICE", "chrome.exe")]["browser_or_chat_app"] is True
    assert direct[("PC-BOB", "python.exe")]["browser_or_chat_app"] is False and direct[("PC-BOB", "python.exe")]["connections"] == 4

    assert other["bank"] is False and other["use"]["provider_report"] is None and other["use"]["gateway"] is None
    rows = other["use"]["direct"]["rows"]
    assert other["use"]["direct"]["service"] == "anthropic"
    assert [(r["host_name"], r["minutes"]) for r in rows] == [("PC-ALICE", 7)]
    # only the fingerprint and the last 4 characters ever leave: never a key
    text = json.dumps(views.sightings(db, 1))
    assert BANK_KEY not in text and PERSONAL_KEY not in text and BANK_KEY[-5:] not in text


def test_a_key_of_a_provider_with_no_network_service_has_no_direct_block(db):
    store_sightings(db, 1, 10, [item("sk-other-made-up-key-Lm4v", "OTHER_KEY", provider="other")], "agent", NOW)
    g = views.sightings(db, 1)["groups"][0]
    assert g["use"] == {"provider_report": None, "gateway": None, "direct": None}


def test_net_usage_says_since_when_each_pc_is_watched(db):
    from grc.modules.ai_observability.net_usage import usage
    early, late = datetime(2026, 12, 1, 8, 0), datetime(2026, 12, 10, 9, 30)
    db.add_all([_net(10, "openai", "python.exe", at=early), _net(10, "openai", "python.exe", at=late),
                _net(11, "anthropic", "node.exe", at=late)])
    db.commit()
    out = usage(db, 1, None, datetime(2026, 12, 12), datetime(2026, 12, 13))
    assert out["rows"] == []                                     # nothing in the range ...
    assert out["watching_since"].startswith("2026-12-01T08:00")  # ... but the watch is known to run since then
    assert [(w["host_name"], w["since"][:16]) for w in out["watch"]] == [("PC-ALICE", "2026-12-01T08:00"), ("PC-BOB", "2026-12-10T09:30")]
    one = usage(db, 1, 11, None, None)
    assert one["watching_since"].startswith("2026-12-10T09:30") and len(one["watch"]) == 1
    assert usage(db, 1, 99, None, None)["watching_since"] is None


@pytest.mark.parametrize("bad", [
    {"fp": BANK_KEY},                                   # the key itself as fp
    {"fp": fp(BANK_KEY).upper()},
    {"hint": BANK_KEY[-8:]},
    {"where": f"OPENAI_API_KEY={BANK_KEY}"},            # a key inside a text field
    {"app": "Mistral aB3dE5gH7jK9mN1pQ3rS5tU7vW9xY1zA"},
    {"secret": BANK_KEY},                               # an extra field carrying a key
    {"provider": "cohere"},
    {"kind": "registry"},
    {"where": "x" * 501},
])
def test_validation_refuses_a_raw_key_and_bad_fields(db, bad):
    with pytest.raises(InvalidSightings):
        store_sightings(db, 1, 10, [item(**bad) if "fp" not in bad else {**item(), **bad}], "agent", NOW)
    assert db.query(AiKeySighting).count() == 0


def test_validation_lets_hashes_and_guids_in_paths_pass(db):
    where = "~/AppData/Roaming/Code/User/workspaceStorage/0f1e2d3c4b5a69788796a5b4c3d2e1f0/state.json"
    assert store_sightings(db, 1, 10, [item(where=where, kind="file")], "agent", NOW)["stored"] == 1
    with pytest.raises(InvalidSightings):
        store_sightings(db, 1, 10, [item()] * 501, "agent", NOW)


def test_validation_lets_project_paths_with_key_like_words_pass(db):
    # the agent's sweep reports full paths: a key prefix inside a word is a folder name, not a key
    where = r"C:\liztek\task-manager-app\risk-assessment-tool\.env"
    assert store_sightings(db, 1, 10, [item(where=where, kind="file", scope="machine", user=None)], "agent", NOW)["stored"] == 1
    with pytest.raises(InvalidSightings):
        store_sightings(db, 1, 10, [item(where=r"C:\x\sk-proj-abcdefghijklmnop\.env", kind="file")], "agent", NOW)


def _agent_api(db):
    app = FastAPI()
    app.include_router(ar.router)
    app.dependency_overrides[get_db] = lambda: db
    db.add(ComplianceAgent(id=1, tenant_id=1, asset_id=10, status="active", api_token_hash=ar._hash("tok-1"),
                           hostname="PC-ALICE", agent_name="pc-alice"))
    db.commit()
    return TestClient(app)


def test_agent_push_needs_the_agent_token_and_stores_on_its_host(db):
    api = _agent_api(db)
    body = {"scanned_at": "2026-12-01T09:00:00Z", "items": [item()]}
    assert api.post("/agents/ai-keys", json=body).status_code == 401
    assert api.post("/agents/ai-keys", json=body, headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = api.post("/agents/ai-keys", json=body, headers={"Authorization": "Bearer tok-1"})
    assert r.status_code == 200 and r.json() == {"ok": True, "stored": 1, "gone": 0, "matched": 1}
    s = db.query(AiKeySighting).one()
    assert (s.host_asset_id, s.origin, s.last_seen) == (10, "agent", datetime(2026, 12, 1, 9, 0, 0))
    bad = api.post("/agents/ai-keys", json={"items": [{**item(), "where": BANK_KEY}]},
                   headers={"Authorization": "Bearer tok-1"})
    assert bad.status_code == 422 and BANK_KEY not in bad.text


def test_backfill_fills_key_fp_for_saved_keys(db):
    db.execute(text("UPDATE grc_ai_model_connections SET key_fp = NULL"))
    db.commit()
    assert schema.backfill(db.get_bind()) == 1
    db.expire_all()
    assert db.get(AiModelConnection, 5).key_fp == fp(BANK_KEY)


# ─── provider usage pull (httpx.MockTransport) ──────────────────────────────

OPENAI_PAGES = {
    "/v1/organization/projects": {"object": "list", "data": [{"id": "proj_1", "name": "Retail"}], "has_more": False},
    "/v1/organization/projects/proj_1/api_keys": {"object": "list", "data": [
        {"id": "key_bank", "name": "prod", "redacted_value": "sk-proj-abc...WXYZ"},
        {"id": "key_other", "name": "dev", "redacted_value": "sk-proj-def...ABCD"}], "has_more": False},
    "/v1/organization/usage/completions": {"object": "page", "data": [
        {"object": "bucket", "start_time": 1797206400, "end_time": 1797292800, "results": [
            {"object": "organization.usage.completions.result", "input_tokens": 1000, "output_tokens": 200,
             "input_cached_tokens": 100, "num_model_requests": 7, "project_id": "proj_1", "user_id": "user_9",
             "api_key_id": "key_bank", "model": "gpt-4o-mini-2024-07-18"}]}], "has_more": False, "next_page": None},
    "/v1/organization/costs": {"object": "page", "data": [
        {"object": "bucket", "start_time": 1797206400, "end_time": 1797292800, "results": [
            {"object": "organization.costs.result", "amount": {"value": 0.42, "currency": "usd"},
             "line_item": "gpt-4o-mini, input", "project_id": "proj_1", "api_key_id": "key_bank"}]}],
        "has_more": False, "next_page": None},
}
ANTHROPIC_PAGES = {
    "/v1/organizations/api_keys": {"data": [{"id": "apikey_1", "name": "bank", "partial_key_hint": "sk-ant-api03-R2D...hPq7",
                                             "status": "active"}], "has_more": False, "first_id": "apikey_1", "last_id": "apikey_1"},
    "/v1/organizations/usage_report/messages": {"data": [{"starting_at": "2026-12-13T00:00:00Z",
                                                          "ending_at": "2026-12-14T00:00:00Z", "results": [
        {"uncached_input_tokens": 500, "cache_creation": {"ephemeral_1h_input_tokens": 10, "ephemeral_5m_input_tokens": 20},
         "cache_read_input_tokens": 70, "output_tokens": 300, "server_tool_use": {"web_search_requests": 0},
         "api_key_id": "apikey_1", "workspace_id": None, "model": "claude-sonnet-4-20250514"}]}],
        "has_more": False, "next_page": None},
    "/v1/organizations/cost_report": {"data": [{"starting_at": "2026-12-13T00:00:00Z", "ending_at": "2026-12-14T00:00:00Z",
                                                "results": [{"amount": "123.45", "currency": "USD", "workspace_id": None,
                                                             "description": "Claude Sonnet 4 Usage - Input Tokens"}]}],
                                       "has_more": False, "next_page": None},
}


@pytest.fixture
def provider(monkeypatch):
    seen = []

    def make(pages, status=200):
        def handle(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if status != 200:
                return httpx.Response(status, json={"error": {"message": f"bad key {USAGE_KEY}"}})
            return httpx.Response(200, json=pages[request.url.path])
        monkeypatch.setattr(usage, "_client", lambda t: httpx.Client(transport=httpx.MockTransport(handle)))
        return seen
    return make


USAGE_KEY = "sk-admin-made-up-usage-key-0000"


def test_openai_pull_reads_usage_cost_and_finds_the_account_key(db, provider, caplog):
    seen = provider(OPENAI_PAGES)
    c = db.get(AiModelConnection, 5)
    c.watch_usage = True
    c.seal_usage(USAGE_KEY)
    db.commit()
    with caplog.at_level(logging.DEBUG):
        out = usage.pull(db, c, now=NOW)
    assert out["ok"] and out["rows"] == 2
    q = dict(parse_qsl(urlsplit(str(seen[2].url)).query))
    assert seen[2].url.path == "/v1/organization/usage/completions" and q["bucket_width"] == "1d"
    assert ("group_by", "api_key_id") in parse_qsl(urlsplit(str(seen[2].url)).query)
    assert seen[2].headers["authorization"] == f"Bearer {USAGE_KEY}"
    u = views.account(db, 1, c)["usage"]
    assert u["account_key_found"] and u["total_cost_usd"] == 0.42 and u["total_tokens"] == 1200
    assert u["by_user"][0]["key"] == "user_9" and u["by_key"][0]["account_key"] is True
    assert USAGE_KEY not in caplog.text and USAGE_KEY not in json.dumps(views.account(db, 1, c))
    usage.pull(db, c, now=NOW)                                       # a re-pull replaces, never double-counts
    assert db.query(AiKeyUsageDay).count() == 2


def test_anthropic_pull_counts_cache_tokens_and_cents(db, provider):
    seen = provider(ANTHROPIC_PAGES)
    c = AiModelConnection(id=6, tenant_id=1, name="Claude", provider="anthropic", base_url="https://api.anthropic.com",
                          watch_usage=True)
    c.seal(PERSONAL_KEY)
    c.seal_usage(USAGE_KEY)
    db.add(c)
    db.commit()
    assert usage.pull(db, c, now=NOW)["ok"]
    assert seen[0].headers["x-api-key"] == USAGE_KEY and "anthropic-version" in seen[0].headers
    assert ("group_by[]", "api_key_id") in parse_qsl(urlsplit(str(seen[1].url)).query)
    u = views.account(db, 1, c)["usage"]
    assert u["total_tokens"] == 600 + 300 and u["total_cost_usd"] == 1.2345 and u["account_key_found"]
    assert u["by_project"][0]["key"] == "default workspace"


def test_a_refused_usage_key_is_kept_as_a_safe_error(db, provider):
    provider(OPENAI_PAGES, status=401)
    c = db.get(AiModelConnection, 5)
    c.seal_usage(USAGE_KEY)
    out = usage.pull(db, c, now=NOW)
    assert not out["ok"] and "admin key" in out["message"] and USAGE_KEY not in out["message"]
    assert c.usage_error == out["message"]


def test_azure_says_azure_monitor_is_not_connected(db):
    c = AiModelConnection(id=7, tenant_id=1, name="Azure", provider="azure_openai",
                          base_url="https://x.openai.azure.com")
    assert usage.pull(db, c)["message"] == usage.AZURE_NOTE


def test_same_key_compares_the_shown_tail():
    assert usage.same_key("WXYZ", "sk-proj-abc...WXYZ") and usage.same_key("WXYZ", "sk-abc...XYZ")
    assert not usage.same_key("WXYZ", "sk-abc...ABCD") and not usage.same_key(None, "sk-abc...XYZ")
    assert not usage.same_key("WXYZ", "hidden")


def test_watch_api_seals_the_usage_key_and_never_answers_it(db):
    from grc.modules.ai_keys import router as keys_router
    from grc.routers.admin_router import get_current_tenant_user, get_tenant_db
    db.add(GRCUser(id=1, username="admin", email="a@bank.local"))
    db.commit()
    app = FastAPI()
    app.include_router(keys_router.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_tenant_user] = lambda: db.get(GRCUser, 1)
    api = TestClient(app)
    r = api.put("/ai-keys/accounts/5/watch", json={"watch_usage": True, "usage_key": USAGE_KEY})
    assert r.status_code == 200 and r.json()["watch_usage"] and r.json()["usage_key_set"]
    assert USAGE_KEY not in r.text and USAGE_KEY not in json.dumps([a.__dict__ for a in db.query(AuditLog)], default=str)
    assert db.get(AiModelConnection, 5).usage_secret() == USAGE_KEY
    assert api.get("/ai-keys/sightings").json()["summary"]["bank_keys"] == {"keys": 0, "pcs": 0}
    assert api.get("/ai-keys/accounts/99").status_code == 404


def test_keys_found_only_in_test_code_or_ending_like_a_placeholder_are_examples():
    from grc.modules.ai_keys.views import looks_like_example
    # every place is test code
    assert looks_like_example("pcKD", [r"C:\avacom\avacomm\tests\test_ai_settings.py"])
    assert looks_like_example("a1B2", ["/home/u/app/backend/test_endpoint.py", "/home/u/app/src/foo.spec.ts"])
    # ends like a placeholder, wherever it sits
    assert looks_like_example("3456", ["/home/u/app/.env"])
    assert looks_like_example("only", ["~/notes.txt"])
    assert looks_like_example("xxxx", ["~/.bashrc"])
    # a real-looking key in a settings file is kept, even when another copy sits in a test folder
    assert not looks_like_example("pcKD", [r"C:\Sellbird\compliverse\.env"])
    assert not looks_like_example("hPAA", ["/srv/app/.env", "/srv/app/tests/test_x.py"])
    assert not looks_like_example("hPAA", ["/home/u/contest/app.py"])


def test_caivas_own_server_key_on_a_pc_is_named_1a_and_a_customer_key_1b(db, monkeypatch):
    server_key = "sk-proj-made-up-caiva-server-key-r8Tz"       # not a real key
    db.add(AiModelConnection(id=7, tenant_id=1, name="CAIVA AI", provider="openai", base_url="https://api.openai.com/v1",
                             source="caiva"))
    db.commit()
    store_sightings(db, 1, 10, [item(), item(server_key, "~/app/.env", "file")], "agent", NOW)

    monkeypatch.delenv("AI_INTEGRATIONS_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    by_hint = {g["hint"]: g for g in views.sightings(db, 1)["groups"]}
    assert by_hint["r8Tz"]["account"] is None                     # no server key set: just "Not in CAIVA"
    assert by_hint["WXYZ"]["account"]["kind"] == "own"

    monkeypatch.setenv("AI_INTEGRATIONS_OPENAI_API_KEY", server_key)
    by_hint = {g["hint"]: g for g in views.sightings(db, 1)["groups"]}
    assert by_hint["r8Tz"]["account"] == {"id": 7, "name": "CAIVA AI", "provider": "openai", "kind": "caiva"}
    assert by_hint["WXYZ"]["account"] == {"id": 5, "name": "OpenAI prod", "provider": "openai", "kind": "own"}
    assert server_key not in json.dumps(views.sightings(db, 1))
