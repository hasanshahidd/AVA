"""AI catalogue (F1): coverage, matching, and the hooks into the normaliser / classifier."""
from grc.modules.ai_inventory import catalogue as cat
from grc.modules.compliance_plugins.services.security_classifier import classify
from grc.modules.compliance_plugins.services.software_normaliser import normalise_software, preserve_promotions
from grc.routers.software_agent_apps import APP_ENTRIES


def test_app_agent_keys_are_the_catalogue_keys():
    lib = {e["key"]: e for e in APP_ENTRIES}
    for k in ("claude", "chatgpt", "copilot"):
        assert lib[k]["category"] == "ai" and cat.entry(k) is not None


def test_covers_the_planned_products_and_categories():
    keys = {e["key"] for e in cat.ENTRIES}
    assert {"ollama", "lmstudio", "gpt4all", "jan", "anythingllm", "localai", "llama-cpp", "vllm",
            "text-generation-webui", "open-webui", "comfyui", "claude", "chatgpt", "copilot", "cursor", "windsurf",
            "github-copilot", "browser-ai-assistant", "py-openai", "py-torch", "model-files", "mcp-config", "gpu"} <= keys
    assert len(keys) == len(cat.ENTRIES)                                   # unique keys
    # model_api: AI gateway routes only (built at read time, plan §8.23), never a catalogue entry
    assert {e["category"] for e in cat.ENTRIES} == set(cat.CATEGORIES) - {"model_api"}   # every category used, none unknown
    assert any(e["ide_ext"] for e in cat.ENTRIES) and any(e["pip"] for e in cat.ENTRIES)
    c = cat.get_catalogue()
    assert c["version"] == cat.CATALOGUE_VERSION and len(c["entries"]) == len(cat.ENTRIES)


def test_match_software_names_and_publishers():
    assert cat.match_software("Ollama version 0.5.7") == "ollama"
    assert cat.match_software("LM Studio 0.3.5") == "lmstudio"
    assert cat.match_software("Cursor (User)") == "cursor"
    assert cat.match_software("Claude") == "claude"
    assert cat.match_software("Claude Code") == "claude-code"
    assert cat.match_software("Microsoft Copilot") == "copilot"
    assert cat.match_software("GitHub Copilot") == "github-copilot"
    assert cat.match_software("Some Tool", "Ollama") == "ollama"          # publisher fallback
    for miss in ("dmz-cursor-theme", "xcursor-themes", "Janitor", "Python 3.11", "Docker Desktop", "", None):
        assert cat.match_software(miss) is None, miss


def test_match_port():
    assert cat.match_port(11434) == ["ollama"]
    assert {"localai", "llama-cpp", "open-webui"} <= set(cat.match_port("8080"))
    assert cat.match_port("x") == [] and cat.match_port(22) == []


def test_match_domain_is_label_bounded():
    assert cat.match_domain("api.openai.com") == "chatgpt"
    assert cat.match_domain("OPENAI.COM.") == "chatgpt"
    assert cat.match_domain("claude.ai") == "claude"
    assert cat.match_domain("copilot.microsoft.com") == "copilot"
    assert cat.match_domain("hf.co") == "huggingface"
    assert cat.match_domain("chat.deepseek.com") == "deepseek"
    for bad in ("evilopenai.com", "openai.com.evil.net", "notclaude.ai", "microsoft.com", "", None, "openai.com/x"):
        assert cat.match_domain(bad) is None, bad
    cloud = [e for e in cat.ENTRIES if e["domains"]]
    assert all(e["data_note"] for e in cloud)


def test_exposure_and_mcp_shell_rules():
    listen = [{"port": 11434, "bind": "0.0.0.0"}, {"port": 11434, "bind": "127.0.0.1"}, {"port": 11434, "bind": None},
              {"port": 11434, "bind": "::1"}]
    assert cat.exposed_listens("ollama", listen) == [listen[0]]
    assert cat.exposed_listens("cursor", [{"port": 5555, "bind": "0.0.0.0"}]) == []   # not an AI API port
    assert cat.mcp_is_shell({"name": "fs", "command": "npx @modelcontextprotocol/server-filesystem"})
    assert cat.mcp_is_shell({"name": "x", "command": "powershell.exe"})
    assert not cat.mcp_is_shell({"name": "git", "command": "uvx mcp-server-git"})
    assert not cat.mcp_is_shell({"name": "weather", "command": "node"})


def test_needles_are_unambiguous_and_classify_as_ai():
    n = cat.needles()
    assert "cursor" not in n and "jan" not in n and all(len(x) >= 4 for x in n)
    assert classify({"name": "Ollama"}) == "ai"
    assert classify({"name": "GitHub Copilot"}) == "ai"
    assert classify({"name": "CrowdStrike Falcon Sensor"}) == "edr"
    assert classify({"name": "dmz-cursor-theme"}) is None


def test_normaliser_keys_ai_software_with_the_catalogue_key():
    assert normalise_software("Ollama version 0.5.7") == "ollama"
    assert normalise_software("LM Studio 0.3.5") == "lmstudio"
    assert normalise_software("PostgreSQL 16") == "postgresql-16"     # existing patterns still win
    assert normalise_software("nginx") == "nginx"
    assert normalise_software("Google Chrome") is None


def test_reinventory_keeps_the_ai_badge():
    prev = [{"name": "Ollama", "version": "0.5.7", "software_key": "ollama", "ai_key": "ollama",
             "ai_category": "local_model_server", "promoted_asset_id": 9}]
    out = preserve_promotions(prev, [{"name": "Ollama", "version": "0.5.7"}])
    assert out[0]["ai_key"] == "ollama" and out[0]["promoted_asset_id"] == 9
