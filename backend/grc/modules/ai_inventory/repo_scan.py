"""AI in code repositories (F15, plan §8.15): a pure-Python static scan of a checked-out repo.

scan_tree(root) walks the checkout once and returns (finding_rows, ai_items):
  * ai_items  -> ingest_ai_items(db, repo_asset, items, "repo"): AI SDKs (manifests + imports, with the
                 hard-coded model names next to them), committed model files, MCP server configs.
  * finding_rows (kind "repo", vuln_id AIPT-REPO-AI-...) ride the repo arsenal's own rows, so they go through
                 the same _dedup_findings + _write_rows:
      AI-KEY-IN-CODE        high   an AI provider API key in a file (masked, never stored raw)
      UNSAFE-PICKLE         high   a pickle (or a torch zip's .pkl) that imports os/subprocess/eval/...;
                                   one that cannot be parsed is reported as NOT VERIFIED, never as safe
      MCP-SHELL             high   an MCP server config that gives the AI a shell or the file system
      MODEL-FILE-COMMITTED  info   model weights committed to the repo
  UNAPPROVED-AI-SDK (low, rejected -> medium) depends on the tenant's approvals, so it is written by
  findings.sync_findings from the stored items (sdk_finding_rows below), after the caller's commit.

Safety: nothing from the repo is ever imported, executed or unpickled. Pickles are read with
pickletools.genops only. Walk bounds: .git / node_modules / .venv skipped, at most MAX_FILES files, text
files over 1 MB not read, symlinks resolving outside the root refused, pickle streams capped at 200 MB.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .pickle_scan import check_pickle, model_header

logger = logging.getLogger(__name__)

SKIP_DIRS = {".git", "node_modules", ".venv"}
MAX_FILES = 20_000
MAX_TEXT_BYTES = 1024 * 1024
MAX_ROWS_PER_CLASS = 200
SOURCE = "repo:ai"
VID_PREFIX = "AIPT-REPO-AI-"
_SCAN_CLASSES = ("KEY", "PICKLE", "MCP", "MODEL")   # vuln_id class tags of the scan-time findings
NOT_SDK_CATEGORIES = {"model_file", "mcp_config", "gpu"}

_PY_EXT = {".py"}
_JS_EXT = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".mts", ".cts"}
_GO_EXT = {".go"}
_MODEL_REF_EXT = _PY_EXT | _JS_EXT | _GO_EXT | {".java", ".kt", ".rb", ".cs", ".php", ".rs", ".yaml", ".yml",
                                                ".json", ".toml", ".env", ".ini", ".cfg", ".ipynb"}
_LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "go.sum", "Pipfile.lock", "uv.lock"}
MODEL_EXT = {".gguf", ".ggml", ".safetensors", ".pt", ".pth", ".ckpt", ".onnx", ".h5", ".keras", ".tflite"}
PICKLE_EXT = {".pkl", ".pickle", ".joblib", ".jbl", ".pt", ".pth", ".ckpt", ".bin"}


# ─── the catalogue, as package -> key maps ───────────────────────────────────

def _norm_pip(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _maps(catalogue: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from .catalogue import get_catalogue
    entries = (catalogue or get_catalogue())["entries"]
    return {"pip": {_norm_pip(p): e["key"] for e in entries for p in e.get("pip") or []},
            "npm": {p: e["key"] for e in entries for p in e.get("npm") or []},
            "go": {p: e["key"] for e in entries for p in e.get("gomod") or []},
            "keys": {e["key"] for e in entries}}


# Package families folded onto one catalogue package (langchain-openai is LangChain).
_PIP_FAMILY = (("langchain-", "langchain"), ("llama-index-", "llama-index"))
_NPM_FAMILY = (("@langchain/", "langchain"),)
# Python import name -> pip name (only where they differ, plus the ones that need two dotted levels).
_PY_IMPORT = {"llama_index": "llama-index", "llama_cpp": "llama-cpp-python", "sentence_transformers": "sentence-transformers",
              "huggingface_hub": "huggingface-hub", "google.generativeai": "google-generativeai",
              "google.genai": "google-genai", "autogen": "pyautogen", "open_webui": "open-webui"}


def _pip_key(name: str, m) -> Optional[str]:
    n = _norm_pip(name)
    for pre, fam in _PIP_FAMILY:
        if n.startswith(pre):
            n = fam
    return m["pip"].get(n)


def _npm_key(name: str, m) -> Optional[str]:
    for pre, fam in _NPM_FAMILY:
        if name.startswith(pre):
            name = fam
    return m["npm"].get(name)


def _go_key(path: str, m) -> Optional[str]:
    for mod, key in m["go"].items():
        if path == mod or path.startswith(mod + "/"):   # sub-packages and /vN major versions
            return key
    return None


# ─── manifests ───────────────────────────────────────────────────────────────

_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*([^;#]*)")


def _version(spec: Any) -> Optional[str]:
    """An exact pin as the version ("==1.2.3" -> "1.2.3"), a range kept as written; URLs / git refs dropped
    (they can carry tokens)."""
    s = str(spec or "").strip()
    if not s or s == "*" or "://" in s or "@" in s or s.startswith(("git", "file:", "link:", "workspace:")):
        return None
    m = re.fullmatch(r"===?\s*([\w.+!-]+)", s)
    return (m.group(1) if m else s)[:64]


def _req_line(line: str) -> Optional[Tuple[str, Optional[str]]]:
    """One PEP 508 requirement -> (name, version). A direct reference ("pkg @ https://...") keeps no version."""
    line = line.split(" #")[0].strip()
    if not line or line.startswith(("#", "-")):
        return None
    spec, _, ref = line.partition(" @ ")
    m = _REQ.match(spec)
    if not m or "://" in spec:
        return None
    return m.group(1), None if ref else _version(m.group(2))


def _parse_requirements(text: str) -> List[Tuple[str, Optional[str]]]:
    return [r for r in (_req_line(l) for l in text.splitlines()) if r]


def _toml_deps(doc: Dict[str, Any]) -> List[Tuple[str, Optional[str]]]:
    """pyproject.toml (PEP 621, PEP 735 groups, Poetry) and Pipfile."""
    out: List[Tuple[str, Optional[str]]] = []
    proj = doc.get("project") or {}
    lists = [proj.get("dependencies") or []] + list((proj.get("optional-dependencies") or {}).values()) \
        + list((doc.get("dependency-groups") or {}).values())
    for lst in lists:
        out += [r for r in (_req_line(x) for x in lst if isinstance(x, str)) if r]
    poetry = (doc.get("tool") or {}).get("poetry") or {}
    tables = [poetry.get("dependencies"), poetry.get("dev-dependencies"), doc.get("packages"), doc.get("dev-packages")]
    tables += [(g or {}).get("dependencies") for g in (poetry.get("group") or {}).values() if isinstance(g, dict)]
    for t in tables:
        for name, spec in (t or {}).items() if isinstance(t, dict) else []:
            v = spec.get("version") if isinstance(spec, dict) else spec
            out.append((name, _version(v) if isinstance(v, str) else None))
    return out


def _parse_package_json(text: str) -> List[Tuple[str, Optional[str]]]:
    doc = json.loads(text)
    out = []
    for sect in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        for name, spec in (doc.get(sect) or {}).items() if isinstance(doc, dict) else []:
            v = spec if isinstance(spec, str) and re.fullmatch(r"[\w.^~<>=*| -]+", spec) else None
            out.append((name, (v or "").strip()[:64] or None))
    return out


def _parse_go_mod(text: str) -> List[Tuple[str, Optional[str]]]:
    out, block = [], False
    for raw in text.splitlines():
        line = raw.split("//")[0].strip()
        if line.startswith("require ("):
            block = True
            continue
        if block and line == ")":
            block = False
            continue
        parts = line.split()
        if line.startswith("require ") and len(parts) >= 3:
            out.append((parts[1], parts[2][:64]))
        elif block and len(parts) >= 2:
            out.append((parts[0], parts[1][:64]))
    return out


def _manifest_deps(name: str, text: str) -> Tuple[str, List[Tuple[str, Optional[str]]]]:
    """(ecosystem, deps) for a manifest file name, ("", []) when it is not one or does not parse."""
    try:
        return _manifest_deps_raw(name, text)
    except ValueError:   # json / toml decode errors: a broken manifest lists nothing
        return "", []


def _manifest_deps_raw(name: str, text: str) -> Tuple[str, List[Tuple[str, Optional[str]]]]:
    if name.startswith("requirements") and name.endswith(".txt"):
        return "pip", _parse_requirements(text)
    if name in ("pyproject.toml", "Pipfile"):
        import tomllib
        return "pip", _toml_deps(tomllib.loads(text))
    if name == "package.json":
        return "npm", _parse_package_json(text)
    if name == "go.mod":
        return "go", _parse_go_mod(text)
    return "", []


# ─── imports + hard-coded model names ────────────────────────────────────────

_PY_IMPORT_RE = re.compile(r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+\(?([\w, \t]+)|import[ \t]+([\w.]+(?:[ \t]*,[ \t]*[\w.]+)*))", re.M)
_JS_IMPORT_RE = re.compile(r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*\(\s*|^\s*import\s+)["']([^"'\s]+)["']""", re.M)
_GO_IMPORT_RE = re.compile(r'^import\s*\((.*?)^\)|^import\s+(?:[\w.]+\s+)?"([^"]+)"', re.M | re.S)


def _notebook_code(text: str) -> str:
    try:
        cells = json.loads(text).get("cells") or []
    except (ValueError, AttributeError):
        return ""
    src = [c.get("source") for c in cells if isinstance(c, dict) and c.get("cell_type") == "code"]
    return "\n".join("".join(s) if isinstance(s, list) else str(s or "") for s in src)


def _imports(ext: str, text: str, m) -> List[str]:
    keys: List[str] = []
    if ext == ".ipynb":
        ext, text = ".py", _notebook_code(text)
    if ext in _PY_EXT:
        for frm, names, imp in _PY_IMPORT_RE.findall(text):
            # "from google import genai" is google.genai; any other from-import is its module
            mods = [f"{frm}.{n.strip()}" for n in names.split(",") if n.strip()] if frm == "google" else [frm] if frm \
                else [x.strip() for x in imp.split(",")]
            for mod in mods:
                two = ".".join(mod.split(".")[:2])
                top = mod.split(".")[0]
                pip = _PY_IMPORT.get(two) or _PY_IMPORT.get(top) or top.replace("_", "-")
                keys.append(_pip_key(pip, m))
    elif ext in _JS_EXT:
        for spec in _JS_IMPORT_RE.findall(text):
            if spec.startswith((".", "/")):
                continue
            parts = spec.split("/")
            keys.append(_npm_key("/".join(parts[:2]) if spec.startswith("@") else parts[0], m))
    elif ext in _GO_EXT:
        for block, single in _GO_IMPORT_RE.findall(text):
            for path in re.findall(r'"([^"]+)"', block) if block else [single]:
                keys.append(_go_key(path, m))
    return [k for k in keys if k]


# Model-name literals -> the provider whose SDKs they belong to. Only quoted strings are read, and a name is kept
# only when the repo also uses a matching SDK (else a generic LLM framework); a bare name with no AI library in
# the repo is not evidence of AI use and is dropped.
_MODEL_FAMILIES = [
    (re.compile(r"(?:gpt-(?:3\.5|4|4o|4\.1|4\.5|5)[\w.:-]*|o[134](?:-mini|-pro|-preview)?(?:-\d{4}-\d{2}-\d{2})?|"
                r"chatgpt-4o-latest|text-embedding-(?:3-small|3-large|ada-002)|dall-e-[23]|whisper-1|tts-1(?:-hd)?|"
                r"gpt-image-1|deepseek-(?:chat|reasoner|coder)[\w.-]*)"), "openai"),
    (re.compile(r"claude-(?:instant|[1-9]|opus|sonnet|haiku)[\w.-]*"), "anthropic"),
    (re.compile(r"(?:models/)?gemini-[\w.-]+|text-embedding-004"), "google"),
    (re.compile(r"(?:mistral|mixtral|codestral|ministral|pixtral|magistral|devstral)-[\w.-]+|open-mistral-[\w.-]+"), "mistral"),
    (re.compile(r"command-(?:r|r-plus|a|light)[\w.-]*"), "cohere"),
    (re.compile(r"(?:llama[23](?:\.\d)?|codellama|phi[34]|qwen[23]?(?:\.\d)?|gemma[23]?|mistral|deepseek-r1|"
                r"nomic-embed-text|llava)(?::[\w.-]+)?"), "ollama"),
    (re.compile(r"(?:meta-llama|mistralai|google|microsoft|Qwen|deepseek-ai|tiiuae|bigscience|EleutherAI|"
                r"sentence-transformers|openai|stabilityai|BAAI|intfloat|HuggingFaceH4|black-forest-labs)/[\w.-]+"),
     "huggingface"),
]
_PROVIDER_KEYS = {
    "openai": {"py-openai", "js-openai", "go-sashabaranov-go-openai", "go-openai-openai-go"},
    "anthropic": {"py-anthropic", "js-anthropic-ai-sdk", "go-anthropics-anthropic-sdk-go"},
    "google": {"py-google-generativeai", "py-google-genai", "js-google-generative-ai", "js-google-genai",
               "go-google-generative-ai-go", "go-genai"},
    "mistral": {"py-mistralai", "js-mistralai-mistralai"},
    "cohere": {"py-cohere", "js-cohere-ai"},
    "ollama": {"py-ollama", "js-ollama", "go-ollama-ollama", "py-llama-cpp-python"},
    "huggingface": {"py-transformers", "py-huggingface-hub", "py-sentence-transformers", "py-diffusers",
                    "js-huggingface-inference", "js-huggingface-transformers", "js-xenova-transformers"},
}
_FRAMEWORK_KEYS = {"py-langchain", "py-llama-index", "py-litellm", "py-crewai", "py-pyautogen", "js-langchain",
                   "js-llamaindex", "js-ai", "go-tmc-langchaingo"}
_LITERAL = re.compile(r"""["'`]([A-Za-z0-9][\w.:/-]{1,80})["'`]""")


def _model_refs(text: str) -> List[Tuple[str, str]]:
    out = []
    for lit in _LITERAL.findall(text):
        for rx, prov in _MODEL_FAMILIES:
            if rx.fullmatch(lit):
                out.append((lit, prov))
                break
    return out


# ─── AI provider keys ────────────────────────────────────────────────────────

_B = r"(?<![A-Za-z0-9_-])"
_E = r"(?![A-Za-z0-9_-])"
_KEYS = [(p, re.compile(_B + rx + _E)) for p, rx in (
    ("Anthropic", r"sk-ant-(?:api|admin)\d{2}-[A-Za-z0-9_-]{80,120}"),
    ("OpenRouter", r"sk-or-v1-[a-f0-9]{64}"),
    ("OpenAI", r"sk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{40,}"),
    ("OpenAI", r"sk-[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}"),
    ("DeepSeek or other OpenAI-compatible", r"sk-[a-f0-9]{32}"),
    ("Hugging Face", r"hf_[A-Za-z]{34}"),
    ("Replicate", r"r8_[A-Za-z0-9]{37}"),
    ("Groq", r"gsk_[A-Za-z0-9]{52}"),
    ("Perplexity", r"pplx-[A-Za-z0-9]{48}"),
    ("xAI", r"xai-[A-Za-z0-9]{80}"),
    ("LangSmith", r"lsv2_(?:pt|sk)_[a-f0-9]{32}_[a-f0-9]{10}"),
    ("Google AI (Gemini)", r"AIza[0-9A-Za-z_-]{35}"),
)]
_GEMINI_CONTEXT = re.compile(r"gemini|generativelanguage|genai|google_api_key", re.I)
_PLACEHOLDER = re.compile(r"x{6,}|0{8,}|your|example|placeholder|dummy|redacted|changeme", re.I)


def _ai_keys(text: str) -> List[Tuple[int, str, str]]:
    """(line, provider, secret) per AI key; placeholders and key-shaped Google API keys without Gemini
    context on their line are skipped (a generic Google key is the secret scanners' job)."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if len(line) > 4000:
            line = line[:4000]
        for prov, rx in _KEYS:
            for m in rx.finditer(line):
                s = m.group(0)
                if len(set(s.lower())) < 12 or _PLACEHOLDER.search(s):
                    continue
                if prov.startswith("Google") and not _GEMINI_CONTEXT.search(line):
                    continue
                out.append((n, prov, s))
    return out


def _mask(secret: str) -> str:
    from grc.modules.pentest.repo_scan_tools import _mask as mask   # house redaction: first 4 chars + length
    return mask(secret)


# ─── MCP configs ─────────────────────────────────────────────────────────────

_MCP_FILES = {"mcp.json", ".mcp.json", "claude_desktop_config.json", "mcp_config.json", "cline_mcp_settings.json"}


def _jsonc(text: str) -> Any:
    """JSON with // and /* */ comments and trailing commas (VS Code style); strings are left intact."""
    s = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", s))


def _mcp_servers(text: str) -> List[Dict[str, Any]]:
    """[{name, command}] from an MCP client config: command = executable + launched package only; args, env,
    headers and URLs are never kept."""
    from .service import _mcp_command
    try:
        doc = _jsonc(text)
    except ValueError:
        return []
    if not isinstance(doc, dict):
        return []
    mcp = doc.get("mcp") if isinstance(doc.get("mcp"), dict) else {}
    found = doc.get("mcpServers") or doc.get("servers") or mcp.get("servers")
    out = []
    for name, cfg in (found or {}).items() if isinstance(found, dict) else []:
        if isinstance(cfg, dict):
            out.append({"name": str(name)[:128], "command": _mcp_command(cfg.get("command"), cfg.get("args"))})
    return out


def _is_mcp_config(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return parts[-1] in _MCP_FILES or (parts[-1] == "settings.json" and len(parts) > 1 and parts[-2] == ".vscode")


# ─── rows ────────────────────────────────────────────────────────────────────

def vid(asset_id: Any, cls: str, material: str) -> str:
    digest = hashlib.sha1(f"{cls}|{material}".encode("utf-8", "replace")).hexdigest()[:12]
    return f"{VID_PREFIX}{asset_id}-{cls}-{digest}"[:50]


def repo_row(asset_id: Any, target: str, url: Optional[str], cls: str, material: str, title: str, severity: str,
             component: Optional[str], evidence: str, recommendation: str) -> Dict[str, Any]:
    """One finding row in the repo arsenal's shape (kind "repo"), so _dedup_findings + _write_rows take it as is."""
    title = title[:500]
    fields = {"title": title, "severity": severity, "affected_host": (target or "")[:255],
              "evidence": evidence[:4000], "description": evidence[:4000], "recommendation": recommendation,
              "status": "open", "source": SOURCE, "plugin_family": "AI Discovery"}
    if component:
        fields["affected_component"] = component[:255]
    if url:
        fields["affected_url"] = url
    return {"vid": vid(asset_id, cls, material), "kind": "repo", "source_slug": "ai-discovery", "title": title,
            "affected_url": url, "affected_component": fields.get("affected_component"), "affected_port": None,
            "cve_id": None, "fields": fields}


_SECRET_SCANNERS = ("ai-pentest:gitleaks", "ai-pentest:trufflehog")
# "<path>:<line> match=" (gitleaks) / "<path>:<line> raw=" (trufflehog) in the scanner row's evidence.
# shortcut: a path containing a space is not parsed (both rows stay); upgrade if the parsers keep path/line fields.
_SCANNER_LOC = re.compile(r"(?:^|\s)(\S+):(\d+) (?:match|raw)=")


def merge_secret_rows(scanner_rows: List[Dict[str, Any]], ai_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One register row per leaked secret. An AI key that gitleaks / trufflehog also reported at the same
    file:line in this scan is not added again: the scanner row is kept and its evidence gains "AI provider: <name>".
    Returns the AI rows still to add; enriches the matching scanner rows in place."""
    by_loc: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in scanner_rows:
        f = r.get("fields") or {}
        m = _SCANNER_LOC.search(f.get("evidence") or "") if f.get("source") in _SECRET_SCANNERS else None
        if m:
            path = m.group(1).replace("\\", "/")
            by_loc.setdefault((path[2:] if path.startswith("./") else path, m.group(2)), []).append(r)
    out = []
    for r in ai_rows:
        loc = r.pop("secret_location", None)
        hits = [s for (p, ln), rs in by_loc.items() for s in rs
                if loc and ln == str(loc["line"]) and (p == loc["path"] or p.endswith("/" + loc["path"]))]
        if not hits:
            out.append(r)
            continue
        note = f"AI provider: {loc['provider']}"
        for s in hits:
            ev = s["fields"].get("evidence") or ""
            if note not in ev:
                s["fields"]["evidence"] = f"{ev} | {note}"[:4000]
    return out


def sdk_vid_pattern(asset_id: Any) -> str:
    return f"{VID_PREFIX}{int(asset_id)}-SDK-%"


def sdk_finding_rows(asset_id: Any, target: str, item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """UNAPPROVED-AI-SDK for one stored repo item (approval already stamped on it by the ingest)."""
    from .findings import approval_status, rejection_reason
    if item.get("status") == "removed" or item.get("category") in NOT_SDK_CATEGORIES \
            or "repo" not in (item.get("sources") or {}):
        return []
    status = approval_status(item)
    if status in ("approved", "approved_with_conditions"):
        return []
    name = item.get("name") or item["key"]
    where = f" ({item['repo_path']})" if item.get("repo_path") else ""
    state = "rejected" if status == "rejected" else "not reviewed"
    url = target if "://" in (target or "") else None
    return [repo_row(asset_id, target, url, "SDK", item["key"],
                     f"{'Rejected' if status == 'rejected' else 'Unapproved'} AI SDK in code: {name}",
                     "medium" if status == "rejected" else "low", item.get("repo_path"),
                     f"The repository uses {name}{where}; its approval is {state}"
                     f"{f' — reason: {rejection_reason(item)}' if rejection_reason(item) else ''}.",
                     "Review the SDK in AI inventory: approve it (with conditions if needed) or remove it from the code.")]


# ─── the walk ────────────────────────────────────────────────────────────────

def _inside(root_real: str, path: str) -> bool:
    try:
        return os.path.commonpath([root_real, os.path.realpath(path)]) == root_real
    except ValueError:   # different drives
        return False


def _files(root: str) -> Iterable[Tuple[str, str]]:
    """(absolute path, repo-relative path) of every regular file, bounded and symlink-safe."""
    root_real = os.path.realpath(root)
    n = 0
    for d, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for name in sorted(files):
            p = os.path.join(d, name)
            if os.path.islink(p):   # in-tree targets are scanned at their own path; out-of-tree ones are refused
                if not _inside(root_real, p):
                    logger.warning("repo-scan AI: refused symlink leaving the checkout: %s", os.path.relpath(p, root))
                continue
            if not os.path.isfile(p):
                continue
            n += 1
            if n > MAX_FILES:
                logger.warning("repo-scan AI: stopped after %d files (cap); the rest of the repo was not scanned", MAX_FILES)
                return
            yield p, os.path.relpath(p, root).replace(os.sep, "/")


def _read_text(path: str, size: int) -> Optional[str]:
    if size > MAX_TEXT_BYTES:
        return None
    with open(path, "rb") as f:
        b = f.read(MAX_TEXT_BYTES)
    if b"\x00" in b[:8192]:
        return None
    return b.decode("utf-8", errors="replace")


def _add_item(items: Dict[str, Dict[str, Any]], key: str, rel: str, version: Optional[str] = None) -> Dict[str, Any]:
    it = items.setdefault(key, {"key": key, "repo_path": rel, "models": [], "mcp_servers": []})
    if version and not it.get("version"):
        it["version"] = version
    return it


def scan_tree(root: str, catalogue: Optional[Dict[str, Any]] = None, *, asset_id: Any = None, target: str = "",
              url: Optional[str] = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Scan a checked-out repository at `root`. Returns (finding_rows, ai_items); see the module docstring."""
    m = _maps(catalogue)
    items: Dict[str, Dict[str, Any]] = {}
    rows: Dict[str, List[Dict[str, Any]]] = {c: [] for c in _SCAN_CLASSES}
    file_keys: Dict[str, set] = {}          # file -> SDK keys it imports
    refs: List[Tuple[str, str, str]] = []   # (file, model name, provider)
    url = url if url and "://" in url else None

    def add_row(cls: str, row: Dict[str, Any]) -> None:
        if len(rows[cls]) < MAX_ROWS_PER_CLASS:
            rows[cls].append(row)

    for path, rel in _files(root):
        name = rel.rsplit("/", 1)[-1]
        ext = os.path.splitext(name)[1].lower()
        try:
            size = os.path.getsize(path)
            if ext in MODEL_EXT or (ext == ".bin" and re.match(r"(pytorch_model|model)[\w.-]*\.bin$", name)):
                hdr = model_header(path, size)
                _add_item(items, "model-files", rel)["models"].append({"name": name, "size_bytes": size})
                add_row("MODEL", repo_row(asset_id, target, url, "MODEL", rel, f"Model file committed to the repository: {rel}",
                                          "info", rel, f"{name}, {size} bytes" + (f"; header: {hdr}" if hdr else "") + ".",
                                          "Keep model weights out of source control (a model registry or artifact store "
                                          "with access control and integrity checks); verify where the file came from."))
            if ext in PICKLE_EXT:
                _pickle_row(rel, check_pickle(path), asset_id, target, url, add_row)
            text = _read_text(path, size)
            if text is None:
                continue
            eco, deps = ("", []) if name in _LOCKFILES else _manifest_deps(name, text)
            for dep, ver in deps:
                key = {"pip": _pip_key, "npm": _npm_key, "go": _go_key}[eco](dep, m)
                if key:
                    _add_item(items, key, rel, ver)
            for key in _imports(ext, text, m):
                _add_item(items, key, rel)
                file_keys.setdefault(rel, set()).add(key)
            if ext in _MODEL_REF_EXT and name not in _LOCKFILES:
                refs += [(rel, n, p) for n, p in _model_refs(text)]
            if _is_mcp_config(rel):
                servers = _mcp_servers(text)
                if servers:
                    _add_item(items, "mcp-config", rel)["mcp_servers"] += servers
                    _mcp_rows(servers, rel, asset_id, target, url, add_row)
            for line, prov, secret in _ai_keys(text):
                material = f"{rel}|{hashlib.sha256(secret.encode()).hexdigest()}"
                row = repo_row(asset_id, target, url, "KEY", material,
                               f"AI API key in code ({prov}) in {rel}:{line}", "high", rel,
                               f"{prov} API key at {rel}:{line}: {_mask(secret)}",
                               f"Revoke the {prov} key now, move it to a secret store / environment variable, "
                               "and purge it from git history (git filter-repo / BFG).")
                row["secret_location"] = {"path": rel, "line": line, "provider": prov}  # for merge_secret_rows
                add_row("KEY", row)
        except Exception as e:  # noqa: BLE001 - one odd file never stops the scan
            logger.warning("repo-scan AI: %s skipped (%s)", rel, type(e).__name__)
    _attach_models(items, refs, file_keys)
    for it in items.values():
        it["models"] = it["models"][:100]
    out_rows = [r for c in _SCAN_CLASSES for r in rows[c]]
    return out_rows, list(items.values())


def _pickle_row(rel, res, asset_id, target, url, add_row) -> None:
    st = res["status"]
    if st == "dangerous":
        add_row("PICKLE", repo_row(asset_id, target, url, "PICKLE", rel, f"Unsafe pickle file: {rel}", "high", rel,
                                   f"{rel} imports {', '.join(res['dangerous'][:10])} when it is loaded: loading it "
                                   f"(pickle / joblib / torch.load) runs that code.",
                                   "Do not load this file. Replace it with a safe format (safetensors, ONNX, JSON) or load "
                                   "with torch.load(weights_only=True) after verifying its origin; remove it from the repo."))
    elif st in ("unparseable", "too_large", "lfs"):
        why = {"unparseable": "it could not be parsed", "too_large": "it is over the 200 MB scan limit",
               "lfs": "it is stored in Git LFS and its content is not in the checkout"}[st]
        add_row("PICKLE", repo_row(asset_id, target, url, "PICKLE", rel, f"Pickle file not verified: {rel}",
                                   "medium" if st == "unparseable" else "low", rel,
                                   f"{rel} was not verified as safe because {why}"
                                   + (f" ({res['detail']})" if res.get("detail") else "") + ".",
                                   "Verify the file's origin before loading it, or convert it to a safe format "
                                   "(safetensors, ONNX)."))


def _mcp_rows(servers, rel, asset_id, target, url, add_row) -> None:
    from .catalogue import mcp_is_shell
    for s in servers:
        if mcp_is_shell(s):
            add_row("MCP", repo_row(asset_id, target, url, "MCP", f"{rel}|{s['name']}",
                                    f"MCP server with shell or file access in {rel}: {s['name']}", "high", rel,
                                    f"{rel} configures MCP server '{s['name']}' ({s.get('command') or 'remote'}), which "
                                    f"gives the AI client a shell or the file system of whoever opens the repo.",
                                    "Remove the server from the committed config, or limit it to a sandbox directory / "
                                    "read-only tools and require confirmation for every call."))


def _attach_models(items: Dict[str, Dict[str, Any]], refs: List[Tuple[str, str, str]],
                   file_keys: Dict[str, set]) -> None:
    """Hard-coded model names onto the SDK items they belong to: the file's own imports of that provider first,
    then any SDK of that provider in the repo, then a generic LLM framework in the repo. Otherwise dropped."""
    seen = set()
    for rel, name, prov in refs:
        prov_keys = _PROVIDER_KEYS.get(prov, set())
        local = (file_keys.get(rel) or set()) & (prov_keys | _FRAMEWORK_KEYS)
        targets = local or (set(items) & prov_keys) or (set(items) & _FRAMEWORK_KEYS)
        for k in sorted(targets):
            if (k, name) not in seen:
                seen.add((k, name))
                items[k]["models"].append({"name": name, "root_label": "code reference"})


# ─── after the caller's commit ───────────────────────────────────────────────

def ingest_repo_sink(db, tenant_id: int, asset_id: int, sink: Optional[Dict[str, Any]]) -> None:
    """The caller (holds db, already wrote + committed the scan's rows) stores the AI items on the repo asset,
    closes scan findings the repo no longer has, then syncs the approval-dependent SDK findings. Skipped when
    the AI scan did not run (no checkout, tenant switch off). Never raises."""
    if not sink or "ai_items" not in sink:
        return
    from grc.models import ITAsset
    from .findings import close_stale_ai_findings
    from .service import ingest_ai_items, sync_after_commit
    asset = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tenant_id).first()
    if asset is None:
        return
    try:
        ingest_ai_items(db, asset, sink["ai_items"], "repo")
        db.commit()
    except Exception:  # noqa: BLE001 - the scan's own findings are already committed
        db.rollback()
        logger.warning("repo-scan AI: ingest failed for asset %s", asset_id, exc_info=True)
        return
    try:
        close_stale_ai_findings(db, tenant_id, asset_id, set(sink.get("ai_vids") or ()),
                                patterns=[f"{VID_PREFIX}{int(asset_id)}-{c}-%" for c in _SCAN_CLASSES], sources=(SOURCE,))
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("repo-scan AI: closing stale findings failed for asset %s", asset_id, exc_info=True)
    sync_after_commit(db, [asset])
