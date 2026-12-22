"""AI catalogue (F1): our own list of AI products and how to recognise them on a host.

Plain Python data, versioned with the release (bump CATALOGUE_VERSION when an entry
changes). Read by the OS agent (GET /api/agents/ai-catalogue), the agentless collector,
the network probe and the ingest (derived items from installed software). Also feeds
software_normaliser (software_key = catalogue key) and security_classifier (class "ai").

Signatures are names, process names, install paths, packages, ports, read-only API
fingerprint paths, IDE / browser extension ids, pip names, model-file extensions and
MCP config paths. Never anything that needs file contents, prompts or secrets.

Keys "claude", "chatgpt" and "copilot" equal the LIB keys in routers/software_agent_apps.py
(test_ai_catalogue checks it), so an app-agent child and an AI item are the same product.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Dict, List, Optional

from . import websites as _web

CATALOGUE_VERSION = "2026.12.6"

CATEGORIES: Dict[str, str] = {
    "local_model_server": "Local model server",
    "ai_web_ui": "AI web interface",
    "desktop_app": "AI desktop app",
    "coding_tool": "AI coding tool",
    "ide_extension": "AI IDE extension",
    "browser_extension": "AI browser extension",
    "python_library": "AI Python library",
    "js_library": "AI JavaScript library",
    "go_library": "AI Go library",
    "model_file": "Model files",
    "mcp_config": "MCP agent tools",
    "gpu": "GPU",
    "cloud_ai_service": "Cloud AI service",
    "cloud_ai_platform": "Cloud AI platform",
    "model_api": "Model API (gateway)",       # a customer AI gateway route (ai_gateway/customer, read time only)
}

# Ports where an LLM / AI API listens by default. A non-loopback bind on one of these = exposed.
LLM_API_PORTS = (11434, 1234, 4891, 1337, 8000, 8080, 7860, 5000, 8188, 3000, 3001)

_HOME_MCP = {
    "claude": {"win": ["%APPDATA%\\Claude\\claude_desktop_config.json"],
               "mac": ["~/Library/Application Support/Claude/claude_desktop_config.json"],
               "linux": ["~/.config/Claude/claude_desktop_config.json"]},
    "cursor": {"win": ["%USERPROFILE%\\.cursor\\mcp.json"], "mac": ["~/.cursor/mcp.json"], "linux": ["~/.cursor/mcp.json"]},
    "vscode": {"win": ["%APPDATA%\\Code\\User\\mcp.json", "%APPDATA%\\Code\\User\\settings.json"],
               "mac": ["~/Library/Application Support/Code/User/mcp.json"],
               "linux": ["~/.config/Code/User/mcp.json"]},
    "windsurf": {"win": ["%USERPROFILE%\\.codeium\\windsurf\\mcp_config.json"],
                 "mac": ["~/.codeium/windsurf/mcp_config.json"], "linux": ["~/.codeium/windsurf/mcp_config.json"]},
    "claude-code": {"win": ["%USERPROFILE%\\.claude.json"], "mac": ["~/.claude.json"], "linux": ["~/.claude.json"]},
}


def _e(key: str, name: str, category: str, provider: str, deployment: str, data_flow: str, *,
       match: Optional[str] = None, publisher: Optional[str] = None, needles=(), procs=(),
       paths: Optional[Dict[str, List[str]]] = None, packages=(), ports=(), fingerprints=(),
       ide_ext=(), browser_ext=(), pip=(), model_ext=(), model_dirs: Optional[Dict[str, List[str]]] = None,
       mcp_paths: Optional[Dict[str, List[str]]] = None, domains=(), data_note: str = "",
       npm=(), gomod=(), data_handling: str = "") -> Dict[str, Any]:
    return {"key": key, "name": name, "category": category, "provider": provider, "deployment": deployment,
            "data_flow": data_flow, "match": match, "publisher": publisher, "needles": list(needles),
            "procs": list(procs), "paths": paths or {}, "packages": list(packages), "ports": list(ports),
            "fingerprints": list(fingerprints), "ide_ext": list(ide_ext), "browser_ext": list(browser_ext),
            "pip": list(pip), "model_ext": list(model_ext), "model_dirs": model_dirs or {},
            "mcp_paths": mcp_paths or {}, "domains": tuple(d.lower() for d in domains), "data_note": data_note,
            "npm": list(npm), "gomod": list(gomod),
            "data_handling": data_handling or data_note or data_flow or _handling(deployment, provider),
            "supplier_aliases": list(SUPPLIER_ALIASES.get(provider, ()))}


def _handling(deployment: str, provider: str) -> str:
    """Where an entry's data goes, from how it is deployed (the default when the entry names nothing more exact)."""
    if deployment == "local":
        return "Stays on the host: prompts, files and models are processed locally."
    if deployment == "cloud":
        who = "the extension's vendor" if provider == "various" else provider
        return f"Sent to the vendor: prompts and the data given to it are processed by {who}."
    return "Depends on its set-up: a local model keeps data on the host, a cloud model sends it to that provider."


# Other names a provider signs contracts under (Help Desk > Contracts supplier_name). Legal-form suffixes
# (Inc, LLC, Ltd, PBC...) are ignored by service.contracts_for_provider, so they need no alias here.
SUPPLIER_ALIASES: Dict[str, tuple] = {
    "OpenAI": ("OpenAI OpCo", "OpenAI Ireland"), "Anthropic": (), "Microsoft": ("Microsoft Ireland Operations",),
    "GitHub": (), "Google": ("Google Cloud", "Google Ireland", "Alphabet"), "Amazon": ("Amazon Web Services", "AWS"),
    "Anysphere": ("Cursor",), "Codeium": ("Exafunction", "Windsurf"), "Tabnine": (), "Sourcegraph": (),
    "Perplexity AI": ("Perplexity",), "Mistral AI": ("Mistral",), "DeepSeek": ("Hangzhou DeepSeek Artificial Intelligence",),
    "Hugging Face": ("HuggingFace",), "Element Labs": ("LM Studio",), "Nomic AI": ("Nomic",),
    "Mintplex Labs": ("AnythingLLM",), "Jan (Menlo Research)": ("Menlo Research", "Jan"), "Comfy Org": ("ComfyUI",),
}


_LOCAL = "Prompts and models stay on the host unless the API is exposed."
_CLOUD = "Prompts and pasted data are sent to the vendor's cloud."
_TENANT = "Prompts and data are processed in the organisation's own cloud account, in the resource's region."


def _fp(port: int, *paths: str) -> List[Dict[str, Any]]:
    return [{"port": port, "path": p} for p in paths]


ENTRIES: List[Dict[str, Any]] = [
    # ── Local model servers ──
    _e("ollama", "Ollama", "local_model_server", "Ollama", "local", _LOCAL,
       match=r"^ollama\b", publisher=r"^ollama\b", needles=["ollama"], procs=["ollama", "ollama app", "ollama_llama_server"],
       paths={"win": ["%LOCALAPPDATA%\\Programs\\Ollama\\ollama.exe"], "linux": ["/usr/local/bin/ollama", "/usr/bin/ollama"],
              "mac": ["/Applications/Ollama.app"]},
       packages=["ollama"], ports=[11434], fingerprints=_fp(11434, "/api/version", "/api/tags"),
       model_ext=[".gguf"], model_dirs={"win": ["%USERPROFILE%\\.ollama\\models"], "linux": ["~/.ollama/models", "/usr/share/ollama/.ollama/models"],
                                        "mac": ["~/.ollama/models"]}),
    _e("lmstudio", "LM Studio", "local_model_server", "Element Labs", "local", _LOCAL,
       match=r"^lm[ -]?studio\b", publisher=r"element labs", needles=["lm studio", "lm-studio", "lmstudio"],
       procs=["lm studio", "lms"], paths={"win": ["%LOCALAPPDATA%\\Programs\\LM Studio\\LM Studio.exe"],
                                          "mac": ["/Applications/LM Studio.app"], "linux": ["~/.lmstudio/bin/lms"]},
       ports=[1234], fingerprints=_fp(1234, "/v1/models"),
       model_ext=[".gguf", ".safetensors"], model_dirs={"win": ["%USERPROFILE%\\.lmstudio\\models", "%USERPROFILE%\\.cache\\lm-studio\\models"],
                                                       "mac": ["~/.lmstudio/models", "~/.cache/lm-studio/models"],
                                                       "linux": ["~/.lmstudio/models", "~/.cache/lm-studio/models"]}),
    _e("localai", "LocalAI", "local_model_server", "LocalAI", "local", _LOCAL,
       match=r"^local[- ]?ai\b", needles=["localai"], procs=["local-ai", "localai"], packages=["local-ai"],
       ports=[8080], fingerprints=_fp(8080, "/readyz", "/v1/models")),
    _e("llama-cpp", "llama.cpp / llamafile", "local_model_server", "ggml.ai", "local", _LOCAL,
       match=r"llama\.?cpp|^llamafile\b|^llama-server\b", needles=["llama.cpp", "llamafile"],
       procs=["llama-server", "llama-cli", "llamafile", "server"], packages=["llama.cpp", "llama-cpp"],
       ports=[8080], fingerprints=_fp(8080, "/health", "/v1/models"), model_ext=[".gguf"]),
    _e("vllm", "vLLM", "local_model_server", "vLLM project", "local", _LOCAL,
       match=r"^vllm\b", needles=["vllm"], procs=["vllm"], pip=["vllm"],
       ports=[8000], fingerprints=_fp(8000, "/version", "/v1/models"), model_ext=[".safetensors"],
       model_dirs={"linux": ["~/.cache/huggingface/hub"]}),
    # ── AI web interfaces ──
    _e("text-generation-webui", "text-generation-webui", "ai_web_ui", "oobabooga", "local", _LOCAL,
       match=r"text[- ]generation[- ]webui|oobabooga", needles=["text-generation-webui", "oobabooga"],
       procs=["text-generation-webui"], ports=[7860, 5000], fingerprints=_fp(7860, "/") + _fp(5000, "/v1/models"),
       model_ext=[".gguf", ".safetensors"]),
    _e("open-webui", "Open WebUI", "ai_web_ui", "Open WebUI", "local", _LOCAL,
       match=r"^open[- ]?webui\b", needles=["open-webui", "open webui"], procs=["open-webui"], pip=["open-webui"],
       ports=[3000, 8080], fingerprints=_fp(3000, "/health", "/") + _fp(8080, "/health")),
    _e("comfyui", "ComfyUI", "ai_web_ui", "Comfy Org", "local", _LOCAL,
       match=r"^comfy ?ui\b", needles=["comfyui"], procs=["comfyui"], ports=[8188], fingerprints=_fp(8188, "/system_stats"),
       model_ext=[".safetensors", ".ckpt"]),
    _e("anythingllm", "AnythingLLM", "ai_web_ui", "Mintplex Labs", "local", _LOCAL,
       match=r"anything ?llm", publisher=r"mintplex", needles=["anythingllm", "anything llm"], procs=["anythingllm"],
       ports=[3001], fingerprints=_fp(3001, "/api/ping")),
    # ── AI desktop apps ──
    _e("claude", "Claude", "desktop_app", "Anthropic", "cloud", _CLOUD,
       match=r"^claude$|^claude \d|^claude desktop|^claude cowork", publisher=r"^anthropic", needles=["claude desktop"],
       procs=["claude"], paths={"win": ["%LOCALAPPDATA%\\AnthropicClaude\\claude.exe"], "mac": ["/Applications/Claude.app"]},
       mcp_paths=_HOME_MCP["claude"], domains=_web.domains("claude"),
       data_note="Chats, files and connected data are processed by Anthropic."),
    _e("chatgpt", "ChatGPT desktop", "desktop_app", "OpenAI", "cloud", _CLOUD,
       match=r"^chatgpt\b", publisher=r"^openai", needles=["chatgpt"], procs=["chatgpt"],
       paths={"mac": ["/Applications/ChatGPT.app"]}, domains=_web.domains("chatgpt"),
       data_note="Chats, files and API calls are processed by OpenAI."),
    _e("copilot", "Microsoft Copilot", "desktop_app", "Microsoft", "cloud", _CLOUD,
       match=r"^(microsoft )?copilot$|^microsoft 365 copilot", needles=["microsoft copilot", "microsoft 365 copilot"],
       procs=["copilot", "m365copilot"], domains=_web.domains("copilot"),
       data_note="Prompts and Microsoft 365 data in scope are processed by Microsoft."),
    _e("gpt4all", "GPT4All", "desktop_app", "Nomic AI", "local", _LOCAL,
       match=r"^gpt4all\b", publisher=r"^nomic", needles=["gpt4all"], procs=["gpt4all", "chat"],
       ports=[4891], fingerprints=_fp(4891, "/v1/models"), model_ext=[".gguf"],
       model_dirs={"win": ["%LOCALAPPDATA%\\nomic.ai\\GPT4All"], "mac": ["~/Library/Application Support/nomic.ai/GPT4All"],
                   "linux": ["~/.local/share/nomic.ai/GPT4All"]}),
    _e("jan", "Jan", "desktop_app", "Jan (Menlo Research)", "local", _LOCAL,
       match=r"^jan$|^jan \d|^jan\.ai\b", needles=["jan.ai"], procs=["jan"], ports=[1337],
       fingerprints=_fp(1337, "/v1/models"), model_ext=[".gguf"],
       model_dirs={"win": ["%APPDATA%\\Jan\\data\\models"], "mac": ["~/Library/Application Support/Jan/data/models"],
                   "linux": ["~/.config/Jan/data/models"]}),
    # ── AI coding tools ──
    _e("cursor", "Cursor", "coding_tool", "Anysphere", "cloud", _CLOUD,
       match=r"^cursor$|^cursor \(user\)|^cursor \d|^cursor agent", publisher=r"^anysphere", procs=["cursor"],
       paths={"win": ["%LOCALAPPDATA%\\Programs\\cursor\\Cursor.exe"], "mac": ["/Applications/Cursor.app"]},
       mcp_paths=_HOME_MCP["cursor"], domains=_web.domains("cursor"),
       data_note="Code context and prompts are processed by Cursor (Anysphere) and its model providers."),
    _e("windsurf", "Windsurf", "coding_tool", "Codeium", "cloud", _CLOUD,
       match=r"^windsurf\b", publisher=r"^codeium", needles=["windsurf"], procs=["windsurf"],
       mcp_paths=_HOME_MCP["windsurf"], domains=_web.domains("windsurf"),
       data_note="Code context and prompts are processed by Windsurf (Codeium)."),
    _e("claude-code", "Claude Code", "coding_tool", "Anthropic", "cloud", _CLOUD,
       match=r"^claude[- ]code\b|^@anthropic-ai/claude-code", needles=["claude code", "claude-code"], procs=["claude"],
       ide_ext=["anthropic.claude-code"], mcp_paths=_HOME_MCP["claude-code"]),
    # ── AI coding agents and chat apps whose own session files AI usage reads (keys = the usage source keys) ──
    _e("codex", "Codex", "coding_tool", "OpenAI", "cloud", _CLOUD,
       match=r"^codex$|^codex (cli|\d)|^openai codex|^@openai/codex", needles=["openai codex", "@openai/codex"], procs=["codex"],
       paths={'win': ['%USERPROFILE%\\.codex'], 'mac': ['~/.codex'], 'linux': ['~/.codex']},  # no domains: ChatGPT's own (an address two items claim is dropped)
       data_note="Code context and prompts are processed by OpenAI."),
    _e("gemini-cli", "Gemini CLI", "coding_tool", "Google", "cloud", _CLOUD,
       match=r"^gemini[- ]cli\b|^@google/gemini-cli", needles=["@google/gemini-cli"], paths={'win': ['%USERPROFILE%\\.gemini'], 'mac': ['~/.gemini'], 'linux': ['~/.gemini']},
       data_note="Code context and prompts are processed by Google."),  # no domains: Gemini's own
    _e("qwen-code", "Qwen Code", "coding_tool", "Alibaba", "cloud", _CLOUD,
       match=r"^qwen[- ]code\b|^@qwen-code/qwen-code", needles=["@qwen-code/qwen-code"], paths={'win': ['%USERPROFILE%\\.qwen'], 'mac': ['~/.qwen'], 'linux': ['~/.qwen']},
       data_note="Code context and prompts are processed by Alibaba Cloud (Qwen) or the configured provider."),
    _e("kiro", "Kiro", "coding_tool", "Amazon", "cloud", _CLOUD, match=r"^kiro\b", needles=["kiro"], procs=["kiro", "kiro-cli"],
       paths={'win': ['%USERPROFILE%\\.kiro'], 'mac': ['~/.kiro'], 'linux': ['~/.kiro']}, data_note="Code context and prompts are processed by Kiro (Amazon)."),
    _e("kilo-code", "Kilo Code", "ide_extension", "Kilo Code", "hybrid", "Sends code to the model it is configured with (local or cloud).",
       match=r"^kilo[- ]code\b", ide_ext=["kilocode.kilo-code"]),
    _e("aider", "Aider", "coding_tool", "Aider", "hybrid", "Sends code to the model it is configured with (local or cloud).",
       match=r"^aider\b|^aider-chat\b", needles=["aider-chat"], procs=["aider"]),
    _e("opencode", "OpenCode", "coding_tool", "SST", "hybrid", "Sends code to the model it is configured with (local or cloud).",
       match=r"^opencode\b", needles=["opencode-ai"], procs=["opencode"], paths={'win': ['%USERPROFILE%\\.local\\share\\opencode'], 'mac': ['~/.local/share/opencode'], 'linux': ['~/.local/share/opencode']}),
    _e("goose", "Goose", "coding_tool", "Block", "hybrid", "Sends code to the model it is configured with (local or cloud).",
       match=r"^goose$|^goose (desktop|cli|\d)", publisher=r"^block\b", procs=["goose"], paths={'win': ['%APPDATA%\\Block\\goose'], 'mac': ['~/.config/goose'], 'linux': ['~/.config/goose']}),
    _e("zed", "Zed (AI agent)", "coding_tool", "Zed Industries", "hybrid", "Sends code to the model it is configured with (local or cloud).",
       match=r"^zed$|^zed (editor|preview|\d)", publisher=r"^zed industries", procs=["zed"]),
    _e("junie", "Junie", "coding_tool", "JetBrains", "cloud", _CLOUD, match=r"^junie\b", procs=["junie"], paths={'win': ['%USERPROFILE%\\.junie'], 'mac': ['~/.junie'], 'linux': ['~/.junie']},
       data_note="Code context and prompts are processed by JetBrains and its model providers."),
    _e("jetbrains-ai-assistant", "JetBrains AI Assistant", "ide_extension", "JetBrains", "cloud", _CLOUD,
       match=r"^jetbrains ai assistant", needles=["jetbrains ai assistant"],
       data_note="Code context and prompts are processed by JetBrains and its model providers."),
    _e("trae", "Trae", "coding_tool", "ByteDance", "cloud", _CLOUD, match=r"^trae\b", publisher=r"^bytedance",
       procs=["trae"], data_note="Code context and prompts are processed by Trae (ByteDance)."),
    _e("auggie-cli", "Augment (Auggie)", "coding_tool", "Augment Code", "cloud", _CLOUD,
       match=r"^auggie\b|^augment\b|^@augmentcode/auggie", procs=["auggie"], ide_ext=["augment.vscode-augment"],
       paths={'win': ['%USERPROFILE%\\.augment'], 'mac': ['~/.augment'], 'linux': ['~/.augment']}, data_note="Code context and prompts are processed by Augment Code."),
    _e("open-interpreter", "Open Interpreter", "coding_tool", "Open Interpreter", "hybrid",
       "Runs code on this host; sends prompts to the model it is configured with (local or cloud).",
       match=r"^open[- ]interpreter\b", procs=["interpreter"]),
    _e("msty", "Msty", "desktop_app", "CloudStack", "hybrid", "Sends chats to the model it is configured with (local or cloud).",
       match=r"^msty\b", procs=["msty", "msty studio"]),
    _e("cherry-studio", "Cherry Studio", "desktop_app", "Cherry AI", "hybrid", "Sends chats to the model it is configured with (local or cloud).",
       match=r"^cherry studio\b|^cherrystudio\b", procs=["cherry studio", "cherrystudio"]),
    _e("warp", "Warp (AI terminal)", "coding_tool", "Warp", "cloud", _CLOUD, match=r"^warp$|^warp (terminal|\d)|^warp\.dev", publisher=r"^(denver technologies|warp\.dev)",
       procs=["warp", "warp-terminal"], data_note="Terminal context and prompts are processed by Warp and its model providers."),
    # ── AI IDE extensions (VS Code ids, case-insensitive) ──
    _e("github-copilot", "GitHub Copilot", "ide_extension", "GitHub", "cloud", _CLOUD,
       match=r"github copilot", needles=["github copilot"], ide_ext=["github.copilot", "github.copilot-chat"],
       mcp_paths=_HOME_MCP["vscode"], domains=_web.domains("github-copilot"),
       data_note="Code context is sent to GitHub Copilot."),
    _e("continue", "Continue", "ide_extension", "Continue", "hybrid", "Sends code to the model it is configured with (local or cloud).",
       ide_ext=["continue.continue"]),
    _e("codeium", "Codeium", "ide_extension", "Codeium", "cloud", _CLOUD, needles=["codeium"], ide_ext=["codeium.codeium"],
       domains=_web.domains("codeium"), data_note="Code context is sent to Codeium."),
    _e("tabnine", "Tabnine", "ide_extension", "Tabnine", "cloud", _CLOUD, match=r"^tabnine\b", needles=["tabnine"],
       ide_ext=["tabnine.tabnine-vscode"], domains=_web.domains("tabnine"), data_note="Code context is sent to Tabnine."),
    _e("cline", "Cline", "ide_extension", "Cline", "hybrid", "Sends code to the model it is configured with (local or cloud).",
       ide_ext=["saoudrizwan.claude-dev"]),
    _e("roo-code", "Roo Code", "ide_extension", "Roo Code", "hybrid", "Sends code to the model it is configured with (local or cloud).",
       ide_ext=["rooveterinaryinc.roo-cline"]),
    _e("amazon-q", "Amazon Q Developer", "ide_extension", "Amazon", "cloud", _CLOUD, match=r"^amazon q\b",
       needles=["amazon q developer"],
       ide_ext=["amazonwebservices.amazon-q-vscode"]),
    _e("cody", "Sourcegraph Cody", "ide_extension", "Sourcegraph", "cloud", _CLOUD, match=r"^(sourcegraph )?cody\b",
       ide_ext=["sourcegraph.cody-ai"]),
    _e("gemini-code-assist", "Gemini Code Assist", "ide_extension", "Google", "cloud", _CLOUD,
       ide_ext=["google.geminicodeassist"]),
    # ── Cloud AI services (seen as traffic / sign-ins / API use, not installs) ──
    _e("gemini", "Google Gemini", "cloud_ai_service", "Google", "cloud", _CLOUD, needles=["google gemini"],
       domains=_web.domains("gemini"),
       data_note="Prompts and uploads are processed by Google."),
    _e("perplexity", "Perplexity", "cloud_ai_service", "Perplexity AI", "cloud", _CLOUD, match=r"^perplexity\b",
       needles=["perplexity"], domains=_web.domains("perplexity"), data_note="Prompts and uploads are processed by Perplexity."),
    _e("mistral", "Mistral AI", "cloud_ai_service", "Mistral AI", "cloud", _CLOUD, needles=["mistral ai"],
       domains=_web.domains("mistral"), data_note="Prompts and API calls are processed by Mistral AI."),
    _e("deepseek", "DeepSeek", "cloud_ai_service", "DeepSeek", "cloud", _CLOUD, match=r"^deepseek\b", needles=["deepseek"],
       domains=_web.domains("deepseek"), data_note="Prompts and uploads are processed by DeepSeek (servers in China)."),
    _e("huggingface", "Hugging Face", "cloud_ai_service", "Hugging Face", "cloud",
       "Models and datasets are downloaded from, and may be uploaded to, Hugging Face.", needles=["hugging face"],
       domains=_web.domains("huggingface"), data_note="Model downloads; uploads publish data to Hugging Face."),
    # ── AI browser extensions (matched on the extension's manifest name; ids vary per store) ──
    _e("browser-ai-assistant", "AI assistant browser extension", "browser_extension", "various", "cloud", _CLOUD,
       browser_ext=[r"chatgpt", r"\bclaude\b", r"\bcopilot\b", r"\bgemini\b", r"perplexity", r"\bmonica\b",
                    r"\bmerlin\b", r"\bsider\b", r"maxai", r"harpa", r"grammarly"]),
    # ── Model files (bounded scan of the known model dirs above + these) ──
    _e("model-files", "Local model files", "model_file", "various", "local", "Model weights stored on the host.",
       model_ext=[".gguf", ".safetensors", ".bin", ".ggml"],
       model_dirs={"win": ["%USERPROFILE%\\.cache\\huggingface\\hub"], "linux": ["~/.cache/huggingface/hub"],
                   "mac": ["~/.cache/huggingface/hub"]}),
    # ── MCP agent tools whose client is not one of the apps above ──
    _e("mcp-config", "MCP agent tool config", "mcp_config", "various", "hybrid",
       "MCP servers give an AI client tools (files, shell, network) on this host.", mcp_paths=_HOME_MCP["vscode"]),
    # ── GPU ──
    _e("gpu", "GPU for AI", "gpu", "various", "local", "Hardware that runs local models.", procs=["nvidia-smi"]),
    # ── Cloud AI platforms in the organisation's own accounts (F14: read by the cloud collectors) ──
    _e("azure_openai.deployment", "Azure OpenAI / Foundry model deployments", "cloud_ai_platform", "Microsoft",
       "cloud", _TENANT),
    _e("azure_openai.assistant", "Azure OpenAI / Foundry assistants and agents", "cloud_ai_platform", "Microsoft",
       "cloud", _TENANT),
    _e("aws.bedrock.model", "Amazon Bedrock foundation models", "cloud_ai_platform", "Amazon", "cloud", _TENANT),
    _e("aws.bedrock.agent", "Amazon Bedrock agents", "cloud_ai_platform", "Amazon", "cloud", _TENANT),
    _e("aws.sagemaker.endpoint", "Amazon SageMaker endpoints", "cloud_ai_platform", "Amazon", "cloud", _TENANT),
    _e("gcp.vertex.endpoint", "Vertex AI endpoints", "cloud_ai_platform", "Google", "cloud", _TENANT),
    _e("gcp.vertex.model", "Vertex AI models", "cloud_ai_platform", "Google", "cloud", _TENANT),
]

# AI Python libraries: one entry each, recognised only from pip lists (never from installed-program names).
_PIP = [("openai", "OpenAI SDK"), ("anthropic", "Anthropic SDK"), ("transformers", "Hugging Face Transformers"),
        ("torch", "PyTorch"), ("tensorflow", "TensorFlow"), ("langchain", "LangChain"), ("llama-index", "LlamaIndex"),
        ("llama-cpp-python", "llama-cpp-python"), ("ollama", "Ollama Python client"),
        ("sentence-transformers", "Sentence Transformers"), ("huggingface-hub", "Hugging Face Hub client"),
        ("diffusers", "Diffusers"), ("google-generativeai", "Google Generative AI SDK"), ("mistralai", "Mistral AI SDK"),
        ("cohere", "Cohere SDK"), ("litellm", "LiteLLM"), ("crewai", "CrewAI"), ("pyautogen", "AutoGen"),
        ("mcp", "MCP Python SDK"), ("chromadb", "Chroma"), ("google-genai", "Google Gen AI SDK"), ("langgraph", "LangGraph")]
ENTRIES += [_e(f"py-{p}", n, "python_library", "various", "local", "Library used to build or call AI models.", pip=[p])
            for p, n in _PIP]

# AI JavaScript / Go libraries: recognised only in code repositories (package.json, go.mod, imports), one package each
# so the ML-BOM purl is exact. Key = "js-" / "go-" + the package path with "@" dropped and "/" and "." as "-".
_NPM = [("openai", "OpenAI SDK"), ("@anthropic-ai/sdk", "Anthropic SDK"), ("@google/generative-ai", "Google Generative AI SDK"),
        ("@google/genai", "Google Gen AI SDK"), ("@mistralai/mistralai", "Mistral AI SDK"), ("cohere-ai", "Cohere SDK"),
        ("langchain", "LangChain"), ("llamaindex", "LlamaIndex"), ("ai", "Vercel AI SDK"),
        ("@huggingface/inference", "Hugging Face Inference client"), ("@huggingface/transformers", "Transformers.js"),
        ("@xenova/transformers", "Transformers.js (Xenova)"), ("ollama", "Ollama JavaScript client"),
        ("@modelcontextprotocol/sdk", "MCP TypeScript SDK"), ("@tensorflow/tfjs", "TensorFlow.js"),
        ("onnxruntime-node", "ONNX Runtime for Node"), ("replicate", "Replicate client"), ("groq-sdk", "Groq SDK")]
_GOMOD = [("github.com/sashabaranov/go-openai", "go-openai (OpenAI client)"), ("github.com/openai/openai-go", "OpenAI Go SDK"),
          ("github.com/anthropics/anthropic-sdk-go", "Anthropic Go SDK"),
          ("github.com/google/generative-ai-go", "Google Generative AI Go SDK"), ("google.golang.org/genai", "Google Gen AI Go SDK"),
          ("github.com/tmc/langchaingo", "LangChain Go"), ("github.com/ollama/ollama", "Ollama Go API"),
          ("github.com/mark3labs/mcp-go", "MCP Go (mark3labs)"), ("github.com/modelcontextprotocol/go-sdk", "MCP Go SDK")]


def _pkg_key(prefix: str, pkg: str) -> str:
    path = pkg.lstrip("@")
    if prefix == "go":   # drop the host: github.com/tmc/langchaingo -> tmc-langchaingo, google.golang.org/genai -> genai
        path = path.split("/", 1)[1] if "/" in path else path
    return f"{prefix}-" + re.sub(r"[/.]", "-", path).lower()


_LIB = "Library used to build or call AI models."
ENTRIES += [_e(_pkg_key("js", p), n, "js_library", "various", "local", _LIB, npm=[p]) for p, n in _NPM]
ENTRIES += [_e(_pkg_key("go", p), n, "go_library", "various", "local", _LIB, gomod=[p]) for p, n in _GOMOD]

# AI websites (ai_websites.json, the one list; the products above take their web domains from it too): a website-only
# tool becomes a cloud AI service entry, so it can be approved or rejected; every entry the list knows gets its web
# category and risk (Shadow AI). `web` marks the added entries: NetFlow address matching leaves them out (a shared
# CDN address would drop existing matches).
_KNOWN = {e["key"] for e in ENTRIES}
ENTRIES += [{**_e(s["key"], s["name"], "cloud_ai_service", s["provider"], "cloud", _CLOUD, domains=s["domains"],
                  data_note=f"Prompts and uploads are processed by {s['provider']}."),
             "web": True} for s in _web.new_sites() if s["key"] not in _KNOWN]
for _x in ENTRIES:
    _s = _web.site(_x["key"])
    _x["web_category"], _x["risk"] = (_s["category"], _s["risk"]) if _s else (None, None)

_BY_KEY: Dict[str, Dict[str, Any]] = {e["key"]: e for e in ENTRIES}


def get_catalogue() -> Dict[str, Any]:
    """The whole catalogue as served to collectors and the UI."""
    return {"version": CATALOGUE_VERSION, "categories": dict(CATEGORIES), "llm_api_ports": list(LLM_API_PORTS),
            "entries": [dict(e) for e in ENTRIES]}


def entry(key: Optional[str]) -> Optional[Dict[str, Any]]:
    return _BY_KEY.get((key or "").strip().lower())


_NOT_A_TOOL = {"gpu", "model_file"}   # hardware and loose weights: nothing a person picks as "the AI tool"


def is_tool_key(key: Any) -> bool:
    """A catalogue key a Help Desk 'AI tool' question may hold (exact key, as stored)."""
    e = _BY_KEY.get(key) if isinstance(key, str) else None
    return e is not None and e["category"] not in _NOT_A_TOOL


def tool_choices() -> List[Dict[str, Any]]:
    """The AI tools a person can pick in a Help Desk form ('aitool' questions), by name."""
    return sorted(({"key": e["key"], "name": e["name"], "category_label": CATEGORIES.get(e["category"], e["category"]),
                    "provider": e["provider"]} for e in ENTRIES if e["category"] not in _NOT_A_TOOL),
                  key=lambda c: c["name"].lower())


@lru_cache(maxsize=1)
def _matchers() -> List[tuple]:
    return [(re.compile(e["match"], re.I) if e["match"] else None,
             re.compile(e["publisher"], re.I) if e["publisher"] else None, e["key"]) for e in ENTRIES
            if e["match"] or e["publisher"]]


def match_software(name: Optional[str], publisher: Optional[str] = None) -> Optional[str]:
    """Catalogue key for an installed-software row (name, publisher), or None. Name first, then publisher."""
    n = " ".join(str(name or "").split())
    p = " ".join(str(publisher or "").split())
    if not n:
        return None
    for name_re, _pub, key in _matchers():
        if name_re and name_re.search(n):
            return key
    for _name, pub_re, key in _matchers():
        if pub_re and p and pub_re.search(p):
            return key
    return None


@lru_cache(maxsize=1)
def _browser_matchers() -> List[tuple]:
    return [(re.compile(p, re.I), e["key"]) for e in ENTRIES for p in e.get("browser_ext") or []]


def match_browser_extension(name: Optional[str]) -> Optional[str]:
    """Catalogue key for a browser extension's manifest name, or None."""
    n = " ".join(str(name or "").split())
    return next((key for rx, key in _browser_matchers() if n and rx.search(n)), None)


def match_port(port: Any) -> List[str]:
    """Catalogue keys whose API listens on this port by default (several products share 8080 / 8000)."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return []
    return [e["key"] for e in ENTRIES if port in e["ports"]]


def needles() -> List[str]:
    """Distinctive lower-case product names for substring classification (security_classifier's "ai" class).
    Only names that cannot be another product: ambiguous ones (Cursor, Jan) are matched by match_software only."""
    return sorted({n.lower() for e in ENTRIES for n in e["needles"]})


def match_domain(host: Any) -> Optional[str]:
    """Catalogue key for a DNS name: an exact domain or a sub-domain of it (api.openai.com -> chatgpt).
    Label-boundary only, so evilopenai.com or openai.com.evil.net never match. Longest domain wins."""
    h = str(host or "").strip().lower().rstrip(".")
    if not h or "/" in h or " " in h:
        return None
    best: Optional[tuple] = None
    for e in ENTRIES:
        for d in e["domains"]:
            if (h == d or h.endswith("." + d)) and (best is None or len(d) > len(best[0])):
                best = (d, e["key"])
    return best[1] if best else None


_SERVER_CATEGORIES = {"local_model_server", "ai_web_ui"}
_LOOPBACK = re.compile(r"^(127\.\d+\.\d+\.\d+|::1|\[::1\]|localhost|0:0:0:0:0:0:0:1)$", re.I)


def exposed_listens(key: str, listen: Any) -> List[Dict[str, Any]]:
    """The listen entries that expose an AI API: a bind that is not loopback (0.0.0.0, ::, a LAN address, or
    "network" for a port the probe reached) on the product's own API port, or any port of a model server /
    AI web UI. An unknown (empty) bind is not counted: exposure is reported only when it is known."""
    e = entry(key) or {}
    out = []
    for item in listen or []:
        if not isinstance(item, dict):
            continue
        bind = str(item.get("bind") or "").strip()
        if not bind or _LOOPBACK.match(bind):
            continue
        if item.get("port") in e.get("ports", ()) or e.get("category") in _SERVER_CATEGORIES:
            out.append(item)
    return out


# An MCP server whose command (executable + package) or name is a shell, a command runner or file-system access.
_MCP_SHELL = re.compile(r"server-filesystem|filesystem|desktop-commander|server-commands|mcp-shell|shell-server|"
                        r"terminal|(^|[\s/\\])(bash|sh|zsh|cmd|cmd\.exe|powershell|powershell\.exe|pwsh)(\s|$)", re.I)


def mcp_is_shell(server: Dict[str, Any]) -> bool:
    return bool(_MCP_SHELL.search(f"{server.get('command') or ''} {server.get('name') or ''}".strip()))


def is_llm_port(port: Any) -> bool:
    try:
        return int(port) in LLM_API_PORTS
    except (TypeError, ValueError):
        return False
