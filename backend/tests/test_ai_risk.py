"""AI risk (F9): factor scores and the host roll-up. (Not connector data: AI discovery is not scored in the connector uplift.)"""
import pytest

from grc.modules.ai_inventory.service import factor_scores, ingest_ai_items
from grc.modules.ai_inventory.approval import set_approval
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


def test_assessment_factor_follows_the_approved_band():
    base = {"key": "ollama", "category": "local_model_server"}
    assert "assessment" not in factor_scores(base)       # not assessed = not measured
    for level, s in (("mission_critical", 1.0), ("high", 0.75), ("moderate", 0.5), ("low", 0.25)):
        assert factor_scores({**base, "assessment": {"level": level, "total": 10}})["assessment"] == s
    assert "assessment" not in factor_scores({**base, "assessment": {"level": None}})


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    yield s
    s.close()


def test_exposing_raises_and_approving_plus_rebinding_lowers_the_host(db):
    a = host(db)
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agent")
    db.refresh(a)
    assert a.platform_properties["ai_rollup"]["factor_scores"]["exposure"] == 1.0
    set_approval(db, 1, 1, "ollama", "approved")
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "127.0.0.1"}]}], "agent")
    db.refresh(a)
    assert a.platform_properties["ai_rollup"]["factor_scores"] == {"approval": 0.0, "exposure": 0.0}
