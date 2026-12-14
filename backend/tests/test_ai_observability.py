"""AI Observability (plan §8.27): OTLP ingest of a Claude-Code-shaped trace (invoke_agent > chat, execute_tool,
chat) and its metrics, as protobuf and JSON; auth before the body is read; the size cap; the rate limit; tokens and
cost from metrics when spans have none; masking and the text-off default; inventory linking (registered, agent-owned,
unregistered); each governance rule raising a finding; tenant isolation; delete and retention; review, datasets and
eval jobs. Two sqlite tenant databases; nothing leaves the process."""
import os

os.environ.setdefault("SESSION_SECRET", "test-ai-observability-throwaway")

import base64
import copy
import gzip
import json
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from grc.ai_gateway.customer import keys as GK, limits
from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayPayload, AiGatewayRequest
from grc.models import (AuditLog, GRCUser, ITAsset, Permission, Role, RolePermission, Tenant, UserRole,
                        Vulnerability, VulnerabilityAssetLink, get_db)
from grc.modules.ai_evaluations.models import (AiEvalDataset, AiEvalDatasetVersion, AiEvalExperiment, AiEvalResult,
                                               AiEvalScorer)
from grc.modules.ai_inventory.models import AiApproval
from grc.modules.ai_inventory.service import _items_of, row_id
from grc.modules.ai_models.models import AiModelConnection
from grc.modules.ai_observability import evals, link, otlp, retention, router as R, router_ingest as RI
from grc.modules.ai_observability.models import (AiObsEvalJob, AiObsKey, AiObsMetricPoint, AiObsNetUsage, AiObsPayload,
                                                 AiObsReviewQueue, AiObsRuleHit, AiObsSession, AiObsSource, AiObsSpan,
                                                 AiObsTurn)
from grc.modules.contracts.models import Contract
from grc.modules.workflows.models import WfEvent
from grc.routers.admin_router import get_current_tenant_user, get_tenant_db

from tests.ai_inventory_db import collect, stub_pentest

ADMIN = "admin@acme.test"
SECRET = "AKIAIOSFODNN7EXAMPLE"            # AWS's documented example key id, not a real key
MAIL = "jane.roe@example.com"
MODEL = "claude-sonnet-4-5"
TABLES = [Tenant, GRCUser, Role, UserRole, Permission, RolePermission, AuditLog, ITAsset, Vulnerability,
          VulnerabilityAssetLink, AiApproval, WfEvent, Contract, AiModelConnection, AiEvalDataset, AiEvalDatasetVersion,
          AiEvalScorer, AiEvalExperiment, AiEvalResult, AiGatewayKey, AiGatewayRequest, AiGatewayPayload, AiObsKey,
          AiObsSource, AiObsSession, AiObsTurn, AiObsSpan, AiObsPayload, AiObsMetricPoint, AiObsRuleHit, AiObsEvalJob,
          AiObsReviewQueue, AiObsNetUsage]


# ─── fixtures ────────────────────────────────────────────────────────────────

def _tenant_db(slug, tid):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")      # SAVEPOINT needs SQLAlchemy to emit BEGIN (documented pysqlite recipe)
    def _connect(dbapi_conn, _rec):
        dbapi_conn.isolation_level = None

    @event.listens_for(eng, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

    ITAsset.metadata.create_all(eng, tables=[m.__table__ for m in TABLES])
    make = sessionmaker(bind=eng, expire_on_commit=False)
    with make() as s:
        s.add(Tenant(id=tid, name=slug.title(), slug=slug, primary_contact_email=ADMIN, settings={}))
        s.add_all([GRCUser(id=1, username="admin", email=ADMIN), GRCUser(id=2, username="viewer", email="v@acme.test")])
        s.add(ITAsset(tenant_id=tid, name="ws01", host_name="ws01", asset_type="server", ip_address="10.0.0.5"))
        s.commit()
    return make


@pytest.fixture
def env(monkeypatch):
    dbs = {"acme": _tenant_db("acme", 1), "beta": _tenant_db("beta", 2)}
    monkeypatch.setattr(GK, "open_session", lambda slug: dbs[slug]() if slug in dbs else None)
    monkeypatch.setattr(limits, "_redis", lambda: None)
    RI._local_windows.clear()
    RI._negative.clear()
    stub_pentest(monkeypatch)
    app = FastAPI()
    app.include_router(R.router)
    app.include_router(RI.router)
    state = {"dbs": dbs, "app": app}
    use(state, "acme", 1)
    yield state


def use(state, slug, user_id):
    """Admin API as this tenant's user: one fresh session per request (the ingest opens its own)."""
    make, app = state["dbs"][slug], state["app"]

    def _db():
        s = make()
        try:
            yield s
        finally:
            s.close()

    def _tdb(db: Session = Depends(get_db)):
        return db

    def _user():
        with make() as s:
            return s.get(GRCUser, user_id)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_tenant_db] = _tdb
    app.dependency_overrides[get_current_tenant_user] = _user
    state["slug"] = slug
    state["client"] = TestClient(app)
    return state["client"]


def q(state, fn, slug=None):
    """Run fn(session) on a fresh session of the tenant and close it (never leave a transaction open)."""
    with state["dbs"][slug or state["slug"]]() as s:
        return fn(s)


def new_key(state, **body):
    r = state["client"].post("/ai-observability/keys", json={"name": "Dev laptops", **body})
    assert r.status_code == 201, r.text
    return r.json()["key"]


def settings(state, **changes):
    c = state["client"]
    cur = c.get("/ai-observability/settings").json()
    body = {k: cur[k] for k in ("capture_text", "pii_mask", "retention_days", "payload_retention_days", "rules")}
    rules = {**body["rules"], **changes.pop("rules", {})}
    r = c.put("/ai-observability/settings", json={**body, **changes, "rules": rules})
    assert r.status_code == 200, r.text


def grant_view(state, user_id=2):
    def go(db):
        perm, role = Permission(name=R.VIEW, resource="assets", action="view"), Role(name="AI viewer")
        db.add_all([perm, role])
        db.flush()
        db.add_all([RolePermission(role_id=role.id, permission_id=perm.id),
                    UserRole(user_id=user_id, role_id=role.id, tenant_id=db.query(Tenant).first().id)])
        db.commit()
    q(state, go)


# ─── OTLP payloads ───────────────────────────────────────────────────────────

def kv(d):
    out = []
    for k, v in d.items():
        val = {"boolValue": v} if isinstance(v, bool) else {"intValue": str(v)} if isinstance(v, int) \
            else {"doubleValue": v} if isinstance(v, float) else {"stringValue": str(v)}
        out.append({"key": k, "value": val})
    return out


def trace(*, service="claude-code", host="ws01", session="sess-1", model=MODEL, tool="Bash", prompt=None, reply=None,
          user=MAIL, cost=None, tokens=True):
    """invoke_agent > chat, execute_tool, chat: the shape Claude Code's (and the gen_ai conventions') traces take."""
    t0, tid = time.time_ns() - 5_000_000_000, uuid.uuid4().hex

    def span(sid, parent, name, start, dur, a, status=None):
        sp = {"traceId": tid, "spanId": sid * 8, "name": name, "kind": 1, "attributes": kv(a),
              "startTimeUnixNano": str(t0 + start * 1_000_000), "endTimeUnixNano": str(t0 + (start + dur) * 1_000_000)}
        if parent:
            sp["parentSpanId"] = parent * 8
        if status:
            sp["status"] = status
        return sp
    chat1 = {"gen_ai.operation.name": "chat", "gen_ai.request.model": model}
    if tokens:
        chat1.update({"gen_ai.usage.input_tokens": 1200, "gen_ai.usage.output_tokens": 300,
                      "gen_ai.usage.cache_read_input_tokens": 800})
    if cost is not None:
        chat1["gen_ai.usage.cost"] = cost
    if prompt:
        chat1["gen_ai.prompt"] = prompt
    if reply:
        chat1["gen_ai.completion"] = reply
    chat2 = {"gen_ai.operation.name": "chat", "gen_ai.request.model": model}
    if tokens:
        chat2.update({"gen_ai.usage.input_tokens": 1500, "gen_ai.usage.output_tokens": 200})
    spans = [span("a1", None, "invoke_agent claude-code", 0, 4000,
                  {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "claude-code", "session.id": session,
                   "user.email": user}),
             span("b2", "a1", f"chat {model}", 10, 1500, chat1),
             span("c3", "a1", f"execute_tool {tool}", 1600, 300,
                  {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool, "gen_ai.tool.call.arguments": "ls -la"}),
             span("d4", "a1", f"chat {model}", 2000, 1800, chat2)]
    res = {"service.name": service, "service.version": "2.1.0"}
    if host:
        res["host.name"] = host
    return {"resourceSpans": [{"resource": {"attributes": kv(res)},
                               "scopeSpans": [{"scope": {"name": "com.anthropic.claude_code"}, "spans": spans}]}]}


def metrics(*, service="claude-code", host="ws02", session="sess-m", tokens=(1000, 250), cost=0.5, start=None):
    """Claude Code's metrics: cumulative claude_code.token.usage (by type) and claude_code.cost.usage."""
    now = time.time_ns()
    start = start or now - 60_000_000_000

    def pt(v, a):
        return {"attributes": kv({"model": MODEL, "session.id": session, **a}), "startTimeUnixNano": str(start),
                "timeUnixNano": str(now), "asDouble": float(v)}

    def m(name, unit, points):
        return {"name": name, "unit": unit, "sum": {"aggregationTemporality": 2, "isMonotonic": True, "dataPoints": points}}
    return {"resourceMetrics": [{"resource": {"attributes": kv({"service.name": service, "host.name": host})},
                                 "scopeMetrics": [{"scope": {"name": "com.anthropic.claude_code"}, "metrics": [
                                     m("claude_code.token.usage", "tokens", [pt(tokens[0], {"type": "input"}),
                                                                              pt(tokens[1], {"type": "output"})]),
                                     m("claude_code.cost.usage", "USD", [pt(cost, {})])]}]}]}


def to_proto(kind, data):
    """The same request as OTLP protobuf (proto JSON carries ids as base64, OTLP JSON as hex)."""
    pytest.importorskip("opentelemetry.proto")
    from google.protobuf.json_format import ParseDict
    from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    d = copy.deepcopy(data)

    def fix(o):
        if isinstance(o, dict):
            for k in ("traceId", "spanId", "parentSpanId"):
                if o.get(k):
                    o[k] = base64.b64encode(bytes.fromhex(o[k])).decode()
            for v in o.values():
                fix(v)
        elif isinstance(o, list):
            for v in o:
                fix(v)
    fix(d)
    cls = {"traces": ExportTraceServiceRequest, "metrics": ExportMetricsServiceRequest, "logs": ExportLogsServiceRequest}[kind]
    return ParseDict(d, cls()).SerializeToString()


def post(state, kind, data, key, *, proto=False, headers=None):
    body = to_proto(kind, data) if proto else json.dumps(data).encode()
    h = {"Authorization": f"Bearer {key}", "Content-Type": "application/x-protobuf" if proto else "application/json",
         **(headers or {})}
    return state["client"].post(f"/otel/v1/{kind}", content=body, headers=h)


def ok(r):
    assert r.status_code == 200, r.text
    return r


def made(r):
    assert r.status_code == 201, r.text
    return r


def vulns(state, slug=None):
    return q(state, lambda db: db.query(Vulnerability).filter(Vulnerability.source == "otel:ai").all(), slug)


def hits(state, rule=None, slug=None):
    def go(db):
        qq = db.query(AiObsRuleHit)
        return (qq.filter(AiObsRuleHit.rule == rule) if rule else qq).all()
    return q(state, go, slug)


def host(state, slug=None):
    return q(state, lambda db: db.query(ITAsset).filter(ITAsset.name == "ws01").first(), slug)


# ─── ingest: protobuf and JSON ───────────────────────────────────────────────

@pytest.mark.parametrize("proto", [False, True])
def test_claude_code_trace_and_metrics_are_stored(env, proto):
    key = new_key(env)
    r = ok(post(env, "traces", trace(), key, proto=proto))
    assert r.headers["content-type"].startswith("application/x-protobuf" if proto else "application/json")
    ok(post(env, "metrics", metrics(host="ws01", session="sess-1"), key, proto=proto))

    def check(db):
        src = db.query(AiObsSource).one()
        assert (src.service_name, src.host_name, src.has_traces, src.models_seen) == ("claude-code", "ws01", True, [MODEL])
        sess = db.query(AiObsSession).one()
        assert sess.session_key == "sess-1" and sess.turns == 1 and sess.tokens_in == 2700 and sess.tokens_out == 500
        turn = db.query(AiObsTurn).one()
        assert turn.spans == 4 and turn.tool_calls == 1 and turn.model == MODEL and turn.status == "ok"
        kinds = sorted(s.kind for s in db.query(AiObsSpan).all())
        assert kinds == ["chat", "chat", "execute_tool", "invoke_agent"]
        chat = db.query(AiObsSpan).filter(AiObsSpan.kind == "chat", AiObsSpan.tokens_in == 1200).one()
        assert chat.cost_source == "priced" and chat.cost_usd > 0 and chat.cache_read == 800 and chat.parent_span_id == "a1" * 8
        assert db.query(AiObsSpan).filter(AiObsSpan.kind == "execute_tool").one().tool_name == "Bash"
        assert db.query(AiObsMetricPoint).count() == 3
        assert db.query(AiObsKey).one().last_used_at is not None
    q(env, check)
    ins = env["client"].get("/ai-observability/insights?range=24h").json()
    assert ins["totals"]["traces"] == 1 and ins["totals"]["tokens"] == 3200 and ins["totals"]["cost_usd"] > 0
    assert ins["latency_by_model"][0]["model"] == MODEL and ins["by_model"][0]["model"] == MODEL
    detail = env["client"].get(f"/ai-observability/sessions/{q(env, lambda db: db.query(AiObsSession).one().id)}").json()
    steps = detail["turns"][0]["steps"]
    assert len(steps) == 4 and detail["cards"]["cache_share"] is not None


def test_a_retried_batch_is_not_counted_twice(env):
    key = new_key(env)
    t = trace()
    ok(post(env, "traces", t, key))
    ok(post(env, "traces", t, key))
    assert q(env, lambda db: (db.query(AiObsSpan).count(), db.query(AiObsTurn).one().tokens_in)) == (4, 2700)


def test_logs_become_steps_only_for_sources_without_traces(env):
    key = new_key(env)
    now = str(time.time_ns())

    def rec(name, a):
        return {"timeUnixNano": now, "body": {"stringValue": f"claude_code.{name}"},
                "attributes": kv({"event.name": name, "session.id": "sess-l", "prompt.id": "p1", **a})}
    logs = {"resourceLogs": [{"resource": {"attributes": kv({"service.name": "claude-code", "host.name": "ws01"})},
                              "scopeLogs": [{"logRecords": [
                                  rec("user_prompt", {"prompt_length": 12}),
                                  rec("api_request", {"model": MODEL, "input_tokens": 10, "output_tokens": 5,
                                                      "cost_usd": 0.01, "duration_ms": 900}),
                                  rec("tool_result", {"tool_name": "Read", "success": "true", "duration_ms": 20})]}]}]}
    ok(post(env, "logs", logs, key))
    assert q(env, lambda db: sorted(s.kind for s in db.query(AiObsSpan).all())) == ["chat", "execute_tool", "invoke_agent"]
    ok(post(env, "traces", trace(), key))
    ok(post(env, "logs", logs, key))                  # the source now sends traces: events are not stored again
    assert q(env, lambda db: db.query(AiObsSpan).count()) == 3 + 4


# ─── auth, size, rate ────────────────────────────────────────────────────────

def test_the_key_is_checked_before_the_body_is_read(env, monkeypatch):
    key = new_key(env)

    async def boom(request):
        raise AssertionError("the body was read before the key was checked")
    monkeypatch.setattr(RI, "_read", boom)
    c = env["client"]
    for h in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer cok_acme." + "x" * 43},
              {"Authorization": "Bearer cok_nosuch." + "x" * 43}, {"Authorization": f"Token {key}"},
              {"Authorization": f"Bearer {key}", "x-tenant-slug": "beta"}):
        r = c.post("/otel/v1/traces", content=b"\x00garbage", headers={"Content-Type": "application/x-protobuf", **h})
        assert r.status_code == 401 and r.json() == {"error": "invalid ingest key"}, h
    assert q(env, lambda db: db.query(AiObsKey).one().key_hash) != key and key not in json.dumps(
        c.get("/ai-observability/keys").json())


def test_basic_auth_and_revoke(env):
    key = new_key(env)
    basic = base64.b64encode(f"otel:{key}".encode()).decode()
    ok(post(env, "traces", trace(), key, headers={"Authorization": f"Basic {basic}"}))
    kid = env["client"].get("/ai-observability/keys").json()["keys"][0]["id"]
    assert env["client"].post(f"/ai-observability/keys/{kid}/revoke").json()["state"] == "revoked"
    assert post(env, "traces", trace(), key).status_code == 401


def test_size_cap_on_declared_streamed_and_inflated_bodies(env, monkeypatch):
    key = new_key(env)
    monkeypatch.setattr(RI, "MAX_BODY_BYTES", 1000)
    monkeypatch.setattr(otlp, "MAX_BODY_BYTES", 1000)
    c = env["client"]
    big = json.dumps({"resourceSpans": [], "pad": "x" * 2000}).encode()
    r = c.post("/otel/v1/traces", content=big, headers={"Content-Type": "application/json"})   # no key: size first
    assert r.status_code == 413
    r = c.post("/otel/v1/traces", content=iter([big[:600], big[600:]]),
               headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    assert r.status_code == 413
    bomb = gzip.compress(b" " * 5000)
    r = c.post("/otel/v1/traces", content=bomb, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                                          "Content-Encoding": "gzip"})
    assert len(bomb) < 1000 and r.status_code == 413


def test_malformed_and_too_deep_bodies_are_400(env):
    key = new_key(env)
    c = env["client"]
    h = {"Authorization": f"Bearer {key}"}
    assert c.post("/otel/v1/traces", content=b"{not json", headers={**h, "Content-Type": "application/json"}).status_code == 400
    assert c.post("/otel/v1/traces", content=b"[" * 100_000, headers={**h, "Content-Type": "application/json"}).status_code == 400
    assert c.post("/otel/v1/traces", content=b"\xff\x01garbage",
                  headers={**h, "Content-Type": "application/x-protobuf"}).status_code in (400, 415)
    assert c.post("/otel/v1/traces", content=b"x", headers={**h, "Content-Type": "text/plain"}).status_code == 415


def test_rate_limit_per_key_local_and_redis(env, monkeypatch):
    monkeypatch.setattr(RI, "time", SimpleNamespace(time=lambda: 1_800_000_030.0))
    key = new_key(env, rpm_limit=2)
    other = new_key(env)
    assert [post(env, "metrics", metrics(), key).status_code for _ in range(3)] == [200, 200, 429]
    r = post(env, "metrics", metrics(), key)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    ok(post(env, "metrics", metrics(), other))         # limits are per key

    class Pipe:
        def __init__(self, store):
            self.store, self.ops = store, []

        def incrby(self, k, n):
            self.ops.append((k, n))

        def expire(self, k, s):
            pass

        def execute(self):
            for k, n in self.ops:
                self.store[k] = self.store.get(k, 0) + n
            return [self.store[self.ops[0][0]], True]
    store = {}
    monkeypatch.setattr(limits, "_redis", lambda: SimpleNamespace(pipeline=lambda: Pipe(store)))
    key3 = new_key(env, rpm_limit=1)
    assert [post(env, "metrics", metrics(), key3).status_code for _ in range(2)] == [200, 429]
    assert any(k.startswith("aiobs:acme:") for k in store)


# ─── tokens and cost from metrics ────────────────────────────────────────────

def test_tokens_and_cost_come_from_metrics_when_spans_have_none(env):
    key = new_key(env)
    start = time.time_ns() - 120_000_000_000
    ok(post(env, "metrics", metrics(tokens=(1000, 250), cost=0.5, start=start), key))
    ok(post(env, "metrics", metrics(tokens=(1600, 300), cost=0.8, start=start), key))   # cumulative: deltas stored
    ins = env["client"].get("/ai-observability/insights?range=24h").json()
    assert ins["totals"]["tokens"] == 1900 and ins["totals"]["cost_usd"] == pytest.approx(0.8)
    assert ins["totals"]["tokens_in"] == 1600 and ins["totals"]["tokens_out"] == 300
    # a trace source with no usage attributes falls back to its own metrics, never to 0
    ok(post(env, "traces", trace(host="ws03", session="sess-x", tokens=False), key))
    ok(post(env, "metrics", metrics(host="ws03", session="sess-x", tokens=(400, 100), cost=0.2), key))
    row = next(s for s in env["client"].get("/ai-observability/insights?range=24h").json()["by_source"]
               if s["host_name"] == "ws03")
    assert row["tokens"] == 500 and row["cost_usd"] == pytest.approx(0.2), row


# ─── text capture and masking ────────────────────────────────────────────────

def test_text_is_off_by_default_and_users_are_hashed(env):
    key = new_key(env)
    ok(post(env, "traces", trace(prompt=f"deploy with {SECRET} and tell {MAIL}", reply="done"), key))

    def check(db):
        assert db.query(AiObsPayload).count() == 0 and db.query(AiObsTurn).one().has_content is False
        s = db.query(AiObsSession).one()
        assert s.user_hash and MAIL not in json.dumps({c.name: getattr(s, c.name) for c in s.__table__.columns}, default=str)
    q(env, check)
    assert len(hits(env, "data_leak")) == 1          # the leak is still seen; its text is not kept
    tid = q(env, lambda db: db.query(AiObsTurn).one().id)
    assert env["client"].get(f"/ai-observability/turns/{tid}/content").json()["status"] == "not_captured"


def test_captured_text_is_masked_and_cut(env):
    key = new_key(env)
    settings(env, capture_text=True, pii_mask=True)
    ok(post(env, "traces", trace(prompt=f"deploy with {SECRET} and mail {MAIL} " + "y" * 70_000, reply="done"), key))

    def check(db):
        rows = db.query(AiObsPayload).all()
        text = " ".join(p.text for p in rows)
        assert {p.role for p in rows} >= {"prompt", "reply", "tool_input"}
        assert SECRET not in text and MAIL not in text
        prompt = next(p for p in rows if p.role == "prompt")
        assert prompt.truncated and prompt.secrets_masked >= 1 and prompt.pii_masked
    q(env, check)
    tid = q(env, lambda db: db.query(AiObsTurn).one().id)
    got = env["client"].get(f"/ai-observability/turns/{tid}/content").json()
    assert got["status"] == "available" and SECRET not in json.dumps(got)
    audits = q(env, lambda db: db.query(AuditLog).filter(AuditLog.resource_type == "ai_observability_turn").all())
    assert len(audits) == 1 and "deploy with" not in json.dumps(
        {c.name: getattr(audits[0], c.name) for c in AuditLog.__table__.columns}, default=str)


# ─── inventory linking ───────────────────────────────────────────────────────

def test_known_tool_on_a_known_host_links_to_its_ai_item(env):
    key = new_key(env, allowed_hosts=["ws01"])
    h = host(env)
    q(env, lambda db: collect(db, db.get(ITAsset, h.id), [{"key": "cursor", "running": True}], "agent"))
    ok(post(env, "traces", trace(host="WS01"), key))                    # on the key's allowed hosts; case-insensitive

    def check(db):
        src = db.query(AiObsSource).one()
        assert src.host_asset_id == h.id and src.catalogue_key == "claude-code"
        assert src.ai_item_ref == row_id(h.id, {"key": "claude-code"})
        items = {i["key"]: i for i in _items_of(db.get(ITAsset, h.id))}
        assert "otel" in items["claude-code"]["sources"] and items["claude-code"]["models"][0]["name"] == MODEL
        assert items["cursor"]["status"] != "removed"          # an agent item the telemetry never mentions survives
    q(env, check)
    sources = env["client"].get("/ai-observability/sources").json()
    row = sources["sources"][0] if isinstance(sources, dict) else sources[0]
    assert row["host_asset_id"] == h.id


def test_an_item_another_collector_owns_is_linked_not_overwritten(env):
    key = new_key(env, allowed_hosts=["ws01"])
    h = host(env)
    q(env, lambda db: collect(db, db.get(ITAsset, h.id), [{"key": "claude-code", "running": True, "version": "1.0.0"}], "agent"))
    ok(post(env, "traces", trace(), key))

    def check(db):
        item = {i["key"]: i for i in _items_of(db.get(ITAsset, h.id))}["claude-code"]
        assert set(item["sources"]) == {"agent"} and item.get("version") == "1.0.0"
        assert db.query(AiObsSource).one().ai_item_ref == row_id(h.id, {"key": "claude-code"})
    q(env, check)


def test_unregistered_source_is_an_ai_item_with_an_approval(env):
    from grc.modules.ai_inventory import router as inv
    key = new_key(env)
    ok(post(env, "traces", trace(service="acme-support-bot", host="buildbox-9"), key))
    ok(post(env, "traces", trace(service="acme-support-bot", host="buildbox-9"), key))

    def check(db):
        src = db.query(AiObsSource).one()
        assert src.ai_item_ref == f"otel:{src.id}" and src.host_asset_id is None
        assert db.query(WfEvent).filter(WfEvent.name == link.UNREGISTERED_EVENT).count() == 1
        rows = inv._otel_rows(db, 1)
        assert len(rows) == 1 and rows[0]["needs_approval"] and rows[0]["approval"]["status"] == "unreviewed"
        return src.id
    sid = q(env, check)
    # one approval store: the source's own setter is gone, and its old column is not read
    r = env["client"].put(f"/ai-observability/sources/{sid}", json={"approval": "approved"})
    assert r.status_code == 410 and "AI tools" in r.text

    def decide(db):
        from grc.modules.ai_inventory.models import AiApproval
        db.query(AiObsSource).one().approval = "approved"              # a value stored before: ignored now
        db.add(AiApproval(tenant_id=1, catalogue_key="otel:acme-support-bot", asset_id=None, status="rejected"))
        db.commit()
    q(env, decide)
    assert q(env, lambda db: link.inventory_rows(db, 1)[0]["approval"]["status"]) == "rejected"
    src, = env["client"].get("/ai-observability/sources").json()["sources"]
    assert src["approval"] == "rejected"
    r = env["client"].put(f"/ai-observability/sources/{sid}", json={"budget_usd": 50})
    assert r.status_code == 200 and r.json()["budget_usd"] == 50 and r.json()["approval"] == "rejected"


# ─── governance rules → findings ─────────────────────────────────────────────

def test_model_outside_the_allow_list(env):
    key = new_key(env, allowed_hosts=["ws01"])
    settings(env, rules={"model_allowlist": {"enabled": True, "models": ["claude-haiku-*"]}})
    ok(post(env, "traces", trace(), key))
    assert len(hits(env, "model_allowlist")) == 1                       # one per (model, turn), not per chat step
    ok(post(env, "traces", trace(session="s2", model="gpt-4o"), key))
    v = vulns(env)                                                      # one "unlisted model" finding, names inside
    assert len(v) == 1 and v[0].title.startswith("AI model outside the allow-list: unlisted model")
    assert v[0].severity == "medium" and "gpt-4o" in v[0].evidence and MODEL in v[0].evidence
    settings(env, rules={"model_allowlist": {"enabled": True, "models": ["claude-*"]}})
    assert vulns(env)[0].status == "open"                               # gpt-4o is still unlisted
    settings(env, rules={"model_allowlist": {"enabled": True, "models": ["claude-*", "gpt-4o"]}})
    assert vulns(env)[0].status == "auto_closed_fixed"                  # every model it named is allowed now


def test_risky_tool_only_on_sensitive_hosts(env):
    key = new_key(env, allowed_hosts=["ws01"])
    ok(post(env, "traces", trace(), key))
    assert hits(env, "risky_tool") == []                                # a plain workstation
    h = host(env)

    def prod(db):
        db.get(ITAsset, h.id).environment = "production"
        db.commit()
    q(env, prod)
    ok(post(env, "traces", trace(session="sess-2"), key))
    hit = hits(env, "risky_tool")
    assert len(hit) == 1 and "production" in hit[0].detail and hit[0].host_asset_id == h.id and hit[0].vuln_id
    assert any(v.title.startswith("AI agent ran a risky tool") and v.severity == "high" for v in vulns(env))


def test_data_leak(env):
    key = new_key(env, allowed_hosts=["ws01"])
    ok(post(env, "traces", trace(prompt=f"use {SECRET}"), key))
    hit = hits(env, "data_leak")
    assert len(hit) == 1 and SECRET not in hit[0].detail
    v = [v for v in vulns(env) if v.title.startswith("Secret or personal data")]
    assert len(v) == 1 and SECRET not in (v[0].evidence or "")
    ev = env["client"].get("/ai-observability/evidence?rule=data_leak").json()
    assert ev["rows"][0]["finding_id"] == v[0].id and SECRET not in json.dumps(ev)
    csv = env["client"].get("/ai-observability/evidence?format=csv")
    assert csv.status_code == 200 and "data_leak" in csv.text


def test_data_leak_names_cnic_and_iban(env):
    """A chat holding a CNIC and an IBAN (made-up numbers) is flagged with those labels, not as a card number."""
    key = new_key(env, allowed_hosts=["ws01"])
    ok(post(env, "traces", trace(prompt="CNIC 35202-1234567-1, IBAN PK36SCBL0000001123456702"), key))
    (hit,) = hits(env, "data_leak")
    assert "2 personal-data item(s): CNIC, IBAN" in hit.detail and "card" not in hit.detail
    assert "35202-1234567-1" not in hit.detail and "PK36SCBL" not in hit.detail


def test_budget_once_per_source_per_month(env):
    key = new_key(env, allowed_hosts=["ws01"])
    settings(env, rules={"budget": {"enabled": True, "usd_per_month": 0.001}})
    ok(post(env, "traces", trace(), key))
    ok(post(env, "traces", trace(session="sess-2"), key))
    hit = hits(env, "budget")
    assert len(hit) == 1 and "budget" in hit[0].detail
    assert any(v.title.startswith("AI tool over its monthly budget") for v in vulns(env))


def test_hits_without_a_host_are_kept_without_a_finding(env):
    key = new_key(env)
    ok(post(env, "traces", trace(host=None, prompt=f"use {SECRET}"), key))
    assert len(hits(env, "data_leak")) == 1 and vulns(env) == []


# ─── tenant isolation and permissions ────────────────────────────────────────

def test_tenants_never_see_each_others_telemetry(env):
    key = new_key(env)
    ok(post(env, "traces", trace(prompt=f"use {SECRET}"), key))
    sid = q(env, lambda db: db.query(AiObsSession).one().id)
    beta = use(env, "beta", 1)
    assert q(env, lambda db: db.query(AiObsSource).count(), "beta") == 0
    assert beta.get("/ai-observability/sessions?range=24h").json()["total"] == 0
    assert beta.get(f"/ai-observability/sessions/{sid}").status_code == 404
    assert beta.get("/ai-observability/insights").json()["totals"]["traces"] == 0
    assert beta.get("/ai-observability/evidence").json()["rows"] == []
    assert beta.post("/ai-observability/sessions/delete", json={"level": "session", "ids": [sid]}).json()["deleted"] == 0
    assert q(env, lambda db: db.query(AiObsSession).count(), "acme") == 1
    assert post(env, "traces", trace(), key, headers={"x-tenant-slug": "beta"}).status_code == 401


def test_permissions_view_and_edit(env):
    key = new_key(env)
    settings(env, capture_text=True)
    ok(post(env, "traces", trace(prompt="hello"), key))
    viewer = use(env, "acme", 2)
    assert viewer.get("/ai-observability/insights").status_code == 403
    grant_view(env)
    assert viewer.get("/ai-observability/insights").status_code == 200
    assert viewer.get("/ai-observability/onboarding").status_code == 200
    assert viewer.post("/ai-observability/keys", json={"name": "x"}).status_code == 403
    assert viewer.put("/ai-observability/settings", json={}).status_code in (403, 422)
    sid = q(env, lambda db: db.query(AiObsSession).one().id)
    tid = q(env, lambda db: db.query(AiObsTurn).one().id)
    assert viewer.delete(f"/ai-observability/sessions/{sid}").status_code == 403
    assert viewer.get(f"/ai-observability/turns/{tid}/content").json()["status"] == "restricted"
    assert "first_message" not in json.dumps(viewer.get("/ai-observability/sessions").json()["rows"][0]) or \
        viewer.get("/ai-observability/sessions").json()["rows"][0].get("first_message") is None


def test_onboarding_uses_a_placeholder_key(env):
    new_key(env)
    got = env["client"].get("/ai-observability/onboarding").json()
    text = json.dumps(got)
    assert R.PLACEHOLDER_KEY in text and "cok_acme." not in text
    assert {g["key"] for g in got["guides"]} >= {"claude-code", "github-copilot", "collector"}


# ─── delete and retention ────────────────────────────────────────────────────

def test_delete_content_then_session(env):
    key = new_key(env)
    settings(env, capture_text=True)
    ok(post(env, "traces", trace(prompt=f"secret plan {SECRET}"), key))
    sid = q(env, lambda db: db.query(AiObsSession).one().id)
    c = env["client"]
    assert c.delete(f"/ai-observability/sessions/{sid}?level=content").json() == {"deleted": 1, "level": "content"}

    def after_content(db):
        s = db.query(AiObsSession).one()
        assert db.query(AiObsPayload).count() == 0 and s.content_deleted_by == ADMIN and s.tokens_in == 2700
        return db.query(AiObsTurn).one().id
    tid = q(env, after_content)
    assert c.get(f"/ai-observability/turns/{tid}/content").json()["status"] == "deleted"
    assert c.delete(f"/ai-observability/sessions/{sid}?level=content").status_code == 409
    assert c.delete(f"/ai-observability/sessions/{sid}?level=session").json()["deleted"] == 1

    def after_session(db):
        assert (db.query(AiObsSession).count(), db.query(AiObsTurn).count(), db.query(AiObsSpan).count()) == (0, 0, 0)
        h = db.query(AiObsRuleHit).one()                                 # the evidence stays, unlinked
        assert h.session_id is None and h.turn_id is None
        audits = db.query(AuditLog).filter(AuditLog.resource_type == "ai_observability_session").all()
        assert len(audits) == 2
        blob = json.dumps([{c.name: getattr(a, c.name) for c in AuditLog.__table__.columns} for a in audits], default=str)
        assert "secret plan" not in blob and SECRET not in blob
    q(env, after_session)


def test_retention_purge(env):
    from datetime import datetime, timedelta
    key = new_key(env)
    settings(env, capture_text=True)
    ok(post(env, "traces", trace(prompt="hello"), key))
    ok(post(env, "metrics", metrics(), key))
    out = q(env, lambda db: retention.purge(db, 1, now=datetime.utcnow() + timedelta(days=31)))
    assert out["payloads_deleted"] > 0 and out["sessions_deleted"] == 0
    out = q(env, lambda db: retention.purge(db, 1, now=datetime.utcnow() + timedelta(days=91)))
    assert out["sessions_deleted"] == 1 and out["points_deleted"] == 3
    assert q(env, lambda db: db.query(AiObsTurn).count()) == 0


# ─── review, datasets, eval jobs ─────────────────────────────────────────────

def test_review_queue_and_discovery(env):
    key = new_key(env)
    ok(post(env, "traces", trace(), key))
    tid = q(env, lambda db: db.query(AiObsTurn).one().id)
    c = env["client"]
    assert c.post(f"/ai-observability/turns/{tid}/review", json={"action": "queue"}).status_code == 200
    assert [r["id"] for r in c.get("/ai-observability/review").json()["rows"]] == [tid]
    assert c.post(f"/ai-observability/turns/{tid}/review", json={"action": "done"}).status_code == 422
    ok(c.post(f"/ai-observability/turns/{tid}/review", json={"action": "done", "label": "bad", "score": 2}))
    assert c.get("/ai-observability/review").json()["rows"] == []
    assert c.get("/ai-observability/review?status=reviewed").json()["rows"][0]["id"] == tid
    assert c.get("/ai-observability/discovery?range=7d").status_code == 200


def test_turn_to_dataset_needs_captured_text(env):
    key = new_key(env)
    ok(post(env, "traces", trace(prompt="What is our refund policy?", reply="30 days."), key))
    c = env["client"]
    t1 = q(env, lambda db: db.query(AiObsTurn).one().id)
    assert c.post(f"/ai-observability/turns/{t1}/dataset", json={"new_name": "Live"}).status_code == 422
    settings(env, capture_text=True)
    ok(post(env, "traces", trace(session="sess-2", prompt="What is our refund policy?", reply="30 days."), key))
    t2 = q(env, lambda db: db.query(AiObsTurn).order_by(AiObsTurn.id.desc()).first().id)
    out = ok(c.post(f"/ai-observability/turns/{t2}/dataset", json={"new_name": "Live"})).json()
    assert out["version"] == 1 and out["items"] == 1
    again = ok(c.post(f"/ai-observability/turns/{t2}/dataset", json={"dataset_id": out["dataset_id"]})).json()
    assert again["version"] == 2 and again["items"] == 1                # the same turn is not added twice


class FakeMeter:
    usd_each = 0.4

    def __init__(self, *a):
        self.usd, self.tin = FakeMeter.usd_each, 10


def test_eval_job_scores_new_turns_within_the_cost_cap(env, monkeypatch):
    from grc.modules.ai_evaluations import metrics as M, runner
    monkeypatch.setattr(runner, "_Meter", FakeMeter)
    monkeypatch.setattr(runner, "make_judge", lambda conn, model, meter: None)
    monkeypatch.setattr(M, "geval_steps", lambda spec, judge: ["Check it"])
    monkeypatch.setattr(M, "score", lambda spec, case, judge: {"status": "scored", "score": 0.9, "passed": True})
    key = new_key(env)
    settings(env, capture_text=True)
    ok(post(env, "traces", trace(session="old", prompt="history", reply="answer"), key))

    def conn(db):
        c = AiModelConnection(tenant_id=1, name="Judge", provider="openai", base_url="https://api.openai.com/v1",
                              models=["gpt-4o-mini"], allow_private_network=False)
        db.add(c)
        db.commit()
        return c.id
    cid = q(env, conn)
    scorer = M.builtin_specs()[0]["key"]
    c = env["client"]
    assert c.post("/ai-observability/eval-jobs", json={"name": "j", "judge_connection_id": cid, "judge_model": "gpt-4o-mini",
                                                       "scorers": [], "max_usd_per_day": 1.0}).status_code == 422
    r = c.post("/ai-observability/eval-jobs", json={"name": "Live quality", "judge_connection_id": cid,
                                                    "judge_model": "gpt-4o-mini", "scorers": [scorer],
                                                    "max_usd_per_day": 1.0, "max_turns_per_run": 10})
    assert r.status_code == 201, r.text
    for i in range(5):                                  # a job scores traffic from its creation on, not history
        ok(post(env, "traces", trace(session=f"s{i}", prompt=f"question {i}", reply="answer"), key))

    def run(db):
        return evals.run_job(db, 1, db.query(AiObsEvalJob).one())
    out = q(env, run)
    assert out["scored"] == 3 and out["passed"] == 3 and "cost cap" in out["stopped"]
    assert q(env, run)["stopped"] == "Today's cost cap is reached."
    evaluated = q(env, lambda db: [t.session_id for t in db.query(AiObsTurn).all() if t.evaluation])
    assert len(evaluated) == 3 and q(env, lambda db: db.query(AiObsSession).filter_by(session_key="old").one().id) not in evaluated
    # a judge without a price is stopped after one turn: its spend cannot be capped
    FakeMeter.usd_each = None
    try:
        def reset(db):
            j = db.query(AiObsEvalJob).one()
            j.spent_usd = 0.0
            db.commit()
        q(env, reset)
        out = q(env, run)
        assert out["scored"] == 1 and "no price" in out["stopped"]
    finally:
        FakeMeter.usd_each = 0.4


# ─── review fixes: host trust, caps, dedupe, limits ──────────────────────────

def spans_of(t):
    return t["resourceSpans"][0]["scopeSpans"][0]["spans"]


def make_prod(state):
    h = host(state)

    def go(db):
        db.get(ITAsset, h.id).environment = "production"
        db.commit()
    q(state, go)
    return h


def test_a_claimed_host_is_only_a_suggestion_until_an_admin_confirms_it(env):
    key = new_key(env)                                                  # no allowed hosts: host.name is a claim
    h = make_prod(env)
    ok(post(env, "traces", trace(), key))

    def check(db):
        src = db.query(AiObsSource).one()
        assert src.host_asset_id is None and src.suggested_host_id == h.id and src.ai_item_ref == f"otel:{src.id}"
        assert "claude-code" not in {i["key"] for i in _items_of(db.get(ITAsset, h.id))}
        return src.id
    sid = q(env, check)
    hit = hits(env, "risky_tool")                                       # judged on the suggested host, kept unconfirmed
    assert len(hit) == 1 and hit[0].host_unconfirmed and hit[0].vuln_id is None and vulns(env) == []
    row = env["client"].get("/ai-observability/sources").json()["sources"][0]
    assert row["suggested_host_id"] == h.id and row["suggested_host_name"] == "ws01" and row["host_asset_id"] is None
    grant_view(env)
    assert use(env, "acme", 2).post(f"/ai-observability/sources/{sid}/confirm-host", json={}).status_code == 403
    use(env, "acme", 1)
    r = env["client"].post(f"/ai-observability/sources/{sid}/confirm-host", json={})
    assert r.status_code == 200, r.text
    assert r.json()["host_link"] == "confirmed" and r.json()["host_asset_id"] == h.id and r.json()["findings_written"] >= 1
    assert hits(env, "risky_tool")[0].vuln_id and any(v.title.startswith("AI agent ran a risky tool") for v in vulns(env))
    assert q(env, lambda db: "claude-code" in {i["key"] for i in _items_of(db.get(ITAsset, h.id))})
    assert q(env, lambda db: db.query(AuditLog).filter(AuditLog.resource_type == "ai_observability_source").count()) == 1
    ok(post(env, "traces", trace(session="s2"), key))                   # confirmed links stay, new hits get findings
    assert all(x.vuln_id for x in hits(env, "risky_tool"))


def test_auto_links_need_the_exact_name_on_the_keys_allowed_hosts(env):
    key = new_key(env, allowed_hosts=["ws01"])
    ok(post(env, "traces", trace(host="WS01.corp.example"), key))      # short-name match: a suggestion only
    by_ip = trace(service="cursor", host="laptop-7")
    by_ip["resourceSpans"][0]["resource"]["attributes"] += kv({"host.ip": "10.0.0.5"})
    ok(post(env, "traces", by_ip, key))                                 # IP not on the list: a suggestion only
    rows = q(env, lambda db: [(s.host_asset_id, s.suggested_host_id) for s in db.query(AiObsSource).order_by(AiObsSource.id)])
    hid = host(env).id
    assert rows == [(None, hid), (None, hid)]
    ip_key = new_key(env, allowed_hosts=["10.0.0.5"])
    t = trace(service="cursor", host=None)
    t["resourceSpans"][0]["resource"]["attributes"] += kv({"host.ip": "10.0.0.5"})
    ok(post(env, "traces", t, ip_key))                                  # the IP is on this key's list: linked
    newest = q(env, lambda db: db.query(AiObsSource).order_by(AiObsSource.id.desc()).first())
    assert newest.host_asset_id == hid and newest.host_link == "auto"


def test_an_ambiguous_host_is_never_suggested(env):
    q(env, lambda db: (db.add(ITAsset(tenant_id=1, name="WS01", host_name="ws01", asset_type="server")), db.commit()))
    key = new_key(env, allowed_hosts=["ws01"])
    ok(post(env, "traces", trace(), key))
    assert q(env, lambda db: [(s.host_asset_id, s.suggested_host_id) for s in db.query(AiObsSource)]) == [(None, None)]


def test_another_key_gets_its_own_source(env):
    a, b = new_key(env, allowed_hosts=["ws01"]), new_key(env)
    ok(post(env, "traces", trace(), a))
    ok(post(env, "traces", trace(session="s2"), b))
    rows = q(env, lambda db: sorted((s.key_id, s.host_asset_id) for s in db.query(AiObsSource)))
    assert len(rows) == 2 and rows[0][0] != rows[1][0] and rows[0][1] == host(env).id and rows[1][1] is None


def test_a_removed_item_is_never_revived(env):
    key = new_key(env, allowed_hosts=["ws01"])
    h = host(env)

    def removed(db):
        a = db.get(ITAsset, h.id)
        a.platform_properties = {"ai_items": [{"key": "claude-code", "status": "removed", "sources": {}}]}
        db.commit()
    q(env, removed)
    ok(post(env, "traces", trace(), key))
    items = q(env, lambda db: {i["key"]: i for i in _items_of(db.get(ITAsset, h.id))})
    assert items["claude-code"]["status"] == "removed"


def test_unlinked_sources_are_linked_again_after_ten_minutes(env):
    from datetime import datetime, timedelta
    key = new_key(env, allowed_hosts=["newbox"])
    ok(post(env, "traces", trace(host="newbox"), key))
    q(env, lambda db: (db.add(ITAsset(tenant_id=1, name="newbox", host_name="newbox", asset_type="server")), db.commit()))
    ok(post(env, "traces", trace(host="newbox", session="s2"), key))
    assert q(env, lambda db: db.query(AiObsSource).one().host_asset_id) is None      # retried at most every 10 min

    def age(db):
        db.query(AiObsSource).one().linked_at = datetime.utcnow() - timedelta(minutes=11)
        db.commit()
    q(env, age)
    ok(post(env, "traces", trace(host="newbox", session="s3"), key))
    assert q(env, lambda db: db.query(AiObsSource).one().ai_item_ref).endswith(":claude-code")


def test_text_scanning_has_a_per_batch_budget(env, monkeypatch):
    from grc.modules.ai_observability import ingest
    monkeypatch.setattr(ingest, "TEXT_BUDGET", 20)
    key = new_key(env)
    settings(env, capture_text=True)
    ok(post(env, "traces", trace(prompt="p" * 15, reply=f"reply {SECRET}"), key))
    rows = q(env, lambda db: [(p.role, len(p.text), p.truncated) for p in db.query(AiObsPayload).order_by(AiObsPayload.id)])
    assert rows == [("prompt", 15, False), ("reply", 5, True)]          # 20 characters in all; the tool text unscanned
    assert hits(env, "data_leak") == []                                 # the secret was past the budget


def test_row_caps_fold_sources_and_drop_turns(env, monkeypatch):
    from grc.modules.ai_observability import ingest
    monkeypatch.setattr(ingest, "MAX_SOURCES", 1)
    key = new_key(env)
    ok(post(env, "traces", trace(), key))
    ok(post(env, "traces", trace(service="cursor"), key))
    ok(post(env, "traces", trace(service="windsurf"), key))
    names = q(env, lambda db: sorted(s.service_name for s in db.query(AiObsSource)))
    assert names == ["claude-code", "overflow"]
    assert q(env, lambda db: db.query(WfEvent).filter(WfEvent.name == ingest.OVERFLOW_EVENT).count()) == 1
    monkeypatch.setattr(ingest, "MAX_NEW_TURNS", 1)
    two = trace(session="s9")
    two["resourceSpans"].append(trace(session="s10")["resourceSpans"][0])
    before = q(env, lambda db: db.query(AiObsTurn).count())
    ok(post(env, "traces", two, key))
    assert q(env, lambda db: db.query(AiObsTurn).count()) == before + 1
    big = {"resourceSpans": trace()["resourceSpans"] * 60}
    assert len(ingest._resources(big, "resourceSpans")) == ingest.MAX_RESOURCES


def test_timestamps_are_clamped_and_names_masked(env):
    from datetime import datetime, timedelta
    key = new_key(env)
    t = trace()
    for sp in spans_of(t):
        sp["startTimeUnixNano"], sp["endTimeUnixNano"] = "946684800000000000", "946684801000000000"   # year 2000
    spans_of(t)[2]["name"] = f"execute_tool {SECRET}"
    spans_of(t)[2]["attributes"] = kv({"gen_ai.operation.name": "execute_tool"})
    spans_of(t)[1]["status"] = {"code": 2}
    spans_of(t)[1]["attributes"] += kv({"error": "boom"})
    ok(post(env, "traces", t, key))
    started = q(env, lambda db: db.query(AiObsTurn).one().started_at)
    assert started > datetime.utcnow() - timedelta(hours=25)
    rows = q(env, lambda db: [(s.name, s.tool_name, s.error_type) for s in db.query(AiObsSpan)])
    assert SECRET not in json.dumps(rows) and all(e is None for _, _, e in rows)


def test_logs_then_traces_count_a_prompt_once(env):
    key = new_key(env)
    now = str(time.time_ns())
    logs = {"resourceLogs": [{"resource": {"attributes": kv({"service.name": "claude-code", "host.name": "ws01"})},
                              "scopeLogs": [{"logRecords": [{"timeUnixNano": now, "attributes": kv({
                                  "event.name": "api_request", "session.id": "sess-1", "prompt.id": "p7", "model": MODEL,
                                  "input_tokens": 10, "output_tokens": 5})}]}]}]}
    ok(post(env, "logs", logs, key))
    t = trace()
    spans_of(t)[0]["attributes"] += kv({"prompt.id": "p7"})
    ok(post(env, "traces", t, key))
    assert q(env, lambda db: (db.query(AiObsTurn).count(), db.query(AiObsSpan).count())) == (1, 4)


def test_a_turn_moves_to_its_session_when_the_id_arrives(env):
    key = new_key(env)
    t = trace()
    first = copy.deepcopy(t)
    spans_of(first)[0]["attributes"] = kv({"gen_ai.operation.name": "invoke_agent"})   # no session id yet
    ok(post(env, "traces", {"resourceSpans": [{**first["resourceSpans"][0], "scopeSpans": [
        {"spans": spans_of(first)[:2]}]}]}, key))
    assert q(env, lambda db: db.query(AiObsSession).one().session_key) == spans_of(t)[0]["traceId"]
    ok(post(env, "traces", t, key))
    assert q(env, lambda db: [(s.session_key, s.turns) for s in db.query(AiObsSession)]) == [("sess-1", 1)]


def test_metric_points_are_stored_once(env):
    key = new_key(env)
    m = metrics()
    ok(post(env, "metrics", m, key))
    ok(post(env, "metrics", m, key))
    assert q(env, lambda db: db.query(AiObsMetricPoint).count()) == 3


def test_failed_keys_are_limited_before_any_lookup(env, monkeypatch):
    monkeypatch.setattr(RI, "FAILS_PER_IP", 3)
    calls = []
    real = GK.open_session
    monkeypatch.setattr(GK, "open_session", lambda slug: (calls.append(slug), real(slug))[1])
    bad = {"Authorization": "Bearer cok_nosuch." + "x" * 43, "Content-Type": "application/json"}
    codes = [env["client"].post("/otel/v1/traces", content=b"{}", headers=bad).status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429] and calls == ["nosuch"]        # an unknown tenant is remembered


def test_bytes_per_minute_per_key(env, monkeypatch):
    monkeypatch.setattr(RI, "BYTES_PER_MINUTE", 100)
    key = new_key(env)
    r = post(env, "traces", trace(), key)
    assert r.status_code == 429 and "bytes" in r.json()["error"]


def test_csv_cells_never_start_a_formula(env):
    assert R.csv_safe("=1+1") == "'=1+1" and R.csv_safe("@x") == "'@x" and R.csv_safe("ok") == "ok" and R.csv_safe(3) == 3
    key = new_key(env)
    settings(env, rules={"model_allowlist": {"enabled": True, "models": ["claude-*"]}})
    ok(post(env, "traces", trace(model="=HYPERLINK(1)"), key))
    text = env["client"].get("/ai-observability/evidence?format=csv").text
    assert "'=HYPERLINK(1)" in text and ",=HYPERLINK" not in text


def test_gateway_errors_are_failed_calls_only():
    from grc.modules.ai_observability.stats import gw_error
    assert gw_error(SimpleNamespace(outcome="error", error_class="upstream_server"))
    assert not gw_error(SimpleNamespace(outcome="error", error_class="rate_limited"))
    assert not gw_error(SimpleNamespace(outcome="blocked", error_class=None))


def test_sessions_are_paged_in_sql(env):
    key = new_key(env)
    for i in range(3):
        ok(post(env, "traces", trace(session=f"p{i}"), key))
    c = env["client"]
    page = c.get("/ai-observability/sessions?range=24h&page=2&page_size=2&gateway=false").json()
    assert page["total"] == 3 and len(page["rows"]) == 1
    ins = c.get("/ai-observability/insights?range=24h").json()["totals"]
    assert ins["traces"] == 3 and ins["sessions"] == 3 and ins["tokens"] == 3 * 3200 and ins["cache_read"] == 3 * 800


def test_content_delete_and_retention_clear_derived_text(env):
    from datetime import datetime, timedelta
    key = new_key(env)
    settings(env, capture_text=True)
    ok(post(env, "traces", trace(prompt="hello"), key))

    def annotate(db):
        t = db.query(AiObsTurn).one()
        t.evaluation, t.review = {"passed": True, "metrics": {"x": {"reason": "quotes hello"}}}, {"label": "good", "note": "said hello"}
        db.commit()
        return t.session_id
    sid = q(env, annotate)
    ok(env["client"].delete(f"/ai-observability/sessions/{sid}?level=content"))
    t = q(env, lambda db: db.query(AiObsTurn).one())
    assert t.evaluation is None and t.review == {"label": "good", "note": None} and not t.has_content
    ok(post(env, "traces", trace(session="s2", prompt="again"), key))
    q(env, lambda db: retention.purge(db, 1, now=datetime.utcnow() + timedelta(days=31)))
    s2 = q(env, lambda db: db.query(AiObsSession).filter_by(session_key="s2").one())
    assert s2.content_deleted_by == "retention" and q(env, lambda db: db.query(AiObsTurn).filter_by(session_id=s2.id).one().has_content) is False
    out = q(env, lambda db: retention.purge(db, 1, now=datetime.utcnow() + timedelta(days=91)))
    assert out["sources_deleted"] == 1 and q(env, lambda db: db.query(AiObsSource).count()) == 0   # nothing left


def test_inventory_rows_are_paged(env):
    key = new_key(env)
    for svc in ("bot-a", "bot-b", "bot-c"):
        ok(post(env, "traces", trace(service=svc, host=None), key))
    assert len(q(env, lambda db: link.inventory_rows(db, 1, limit=2))) == 2
    sid = q(env, lambda db: db.query(AiObsSource).filter_by(service_name="bot-a").one().id)
    assert [r["id"] for r in q(env, lambda db: link.inventory_rows(db, 1, source_id=sid))] == [f"otel:{sid}"]


def test_eval_jobs_lock_cap_and_refuse_unpriced_judges(env, monkeypatch):
    def conn(db):
        c = AiModelConnection(tenant_id=1, name="Judge", provider="openai", base_url="https://api.openai.com/v1",
                              models=["gpt-4o-mini"], allow_private_network=False)
        db.add(c)
        db.commit()
        return c.id
    cid = q(env, conn)
    from grc.modules.ai_evaluations import metrics as M
    body = {"name": "j", "judge_connection_id": cid, "judge_model": "gpt-4o-mini", "scorers": [M.builtin_specs()[0]["key"]]}
    c = env["client"]
    assert c.post("/ai-observability/eval-jobs", json={**body, "judge_model": "my-own-model"}).status_code == 422
    assert c.post("/ai-observability/eval-jobs", json={**body, "max_usd_per_day": 26}).status_code == 422   # F17 cap 25
    r = c.post("/ai-observability/eval-jobs", json={**body, "max_usd_per_day": 1.0})
    assert r.status_code == 201, r.text
    jid = r.json()["id"]
    assert q(env, lambda db: evals.claim(db, db.get(AiObsEvalJob, jid))) is not None
    assert q(env, lambda db: evals.claim(db, db.get(AiObsEvalJob, jid))) is None         # a run holds the lease
    assert q(env, lambda db: evals.run_job(db, 1, db.get(AiObsEvalJob, jid)))["stopped"].startswith("Another run")
    from grc.modules.ai_observability import tasks
    monkeypatch.setattr(tasks.run_one, "delay", lambda *a: None)
    assert c.post(f"/ai-observability/eval-jobs/{jid}/run").status_code == 429
    assert c.get("/ai-observability/eval-jobs").json()["limits"]["max_usd_per_day"] == 25.0


def test_schema_ensure_adds_the_new_columns_to_existing_tables():
    from sqlalchemy import inspect, text
    from grc.modules.ai_observability import schema
    eng = create_engine("sqlite://", poolclass=StaticPool)
    with eng.begin() as c:                                  # the tables as the first release created them
        c.execute(text("CREATE TABLE grc_ai_obs_keys (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE grc_ai_obs_sources (id INTEGER PRIMARY KEY, host_asset_id INTEGER, ai_item_ref TEXT)"))
        c.execute(text("INSERT INTO grc_ai_obs_sources (id, host_asset_id, ai_item_ref) VALUES (1, 7, '7:claude-code')"))
        c.execute(text("CREATE TABLE grc_ai_obs_spans (id INTEGER PRIMARY KEY, tenant_id INTEGER, started_at TIMESTAMP)"))
        c.execute(text("CREATE TABLE grc_ai_obs_rule_hits (id INTEGER PRIMARY KEY, session_id INTEGER)"))
        c.execute(text("CREATE TABLE grc_ai_obs_eval_jobs (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE grc_ai_obs_turns (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE grc_ai_obs_sessions (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE grc_ai_obs_payloads (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE grc_ai_eval_scorers (id INTEGER PRIMARY KEY)"))
        c.execute(text("INSERT INTO grc_ai_eval_scorers (id) VALUES (1)"))
    schema.ensure(eng)
    schema.ensure(eng)                                      # idempotent
    cols = {t: {c["name"] for c in inspect(eng).get_columns(t)} for t in schema.COLUMNS}
    assert all(name in cols[t] for t, spec in schema.COLUMNS.items() for name, _ in spec)
    assert "ix_ai_obs_span_time" in {i["name"] for i in inspect(eng).get_indexes("grc_ai_obs_spans")}
    with eng.connect() as c:                                # a link made before links needed trust is a suggestion now
        row = c.execute(text("SELECT host_asset_id, suggested_host_id, ai_item_ref FROM grc_ai_obs_sources")).one()
    assert tuple(row) == (None, 7, "7:claude-code")         # the item ref stays, so the next link check removes it
    with eng.connect() as c:                                # existing scorers stay numeric
        assert c.execute(text("SELECT score_type FROM grc_ai_eval_scorers")).scalar() == "numeric"


# ─── review fixes, round 2 ───────────────────────────────────────────────────

def test_a_valid_key_is_never_refused_for_its_tenants_failed_keys(env, monkeypatch):
    monkeypatch.setattr(RI, "FAILS_PER_SLUG", 2)
    key = new_key(env)
    bad = {"Authorization": "Bearer cok_acme." + "x" * 43, "Content-Type": "application/json"}
    for ip in ("10.1.0.1", "10.1.0.2", "10.1.0.3"):                     # sprayed from several addresses
        monkeypatch.setattr(RI, "_client_ip", lambda request, ip=ip: ip)
        env["client"].post("/otel/v1/traces", content=b"{}", headers=bad)
    assert RI._bump("f:slug:acme", 0) > RI.FAILS_PER_SLUG
    assert env["client"].post("/otel/v1/traces", content=b"{}", headers=bad).status_code == 429
    ok(post(env, "traces", trace(), key))                               # the tenant's valid key still gets in


def test_a_key_has_a_daily_row_quota(env, monkeypatch):
    monkeypatch.setattr(RI, "ROWS_PER_KEY_PER_DAY", 6)
    key = new_key(env)
    ok(post(env, "traces", trace(), key))                               # 4 spans
    r = post(env, "traces", trace(session="s2"), key)                   # 8 > 6
    assert r.status_code == 429 and "daily quota" in r.json()["error"] and int(r.headers["Retry-After"]) > 0
    assert RI.rows_in("metrics", metrics()) == 3 and RI.rows_in("logs", {"resourceLogs": "junk"}) == 0


def test_a_key_has_its_own_source_cap(env, monkeypatch):
    from grc.modules.ai_observability import ingest
    monkeypatch.setattr(ingest, "MAX_SOURCES_PER_KEY", 2)
    a, b = new_key(env), new_key(env)
    for service in ("claude-code", "cursor", "windsurf"):
        ok(post(env, "traces", trace(service=service), a))
    ok(post(env, "traces", trace(service="aider"), b))                  # another key still has room
    names = q(env, lambda db: sorted(s.service_name for s in db.query(AiObsSource)))
    assert names == ["aider", "claude-code", "cursor", "overflow"]


def test_month_spend_is_added_in_sql_and_backfilled(env):
    key = new_key(env)
    ok(post(env, "traces", trace(cost=1.25), key))
    ok(post(env, "traces", trace(cost=0.75, session="s2"), key))
    spent = lambda: q(env, lambda db: sum(t.cost_usd or 0 for t in db.query(AiObsTurn)))   # noqa: E731
    assert spent() > 2.0 and q(env, lambda db: db.query(AiObsSource).one().month_span_usd) == pytest.approx(spent())

    def forget(db):                                     # counters never kept (a source from before they existed)
        db.query(AiObsSource).update({"month": None, "month_span_usd": 0.0, "month_metric_usd": 0.0})
        db.commit()
    q(env, forget)
    ok(post(env, "traces", trace(cost=0.5, session="s3"), key))
    assert q(env, lambda db: db.query(AiObsSource).one().month_span_usd) == pytest.approx(spent())    # 3 turns, not 1


def test_unscanned_text_is_counted_and_raised_once_a_day(env, monkeypatch):
    from grc.modules.ai_observability import ingest
    monkeypatch.setattr(ingest, "TEXT_BUDGET", 5)
    key = new_key(env)
    ok(post(env, "traces", trace(prompt="p" * 10, reply="reply"), key))
    ok(post(env, "traces", trace(prompt="p" * 10, reply="reply", session="s2"), key))
    row = env["client"].get("/ai-observability/sources").json()["sources"][0]
    assert row["texts_unscanned"] >= 2 and row["unscanned_at"]
    got = hits(env, "unscanned")
    assert len(got) == 1 and got[0].severity == "low" and "scan budget" in got[0].detail


def test_auto_links_are_checked_again_and_unlinked(env):
    from datetime import datetime, timedelta
    key = new_key(env, allowed_hosts=["ws01"])
    h = host(env)
    ok(post(env, "traces", trace(), key))
    assert q(env, lambda db: "claude-code" in {i["key"] for i in _items_of(db.get(ITAsset, h.id))})
    kid = q(env, lambda db: db.query(AiObsKey).one().id)

    def drop_host(db):                                  # the host leaves the key's allowed list; 11 minutes pass
        db.get(AiObsKey, kid).allowed_hosts = []
        db.query(AiObsSource).one().linked_at = datetime.utcnow() - timedelta(minutes=11)
        db.commit()
    q(env, drop_host)
    ok(post(env, "traces", trace(session="s2"), key))
    src = q(env, lambda db: db.query(AiObsSource).one())
    assert src.host_asset_id is None and src.suggested_host_id == h.id and src.ai_item_ref == f"otel:{src.id}"
    assert q(env, lambda db: "claude-code" not in {i["key"] for i in _items_of(db.get(ITAsset, h.id))})


def test_sweep_needs_a_trusted_link_and_the_judged_host(env):
    from grc.modules.ai_observability import rules
    key = new_key(env)
    h = make_prod(env)
    ok(post(env, "traces", trace(), key))                               # risky tool judged on suggested ws01
    other = q(env, lambda db: (db.add(ITAsset(tenant_id=1, name="db02", host_name="db02", asset_type="server",
                                              environment="production")), db.commit(),
                               db.query(ITAsset).filter(ITAsset.name == "db02").one().id)[2])

    def stale_link(db):                                 # a legacy link without trust: never swept
        db.query(AiObsSource).update({"host_asset_id": h.id, "host_link": None})
        db.commit()
    q(env, stale_link)
    assert q(env, lambda db: rules.sweep(db, 1)) == 0 and vulns(env) == []
    q(env, lambda db: (db.query(AiObsSource).update({"host_asset_id": None}), db.commit()))
    sid = q(env, lambda db: db.query(AiObsSource).one().id)
    r = env["client"].post(f"/ai-observability/sources/{sid}/confirm-host", json={"host_asset_id": other})
    assert r.status_code == 200, r.text
    risky = hits(env, "risky_tool")
    assert risky and all(x.vuln_id is None and x.retired and x.judged_host_id == h.id for x in risky)
    assert not any(v.title.startswith("AI agent ran a risky tool") for v in vulns(env))


def test_unwritable_hits_are_retired_so_newer_ones_are_swept(env, monkeypatch):
    from grc.modules.ai_observability import rules
    monkeypatch.setattr(rules, "SWEEP_BATCH", 1)
    key = new_key(env)
    settings(env, rules={"model_allowlist": {"enabled": True, "models": ["gpt-*"]}})
    ok(post(env, "traces", trace(), key))                               # unconfirmed: hits without findings
    ok(post(env, "traces", trace(session="s2", model="claude-opus-4"), key))
    ids = q(env, lambda db: [x.id for x in db.query(AiObsRuleHit).order_by(AiObsRuleHit.id)])
    first, last = ids[0], ids[-1]

    def gone_host(db):                                  # the oldest hit's source now points at a deleted asset
        src = db.query(AiObsSource).one()
        src.host_asset_id, src.host_link = 999, "confirmed"
        db.commit()
    q(env, gone_host)
    q(env, lambda db: rules.sweep(db, 1))
    assert q(env, lambda db: db.get(AiObsRuleHit, first).retired)
    hid = host(env).id
    q(env, lambda db: (db.query(AiObsSource).update({"host_asset_id": hid}), db.commit()))
    q(env, lambda db: rules.sweep(db, 1))                               # one row per sweep: the retired one is skipped
    assert len(ids) >= 2 and q(env, lambda db: db.get(AiObsRuleHit, last).vuln_id)


def test_a_run_only_releases_its_own_lease(env):
    from datetime import datetime, timedelta

    def go(db):
        job = AiObsEvalJob(tenant_id=1, name="j", judge_connection_id=1, judge_model="m", scorers=[])
        db.add(job)
        db.commit()
        mine = evals.claim(db, job)
        theirs = datetime.utcnow() + timedelta(minutes=9)      # the lease expired and another run took the job
        db.query(AiObsEvalJob).update({"running_until": theirs})
        assert evals._swap_lease(db, job, mine, None) is False
        db.commit()
        db.refresh(job)
        return job.running_until == theirs
    assert q(env, go)


# ─── Monitor filters, per-model trends, activity metrics, prompt length ─────

def set_attr(t, span, key, value):
    """Set one attribute on the span of a trace() payload whose id starts with `span` (a1 = the root agent)."""
    for sp in t["resourceSpans"][0]["scopeSpans"][0]["spans"]:
        if sp["spanId"] == span * 8:
            sp["attributes"] = [a for a in sp["attributes"] if a["key"] != key] + kv({key: value})
    return t


def activity(*, host="ws01", active=(1800.0, 600.0), sessions=2):
    """Claude Code's activity metrics: active time (seconds, by type) and CLI sessions, as deltas."""
    now = str(time.time_ns())

    def m(name, points):
        return {"name": name, "sum": {"aggregationTemporality": 1, "isMonotonic": True, "dataPoints": [
            {"attributes": kv(a), "startTimeUnixNano": now, "timeUnixNano": now, "asDouble": float(v)} for v, a in points]}}
    return {"resourceMetrics": [{"resource": {"attributes": kv({"service.name": "claude-code", "host.name": host})},
                                 "scopeMetrics": [{"metrics": [
                                     m("claude_code.active_time.total", [(active[0], {"type": "user"}), (active[1], {"type": "cli"})]),
                                     m("claude_code.session.count", [(sessions, {})])]}]}]}


def test_stream_filter_treats_no_stream_as_default(env):
    key = new_key(env)
    ok(post(env, "traces", trace(host="ws01", session="s-prod"), key, headers={"stream-name": "prod"}))
    ok(post(env, "traces", trace(host="ws05", session="s-none"), key))           # no header: stream stays null
    assert q(env, lambda db: sorted((s.host_name, s.stream) for s in db.query(AiObsSource).all())) == [("ws01", "prod"), ("ws05", None)]
    c = env["client"]
    for stream, host_, session in (("prod", "ws01", "s-prod"), ("default", "ws05", "s-none")):
        ins = c.get(f"/ai-observability/insights?range=24h&stream={stream}").json()
        assert ins["totals"]["traces"] == 1 and ins["gateway_included"] is False
        assert [r["host_name"] for r in ins["by_source"]] == [host_]
        rows = c.get(f"/ai-observability/sessions?range=24h&stream={stream}").json()["rows"]
        assert [r["session_key"] for r in rows] == [session]
        g = c.get(f"/ai-observability/graph?range=24h&stream={stream}").json()
        assert [n["host_name"] for n in g["nodes"] if n["id"].startswith("source:")] == [host_]
        sid = ins["by_source"][0]["source_id"]
        assert {a["source_id"] for a in c.get(f"/ai-observability/behaviour?range=24h&stream={stream}").json()["agents"]} == {sid}
    assert c.get("/ai-observability/insights?range=24h&stream=nope").json()["totals"]["traces"] == 0
    assert c.get("/ai-observability/insights?range=24h").json()["totals"]["traces"] == 2


def test_sub_agent_filter(env):
    key = new_key(env)
    ok(post(env, "traces", trace(session="s-main"), key))
    ok(post(env, "traces", set_attr(trace(session="s-rev", model="claude-haiku-4-5"), "a1", "gen_ai.agent.name", "reviewer"), key))
    ok(post(env, "metrics", metrics(host="ws01", session="s-main"), key))
    c = env["client"]
    srcs = c.get("/ai-observability/sources").json()["sources"]
    assert srcs[0]["agents"] == ["claude-code", "reviewer"]
    ins = c.get("/ai-observability/insights?range=24h&agent=reviewer").json()
    assert ins["totals"]["traces"] == 1 and ins["totals"]["sessions"] == 1 and ins["totals"]["tokens"] == 3200
    assert [m["model"] for m in ins["by_model"]] == ["claude-haiku-4-5"]       # metrics carry no sub-agent: left out
    assert [r["session_key"] for r in c.get("/ai-observability/sessions?range=24h&agent=reviewer").json()["rows"]] == ["s-rev"]
    ids = {n["id"] for n in c.get("/ai-observability/graph?range=24h&agent=reviewer").json()["nodes"]}
    assert "agent:reviewer" in ids and "agent:claude-code" not in ids
    assert [a["id"] for a in c.get("/ai-observability/behaviour?range=24h&agent=reviewer").json()["agents"]] == ["agent:reviewer"]
    assert c.get("/ai-observability/insights?range=24h&agent=nobody").json()["totals"]["traces"] == 0


def test_cost_and_token_trends_are_split_by_model(env):
    key = new_key(env)
    ok(post(env, "traces", set_attr(trace(session="mix"), "d4", "gen_ai.request.model", "claude-haiku-4-5"), key))
    ok(post(env, "traces", trace(session="other", model="gpt-4o"), key))
    tl = env["client"].get("/ai-observability/insights?range=24h").json()["timeline"]
    assert set(tl["models"]) == {MODEL, "claude-haiku-4-5", "gpt-4o"} and "Other" not in tl["models"]
    total = {m: sum(p[m] for p in tl["tokens_by_model"]) for m in tl["models"]}
    assert total == {MODEL: 1500, "claude-haiku-4-5": 1700, "gpt-4o": 3200}      # a mixed turn splits by its model calls
    for p, tk, cs in zip(tl["points"], tl["tokens_by_model"], tl["cost_by_model"]):
        assert sum(tk[m] for m in tl["models"]) == p["tokens_in"] + p["tokens_out"]
        assert sum(cs[m] for m in tl["models"]) == pytest.approx(p["cost_usd"], abs=1e-5)


def test_more_than_six_models_fold_into_other():
    from collections import Counter
    from datetime import datetime
    from grc.modules.ai_observability import stats
    now = datetime(2026, 12, 9, 10, 0)
    out = stats._model_series([now], {}, {now: Counter({f"m{i}": 100 - i for i in range(8)})})
    assert out["models"] == [f"m{i}" for i in range(6)] + ["Other"]
    assert out["tokens_by_model"][0]["Other"] == (100 - 6) + (100 - 7)


def test_activity_metric_cards_only_when_sent(env):
    key = new_key(env)
    c = env["client"]
    ok(post(env, "traces", trace(), key))
    t = c.get("/ai-observability/insights?range=24h").json()["totals"]
    assert t["active_time_s"] is None and t["cli_sessions"] is None
    ok(post(env, "metrics", activity(), key))
    t = c.get("/ai-observability/insights?range=24h").json()["totals"]
    assert t["active_time_s"] == 2400.0 and t["cli_sessions"] == 2
    assert t["tokens"] == 3200                                            # activity metrics are not tokens
    assert c.get("/ai-observability/insights?range=24h&stream=other").json()["totals"]["active_time_s"] is None
    assert c.get("/ai-observability/insights?range=24h&agent=claude-code").json()["totals"]["cli_sessions"] is None


def test_fifteen_minute_range(env):
    key = new_key(env)
    ok(post(env, "traces", trace(), key))
    c = env["client"]
    ins = c.get("/ai-observability/insights?range=15m").json()
    assert ins["bucket"] == "minute" and ins["totals"]["traces"] == 1 and 15 <= len(ins["timeline"]["points"]) <= 16
    assert c.get("/ai-observability/sessions?range=15m").json()["total"] == 1
    assert c.get("/ai-observability/graph?range=15m").status_code == 200
    assert c.get("/ai-observability/insights?range=5m").status_code == 422


def test_prompt_length_is_stored_without_the_text(env):
    key = new_key(env)
    now = str(time.time_ns())
    a = {"event.name": "user_prompt", "session.id": "sess-pl", "prompt.id": "p9", "prompt_length": 1234}
    logs = {"resourceLogs": [{"resource": {"attributes": kv({"service.name": "claude-code", "host.name": "ws01"})},
                              "scopeLogs": [{"logRecords": [{"timeUnixNano": now, "body": {"stringValue": "claude_code.user_prompt"},
                                                             "attributes": kv(a)}]}]}]}
    ok(post(env, "logs", logs, key))
    assert q(env, lambda db: (db.query(AiObsTurn).one().prompt_length, db.query(AiObsPayload).count())) == (1234, 0)
    c = env["client"]
    row = c.get("/ai-observability/sessions?range=24h").json()["rows"][0]
    assert row["prompt_length"] == 1234 and row["first_message"] is None
    assert c.get(f"/ai-observability/sessions/{row['id']}").json()["turns"][0]["prompt_length"] == 1234
# ─── named review queues, session actions, quality ───────────────────────────

def _scorer_row(state, name, score_type, categories=None, healthy=None):
    def go(db):
        s = AiEvalScorer(tenant_id=1, name=name, criteria="Is it fine?", steps=["Read it."], uses=["input", "output"],
                         threshold=0.5, direction="higher", score_type=score_type, categories=categories, healthy=healthy)
        db.add(s)
        db.commit()
        return f"custom:{s.id}"
    return q(state, go)


def _dataset_row(state, name="Golden"):
    from grc.modules.ai_evaluations import service as ev

    def go(db):
        ds = ev.create_dataset(db, 1, 1, name, None, ev.clean_items([{"input": "seed"}]))
        db.commit()
        return ds.id
    return q(state, go)


def _turns(state):
    return q(state, lambda db: db.query(AiObsTurn).order_by(AiObsTurn.id).all())


def _judge_conn(state):
    def go(db):
        c = AiModelConnection(tenant_id=1, name="Judge", provider="openai", base_url="https://api.openai.com/v1",
                              models=["gpt-4o-mini"], allow_private_network=False)
        db.add(c)
        db.commit()
        return c.id
    return q(state, go)


def test_review_queues_crud_and_the_old_queue_becomes_general(env):
    key = new_key(env)
    ok(post(env, "traces", trace(session="a"), key))
    ok(post(env, "traces", trace(session="b"), key))
    t1, t2 = [t.id for t in _turns(env)]

    def old_queue(db):                                  # the single global queue before named queues
        a, b = db.get(AiObsTurn, t1), db.get(AiObsTurn, t2)
        a.review_status, a.review = "queued", {"queued_by": "x"}
        b.review_status, b.review = "reviewed", {"label": "good", "by": "x"}
        db.commit()
    q(env, old_queue)
    c = env["client"]
    out = ok(c.get("/ai-observability/review-queues")).json()
    general = out["queues"][0]
    assert general["name"] == "General" and general["general"] and general["score_configs"] == ["label", "score"]
    assert (general["queued"], general["reviewed"]) == (1, 1)
    assert {t.queue_id for t in _turns(env)} == {general["id"]}
    assert {"label", "score"} <= {x["key"] for x in out["configs"]}
    assert [r["id"] for r in ok(c.get("/ai-observability/review")).json()["rows"]] == [t1]
    ds = _dataset_row(env)
    body = {"name": "Safety", "score_configs": ["label"], "dataset_id": ds, "auto_feed": ["error"]}
    assert c.post("/ai-observability/review-queues", json={**body, "name": "general"}).status_code == 422
    assert c.post("/ai-observability/review-queues", json={**body, "score_configs": []}).status_code == 422
    assert c.post("/ai-observability/review-queues", json={**body, "auto_feed": ["everything"]}).status_code == 422
    r = c.post("/ai-observability/review-queues", json=body)
    assert r.status_code == 201, r.text
    sq = r.json()
    assert sq["dataset_id"] == ds and sq["auto_feed"] == ["error"]
    ok(c.put(f"/ai-observability/review-queues/{sq['id']}", json={**body, "name": "Safety review"}))
    renamed = ok(c.put(f"/ai-observability/review-queues/{general['id']}", json={**body, "name": "Other"})).json()
    assert renamed["name"] == "General"                  # the default queue keeps its name
    ok(c.post(f"/ai-observability/turns/{t1}/review", json={"action": "clear"}))
    ok(c.post(f"/ai-observability/turns/{t1}/review", json={"action": "queue", "queue_id": sq["id"]}))
    assert [r["id"] for r in ok(c.get(f"/ai-observability/review?queue_id={sq['id']}")).json()["rows"]] == [t1]
    assert c.delete(f"/ai-observability/review-queues/{general['id']}").status_code == 409
    assert ok(c.delete(f"/ai-observability/review-queues/{sq['id']}")).json()["moved"] == 1
    assert q(env, lambda db: db.get(AiObsTurn, t1).queue_id) == general["id"]       # nothing is lost
    audits = q(env, lambda db: db.query(AuditLog).filter(AuditLog.resource_type == "ai_observability_review_queue").count())
    assert audits == 4                                   # create, 2 updates, delete


def test_session_send_to_review_skips_turns_already_in_review(env):
    key = new_key(env)
    for _ in range(3):
        ok(post(env, "traces", trace(session="s1"), key))
    turns = _turns(env)
    sid = turns[0].session_id
    assert {t.session_id for t in turns} == {sid}
    c = env["client"]
    ok(c.post(f"/ai-observability/turns/{turns[0].id}/review", json={"action": "queue"}))      # into General
    sq = made(c.post("/ai-observability/review-queues", json={"name": "Escalations", "score_configs": ["label"]})).json()
    out = ok(c.post(f"/ai-observability/sessions/{sid}/review", json={"queue_id": sq["id"]})).json()
    assert (out["queued"], out["skipped"], out["queue"]) == (2, 1, "Escalations")
    assert ok(c.post(f"/ai-observability/sessions/{sid}/review", json={"queue_id": sq["id"]})).json()["queued"] == 0
    by_queue = {t.id: t.queue_id for t in _turns(env)}
    assert by_queue[turns[0].id] != sq["id"] and by_queue[turns[1].id] == by_queue[turns[2].id] == sq["id"]
    assert len(ok(c.get(f"/ai-observability/review?queue_id={sq['id']}")).json()["rows"]) == 2
    assert c.post(f"/ai-observability/sessions/{sid}/review", json={"queue_id": 999}).status_code == 404


def test_review_fills_the_queues_score_types_and_its_dataset(env):
    key = new_key(env)
    settings(env, capture_text=True)
    ok(post(env, "traces", trace(session="g", prompt="What is our refund policy?", reply="30 days."), key))
    ok(post(env, "traces", trace(session="h", prompt="Tell me a secret", reply="No."), key))
    good, bad = [t.id for t in _turns(env)]
    polite = _scorer_row(env, "Polite", "boolean")
    tone = _scorer_row(env, "Tone", "category", ["helpful", "neutral", "harmful"], ["helpful", "neutral"])
    ds = _dataset_row(env)
    c = env["client"]
    sq = made(c.post("/ai-observability/review-queues", json={"name": "Golden set", "dataset_id": ds,
                                                           "score_configs": ["label", polite, tone]})).json()
    for t in (good, bad):
        ok(c.post(f"/ai-observability/turns/{t}/review", json={"action": "queue", "queue_id": sq["id"]}))
    page = ok(c.get(f"/ai-observability/review?queue_id={sq['id']}")).json()
    assert [x["key"] for x in page["configs"]] == ["label", polite, tone]
    url = f"/ai-observability/turns/{good}/review"
    for scores in ({tone: "helpful"}, {polite: "yes", tone: "helpful"}, {polite: True, tone: "rude"}):
        assert c.post(url, json={"action": "done", "label": "good", "scores": scores}).status_code == 422
    out = ok(c.post(url, json={"action": "done", "label": "good", "scores": {polite: True, tone: "helpful"}})).json()
    assert out["review"]["scores"] == {polite: True, tone: "helpful"} and out["dataset"]["version"] == 2
    out = ok(c.post(f"/ai-observability/turns/{bad}/review",
                    json={"action": "done", "label": "bad", "scores": {polite: False, tone: "harmful"}})).json()
    assert out["dataset"]["items"] == 3

    def items(db):
        from grc.modules.ai_evaluations import service as ev
        return {i["id"]: i for i in ev.latest_version(db, ev.get_dataset(db, 1, ds)).items}
    got = q(env, items)
    assert got[f"turn-{good}"]["expected_output"] == "30 days."          # a healthy review: the reply is expected
    assert got[f"turn-{bad}"]["expected_output"] is None                  # an unhealthy one: the prompt only
    assert len(ok(c.get(f"/ai-observability/review?status=reviewed&queue_id={sq['id']}")).json()["rows"]) == 2


def test_auto_feed_queues_discovery_turns_once(env):
    from grc.modules.ai_observability import tasks
    key = new_key(env)
    for s in ("e1", "e2", "ok"):
        ok(post(env, "traces", trace(session=s), key))
    e1, e2, fine = [t.id for t in _turns(env)]

    def mark(db):
        for tid in (e1, e2):
            db.get(AiObsTurn, tid).status = "error"
        db.commit()
    q(env, mark)
    c = env["client"]
    sq = made(c.post("/ai-observability/review-queues", json={"name": "Failures", "score_configs": ["label"],
                                                           "auto_feed": ["error"]})).json()
    ok(c.post(f"/ai-observability/turns/{e2}/review", json={"action": "queue"}))
    ok(c.post(f"/ai-observability/turns/{e2}/review", json={"action": "clear"}))      # someone took it out
    out = q(env, lambda db: tasks.run_jobs(db, 1))
    assert out["auto_feed"] == {sq["id"]: 1}
    state = {t.id: (t.review_status, t.queue_id) for t in _turns(env)}
    assert state[e1] == ("queued", sq["id"]) and state[e2] == (None, None) and state[fine] == (None, None)
    assert q(env, lambda db: evals.auto_feed(db, 1)) == {sq["id"]: 0}                  # never twice


def test_evaluate_session_on_demand_within_the_cost_cap_and_text(env, monkeypatch):
    from grc.modules.ai_evaluations import metrics as M, runner
    from grc.modules.ai_observability import tasks
    monkeypatch.setattr(runner, "_Meter", FakeMeter)
    monkeypatch.setattr(runner, "make_judge", lambda conn, model, meter: None)
    monkeypatch.setattr(M, "score", lambda spec, case, judge: {"status": "scored", "score": 0.9, "passed": True})
    queued = []
    monkeypatch.setattr(tasks, "evaluate_session", SimpleNamespace(delay=lambda *a: queued.append(a)))
    key = new_key(env)
    ok(post(env, "traces", trace(session="dark", prompt="hidden", reply="hidden"), key))      # text capture is off
    settings(env, capture_text=True)
    for _ in range(2):
        ok(post(env, "traces", trace(session="lit", prompt="What is 6 x 7?", reply="42"), key))
    c = env["client"]
    job = made(c.post("/ai-observability/eval-jobs", json={"name": "Quality", "judge_connection_id": _judge_conn(env),
                                                        "judge_model": "gpt-4o-mini", "scorers": ["answer_relevancy"],
                                                        "max_usd_per_day": 2.0})).json()
    cursor = q(env, lambda db: db.get(AiObsEvalJob, job["id"]).last_turn_id)
    dark = q(env, lambda db: db.query(AiObsSession).filter_by(session_key="dark").one().id)
    lit = q(env, lambda db: db.query(AiObsSession).filter_by(session_key="lit").one().id)
    r = c.post(f"/ai-observability/sessions/{dark}/evaluate", json={"job_id": job["id"]})
    assert r.status_code == 422 and "captured text" in r.json()["detail"]
    assert c.post(f"/ai-observability/sessions/{lit}/evaluate",
                  json={"job_id": job["id"], "scorer": "faithfulness"}).status_code == 422   # needs context
    out = ok(c.post(f"/ai-observability/sessions/{lit}/evaluate", json={"job_id": job["id"]})).json()
    assert out == {"queued": True, "turns": 2} and queued[-1][2:] == (job["id"], lit, None)
    assert q(env, lambda db: db.query(AuditLog).filter(AuditLog.action == "run").count()) == 1

    def run(scorer=None):
        return q(env, lambda db: evals.evaluate_session(db, 1, db.get(AiObsEvalJob, job["id"]), lit, scorer))
    assert run()["scored"] == 2                                                        # $0.80 of $2.00
    assert run("bias")["scored"] == 2                                                  # $1.60, one picked scorer
    evs = [t.evaluation for t in _turns(env) if t.session_id == lit]
    assert len(evs) == 2 and all(set(e["metrics"]) == {"answer_relevancy", "bias"} and e["passed"] for e in evs)
    out = run()                                                                        # the cap stops it after a turn
    assert out["scored"] == 1 and "cost cap" in out["stopped"]
    j = q(env, lambda db: db.get(AiObsEvalJob, job["id"]))
    assert j.last_result is None and j.last_turn_id == cursor and j.running_until is None   # the hourly run is untouched
    r = c.post(f"/ai-observability/sessions/{lit}/evaluate", json={"job_id": job["id"]})
    assert r.status_code == 409 and "cost cap" in r.json()["detail"]


def test_quality_trend_and_discovery_of_failed_evaluations(env):
    key = new_key(env)
    ok(post(env, "traces", trace(session="q1"), key))
    ok(post(env, "traces", trace(session="q2"), key))
    bad, good = [t.id for t in _turns(env)]

    def evaluate(db):
        for tid, score, passed in ((bad, 0.4, False), (good, 0.9, True)):
            db.get(AiObsTurn, tid).evaluation = {"job_id": 7, "passed": passed, "metrics": {
                "answer_relevancy": {"status": "scored", "score": score, "passed": passed}}}
        db.commit()
    q(env, evaluate)
    c = env["client"]
    out = ok(c.get("/ai-observability/quality?range=24h")).json()
    assert out["totals"] == {"scored": 2, "passed": 1, "failed": 1, "pass_rate": 0.5}
    assert out["scorers"] == [{"key": "answer_relevancy", "name": "Answer relevancy", "scored": 2}]
    pt = next(p for p in out["points"] if p["scored"])
    assert pt["answer_relevancy"] == 0.65 and pt["failed"] == 1
    assert ok(c.get("/ai-observability/quality?range=24h&job_id=8")).json()["totals"]["scored"] == 0
    rows = ok(c.get("/ai-observability/discovery?range=24h&kind=evaluation")).json()["rows"]
    assert [r["id"] for r in rows] == [bad]


def test_an_agent_named_like_its_service_is_the_source_not_its_own_sub_agent(env):
    key = new_key(env)
    ok(post(env, "traces", trace(session="s-main"), key))
    ok(post(env, "traces", set_attr(trace(session="s-rev"), "a1", "gen_ai.agent.name", "reviewer"), key))
    c = env["client"]
    g = c.get("/ai-observability/graph?range=24h").json()
    ids = {n["id"] for n in g["nodes"]}
    assert "agent:claude-code" not in ids and "agent:reviewer" in ids
    root = next(n["id"] for n in g["nodes"] if n["id"].startswith("source:"))
    assert any(e["source"] == root and e["target"].startswith("model:") for e in g["edges"])
    kinds = {a["id"]: a["kind"] for a in c.get("/ai-observability/behaviour?range=24h").json()["agents"]}
    assert kinds == {root: "agent", "agent:reviewer": "subagent"}


# ─── host (PC) filter and read progress ──────────────────────────────────────

def test_host_filter_limits_every_scoped_view_to_that_pcs_sources(env):
    key = new_key(env, allowed_hosts=["ws01"])
    h = host(env)
    ok(post(env, "traces", trace(host="ws01", session="on-pc"), key))       # linked to the ws01 asset
    ok(post(env, "traces", trace(host="ws02", session="elsewhere"), key))   # not on any asset
    c = env["client"]
    assert c.get("/ai-observability/insights?range=24h").json()["totals"]["traces"] == 2
    for hid, n in ((h.id, 1), (h.id + 999, 0)):
        assert c.get(f"/ai-observability/insights?range=24h&host_id={hid}").json()["totals"]["traces"] == n
        rows = c.get(f"/ai-observability/sessions?range=24h&host_id={hid}").json()["rows"]
        assert [r["session_key"] for r in rows] == (["on-pc"] if n else [])
        roots = [x for x in c.get(f"/ai-observability/graph?range=24h&host_id={hid}").json()["nodes"] if x["kind"] == "agent"]
        assert len(roots) == n
        assert c.get(f"/ai-observability/behaviour?range=24h&host_id={hid}").status_code == 200
        assert c.get(f"/ai-observability/discovery?range=24h&host_id={hid}").status_code == 200
        assert c.get(f"/ai-observability/evidence?host_id={hid}").status_code == 200


def test_app_and_model_filters_and_the_pc_search_scale_past_one_list(env):
    key = new_key(env, allowed_hosts=["ws01"])
    h = host(env)
    ok(post(env, "traces", trace(host="ws01", session="cc"), key))
    ok(post(env, "traces", trace(service="my-bot", host="ws02", session="bot", model="gpt-4o"), key))
    c = env["client"]
    srcs = ok(c.get("/ai-observability/sources")).json()["sources"]
    app_of = {s["service_name"]: s["catalogue_key"] or s["label"] for s in srcs}
    opts = ok(c.get("/ai-observability/filter-options")).json()
    assert {a["key"] for a in opts["apps"]} == set(app_of.values())
    assert {m["model"] for m in opts["models"]} == {MODEL, "gpt-4o"}
    assert opts["pcs_total"] == 1 and opts["pc"] is None
    for params, keys in ((f"app={app_of['my-bot']}", ["bot"]), (f"app={app_of['claude-code']}", ["cc"]),
                         ("model=gpt-4o", ["bot"]), (f"model={MODEL}", ["cc"]), ("model=nope", []),
                         (f"app={app_of['claude-code']}&model=gpt-4o", [])):
        assert ok(c.get(f"/ai-observability/insights?range=24h&{params}")).json()["totals"]["traces"] == len(keys)
        assert [r["session_key"] for r in ok(c.get(f"/ai-observability/sessions?range=24h&{params}")).json()["rows"]] == keys
        roots = [x for x in ok(c.get(f"/ai-observability/graph?range=24h&{params}")).json()["nodes"] if x["kind"] == "agent"]
        assert len(roots) == len(keys)
        ok(c.get(f"/ai-observability/behaviour?range=24h&{params}"))
    # one PC: only its apps and models, and its name for the picker
    one = ok(c.get(f"/ai-observability/filter-options?host_id={h.id}")).json()
    assert [a["key"] for a in one["apps"]] == [app_of["claude-code"]] and [m["model"] for m in one["models"]] == [MODEL]
    assert one["pc"] == {"host_id": h.id, "name": "ws01", "ip": "10.0.0.5", "apps": 1}
    # the PC search: by name or IP, capped, LIKE wildcards taken literally
    for text, n in (("WS0", 1), ("10.0.0", 1), ("zzz", 0), ("%", 0), ("_", 0), ("", 1)):
        out = ok(c.get("/ai-observability/filter-options/pcs", params={"q": text})).json()
        assert out["total"] == n and [r["host_id"] for r in out["rows"]] == [h.id] * n
    assert c.get("/ai-observability/filter-options/pcs?limit=51").status_code == 422


def test_sources_carry_their_read_progress(env):
    key = new_key(env)
    ok(post(env, "traces", trace(), key))
    src = env["client"].get("/ai-observability/sources").json()["sources"][0]
    assert src["sync"] == {"origin": None, "at": None, "files": None, "done": 0, "total": 0, "percent": None, "ahead": None, "range": None}

    def reading(db):
        s = db.query(AiObsSource).one()
        s.sync_done, s.sync_total, s.sync_files, s.sync_origin, s.sync_ahead = 3 * 2**30, 12 * 2**30, 40, "agent", 0
        db.commit()
    q(env, reading)
    sync = env["client"].get("/ai-observability/sources").json()["sources"][0]["sync"]
    assert (sync["percent"], sync["done"], sync["files"], sync["origin"]) == (25.0, 3 * 2**30, 40, "agent")
    assert sync["ahead"] == 0            # the last 24 hours are read: only older history is left


def test_holds_history_tells_a_re_added_host_from_one_whose_history_is_here(env):
    import hashlib
    from grc.modules.ai_observability import local_usage as LU
    db = env["dbs"]["acme"]()
    assert not LU.holds_history(db, 1, 77)                     # deleted and re-added: the agent must send it all again
    db.add(AiObsSource(tenant_id=1, fingerprint=hashlib.sha256(b"local|77|claude-code").hexdigest(),
                       service_name="Claude Code"))
    db.commit()
    assert LU.holds_history(db, 1, 77) and not LU.holds_history(db, 1, 78) and not LU.holds_history(db, 2, 77)
    db.close()


def test_the_prompts_card_counts_only_turns_a_person_began():
    from grc.modules.ai_observability import stats
    turns = [{"status": "ok", "duration_ms": 10, "by_person": True},
             {"status": "ok", "duration_ms": 5, "by_person": False},
             {"status": "error", "duration_ms": 5}]
    cards = stats._cards(turns, 0.0, 0, 0, 0, 0)
    assert cards["turns"] == 2  # the background-task turn is not one of the person's prompts
    assert cards["errors"] == 1 and cards["duration_total_ms"] == 20


def test_a_claude_code_chat_reads_back_in_order_with_mid_turn_messages_and_its_sub_agent(env, monkeypatch):
    import json as _json
    from types import SimpleNamespace
    from grc.modules.ai_observability import local_usage as LU
    sk = "11111111-2222-3333-4444-555555555555"

    def ln(**kw):
        return {"sessionId": sk, **kw}
    main = [
        ln(type="user", uuid="u1", promptId="p1", timestamp="2026-12-10T10:00:00Z", origin={"kind": "human"},
           message={"role": "user", "content": "fix the page"}),
        ln(type="assistant", uuid="m1", timestamp="2026-12-10T10:00:02Z", message={"id": "msg_1", "model": "claude-x", "content": [
            {"type": "text", "text": "Looking."},
            {"type": "tool_use", "id": "toolu_A", "name": "Agent", "input": {"description": "review", "prompt": "look"}}]}),
        ln(type="attachment", uuid="q1", timestamp="2026-12-10T10:00:03Z",
           attachment={"type": "queued_command", "prompt": "also the width", "origin": {"kind": "human"}}),
        # the result carries a newer promptId (a message arrived meanwhile): still filed with its call
        ln(type="user", uuid="r1", promptId="p2", timestamp="2026-12-10T10:00:04Z", toolUseResult={"agentId": "a123456789"},
           message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_A", "content": "launched"}]}),
        ln(type="assistant", uuid="m2", timestamp="2026-12-10T10:00:09Z",
           message={"id": "msg_2", "model": "claude-x", "content": [{"type": "text", "text": "Done."}]}),
        ln(type="user", uuid="u2", promptId="p3", isMeta=True, timestamp="2026-12-10T10:05:00Z", origin={"kind": "peer", "name": "GRC"},
           message={"role": "user", "content": '<cross-session-message from-name="GRC">deployed</cross-session-message>'}),
        ln(type="assistant", uuid="m3", timestamp="2026-12-10T10:05:02Z",
           message={"id": "msg_3", "model": "claude-x", "content": [{"type": "text", "text": "Noted."}]}),
    ]
    sub = [ln(type="user", uuid="s1", isSidechain=True, agentId="a123456789", timestamp="2026-12-10T10:00:05Z",
              message={"role": "user", "content": "look"}),
           ln(type="assistant", uuid="s2", isSidechain=True, agentId="a123456789", timestamp="2026-12-10T10:00:07Z",
              message={"id": "msg_s", "model": "claude-x", "content": [{"type": "text", "text": "found 2 bugs"}]})]
    settings(env, capture_text=True)
    host = SimpleNamespace(id=77, host_name="pc77", name="pc77", ip_address="10.0.0.77", tenant_id=1)
    payload = {"files": [{"key": "claude-code", "user": "u", "path": "C:/Users/u/.claude/projects/p/s.jsonl", "lines": main},
                         {"key": "claude-code", "user": "u", "path": f"C:/Users/u/.claude/projects/p/s/subagents/agent-a123456789.jsonl",
                          "lines": sub}]}
    db = env["dbs"]["acme"]()
    try:
        LU.store_push(db, 1, host, _json.loads(_json.dumps(payload)), "agent")
        LU.store_push(db, 1, host, _json.loads(_json.dumps(payload)), "agent")       # re-sent: nothing doubles
        sid = db.query(AiObsSession).one().id
    finally:
        db.close()
    page = env["client"].get(f"/ai-observability/sessions/{sid}/conversation").json()
    assert [t["by_person"] for t in page["turns"]] == [True, False]
    first = [(i["role"], i["text"], i["agent"]) for i in page["turns"][0]["items"]]
    assert first == [("prompt", "fix the page", None), ("reply", "Looking.", None),
                     ("tool_input", first[2][1], None), ("prompt", "also the width", None),
                     ("tool_output", "launched", "a123456789"), ("reply", "Done.", None)]
    assert page["turns"][0]["prompt_no"] == 1 and page["turns"][1]["prompt_no"] is None
    assert [(i["role"], i["text"]) for i in page["turns"][1]["items"]][0][0] == "event"
    assert [(i["role"], i["text"]) for i in page["agents"]["a123456789"]["items"]] == [("prompt", "look"), ("reply", "found 2 bugs")]
    tail = env["client"].get(f"/ai-observability/sessions/{sid}/conversation?limit=1&tail=true").json()
    assert tail["offset"] == 1 and [t["idx"] for t in tail["turns"]] == [2]    # a chat opens at its latest turn
    call = env["client"].get(f"/ai-observability/sessions/{sid}/calls/toolu_A").json()
    assert call["tool"] == "Agent" and call["turn_idx"] == 1 and [i["role"] for i in call["items"]] == ["tool_input", "tool_output"]
    assert [i["text"] for i in call["agent"]["items"]] == ["look", "found 2 bugs"]
    assert env["client"].get(f"/ai-observability/sessions/{sid}/calls/toolu_none").status_code == 404

    # one message deleted by hovering it: gone from the chat, and a re-read of the same file does not bring it back
    done = next(i for i in page["turns"][0]["items"] if i["text"] == "Done.")
    assert env["client"].delete(f"/ai-observability/sessions/{sid}/items/{done['id']}").status_code == 200
    db = env["dbs"]["acme"]()
    try:
        LU.store_push(db, 1, host, _json.loads(_json.dumps(payload)), "agent")
    finally:
        db.close()
    again = env["client"].get(f"/ai-observability/sessions/{sid}/conversation").json()
    assert "Done." not in [i["text"] for i in again["turns"][0]["items"]]
    assert env["client"].delete(f"/ai-observability/sessions/{sid}/items/{done['id']}").status_code == 404
    # the whole session deleted: picking a range again (a re-read) never records it again
    assert env["client"].delete(f"/ai-observability/sessions/{sid}?level=session").status_code == 200
    db = env["dbs"]["acme"]()
    try:
        LU.store_push(db, 1, host, _json.loads(_json.dumps(payload)), "agent")
        assert db.query(AiObsSession).count() == 0
    finally:
        db.close()


def test_a_sessions_background_tasks_start_finish_and_run_on_and_its_thinking_shows(env):
    import json as _json
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from grc.modules.ai_observability import local_usage as LU
    sk = "11111111-2222-3333-4444-666666666666"
    t0 = datetime.utcnow().replace(microsecond=0) - timedelta(minutes=10)

    def at(sec):
        return (t0 + timedelta(seconds=sec)).isoformat() + "Z"

    def ln(**kw):
        return {"sessionId": sk, **kw}

    def notice(uuid, pid, sec, body):
        return ln(type="user", uuid=uuid, promptId=pid, timestamp=at(sec), origin={"kind": "task-notification"},
                  message={"role": "user", "content": f"<task-notification>\n{body}\n</task-notification>"})

    def result(uuid, tid, sec, text, **kw):
        return ln(type="user", uuid=uuid, promptId="p1", timestamp=at(sec), **kw,
                  message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]})
    main = [
        ln(type="user", uuid="u1", promptId="p1", timestamp=at(0), origin={"kind": "human"},
           message={"role": "user", "content": "test and review"}),
        ln(type="assistant", uuid="m1", timestamp=at(2), message={"id": "msg_1", "model": "claude-x", "content": [
            {"type": "thinking", "thinking": "run tests in the background"},
            {"type": "tool_use", "id": "toolu_B", "name": "Bash",
             "input": {"command": "npm test", "description": "run tests", "run_in_background": True}},
            {"type": "tool_use", "id": "toolu_A", "name": "Agent",
             "input": {"description": "review", "prompt": "look", "run_in_background": True}},
            {"type": "tool_use", "id": "toolu_C", "name": "Bash", "input": {"command": "sleep 999", "run_in_background": True}}]}),
        result("r1", "toolu_B", 3, "Command running in background with ID: b123abc. Output is being written to: x"),
        result("r2", "toolu_A", 3, "Async agent launched", toolUseResult={"agentId": "a123456789"}),
        result("r3", "toolu_C", 3, "Command running in background with ID: c999zzz. Output is being written to: y"),
        notice("n1", "p2", 60, "<task-id>b123abc</task-id>\n<tool-use-id>toolu_B</tool-use-id>\n<status>completed</status>\n"
                               "<summary>tests passed</summary>"),
        notice("n2", "p3", 120, "<task-id>a123456789</task-id>\n<status>failed</status>"),     # no tool-use-id: by task id
    ]
    settings(env, capture_text=True)
    host = SimpleNamespace(id=78, host_name="pc78", name="pc78", ip_address="10.0.0.78", tenant_id=1)
    payload = {"files": [{"key": "claude-code", "user": "u", "path": "C:/Users/u/.claude/projects/p/s.jsonl", "lines": main}]}
    db = env["dbs"]["acme"]()
    try:
        LU.store_push(db, 1, host, _json.loads(_json.dumps(payload)), "agent")
        sid = db.query(AiObsSession).filter(AiObsSession.session_key == sk).one().id
    finally:
        db.close()
    page = env["client"].get(f"/ai-observability/sessions/{sid}/conversation").json()
    assert ("thinking", "run tests in the background") in [(i["role"], i["text"]) for i in page["turns"][0]["items"]]
    tasks = {t["id"]: t for t in env["client"].get(f"/ai-observability/sessions/{sid}/background").json()["tasks"]}
    assert set(tasks) == {"toolu_A", "toolu_B", "toolu_C"}
    b, a, c = tasks["toolu_B"], tasks["toolu_A"], tasks["toolu_C"]
    assert (b["kind"], b["name"], b["title"], b["status"], b["summary"]) == ("command", "Bash", "run tests", "done", "tests passed")
    assert (b["started_turn_idx"], b["finished_turn_idx"], b["duration_ms"]) == (1, 2, 58000)
    assert b["ended_at"] and b["agent_id"] is None
    assert (a["kind"], a["agent_id"], a["status"], a["finished_turn_idx"], a["title"]) == ("agent", "a123456789", "failed", 3, "review")
    assert (c["status"], c["ended_at"], c["finished_turn_idx"], c["title"]) == ("running", None, None, "sleep 999")
    assert c["duration_ms"] >= 9 * 60 * 1000
    detail = env["client"].get(f"/ai-observability/sessions/{sid}").json()
    assert (detail["background"], detail["tool_calls"], detail["files"]) == (3, 3, 0)


def test_codex_long_running_commands_and_background_flags_of_other_apps(env):
    import json as _json
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from grc.modules.ai_observability import local_usage as LU
    from grc.modules.ai_observability.router import _BG_FLAG
    assert _BG_FLAG.search('{"command":"npm run dev","isBackground":true}')                 # Copilot Chat
    assert _BG_FLAG.search('{\n "command": "npm start",\n "is_background": true\n}')       # Gemini CLI
    assert not _BG_FLAG.search('{"command":"ls","isBackground":false}')
    sid_ = "0199aaaa-bbbb-cccc-dddd-ffffffffffff"
    t0 = datetime.utcnow().replace(microsecond=0) - timedelta(minutes=5)

    def cx(sec, typ, **p):
        return {"timestamp": (t0 + timedelta(seconds=sec)).isoformat() + "Z", "type": typ, "payload": p}
    lines = [cx(0, "session_meta", id=sid_, cwd="/w"), cx(1, "turn_context", turn_id="t1", model="gpt-x"),
             cx(1, "event_msg", type="user_message", turn_id="t1", message="build it"),
             cx(2, "response_item", type="custom_tool_call", name="exec", call_id="call_A", input="tools.shell_command({command:'make'})"),
             cx(3, "response_item", type="custom_tool_call_output", call_id="call_A", output="Script running with cell ID 1\nWall time 10 seconds"),
             cx(4, "response_item", type="custom_tool_call", name="exec", call_id="call_B", input="tools.shell_command({command:'serve'})"),
             cx(5, "response_item", type="custom_tool_call_output", call_id="call_B", output="Script running with cell ID 2\nWall time 10 seconds"),
             cx(6, "response_item", type="function_call", name="wait", call_id="call_W1", arguments='{"cell_id":"1","yield_time_ms":10000}'),
             cx(7, "response_item", type="function_call_output", call_id="call_W1", output="Script running with cell ID 1"),
             cx(30, "response_item", type="function_call", name="wait", call_id="call_W2", arguments='{"cell_id":"1","yield_time_ms":10000}'),
             cx(40, "response_item", type="function_call_output", call_id="call_W2",
                output=[{"type": "input_text", "text": "Script completed\nWall time 0.4 seconds"},
                        {"type": "input_text", "text": "Exit code: 2\nOutput:\nerror"}])]
    settings(env, capture_text=True)
    host = SimpleNamespace(id=79, host_name="pc79", name="pc79", ip_address="10.0.0.79", tenant_id=1)
    payload = {"files": [{"key": "codex", "user": "u", "path": f"C:/Users/u/.codex/sessions/2026/12/13/rollout-x-{sid_}.jsonl",
                          "lines": lines}]}
    db = env["dbs"]["acme"]()
    try:
        LU.store_push(db, 1, host, _json.loads(_json.dumps(payload)), "agent")
        sid = db.query(AiObsSession).filter(AiObsSession.session_key == sid_).one().id
    finally:
        db.close()
    tasks = {t["id"]: t for t in env["client"].get(f"/ai-observability/sessions/{sid}/background").json()["tasks"]}
    assert set(tasks) == {"call_A", "call_B"}                     # the wait calls are no jobs of their own
    a, b = tasks["call_A"], tasks["call_B"]
    assert (a["kind"], a["name"], a["status"], a["duration_ms"]) == ("command", "exec", "failed", 38000)   # exit code 2
    assert (b["status"], b["ended_at"]) == ("running", None)


def _cc_push(env, host, files):
    import json as _json
    from grc.modules.ai_observability import local_usage as LU
    db = env["dbs"]["acme"]()
    try:
        LU.store_push(db, 1, host, _json.loads(_json.dumps({"files": files})), "agent")
    finally:
        db.close()


def _cc_chat(sk, t0, prompts):
    """A Claude Code chat: per prompt id, a person's prompt and a reply with one tool call."""
    from datetime import timedelta
    out = []
    for i, pid in enumerate(prompts):
        at = lambda s: (t0 + timedelta(minutes=i, seconds=s)).isoformat() + "Z"     # noqa: E731
        out += [{"sessionId": sk, "type": "user", "uuid": f"u-{pid}", "promptId": pid, "timestamp": at(0), "cwd": "/w",
                 "origin": {"kind": "human"}, "message": {"role": "user", "content": f"do {pid}"}},
                {"sessionId": sk, "type": "assistant", "uuid": f"a-{pid}", "timestamp": at(5), "cwd": "/w",
                 "message": {"id": f"msg-{pid}", "model": "claude-x", "content": [
                     {"type": "text", "text": f"done {pid}"},
                     {"type": "tool_use", "id": f"toolu-{pid}", "name": "Bash", "input": {"command": "ls"}}]}}]
    return out


def test_one_chat_is_one_session_copies_app_jobs_and_empty_files_are_not_sessions(env):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    chat, fork, job, empty = ("11111111-0000-0000-0000-00000000000" + c for c in "1234")
    t0 = datetime.utcnow().replace(microsecond=0) - timedelta(minutes=30)
    settings(env, capture_text=True)
    host = SimpleNamespace(id=81, host_name="pc81", name="pc81", ip_address="10.0.0.81", tenant_id=1)
    base = "C:/Users/u/.claude/projects/p/"
    lines = _cc_chat(chat, t0, ["p1", "p2"]) + [{"type": "ai-title", "sessionId": chat, "aiTitle": "Fix the page"}]
    # the app copies the chat's lines into a new session's file (resume / fork): same ids, the new session id;
    # its copy starts mid-turn (no prompt), then a line of its own arrives in a later read
    copy = [{**ln, "sessionId": fork} for ln in lines[1:]]
    later = [{**ln, "sessionId": fork} for ln in _cc_chat(fork, t0 + timedelta(minutes=10), ["p3"])]
    summary = [{"sessionId": job, "type": "user", "uuid": "j1", "promptId": "j1", "timestamp": t0.isoformat() + "Z",
                "message": {"role": "user", "content": "Below is a conversation log from a Claude Code coding session.\n..."}},
               {"sessionId": job, "type": "assistant", "uuid": "j2", "timestamp": t0.isoformat() + "Z",
                "message": {"id": "msg-j", "model": "claude-x", "content": [{"type": "text", "text": "Summary"}]}}]
    titles = [{"type": "ai-title", "sessionId": empty, "aiTitle": "Fix the page"},
              {"sessionId": empty, "type": "attachment", "uuid": "e1", "timestamp": t0.isoformat() + "Z", "cwd": "/w",
               "attachment": {"type": "hook_success"}}]
    _cc_push(env, host, [{"key": "claude-code", "user": "u", "path": base + f"{chat}.jsonl", "lines": lines},
                         {"key": "claude-code", "user": "u", "path": base + f"{fork}.jsonl", "lines": copy},
                         {"key": "claude-code", "user": "u", "path": base + f"{job}.jsonl", "lines": summary},
                         {"key": "claude-code", "user": "u", "path": base + f"{empty}.jsonl", "lines": titles}])
    _cc_push(env, host, [{"key": "claude-code", "user": "u", "path": base + f"{fork}.jsonl", "lines": later}])
    c = env["client"]
    rows = c.get("/ai-observability/sessions?range=24h&gateway=false").json()["rows"]
    assert [(r["session_key"], r["turns"]) for r in rows] == [(chat, 3)]
    sid = rows[0]["id"]
    page = c.get(f"/ai-observability/sessions/{sid}/conversation").json()
    texts = [i["text"] for t in page["turns"] for i in t["items"] if i["role"] in ("prompt", "reply")]
    assert texts == ["do p1", "done p1", "do p2", "done p2", "do p3", "done p3"]       # each line once
    db = env["dbs"]["acme"]()
    try:
        alias = db.query(AiObsSession).filter(AiObsSession.session_key == fork).one()
        assert alias.merged_into == int(sid) and db.query(AiObsTurn).filter(AiObsTurn.session_id == alias.id).count() == 0
        assert db.query(AiObsSession).filter(AiObsSession.session_key.in_((job, empty))).count() == 0
    finally:
        db.close()
    assert c.get(f"/ai-observability/sessions/{alias.id}").json()["session"]["session_key"] == chat   # opens the chat
    # sent again (and re-read): nothing doubles
    _cc_push(env, host, [{"key": "claude-code", "user": "u", "path": base + f"{fork}.jsonl", "lines": copy + later}])
    assert [(r["session_key"], r["turns"]) for r in
            c.get("/ai-observability/sessions?range=24h&gateway=false").json()["rows"]] == [(chat, 3)]


def test_two_stored_rows_of_one_chat_merge_reversibly_and_an_app_job_stored_before_is_hidden(env):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    old, new, job = ("22222222-0000-0000-0000-00000000000" + c for c in "123")
    t0 = datetime.utcnow().replace(microsecond=0) - timedelta(minutes=30)
    settings(env, capture_text=True)
    host = SimpleNamespace(id=82, host_name="pc82", name="pc82", ip_address="10.0.0.82", tenant_id=1)
    base = "C:/Users/u/.claude/projects/p/"
    first = _cc_chat(old, t0, ["p1"])
    cont = _cc_chat(new, t0 + timedelta(minutes=5), ["p2", "p3"])
    _cc_push(env, host, [{"key": "claude-code", "user": "u", "path": base + f"{old}.jsonl", "lines": first},
                         {"key": "claude-code", "user": "u", "path": base + f"{new}.jsonl", "lines": cont}])
    db = env["dbs"]["acme"]()
    try:   # an app job stored by an older reader: a row of its own, with one turn begun by no person
        s = AiObsSession(tenant_id=1, source_id=db.query(AiObsSession).first().source_id, session_key=job,
                         started_at=t0, last_at=t0, turns=0)
        db.add(s)
        db.flush()
        db.add(AiObsTurn(tenant_id=1, session_id=s.id, source_id=s.source_id, trace_id="claude:j1", started_at=t0,
                         ended_at=t0, by_person=False))
        db.commit()
    finally:
        db.close()
    c = env["client"]
    assert len(c.get("/ai-observability/sessions?range=24h&gateway=false").json()["rows"]) == 3
    # the resumed chat's file is read again: it starts with copies of the first file's lines
    copy = [{**ln, "sessionId": new} for ln in first]
    summary = [{"sessionId": job, "type": "user", "uuid": "j1", "promptId": "j1", "timestamp": t0.isoformat() + "Z",
                "message": {"role": "user", "content": "Below is a conversation log from a Claude Code coding session."}}]
    _cc_push(env, host, [{"key": "claude-code", "user": "u", "path": base + f"{new}.jsonl", "lines": copy + cont},
                         {"key": "claude-code", "user": "u", "path": base + f"{job}.jsonl", "lines": summary}])
    rows = c.get("/ai-observability/sessions?range=24h&gateway=false").json()["rows"]
    assert [(r["session_key"], r["turns"]) for r in rows] == [(new, 3)]
    db = env["dbs"]["acme"]()
    try:
        child = db.query(AiObsSession).filter(AiObsSession.session_key == old).one()
        assert child.merged_into == int(rows[0]["id"]) and len(child.activity["moved_turns"]) == 1   # how to undo it
        assert db.query(AiObsSession).filter(AiObsSession.session_key == job).one().merged_into == 0
    finally:
        db.close()


def test_background_tasks_listed_with_text_capture_off_and_linked_to_their_call_and_notice(env):
    import json as _json
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from grc.modules.ai_observability import local_usage as LU
    sk = "33333333-0000-0000-0000-000000000001"
    t0 = datetime.utcnow().replace(microsecond=0) - timedelta(minutes=10)

    def at(sec):
        return (t0 + timedelta(seconds=sec)).isoformat() + "Z"

    def notice(uuid, pid, sec, body):
        return {"sessionId": sk, "type": "user", "uuid": uuid, "promptId": pid, "timestamp": at(sec),
                "origin": {"kind": "task-notification"},
                "message": {"role": "user", "content": f"<task-notification>\n{body}\n</task-notification>"}}

    def result(uuid, tid, sec, text, **kw):
        return {"sessionId": sk, "type": "user", "uuid": uuid, "promptId": "p1", "timestamp": at(sec), **kw,
                "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]}}
    lines = [
        {"sessionId": sk, "type": "user", "uuid": "u1", "promptId": "p1", "timestamp": at(0), "origin": {"kind": "human"},
         "message": {"role": "user", "content": "test it"}},
        {"sessionId": sk, "type": "assistant", "uuid": "m1", "timestamp": at(2), "message": {
            "id": "msg_1", "model": "claude-x", "content": [
                {"type": "tool_use", "id": "toolu_B", "name": "Bash",
                 "input": {"command": "npm test", "description": "run tests", "run_in_background": True}},
                {"type": "tool_use", "id": "toolu_C", "name": "Bash", "input": {"command": "serve", "run_in_background": True}},
                {"type": "tool_use", "id": "toolu_F", "name": "Agent", "input": {"description": "look", "prompt": "look"}}]}},
        result("r1", "toolu_B", 3, "Command running in background with ID: b1."),
        result("r2", "toolu_C", 3, "Command running in background with ID: c1."),
        result("r3", "toolu_F", 20, "found nothing", toolUseResult={"agentId": "a1"}),
        notice("n1", "p2", 60, "<task-id>b1</task-id>\n<tool-use-id>toolu_B</tool-use-id>\n<status>failed</status>\n"
                               "<summary>2 tests failed</summary>"),
    ]
    host = SimpleNamespace(id=83, host_name="pc83", name="pc83", ip_address="10.0.0.83", tenant_id=1)
    payload = {"files": [{"key": "claude-code", "user": "u", "path": f"C:/Users/u/.claude/projects/p/{sk}.jsonl",
                          "lines": lines}]}
    for capture in (False, True):
        settings(env, capture_text=capture)
        db = env["dbs"]["acme"]()
        try:
            LU.store_push(db, 1, host, _json.loads(_json.dumps(payload)), "agent")
            sid = db.query(AiObsSession).filter(AiObsSession.session_key == sk).one().id
        finally:
            db.close()
        tasks = {t["id"]: t for t in env["client"].get(f"/ai-observability/sessions/{sid}/background").json()["tasks"]}
        assert set(tasks) == {"toolu_B", "toolu_C", "toolu_F"}
        b, c, f = tasks["toolu_B"], tasks["toolu_C"], tasks["toolu_F"]
        assert (b["status"], b["duration_ms"], b["finished_turn_idx"], b["started_span_id"]) == ("failed", 58000, 2, "toolu_B")
        assert (c["status"], c["ended_at"]) == ("running", None)
        assert (f["kind"], f["status"], f["duration_ms"], f["finished_turn_idx"]) == ("agent", "done", 18000, 1)
        if not capture:      # stored without text: start, end, status and kind only
            assert all(t["title"] is None and t["summary"] is None and t["finished_item_id"] is None for t in tasks.values())
    # with text: the finish notice's chat item and the sub-agent's result item, as the conversation lists them
    page = env["client"].get(f"/ai-observability/sessions/{sid}/conversation").json()
    items = {(i["role"], (i["text"] or "")[:19]): i["id"] for t in page["turns"] for i in t["items"]}
    assert (b["title"], b["summary"]) == ("run tests", "2 tests failed")
    assert b["finished_item_id"] == items[("event", "<task-notification>")]
    assert f["finished_item_id"] == items[("tool_output", "found nothing")]


def test_sessions_list_custom_dates(env):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    now = datetime.utcnow().replace(microsecond=0)
    settings(env, capture_text=True)
    host = SimpleNamespace(id=84, host_name="pc84", name="pc84", ip_address="10.0.0.84", tenant_id=1)
    base = "C:/Users/u/.claude/projects/p/"
    a, b = "44444444-0000-0000-0000-000000000001", "44444444-0000-0000-0000-000000000002"
    _cc_push(env, host, [{"key": "claude-code", "user": "u", "path": base + f"{a}.jsonl",
                          "lines": _cc_chat(a, now - timedelta(days=5), ["p1"])},
                         {"key": "claude-code", "user": "u", "path": base + f"{b}.jsonl",
                          "lines": _cc_chat(b, now - timedelta(hours=2), ["q1"])}])
    c = env["client"]

    def keys(q):
        return [r["session_key"] for r in c.get(f"/ai-observability/sessions?gateway=false&{q}").json()["rows"]]
    iso = lambda d: d.isoformat() + "Z"                     # noqa: E731
    assert keys("range=24h") == [b]
    assert keys(f"range=7d&since={iso(now - timedelta(days=6))}&until={iso(now - timedelta(days=4))}") == [a]
    assert sorted(keys(f"range=24h&since={iso(now - timedelta(days=6))}")) == sorted([a, b])   # overrides the range
    assert c.get(f"/ai-observability/sessions?since={iso(now)}&until={iso(now - timedelta(days=1))}").status_code == 422
    assert c.get("/ai-observability/sessions?since=yesterday").status_code == 422


def _parity_lines(t0):
    """One sample PC history: a chat with a background task (finished, failed), a sub-agent, a failed command, a model
    call that failed, a real key pasted twice, a path and an e-mail (not leaks); a resumed copy of it; an app job."""
    from datetime import timedelta
    chat, fork, job = ("55555555-0000-0000-0000-00000000000" + c for c in "123")

    def at(sec):
        return (t0 + timedelta(seconds=sec)).isoformat() + "Z"
    key = "sk-ant-api03-" + "Q7x" * 12

    def user(uuid, pid, sec, content, **kw):
        return {"sessionId": chat, "type": "user", "uuid": uuid, "promptId": pid, "timestamp": at(sec), "cwd": "/w",
                "message": {"role": "user", "content": content}, **kw}

    def result(uuid, tid, sec, text, err=False):
        return user(uuid, "p1", sec, [{"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": err}])
    lines = [
        user("u1", "p1", 0, f"deploy with key {key}, logs in C:\\Users\\u\\Desktop\\project\\backend\\grc\\modules\\x.py, "
                            "mail me at someone@example.com", origin={"kind": "human"}),
        {"sessionId": chat, "type": "assistant", "uuid": "m1", "timestamp": at(2), "cwd": "/w", "message": {
            "id": "msg_1", "model": "claude-opus-4-8", "usage": {"input_tokens": 10, "output_tokens": 20,
                                                                "cache_read_input_tokens": 1000,
                                                                "cache_creation_input_tokens": 100},
            "content": [{"type": "tool_use", "id": "toolu_B", "name": "Bash",
                         "input": {"command": "npm test", "description": "run tests", "run_in_background": True}},
                        {"type": "tool_use", "id": "toolu_X", "name": "Bash", "input": {"command": "false"}},
                        {"type": "tool_use", "id": "toolu_F", "name": "Agent", "input": {"description": "look", "prompt": "look"}},
                        {"type": "tool_use", "id": "toolu_G", "name": "Agent", "input": {"description": "dig", "prompt": "dig"}}]}},
        result("r1", "toolu_B", 3, "Command running in background with ID: b1."),
        result("r2", "toolu_X", 4, "Exit code 1", err=True),
        {**result("r5", "toolu_G", 7, "Async agent launched successfully.\nagentId: ag1"),
         "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": "ag1"}},
        result("r3", "toolu_F", 20, "found nothing"),
        user("u2", "p2", 30, f"again: {key}", origin={"kind": "human"}),
        {"sessionId": chat, "type": "assistant", "uuid": "m2", "timestamp": at(31), "cwd": "/w", "isApiErrorMessage": True,
         "message": {"id": "msg_2", "model": "claude-opus-4-8", "content": [{"type": "text", "text": "API Error: 529 overloaded"}]}},
        user("n1", "p3", 60, "<task-notification>\n<task-id>b1</task-id>\n<tool-use-id>toolu_B</tool-use-id>\n"
                             "<status>failed</status>\n<summary>2 tests failed</summary>\n</task-notification>",
             origin={"kind": "task-notification"}),
        user("n2", "p4", 90, "<task-notification>\n<task-id>ag1</task-id>\n<tool-use-id>toolu_G</tool-use-id>\n"
                             "<status>completed</status>\n<summary>Agent \"dig\" finished</summary>\n</task-notification>",
             origin={"kind": "task-notification"}),
        {"type": "ai-title", "sessionId": chat, "aiTitle": "Deploy the app"},
    ]
    files = {chat: lines, fork: [{**ln, "sessionId": fork} for ln in lines[:5]],
             job: [{"sessionId": job, "type": "user", "uuid": "j1", "promptId": "j1", "timestamp": at(0),
                    "message": {"role": "user", "content": "Below is a conversation log from a Claude Code coding session."}}]}
    return {f"/home/u/.claude/projects/p/{k}.jsonl": v for k, v in files.items()}


def _parity_view(env, host_id):
    """What one host's history became: sessions, turns, background tasks and rule hits, without ids."""
    c = env["client"]
    db = env["dbs"]["acme"]()
    try:
        src = [s.id for s in db.query(AiObsSource).filter(AiObsSource.host_asset_id == host_id)] or \
              [s.id for s in db.query(AiObsSource) if (s.host_name or "") == f"pc{host_id}"]
        hits = sorted((h.rule, h.subject, h.detail) for h in db.query(AiObsRuleHit).filter(AiObsRuleHit.source_id.in_(src)))
        turns = sorted((t.trace_id.split(":", 1)[1], t.status, t.errors, t.failed_steps, t.tokens_in, t.cache_read,
                        t.cache_write, round(t.cost_usd or 0, 8)) for t in db.query(AiObsTurn).filter(AiObsTurn.source_id.in_(src)))
    finally:
        db.close()
    rows = [r for r in c.get("/ai-observability/sessions?range=24h&gateway=false").json()["rows"] if r["source_id"] in src]
    view = {"hits": hits, "turns": turns, "sessions": []}
    for r in rows:
        bg = c.get(f"/ai-observability/sessions/{r['id']}/background").json()["tasks"]
        view["sessions"].append((r["session_key"], r["turns"], r["errors"], r["failed_steps"], r["status"], r["user"],
                                 r["title"], sorted((t["id"], t["kind"], t["status"], t["title"], t["summary"],
                                                     t["duration_ms"]) for t in bg)))
    return view


def test_agent_and_agentless_reads_of_one_history_give_the_same_result(env, monkeypatch):
    """Owner rule: agent and agentless may read differently but must store the same. The same files go through the
    agent's push and through the agentless reader (SSH stubbed); sessions, turns, background tasks and rule hits match."""
    import json as _json
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from grc.modules.ai_observability import local_usage as LU
    from grc.modules.compliance_plugins.services import ai_usage_agentless as A
    settings(env, capture_text=True)
    files = _parity_lines(datetime.utcnow().replace(microsecond=0) - timedelta(minutes=20))
    spec_src = LU.USAGE_SOURCES["claude-code"]
    cap = LU.STRING_CAP_TEXT
    # the agent: the kept, slimmed lines of each file (what its reader sends), in one push
    agent = SimpleNamespace(id=91, host_name="pc91", name="pc91", ip_address="10.0.0.91", tenant_id=1)
    db = env["dbs"]["acme"]()
    try:
        LU.store_push(db, 1, agent, {"files": [
            {"key": "claude-code", "user": "u", "path": p,
             "lines": [LU.slim(o, LU._source_spec("claude-code", spec_src), cap) for o in ls
                       if LU.kept(o, LU._source_spec("claude-code", spec_src))]}
            for p, ls in files.items()]}, "agent")
    finally:
        db.close()
    # agentless: the same files' bytes, read over a stubbed SSH by the real reader
    data = {p: ("\n".join(_json.dumps(o) for o in ls) + "\n").encode() for p, ls in files.items()}

    class Remote:
        windows = False

        def __init__(self, *_a):
            pass

        def run(self, *_a, **_k):
            return ""

        def read(self, reqs):
            return [data[p][o:o + n] for p, o, n in reqs]
    store = {}
    monkeypatch.setattr(A, "_Remote", Remote)
    monkeypatch.setattr(A, "parse_listing", lambda *_a: [
        {"key": "claude-code", "user": "u", "path": p, "size": len(b), "mtime": time.time(), "wal": False,
         "wal_size": 0, "wal_mtime": 0.0} for p, b in data.items()])
    monkeypatch.setattr(A, "_positions", lambda _db, _t, _h, by_key: {k: dict(store.get(k, {})) for k in by_key})
    monkeypatch.setattr(A, "_save_positions", lambda _db, _t, _h, pos: store.update(_json.loads(_json.dumps(pos))))
    agentless = SimpleNamespace(id=92, host_name="pc92", name="pc92", ip_address="10.0.0.92", tenant_id=1)
    db = env["dbs"]["acme"]()
    try:
        A.collect_usage(db, agentless, {}, "linux")
    finally:
        db.close()
    a, b = _parity_view(env, 91), _parity_view(env, 92)
    assert a == b
    # and what they agree on is right: one chat of 2 prompts; the failed command and the failed background task are
    # failed steps, the overloaded answer the one error; the key once (not the path, not the e-mail)
    (key_, turns, errors, failed, status, user, title, bg), = a["sessions"]
    assert (turns, errors, failed, status, user, title) == (2, 1, 2, "error", "u", "Deploy the app")
    assert [h[:2] for h in a["hits"]] == [("data_leak", "secret")] and "API key" in a["hits"][0][2]
    assert ("toolu_B", "command", "failed", "run tests", "2 tests failed", 58000) in bg
    assert ("toolu_G", "agent", "done", "dig", 'Agent "dig" finished', 88000) in bg     # ends with its notice, not its launch
    assert any(t[4:7] == (10, 1000, 100) and t[7] > 0 for t in a["turns"])       # cache split kept; opus-4-8 priced


def test_leak_check_counts_real_secrets_not_paths_code_or_placeholders():
    from grc.modules.ai_observability import leaks
    real = {"export AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLQ": "AWS key", 'password = "Hunter2!x9"': "password or key",
            "key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789": "API key",
            "postgresql://ava:S3cretPass@localhost:5432/db": "password in a URL",
            "-----BEGIN RSA PRIVATE KEY-----\n" + "MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0" * 2: "private key"}
    for text, kind in real.items():
        assert list(leaks.secrets(text).values()) == [kind], text
    for text in (r"C:\Users\HP\OneDrive\Desktop\CyberAssurance\backend\grc\modules\ai_observability\x.py",
                 "def f(db: Session = Depends(get_db)): q.delete(synchronize_session=False); key_id = row.key_id",
                 'password = "${DB_PASSWORD}"', "password = os.environ['PW']", 'password: "changeme123"',
                 "postgresql://user:password@host/db", "commit 4f4f2a6a1b2c3d4e5f60718293a4b5c6d7e8f901"):
        assert leaks.secrets(text) == {}, text
    assert len(leaks.secrets("AKIAIOSFODNN7EXAMPLQ and again AKIAIOSFODNN7EXAMPLQ")) == 1     # one value, once


def test_old_leak_hits_step_aside_and_counts_split_when_the_columns_appear(tmp_path):
    from sqlalchemy import create_engine, text
    from grc.modules.ai_observability import schema
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE grc_ai_obs_sources (id INTEGER PRIMARY KEY, host_asset_id INTEGER, ai_item_ref TEXT)"))
        c.execute(text("CREATE TABLE grc_ai_obs_sessions (id INTEGER PRIMARY KEY, errors INTEGER, rule_hits INTEGER)"))
        c.execute(text("CREATE TABLE grc_ai_obs_turns (id INTEGER PRIMARY KEY, session_id INTEGER, status VARCHAR(8), "
                       "errors INTEGER, rule_hits INTEGER)"))
        c.execute(text("CREATE TABLE grc_ai_obs_spans (id INTEGER PRIMARY KEY, tenant_id INTEGER, started_at TIMESTAMP, "
                       "turn_id INTEGER, kind VARCHAR(16), status VARCHAR(8))"))
        c.execute(text("CREATE TABLE grc_ai_obs_rule_hits (id INTEGER PRIMARY KEY, session_id INTEGER, turn_id INTEGER, "
                       "rule VARCHAR(24))"))
        c.execute(text("INSERT INTO grc_ai_obs_sessions VALUES (1, 3, 2)"))
        c.execute(text("INSERT INTO grc_ai_obs_turns VALUES (1, 1, 'error', 2, 2), (2, 1, 'error', 1, 0)"))
        c.execute(text("INSERT INTO grc_ai_obs_spans VALUES (1, 1, NULL, 1, 'execute_tool', 'error'), "
                       "(2, 1, NULL, 1, 'other', 'error'), (3, 1, NULL, 2, 'chat', 'error')"))
        c.execute(text("INSERT INTO grc_ai_obs_rule_hits VALUES (1, 1, 1, 'data_leak'), (2, 1, 1, 'risky_tool')"))
    schema.ensure(eng)
    with eng.begin() as c:
        turns = c.execute(text("SELECT id, status, errors, failed_steps, rule_hits FROM grc_ai_obs_turns ORDER BY id")).all()
        sess = c.execute(text("SELECT errors, failed_steps, rule_hits FROM grc_ai_obs_sessions")).one()
        hits = c.execute(text("SELECT rule, superseded FROM grc_ai_obs_rule_hits ORDER BY id")).all()
    assert [tuple(t) for t in turns] == [(1, "ok", 0, 2, 1), (2, "error", 1, 0, 0)]     # failed tool steps are no errors
    assert tuple(sess) == (1, 2, 1)
    assert [(r, bool(s)) for r, s in hits] == [("data_leak", True), ("risky_tool", False)]   # kept, hidden, reversible


def test_insights_count_only_sources_that_sent_in_range_and_cache_tokens_apart_and_loops_truly(env):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from grc.modules.ai_observability import stats as ST
    now = datetime.utcnow().replace(microsecond=0)
    settings(env, capture_text=True)
    base = "C:/Users/u/.claude/projects/p/"
    old, new = "66666666-0000-0000-0000-000000000001", "66666666-0000-0000-0000-000000000002"
    _cc_push(env, SimpleNamespace(id=95, host_name="pc95", name="pc95", ip_address="10.0.0.95", tenant_id=1),
             [{"key": "claude-code", "user": "u", "path": base + f"{old}.jsonl", "lines": _cc_chat(old, now - timedelta(days=5), ["o1"])}])
    lines = []
    for i in range(ST.LOOP_TURNS_SHOWN + 2):           # every turn runs the same tool three times: a loop each
        pid, t = f"q{i}", now - timedelta(minutes=60 - i)
        lines += [{"sessionId": new, "type": "user", "uuid": f"u{i}", "promptId": pid, "timestamp": t.isoformat() + "Z",
                   "origin": {"kind": "human"}, "message": {"role": "user", "content": "go"}},
                  {"sessionId": new, "type": "assistant", "uuid": f"a{i}", "timestamp": (t + timedelta(seconds=5)).isoformat() + "Z",
                   "message": {"id": f"m{i}", "model": "claude-opus-4-8",
                               "usage": {"input_tokens": 1, "output_tokens": 1, "cache_read_input_tokens": 10,
                                         "cache_creation_input_tokens": 5},
                               "content": [{"type": "tool_use", "id": f"t{i}{k}", "name": "Bash", "input": {"command": "ls"}}
                                           for k in range(3)]}}]
    _cc_push(env, SimpleNamespace(id=96, host_name="pc96", name="pc96", ip_address="10.0.0.96", tenant_id=1),
             [{"key": "claude-code", "user": "u", "path": base + f"{new}.jsonl", "lines": lines}])
    c = env["client"]
    tot = c.get("/ai-observability/insights?range=24h").json()["totals"]
    assert tot["sources_active"] == 1                                   # the PC that sent nothing today is not counted
    n = ST.LOOP_TURNS_SHOWN + 2
    assert (tot["tokens_in"], tot["cache_read"], tot["cache_write"]) == (n, 10 * n, 5 * n)
    assert (tot["tool_steps"], tot["tool_step_errors"], tot["answer_errors"], tot["answer_error_rate"],
            tot["unpriced_calls"]) == (3 * n, 0, 0, 0.0, 0)
    by = {m["model"]: m for m in c.get("/ai-observability/insights?range=24h").json()["by_model"]}
    assert by["claude-opus-4-8"]["unpriced"] == 0 and by["claude-opus-4-8"]["cost_usd"] > 0
    agents = c.get("/ai-observability/behaviour?range=24h").json()["agents"]
    a = next(x for x in agents if x["loops"])
    assert (a["loops"], a["loop_turn_count"], len(a["loop_turns"])) == (n, n, ST.LOOP_TURNS_SHOWN)


def test_an_app_job_stored_before_whose_file_is_gone_is_hidden_at_start(env):
    from datetime import datetime
    from grc.modules.ai_observability import schema
    now = datetime.utcnow()
    db = env["dbs"]["acme"]()
    try:
        src = AiObsSource(tenant_id=1, fingerprint="f-job", service_name="claude-code", first_seen=now, last_seen=now)
        db.add(src)
        db.flush()
        ids = []
        for key, prompt, turns in (("job", "Below is a conversation log from a Claude Code coding session. Summarise", 0),
                                   # a job whose model call failed ("Not logged in") made a turn of its own
                                   ("failed-job", "Below is a conversation log from a Claude Code coding session.", 1),
                                   ("auto", "a scheduled check", 1)):
            s = AiObsSession(tenant_id=1, source_id=src.id, session_key=key, started_at=now, last_at=now, turns=turns)
            db.add(s)
            db.flush()
            t = AiObsTurn(tenant_id=1, session_id=s.id, source_id=src.id, trace_id=f"x:{key}", started_at=now,
                          ended_at=now, by_person=False)
            db.add(t)
            db.flush()
            db.add(AiObsPayload(tenant_id=1, turn_id=t.id, span_id="l1", role="prompt", text=prompt))
            ids.append(s.id)
        db.commit()
        schema.ensure(db.get_bind())
        db.expire_all()
        assert [db.get(AiObsSession, i).merged_into for i in ids] == [0, 0, None]     # only the app's jobs
    finally:
        db.close()


def test_a_background_sub_agent_runs_until_its_notice_not_its_launch(env):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    sk = "77777777-0000-0000-0000-000000000001"
    t0 = datetime.utcnow().replace(microsecond=0) - timedelta(minutes=5)
    at = lambda sec: (t0 + timedelta(seconds=sec)).isoformat() + "Z"          # noqa: E731
    settings(env, capture_text=True)
    host = SimpleNamespace(id=97, host_name="pc97", name="pc97", ip_address="10.0.0.97", tenant_id=1)
    path = f"C:/Users/u/.claude/projects/p/{sk}.jsonl"
    launch = [{"sessionId": sk, "type": "user", "uuid": "u1", "promptId": "p1", "timestamp": at(0), "origin": {"kind": "human"},
               "message": {"role": "user", "content": "research it"}},
              {"sessionId": sk, "type": "assistant", "uuid": "a1", "timestamp": at(2), "message": {
                  "id": "m1", "model": "claude-x", "content": [
                      {"type": "tool_use", "id": "toolu_S", "name": "Agent", "input": {"description": "dig", "prompt": "dig"}}]}},
              {"sessionId": sk, "type": "user", "uuid": "r1", "promptId": "p1", "timestamp": at(7),
               "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": "ag9"},
               "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_S",
                                                        "content": "Async agent launched successfully.\nagentId: ag9"}]}}]
    _cc_push(env, host, [{"key": "claude-code", "user": "u", "path": path, "lines": launch}])
    c = env["client"]
    sid = c.get("/ai-observability/sessions?range=24h&gateway=false").json()["rows"][0]["id"]
    task, = c.get(f"/ai-observability/sessions/{sid}/background").json()["tasks"]
    assert (task["status"], task["ended_at"]) == ("running", None)                 # not "done" 5 s after launch
    assert c.get(f"/ai-observability/sessions/{sid}/calls/toolu_S").json()["run"]["status"] == "running"
    notice = {"sessionId": sk, "type": "user", "uuid": "n1", "promptId": "p2", "timestamp": at(200),
              "origin": {"kind": "task-notification"}, "message": {"role": "user", "content":
              "<task-notification>\n<task-id>ag9</task-id>\n<tool-use-id>toolu_S</tool-use-id>\n<status>completed</status>\n"
              "<summary>done digging</summary>\n</task-notification>"}}
    _cc_push(env, host, [{"key": "claude-code", "user": "u", "path": path, "lines": [notice]}])
    task, = c.get(f"/ai-observability/sessions/{sid}/background").json()["tasks"]
    assert (task["status"], task["duration_ms"], task["summary"]) == ("done", 198000, "done digging")
    run = c.get(f"/ai-observability/sessions/{sid}/calls/toolu_S").json()["run"]
    assert (run["status"], run["duration_ms"]) == ("done", 198000)


def test_summary_counts_apps_people_pcs_hits_and_open_findings(env):
    from datetime import datetime, timedelta
    now = datetime.utcnow()

    def seed(db):
        a = AiObsSource(tenant_id=1, fingerprint="f-a", service_name="Claude Code", catalogue_key="claude-code",
                        host_asset_id=7, host_name="HP-PC")
        b = AiObsSource(tenant_id=1, fingerprint="f-b", service_name="ChatGPT", catalogue_key="chatgpt",
                        host_asset_id=8, host_name="ws02")
        db.add_all([a, b])
        db.flush()
        s1 = AiObsSession(tenant_id=1, source_id=a.id, session_key="k1", started_at=now, last_at=now, user_name="ali")
        s2 = AiObsSession(tenant_id=1, source_id=b.id, session_key="k2", started_at=now, last_at=now, user_name="ali")
        s3 = AiObsSession(tenant_id=1, source_id=b.id, session_key="k3", started_at=now, last_at=now)
        old = AiObsSession(tenant_id=1, source_id=a.id, session_key="k0", started_at=now - timedelta(days=10),
                           last_at=now - timedelta(days=10), user_name="sara")
        db.add_all([s1, s2, s3, old])
        db.flush()

        def turn(s, src, n, at, cost):
            db.add(AiObsTurn(tenant_id=1, session_id=s.id, source_id=src.id, trace_id=f"t{s.id}-{n}", started_at=at,
                             ended_at=at, tokens_in=10, tokens_out=90, cost_usd=cost, model="claude-opus-5-5"))
        turn(s1, a, 1, now - timedelta(hours=1), 1.5)
        turn(s1, a, 2, now - timedelta(hours=2), None)
        turn(s2, b, 1, now - timedelta(hours=1), 0.5)
        turn(s3, b, 1, now - timedelta(hours=1), 0.25)
        turn(old, a, 1, now - timedelta(days=10), 4.0)          # previous 7 days, not this range
        db.add_all([AiObsRuleHit(tenant_id=1, rule="data_leak", severity="high", source_id=a.id, session_id=s1.id,
                                 host_asset_id=7, vuln_id="AGENT-AI-7-x", created_at=now),
                    AiObsRuleHit(tenant_id=1, rule="data_leak", severity="high", source_id=a.id, session_id=s1.id,
                                 host_asset_id=7, vuln_id="AGENT-AI-7-x", created_at=now),
                    AiObsRuleHit(tenant_id=1, rule="risky_tool", severity="medium", source_id=b.id, session_id=s2.id,
                                 vuln_id="AGENT-AI-8-y", created_at=now)])
        db.add_all([Vulnerability(tenant_id=1, vuln_id="AGENT-AI-7-x", title="Personal data sent to AI", severity="high", status="open"),
                    Vulnerability(tenant_id=1, vuln_id="AGENT-AI-8-y", title="Risky tool", severity="medium", status="resolved")])
        db.commit()
    q(env, seed)

    r = env["client"].get("/ai-observability/summary?range=7d")
    assert r.status_code == 200, r.text
    d = r.json()
    t = d["totals"]
    assert (t["sessions"], t["people"], t["pcs"], t["apps"], t["turns"]) == (3, 1, 2, 2, 4)
    assert t["tokens"] == 400 and abs(t["cost_usd"] - 2.25) < 1e-9 and t["unpriced_turns"] == 1 and t["rule_hits"] == 3
    assert d["sessions_without_person"] == 1 and d["people_total"] == 1
    assert d["people"][0]["person"] == "ali" and d["people"][0]["apps"] == 2 and d["people"][0]["rule_hits"] == 3
    apps = {x["key"]: x for x in d["apps"]}
    assert apps["claude-code"]["name"] == "Claude Code" and apps["claude-code"]["rule_hits"] == 2
    assert apps["chatgpt"]["sessions"] == 2 and apps["chatgpt"]["people"] == 1
    assert {p["host_asset_id"]: p["host_name"] for p in d["pcs"]} == {7: "HP-PC", 8: "ws02"}
    assert {(x["rule"], x["count"]) for x in d["rules"]} == {("data_leak", 2), ("risky_tool", 1)}
    assert sum(x["turns"] for x in d["days"]) == 4 and sum(x["rule_hits"] for x in d["days"]) == 3
    assert d["previous"]["turns"] == 1 and d["previous"]["people"] == 1 and d["previous"]["cost_usd"] == 4.0
    assert d["open_findings"] == {"total": 1, "by_rule": {"data_leak": 1}}       # the resolved one is not open
    assert d["models"] == [{"model": "claude-opus-5-5", "turns": 4, "tokens": 400, "cost_usd": 2.25, "unpriced_turns": 1}]

    use(env, "beta", 1)                                                         # another tenant sees none of it
    e = env["client"].get("/ai-observability/summary?range=7d").json()
    assert e["totals"]["turns"] == 0 and e["open_findings"]["total"] == 0 and e["apps"] == []
