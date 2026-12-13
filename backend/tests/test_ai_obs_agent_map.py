"""The agent graph's detail (agent_map.enrich on /graph): sessions per node, people, and rule hits on app and tool."""
from grc.models import ITAsset
from grc.modules.ai_observability.models import AiObsSession

from tests.test_ai_observability import MAIL, env, host, new_key, ok, post, q, set_attr, trace  # noqa: F401 (env: fixture)


def test_graph_nodes_carry_their_sessions_people_and_rule_hits(env):
    key = new_key(env, allowed_hosts=["ws01"])
    h = host(env)

    def prod(db):
        db.get(ITAsset, h.id).environment = "production"        # Bash on a production host is a risky-tool hit
        db.commit()
    q(env, prod)
    ok(post(env, "traces", trace(session="s-main"), key))
    ok(post(env, "traces", set_attr(trace(session="s-rev", tool="Read"), "a1", "gen_ai.agent.name", "reviewer"), key))

    def name_user(db):
        for s in db.query(AiObsSession).all():
            s.user_name = "jane"
            s.activity = {"web": {"example.com": 3}, "commands": {"git": 2}}
        db.commit()
    q(env, name_user)
    g = env["client"].get("/ai-observability/graph?range=24h").json()
    by = {n["id"]: n for n in g["nodes"]}
    root = next(n for i, n in by.items() if i.startswith("source:"))
    assert root["sessions"] == 2 and len(root["recent_sessions"]) == 2
    assert root["users"] == ["jane"] and root["web"] == [{"name": "example.com", "count": 6}]
    assert root["commands"] == [{"name": "git", "count": 4}]
    assert by["tool:Bash"]["sessions"] == 1 and by["tool:Read"]["sessions"] == 1 and by["agent:reviewer"]["sessions"] == 1
    assert by["tool:Bash"]["rule_hits"] >= 1 and root["hits_by_rule"].get("risky_tool", 0) >= 1
    assert by["tool:Read"]["rule_hits"] == 0
    assert set(g["sessions"]) == {str(s) for s in root["recent_sessions"]}
    assert all(s["user_name"] == "jane" for s in g["sessions"].values())


def test_an_empty_range_is_an_empty_graph(env):
    g = env["client"].get("/ai-observability/graph?range=15m").json()
    assert g["nodes"] == [] and g["edges"] == [] and g["sessions"] == {}


def test_steps_tagged_with_a_sub_agent_but_no_invoke_span_hang_off_that_sub_agent(env):
    key = new_key(env)
    ok(post(env, "traces", set_attr(trace(session="s-side", tool="Grep"), "c3", "gen_ai.agent.name", "helper"), key))
    g = env["client"].get("/ai-observability/graph?range=24h").json()
    root = next(n["id"] for n in g["nodes"] if n["id"].startswith("source:"))
    pairs = {(e["source"], e["target"]) for e in g["edges"]}
    assert (root, "agent:helper") in pairs and ("agent:helper", "tool:Grep") in pairs
    assert (root, "tool:Grep") not in pairs and any(s == root and t.startswith("model:") for s, t in pairs)
