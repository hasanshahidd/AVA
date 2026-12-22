"""Python routes from the syntax tree (ast; the code is parsed, never run): FastAPI, Flask (+ Flask-RESTful),
Django urls (path / re_path / url / include) and Django REST framework routers, viewsets and @api_view.

Prefixes: APIRouter(prefix=) / Blueprint(url_prefix=) in the file, plus one mount per router across files
(include_router / register_blueprint / Django include), resolved through the file's imports and chained.
shortcut: a router mounted in two places keeps its first prefix; mounts through variables built at run time are
not followed."""
from __future__ import annotations

import ast
import posixpath
from typing import Dict, List, Optional, Tuple

from .extract import AUTH_NAME, join, path_params, route

FASTAPI_VERBS = {"get", "post", "put", "delete", "patch", "options", "head"}
DRF_ACTIONS = {"list": ("GET", False), "create": ("POST", False), "retrieve": ("GET", True),
               "update": ("PUT", True), "partial_update": ("PATCH", True), "destroy": ("DELETE", True)}
DRF_BASES = {"ModelViewSet": tuple(DRF_ACTIONS), "ReadOnlyModelViewSet": ("list", "retrieve")}
SIMPLE_TYPES = {"str", "int", "float", "bool", "UUID", "date", "datetime", "Optional", "List", "list"}


def _name(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_name(node.value)}.{node.attr}"
    if isinstance(node, ast.Call):
        return _name(node.func)
    return ""


def _const(node) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _kw(call: ast.Call, name: str):
    return next((k.value for k in call.keywords if k.arg == name), None)


def _str_list(node) -> List[str]:
    return [e.value for e in getattr(node, "elts", []) if isinstance(e, ast.Constant) and isinstance(e.value, str)]


def _dep_names(node) -> List[str]:
    """Depends(x) / Security(x) names inside a node (list, default value, Annotated[...])."""
    out = []
    for c in ast.walk(node):
        if isinstance(c, ast.Call) and _name(c.func).rsplit(".", 1)[-1] in ("Depends", "Security") and c.args:
            n = _name(c.args[0])
            out.append(f"Security({n})" if _name(c.func).endswith("Security") else n)
    return out


def _auth_of(names) -> Optional[str]:
    hits = [n for n in names if n and (n.startswith("Security(") or AUTH_NAME.search(n))]
    return ", ".join(dict.fromkeys(hits)) or None


class _File:
    def __init__(self, rel: str, tree: ast.Module):
        self.rel, self.tree = rel, tree
        self.routers: Dict[str, dict] = {}        # var -> {prefix, auth}
        self.imports: Dict[str, Tuple[str, int, Optional[str]]] = {}   # local name -> (module, level, attr)
        self.classes: Dict[str, ast.ClassDef] = {}
        self.funcs: Dict[str, ast.FunctionDef] = {}
        self.django = False


def _scan(f: _File) -> None:
    for node in ast.walk(f.tree):
        if isinstance(node, ast.ClassDef):
            f.classes.setdefault(node.name, node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            f.funcs.setdefault(node.name, node)
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                f.imports[a.asname or a.name] = (node.module or "", node.level, a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                f.imports[a.asname or a.name.split(".")[0]] = (a.name if a.asname else a.name.split(".")[0], 0, None)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            kind = _name(node.value.func).rsplit(".", 1)[-1]
            call = node.value
            if kind in ("APIRouter", "FastAPI"):
                f.routers[node.targets[0].id] = {"prefix": _const(_kw(call, "prefix")) or "", "kind": kind,
                                                 "auth": _auth_of(_dep_names(_kw(call, "dependencies") or ast.List(elts=[])))}
            elif kind in ("Blueprint", "Flask", "Api"):
                f.routers[node.targets[0].id] = {"prefix": _const(_kw(call, "url_prefix") or _kw(call, "prefix")) or "",
                                                 "kind": kind, "auth": None}
            elif kind in ("DefaultRouter", "SimpleRouter"):
                f.routers[node.targets[0].id] = {"prefix": "", "auth": None, "drf": True}


def _resolve(files: Dict[str, "_File"], cur: str, module: str, level: int) -> Optional[str]:
    """Repo file of an imported module (absolute: matched on its path suffix; relative: from the file's folder)."""
    parts = [p for p in module.split(".") if p]
    if level:
        base = posixpath.dirname(cur)
        for _ in range(level - 1):
            base = posixpath.dirname(base)
        cands = [posixpath.join(base, *parts) if parts else base]
    else:
        cands = ["/".join(parts)]
    for c in cands:
        for suffix in (c + ".py", c + "/__init__.py"):
            hit = next((r for r in files if r == suffix or r.endswith("/" + suffix)), None)
            if hit:
                return hit
    return None


def _target_of(files, f: _File, expr) -> Optional[Tuple[str, str]]:
    """(file, router var) a mount expression names: `router`, `users.router`, `users` (module = its router)."""
    if isinstance(expr, ast.Name):
        if expr.id in f.routers:
            return f.rel, expr.id
        imp = f.imports.get(expr.id)
        if imp:
            mod, lvl, attr = imp
            hit = _resolve(files, f.rel, mod, lvl)
            if hit and attr and attr in files[hit].routers:
                return hit, attr
            sub = _resolve(files, f.rel, f"{mod}.{attr}" if attr else mod, lvl)
            if sub:
                return sub, "*"
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        imp = f.imports.get(expr.value.id)
        if imp:
            mod, lvl, attr = imp
            hit = _resolve(files, f.rel, f"{mod}.{attr}" if attr else mod, lvl)
            if hit:
                return hit, expr.attr
    return None


def _mounts(files: Dict[str, _File]) -> Dict[Tuple[str, str], Tuple[Tuple[str, str], str]]:
    """child (file, var|*) -> (parent (file, var), prefix) for include_router / register_blueprint / include()."""
    out = {}
    for f in files.values():
        for node in ast.walk(f.tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            fn = _name(node.func)
            meth = fn.rsplit(".", 1)[-1]
            parent_var = fn.rsplit(".", 1)[0] if "." in fn else "*"
            if meth in ("include_router", "register_blueprint"):
                child = _target_of(files, f, node.args[0])
                prefix = _const(_kw(node, "prefix") or _kw(node, "url_prefix")) or ""
                if child and child not in out:
                    out[child] = ((f.rel, parent_var), prefix)
            elif meth in ("path", "re_path", "url") and len(node.args) >= 2 and isinstance(node.args[1], ast.Call) \
                    and _name(node.args[1].func).endswith("include") and node.args[1].args:
                inc, prefix = node.args[1].args[0], _const(node.args[0]) or ""
                target = None
                if _const(inc):
                    hit = _resolve(files, f.rel, _const(inc), 0)
                    target = (hit, "*") if hit else None
                elif isinstance(inc, ast.Attribute) and isinstance(inc.value, ast.Name) and inc.attr == "urls":
                    target = (f.rel, inc.value.id)
                if target and target not in out:
                    out[target] = ((f.rel, "*"), prefix)
    return out


def _prefix(mounts, key, own: str = "", depth: int = 0) -> str:
    """Full prefix of a router: its mounts up the chain (each at most once), then its own prefix."""
    m = mounts.get(key) or (mounts.get((key[0], "*")) if key[1] != "*" else None)
    if not m or depth > 8:
        return own
    parent, p = m
    return join(_prefix(mounts, parent, "", depth + 1), p, own)


def _fastapi_flask(f: _File, mounts) -> Tuple[List[dict], set]:
    out, fw = [], set()
    for fn in f.funcs.values():
        for dec in fn.decorator_list:
            if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                continue
            var, verb = _name(dec.func.value), dec.func.attr
            r = f.routers.get(var)
            if r is None or r.get("drf"):
                continue
            path = _const(dec.args[0]) if dec.args else _const(_kw(dec, "path") or _kw(dec, "rule"))
            if path is None:
                continue
            if verb == "route" or verb == "api_route":
                methods = _str_list(_kw(dec, "methods")) or (["GET"] if verb == "route" else ["ANY"])
            elif verb in FASTAPI_VERBS:
                methods = [verb]
            else:
                continue
            framework = "flask" if verb == "route" or r["kind"] in ("Flask", "Blueprint") else "fastapi"
            full = join(_prefix(mounts, (f.rel, var), r["prefix"]), path)
            deps = _dep_names(_kw(dec, "dependencies") or ast.List(elts=[])) + [
                n for a in fn.args.args + fn.args.kwonlyargs for n in _dep_names(a)] + [
                n for d in fn.args.defaults + fn.args.kw_defaults if d is not None for n in _dep_names(d)]
            others = [_name(d) for d in fn.decorator_list if d is not dec]
            auth = _auth_of(deps + others) or r.get("auth")
            for m in methods:
                out.append(route(m, full, f.rel, dec.lineno, framework, auth=auth, params=_fn_params(fn, full)))
            fw.add(framework)
    return out, fw


def _fn_params(fn, path: str) -> list:
    in_path = set(path_params(path))
    pos = fn.args.args
    defaults = dict(zip([a.arg for a in pos], [None] * (len(pos) - len(fn.args.defaults)) + list(fn.args.defaults)))
    defaults.update(zip([a.arg for a in fn.args.kwonlyargs], fn.args.kw_defaults))
    out = []
    for a in pos + fn.args.kwonlyargs:
        d = defaults.get(a.arg)
        if a.arg in ("self", "cls", "request", "response", "req", "db", "session", "background_tasks") \
                or _dep_names(a) or (d is not None and _dep_names(d)):
            continue
        ann = _name(a.annotation.value if isinstance(a.annotation, ast.Subscript) else a.annotation) if a.annotation else ""
        where = "path" if a.arg in in_path else ("query" if not ann or ann.rsplit(".", 1)[-1] in SIMPLE_TYPES else "body")
        out.append({"name": a.arg, "in": where})
    return out


def _class_info(all_files: Dict[str, _File], name: str) -> Tuple[Optional[ast.ClassDef], Optional[str]]:
    for f in all_files.values():
        c = f.classes.get(name)
        if c is not None:
            return c, f.rel
    return None, None


def _class_auth(c: ast.ClassDef) -> Optional[str]:
    names = []
    for node in c.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in (
                "permission_classes", "authentication_classes", "method_decorators", "decorators") for t in node.targets):
            names += [_name(e) for e in getattr(node.value, "elts", [])]
    names += [_name(d) for d in c.decorator_list]
    return _auth_of(names)


def _class_methods(c: ast.ClassDef) -> List[str]:
    return [n.name.upper() for n in c.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name in FASTAPI_VERBS]


def _drf_and_django(f: _File, files, mounts) -> Tuple[List[dict], set]:
    out, fw = [], set()
    for node in ast.walk(f.tree):
        if not isinstance(node, ast.Call):
            continue
        fn = _name(node.func)
        meth = fn.rsplit(".", 1)[-1]
        if meth == "register" and "." in fn and f.routers.get(fn.rsplit(".", 1)[0], {}).get("drf") and len(node.args) >= 2:
            base = join(_prefix(mounts, (f.rel, fn.rsplit(".", 1)[0])), _const(node.args[0]) or "")
            c, _ = _class_info(files, _name(node.args[1]))
            out += _viewset_routes(c, base, f.rel, node.lineno)
            fw.add("django-rest-framework")
        elif meth == "add_resource" and len(node.args) >= 2:      # Flask-RESTful
            c, _ = _class_info(files, _name(node.args[0]))
            pre = _prefix(mounts, (f.rel, fn.rsplit(".", 1)[0]), f.routers.get(fn.rsplit(".", 1)[0], {}).get("prefix", ""))
            for p in [a for a in map(_const, node.args[1:]) if a]:
                for m in (_class_methods(c) if c is not None else []) or ["ANY"]:
                    out.append(route(m, join(pre, p), f.rel, node.lineno, "flask-restful",
                                     auth=_class_auth(c) if c is not None else None))
            fw.add("flask-restful")
        elif f.django and meth in ("path", "re_path", "url") and fn == meth and len(node.args) >= 2 \
                and _const(node.args[0]) is not None:
            view = node.args[1]
            if isinstance(view, ast.Call) and _name(view.func).endswith("include"):
                continue
            full = join(_prefix(mounts, (f.rel, "*")), _const(node.args[0]))
            vname = _name(view.func.value) if isinstance(view, ast.Call) and isinstance(view.func, ast.Attribute) \
                and view.func.attr == "as_view" else _name(view)
            short = vname.rsplit(".", 1)[-1]
            c, _ = _class_info(files, short)
            methods, auth = ["ANY"], None
            if c is not None:
                methods = _class_methods(c) or ["ANY"]
                auth = _class_auth(c)
            else:
                fdef = next((x.funcs[short] for x in files.values() if short in x.funcs), None)
                if fdef is not None:
                    for d in fdef.decorator_list:
                        if isinstance(d, ast.Call) and _name(d.func).endswith("api_view") and d.args:
                            methods = [m.upper() for m in _str_list(d.args[0])] or methods
                    auth = _auth_of([_name(d) for d in fdef.decorator_list] + [
                        _name(a) for d in fdef.decorator_list if isinstance(d, ast.Call) for x in d.args for a in getattr(x, "elts", [])])
            for m in methods:
                out.append(route(m, full, f.rel, node.lineno, "django", auth=auth))
            fw.add("django")
    return out, fw


def _viewset_routes(c: Optional[ast.ClassDef], base: str, rel: str, line: int) -> List[dict]:
    if c is None:
        return [route("ANY", base, rel, line, "django-rest-framework")]
    bases = {_name(b).rsplit(".", 1)[-1] for b in c.bases}
    defined = {n.name for n in c.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    actions = {a for b in bases for a in DRF_BASES.get(b, ())} | (defined & set(DRF_ACTIONS))
    auth = _class_auth(c)
    out = [route(DRF_ACTIONS[a][0], join(base, "{pk}") if DRF_ACTIONS[a][1] else base, rel, line,
                 "django-rest-framework", auth=auth) for a in sorted(actions)]
    for n in c.body:   # @action(detail=True, methods=["post"]) extra routes
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in n.decorator_list:
                if isinstance(d, ast.Call) and _name(d.func).endswith("action"):
                    detail = isinstance(_kw(d, "detail"), ast.Constant) and _kw(d, "detail").value is True
                    p = _const(_kw(d, "url_path")) or n.name
                    for m in _str_list(_kw(d, "methods")) or ["get"]:
                        out.append(route(m, join(base, "{pk}" if detail else "", p), rel, n.lineno,
                                         "django-rest-framework", auth=auth))
    return out


def extract(files: Dict[str, str], configs: Dict[str, str]) -> Tuple[List[dict], set]:
    parsed: Dict[str, _File] = {}
    for rel, text in files.items():
        if not rel.endswith(".py") or not any(k in text for k in (
                "fastapi", "flask", "Flask", "django", "rest_framework", "APIRouter", "Blueprint")):
            continue
        try:
            parsed[rel] = _File(rel, ast.parse(text))
        except (SyntaxError, ValueError, RecursionError):
            continue
    for f in parsed.values():
        _scan(f)
        f.django = any(m.startswith(("django", "rest_framework")) for m, _, _ in f.imports.values())
    mounts = _mounts(parsed)
    out, fw = [], set()
    for f in parsed.values():
        for fn in (_fastapi_flask(f, mounts), _drf_and_django(f, parsed, mounts)):
            out += fn[0]
            fw |= fn[1]
    return out, fw
