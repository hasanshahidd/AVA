"""Gap 7, gateway failover ("If it fails, try"): the backup order; the same-side rule (CAIVA's own model and the
organization's own accounts never mix) at save time and on every call; the key's account and model ticks; retry on
a connection error, timeout, 5xx or 429 only; never once a stream has started; the log row, health and alerts.
The providers are httpx.MockTransport fakes (shared env fixture): nothing leaves."""
import json

import httpx
import pytest

from grc.ai_gateway.customer import alerts, health
from grc.ai_gateway.customer.models import AiGatewayRoute
from tests.test_ai_gateway_customer import (  # noqa: F401 - env is the shared fixture
    _answer, _sse, api, caiva_account, connect, env, no_answer_rules, rows, sdk)

HI = [{"role": "user", "content": "hi"}]


def _route(state, name, conn, model):
    r = api(state).post("/ai-gateway/routes", json={"name": name, "connection_id": conn, "model": model})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _fallbacks(state, route_id, *targets):
    return api(state).put(f"/ai-gateway/routes/{route_id}/fallbacks",
                          json={"targets": [{"connection_id": c, "model": m} for c, m in targets]})


def accounts(state, monkeypatch):
    """CAIVA's own model (caiva-chat gpt-4o-mini, caiva-big gpt-4o) and two own accounts: A (chat-default
    gpt-4o-mini, chat-backup gpt-4.1-mini) and B (b-chat gpt-4.1-nano)."""
    caiva = caiva_account(state, monkeypatch)
    _route(state, "caiva-big", caiva, "gpt-4o")
    a = connect(state, name="Our OpenAI")
    b = connect(state, name="Second OpenAI")
    ids = {"caiva-chat": state["db"].query(AiGatewayRoute).filter_by(name="caiva-chat").one().id,
           "chat-default": _route(state, "chat-default", a, "gpt-4o-mini"),
           "chat-backup": _route(state, "chat-backup", a, "gpt-4.1-mini"),
           "b-chat": _route(state, "b-chat", b, "gpt-4.1-nano")}
    return caiva, a, b, ids


def by_model(state, answers):
    """Answer per model asked for: an httpx.Response, or an exception to raise (a connection error, a timeout)."""
    asked = []

    def handle(request):
        model = json.loads(request.content)["model"]
        asked.append(model)
        out = answers[model]
        if isinstance(out, Exception):
            raise out
        return out
    state["handler"] = handle
    return asked


def _key(state, **body):
    r = api(state).post("/ai-gateway/keys", json={"name": "App", **body})
    assert r.status_code == 201, r.text
    return r.json()["key"]


# ─── saving the list ─────────────────────────────────────────────────────────

def test_backups_are_saved_in_order_and_listed(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    r = _fallbacks(env, ids["chat-default"], (b, "gpt-4.1-nano"), (a, "gpt-4.1-mini"))
    assert r.status_code == 200, r.text
    assert r.json()["fallbacks"] == [{"connection_id": b, "model": "gpt-4.1-nano"},
                                     {"connection_id": a, "model": "gpt-4.1-mini"}]
    listed = {x["name"]: x["fallbacks"] for x in api(env).get("/ai-gateway/routes").json()["routes"]}
    assert listed["chat-default"][0]["model"] == "gpt-4.1-nano" and listed["b-chat"] == []
    assert _fallbacks(env, ids["chat-default"]).json()["fallbacks"] == []       # an empty list clears it


def test_the_same_side_rule_refuses_mixed_backups_when_saved(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    r = _fallbacks(env, ids["chat-default"], (caiva, "gpt-4o"))       # own account -> CAIVA's own model
    assert r.status_code == 422 and "only to your own" in r.json()["detail"]
    r = _fallbacks(env, ids["caiva-chat"], (a, "gpt-4.1-mini"))       # CAIVA's own model -> own account
    assert r.status_code == 422
    assert _fallbacks(env, ids["caiva-chat"], (caiva, "gpt-4o")).status_code == 200
    # nor its own model, a repeat, a model with no route, or an unknown account
    assert _fallbacks(env, ids["chat-default"], (a, "gpt-4o-mini")).status_code == 422
    assert _fallbacks(env, ids["chat-default"], (a, "gpt-4.1-mini"), (a, "gpt-4.1-mini")).status_code == 422
    assert _fallbacks(env, ids["chat-default"], (a, "o3")).status_code == 422
    assert _fallbacks(env, ids["chat-default"], (999, "gpt-4.1-mini")).status_code == 422
    # moving a route with backups to the other side is refused until the list is cleared
    r = api(env).put(f"/ai-gateway/routes/{ids['caiva-chat']}", json={"name": "caiva-chat", "connection_id": a,
                                                                      "model": "gpt-4o-mini"})
    assert r.status_code == 422


def test_a_mixed_backup_written_around_the_api_is_never_used(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    db = env["db"]
    db.get(AiGatewayRoute, ids["chat-default"]).fallbacks = [{"connection_id": caiva, "model": "gpt-4o"}]
    db.commit()
    asked = by_model(env, {"gpt-4o-mini": httpx.Response(503, json={"error": {"message": "down"}}),
                           "gpt-4o": httpx.Response(200, json=_answer())})
    with pytest.raises(Exception):
        sdk(env, _key(env)).chat.completions.create(model="chat-default", messages=HI)   # an unbound key
    assert asked == ["gpt-4o-mini"]
    (row,) = rows(env)
    assert row.outcome == "error" and row.failovers == 0 and row.connection_id == a


# ─── when and in what order ──────────────────────────────────────────────────

def test_backups_are_tried_in_order_on_5xx_429_and_connection_errors(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _fallbacks(env, ids["chat-default"], (a, "gpt-4.1-mini"), (b, "gpt-4.1-nano"))
    asked = by_model(env, {"gpt-4o-mini": httpx.Response(503, json={"error": {"message": "overloaded"}}),
                           "gpt-4.1-mini": httpx.Response(429, json={"error": {"message": "slow down"}}),
                           "gpt-4.1-nano": httpx.Response(200, json=_answer("From B", model="gpt-4.1-nano"))})
    out = sdk(env, _key(env)).chat.completions.create(model="chat-default", messages=HI)   # unbound: both accounts
    assert out.choices[0].message.content == "From B" and out.model == "chat-default"
    assert asked == ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1-nano"]
    (row,) = rows(env)
    assert (row.outcome, row.connection_id, row.model, row.failovers) == ("ok", b, "gpt-4.1-nano", 2)
    assert [(t["model"], t["error_class"], t["status"]) for t in row.attempts] == [
        ("gpt-4o-mini", "upstream_upstream", 503), ("gpt-4.1-mini", "upstream_rate_limited", 429)]
    assert row.attempts[0]["connection_id"] == a and row.attempts[0]["message"]

    asked.clear()
    env["handler"] = None
    asked = by_model(env, {"gpt-4o-mini": httpx.ConnectError("refused"),
                           "gpt-4.1-mini": httpx.ReadTimeout("slow"),
                           "gpt-4.1-nano": httpx.Response(200, json=_answer())})
    sdk(env, _key(env)).chat.completions.create(model="chat-default", messages=HI)
    assert [t["error_class"] for t in rows(env)[-1].attempts] == ["upstream_network", "upstream_timeout"]


def test_a_request_error_is_not_retried_and_the_last_failure_is_the_answer(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _fallbacks(env, ids["chat-default"], (a, "gpt-4.1-mini"))
    asked = by_model(env, {"gpt-4o-mini": httpx.Response(400, json={"error": {"message": "bad"}}),
                           "gpt-4.1-mini": httpx.Response(200, json=_answer())})
    with pytest.raises(Exception):
        sdk(env, _key(env)).chat.completions.create(model="chat-default", messages=HI)
    assert asked == ["gpt-4o-mini"] and rows(env)[-1].failovers == 0

    asked = by_model(env, {"gpt-4o-mini": httpx.Response(500, json={"error": {"message": "x"}}),
                           "gpt-4.1-mini": httpx.Response(502, json={"error": {"message": "y"}})})
    with pytest.raises(Exception) as exc:
        sdk(env, _key(env)).chat.completions.create(model="chat-default", messages=HI)
    assert getattr(exc.value, "status_code", None) == 502
    row = rows(env)[-1]
    assert (row.outcome, row.model, row.failovers, row.error_class) == ("error", "gpt-4.1-mini", 1, "upstream_upstream")


def test_a_bound_key_only_fails_over_inside_its_account_and_its_ticked_models(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _fallbacks(env, ids["chat-default"], (b, "gpt-4.1-nano"), (a, "gpt-4.1-mini"))
    answers = {"gpt-4o-mini": httpx.Response(503, json={"error": {"message": "down"}}),
               "gpt-4.1-mini": httpx.Response(200, json=_answer()), "gpt-4.1-nano": httpx.Response(200, json=_answer())}
    asked = by_model(env, answers)
    sdk(env, _key(env, connection_id=a)).chat.completions.create(model="chat-default", messages=HI)
    assert asked == ["gpt-4o-mini", "gpt-4.1-mini"]          # B is skipped: a key spends one account only
    asked = by_model(env, answers)
    with pytest.raises(Exception):                          # chat-backup not ticked for this key
        sdk(env, _key(env, connection_id=a, allowed_routes=["chat-default"])).chat.completions.create(
            model="chat-default", messages=HI)
    assert asked == ["gpt-4o-mini"]


def test_caivas_own_model_fails_over_to_its_other_model(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _fallbacks(env, ids["caiva-chat"], (caiva, "gpt-4o"))
    asked = by_model(env, {"gpt-4o-mini": httpx.Response(529, json={"error": {"message": "busy"}}),
                           "gpt-4o": httpx.Response(200, json=_answer())})
    sdk(env, _key(env, connection_id=caiva)).chat.completions.create(model="caiva-chat", messages=HI)
    assert asked == ["gpt-4o-mini", "gpt-4o"]
    assert (rows(env)[-1].connection_id, rows(env)[-1].model) == (caiva, "gpt-4o")


# ─── streams and embeddings ──────────────────────────────────────────────────

def _stream(state, key):
    return list(sdk(state, key).chat.completions.create(model="chat-default", stream=True, messages=HI))


def test_a_stream_fails_over_before_its_first_byte(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _fallbacks(env, ids["chat-default"], (a, "gpt-4.1-mini"))
    sse = httpx.Response(200, text=_sse(["Hel", "lo"]), headers={"content-type": "text/event-stream"})
    for buffered in (True, False):                          # default rules buffer the answer; then pass through
        if not buffered:
            no_answer_rules(env)
        asked = by_model(env, {"gpt-4o-mini": httpx.Response(503, json={"error": {"message": "down"}}), "gpt-4.1-mini": sse})
        chunks = _stream(env, _key(env))
        assert "".join(c.choices[0].delta.content or "" for c in chunks if c.choices) == "Hello"
        assert asked == ["gpt-4o-mini", "gpt-4.1-mini"]
        row = rows(env)[-1]
        assert row.guardrail_mode == ("buffered" if buffered else "observed")
        assert (row.outcome, row.model, row.failovers) == ("ok", "gpt-4.1-mini", 1)


def test_a_stream_never_fails_over_once_it_started(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    no_answer_rules(env)                                    # passed through: the first chunk reaches the app at once
    _fallbacks(env, ids["chat-default"], (a, "gpt-4.1-mini"))
    broken = ("data: " + json.dumps({"id": "c", "model": "gpt-4o-mini", "choices": [
        {"index": 0, "delta": {"content": "Hel"}, "finish_reason": None}]}) + "\n\n"
        + "data: " + json.dumps({"error": {"message": "overloaded", "type": "server_error"}}) + "\n\n")
    asked = by_model(env, {"gpt-4o-mini": httpx.Response(200, text=broken, headers={"content-type": "text/event-stream"}),
                           "gpt-4.1-mini": httpx.Response(200, text=_sse(["never"]),
                                                          headers={"content-type": "text/event-stream"})})
    with pytest.raises(Exception):
        _stream(env, _key(env))
    assert asked == ["gpt-4o-mini"]
    row = rows(env)[-1]
    assert (row.outcome, row.model, row.failovers, row.error_class) == ("error", "gpt-4o-mini", 0, "upstream_upstream")


def test_embeddings_never_fail_over_to_another_model(env, monkeypatch):
    """Another model's vectors have another size and meaning: they would corrupt the caller's search index."""
    caiva, a, b, ids = accounts(env, monkeypatch)
    _fallbacks(env, ids["chat-default"], (a, "gpt-4.1-mini"))
    vec = {"object": "list", "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
           "model": "gpt-4.1-mini", "usage": {"prompt_tokens": 2, "total_tokens": 2}}
    asked = by_model(env, {"gpt-4o-mini": httpx.Response(500, json={"error": {"message": "x"}}),
                           "gpt-4.1-mini": httpx.Response(200, json=vec)})
    with pytest.raises(Exception):
        sdk(env, _key(env)).embeddings.create(model="chat-default", input="hello")
    assert asked == ["gpt-4o-mini"] and rows(env)[-1].failovers == 0


# ─── the log, health and alerts ──────────────────────────────────────────────

def test_the_log_health_and_alerts_count_failovers(env, monkeypatch):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _fallbacks(env, ids["chat-default"], (b, "gpt-4.1-nano"))
    by_model(env, {"gpt-4o-mini": httpx.Response(503, json={"error": {"message": "down"}}),
                   "gpt-4.1-nano": httpx.Response(200, json=_answer())})
    key = _key(env)
    for _ in range(3):
        sdk(env, key).chat.completions.create(model="chat-default", messages=HI)
    items = api(env).get("/ai-gateway/requests").json()["items"]
    assert [x["failovers"] for x in items] == [1, 1, 1]
    detail = api(env).get(f"/ai-gateway/requests/{items[0]['id']}").json()
    assert detail["account"]["name"] == "Second OpenAI"                        # the account that answered
    assert detail["attempts"][0]["account"] == "Your account: Our OpenAI" and detail["attempts"][0]["status"] == 503

    h = health.health(env["dbs"]["bank-a"](), 1)
    route = next(r for r in h["routes"] if r["id"] == "chat-default")
    assert route["failovers"] == 3 and route["errors"] == 0                    # the app got its answers
    conn_a = next(r for r in h["connections"] if r["id"] == a)
    assert (conn_a["failovers"], conn_a["errors"], conn_a["errors_by_class"]) == (3, 3, {"upstream_upstream": 3})
    model_a = next(r for r in h["models"] if r["id"] == "gpt-4o-mini")
    assert model_a["failovers"] == 3

    r = api(env).put("/ai-gateway/settings/alerts", json={**api(env).get("/ai-gateway/settings").json()["alerts"],
                                                           "spike_min_calls": 3, "spike_error_pct": 50})
    assert r.status_code == 200, r.text
    env["alerts"].clear()
    sdk(env, key).chat.completions.create(model="chat-default", messages=HI)
    assert any("failed 100%" in s for s in env["alerts"])


def test_postgres_gains_the_failover_columns_and_counts_them():
    """An existing database (tables made before gap 7) gets the new columns at start (ensure_columns), and the
    failover count used by alerts and the log reads back on Postgres."""
    from datetime import datetime
    from sqlalchemy import func, inspect as sa_inspect, text
    from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayRequest as R, ensure_columns
    from grc.models import Tenant
    from tests.pg_scratch import scratch_session
    with scratch_session() as db:
        eng = db.get_bind()
        for m in (Tenant, AiGatewayKey, AiGatewayRoute, R):
            m.__table__.create(eng)
        with eng.begin() as c:
            c.execute(text("ALTER TABLE grc_ai_gateway_routes DROP COLUMN fallbacks"))
            c.execute(text("ALTER TABLE grc_ai_gateway_requests DROP COLUMN attempts, DROP COLUMN failovers"))
        ensure_columns(eng)
        cols = {t: {c["name"] for c in sa_inspect(eng).get_columns(t)}
                for t in ("grc_ai_gateway_routes", "grc_ai_gateway_requests")}
        assert "fallbacks" in cols["grc_ai_gateway_routes"]
        assert {"attempts", "failovers"} <= cols["grc_ai_gateway_requests"]
        now = datetime.utcnow()
        db.add_all([R(tenant_id=1, request_id="gw_a", endpoint="chat", status_code=200, outcome="ok", created_at=now,
                      attempts=[{"model": "gpt-4o-mini", "error_class": "upstream_upstream"}], failovers=1),
                    R(tenant_id=1, request_id="gw_b", endpoint="chat", status_code=200, outcome="ok", created_at=now,
                      failovers=0)])
        db.commit()
        assert db.query(func.count(R.id)).filter(R.failovers > 0).scalar() == 1
        assert db.query(R).filter_by(request_id="gw_a").one().attempts[0]["model"] == "gpt-4o-mini"


# ─── load balancing ("Spread calls") ─────────────────────────────────────────

def _spread(state, route_id, balance, *targets):
    return api(state).put(f"/ai-gateway/routes/{route_id}/fallbacks", json={
        "targets": [{"connection_id": c, "model": m} for c, m in targets], "balance": balance})


@pytest.fixture
def fresh_turns():
    from grc.ai_gateway.customer import proxy
    proxy._turns.clear()
    proxy._speed_ms.clear()
    yield proxy
    proxy._turns.clear()
    proxy._speed_ms.clear()


def test_even_takes_turns_and_logs_the_model_used(env, monkeypatch, fresh_turns):
    caiva, a, b, ids = accounts(env, monkeypatch)
    r = _spread(env, ids["chat-default"], "even", (a, "gpt-4.1-mini"))
    assert r.status_code == 200 and r.json()["balance"] == "even"
    asked = by_model(env, {m: httpx.Response(200, json=_answer()) for m in ("gpt-4o-mini", "gpt-4.1-mini")})
    key = _key(env)
    for _ in range(4):
        sdk(env, key).chat.completions.create(model="chat-default", messages=HI)
    assert asked == ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o-mini", "gpt-4.1-mini"]
    assert [x.model for x in rows(env)[-4:]] == asked and all(not x.failovers for x in rows(env)[-4:])


def test_a_spread_call_still_fails_over_to_the_rest(env, monkeypatch, fresh_turns):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _spread(env, ids["chat-default"], "even", (a, "gpt-4.1-mini"))
    asked = by_model(env, {"gpt-4o-mini": httpx.Response(200, json=_answer()),
                           "gpt-4.1-mini": httpx.Response(503, json={"error": {"message": "down"}})})
    key = _key(env)
    sdk(env, key).chat.completions.create(model="chat-default", messages=HI)
    sdk(env, key).chat.completions.create(model="chat-default", messages=HI)    # its turn: down, so the other answers
    assert asked == ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o-mini"] and rows(env)[-1].failovers == 1


def test_fastest_goes_to_the_quickest_lately(env, monkeypatch, fresh_turns):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _spread(env, ids["chat-default"], "fastest", (a, "gpt-4.1-mini"))
    fresh_turns._speed_ms.update({(a, "gpt-4o-mini"): 900.0, (a, "gpt-4.1-mini"): 200.0})
    asked = by_model(env, {m: httpx.Response(200, json=_answer()) for m in ("gpt-4o-mini", "gpt-4.1-mini")})
    sdk(env, _key(env)).chat.completions.create(model="chat-default", messages=HI)
    assert asked == ["gpt-4.1-mini"]


def test_a_bound_key_spreads_only_inside_its_account(env, monkeypatch, fresh_turns):
    caiva, a, b, ids = accounts(env, monkeypatch)
    _spread(env, ids["chat-default"], "even", (b, "gpt-4.1-nano"))
    asked = by_model(env, {m: httpx.Response(200, json=_answer()) for m in ("gpt-4o-mini", "gpt-4.1-nano")})
    key = _key(env, connection_id=a)
    for _ in range(3):
        sdk(env, key).chat.completions.create(model="chat-default", messages=HI)
    assert asked == ["gpt-4o-mini"] * 3


def test_spread_is_off_without_backups_and_bad_modes_are_refused(env, monkeypatch, fresh_turns):
    caiva, a, b, ids = accounts(env, monkeypatch)
    assert _spread(env, ids["chat-default"], "even").json()["balance"] == "off"
    assert _spread(env, ids["chat-default"], "random", (a, "gpt-4.1-mini")).status_code == 422
    _spread(env, ids["chat-default"], "fastest", (a, "gpt-4.1-mini"))
    assert _fallbacks(env, ids["chat-default"], (a, "gpt-4.1-mini")).json()["balance"] == "fastest"   # kept when not sent
