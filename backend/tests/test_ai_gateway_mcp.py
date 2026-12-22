"""MCP gateway (gap 6): a test MCP server (tests/mcp_test_server.py) proxied end to end with a gateway key; servers
registered with their credential encrypted; per-key server and tool allow-list (new tools off until ticked);
tools/list answers the allowed tools only; refused servers and tools are refused without reaching the server, logged
and counted in the refused-call log; arguments and results pass the guardrails and are stored masked; JSON and SSE
answers; the tool-call log and its permissions; retention. Same sqlite tenants and fakes as test_ai_gateway_customer."""
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from grc.ai_gateway.customer import callers, mcp, mcp_router, stats
from grc.ai_gateway.customer.mcp_models import AiGatewayMcpCall, AiGatewayMcpServer
from grc.ai_gateway.customer.models import AiGatewayRefusal
from tests import mcp_test_server as fake
from tests.test_ai_gateway_callers import inventory
from tests.test_ai_gateway_customer import api, env, setup_gateway, use  # noqa: F401 - env: fixture

UPSTREAM = "https://mcp.example.test/mcp"
TOKEN = "upstream-token-1234"


@pytest.fixture
def mcp_env(env, monkeypatch):
    env["app"].include_router(mcp_router.router)
    env["app"].include_router(mcp_router.public)
    fake.SEEN.clear()
    callers._cache.clear()               # an address matched to an asset in another test's database
    monkeypatch.setattr(mcp, "_client", lambda server, timeout: TestClient(fake.app))
    return env


def register(state, name="files", url=UPSTREAM, **extra):
    body = {"name": name, "url": url, "auth_header": "Authorization", "auth_value": f"Bearer {TOKEN}", **extra}
    r = api(state).post("/ai-gateway/mcp-servers", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def grant(state, server_id, key_id, tools, enabled=True):
    r = api(state).put(f"/ai-gateway/mcp-servers/{server_id}/keys/{key_id}",
                       json={"enabled": enabled, "allowed_tools": tools})
    assert r.status_code == 200, r.text


def rpc(state, key, method, params=None, mid=1, server="files", peer="10.1.2.3", **headers):
    body = {"jsonrpc": "2.0", "id": mid, "method": method, **({"params": params} if params is not None else {})}
    return TestClient(state["app"], client=(peer, 50000)).post(
        f"/ai-gateway/mcp/{server}", json=body, headers={"Authorization": f"Bearer {key}", **headers})


def calls(state):
    s = state["dbs"]["bank-a"]()
    try:
        return s.query(AiGatewayMcpCall).order_by(AiGatewayMcpCall.id).all()
    finally:
        s.close()


def refused(state):
    s = state["dbs"]["bank-a"]()
    try:
        return [(r.reason, r.key_id, r.endpoint, r.count) for r in s.query(AiGatewayRefusal).order_by(AiGatewayRefusal.id)]
    finally:
        s.close()


def ready(state, tools=("echo", "lookup_customer", "fetch_page"), url=UPSTREAM):
    k = setup_gateway(state)
    s = register(state, url=url)
    assert api(state).post(f"/ai-gateway/mcp-servers/{s['id']}/refresh").status_code == 200
    grant(state, s["id"], k["id"], list(tools))
    return k, s


# ─── servers ─────────────────────────────────────────────────────────────────

def test_a_server_is_registered_with_its_credential_encrypted_and_its_tools_read(mcp_env):
    s = register(mcp_env)
    assert s["auth_set"] and s["auth_hint"] == "1234" and s["path"] == "/ai-gateway/mcp/files"
    row = mcp_env["db"].query(AiGatewayMcpServer).one()
    assert TOKEN not in (row.auth_enc or "") and row.auth() == {"Authorization": f"Bearer {TOKEN}"}
    listed = api(mcp_env).get("/ai-gateway/mcp-servers").json()
    assert TOKEN not in json.dumps(listed) and listed["servers"][0]["tools"] == []
    r = api(mcp_env).post(f"/ai-gateway/mcp-servers/{s['id']}/refresh")
    assert r.status_code == 200, r.text
    assert [t["name"] for t in r.json()["tools"]] == ["echo", "lookup_customer", "fetch_page", "delete_everything"]
    first = fake.SEEN[0]
    assert first["body"]["method"] == "initialize" and first["headers"]["authorization"] == f"Bearer {TOKEN}"
    assert fake.SEEN[2]["headers"]["mcp-session-id"] == fake.SESSION        # the session carried after initialize


def test_a_new_address_drops_the_saved_credential_and_bad_addresses_are_refused(mcp_env):
    s = register(mcp_env)
    body = {"name": "files", "url": "https://other.example.test/mcp", "auth_header": "Authorization"}
    assert api(mcp_env).put(f"/ai-gateway/mcp-servers/{s['id']}", json=body).json()["auth_set"] is False
    same = {**body, "auth_value": "Bearer x-0000-1111"}
    assert api(mcp_env).put(f"/ai-gateway/mcp-servers/{s['id']}", json=same).json()["auth_set"] is True
    assert api(mcp_env).put(f"/ai-gateway/mcp-servers/{s['id']}", json={**body, "description": "kept"}).json()["auth_set"]
    for url, private in (("http://mcp.example.test/mcp", False), ("https://169.254.169.254/x", True),
                         ("https://user:pw@mcp.example.test/", False), ("ftp://x.test/", True)):
        r = api(mcp_env).post("/ai-gateway/mcp-servers", json={"name": "bad", "url": url, "allow_private_network": private})
        assert r.status_code == 422, url
    assert api(mcp_env).post("/ai-gateway/mcp-servers", json={"name": "Bad Name", "url": UPSTREAM}).status_code == 422
    assert api(mcp_env).post("/ai-gateway/mcp-servers", json={"name": "files", "url": UPSTREAM}).status_code == 409
    assert register(mcp_env, name="intranet", url="http://10.0.0.9:8080/mcp", allow_private_network=True)


def test_changes_need_edit_rights(mcp_env):
    setup_gateway(mcp_env)
    viewer = use(mcp_env, "bank-a", 2)
    assert viewer.post("/ai-gateway/mcp-servers", json={"name": "x", "url": UPSTREAM}).status_code == 403
    assert viewer.get("/ai-gateway/mcp-servers").status_code == 403    # the viewer has no permission at all here


# ─── the proxy ───────────────────────────────────────────────────────────────

def test_a_key_without_a_grant_is_refused_and_counted(mcp_env):
    k = setup_gateway(mcp_env)
    register(mcp_env)
    r = rpc(mcp_env, k["key"], "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    assert r.status_code == 403 and r.json()["error"]["code"] == -32001
    assert rpc(mcp_env, k["key"], "tools/list", server="nope").status_code == 404
    assert fake.SEEN == [] and calls(mcp_env) == []
    assert refused(mcp_env) == [("mcp_server", k["id"], "mcp", 2)]
    bad = rpc(mcp_env, k["key"][:-6] + "ZZZZZZ", "tools/list")
    assert bad.status_code == 401 and refused(mcp_env)[-1][0] == "unknown_key"


def test_end_to_end_allow_list_listing_calls_and_refusals(mcp_env):
    k, s = ready(mcp_env, tools=("echo",))
    (pc,) = inventory(mcp_env, ("FIN-PC-01", "10.1.2.3", None))
    init = rpc(mcp_env, k["key"], "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                 "clientInfo": {"name": "t", "version": "1"}})
    assert init.status_code == 200 and init.json()["result"]["serverInfo"]["name"] == "test-mcp"
    assert init.headers["mcp-session-id"] == fake.SESSION
    sess = {"Mcp-Session-Id": fake.SESSION, "MCP-Protocol-Version": "2025-06-18"}
    note = TestClient(mcp_env["app"]).post("/ai-gateway/mcp/files", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                                           headers={"Authorization": f"Bearer {k['key']}", **sess})
    assert note.status_code == 202
    listed = rpc(mcp_env, k["key"], "tools/list", **sess)
    assert [t["name"] for t in listed.json()["result"]["tools"]] == ["echo"]
    assert fake.SEEN[-1]["headers"]["mcp-session-id"] == fake.SESSION
    ok = rpc(mcp_env, k["key"], "tools/call", {"name": "echo", "arguments": {"text": "hello"}}, mid=7, **sess)
    assert ok.json() == {"jsonrpc": "2.0", "id": 7, "result": {"content": [{"type": "text", "text": "echo: hello"}],
                                                                "isError": False}}
    seen = len(fake.SEEN)
    no = rpc(mcp_env, k["key"], "tools/call", {"name": "delete_everything", "arguments": {}}, mid=8)
    assert no.status_code == 200 and no.json()["error"]["code"] == -32602 and len(fake.SEEN) == seen
    got = [(c.tool, c.outcome, c.key_id, c.server_name, c.client_ip, c.host_asset_id) for c in calls(mcp_env)]
    assert got == [("echo", "allowed", k["id"], "files", "10.1.2.3", pc),
                   ("delete_everything", "refused", k["id"], "files", "10.1.2.3", pc)]
    assert all(c.latency_ms is not None for c in calls(mcp_env))
    assert refused(mcp_env) == [("mcp_tool", k["id"], "mcp", 1)]
    page = api(mcp_env).get("/ai-gateway/refusals").json()
    assert page["items"][0]["reason_label"] == "MCP tool not allowed" and page["items"][0]["machine"] == "FIN-PC-01"
    # a new tool on the server stays off: the listing never shows what is not ticked
    grant(mcp_env, s["id"], k["id"], ["echo", "lookup_customer"])
    assert len(rpc(mcp_env, k["key"], "tools/list").json()["result"]["tools"]) == 2


def test_arguments_and_results_pass_the_guardrails_and_are_stored_masked(mcp_env):
    k, _s = ready(mcp_env)
    secret = "password=Hunter2-very-secret"
    r = rpc(mcp_env, k["key"], "tools/call", {"name": "echo", "arguments": {"text": f"mail ali.raza@example.com {secret}"}})
    sent = fake.SEEN[-1]["body"]["params"]["arguments"]["text"]
    assert "ali.raza@example.com" not in sent and "Hunter2" not in sent           # redacted before the tool saw it
    assert "Hunter2" not in r.text
    card = rpc(mcp_env, k["key"], "tools/call", {"name": "lookup_customer", "arguments": {}}, mid=2).json()
    assert "sara.khan@example.com" not in json.dumps(card) and card["result"]["isError"] is False   # leak redacted
    attack = rpc(mcp_env, k["key"], "tools/call", {"name": "fetch_page", "arguments": {}}, mid=3).json()
    assert attack["result"]["isError"] is True and "Stop prompt attacks" in attack["result"]["content"][0]["text"]
    rows = calls(mcp_env)
    assert [c.outcome for c in rows] == ["allowed", "allowed", "blocked"]
    stored = " ".join(f"{c.arguments_json} {c.result_json}" for c in rows)
    assert "Hunter2" not in stored and "ali.raza@example.com" not in stored and "sara.khan@example.com" not in stored
    hits = {(h["stage"], h["guardrail"]) for c in rows for h in c.guardrail_hits or []}
    assert {("arguments", "secrets"), ("arguments", "pii"), ("result", "leak"), ("result", "injection")} <= hits
    # the log: viewers of the gateway see metadata, administrators the masked text (audited)
    page = api(mcp_env).get("/ai-gateway/mcp-servers/calls").json()
    assert page["total"] == 3 and page["items"][0]["tool"] == "fetch_page"
    detail = api(mcp_env).get(f"/ai-gateway/mcp-servers/calls/{rows[0].id}").json()
    assert detail["content_status"] == "available" and "Hunter2" not in json.dumps(detail["arguments"])


def test_a_tool_blocked_on_its_arguments_never_reaches_the_server(mcp_env):
    from tests.test_ai_gateway_customer import set_rule
    k, _s = ready(mcp_env)
    set_rule(mcp_env, "pii", mode="block")
    seen = len(fake.SEEN)
    r = rpc(mcp_env, k["key"], "tools/call", {"name": "echo", "arguments": {"text": "ali.raza@example.com"}}).json()
    assert r["result"]["isError"] is True and len(fake.SEEN) == seen
    assert calls(mcp_env)[-1].outcome == "blocked"


def test_an_sse_answer_is_filtered_and_passed_on_as_sse(mcp_env):
    k, _s = ready(mcp_env, tools=("lookup_customer",), url=UPSTREAM + "?sse=1")
    r = rpc(mcp_env, k["key"], "tools/list", mid=4)
    assert r.headers["content-type"].startswith("text/event-stream")
    msgs = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    assert msgs[0]["method"] == "notifications/progress"
    assert [t["name"] for t in msgs[1]["result"]["tools"]] == ["lookup_customer"]
    card = rpc(mcp_env, k["key"], "tools/call", {"name": "lookup_customer", "arguments": {}}, mid=5)
    assert "sara.khan@example.com" not in card.text and calls(mcp_env)[-1].outcome == "allowed"


def test_an_unreachable_server_is_a_logged_error(mcp_env, monkeypatch):
    import httpx
    k, _s = ready(mcp_env)

    def down(server, timeout):
        return httpx.Client(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))))
    monkeypatch.setattr(mcp, "_client", down)
    r = rpc(mcp_env, k["key"], "tools/call", {"name": "echo", "arguments": {}})
    assert r.status_code == 502 and r.json()["error"]["code"] == -32603
    assert calls(mcp_env)[-1].outcome == "error" and "could not be reached" in calls(mcp_env)[-1].reason


def test_batches_and_other_verbs(mcp_env):
    k, _s = ready(mcp_env)
    c = TestClient(mcp_env["app"])
    r = c.post("/ai-gateway/mcp/files", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
               headers={"Authorization": f"Bearer {k['key']}"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32600
    assert c.get("/ai-gateway/mcp/files").status_code == 405
    assert c.delete("/ai-gateway/mcp/files").status_code == 405


def test_removing_a_server_removes_access_and_old_calls_are_purged(mcp_env):
    k, s = ready(mcp_env)
    rpc(mcp_env, k["key"], "tools/call", {"name": "echo", "arguments": {}})
    db = mcp_env["db"]
    db.add(AiGatewayMcpCall(tenant_id=1, request_id="old", created_at=datetime.utcnow() - timedelta(days=400),
                            outcome="allowed"))
    db.commit()
    stats.purge(db, 1)
    assert [c.request_id for c in calls(mcp_env)] != ["old"] and len(calls(mcp_env)) == 1
    assert api(mcp_env).delete(f"/ai-gateway/mcp-servers/{s['id']}").status_code == 200
    assert api(mcp_env).get("/ai-gateway/mcp-servers").json()["grants"] == []
    assert rpc(mcp_env, k["key"], "tools/list").status_code == 404


# ─── review fixes: methods outside tools, own rules, limits ──────────────────

def test_methods_other_than_tools_are_refused_before_the_server(mcp_env):
    """resources/read, prompts/get etc. would bypass the tool allow-list and the guardrails."""
    k, _s = ready(mcp_env)
    seen = len(fake.SEEN)
    for method in ("resources/read", "resources/list", "prompts/get", "completion/complete", "x/custom"):
        r = rpc(mcp_env, k["key"], method, {"uri": "file:///etc/passwd"}).json()
        assert r["error"]["code"] == -32601, method
    assert len(fake.SEEN) == seen
    assert rpc(mcp_env, k["key"], "ping").status_code == 200


def test_own_rules_hide_tool_arguments(mcp_env):
    from grc.ai_gateway import own_rules
    from tests.test_ai_gateway_customer import set_rule
    k, _s = ready(mcp_env)
    set_rule(mcp_env, "own_rules", rules=own_rules.validate_rules(
        [{"name": "Code name", "kind": "keyword", "pattern": "Project Bluefin", "action": "redact"}]))
    rpc(mcp_env, k["key"], "tools/call", {"name": "echo", "arguments": {"text": "status of Project Bluefin"}})
    assert "Bluefin" not in json.dumps(fake.SEEN[-1])


def test_a_tenant_at_its_parallel_limit_gets_busy(mcp_env, monkeypatch):
    k, _s = ready(mcp_env)
    monkeypatch.setattr(mcp, "MAX_PARALLEL_PER_TENANT", 0)
    mcp._slots.clear()
    r = rpc(mcp_env, k["key"], "tools/call", {"name": "echo", "arguments": {}})
    assert r.status_code == 429 and "Too many MCP calls" in r.json()["error"]["message"]
    mcp._slots.clear()


def test_a_slow_server_is_cut_off_at_the_deadline(mcp_env, monkeypatch):
    k, _s = ready(mcp_env)
    monkeypatch.setattr(mcp, "DEADLINE_S", -1)
    r = rpc(mcp_env, k["key"], "tools/call", {"name": "echo", "arguments": {"text": "hi"}})
    assert r.status_code == 502 and "took longer" in r.json()["error"]["message"]
