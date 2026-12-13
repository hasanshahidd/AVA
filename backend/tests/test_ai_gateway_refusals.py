"""AI gateway key management: refused calls are counted (one row per PC, key prefix and reason per minute, never the
key), blocked PCs are refused and counted, the Keys screen and the refused list show them; a call from the CAIVA box
reads "CAIVA server"; a model with no price of its own is costed at its list price by name, else left unpriced; the
provider reads as its name. Same fakes as test_ai_gateway_customer (MockTransport providers, sqlite tenants)."""
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from grc.ai_gateway.customer import refusals, stats
from grc.ai_gateway.customer.models import AiGatewayBlockedHost, AiGatewayRefusal, AiGatewayRequest
from grc.modules.ai_models import pricing
from tests.test_ai_gateway_callers import inventory
from tests.test_ai_gateway_customer import api, connect, env, rows, setup_gateway, use  # noqa: F401 - env: fixture

URL = "/ai-gateway/v1/chat/completions"
BODY = {"model": "chat-default", "messages": [{"role": "user", "content": "x"}]}


def call(state, key, peer="10.1.2.3", **headers):
    return TestClient(state["app"], client=(peer, 50000)).post(
        URL, json=BODY, headers={**({"Authorization": f"Bearer {key}"} if key else {}), **headers})


def refused(state, slug="bank-a"):
    s = state["dbs"][slug]()
    try:
        return s.query(AiGatewayRefusal).order_by(AiGatewayRefusal.id).all()
    finally:
        s.close()


# ─── refused calls ───────────────────────────────────────────────────────────

def test_every_kind_of_refusal_is_counted_with_the_prefix_only(env):
    k = setup_gateway(env)
    raw = k["key"]
    assert call(env, raw[:-6] + "ZZZZZZ").status_code == 401                        # unknown
    assert call(env, "sk-proj-made-up-not-a-gateway-key", **{"X-Tenant-Slug": "bank-a"}).status_code == 401
    assert call(env, None, **{"X-Tenant-Slug": "bank-a"}).status_code == 401           # no key at all
    assert call(env, "garbage-without-tenant").status_code == 401                     # names no tenant: not countable
    api(env).post(f"/ai-gateway/keys/{k['id']}/revoke")
    assert call(env, raw).status_code == 401
    got = [(f.reason, f.key_prefix, f.key_id, f.client_ip, f.count) for f in refused(env)]
    assert got == [("unknown_key", k["prefix"], None, "10.1.2.3", 1), ("invalid_key", "sk-pro…", None, "10.1.2.3", 1),
                   ("invalid_key", "", None, "10.1.2.3", 1), ("key_revoked", k["prefix"], k["id"], "10.1.2.3", 1)]
    stored = " ".join(f"{f.key_prefix}" for f in refused(env))
    assert raw not in stored and raw[len(k["prefix"]):] not in stored and "made-up" not in stored
    assert rows(env) == [] and env["seen"] == []                                       # nothing logged, nothing sent


def test_a_flood_is_one_row_per_pc_key_and_reason_per_minute(env):
    k = setup_gateway(env)
    bad = k["key"][:-6] + "ZZZZZZ"
    for _ in range(40):
        assert call(env, bad).status_code == 401
    call(env, bad, peer="10.9.9.9")
    got = [(f.client_ip, f.count) for f in refused(env)]
    assert got == [("10.1.2.3", 40), ("10.9.9.9", 1)]
    db = env["db"]
    t0 = datetime(2026, 12, 13, 10, 0, 0)
    for sec in (0, 30, 59, 60):                         # the next minute starts a new row
        refusals.record(db, "bank-a", 1, "unknown_key", "10.5.5.5", "cvk_bank-a.abcd", None, "chat", t0 + timedelta(seconds=sec))
    mine = [(f.minute, f.count) for f in refused(env) if f.client_ip == "10.5.5.5"]
    assert mine == [(datetime(2026, 12, 13, 10, 0), 3), (datetime(2026, 12, 13, 10, 1), 1)]


def test_refused_list_and_the_keys_screen(env):
    k = setup_gateway(env)
    (pc,) = inventory(env, ("FIN-PC-01", "10.1.2.3", None))
    db = env["db"]
    db.query(AiGatewayRequest).delete()
    api(env).post(f"/ai-gateway/keys/{k['id']}/revoke")
    for _ in range(3):
        call(env, k["key"])
    call(env, k["key"][:-6] + "ZZZZZZ", peer="127.0.0.1")
    page = api(env).get("/ai-gateway/refusals?range=24h").json()
    assert page["total"] == 2 and page["attempts"] == 4
    by_reason = {x["reason"]: x for x in page["items"]}
    rv = by_reason["key_revoked"]
    assert rv["count"] == 3 and rv["machine"] == "FIN-PC-01" and rv["host"]["id"] == pc and rv["key_name"] == "Support bot"
    assert rv["reason_label"] == "Revoked key" and rv["blocked"] is False
    assert by_reason["unknown_key"]["machine"] == "CAIVA server" and by_reason["unknown_key"]["key_id"] is None
    assert api(env).get(f"/ai-gateway/refusals?key_id={k['id']}").json()["total"] == 1
    assert api(env).get("/ai-gateway/refusals?reason=unknown_key").json()["total"] == 1
    (key,) = api(env).get("/ai-gateway/keys").json()["keys"]
    assert key["refused"]["count"] == 3 and key["refused"]["last_from"] == "FIN-PC-01"


# ─── blocking a PC ───────────────────────────────────────────────────────────

def test_a_blocked_pc_is_refused_and_counted_and_unblocking_lets_it_back(env):
    k = setup_gateway(env)
    (laptop,) = inventory(env, ("HR-LAPTOP", "10.1.2.3", ["10.1.2.50"]))
    assert call(env, k["key"]).status_code == 200
    r = api(env).post("/ai-gateway/blocked-pcs", json={"client_ip": "10.1.2.3", "note": "left the bank"})
    assert r.status_code == 201
    blocked = call(env, k["key"])
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "pc_blocked"
    assert call(env, k["key"], peer="10.1.2.50").status_code == 403      # the same asset on its other address
    assert call(env, k["key"][:-6] + "ZZZZZZ").status_code == 403        # blocked first, whatever the key
    assert call(env, k["key"], peer="10.7.7.7").status_code == 200       # other PCs are not touched
    got = [(f.reason, f.client_ip, f.key_id) for f in refused(env)]
    assert got == [("pc_blocked", "10.1.2.3", k["id"]), ("pc_blocked", "10.1.2.50", k["id"]), ("pc_blocked", "10.1.2.3", None)]
    (b,) = api(env).get("/ai-gateway/blocked-pcs").json()["items"]
    assert b["machine"] == "HR-LAPTOP" and b["host"]["id"] == laptop and b["refused_30d"] == 3 and b["note"] == "left the bank"
    assert api(env).get("/ai-gateway/refusals").json()["items"][0]["blocked"] is True
    assert len(rows(env)) == 2                                            # only the two answered calls
    again = api(env).post("/ai-gateway/blocked-pcs", json={"client_ip": "10.1.2.3"}).json()
    assert again["id"] == b["id"]                                         # blocking twice keeps one row
    assert api(env).delete(f"/ai-gateway/blocked-pcs/{b['id']}").status_code == 200
    assert call(env, k["key"]).status_code == 200


def test_blocking_needs_an_address_or_asset_and_edit_rights(env):
    setup_gateway(env)
    assert api(env).post("/ai-gateway/blocked-pcs", json={"client_ip": "not-an-ip"}).status_code == 422
    assert api(env).post("/ai-gateway/blocked-pcs", json={}).status_code == 422
    viewer = use(env, "bank-a", 2)
    assert viewer.post("/ai-gateway/blocked-pcs", json={"client_ip": "10.1.2.3"}).status_code == 403
    assert viewer.get("/ai-gateway/refusals").status_code == 403
    assert env["db"].query(AiGatewayBlockedHost).count() == 0


def test_old_refusals_are_purged_with_the_log(env):
    setup_gateway(env)
    db = env["db"]
    old = datetime.utcnow() - timedelta(days=400)
    refusals.record(db, "bank-a", 1, "unknown_key", "10.5.5.5", "x", None, "chat", old)
    refusals.record(db, "bank-a", 1, "unknown_key", "10.5.5.5", "x", None, "chat")
    stats.purge(db, 1)
    assert [f.count for f in refused(env)] == [1] and refused(env)[0].last_at > old


# ─── machine and provider names ──────────────────────────────────────────────

def test_a_call_from_the_caiva_box_reads_caiva_server(env):
    k = setup_gateway(env)
    assert call(env, k["key"], peer="127.0.0.1").status_code == 200
    (row,) = api(env).get("/ai-gateway/requests").json()["items"]
    assert row["machine"] == "CAIVA server" and row["provider_label"] == "OpenAI"
    (h,) = api(env).get("/ai-gateway/overview").json()["by_host"]
    assert h["label"] == "CAIVA server"
    assert stats.machine_label("10.0.0.1") == "Unknown machine" and stats.machine_label(None) is None
    assert stats.machine_label("::1") == "CAIVA server" and stats.machine_label("127.0.0.1", "SRV-01") == "SRV-01"


# ─── cost: list price by name, else unpriced ─────────────────────────────────

def _route(state, name, model, provider="openai_compatible"):
    cid = connect(state, provider, name=f"{provider} {name}")
    assert api(state).post("/ai-gateway/routes", json={"name": name, "connection_id": cid, "model": model}).status_code == 201


def test_a_known_model_behind_a_compatible_server_is_costed_at_list_price(env):
    import httpx
    from tests.test_ai_gateway_customer import _answer
    k = setup_gateway(env)                                            # an OpenAI route: the provider's own price
    _route(env, "local-known", "gpt-4o-mini")
    _route(env, "local-llama", "llama3.1:8b")

    def ask(route, model, pin, pout):
        env["handler"] = lambda r: httpx.Response(200, json=_answer(model=model, pin=pin, pout=pout))
        r = TestClient(env["app"]).post(URL, json={**BODY, "model": route}, headers={"Authorization": f"Bearer {k['key']}"})
        assert r.status_code == 200, r.text

    ask("chat-default", "gpt-4o-mini", 1_000_000, 0)
    ask("local-known", "gpt-4o-mini", 1_000_000, 0)
    ask("local-llama", "llama3.1:8b", 1000, 10)
    got = [(r.route_name, r.cost_usd, r.cost_basis) for r in rows(env)]
    assert got == [("chat-default", 0.15, "list"), ("local-known", 0.15, "list"), ("local-llama", None, None)]
    assert api(env).get("/ai-gateway/overview").json()["totals"]["unpriced_requests"] == 1
    assert api(env).get("/ai-gateway/requests").json()["items"][0]["cost_basis"] is None
    month = next(x for x in api(env).get("/ai-gateway/keys").json()["keys"] if x["id"] == k["id"])["month"]
    assert (month["requests"], month["unpriced"]) == (3, 1)        # the keys screen says the sum leaves one call out
    db = env["db"]
    pricing.set_override(db, 1, "openai_compatible", "llama3.1:8b", 1.0, 2.0, "admin")
    db.commit()
    ask("local-llama", "llama3.1:8b", 1000, 10)
    assert (rows(env)[-1].cost_basis, rows(env)[-1].cost_usd) == ("tenant", round((1000 * 1.0 + 10 * 2.0) / 1e6, 8))


def test_call_price_by_name_only_when_asked():
    assert pricing.call_price("openai_compatible", "gpt-4o-mini") is None
    assert pricing.call_price("openai_compatible", "gpt-4o-mini", by_name=True)["input"] == 0.15
    assert pricing.call_price("ollama", "claude-sonnet-4-20250514", by_name=True)["input"] == 3.00
    assert pricing.call_price("ollama", "my-own-model", by_name=True) is None
