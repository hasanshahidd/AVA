"""Qualifier text <-> validated query tree (pure: no DB, no FastAPI).

    parse('os:"Windows 11" pkg:openssl<3.0.8 sev:high kev:yes')   -> Ast (schema-free)
    build_tree(ast, "assets", can)                                 -> tree (validated against schema.py)
    validate_tree(json_tree, can)                                  -> the same normal form, from untrusted JSON
    to_text(tree)                                                  -> canonical text of a tree

Tree (the normal form the engine evaluates):
    node  = { "entity": key, "where": [cond...], "q": "free text", "relations": [rel...] }
    rel   = { "rel": entity key, "mode": "have" | "not_have", "where": [...], "q": "", "relations": [...] }
    cond  = { "field": key, "op": op, "value": str | float | bool, "not": bool, ["vop": op, "version": str] }

Text grammar:
    type:asset                       the entity to find (also find: and in:, as in in:vulnerabilities)
    key:value   key:"two words"      the field's default operator (contains / equals)
    key=value   key!=value  -key:v   exact / negated
    key<v  key<=v  key>v  key>=v     numbers and versions
    pkg:openssl<3.0.8                package NAME with a version test (pkg="Git"=2.52.0 for the exact name)
    has:findings(sev:critical)       related records that match;  no:agents  = has none
    plain words                      free text.  A bare CVE id, IPv4 / CIDR or MAC is detected as cve: / ip: / mac:
A qualifier that belongs to a related entity (sev: while finding assets) attaches itself as has:<entity>(...).
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field as dc_field
from typing import Any, Callable, Dict, List, Optional

from .schema import ALL_KEYS, ENTITIES, MAX_CONDITIONS, MAX_DEPTH, MAX_VALUE_LEN, OPS, PALETTE_ORDER, TYPE_ALIASES, VERSION_OPS, Entity, Field
from .versions import vkey


class QueryError(ValueError):
    """A query the whitelist rejects. The message is safe to show to the user."""


MAX_TEXT_LEN = 600
_SYM = {":": None, "=": "eq", "!=": "eq", "<": "lt", "<=": "lte", ">": "gt", ">=": "gte"}
_OP_SYM = {"eq": "=", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
_KEY = re.compile(r"(-?)([A-Za-z_][A-Za-z_-]*)(!=|<=|>=|:|=|<|>)")
_VOP = re.compile(r"(<=|>=|<|>|=)")
_REL_WORDS = {"has": "have", "with": "have", "no": "not_have", "without": "not_have"}
_TYPE_KEYS = ("type", "find", "in")        # in:vulnerabilities / in:assets = search inside one module
_TRUE, _FALSE = {"yes", "true", "1", "y", "on"}, {"no", "false", "0", "n", "off"}

_CVE = re.compile(r"^CVE-\d{4}-\d{3,7}$", re.I)
# a full IPv4, a CIDR, or a prefix that ends with a dot ("10.0.4.") — "3.0.8" stays a plain word
_IP = re.compile(r"^(?:\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?|(?:\d{1,3}\.){2,3})$")
_MAC = re.compile(r"^(?:[0-9a-f]{2}[:-]){2,5}[0-9a-f]{2}$", re.I)


@dataclass
class Term:
    key: str
    sym: str                       # : = != < <= > >=
    value: str
    neg: bool = False
    vsym: Optional[str] = None     # version test glued to the value (pkg:openssl<3.0.8)
    version: Optional[str] = None
    auto: bool = False             # detected from a bare word


@dataclass
class RelAst:
    name: str
    mode: str
    group: "Ast"


@dataclass
class Ast:
    type: Optional[str] = None
    terms: List[Term] = dc_field(default_factory=list)
    words: List[str] = dc_field(default_factory=list)
    rels: List[RelAst] = dc_field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.terms or self.words or self.rels)


def detect(word: str) -> Optional[Term]:
    """A bare word with an obvious shape -> the qualifier it means."""
    if _CVE.match(word):
        return Term("cve", "=", word.upper(), auto=True)
    if _MAC.match(word):
        return Term("mac", ":", word, auto=True)
    if _IP.match(word) and all(int(p) <= 255 for p in word.split("/")[0].split(".") if p):
        return Term("ip", ":", word, auto=True)
    return None


class _P:
    def __init__(self, text: str):
        self.s, self.i = text, 0

    def ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i].isspace():
            self.i += 1

    def quoted(self) -> str:
        """At an opening quote: the string up to the closing quote (\\" escapes)."""
        self.i += 1
        out = []
        while self.i < len(self.s) and self.s[self.i] != '"':
            if self.s[self.i] == "\\" and self.i + 1 < len(self.s):
                self.i += 1
            out.append(self.s[self.i])
            self.i += 1
        self.i += 1
        return "".join(out)

    def bare(self) -> str:
        j = self.i
        while self.i < len(self.s) and not self.s[self.i].isspace() and self.s[self.i] not in "()":
            self.i += 1
        return self.s[j:self.i]

    def group(self, depth: int) -> Ast:
        if depth > MAX_DEPTH:
            raise QueryError(f"Relations can be nested {MAX_DEPTH - 1} levels deep at most.")
        ast = Ast()
        while True:
            self.ws()
            if self.i >= len(self.s):
                return ast
            ch = self.s[self.i]
            if ch == ")":
                if depth == 1:
                    raise QueryError("Unexpected ')'.")
                self.i += 1
                return ast
            if ch == "(":
                raise QueryError("'(' is only valid after has:<entity> or no:<entity>.")
            if ch == '"':
                w = self.quoted().strip()
                if w:
                    ast.words.append(w)
                continue
            m = _KEY.match(self.s, self.i)
            if not m:
                w = self.bare()
                t = detect(w)
                ast.terms.append(t) if t else ast.words.append(w)
                continue
            neg, key, sym = m.group(1) == "-", m.group(2).lower().replace("-", "_"), m.group(3)
            if key not in ALL_KEYS and key not in _REL_WORDS and key not in _TYPE_KEYS:
                w = self.bare()                              # "http://x", "ab:cd:ef:01:02:03": not a qualifier
                t = detect(w)
                ast.terms.append(t) if t else ast.words.append(w)
                continue
            self.i = m.end()
            if key in _REL_WORDS and sym == ":":
                name = self.bare().lower()
                sub = Ast()
                if self.i < len(self.s) and self.s[self.i] == "(":
                    self.i += 1
                    sub = self.group(depth + 1)
                mode = _REL_WORDS[key]
                if neg:                                      # -has:x == no:x
                    mode = "not_have" if mode == "have" else "have"
                ast.rels.append(RelAst(name, mode, sub))
                continue
            was_quoted = self.i < len(self.s) and self.s[self.i] == '"'
            value = self.quoted() if was_quoted else self.bare()
            term = Term(key, sym, value, neg or sym == "!=")
            if was_quoted:                                   # pkg:"Mozilla Firefox">=90
                v = _VOP.match(self.s, self.i)
                if v:
                    self.i = v.end()
                    term.vsym = v.group(1)
                    term.version = self.quoted() if self.s[self.i:self.i + 1] == '"' else self.bare()
            elif sym in (":", "="):                          # pkg:openssl<3.0.8
                v = re.match(r"^(.+?)(<=|>=|<|>|=)(.+)$", value)
                if v:
                    term.value, term.vsym, term.version = v.group(1), v.group(2), v.group(3)
            if key in _TYPE_KEYS:
                if depth > 1:
                    raise QueryError("type: / in: belongs at the start of the query, not inside a relation.")
                ast.type = entity_key(term.value)
                continue
            ast.terms.append(term)


def parse(text: str) -> Ast:
    text = (text or "").strip()
    if len(text) > MAX_TEXT_LEN:
        raise QueryError(f"The query is longer than {MAX_TEXT_LEN} characters.")
    return _P(text).group(1)


def entity_key(name: str) -> str:
    key = TYPE_ALIASES.get((name or "").strip().lower().replace(" ", ""))
    if not key:
        raise QueryError(f'Unknown record type "{name}". Try one of: ' + ", ".join(e.aliases[0] for e in ENTITIES.values()) + ".")
    return key


# ---------------------------------------------------------------- conditions (shared by both inputs)

def _bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    raise QueryError(f'"{v}" is not yes or no.')


def _num(v: Any) -> float:
    try:
        if isinstance(v, bool):
            raise ValueError
        n = float(v)
        if n != n or n in (float("inf"), float("-inf")):
            raise ValueError
        return n
    except (TypeError, ValueError):
        raise QueryError(f'"{v}" is not a number.')


def _str(v: Any, what: str = "value") -> str:
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        raise QueryError(f"A {what} must be text.")
    s = str(v).strip()
    if not s:
        raise QueryError(f"A {what} is empty.")
    if len(s) > MAX_VALUE_LEN:
        raise QueryError(f"A {what} is longer than {MAX_VALUE_LEN} characters.")
    return s


def normalize_cond(ent: Entity, raw: Dict[str, Any]) -> Dict[str, Any]:
    """One condition, checked against the whitelist and coerced. Raises QueryError."""
    if not isinstance(raw, dict) or set(raw) - {"field", "op", "value", "not", "vop", "version"}:
        raise QueryError("A condition has unknown keys.")
    f: Optional[Field] = ent.field(str(raw.get("field") or ""))
    if not f:
        raise QueryError(f'"{raw.get("field")}" is not a filter of {ent.plural}.')
    op = raw.get("op") or OPS[f.type][0]
    if op not in OPS[f.type]:
        raise QueryError(f'"{f.key}" does not support the operator "{op}" (use: {", ".join(OPS[f.type])}).')
    out: Dict[str, Any] = {"field": f.key, "op": op, "not": bool(raw.get("not"))}
    v = raw.get("value")
    if f.type == "bool":
        out["value"] = _bool(v)
    elif f.type == "number":
        out["value"] = _num(v)
    elif f.type == "enum":
        vals = [x.strip().lower() for x in _str(v).split(",") if x.strip()]
        bad = [x for x in vals if x not in f.options]
        if bad or not vals:
            raise QueryError(f'"{", ".join(bad) or v}" is not a value of {f.key} (use: {", ".join(f.options)}).')
        out["value"] = ",".join(vals)
    elif f.type == "ip":
        s = _str(v)
        if op == "cidr":
            try:
                out["value"] = str(ipaddress.ip_network(s, strict=False))
            except ValueError:
                raise QueryError(f'"{s}" is not a network (example: 10.0.4.0/24).')
        else:
            if not re.fullmatch(r"[0-9A-Fa-f:.]+", s):
                raise QueryError(f'"{s}" is not an IP address or prefix.')
            out["value"] = s
    else:
        out["value"] = _str(v)
        if f.type == "version" and op != "contains" and op != "eq" and vkey(out["value"]) is None:
            raise QueryError(f'"{out["value"]}" is not a version that can be compared.')
    if f.type == "pkg" and raw.get("vop"):
        if raw["vop"] not in VERSION_OPS:
            raise QueryError(f'Unknown version operator "{raw["vop"]}".')
        out["vop"], out["version"] = raw["vop"], _str(raw.get("version"), "version")
        if vkey(out["version"]) is None:
            raise QueryError(f'"{out["version"]}" is not a version that can be compared.')
    elif raw.get("vop") or raw.get("version"):
        raise QueryError(f'Only package filters take a version test ("{f.key}" does not).')
    return out


def _term_cond(ent: Entity, f: Field, t: Term) -> Dict[str, Any]:
    op = _SYM[t.sym]
    value = t.value
    raw: Dict[str, Any] = {"field": f.key, "not": t.neg}
    if f.type == "pkg" and t.vsym:
        raw["vop"], raw["version"] = _SYM[t.vsym], t.version
    elif t.vsym:                                           # not a package: the glued part is just text
        value = f"{t.value}{t.vsym}{t.version}"
    if op is None:
        op = "cidr" if f.type == "ip" and "/" in value else OPS[f.type][0]
    raw["op"], raw["value"] = op, value
    return normalize_cond(ent, raw)


# ---------------------------------------------------------------- text -> tree

Can = Callable[[Optional[str]], bool]


def _node(key: str) -> Dict[str, Any]:
    return {"entity": key, "where": [], "q": "", "relations": []}


def _build(ast: Ast, key: str, can: Can, counter: List[int]) -> Dict[str, Any]:
    ent = ENTITIES[key]
    if not can(ent.permission):
        raise PermissionError(ent.plural)
    node = _node(key)
    node["q"] = " ".join(ast.words)[:MAX_VALUE_LEN]
    implicit: Dict[str, Dict[str, Any]] = {}
    for t in ast.terms:
        counter[0] += 1
        f = ent.field(t.key)
        if f:
            node["where"].append(_term_cond(ent, f, t))
            continue
        home = next((r for r in ent.relations if ENTITIES[r].field(t.key) and can(ENTITIES[r].permission)), None)
        if not home:
            raise QueryError(f'"{t.key}" is not a filter of {ent.plural}.')
        sub = implicit.setdefault(home, {**_node(home), "rel": home, "mode": "have"})
        sub["where"].append(_term_cond(ENTITIES[home], ENTITIES[home].field(t.key), t))
    for r in ast.rels:
        counter[0] += 1
        rk = entity_key(r.name)
        if rk not in ent.relations:
            raise QueryError(f"{ent.plural.capitalize()} have no relation to {ENTITIES[rk].plural}.")
        sub = _build(r.group, rk, can, counter)
        node["relations"].append({**sub, "rel": rk, "mode": r.mode})
    node["relations"] = [*implicit.values(), *node["relations"]]
    for r in node["relations"]:
        r.pop("entity", None)
    if counter[0] > MAX_CONDITIONS:
        raise QueryError(f"A query can hold {MAX_CONDITIONS} conditions at most.")
    return node


def default_entity(ast: Ast) -> str:
    """No type: given — the first entity (palette order) that owns the first qualifier; assets otherwise."""
    if ast.type:
        return ast.type
    for t in ast.terms:
        for k in PALETTE_ORDER:
            if ENTITIES[k].field(t.key):
                return k
    return "assets"


def build_tree(ast: Ast, entity: str, can: Can) -> Dict[str, Any]:
    """Ast -> validated tree with `entity` as the thing to find. QueryError if a qualifier does not
    apply; PermissionError if the caller may not view an entity the query names."""
    if entity not in ENTITIES:
        raise QueryError(f'Unknown record type "{entity}".')
    return _build(ast, entity, can, [0])


# ---------------------------------------------------------------- JSON tree -> tree

def _validate(raw: Any, key: str, can: Can, depth: int, counter: List[int], is_rel: bool) -> Dict[str, Any]:
    allowed = {"where", "q", "relations"} | ({"rel", "mode"} if is_rel else {"entity"})
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise QueryError("The query has unknown keys.")
    if depth > MAX_DEPTH:
        raise QueryError(f"Relations can be nested {MAX_DEPTH - 1} levels deep at most.")
    ent = ENTITIES[key]
    if not can(ent.permission):
        raise PermissionError(ent.plural)
    where, rels, q = raw.get("where") or [], raw.get("relations") or [], raw.get("q") or ""
    if not isinstance(where, list) or not isinstance(rels, list) or not isinstance(q, str):
        raise QueryError("The query is malformed.")
    counter[0] += len(where) + len(rels)
    if counter[0] > MAX_CONDITIONS:
        raise QueryError(f"A query can hold {MAX_CONDITIONS} conditions at most.")
    node = _node(key)
    node["q"] = " ".join(q.split())[:MAX_VALUE_LEN]
    node["where"] = [normalize_cond(ent, c) for c in where]
    for r in rels:
        rk = r.get("rel") if isinstance(r, dict) else None
        if not isinstance(rk, str) or rk not in ENTITIES or rk not in ent.relations:
            raise QueryError(f'{ent.plural.capitalize()} have no relation "{rk}".')
        if r.get("mode") not in ("have", "not_have"):
            raise QueryError('A relation mode is "have" or "not_have".')
        sub = _validate(r, rk, can, depth + 1, counter, True)
        sub.pop("entity", None)
        node["relations"].append({**sub, "rel": rk, "mode": r["mode"]})
    return node


def validate_tree(raw: Any, can: Can) -> Dict[str, Any]:
    """Untrusted JSON -> the normal form, or QueryError / PermissionError. Nothing outside schema.py passes."""
    key = raw.get("entity") if isinstance(raw, dict) else None
    if not isinstance(key, str) or key not in ENTITIES:
        raise QueryError(f'Unknown record type "{key}".')
    return _validate(raw, key, can, 1, [0], False)


# ---------------------------------------------------------------- tree -> text

def _quote(v: Any) -> str:
    s = str(v)
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"' if re.search(r'[\s()"<>=]', s) or not s else s


def _fmt_num(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else str(n)


def cond_text(ent: Entity, c: Dict[str, Any]) -> str:
    f = ent.field(c["field"])
    neg = "-" if c.get("not") else ""
    if f.type == "bool":
        return f"{neg}{f.key}:{'yes' if c['value'] else 'no'}"
    if f.type == "number":
        return f"{neg}{f.key}{':' if c['op'] == 'eq' else _OP_SYM[c['op']]}{_fmt_num(c['value'])}"
    if f.type == "pkg":
        tail = f"{_OP_SYM[c['vop']]}{_quote(c['version'])}" if c.get("vop") else ""
        return f"{neg}{f.key}{':' if c['op'] == 'contains' else '='}{_quote(c['value'])}{tail}"
    default = OPS[f.type][0]
    sym = ":" if c["op"] in (default, "cidr") else _OP_SYM[c["op"]]
    return f"{neg}{f.key}{sym}{_quote(c['value'])}"


def _node_text(node: Dict[str, Any], key: str) -> List[str]:
    ent = ENTITIES[key]
    parts = [cond_text(ent, c) for c in node.get("where", [])]
    for r in node.get("relations", []):
        inner = " ".join(_node_text(r, r["rel"]))
        parts.append(f"{'has' if r['mode'] == 'have' else 'no'}:{r['rel']}" + (f"({inner})" if inner else ""))
    if node.get("q"):
        parts.append(node["q"])
    return parts


def to_text(tree: Dict[str, Any]) -> str:
    """Canonical text of a tree: parse(to_text(t)) builds the same tree."""
    return " ".join([f"type:{ENTITIES[tree['entity']].aliases[0]}", *_node_text(tree, tree["entity"])])


# ---------------------------------------------------------------- tree -> words

_OP_WORDS = {"contains": "contains", "eq": "is", "lt": "<", "lte": "≤", "gt": ">", "gte": "≥", "cidr": "is in", "ne": "≠"}
_NOT_WORDS = {"contains": "does not contain", "eq": "is not", "cidr": "is not in"}
# how one entity relates to another, read as "<entity> <verb> <related>": "open findings on assets"
_VERBS = {
    ("findings", "assets"): "on", ("assets", "findings"): "with", ("cves", "assets"): "affecting", ("assets", "cves"): "carrying",
    ("advisories", "assets"): "affecting", ("assets", "advisories"): "affected by", ("assets", "packages"): "with installed",
    ("packages", "assets"): "installed on", ("assets", "services"): "running", ("services", "assets"): "running on",
    ("assets", "agents"): "with", ("agents", "assets"): "installed on", ("hosts", "assets"): "matched to", ("assets", "hosts"): "seen as",
    ("findings", "cves"): "of", ("cves", "findings"): "behind", ("findings", "advisories"): "named by", ("advisories", "findings"): "naming",
    ("advisories", "cves"): "about", ("cves", "advisories"): "named by", ("findings", "tickets"): "with", ("tickets", "findings"): "for",
    ("cves", "tickets"): "with", ("tickets", "cves"): "for", ("assets", "pentest_runs"): "targeted by", ("pentest_runs", "assets"): "against",
    ("assets", "pentest_findings"): "with", ("pentest_findings", "assets"): "on", ("pentest_runs", "pentest_findings"): "with",
    ("pentest_findings", "pentest_runs"): "from", ("findings", "packages"): "in", ("packages", "findings"): "with",
}


def _cond_words(ent: Entity, c: Dict[str, Any]) -> str:
    f = ent.field(c["field"])
    if f.type == "bool":
        return f"{f.label.lower()}: {'yes' if c['value'] != bool(c.get('not')) else 'no'}"
    op = (_NOT_WORDS.get(c["op"]) or f"not {_OP_WORDS[c['op']]}") if c.get("not") else _OP_WORDS[c["op"]]
    value = _fmt_num(c["value"]) if f.type == "number" else str(c["value"]).replace(",", " or ") if f.type == "enum" else f'"{c["value"]}"'
    tail = f" version {_OP_WORDS[c['vop']]} {c['version']}" if c.get("vop") else ""
    return f"{f.label.lower()} {op} {value}{tail}"


def entity_words(key: str, node: Optional[Dict[str, Any]] = None, n: int = 2) -> str:
    """The entity as it is counted: findings are OPEN unless the node says `is:` (then closed / all)."""
    ent = ENTITIES[key]
    name = ent.label if n == 1 else ent.plural
    if key != "findings":
        return name
    state = next((c["value"] for c in (node or {}).get("where", []) if c["field"] == "is" and not c.get("not")), "open")
    return {"open": "open", "closed": "closed"}.get(state, "open and closed") + " " + name


def _node_words(node: Dict[str, Any], key: str) -> str:
    ent = ENTITIES[key]
    where = [c for c in node.get("where", []) if not (key == "findings" and c["field"] == "is" and not c.get("not"))]
    # one record addressed by its id reads as that record ("asset #296"), not as a condition on "id"
    one = next((c for c in where if c["field"] == "id" and c["op"] == "eq" and not c.get("not")), None)
    parts = [_cond_words(ent, c) for c in where if c is not one]
    if node.get("q"):
        parts.append(f'text matches "{node["q"]}"')
    name = entity_words(key, node)
    if one:
        v = str(one["value"])
        name = f"{ent.label} #{v}" if v.isdigit() else f'{ent.label} "{v}"'
    out = name + (" where " + " and ".join(parts) if parts else "")
    for r in node.get("relations", []):
        verb = _VERBS.get((key, r["rel"]), "related to")
        if r["mode"] != "have":
            verb = "with no" if verb in ("with", "with installed") else f"not {verb}"
        inner = _node_words(r, r["rel"])
        out += f", {verb} {'(' + inner + ')' if r.get('relations') else inner}"
    return out


def to_words(tree: Dict[str, Any]) -> str:
    """The query as a sentence, relation by relation: 'Open findings, on assets where installed package
    contains "openssl" version < 3.0.8'. Shown wherever a search result or a count is shown."""
    s = _node_words(tree, tree["entity"])
    return s[0].upper() + s[1:]
