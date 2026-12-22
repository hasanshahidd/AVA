"""Read an API description file into one shape the catalogue and the API scan lane use.

Accepted: OpenAPI 3.x / Swagger 2.0 (JSON or YAML), Postman collection v2.x (JSON), GraphQL SDL.
Postman is turned into a small OpenAPI 3 document (paths, methods, query parameters) so every scanner
reads one format. Pure, no network: a spec that points at other files ($ref to a URL or file) is
refused, because the scanners would then fetch hosts that are not the catalogue entry.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import yaml

MAX_SPEC_BYTES = 10 * 1024 * 1024
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
SAFE_METHODS = ("get", "head", "options")     # read-only: the only methods used on a production API


class SpecError(ValueError):
    """The file is not a spec we can read; the message is shown to the user as-is."""


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses aliases: a few KB of nested *refs ("billion laughs") expands to gigabytes."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise SpecError("YAML anchors/aliases (&name / *name) are not accepted in a spec file.")
        return super().compose_node(parent, index)


def parse_spec(text: str, filename: str = "") -> dict:
    """{format, title, version, base_urls, operations:[{method,path}], auth_types, document}.
    `document` is the OpenAPI dict (also for Postman) or the GraphQL SDL text."""
    if not text or not text.strip():
        raise SpecError("The file is empty.")
    if len(text.encode("utf-8", "replace")) > MAX_SPEC_BYTES:
        raise SpecError("The file is larger than 10 MB.")
    name = (filename or "").lower()
    if name.endswith((".graphql", ".graphqls", ".gql", ".sdl")) or _looks_like_sdl(text):
        return _parse_graphql(text)
    try:
        doc = json.loads(text) if text.lstrip().startswith(("{", "[")) else yaml.load(text, Loader=_NoAliasLoader)  # noqa: S506 - SafeLoader subclass
    except (ValueError, yaml.YAMLError) as e:
        raise SpecError(f"The file is not valid JSON or YAML ({str(e)[:120]}).") from None
    if not isinstance(doc, dict):
        raise SpecError("The file is not an API description (no top-level object).")
    if "openapi" in doc or "swagger" in doc:
        return _parse_openapi(doc)
    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    if "item" in doc and ("_postman_id" in info or "getpostman.com" in str(info.get("schema", ""))):
        return _parse_openapi(postman_to_openapi(doc), fmt="postman")
    raise SpecError("Not an OpenAPI/Swagger, Postman or GraphQL file.")


# ── OpenAPI / Swagger ─────────────────────────────────────────────────────────────────────────

def _parse_openapi(doc: dict, fmt: str | None = None) -> dict:
    ext = external_refs(doc)
    if ext:
        raise SpecError(f"The spec points at other files ({ext[0][:80]}). Bundle it into one file and upload that.")
    paths = doc.get("paths")
    if not isinstance(paths, dict):
        raise SpecError("The spec has no paths.")
    ops = [{"method": m.upper(), "path": p}
           for p, item in paths.items() if isinstance(item, dict)
           for m in item if m.lower() in HTTP_METHODS]
    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    return {
        "format": fmt or ("swagger2" if "swagger" in doc else "openapi3"),
        "title": str(info.get("title") or "")[:200],
        "version": str(info.get("version") or "")[:60],
        "base_urls": _base_urls(doc),
        "operations": ops,
        "auth_types": _auth_types(doc),
        "document": doc,
    }


def external_refs(node, out=None) -> list:
    """Every $ref that does not point inside the same document (#/...)."""
    out = [] if out is None else out
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#"):
            out.append(ref)
        for v in node.values():
            external_refs(v, out)
    elif isinstance(node, list):
        for v in node:
            external_refs(v, out)
    return out


def _base_urls(doc: dict) -> list:
    if "swagger" in doc:
        host = doc.get("host")
        if not host:
            return []
        schemes = doc.get("schemes") or ["https"]
        return [f"{s}://{host}{doc.get('basePath') or ''}".rstrip("/") for s in schemes]
    urls = []
    for s in doc.get("servers") or []:
        u = (s or {}).get("url") if isinstance(s, dict) else None
        if isinstance(u, str) and u.startswith(("http://", "https://")) and "{" not in u:
            urls.append(u.rstrip("/"))
    return urls


def _auth_types(doc: dict) -> list:
    schemes = ((doc.get("components") or {}).get("securitySchemes")
               or doc.get("securityDefinitions") or {})
    out = []
    for s in schemes.values() if isinstance(schemes, dict) else []:
        if not isinstance(s, dict):
            continue
        t = (s.get("type") or "").lower()
        label = {"http": (s.get("scheme") or "http").lower(), "apikey": "api-key", "oauth2": "oauth2",
                 "openidconnect": "openid-connect", "basic": "basic"}.get(t, t)
        if label and label not in out:
            out.append(label)
    return out


# Read-only runs leave out every call whose name says it may change data, even a GET (VAmPI's GET /createdb wipes
# its database; GET /logout can revoke the very login the scan uses). Substring, any case, no separator rule, so
# camelCase (doDelete, accountUpdate) is caught too: over-excluding is the safe direction. ONE list for the spec
# cut below AND ffuf's wordlist filter (api_scan_tools_extra).
# The one "looks like an API" vocabulary: where frameworks publish their spec (Swagger/Springdoc/ASP.NET/FastAPI
# defaults; the probe), the words that make a path an API description (ffuf hit severity), and host labels that
# name an API (estate overview). Widening one widens all three.
SPEC_PATHS = ("/openapi.json", "/swagger.json", "/v3/api-docs", "/v2/api-docs", "/swagger/v1/swagger.json",
              "/api-docs", "/openapi.yaml", "/api/openapi.json", "/api/swagger.json")
API_PATH_WORDS = ("swagger", "api-docs", "graphql")
API_HOST_LABEL = re.compile(r"^(api|apis|graphql|gateway|apigw|rest)([-\d]|$)")


CHANGE_WORDS = (
    "create", "reset", "delete", "remove", "drop", "purge", "wipe", "truncate", "destroy", "populate", "seed",
    "logout", "signout", "shutdown", "restart", "reboot", "revoke", "unsubscribe", "cancel",
    "transfer", "pay", "send", "submit", "approve", "reject", "update", "set", "add", "edit", "modify",
    "activate", "enable", "disable", "lock", "block", "register", "confirm", "execute", "run", "trigger",
    "import", "sync", "clear", "flush", "archive", "restore", "assign", "burn")      # burn: DVGA readAndBurn
# (payment, deactivate, unlock: covered by pay, activate, lock as substrings)
ACTION_PARAMS = frozenset({"action", "op", "cmd", "command", "method", "do"})   # ?action=delete style calls
CHANGE_PATTERN = "(?i)(?:" + "|".join(CHANGE_WORDS) + ")"
# a wordlist entry carrying an action parameter (ffuf filter, matched ignoring case): ?action= / &cmd= ...
ACTION_IN_URL_PATTERN = r"[?&;](?:" + "|".join(sorted(ACTION_PARAMS)) + ")="
_CHANGES_DATA = re.compile(CHANGE_PATTERN)


def changes_data(path: str) -> bool:
    return bool(_CHANGES_DATA.search(path or ""))


def _ref(doc: dict, ref: str):
    node = doc
    for part in ref[2:].split("/") if ref.startswith("#/") else []:
        node = node.get(part) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else {}


def params_of(doc: dict, item: dict, op) -> list:
    """The parameters of one operation (path-level + its own), each {"$ref": "#/components/parameters/x"} or
    OpenAPI 2 "#/parameters/x" resolved. The one place parameters are read."""
    out = []
    for prm in list(item.get("parameters") or []) + list((op or {}).get("parameters") or [] if isinstance(op, dict)
                                                          else []):
        if isinstance(prm, dict) and "$ref" in prm:
            prm = _ref(doc, str(prm["$ref"]))
        if isinstance(prm, dict) and prm:
            out.append(prm)
    return out


def _param_names(doc: dict, path: str, item: dict, op) -> set:
    names = {n.lower() for n in re.findall(r"\{([^}/]+)\}", path)}
    return names | {str(p["name"]).lower() for p in params_of(doc, item, op) if p.get("name")}


def read_only_cut(doc: dict) -> tuple[dict, list]:
    """(paths a read-only run may call: GET/HEAD/OPTIONS only, none named for a data change and none with an
    action-style parameter; ["GET /createdb", ...] the safe-method calls left out for that reason)."""
    paths, left = {}, []
    for p, item in (doc.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        kept = {k: v for k, v in item.items() if k.lower() not in HTTP_METHODS}
        for k, v in item.items():
            if k.lower() not in SAFE_METHODS:
                continue
            if changes_data(p) or ACTION_PARAMS & _param_names(doc, p, item, v):
                left.append(f"{k.upper()} {p}")
            else:
                kept[k] = v
        if any(k.lower() in SAFE_METHODS for k in kept):
            paths[p] = kept
    return paths, left


def safe_view(doc: dict, allow_write: bool) -> dict:
    """The spec the scanners get. A production API keeps only read_only_cut, so no scanner even knows the
    write calls (or the GETs named for a data change) exist; a test-environment API keeps everything."""
    if allow_write:
        return doc
    return {**doc, "paths": read_only_cut(doc)[0]}


# ── Postman ───────────────────────────────────────────────────────────────────────────────────

def postman_to_openapi(col: dict) -> dict:
    """Postman v2.x collection → minimal OpenAPI 3 (paths, methods, query params, first server)."""
    paths: dict = {}
    servers: list = []

    def walk(items):
        for it in items or []:
            if not isinstance(it, dict):
                continue
            if "item" in it:
                walk(it["item"])
                continue
            req = it.get("request")
            if isinstance(req, str):
                req = {"method": "GET", "url": req}
            if not isinstance(req, dict):
                continue
            method = str(req.get("method") or "GET").lower()
            raw, path, query = _postman_url(req.get("url"))
            if method not in HTTP_METHODS or not path:
                continue
            origin = _origin(raw)
            if origin and origin not in servers:
                servers.append(origin)
            op = {"summary": str(it.get("name") or "")[:200], "responses": {"default": {"description": "response"}}}
            if query:
                op["parameters"] = [{"name": q, "in": "query", "schema": {"type": "string"}} for q in query]
            paths.setdefault(path, {})[method] = op

    walk(col.get("item"))
    info = col.get("info") or {}
    doc = {"openapi": "3.0.3", "info": {"title": str(info.get("name") or "Postman collection"),
                                        "version": str(info.get("version") or "1")}, "paths": paths}
    if servers:
        doc["servers"] = [{"url": s} for s in servers]
    return doc


_PM_VAR = re.compile(r"\{\{[^}]*\}\}")


def _postman_url(url) -> tuple:
    if isinstance(url, str):
        raw = url
        sp = urlsplit(_PM_VAR.sub("", raw) if "://" in raw else "http://x/" + _PM_VAR.sub("", raw).lstrip("/"))
        query = [q.split("=")[0] for q in sp.query.split("&") if q]
        return raw, _norm_path(sp.path), query
    if not isinstance(url, dict):
        return "", "", []
    raw = str(url.get("raw") or "")
    segs = url.get("path") or []
    path = "/" + "/".join(("{" + s[1:] + "}") if isinstance(s, str) and s.startswith(":") else str(s)
                          for s in segs if s is not None) if isinstance(segs, list) else ""
    if not path and raw:
        return _postman_url(raw)
    query = [str(q.get("key")) for q in url.get("query") or [] if isinstance(q, dict) and q.get("key")]
    return raw, _norm_path(path), query


def _norm_path(path: str) -> str:
    path = re.sub(r"/:([A-Za-z_][\w]*)", r"/{\1}", path or "")
    return ("/" + path.lstrip("/")) if path else ""


def _origin(raw: str) -> str:
    if not raw or "{{" in raw:      # a {{baseUrl}} variable: the host comes from the catalogue entry instead
        return ""
    sp = urlsplit(raw)
    return f"{sp.scheme}://{sp.netloc}" if sp.scheme in ("http", "https") and sp.netloc else ""


# ── GraphQL SDL ───────────────────────────────────────────────────────────────────────────────

_SDL_FIELD = re.compile(r"^\s*([A-Za-z_]\w*)\s*[(:]", re.M)


def _looks_like_sdl(text: str) -> bool:
    head = text.lstrip()[:4000]
    return not head.startswith(("{", "[", "openapi", "swagger")) and bool(
        re.search(r"\btype\s+Query\b|\bschema\s*\{", head))


def _parse_graphql(sdl: str) -> dict:
    # root types by the names schema { ... } declares (DVGA: mutation: Mutations), else the default names
    roots = {"QUERY": "Query", "MUTATION": "Mutation", "SUBSCRIPTION": "Subscription"}
    block = re.search(r"\bschema\s*\{([^}]*)\}", sdl)
    for kind, name in re.findall(r"\b(query|mutation|subscription)\s*:\s*(\w+)", block.group(1) if block else ""):
        roots[kind.upper()] = name
    ops = []
    for kind, name in roots.items():
        for body in re.findall(r"\b(?:extend\s+)?type\s+" + re.escape(name) + r"\b[^{]*\{([^}]*)\}", sdl, re.S):
            ops += [{"method": kind, "path": f} for f in _SDL_FIELD.findall(body)]
    if not ops:
        raise SpecError("The GraphQL schema has no Query, Mutation or Subscription fields.")
    return {"format": "graphql", "title": "", "version": "", "base_urls": [], "operations": ops,
            "auth_types": [], "document": sdl}


def graphql_read_only(sdl: str) -> str:
    return graphql_read_only_cut(sdl)[0]


def _query_fields(body: str) -> list:
    """Top-level field definitions of a type body, arguments spanning lines kept together."""
    fields, cur, depth = [], "", 0
    for ch in body:
        depth += (ch == "(") - (ch == ")")
        if ch == "\n" and depth == 0:
            fields.append(cur)
            cur = ""
        else:
            cur += ch
    return fields + [cur]


def graphql_read_only_cut(sdl: str) -> tuple[str, list]:
    """(the schema without Mutation/Subscription types and their schema{} entries, and without Query fields
    named for a data change or taking an action-style argument, e.g. DVGA's systemDiagnostics(cmd:) or a
    deleteAllPastes query; ["Query.deleteAllPastes", ...] left out). A production GraphQL API is only ever
    sent read queries."""
    # the root write types, by their default names and by the names schema { mutation: X } gives them (DVGA: Mutations)
    roots = {"Mutation", "Subscription"} | set(re.findall(r"\b(?:mutation|subscription)\s*:\s*(\w+)", sdl))
    out = re.sub(r"\b(extend\s+)?type\s+(" + "|".join(sorted(roots)) + r")\b[^{]*\{[^}]*\}", "", sdl, flags=re.S)
    out = re.sub(r"\b(mutation|subscription)\s*:\s*\w+", "", out)   # the schema { ... } entries
    left = []

    def cut_query(m):
        kept = []
        for f in _query_fields(m.group(2)):
            name = re.match(r"\s*(\w+)", f)
            args = {a.lower() for a in re.findall(r"(\w+)\s*:", f.split(")")[0])} if "(" in f else set()
            if name and (changes_data(name.group(1)) or ACTION_PARAMS & args):
                left.append(f"Query.{name.group(1)}")
            else:
                kept.append(f)
        return m.group(1) + "\n".join(kept) + "}"
    out = re.sub(r"(\b(?:extend\s+)?type\s+Query\b[^{]*\{)([^}]*)\}", cut_query, out, flags=re.S)
    return out, left
