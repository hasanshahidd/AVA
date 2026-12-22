"""Routes declared with annotations / attributes / decorators on classes and methods:
Java + Kotlin (Spring MVC/WebFlux, JAX-RS), C# (ASP.NET Core controllers), TypeScript (NestJS).

Each annotated declaration is read as one block: its annotations plus the declaration up to its "{" / ";" / "=>".
A class block sets the prefix and the default auth for the methods after it (until the next class)."""
from __future__ import annotations

import re
from typing import Dict, List, Tuple

from .extract import join, route, strings

# @Name or @a.b.Name with one level of nested parentheses in its arguments
_ANN = re.compile(r"""@([\w.]+)\s*(\((?:[^()"']|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:[^()"']|"[^"]*"|'[^']*')*\))*\))?""")
_CS_ATTR_BLOCK = re.compile(r"\[\s*([A-Za-z_][^\[\]]*(?:\[[^\]]*\][^\[\]]*)*)\]")
_CS_ATTR = re.compile(r"""([A-Za-z_][\w.]*)\s*(\((?:[^()"]|"(?:\\.|[^"\\])*")*\))?""")
_CLASS = re.compile(r"\b(class|interface|record|object)\s+([A-Za-z_]\w*)")
_NAME = re.compile(r"([A-Za-z_]\w*)\s*[(<]")

SPRING = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "DeleteMapping": "DELETE",
          "PatchMapping": "PATCH", "RequestMapping": None}
JAXRS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
NEST = {"Get": "GET", "Post": "POST", "Put": "PUT", "Delete": "DELETE", "Patch": "PATCH", "All": "ANY",
        "Head": "HEAD", "Options": "OPTIONS"}
ASPNET = {"HttpGet": "GET", "HttpPost": "POST", "HttpPut": "PUT", "HttpDelete": "DELETE", "HttpPatch": "PATCH",
          "HttpHead": "HEAD", "HttpOptions": "OPTIONS"}
JAVA_AUTH = {"PreAuthorize", "PostAuthorize", "Secured", "RolesAllowed", "PermitAll", "DenyAll"}
CS_AUTH = {"Authorize", "AllowAnonymous"}
NEST_AUTH = {"UseGuards", "Roles", "Public", "Auth", "ApiBearerAuth", "ApiSecurity"}
ANONYMOUS = {"PermitAll", "AllowAnonymous", "Public"}
_JAVA_PARAM = re.compile(r"@(PathVariable|RequestParam|RequestHeader|RequestBody|CookieValue|PathParam|QueryParam|"
                         r"HeaderParam|CookieParam|FormParam|MatrixParam|BeanParam)\b(\s*\([^)]*\))?\s+(?:final\s+)?"
                         r"(?:@\w+(?:\([^)]*\))?\s+)*[\w<>\[\],.?\s]*?\b(\w+)\s*(?=[,)])")
_NEST_PARAM = re.compile(r"@(Param|Query|Body|Headers)\s*\(([^)]*)\)\s*(\w+)")
_CS_PARAM = re.compile(r"\[(FromQuery|FromRoute|FromBody|FromHeader|FromForm)\b([^\]]*)\]\s*[\w<>\[\],.?]+\s+(\w+)")
_IN = {"PathVariable": "path", "PathParam": "path", "RequestParam": "query", "QueryParam": "query",
       "RequestHeader": "header", "HeaderParam": "header", "RequestBody": "body", "CookieValue": "cookie",
       "CookieParam": "cookie", "FormParam": "form", "MatrixParam": "matrix", "BeanParam": "body", "Param": "path",
       "Query": "query", "Body": "body", "Headers": "header", "FromQuery": "query", "FromRoute": "path",
       "FromBody": "body", "FromHeader": "header", "FromForm": "form"}


def _block_end(text: str, i: int) -> int:
    """End of an annotated declaration: the first "{", ";" or "=>" outside parentheses, brackets and strings."""
    depth, q, n = 0, None, min(len(text), i + 4000)
    while i < n:
        c = text[i]
        if q:
            if c == "\\":
                i += 1
            elif c == q:
                q = None
        elif c in "\"'":
            q = c
        elif c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif depth <= 0 and (c in "{;" or text.startswith("=>", i)):
            return i
        i += 1
    return n


def _blocks(text: str, cs: bool):
    """(offset, annotations [(name, args)], declaration without annotations, raw block) per annotated declaration."""
    starts = re.compile(r"(?m)^[ \t]*(@[A-Za-z]" + (r"|\[[A-Za-z]" if cs else "") + ")")
    pos = 0
    while True:
        m = starts.search(text, pos)
        if not m:
            return
        begin = m.start(1)
        end = _block_end(text, begin)
        block = text[begin:end]
        if cs:
            anns = [(a.group(1).rsplit(".", 1)[-1], a.group(2) or "") for b in _CS_ATTR_BLOCK.finditer(block)
                    for a in _CS_ATTR.finditer(b.group(1)) if not a.group(1)[0].isdigit()]
            decl = _CS_ATTR_BLOCK.sub(" ", block)
        else:
            anns = [(a.group(1).rsplit(".", 1)[-1], a.group(2) or "") for a in _ANN.finditer(block)]
            decl = _ANN.sub(" ", block)
        yield begin, anns, decl.strip(), block
        pos = end + 1


def _mapping_paths(args: str) -> List[str]:
    """String paths of a mapping annotation; produces/consumes/headers/params/name values are not paths."""
    a = re.sub(r"\b(produces|consumes|headers|params|name|Name|Order)\s*=\s*(\{[^}]*\}|\"[^\"]*\"|'[^']*')", "", args or "")
    return strings(a) or [""]


def _auth(anns, names) -> str | None:
    hits = [f"{n}{a.strip()}" for n, a in anns if n in names]
    return ", ".join(hits) if hits else None


def _params(decl: str, ext: str) -> list:
    out = []
    if ext == ".cs":
        for kind, args, name in _CS_PARAM.findall(decl):
            out.append({"name": (strings(args) or [name])[0], "in": _IN[kind]})
    elif ext == ".ts":
        for kind, args, name in _NEST_PARAM.findall(decl):
            out.append({"name": (strings(args) or [name if kind != "Body" else "body"])[0], "in": _IN[kind]})
    else:
        for kind, args, name in _JAVA_PARAM.findall(decl):
            out.append({"name": "body" if _IN[kind] == "body" else (strings(args) or [name])[0], "in": _IN[kind]})
    return out


def _file_routes(rel: str, text: str, ext: str, ctx: dict) -> Tuple[List[dict], set]:
    cs, ts = ext == ".cs", ext == ".ts"
    if ts and "@nestjs" not in text:
        return [], set()
    if not cs and not ts and not re.search(r"@(RestController|Controller|RequestMapping|Path)\b|javax\.ws\.rs|jakarta\.ws\.rs", text):
        return [], set()
    if cs and not re.search(r"\[(ApiController|Route|Http(Get|Post|Put|Delete|Patch))\b|:\s*(Controller|ControllerBase)\b", text):
        return [], set()
    out, fw = [], set()
    prefix, cls_auth, cls_name = "", None, ""
    for off, anns, decl, block in _blocks(text, cs):
        names = {n for n, _ in anns}
        c, paren = _CLASS.search(decl), decl.find("(")
        if c and (paren == -1 or c.start() < paren):
            cls_name = c.group(2)
            if cs:
                r = next((a for n, a in anns if n == "Route"), None)
                prefix = (strings(r) or [""])[0] if r is not None else ""
                prefix = prefix.replace("[controller]", re.sub(r"Controller$", "", cls_name))
                cls_auth = _auth(anns, CS_AUTH)
            elif ts:
                r = next((a for n, a in anns if n == "Controller"), None)
                prefix = join(ctx.get("nest_prefix", ""), (strings(r) or [""])[0]) if r is not None else ""
                cls_auth = _auth(anns, NEST_AUTH)
            else:
                r = next((a for n, a in anns if n in ("RequestMapping", "Path")), None)
                prefix = join(ctx.get("context_path", ""), _mapping_paths(r)[0] if r is not None else "")
                cls_auth = _auth(anns, JAVA_AUTH)
            continue
        m = _NAME.search(decl)
        meth_name = m.group(1) if m else ""
        line = text.count("\n", 0, off) + 1
        found = []          # (method, path, framework)
        if cs:
            verbs = [(ASPNET[n], a) for n, a in anns if n in ASPNET]
            rt = next((a for n, a in anns if n == "Route"), None)
            av = next((a for n, a in anns if n == "AcceptVerbs"), None)
            if av is not None:
                verbs += [(v.upper(), rt or "") for v in strings(av) if not v.startswith("/")]
            if not verbs and rt is not None:
                verbs = [("ANY", rt)]
            for verb, a in verbs:
                p = (strings(a) or strings(rt or "") or [""])[0].replace("[action]", meth_name)
                full = p[1:] if p.startswith("~/") else p if p.startswith("/") else join(prefix, p)
                found.append((verb, full, "aspnet-core"))
        elif ts:
            for n, a in anns:
                if n in NEST:
                    found.append((NEST[n], join(prefix, (strings(a) or [""])[0]), "nestjs"))
        else:
            for n, a in anns:
                if n in SPRING:
                    meths = re.findall(r"RequestMethod\.(\w+)", a) if SPRING[n] is None else [SPRING[n]]
                    for p in _mapping_paths(a):
                        found += [(mm, join(prefix, p), "spring") for mm in (meths or ["ANY"])]
            jax = [n for n in names if n in JAXRS]
            if jax:
                p = next((a for n, a in anns if n == "Path"), None)
                found += [(v, join(prefix, (strings(p) or [""])[0] if p is not None else ""), "jax-rs") for v in jax]
        if not found:
            continue
        own = _auth(anns, CS_AUTH if cs else NEST_AUTH if ts else JAVA_AUTH)
        auth = own or cls_auth
        params = _params(block, ext)
        for verb, path, f in found:
            out.append(route(verb, path, rel, line, f, auth=auth, params=params))
            fw.add(f)
    return out, fw


def extract(files: Dict[str, str], configs: Dict[str, str]) -> Tuple[List[dict], set]:
    ctx = {}
    context = {}    # module folder -> Spring context path (part of every URL that module serves)
    for rel, text in configs.items():
        m = re.search(r"server\.(?:servlet\.)?context-path\s*[=:]\s*([/\w.-]+)", text) or \
            re.search(r"(?ms)^server:\s*\n(?:\s+.*\n)*?\s+context-path:\s*([/\w.-]+)", text)
        if m:
            context[rel.split("src/main/", 1)[0] if "src/main/" in rel else ""] = m.group(1)
    for rel, text in files.items():  # NestJS: app.setGlobalPrefix('api') in main.ts
        m = rel.endswith(".ts") and re.search(r"setGlobalPrefix\(\s*['\"`]([^'\"`]+)", text)
        if m:
            ctx["nest_prefix"] = m.group(1)
            break
    out, fw = [], set()
    for rel, text in files.items():
        ext = "." + rel.rsplit(".", 1)[-1].lower()
        if ext not in (".java", ".kt", ".cs", ".ts"):
            continue
        mod = max((k for k in context if rel.startswith(k)), key=len, default=None)
        ctx["context_path"] = context[mod] if mod is not None else ""
        r, f = _file_routes(rel, text, ".java" if ext == ".kt" else ext, ctx)
        out += r
        fw |= f
    return out, fw
