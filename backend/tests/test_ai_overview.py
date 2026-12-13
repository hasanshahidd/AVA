"""AI & LLM Overview + an AI item's activity (plan §8.26): the counting rule (AI items only, never assets),
breakdowns, tenant isolation, the two roles (assets:asset_inventory:view sees the overview; the evaluation and
gateway parts need assets:ai_governance:view too), and no prompt / reply / experiment text."""
import json
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayPayload, AiGatewayRequest, AiGatewayRoute
from grc.models import ITAsset, get_db
from grc.modules.ai_evaluations.models import AiEvalExperiment
from grc.modules.ai_inventory import overview as ov
from grc.modules.ai_inventory import router as r
from grc.modules.ai_models.models import AiModelConnection
from grc.modules.workflows.models import WfEvent
from tests.ai_inventory_db import make_db

NOW = datetime.utcnow()
SEEN = {"first_seen": (NOW - timedelta(days=3)).isoformat(), "last_seen": NOW.isoformat()}
INVENTORY, GOVERNANCE = "assets:asset_inventory:view", "assets:ai_governance:view"
SECRETS = ("SYSTEM-PROMPT-TEXT", "EXPERIMENT-ERROR-TEXT", "PROMPT-BODY-TEXT", "REPLY-BODY-TEXT", "alice.user")


def item(key, name, category, sources=None, **kw):
    return {"key": key, "name": name, "category": category, "sources": sources or {"agent": SEEN}, "status": "present", **kw}


def asset(db, tenant, name, os_family=None, items=None, pp=None, **kw):
    a = ITAsset(tenant_id=tenant, name=name, host_name=name, asset_type="server", ip_address="10.0.0.9", os_family=os_family,
                platform_properties={"ai_items": items} if items else (pp or {}), **kw)
    db.add(a)
    db.commit()
    return a


@pytest.fixture()
def env(monkeypatch):
    db = make_db(threaded=True)
    ITAsset.__table__.metadata.create_all(db.get_bind(), tables=[
        AiModelConnection.__table__, AiEvalExperiment.__table__, AiGatewayKey.__table__, AiGatewayRoute.__table__,
        AiGatewayRequest.__table__, AiGatewayPayload.__table__])
    ws = asset(db, 1, "ws01", "windows", [
        item("ollama", "Ollama", "local_model_server", exposed=True, running=True, approval={"status": "rejected"},
             listen=[{"port": 11434, "bind": "0.0.0.0"}], models=[{"name": "llama3:8b"}, {"name": "nomic-embed-text"}],
             factor_scores={"exposure": 1.0, "approval": 1.0, "secrets_exposure": 1.0}),
        item("cursor", "Cursor", "coding_tool", approval={"status": "approved"}, users=["alice.user"])])
    asset(db, 1, "srv02", "linux", [
        item("transformers", "transformers", "python_library", models=[{"name": "mistral-7b.gguf"}]),
        item("lmstudio", "LM Studio", "local_model_server", status="removed", removed_at=NOW.isoformat())])
    asset(db, 1, "azure-sub", None, [item("azure_openai.deployment", "Azure OpenAI", "cloud_ai_service", sources={"cloud": SEEN})])
    asset(db, 1, "ollama-child", "windows", parent_asset_id=ws.id, pp={"ai": {"key": "ollama"}})   # tracked: not counted again
    asset(db, 1, "plain", "linux")                                                                   # no AI: never counted
    asset(db, 2, "other-tenant", "linux", [item("chatgpt", "ChatGPT", "desktop_app", exposed=True),
                                           item("ollama", "Ollama", "local_model_server", sources={"probe": {}})])  # no first seen
    ref = f"{ws.id}:ollama"
    conn = AiModelConnection(tenant_id=1, name="Ollama on ws01", provider="ollama", base_url="http://10.0.0.9:11434",
                             models=["llama3:8b"], source="ai_inventory", ai_item_ref=ref)
    other = AiModelConnection(tenant_id=2, name="Theirs", provider="ollama", base_url="http://10.9.9.9:11434", ai_item_ref=ref)
    db.add_all([conn, other])
    db.commit()
    route = AiGatewayRoute(tenant_id=1, name="chat-local", connection_id=conn.id, model="llama3:8b")
    db.add_all([route, AiGatewayRoute(tenant_id=2, name="chat-local", connection_id=other.id, model="x"),
                AiGatewayRoute(tenant_id=1, name="old-route", connection_id=conn.id, model="llama3:8b", enabled=False)])
    calls = [(1, "ok", None, "chat-local")] * 3 + [(1, "error", "upstream_500", "chat-local"), (2, "ok", None, "chat-local"),
                                                  (2, "ok", None, "chat-local"), (1, "ok", None, "old-route"), (1, "ok", None, None)]
    for tid, outcome, err, name in calls:     # old-route is disabled; None = a call that named no route
        db.add(AiGatewayRequest(tenant_id=tid, request_id="r", endpoint="chat", route_name=name, provider="ollama",
                                model="llama3:8b", status_code=200 if outcome == "ok" else 502, outcome=outcome,
                                error_class=err, tokens_in=10, tokens_out=5, cost_usd=0.01, latency_ms=200,
                                created_at=NOW - timedelta(minutes=5)))
    db.flush()
    db.add(AiGatewayPayload(tenant_id=1, request_pk=1, request_json='{"m": "PROMPT-BODY-TEXT"}', reply_json='"REPLY-BODY-TEXT"'))
    summary = {"bias": {"name": "Bias", "mean": 0.7, "threshold": 0.5, "direction": "lower", "pass": False}}
    for tid, gate, age in ((1, "pass", 5), (1, "fail", 1), (2, "pass", 0)):
        db.add(AiEvalExperiment(tenant_id=tid, name=f"run {gate}", status="completed", target_connection_id=conn.id,
                                target_connection_name=conn.name, target_provider="ollama", target_model="llama3:8b",
                                ai_item_ref=ref, judge_model="j", gate=gate, summary=summary if gate == "fail" else {},
                                system_prompt="SYSTEM-PROMPT-TEXT", error="EXPERIMENT-ERROR-TEXT", description="d",
                                completed_at=NOW - timedelta(days=age), created_at=NOW - timedelta(days=age)))
    db.add_all([WfEvent(tenant_id=1, name="ai.evaluation_failed", payload={"experiment_id": 1, "experiment_name": "run fail"},
                        created_at=NOW - timedelta(days=1)),
                WfEvent(tenant_id=1, name="ai.tool_detected", payload={"host_asset_id": ws.id, "host_name": "ws01",
                                                                       "key": "ollama", "name": "Ollama", "users": ["alice.user"]}),
                WfEvent(tenant_id=2, name="ai.tool_detected", payload={"name": "ChatGPT"}),
                WfEvent(tenant_id=1, name="helpdesk.ticket_created", payload={"name": "not AI"})])
    db.commit()

    app = FastAPI()
    app.include_router(r.router)
    state = {"tenant": 1, "granted": {INVENTORY, GOVERNANCE}, "db": db, "ws": ws, "conn": conn, "route": route}

    def check():
        if INVENTORY not in state["granted"]:
            raise HTTPException(403, "Permission denied")
        return True
    app.dependency_overrides[r._view] = check
    monkeypatch.setattr(r, "check_permission", lambda user, d, perm: perm in state["granted"])
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[r.require_auth] = lambda: type("U", (), {"id": 1})()
    monkeypatch.setattr(r, "get_user_primary_tenant", lambda u, d: state["tenant"])
    state["api"] = TestClient(app)
    yield state
    db.close()


def test_overview_counts_ai_items_only_and_breaks_them_down(env):
    d = env["api"].get("/ai-inventory/overview").json()
    k = d["kpis"]
    # 4 items on hosts + 1 gateway route; the removed one, the tracked child, the plain host and tenant 2 never count
    assert (k["items"], k["hosts"], k["removed"], k["gateway_routes"]) == (5, 3, 1, 1)
    assert (k["exposed"], k["unapproved"], k["high_risk"], k["cloud"]) == (1, 2, 1, 1)   # Ollama rejected + Azure unreviewed
    assert k["models"] == 3 and k["tools"] == 3                                           # llama3:8b counted once
    assert k["with_models"] == 3                       # Ollama, transformers, the route: what has_models=1 lists
    assert not [x for x in k if "asset" in x]                                             # never an asset total
    assert {h["host_name"] for h in d["hosts"]} == {"ws01", "srv02", "azure-sub"} and d["hosts"][0]["host_name"] == "ws01"
    assert {(x["key"], x["count"]) for x in d["by_platform"]} == {("Windows", 2), ("Linux", 1), ("Cloud account", 1), ("AI gateway", 1)}
    assert {x["key"]: x["count"] for x in d["by_family"]} == {"Llama": 1, "Embedding": 1, "Mistral": 1}
    assert {x["key"]: x["count"] for x in d["by_source"]} == {"agent": 3, "cloud": 1, "gateway": 1}
    assert next(x for x in d["by_category"] if x["key"] == "local_model_server")["label"] == "Local model server"
    assert d["trend"][-1]["present"] == k["items"] and sum(w["found"] for w in d["trend"]) == 6   # + LM Studio
    assert d["tool_categories"] == [{"key": "cloud_ai_service", "label": "Cloud AI service"},
                                    {"key": "coding_tool", "label": "AI coding tool"},
                                    {"key": "local_model_server", "label": "Local model server"}]
    assert sum(w["removed"] for w in d["trend"]) == 1
    assert [e["event"] for e in d["events"]] == ["ai.tool_detected", "ai.evaluation_failed"]
    assert d["events"][0]["item_id"].endswith(":ollama") and d["governance"] is True
    assert (d["evaluations"]["models"], d["evaluations"]["fail"], d["evaluations"]["pass"]) == (1, 1, 0)
    assert d["gateway"]["totals"]["requests"] == 6 and d["gateway"]["totals"]["errors"] == 1   # every call of the tenant
    assert sum(p["requests"] for p in d["gateway"]["timeline"]) == 6 and d["gateway"]["previous"]["requests"] == 0
    # only enabled routes: no disabled "old-route", no "(none)" group for calls that named no route
    assert [x["label"] for x in d["gateway"]["routes"]] == ["chat-local"] and d["gateway"]["health"] == {"low_traffic": 1}
    text = json.dumps(d)
    assert not [s for s in SECRETS if s in text]


def test_item_activity_joins_connection_evaluations_and_gateway(env):
    ref = f"{env['ws'].id}:ollama"
    a = env["api"].get(f"/ai-inventory/items/{ref}/activity").json()
    assert [c["name"] for c in a["connections"]] == ["Ollama on ws01"]
    assert not {"api_key_enc", "api_key_hint", "base_url"} & set(a["connections"][0])
    (e,) = a["evaluations"]
    assert (e["gate"], e["failed"], e["model"]) == ("fail", ["Bias"], "llama3:8b")   # the latest, not the older pass
    routes = {x["name"]: x for x in a["routes"]}           # a disabled route on its connection is still its history
    assert set(routes) == {"chat-local", "old-route"} and routes["old-route"]["enabled"] is False
    rt = routes["chat-local"]
    assert (rt["last_24h"]["requests"], rt["last_24h"]["errors"]) == (4, 1)
    assert rt["health"]["status"] == "low_traffic" and a["traffic"]["7d"]["tokens_in"] == 50    # 4 calls: below the 20-call minimum
    assert not [s for s in SECRETS if s in json.dumps(a)]
    gw = env["api"].get(f"/ai-inventory/items/gateway:{env['route'].id}/activity").json()
    assert [c["id"] for c in gw["connections"]] == [env["conn"].id] and "chat-local" in {x["name"] for x in gw["routes"]}
    bare = env["api"].get(f"/ai-inventory/items/{env['ws'].id}:cursor/activity").json()
    assert (bare["connections"], bare["evaluations"], bare["routes"], bare["traffic"]) == ([], [], [], None)


def test_tenant_isolation_and_permission(env):
    ref = f"{env['ws'].id}:ollama"
    assert env["api"].get(f"/ai-inventory/items/{ref}/activity").status_code == 200
    assert env["api"].get("/ai-inventory/items/nonsense/activity").status_code == 400
    env["tenant"] = 2
    assert env["api"].get(f"/ai-inventory/items/{ref}/activity").status_code == 404      # tenant 1's host
    d = env["api"].get("/ai-inventory/overview").json()
    assert d["kpis"]["items"] == 3 and [h["host_name"] for h in d["hosts"]] == ["other-tenant"]   # + its own route
    assert d["trend"][-1]["present"] == 3                 # the item with no first-seen date counts as present
    assert d["gateway"]["totals"]["requests"] == 2 and d["evaluations"]["pass"] == 1
    env["granted"] = set()
    assert env["api"].get("/ai-inventory/overview").status_code == 403
    assert env["api"].get(f"/ai-inventory/items/{ref}/activity").status_code == 403


def test_inventory_viewer_sees_the_overview_without_governance_parts(env):
    """Whoever can see the AI register sees the overview; evaluations and gateway need AI governance too."""
    env["granted"] = {INVENTORY}
    d = env["api"].get("/ai-inventory/overview").json()
    assert d["kpis"]["items"] == 5 and d["governance"] is False
    assert "evaluations" not in d and "gateway" not in d
    assert [e["event"] for e in d["events"]] == ["ai.tool_detected"]          # no evaluation events either
    a = env["api"].get(f"/ai-inventory/items/{env['ws'].id}:ollama/activity").json()
    assert a == {"item_id": f"{env['ws'].id}:ollama", "governance": False}
    env["granted"] = {GOVERNANCE}                                               # governance alone is not the register
    assert env["api"].get("/ai-inventory/overview").status_code == 403


def test_overview_returns_items_only_for_the_hosts_it_returns(env, monkeypatch):
    monkeypatch.setattr(ov, "MAX_HOSTS", 1)
    d = env["api"].get("/ai-inventory/overview").json()
    assert ([h["host_name"] for h in d["hosts"]], d["hosts_total"]) == (["ws01"], 3)
    assert {i["name"] for i in d["items"]} == {"Ollama", "Cursor", "chat-local"}   # ws01's tools + the gateway route
    assert d["kpis"]["items"] == 5                                                 # the KPIs still count everything


def test_model_family_and_unapproved_rules():
    assert [ov.family(m) for m in ("llama3:8b", "text-embedding-3-small", "gpt-4o-mini", "claude-3-5-sonnet", "phi3:mini",
                                   "qwen2.5-coder", "something-new")] == \
        ["Llama", "Embedding", "GPT (OpenAI)", "Claude", "Phi", "Qwen", "Other"]
    row = {"needs_approval": False, "sources": ["repo"], "category": "python_library", "approval": {"status": "unreviewed"}}
    assert ov.unapproved(row) and not ov.unapproved({**row, "category": "model_file"})       # as aiApi.ts isUnapproved


def test_overview_counts_models_seen_in_ai_usage_and_telemetry_items(env):
    """Models used by an AI item (AI usage read on its host) count as models; an unregistered telemetry source is an
    AI item, as in the register, so the KPIs equal the lists they open."""
    from grc.modules.ai_observability.models import AiObsSource
    db, ws = env["db"], env["ws"]
    AiObsSource.__table__.create(db.get_bind())
    db.add_all([AiObsSource(tenant_id=1, fingerprint="a", service_name="Cursor", ai_item_ref=f"{ws.id}:cursor",
                            host_asset_id=ws.id, models_seen=["gpt-4o", "llama3:8b"]),
                AiObsSource(tenant_id=1, fingerprint="b", service_name="my-bot", models_seen=["claude-3-5-sonnet"]),
                AiObsSource(tenant_id=2, fingerprint="c", service_name="x", ai_item_ref=f"{ws.id}:cursor", models_seen=["grok-2"])])
    db.flush()
    other = db.query(AiObsSource).filter_by(fingerprint="b").one()
    other.ai_item_ref = f"otel:{other.id}"
    db.commit()
    d = env["api"].get("/ai-inventory/overview").json()
    k = d["kpis"]
    assert k["items"] == 6 and k["unapproved"] == 3                     # + the unregistered telemetry app (unreviewed)
    # own: llama3:8b, nomic-embed-text, mistral-7b.gguf, claude-3-5-sonnet; used: gpt-4o, llama3:8b (no tenant 2 grok)
    assert (k["models_on_items"], k["models_in_use"], k["models"]) == (4, 2, 5)
    assert k["with_models"] == 4                                        # has_models=1 in the register: own models only
    fam = {x["key"]: x for x in d["by_family"]}
    assert fam["GPT (OpenAI)"]["count"] == 1 and fam["Claude"]["count"] == 1 and "Grok" not in fam
    cursor = next(i for i in d["items"] if i["name"] == "Cursor")
    assert set(cursor["families"]) == {"GPT (OpenAI)", "Llama"}         # the hosts list filters by them
    assert ("Telemetry (host not linked)", 1) in {(x["key"], x["count"]) for x in d["by_platform"]}
