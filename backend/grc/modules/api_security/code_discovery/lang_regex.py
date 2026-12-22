"""Routes registered by calls, read line by line: Node Express, Go (net/http, gorilla/mux, gin, echo, chi),
PHP Laravel (routes/*.php) and ASP.NET Core minimal APIs (MapGet / MapGroup).

Prefixes: router groups in the same file (gin/echo Group, gorilla PathPrefix().Subrouter(), MapGroup, Laravel
prefix()/group() blocks), Express app.use('/p', router) in the same file or through require/import of a repo file,
routes/api.php = /api (Laravel's default). Auth: middleware / guard names on the route or its group.
shortcut: chi's nested r.Route("/x", func...) blocks and Express mounts more than one file deep are not followed."""
from __future__ import annotations

import posixpath
import re
from typing import Dict, List, Tuple

from .extract import AUTH_NAME, join, line_of, route, statement, strings

_ID = re.compile(r"[A-Za-z_$][\w$.]*")
_NOT_MW = {"req", "res", "next", "async", "function", "ctx", "c", "w", "r", "e", "err", "return", "await", "new",
           "handler", "require", "true", "false", "null"}


def _auth_names(args: str) -> str | None:
    hits = [t for t in _ID.findall(re.sub(r"(['\"`]).*?\1", "", args)) if t not in _NOT_MW and AUTH_NAME.search(t)]
    return ", ".join(dict.fromkeys(hits)) or None


# ── Express ───────────────────────────────────────────────────────────────────────────────────

_EXP_RECV = re.compile(r"(?:const|let|var)\s+(\w+)\s*=\s*(?:express\s*\(\s*\)|(?:express\.)?Router\s*\(|"
                       r"require\(\s*['\"]express['\"]\s*\)\s*(?:\.Router)?\s*\()")
_EXP_IMPORT = re.compile(r"(?:const|let|var)\s+(\w+)\s*=\s*require\(\s*['\"](\.[^'\"]+)['\"]\s*\)|"
                         r"import\s+(\w+)\s+from\s+['\"](\.[^'\"]+)['\"]")


def _resolve_js(files, cur: str, spec: str) -> str | None:
    base = posixpath.normpath(posixpath.join(posixpath.dirname(cur), spec))
    for c in (base, base + ".js", base + ".ts", base + "/index.js", base + "/index.ts", base + ".mjs", base + ".cjs"):
        if c in files:
            return c
    return None


def _express(files: Dict[str, str]) -> Tuple[List[dict], set]:
    js = {rel: t for rel, t in files.items() if rel.endswith((".js", ".ts", ".mjs", ".cjs")) and "express" in t}
    file_prefix: Dict[str, str] = {}
    var_prefix: Dict[Tuple[str, str], str] = {}
    recv = {rel: set(_EXP_RECV.findall(t)) or {"app", "router"} for rel, t in js.items()}
    for rel, t in js.items():           # mounts: X.use('/p', [mw,] child)
        imports = {(m[0] or m[2]): (m[1] or m[3]) for m in _EXP_IMPORT.findall(t)}
        for m in re.finditer(r"\b(\w+)\.use\(\s*(['\"`])([^'\"`]+)\2\s*,", t):
            if m.group(1) not in recv[rel]:
                continue
            args = statement(t, m.end() - 1)
            child = (re.findall(r"require\(\s*['\"](\.[^'\"]+)['\"]\s*\)", args) or [None])[-1]
            ids = [i for i in _ID.findall(re.sub(r"(['\"`]).*?\1", "", args)) if i not in _NOT_MW]
            if child:
                hit = _resolve_js(files, rel, child)
            elif ids and ids[-1] in imports:
                hit = _resolve_js(files, rel, imports[ids[-1]])
            elif ids and ids[-1] in recv[rel]:
                var_prefix[(rel, ids[-1])] = m.group(3)
                continue
            else:
                hit = None
            if hit and hit not in file_prefix:
                file_prefix[hit] = m.group(3)
    out = []
    for rel, t in js.items():
        names = "|".join(map(re.escape, recv[rel]))
        file_auth = None
        events = sorted(
            [(m.start(), "use", m) for m in re.finditer(rf"\b({names})\.use\(\s*(?!['\"`])", t)] +
            [(m.start(), "route", m) for m in re.finditer(
                rf"\b({names})\.(get|post|put|delete|patch|all|options|head)\(\s*(['\"`])([^'\"`]+)\3", t)] +
            [(m.start(), "chain", m) for m in re.finditer(rf"\b({names})\.route\(\s*(['\"`])([^'\"`]+)\2\s*\)", t)],
            key=lambda e: e[0])
        for pos, kind, m in events:
            if kind == "use":       # router.use(auth): every later route in this file passes it
                file_auth = _auth_names(statement(t, m.end() - 1)) or file_auth
                continue
            var = m.group(1)
            pre = join(file_prefix.get(rel, ""), var_prefix.get((rel, var), ""))
            if kind == "route":
                args = statement(t, m.end(4) + 1)
                out.append(route("ANY" if m.group(2) == "all" else m.group(2), join(pre, m.group(4)), rel,
                                 line_of(t, pos), "express", auth=_auth_names(args) or file_auth))
            else:
                chain = statement(t, m.start(), 3000)
                nxt = re.search(r"\n[ \t]*(?![.\s)])", chain)     # no semicolons: stop at the next statement
                chain = chain[:nxt.start()] if nxt else chain
                for v in re.finditer(r"\)\s*\.(get|post|put|delete|patch|all)\s*\(", chain):
                    out.append(route("ANY" if v.group(1) == "all" else v.group(1), join(pre, m.group(3)), rel,
                                     line_of(t, pos), "express",
                                     auth=_auth_names(statement(chain, v.end() - 1)) or file_auth))
    return out, ({"express"} if out else set())


# ── Go ────────────────────────────────────────────────────────────────────────────────────────

_GO_GROUP = re.compile(r"(\w+)\s*:?=\s*(\w+)\.Group\(\s*\"([^\"]*)\"([^\n]*)")
_GO_SUB = re.compile(r"(\w+)\s*:?=\s*(\w+)\.PathPrefix\(\s*\"([^\"]*)\"\s*\)\.Subrouter\(\)")
_GO_USE = re.compile(r"\b(\w+)\.Use\(([^\n]*)")
_GO_GIN = re.compile(r"\b(\w+)\.(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS|Any)\(\s*\"([^\"]*)\"([^\n]*)")
_GO_CHI = re.compile(r"\b(\w+)\.(Get|Post|Put|Delete|Patch|Head|Options)\(\s*\"(/[^\"]*)\"([^\n]*)")
_GO_STD = re.compile(r"\b(\w+)\.(HandleFunc|Handle)\(\s*\"([^\"]+)\"([^\n]*)")


def _go(rel: str, t: str) -> Tuple[List[dict], set]:
    if not re.search(r"net/http|gin-gonic|labstack/echo|go-chi|gorilla/mux|gofiber", t):
        return [], set()
    prefix: Dict[str, str] = {}
    auth: Dict[str, str] = {}
    for m in _GO_GROUP.finditer(t):
        prefix[m.group(1)] = join(prefix.get(m.group(2), ""), m.group(3))
        auth[m.group(1)] = _auth_names(m.group(4)) or auth.get(m.group(2))
    for m in _GO_SUB.finditer(t):
        prefix[m.group(1)] = join(prefix.get(m.group(2), ""), m.group(3))
    for m in _GO_USE.finditer(t):
        auth[m.group(1)] = _auth_names(m.group(2)) or auth.get(m.group(1))
    fw = "gin" if "gin-gonic" in t else "echo" if "labstack/echo" in t else "fiber" if "gofiber" in t else "go"
    out = []
    for m in _GO_GIN.finditer(t):
        out.append(route("ANY" if m.group(2) == "Any" else m.group(2), join(prefix.get(m.group(1), ""), m.group(3)),
                         rel, line_of(t, m.start()), fw, auth=_auth_names(m.group(4)) or auth.get(m.group(1))))
    for m in _GO_CHI.finditer(t):
        if m.group(1) in ("http", "client", "resty") or "go-chi" not in t and "gofiber" not in t:
            continue        # http.Get(...) is a call out, not a route
        out.append(route(m.group(2), join(prefix.get(m.group(1), ""), m.group(3)), rel, line_of(t, m.start()),
                         "chi" if "go-chi" in t else fw, auth=_auth_names(m.group(4)) or auth.get(m.group(1))))
    for m in _GO_STD.finditer(t):
        pat, rest = m.group(3), m.group(4)
        verb, _, path = pat.partition(" ") if " " in pat else ("", "", pat)   # Go 1.22 "GET /x/{id}"
        meths = re.findall(r"\"([A-Z]+)\"", rest.split(".Methods(", 1)[1]) if ".Methods(" in rest else []
        for v in meths or [verb or "ANY"]:
            out.append(route(v, join(prefix.get(m.group(1), ""), path), rel, line_of(t, m.start()),
                             "gorilla-mux" if "gorilla/mux" in t else "net/http",
                             auth=_auth_names(rest) or auth.get(m.group(1))))
    return out, {r["framework"] for r in out}


# ── Laravel ───────────────────────────────────────────────────────────────────────────────────

_LV_ROUTE = re.compile(r"Route::(get|post|put|patch|delete|options|any)\(\s*['\"]([^'\"]*)['\"]")
_LV_MATCH = re.compile(r"Route::match\(\s*\[([^\]]*)\]\s*,\s*['\"]([^'\"]*)['\"]")
_LV_RES = re.compile(r"Route::(apiResource|resource)\(\s*['\"]([^'\"]+)['\"]")
_LV_GROUP = re.compile(r"Route::(?:prefix|middleware|group|controller|name|domain)\b")
_LV_RES_OPS = [("GET", ""), ("POST", ""), ("GET", "{id}"), ("PUT", "{id}"), ("PATCH", "{id}"), ("DELETE", "{id}")]


def _lv_mw(s: str) -> str | None:
    m = re.search(r"middleware\(\s*(\[[^\]]*\]|['\"][^'\"]*['\"])", s) or \
        re.search(r"['\"]middleware['\"]\s*=>\s*(\[[^\]]*\]|['\"][^'\"]*['\"])", s)
    hits = [x for x in strings(m.group(1))] if m else []
    hits = [h for h in hits if AUTH_NAME.search(h) or h.startswith("can:")]
    return ", ".join(hits) or None


def _laravel(rel: str, t: str) -> Tuple[List[dict], set]:
    if "Route::" not in t:
        return [], set()
    base = "/api" if rel.endswith("routes/api.php") else ""
    stack: List[Tuple[int, str, str | None]] = []      # (brace depth inside the group, prefix, auth)
    depth, out, chain = 0, [], ""
    for no, line in enumerate(t.splitlines(), 1):
        while stack and depth < stack[-1][0]:
            stack.pop()
        pre = join(base, *[s[1] for s in stack])
        mw = next((s[2] for s in reversed(stack) if s[2]), None)
        chain = line if "Route::" in line else chain + line   # a Route::prefix()->middleware()->group( chain
        if _LV_GROUP.search(chain) and "group(" in line and "function" in line:
            p = re.search(r"prefix\(\s*['\"]([^'\"]*)['\"]", chain) or re.search(r"['\"]prefix['\"]\s*=>\s*['\"]([^'\"]*)['\"]", chain)
            stack.append((depth + 1, p.group(1) if p else "", _lv_mw(chain) or mw))
        for m in _LV_ROUTE.finditer(line):
            out.append(route(m.group(1), join(pre, m.group(2)), rel, no, "laravel", auth=_lv_mw(line) or mw))
        for m in _LV_MATCH.finditer(line):
            for v in strings(m.group(1)):
                out.append(route(v, join(pre, m.group(2)), rel, no, "laravel", auth=_lv_mw(line) or mw))
        for m in _LV_RES.finditer(line):
            for v, tail in _LV_RES_OPS:
                out.append(route(v, join(pre, m.group(2), tail), rel, no, "laravel", auth=_lv_mw(line) or mw))
        code = re.sub(r"(['\"]).*?\1", "", line)
        depth += code.count("{") - code.count("}")
    return out, ({"laravel"} if out else set())


# ── ASP.NET Core minimal APIs ─────────────────────────────────────────────────────────────────

_MIN_GROUP = re.compile(r"(?:var\s+)?(\w+)\s*=\s*(\w+)\.MapGroup\(\s*\"([^\"]*)\"\s*\)")
_MIN_MAP = re.compile(r"\b(\w+)\.Map(Get|Post|Put|Delete|Patch)\(\s*\"([^\"]*)\"")
_MIN_METHODS = re.compile(r"\b(\w+)\.MapMethods\(\s*\"([^\"]*)\"\s*,\s*new\s*(?:\[\])?\s*(?:string\s*\[\])?\s*\{([^}]*)\}")


def _min_auth(stmt: str) -> str | None:
    m = re.search(r"\.RequireAuthorization\(([^)]*)\)", stmt)
    if m:
        return f"RequireAuthorization({m.group(1)})"
    return "AllowAnonymous" if ".AllowAnonymous()" in stmt else None


def _minimal(rel: str, t: str) -> Tuple[List[dict], set]:
    if ".Map" not in t:
        return [], set()
    prefix, gauth = {}, {}
    for m in _MIN_GROUP.finditer(t):
        prefix[m.group(1)] = join(prefix.get(m.group(2), ""), m.group(3))
        gauth[m.group(1)] = _min_auth(t[m.start():t.find(";", m.start())]) or gauth.get(m.group(2))
    for m in re.finditer(r"\b(\w+)\.RequireAuthorization\(([^)]*)\)\s*;", t):   # group.RequireAuthorization();
        if m.group(1) in prefix:
            gauth[m.group(1)] = f"RequireAuthorization({m.group(2)})"
    out = []
    for m in _MIN_MAP.finditer(t):
        stmt = t[m.start():t.find(";", m.start()) if ";" in t[m.start():] else len(t)]
        out.append(route(m.group(2), join(prefix.get(m.group(1), ""), m.group(3)), rel, line_of(t, m.start()),
                         "aspnet-minimal", auth=_min_auth(stmt) or gauth.get(m.group(1))))
    for m in _MIN_METHODS.finditer(t):
        for v in strings(m.group(3)):
            out.append(route(v, join(prefix.get(m.group(1), ""), m.group(2)), rel, line_of(t, m.start()),
                             "aspnet-minimal", auth=gauth.get(m.group(1))))
    return out, ({"aspnet-minimal"} if out else set())


def extract(files: Dict[str, str], configs: Dict[str, str]) -> Tuple[List[dict], set]:
    out, fw = _express(files)
    for rel, t in files.items():
        fn = _go if rel.endswith(".go") else _laravel if rel.endswith(".php") else _minimal if rel.endswith(".cs") else None
        if fn is None:
            continue
        r, f = fn(rel, t)
        out += r
        fw |= f
    return out, fw
