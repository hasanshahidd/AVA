"""AI risk (F9): factor scores, the host roll-up, and the telemetry "ai" category on child and host."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from grc.modules.ai_inventory.service import factor_scores, ingest_ai_items
from grc.modules.ai_inventory.approval import set_approval
from grc.modules.risk_posture import telemetry as tel
from tests.ai_inventory_db import host, make_db, stub_pentest


def _fs(**kw):
    return factor_scores({"key": "ollama", "category": "local_model_server", "listen": [], "models": [],
                          "mcp_servers": [], "approval": {"status": "unreviewed"}, **kw})


def test_factor_scores():
    assert _fs() == {"approval": 0.6}                                   # nothing else measured
    assert _fs(listen=[{"port": 11434, "bind": "127.0.0.1"}]) == {"approval": 0.6, "exposure": 0.0}
    exp = _fs(listen=[{"port": 11434, "bind": "0.0.0.0"}])
    assert exp["exposure"] == 1.0 and exp["secrets_exposure"] == 1.0    # unauthenticated API on the network
    assert _fs(models=[{"name": "llama3:8b"}])["model_source"] == 0.5
    assert _fs(models=[{"name": "hf.co/someone/model:Q4"}])["model_source"] == 1.0
    assert _fs(mcp_servers=[{"name": "fs", "command": "npx @modelcontextprotocol/server-filesystem"}])["mcp_capability"] == 1.0
    assert _fs(mcp_servers=[{"name": "git", "command": "uvx mcp-server-git"}])["mcp_capability"] == 0.5
    cloud = factor_scores({"key": "chatgpt", "category": "desktop_app", "approval": {"status": "approved"}})
    assert cloud == {"approval": 0.0, "secrets_exposure": 0.5}
    assert "approval" not in factor_scores({"key": "py-torch", "category": "python_library"})


def test_catalog_entry_matches_the_approved_weights():
    c = tel.CATALOG["ai"]
    assert (c["weight"], c["fresh_days"]) == (20, 7)
    assert {k: f["weight"] for k, f in c["factors"].items()} == {
        "exposure": 23, "approval": 18, "mcp_capability": 13, "model_source": 9, "secrets_exposure": 13,
        "assessment": 14, "evaluation": 10}   # §8.14 and §8.22 amend the §8.5 list
    assert sum(f["weight"] for f in c["factors"].values()) == 100
    assert all(f["kind"] == "attr" for f in c["factors"].values())
    from grc.modules.ai_inventory.service import FACTOR_WEIGHTS
    assert FACTOR_WEIGHTS == {k: f["weight"] for k, f in c["factors"].items()}


def test_assessment_factor_follows_the_approved_band():
    base = {"key": "ollama", "category": "local_model_server"}
    assert "assessment" not in factor_scores(base)       # not assessed = not measured
    for level, s in (("mission_critical", 1.0), ("high", 0.75), ("moderate", 0.5), ("low", 0.25)):
        assert factor_scores({**base, "assessment": {"level": level, "total": 10}})["assessment"] == s
    assert "assessment" not in factor_scores({**base, "assessment": {"level": None}})


def _asset(pp):
    return SimpleNamespace(id=1, platform_properties=pp)


def test_attr_factor_reads_child_block_and_host_rollup():
    now = datetime.utcnow().isoformat()
    child = _asset({"ai": {"key": "ollama", "status": "present", "factor_scores": {"exposure": 1.0}, "scored_at": now}})
    s, value, at, provs = tel._attr_factor("ai", "exposure", child, {}, False)
    assert (s, provs, value) == (1.0, ["AI discovery"], "ollama: full") and at is not None
    assert tel._attr_factor("ai", "approval", child, {}, False) is None          # not measured
    gone = _asset({"ai": {"key": "ollama", "status": "removed", "factor_scores": {"exposure": 1.0}}})
    assert tel._attr_factor("ai", "exposure", gone, {}, False) is None
    hostp = _asset({"ai_rollup": {"riskiest_key": "cursor", "factor_scores": {"approval": 0.6}, "scored_at": now}})
    assert tel._attr_factor("ai", "approval", hostp, {}, False)[:2] == (0.6, "cursor: 60%")
    assert all(tel._attr_factor("ai", f, _asset({}), {}, False) is None for f in tel.CATALOG["ai"]["factors"])


def _ai_score(a):
    cfg = tel.default_config(tel.CATALOG)
    t = tel.asset_telemetry(a, {"now": datetime.utcnow(), "by_asset": {}}, cfg, cat=tel.CATALOG)
    return t["by_category"]["ai"], t["score"]


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    yield s
    s.close()


def test_exposing_raises_and_approving_plus_rebinding_lowers_the_host(db):
    a = host(db)
    assert _ai_score(a) == ("not_measured", 0.0)                   # no AI: unchanged
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agent")
    state, exposed = _ai_score(a)
    assert state == "measured" and exposed > 0
    set_approval(db, 1, 1, "ollama", "approved")
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "127.0.0.1"}]}], "agent")
    db.refresh(a)
    state, safe = _ai_score(a)
    assert state == "measured" and safe < exposed
    assert a.platform_properties["ai_rollup"]["factor_scores"] == {"approval": 0.0, "exposure": 0.0}
