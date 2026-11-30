"""Evaluate a validated query tree over the tenant's rows (data.Ctx): matching rows, total, facets,
group counts, pivots to related entities, and the relation counts of every returned row.

Every number here is produced by ONE function — match_rows — so the counts that the UI shows and the
totals behind them agree by construction:
  * a row's relation count  == the total of the relation's own query (`q` on the relation);
  * a pivot count           == the total of the pivot query;
  * a facet / group count   == the total after adding that value's condition (`cond`);
  * a kit drawer target is only offered when the kit's own basis gives the same number (kit_target).
"""
from __future__ import annotations

import ipaddress
import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Set

from .data import SIMPLE, Ctx, Row, text_match, values
from .qparse import QueryError, build_tree, entity_words, normalize_cond, parse, to_text, to_words
from .schema import ENTITIES, FILTERS, MAX_DEPTH, PALETTE_ORDER, SEVERITIES, TYPE_WORDS, Entity, Field, filter_reach
from .versions import compare, vkey

SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
OPEN = {"field": "is", "op": "eq", "value": "open", "not": False}
EMPTY_NODE: Dict[str, Any] = {"where": [], "q": "", "relations": []}
_NONE: Set[Any] = frozenset()  # type: ignore[assignment]
_NUM_CMP = {"eq": lambda a, b: a == b, "lt": lambda a, b: a < b, "lte": lambda a, b: a <= b,
            "gt": lambda a, b: a > b, "gte": lambda a, b: a >= b}
KIT_ID_LIMIT = 40          # an `id=...` drawer target stays a readable URL
FACET_VALUES = 8
# Relations shown on a palette row (the Explore table shows all of them).
PALETTE_RELATIONS = {
    "assets": ("findings", "advisories", "agents", "packages"), "findings": ("assets", "advisories", "tickets"),
    "cves": ("assets", "findings", "advisories", "tickets"), "advisories": ("cves", "assets", "findings"),
    "hosts": ("assets",), "packages": ("assets", "findings"), "services": ("assets",), "agents": ("assets",),
    "pentest_runs": ("assets", "pentest_findings"), "pentest_findings": ("assets",),
}


def _mac(v: Any) -> str:
    return re.sub(r"[^0-9a-f]", "", str(v).lower())


def _in_net(ip: str, net) -> bool:
    try:
        return ipaddress.ip_address(ip) in net
    except ValueError:
        return False


def test(ctx: Ctx, ent: Entity, row: Row, c: Dict[str, Any]) -> bool:
    """One condition against one row. Multi-valued fields pass when ANY value passes; `not` flips the result."""
    f: Field = ent.field(c["field"])
    vals, v, op = values(ctx, ent.key, f.key, row), c["value"], c["op"]
    if f.type == "bool":
        ok = any(bool(x) for x in vals) == v
    elif f.type == "number":
        ok = any(_NUM_CMP[op](x, v) for x in vals if isinstance(x, (int, float)) and not isinstance(x, bool))
    elif f.type == "enum":
        want = set(v.split(","))
        ok = (f.key == "is" and "any" in want) or any(str(x).lower() in want for x in vals)
    elif f.type == "version":
        ok = any(v.lower() in str(x).lower() for x in vals) if op == "contains" else any(compare(x, op, v) for x in vals)
    elif f.type == "pkg":
        needle = v.lower()
        ok = any((needle in name.lower() if op == "contains" else needle == name.lower())
                 and (not c.get("vop") or compare(ver, c["vop"], c["version"])) for name, ver, _pub in vals)
    elif f.type == "ip":
        if op == "cidr":
            net = ipaddress.ip_network(v, strict=False)
            ok = any(_in_net(str(x), net) for x in vals)
        else:
            ok = any(str(x) == v if op == "eq" else str(x).startswith(v) for x in vals)
    else:
        norm = _mac if f.key == "mac" else (lambda x: str(x).lower())
        needle = norm(v)
        ok = any((needle in norm(x)) if op == "contains" else needle == norm(x) for x in vals)
    return ok != bool(c.get("not"))


def _where(ent: Entity, node: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The node's conditions plus the entity default: findings are OPEN unless the query says `is:`."""
    w = node.get("where") or []
    if ent.key == "findings" and not any(c["field"] == "is" for c in w):
        return [*w, OPEN]
    return w


def match_rows(ctx: Ctx, key: str, node: Dict[str, Any]) -> List[Row]:
    """Rows of entity `key` that pass the node: its conditions, its free text and its relations."""
    ent = ENTITIES[key]
    if not ctx.can(ent.permission):
        raise PermissionError(ent.plural)
    where = _where(ent, node)
    words = (node.get("q") or "").lower().split()
    rels = []
    for r in node.get("relations") or []:
        rels.append((ctx.edge(key, r["rel"]), {x["id"] for x in match_rows(ctx, r["rel"], r)}, r["mode"] == "have"))
    out = []
    for row in ctx.rows(key):
        if not all(test(ctx, ent, row, c) for c in where):
            continue
        if words and not text_match(ctx, key, row, words):
            continue
        if all(bool(edge.get(row["id"], _NONE) & ids) == have for edge, ids, have in rels):
            out.append(row)
    return out


def default_ids(ctx: Ctx, key: str) -> Set[Any]:
    """Rows of an entity under its default conditions only (findings: open) — what a bare relation counts."""
    return ctx.memo(f"default:{key}", lambda: {r["id"] for r in match_rows(ctx, key, EMPTY_NODE)})


def related(ctx: Ctx, key: str, rel: str, row_id: Any) -> Set[Any]:
    return ctx.edge(key, rel).get(row_id, _NONE) & default_ids(ctx, rel)


def _words(key: str, n: int = 2, node: Optional[Dict[str, Any]] = None) -> str:
    """The entity in words, saying what is counted (qparse.entity_words): a heading and its number must
    describe the same records."""
    return entity_words(key, node, n)


def _id_cond(row_id: Any) -> Dict[str, Any]:
    return {"field": "id", "op": "eq", "value": str(row_id), "not": False}


def kit_target(ctx: Ctx, key: str, row: Row, rel: str, ids: Set[Any]) -> Optional[Dict[str, Any]]:
    """A Drill Drawer target for "the `rel` records of this row" — only when the drawer will show the SAME
    total. Findings are checked against the kit's own basis (finding_basis.match_findings); any other kit
    entity is addressed by its `id` list filter (the convention for relation targets, SEARCH.md)."""
    kit = ENTITIES[rel].kit
    if not kit or not ids:
        return None
    title = f"{_words(rel).capitalize()} · {row['title']}"[:120]
    if rel == "findings":
        from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES
        from grc.modules.vuln_management.finding_basis import match_findings
        if key == "assets":
            filters, kw = {"asset": str(row["id"])}, {"asset": str(row["id"])}
        elif key == "cves":
            filters, kw = {"q": str(row["id"])}, {"search": str(row["id"])}
        elif key == "packages":
            # named by id: the kit's `ids` keeps the basis rows standing for these ids, i.e. exactly these findings
            return {"entity": kit, "filters": {"ids": ",".join(str(i) for i in sorted(ids))}, "title": title}
        else:
            return None
        # one basis scan per row and store (the palette asks again on every keystroke)
        kit_ids = ctx.memo(f"kit:{key}:{row['id']}", lambda: {v["id"] for v in match_findings(ctx.basis(), ctx.now, RESOLVED_STATUSES, **kw)})
        same = kit_ids == set(ids)
        return {"entity": kit, "filters": filters, "title": title} if same else None
    if len(ids) > KIT_ID_LIMIT:
        return None
    return {"entity": kit, "filters": {"id": ",".join(sorted((str(i).replace(",", "%2C") for i in ids)))}, "title": title}


def present(ctx: Ctx, key: str, row: Row, only: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """A row as the API returns it, with the relation counts that the UI turns into drill chips."""
    ent = ENTITIES[key]
    rels = []
    for rel in (only if only is not None else ent.relations):
        target = ENTITIES[rel]
        if rel not in ent.relations or not ctx.can(target.permission):
            continue
        ids = related(ctx, key, rel, row["id"])
        item: Dict[str, Any] = {
            "rel": rel, "count": len(ids), "label": _words(rel, len(ids)),
            "q": to_text({"entity": rel, **EMPTY_NODE, "relations": [{"rel": key, "mode": "have", "where": [_id_cond(row["id"])], "q": "", "relations": []}]}),
        }
        drill = kit_target(ctx, key, row, rel, ids)
        if drill:
            item["drill"] = drill
        if rel == "agents" and ids:
            item["note"] = ctx.index("agents")[next(iter(ids))]["status"] or None
        rels.append(item)
    return {"type": key, "id": row["id"], "title": row["title"], "subtitle": row["subtitle"], "href": row["href"],
            "sev": row.get("sev"), "cells": row.get("cells") or {}, "relations": rels}


# ------------------------------------------------------------------ sort, facets, groups, pivots

def sort_rows(ctx: Ctx, key: str, rows: List[Row], sort: Optional[str]) -> List[Row]:
    ent = ENTITIES[key]
    sort = sort or ent.default_sort
    desc, k = sort.startswith("-"), sort.lstrip("-")
    if k not in {"title", "id", *ent.sorts, *ent.relations}:
        raise QueryError(f'Cannot sort {ent.plural} by "{k}".')
    rows = sorted(rows, key=lambda r: str(r["title"]).lower())
    if k == "title":
        return rows[::-1] if desc else rows
    if k in ent.relations:
        edge, keep = ctx.edge(key, k), default_ids(ctx, k)
        fn = lambda r: len(edge.get(r["id"], _NONE) & keep)  # noqa: E731
    elif k == "id":
        fn = lambda r: r["id"] if isinstance(r["id"], int) else 0  # noqa: E731
    elif k == "sev":
        fn = lambda r: -SEV_RANK.get(r.get("sev") or "info", 4)  # noqa: E731
    elif k == "ports":
        fn = lambda r: len(r.get("port") or [])  # noqa: E731
    elif k == "published":
        fn = lambda r: r.get("published") or ""  # noqa: E731
    elif k == "version":
        fn = lambda r: vkey((r.get("version") or [""])[0]) or ((), 0, "", 0)  # noqa: E731
    else:
        fn = lambda r: r.get(k) if isinstance(r.get(k), (int, float)) else -1.0  # noqa: E731
    return sorted(rows, key=fn, reverse=desc)       # stable: ties stay in title order


def _facet_items(ctx: Ctx, ent: Entity, f: Field, rows: List[Row], limit: int) -> List[Dict[str, Any]]:
    """Value -> number of ROWS carrying it (a row with two values counts once under each), with the
    condition that selects exactly those rows."""
    counts: Counter = Counter()
    conds: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        seen = set()
        for v in values(ctx, ent.key, f.key, row) or ([False] if f.type == "bool" else []):
            if f.type == "pkg":
                name, ver = v[0], v[1]
                label = f"{name} {ver}".strip()
                raw = {"field": f.key, "op": "eq", "value": name, **({"vop": "eq", "version": ver} if vkey(ver) is not None else {})}
            elif f.type == "bool":
                label, raw = ("Yes" if v else "No"), {"field": f.key, "op": "eq", "value": bool(v)}
            elif f.type == "number":
                label, raw = (str(int(v)) if float(v).is_integer() else str(v)), {"field": f.key, "op": "eq", "value": v}
            else:
                label, raw = str(v), {"field": f.key, "op": "eq", "value": str(v)}
            if label in seen or not label:
                continue
            seen.add(label)
            counts[label] += 1
            conds.setdefault(label, raw)
    out = []
    for label, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:limit]:
        try:
            cond = normalize_cond(ent, conds[label])
        except QueryError:
            continue                          # a value the grammar cannot express (too long) is not offered
        out.append({"value": label, "count": n, "cond": cond})
    return out


def facets(ctx: Ctx, key: str, rows: List[Row]) -> List[Dict[str, Any]]:
    ent = ENTITIES[key]
    out = []
    for f in ent.fields:
        if f.facet:
            items = _facet_items(ctx, ent, f, rows, FACET_VALUES)
            if items:
                out.append({"key": f.key, "label": f.label, "group": f.group, "values": items})
    return out


def groups(ctx: Ctx, key: str, rows: List[Row], group_by: str) -> List[Dict[str, Any]]:
    ent = ENTITIES[key]
    f = ent.field(group_by)
    if not f or not f.facet:
        raise QueryError(f'Cannot group {ent.plural} by "{group_by}".')
    return _facet_items(ctx, ent, f, rows, 200)


def _depth(node: Dict[str, Any]) -> int:
    return 1 + max((_depth(r) for r in node.get("relations") or []), default=0)


def pivots(ctx: Ctx, tree: Dict[str, Any], rows: List[Row]) -> List[Dict[str, Any]]:
    """For every related entity: how many of ITS records are related to the matched rows, and the query
    that lists them — the "counts at each hop" and the way to turn the search around."""
    key = tree["entity"]
    ent = ENTITIES[key]
    inner = {k: tree[k] for k in ("where", "q", "relations")}
    out = []
    for rel in ent.relations:
        target = ENTITIES[rel]
        if not ctx.can(target.permission):
            continue
        edge, keep = ctx.edge(key, rel), default_ids(ctx, rel)
        ids = set().union(*(edge.get(r["id"], _NONE) for r in rows)) & keep if rows else set()
        q = to_text({"entity": rel, **EMPTY_NODE, "relations": [{**inner, "rel": key, "mode": "have"}]}) if _depth(tree) < MAX_DEPTH else None
        out.append({"rel": rel, "label": _words(rel), "count": len(ids), "q": q})
    return out


def explore(ctx: Ctx, tree: Dict[str, Any], *, skip: int = 0, limit: int = 50, sort: Optional[str] = None,
            group_by: Optional[str] = None, extras: bool = True) -> Dict[str, Any]:
    key = tree["entity"]
    rows = match_rows(ctx, key, tree)
    ordered = sort_rows(ctx, key, rows, sort)
    out: Dict[str, Any] = {
        "query": tree, "text": to_text(tree), "entity": key, "total": len(rows),
        "counting": _words(key, len(rows), tree),
        "words": to_words(tree),
        "sort": sort or ENTITIES[key].default_sort,
        "rows": [present(ctx, key, r) for r in ordered[skip:skip + limit]],
    }
    if extras:
        out["facets"] = facets(ctx, key, rows)
        out["pivots"] = pivots(ctx, tree, rows)
    if group_by:
        out["group_by"], out["groups"] = group_by, groups(ctx, key, rows, group_by)
    return out


# ------------------------------------------------------------------ the palette

def _relevance(row: Row, needle: str) -> int:
    t = str(row["title"]).lower()
    return 0 if needle and t.startswith(needle) else 1 if needle and needle in t else 2


def global_search(ctx: Ctx, text: str, scope: Optional[str] = None, limit: int = 6) -> Dict[str, Any]:
    """One request for the palette: every module the caller may view, grouped, each with its total.
    A module that does not understand one of the qualifiers is skipped (that is how qualifiers narrow)."""
    ast = parse(text)
    out: Dict[str, Any] = {
        "q": text, "type": ast.type, "groups": [], "skipped": [],
        "detected": [{"key": t.key, "value": t.value} for t in ast.terms if t.auto],
    }
    if ast.empty:
        return out
    only = {s.strip() for s in scope.split(",") if s.strip()} if scope else None     # "What to search": one type or several
    needle = " ".join(ast.words).lower()
    for key in PALETTE_ORDER:
        ent = ENTITIES[key]
        if (only and key not in only) or (ast.type and ast.type != key) or not ctx.can(ent.permission):
            continue
        try:
            tree = build_tree(ast, key, ctx.can)
        except QueryError as e:
            out["skipped"].append({"key": key, "reason": str(e)})
            continue
        except PermissionError:
            continue
        rows = match_rows(ctx, key, tree)
        if not rows:
            continue
        ranked = sorted(sort_rows(ctx, key, rows, None), key=lambda r: _relevance(r, needle))
        out["groups"].append({
            "key": key, "label": (lambda w: w[0].upper() + w[1:])(_words(key, 2, tree)), "total": len(rows),
            "q": to_text(tree), "words": to_words(tree), "page": ent.page,
            "hits": [present(ctx, key, r, PALETTE_RELATIONS.get(key, ())) for r in ranked[:limit]],
        })
    if ast.words and not ast.terms and not ast.rels and not ast.type:
        for key, label, permission, lookup in SIMPLE:
            if (only and key not in only) or not ctx.can(permission):
                continue
            total, hits = lookup(ctx, ast.words, limit)
            if not total:
                continue
            for h in hits:
                h["relations"] = _explore_link(ctx, h.pop("explore", None))
            out["groups"].append({"key": key, "label": label, "total": total, "q": None, "page": hits[0]["href"], "hits": hits})
    return out


DAY_PRESETS = (("0..7", "Last 7 days", 0, 7), ("0..30", "Last 30 days", 0, 30), ("0..90", "Last 90 days", 0, 90), ("91..", "More than 90 days ago", 91, None))


def filter_options(ctx: Ctx) -> Dict[str, Any]:
    """What the Filters panel offers, from the tenant's own records: the record types the caller may search
    (with totals) and, per filter, its values with the number of records of its home entity carrying each.
    A count equals the total of the query the UI builds from that value (same match_rows, same defaults)."""
    simple = {k: (perm, lookup) for k, _l, perm, lookup in SIMPLE}
    types = []
    for key, name, heading, meaning in TYPE_WORDS:
        if key in ENTITIES:
            if key not in PALETTE_ORDER or not ctx.can(ENTITIES[key].permission):
                continue
            total: Optional[int] = len(default_ids(ctx, key))
        elif key in simple:
            if not ctx.can(simple[key][0]):
                continue
            total = simple[key][1](ctx, [], 0)[0]
        else:
            total = None                                  # tickets: the Help Desk answers for itself
        types.append({"key": key, "name": name, "heading": heading, "meaning": meaning, "total": total})
    keys = [t["key"] for t in types if t["key"] in ENTITIES]
    filters = []
    for f in FILTERS:
        ent = ENTITIES[f.home]
        if not ctx.can(ent.permission):
            continue
        field = ent.field(f.key)
        node = {**EMPTY_NODE, "where": [{"field": "is", "op": "eq", "value": "any", "not": False}]} if f.prefix else EMPTY_NODE
        options: List[Dict[str, Any]] = []
        if f.kind == "days":                      # the panel's presets, counted the way `key>=lo` / `key<=hi` match
            nums = [min(v) for v in (values(ctx, f.home, field.key, r) for r in match_rows(ctx, f.home, node)) if v]
            options = [{"value": v, "label": l, "count": sum(1 for n in nums if (lo is None or n >= lo) and (hi is None or n <= hi))}
                       for v, l, lo, hi in DAY_PRESETS]
        else:
            items = _facet_items(ctx, ent, field, match_rows(ctx, f.home, node), 200)
            if f.kind == "bool":
                options = [{"value": "yes" if i["value"] == "Yes" else "no", "label": f.yes if i["value"] == "Yes" else f.no, "count": i["count"]} for i in items]
            else:
                rank = {o: n for n, o in enumerate(field.options)}
                items.sort(key=lambda i: rank.get(i["value"], len(rank)))          # severity order; others stay by count
                options = [{"value": i["value"], "label": i["value"].replace("_", " "), "count": i["count"]} for i in items]
        reach = {k: filter_reach(f.key, k, ctx.can) for k in keys}
        filters.append({"key": f.key, "field": field.key, "label": f.label, "kind": f.kind, "prefix": f.prefix, "home": f.home,
                        "counts": _words(f.home, 2), "options": options, "applies": [k for k in keys if reach[k]],
                        "reach": {k: v for k, v in reach.items() if v}})      # "own" or the relation the filter rides on
    return {"types": types, "filters": filters}


def _explore_link(ctx: Ctx, text: Optional[str]) -> List[Dict[str, Any]]:
    """`N assets` chip for a user / department / team row."""
    if not text or not ctx.can(ENTITIES["assets"].permission):
        return []
    try:
        n = len(match_rows(ctx, "assets", build_tree(parse(text), "assets", ctx.can)))
    except (QueryError, PermissionError):
        return []
    return [{"rel": "assets", "count": n, "label": "asset" if n == 1 else "assets", "q": text}] if n else []
