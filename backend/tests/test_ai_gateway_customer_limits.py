"""F18 review fix round: body limits and the key checked before the JSON is parsed; reservations (budget, TPM and the
in-flight cap see calls in flight); the per-key month counter; usage estimates; max_tokens caps; every call logged;
masking failures; stream cleanup when the client left early; bulk-delete guards; health sampling; request-log
details. Same fakes as test_ai_gateway_customer (httpx.MockTransport providers, sqlite tenants)."""
import asyncio
import json
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from grc.ai_gateway.customer import alerts, content, health, limits, proxy, router_v1, stats
from grc.ai_gateway.customer.models import AiGatewayKeyUsage, AiGatewayPayload, AiGatewayRequest, AiGatewayReservation
from grc.models import AuditLog
from tests.test_ai_gateway_customer import (  # noqa: F401 - env is the shared fixture
    SECRET_PROMPT, SETTINGS, _answer, _sse, api, audit_text, connect, env, no_answer_rules, payloads, rows, sdk,
    setup_gateway)

URL = "/ai-gateway/v1/chat/completions"
MSG = [{"role": "user", "content": "x"}]
SSE = {"content-type": "text/event-stream"}


def post(state, key, body=None, *, raw=None):
    return TestClient(state["app"]).post(URL, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                                         content=raw if raw is not None else json.dumps(body))


def chat_body(**kw):
    return {"model": "chat-default", "messages": MSG, **kw}


def fresh(state, model):
    s = state["dbs"]["bank-a"]()
    try:
        return s.query(model).all()
    finally:
        s.close()


def hold(state, key_id, rid, tokens, age_s=0):
    db = state["db"]
    db.add(AiGatewayReservation(tenant_id=1, key_id=key_id, request_id=rid, tokens=tokens, cost_usd=0.0,
                                created_at=datetime.utcnow() - timedelta(seconds=age_s)))
    db.commit()


# ─── H2: body limits, key before JSON ────────────────────────────────────────

class _Req:
    def __init__(self, chunks, length=None):
        self.headers = {"content-length": str(length)} if length is not None else {}
        self._chunks = chunks

    async def stream(self):
        for c in self._chunks:
            yield c


def test_body_over_8_mb_is_refused_by_its_header_and_while_reading():
    with pytest.raises(proxy.GatewayError) as e:
        asyncio.run(router_v1._body(_Req([b"{}"], length=router_v1.MAX_BODY_BYTES + 1)))
    assert e.value.status == 413
    with pytest.raises(proxy.GatewayError) as e:                     # chunked: no Content-Length, the running cap
        asyncio.run(router_v1._body(_Req([b"x" * (1024 * 1024)] * 9)))
    assert e.value.status == 413
    assert asyncio.run(router_v1._body(_Req([b'{"a":', b"1}"]))) == b'{"a":1}'


def test_the_key_is_checked_before_the_json_and_deep_nesting_is_a_400(env):
    k = setup_gateway(env)
    assert post(env, "cvk_bank-a." + "A" * 43, raw=b"{not json").status_code == 401   # unknown key: body never parsed
    r = post(env, k["key"], raw=b"{not json")
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_json"
    r = post(env, k["key"], raw=b"[" * 200_000)                       # RecursionError in the parser, not a 500
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_json"
    assert [x.error_class for x in rows(env)] == ["invalid_json", "invalid_json"] and env["seen"] == []


# ─── H3 / sec-M2 / sec-M4: reservations, counter, caps ──────────────────────

def test_calls_in_flight_count_toward_the_budget_and_the_concurrency_cap(env):
    k = setup_gateway(env, key_extra={"budget_tokens": 100, "max_concurrent": 2})
    hold(env, k["id"], "gw_a", 60)
    assert post(env, k["key"], chat_body()).status_code == 200            # 60 of 100 held: admitted (uses 17)
    hold(env, k["id"], "gw_b", 10)
    r = post(env, k["key"], chat_body())
    assert r.status_code == 429 and r.json()["error"]["code"] == "concurrency_limit_exceeded"   # 2 in flight
    env["db"].query(AiGatewayReservation).filter(AiGatewayReservation.request_id == "gw_b").update({"tokens": 30})
    env["db"].commit()
    assert api(env).put(f"/ai-gateway/keys/{k['id']}", json={"name": "Support bot", "budget_tokens": 100}).status_code == 200
    r = post(env, k["key"], chat_body())                                  # 17 used + 90 held >= 100
    assert r.status_code == 429 and r.json()["error"]["code"] == "budget_exceeded"
    env["db"].query(AiGatewayReservation).update({"created_at": datetime.utcnow() - timedelta(seconds=limits.RESERVATION_TTL_S + 5)})
    env["db"].commit()
    assert post(env, k["key"], chat_body()).status_code == 200            # a lost call's reservation expires
    assert {r.request_id for r in fresh(env, AiGatewayReservation)} == {"gw_a", "gw_b"}   # the gateway's own went
    assert [x.error_class for x in rows(env)] == [None, "concurrency_limited", "budget_exceeded", None]
    stats.purge(env["db"], 1)
    assert fresh(env, AiGatewayReservation) == []


def test_tpm_limit_counts_the_estimates_of_calls_in_flight(env):
    k = setup_gateway(env, key_extra={"tpm_limit": 30})
    hold(env, k["id"], "gw_a", 30)
    r = post(env, k["key"], chat_body())
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limit_exceeded" and env["seen"] == []


def test_the_month_counter_outlives_deleted_requests(env):
    k = setup_gateway(env, key_extra={"budget_tokens": 30})
    client = sdk(env, k["key"])
    client.chat.completions.create(model="chat-default", messages=MSG)                 # 17 tokens
    assert api(env).delete(f"/ai-gateway/requests/{rows(env)[0].id}?level=request").status_code == 200
    (u,) = fresh(env, AiGatewayKeyUsage)
    assert (u.key_id, u.requests, u.tokens, u.month) == (k["id"], 1, 17, limits.month_tag())
    assert api(env).get("/ai-gateway/keys").json()["keys"][0]["month"]["tokens"] == 17
    client.chat.completions.create(model="chat-default", messages=MSG)                 # 34: over
    with pytest.raises(Exception) as exc:
        client.chat.completions.create(model="chat-default", messages=MSG)
    assert exc.value.status_code == 429 and exc.value.body["code"] == "budget_exceeded"


def test_missing_usage_is_estimated_so_tokens_and_cost_are_set(env):
    k = setup_gateway(env)
    answer = _answer("four words of text")
    answer.pop("usage")
    env["handler"] = lambda r: httpx.Response(200, json=answer)
    sdk(env, k["key"]).chat.completions.create(model="chat-default", messages=MSG)
    (row,) = rows(env)
    assert row.usage_estimated and row.tokens_in > 0 and row.tokens_out == (len("four words of text") + 3) // 4
    assert row.cost_usd is not None and api(env).get(f"/ai-gateway/requests/{row.id}").json()["usage_estimated"] is True


def test_max_tokens_is_capped_by_the_key_and_the_route(env):
    k = setup_gateway(env, key_extra={"max_output_tokens": 50})
    client = sdk(env, k["key"])
    client.chat.completions.create(model="chat-default", messages=MSG, max_tokens=500)
    client.chat.completions.create(model="chat-default", messages=MSG)
    route = api(env).get("/ai-gateway/routes").json()["routes"][0]
    assert api(env).put(f"/ai-gateway/routes/{route['id']}", json={
        "name": route["name"], "connection_id": route["connection_id"], "model": route["model"],
        "max_output_tokens": 20}).json()["max_output_tokens"] == 20
    client.chat.completions.create(model="chat-default", messages=MSG, max_tokens=30)
    assert [json.loads(r.content).get("max_completion_tokens") for r in env["seen"]] == [50, 50, 20]


def test_a_buffered_stream_stops_at_the_output_cap(env, monkeypatch):
    monkeypatch.setattr(proxy, "BUFFER_MAX_CHARS", 10)
    k = setup_gateway(env)                                     # default: an answer rule redacts, so streams buffer
    env["handler"] = lambda r: httpx.Response(200, text=_sse(["0123456789", "abcdef"]), headers=SSE)
    r = post(env, k["key"], chat_body(stream=True))
    assert r.status_code == 502 and r.json()["error"]["code"] == "answer_too_large"
    (row,) = rows(env)
    assert row.error_class == "answer_too_large" and row.usage_estimated and row.tokens_out == 4
    assert fresh(env, AiGatewayReservation) == []


# ─── sec-M1, sec-M3, sec-M5 ──────────────────────────────────────────────────

def test_a_stream_the_client_left_before_it_started_is_still_logged_once(env):
    no_answer_rules(env)
    k = setup_gateway(env)
    env["handler"] = lambda r: httpx.Response(200, text=_sse(["Hel", "lo"]), headers=SSE)

    async def go():
        resp = await proxy.chat(f"Bearer {k['key']}", None, None, json.dumps(chat_body(stream=True)).encode())
        assert resp.headers["x-accel-buffering"] == "no"
        await resp.background()          # what Starlette still runs when the body never started
        await resp.background()
    asyncio.run(go())
    (row,) = rows(env)
    assert (row.status_code, row.error_class) == (499, "client_closed") and row.usage_estimated and row.cost_usd
    assert fresh(env, AiGatewayReservation) == []


def test_the_stored_prompt_is_what_the_provider_got_and_pii_redact_masks_the_copy(env):
    k = setup_gateway(env)
    api(env).put("/ai-gateway/settings", json=SETTINGS)        # the tenant's PII masking off; the PII rule redacts
    env["handler"] = lambda r: httpx.Response(200, json=_answer("Ask jane.roe@bank.com"))
    sdk(env, k["key"]).chat.completions.create(model="chat-default", messages=[
        {"role": "user", "content": "Contact john.doe@bank.com about the firewall risk."}])
    (p,) = payloads(env)
    assert p.pii_masked and "john.doe@bank.com" not in p.request_json and "jane.roe@bank.com" not in p.reply_json
    assert "firewall risk" in p.request_json


def test_a_revoked_key_is_counted_without_its_body(env):
    from grc.ai_gateway.customer.models import AiGatewayRefusal
    k = setup_gateway(env)
    api(env).post(f"/ai-gateway/keys/{k['id']}/revoke")
    assert post(env, k["key"], chat_body(messages=[{"role": "user", "content": SECRET_PROMPT}])).status_code == 401
    assert rows(env) == [] and payloads(env) == []
    assert [(f.reason, f.key_id) for f in fresh(env, AiGatewayRefusal)] == [("key_revoked", k["id"])]


# ─── every call logged, masking failure ──────────────────────────────────────

def test_an_unexpected_error_still_ends_in_a_log_row(env, monkeypatch):
    k = setup_gateway(env)
    monkeypatch.setattr(proxy, "guard_prompt", lambda *a, **kw: 1 / 0)
    r = post(env, k["key"], chat_body())
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    r = TestClient(env["app"]).post("/ai-gateway/v1/embeddings", headers={"Authorization": f"Bearer {k['key']}"},
                                    json={"model": "chat-default", "input": "x"})
    assert r.status_code == 500
    assert [(x.endpoint, x.error_class, x.outcome) for x in rows(env)] == [
        ("chat", "internal_error", "error"), ("embeddings", "internal_error", "error")]
    assert fresh(env, AiGatewayReservation) == []


def test_a_masking_failure_keeps_the_row_and_stores_no_text(env, monkeypatch):
    k = setup_gateway(env)
    monkeypatch.setattr(content, "mask", lambda obj, pii: 1 / 0)
    sdk(env, k["key"]).chat.completions.create(model="chat-default", messages=[{"role": "user", "content": SECRET_PROMPT}])
    (row,) = rows(env)
    (p,) = payloads(env)
    assert row.outcome == "ok" and row.tokens_in == 12 and "Bluefin" not in p.request_json + p.reply_json
    assert api(env).get(f"/ai-gateway/requests/{row.id}").json()["content"]["request"] == content.MASKING_FAILED


# ─── sec-L1, sec-L2: bulk delete ─────────────────────────────────────────────

def test_bulk_delete_needs_a_window_or_the_confirmed_count_and_audits_only_what_went(env):
    k = setup_gateway(env)
    client = sdk(env, k["key"])
    for _ in range(2):
        client.chat.completions.create(model="chat-default", messages=MSG)
    a, b = [r.id for r in rows(env)]
    assert api(env).delete(f"/ai-gateway/requests/{a}?level=content").status_code == 200
    delete = lambda body: api(env).post("/ai-gateway/requests/delete", json=body)  # noqa: E731
    assert delete({"level": "content", "filter": {}}).status_code == 422
    assert delete({"level": "content", "filter": {"range": None}}).status_code == 422
    assert delete({"level": "content", "filter": {"outcome": "ok"}, "expected": 5}).status_code == 409
    assert len(payloads(env)) == 1
    r = delete({"level": "content", "ids": [a, b]})
    assert r.json()["deleted"] == 1                                     # a had no content left
    last = env["db"].query(AuditLog).filter(AuditLog.action == "delete").order_by(AuditLog.id.desc()).first()
    assert '"request_ids": [' + str(b) + "]" in audit_text(last).replace("\\", "")
    assert delete({"level": "request", "filter": {"outcome": "ok"}, "expected": 2}).json()["deleted"] == 2


# ─── health ──────────────────────────────────────────────────────────────────

def test_health_counts_provider_faults_only_and_needs_a_sample_to_degrade(env):
    assert health.status(3, 0.5, 400, 300, [True, False, True]) == "low_traffic"  # 3 calls: too few to judge
    assert health.status(20, 0.1, 400, 300, [True] * 10) == "degraded"
    assert health.status(20, 0.3, 400, 300, [True] * 10) == "down"
    assert not health.is_provider_error("upstream_bad_request") and health.is_provider_error("upstream_timeout")
    k = setup_gateway(env)
    cid = connect(env, name="second")
    assert api(env).post("/ai-gateway/routes", json={"name": "chat-b", "connection_id": cid, "model": "gpt-4o"}).status_code == 201
    env["handler"] = lambda r: (httpx.Response(503, json={"error": {"message": "down"}}) if json.loads(r.content)["model"] == "gpt-4o"
                                else httpx.Response(200, json=_answer()))
    client = sdk(env, k["key"])
    client.chat.completions.create(model="chat-default", messages=MSG)
    for _ in range(health.LAST_N):                                     # unreachable: down even on little traffic
        with pytest.raises(Exception):
            client.chat.completions.create(model="chat-b", messages=MSG)
    env["handler"] = lambda r: httpx.Response(400, json={"error": {"message": "bad", "type": "invalid_request_error"}})
    with pytest.raises(Exception):
        client.chat.completions.create(model="chat-default", messages=MSG)
    h = api(env).get("/ai-gateway/health").json()
    by = {r["label"]: r for r in h["routes"]}
    assert (by["chat-default"]["counted"], by["chat-default"]["errors"], by["chat-default"]["status"]) == (1, 0, "low_traffic")
    assert by["chat-b"]["status"] == "down" and h["thresholds"]["min_calls"] == health.MIN_SAMPLE


# ─── request log, overview, alerts, purge ────────────────────────────────────

def test_request_log_nulls_last_facets_on_the_first_page_and_overview_skips_model_lists(env):
    k = setup_gateway(env)
    client = sdk(env, k["key"])
    client.models.list()
    client.chat.completions.create(model="chat-default", messages=MSG)
    for sort in ("cost_usd", "-cost_usd"):
        items = api(env).get(f"/ai-gateway/requests?sort={sort}").json()["items"]
        assert [i["endpoint"] for i in items] == ["chat", "models"], sort      # no cost: last both ways
    assert api(env).get("/ai-gateway/requests?page=2&page_size=1").json()["facets"] is None
    assert api(env).get("/ai-gateway/requests?page=1&page_size=1").json()["facets"]["routes"] == ["chat-default"]
    assert api(env).get("/ai-gateway/overview").json()["totals"]["requests"] == 1
    assert list(proxy._timeline({"returned": 50, "output_guardrails": 60, "upstream_sent": 1, "input_guardrails": 1})) == [
        "input_guardrails", "upstream_sent", "returned", "output_guardrails"]


def test_an_error_spike_is_measured_on_the_failing_route(env):
    k = setup_gateway(env)
    db, now = env["db"], datetime.utcnow()
    db.add_all([AiGatewayRequest(tenant_id=1, request_id=f"gw_e{i}", created_at=now, endpoint="chat", key_id=k["id"],
                                 route_name="a", status_code=502, outcome="error") for i in range(20)]
               + [AiGatewayRequest(tenant_id=1, request_id=f"gw_o{i}", created_at=now, endpoint="chat", key_id=k["id"],
                                   route_name="b", status_code=200, outcome="ok") for i in range(70)])
    db.commit()
    alerts.after_call(db, k["id"], failed=True, route="b")
    assert env["alerts"] == []                                          # the key overall: 22 %, route b: 0 %
    alerts.after_call(db, k["id"], failed=True, route="a")
    assert len(env["alerts"]) == 1 and "route 'a'" in env["alerts"][0]


def test_purge_marks_expired_content_and_clears_lost_reservations(env):
    k = setup_gateway(env)
    sdk(env, k["key"]).chat.completions.create(model="chat-default", messages=MSG)
    db = env["db"]
    db.query(AiGatewayPayload).update({"created_at": datetime.utcnow() - timedelta(days=31)})
    db.commit()
    hold(env, k["id"], "gw_lost", 5, age_s=limits.RESERVATION_TTL_S + 5)
    assert stats.purge(db, 1) == {"deleted": 0, "payloads_deleted": 1}
    d = api(env).get(f"/ai-gateway/requests/{rows(env)[0].id}").json()
    assert d["content_status"] == "deleted" and d["content_deleted_by"] == "retention policy"
    assert fresh(env, AiGatewayReservation) == [] and len(fresh(env, AiGatewayKeyUsage)) == 1


def test_gateway_columns_are_added_to_old_tables_idempotently():
    from sqlalchemy import create_engine, inspect, text

    from grc.db import _AI_GATEWAY_COLUMNS, _ensure_ai_gateway_columns
    eng = create_engine("sqlite://")
    with eng.begin() as c:                              # the tables as the first F18 commit made them (no new columns)
        for table in _AI_GATEWAY_COLUMNS:
            c.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        c.execute(text("INSERT INTO grc_ai_gateway_requests (id) VALUES (1)"))
    _ensure_ai_gateway_columns(eng)
    _ensure_ai_gateway_columns(eng)                     # a second run changes nothing and does not fail
    for table, cols in _AI_GATEWAY_COLUMNS.items():
        assert {n for n, _ in cols} <= {c["name"] for c in inspect(eng).get_columns(table)}, table
    with eng.connect() as c:                            # an old row gets the NOT NULL default
        assert c.execute(text("SELECT usage_estimated FROM grc_ai_gateway_requests")).scalar() in (0, False)
    model_cols = {t.name: {c.name for c in t.columns} for t in (AiGatewayRequest.__table__,)}
    assert {n for n, _ in _AI_GATEWAY_COLUMNS["grc_ai_gateway_requests"]} <= model_cols["grc_ai_gateway_requests"]
