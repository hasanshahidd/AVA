"""Read a checked-out repository: the API routes its code DEFINES, the APIs it CALLS, and the API spec files it
carries. Pure and static: nothing from the repo is imported, executed or fetched; files are read as text through
the AI-in-code scan's bounded, symlink-safe walk (ai_inventory.repo_scan._files / _read_text).

Why our own static parsing and not a tool: Python's ast for Python, and line/annotation regexes for the other
stacks, need nothing installed and run inside the backend. The repo scanner's semgrep rules (/opt/semgrep-rules)
have no route-listing rules and carry the Semgrep Rules License (not open source), and semgrep only runs in the
scan image. shortcut: regex parsing misses routes built at run time (loops, string variables, reflection) and
cross-file prefixes beyond the ones handled per framework; an AST per language is the upgrade if banks need it.

extract(root) -> (result, spec_texts). result is JSON-safe and holds no secret value:
  routes   [{method, path, params:[{name, in}], auth, file, line, framework}]
  outbound [{url, host, client, kind, file, line, issues:[...], secret_present, secret_line}]
  unsafe   [{issue: "tls-verify-off", file, line, detail}]
  specs    [{file, format, title, version, base_urls, operations, error}]
  frameworks, app_names, files_read, truncated
spec_texts {file: text}, only for adding a committed spec to the catalogue; never stored.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Dict, List, Tuple

from grc.modules.ai_inventory.repo_scan import _files, _read_text

from ..spec_parser import SpecError, parse_spec

logger = logging.getLogger(__name__)

MAX_LINE = 1000
MAX_ROUTES = 5000
MAX_OUTBOUND = 1000
MAX_SPEC_OPS = 2000
# code that is not the product: tests, fixtures, vendored and built copies
_NOT_PRODUCT = re.compile(r"(^|/)(tests?|__tests__|testing|test_?data|fixtures?|mocks?|e2e|vendor|third_party|"
                          r"node_modules|dist|build|target|out|bin|obj|\.venv|venv|site-packages|examples?|samples?)/"
                          r"|(^|/)src/test/|[._-](test|spec)\.[jt]sx?$|_test\.(go|py)$|(^|/)test_[^/]*\.py$|Tests?\.(cs|java|kt)$",
                          re.I)
_SPEC_NAME = re.compile(r"(^|/)[^/]*(openapi|swagger|api-?docs?)[^/]*\.(ya?ml|json)$|\.postman_collection\.json$|"
                        r"\.(graphqls?|gql)$", re.I)
_SPEC_HEAD = re.compile(r"""^\s*["']?(openapi|swagger)["']?\s*:""", re.M)
CODE_EXT = {".java", ".kt", ".cs", ".ts", ".js", ".mjs", ".cjs", ".py", ".go", ".php"}
CONFIG_NAME = re.compile(r"(^|/)(application[\w-]*\.(properties|ya?ml)|appsettings[\w.-]*\.json|bootstrap[\w-]*\.ya?ml|"
                         r"config[\w-]*\.(ya?ml|json|properties)|settings[\w-]*\.(ya?ml|json))$", re.I)

# middleware / decorator / guard names that say "this route checks the caller" ("auth" but not "author")
AUTH_NAME = re.compile(r"auth(?!or)|jwt|token|passport|login|guard|protect|verify|permission|role|secur|oauth|"
                       r"bearer|api_?key|scope|acl|sanctum|admin_required|current_?user|logged_?in", re.I)


# ── paths ─────────────────────────────────────────────────────────────────────────────────────

_PARAM = re.compile(r"\{\s*\*?([A-Za-z_][\w]*)[^}]*\}|<(?:[^:>]+:)?([A-Za-z_]\w*)>|(?<=/):([A-Za-z_]\w*)\??|"
                    r"(?<=/)\*([A-Za-z_]\w*)|\(\?P<([A-Za-z_]\w*)>[^)]*\)")


def join(*parts: str) -> str:
    """URL path from pieces: one slash between, leading slash, no trailing slash (root stays "/")."""
    segs = [s for p in parts if p for s in str(p).replace("\\", "/").split("/") if s]
    return "/" + "/".join(segs)


def path_params(path: str) -> List[str]:
    return [next(g for g in m.groups() if g) for m in _PARAM.finditer(path or "")]


def to_template(path: str) -> str:
    """Every framework's placeholder ({id:int}, <int:id>, :id, *rest, (?P<id>..), {id?}) as {name}; regex anchors gone."""
    p = (path or "").strip().lstrip("^").rstrip("$")
    p = _PARAM.sub(lambda m: "{" + next(g for g in m.groups() if g) + "}", p)
    return join(p)


def key(path: str) -> str:
    """Comparison key: placeholders anonymous, case kept (paths are case-sensitive)."""
    return re.sub(r"\{[^}]*\}", "{}", to_template(path))


def route(method: str, path: str, file: str, line: int, framework: str, *, auth=None, params=None) -> dict:
    path = to_template(path)
    ps = list(params or [])
    names = {p["name"] for p in ps}
    ps = [{"name": n, "in": "path"} for n in path_params(path) if n not in names] + ps
    return {"method": (method or "ANY").upper(), "path": path, "params": ps[:30], "auth": (auth or None) and str(auth)[:160],
            "file": file, "line": int(line), "framework": framework}


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


_STR = re.compile(r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)""")


def strings(s: str) -> List[str]:
    return [m.group(1)[1:-1] for m in _STR.finditer(s or "")]


def statement(text: str, start: int, limit: int = 1500) -> str:
    """From `start` ("(" of a call, or a "," inside one) to that call's closing ")" or the first ";" outside
    brackets; strings skipped."""
    opened = text[start:start + 1] == "("
    depth, i, end, q = 0, start, min(len(text), start + limit), None
    while i < end:
        c = text[i]
        if q:
            if c == "\\":
                i += 1
            elif c == q:
                q = None
        elif c in "\"'`":
            q = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth < 0 or (opened and depth == 0):
                return text[start:i + 1]
        elif c == ";" and depth <= 0:
            return text[start:i]
        i += 1
    return text[start:end]


# ── specs committed to the repo ───────────────────────────────────────────────────────────────

def _spec(rel: str, text: str) -> dict | None:
    if not (_SPEC_NAME.search(rel) or (rel.lower().endswith((".yaml", ".yml", ".json")) and _SPEC_HEAD.search(text[:4000]))):
        return None
    try:
        p = parse_spec(text, rel)
    except SpecError as e:   # named or shaped like a spec but unreadable: say so, never guess its operations
        return {"file": rel, "format": None, "error": str(e)[:200], "operations": [], "base_urls": []}
    return {"file": rel, "format": p["format"], "title": p["title"], "version": p["version"],
            "base_urls": p["base_urls"][:5], "operations": p["operations"][:MAX_SPEC_OPS], "error": None}


# ── the walk ──────────────────────────────────────────────────────────────────────────────────

def extract(root: str) -> Tuple[dict, Dict[str, str]]:
    from . import lang_annotations, lang_python, lang_regex, outbound
    files: Dict[str, str] = {}
    specs, spec_texts, configs = [], {}, {}
    n = 0
    for path, rel in _files(root):
        ext = os.path.splitext(rel)[1].lower()
        is_cfg = bool(CONFIG_NAME.search(rel))
        if ext not in CODE_EXT and ext not in (".yaml", ".yml", ".json", ".graphql", ".graphqls", ".gql", ".properties"):
            continue
        try:
            text = _read_text(path, os.path.getsize(path))
        except OSError:
            continue
        if text is None:
            continue
        # untrusted input: blank out minified / crafted long lines (keeps line numbers) so no regex goes quadratic,
        # and drop NUL bytes Postgres text columns refuse
        text = "\n".join("" if len(x) > MAX_LINE else x for x in text.replace("\x00", "").split("\n"))
        n += 1
        if ext not in CODE_EXT:
            if not re.search(r"(^|/)(node_modules|vendor|dist|build|target)/|(^|/)(tests?|fixtures?)/", rel, re.I):
                s = _spec(rel, text)
                if s:
                    specs.append(s)
                    if not s["error"]:
                        spec_texts[rel] = text
                    continue
            if is_cfg and not _NOT_PRODUCT.search(rel):
                configs[rel] = text
            continue
        if not _NOT_PRODUCT.search(rel):
            files[rel] = text
    routes: List[dict] = []
    frameworks: set = set()
    for mod in (lang_annotations, lang_python, lang_regex):
        try:
            r, fw = mod.extract(files, configs)
        except Exception as e:  # noqa: BLE001 - one parser failing never loses the others' routes
            logger.warning("api-from-code: %s failed (%s)", mod.__name__, type(e).__name__)
            continue
        routes += r
        frameworks |= fw
    seen, uniq = set(), []
    for r in routes:
        k = (r["method"], r["path"], r["file"], r["line"])
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    out, unsafe = outbound.extract(files, configs)
    result = {"routes": uniq[:MAX_ROUTES], "outbound": out[:MAX_OUTBOUND], "unsafe": unsafe[:MAX_OUTBOUND],
              "specs": specs[:100], "frameworks": sorted(frameworks), "app_names": app_names(configs),
              "files_read": n, "truncated": len(uniq) > MAX_ROUTES or len(out) > MAX_OUTBOUND}
    return result, spec_texts


def app_names(configs: Dict[str, str]) -> List[str]:
    """The service's own name where its config states it (spring.application.name)."""
    names = []
    for rel, text in configs.items():
        m = re.search(r"spring\.application\.name\s*[=:]\s*([\w.-]+)", text) or \
            re.search(r"(?ms)^spring:\s*\n(?:\s+.*\n)*?\s+application:\s*\n\s+name:\s*([\w.-]+)", text)
        if m:
            names.append(m.group(1))
    return sorted(set(names))[:10]
