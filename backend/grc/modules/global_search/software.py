"""The Software register (Inventory -> Software): every software title installed across the inventory, read
from the search engine's own `packages` rows and relations, so a number here is the total of the matching
Explore query and of the drawer it opens.

One row per title (package name, case-insensitive). Per version: the assets that have it and the open findings
IN it (data._packages_findings: on an asset that has it AND the finding's title or CPE names the product).
Per host: what "Track as asset" needs (the setup-software key, the child asset when already tracked).
"""
from __future__ import annotations

from typing import Any, Dict, List

from .data import Ctx, product_of
from .engine import related
from .schema import ENTITIES

# The rule in words, shown under the register's vulnerabilities column (owner: state the link basis plainly).
VULN_BASIS = ("A vulnerability counts as in this software when it was found on an asset that has the software installed "
              "and the finding names the product, in its title or in its CPE.")


def software_register(ctx: Ctx) -> Dict[str, Any]:
    if not ctx.can(ENTITIES["packages"].permission):
        raise PermissionError(ENTITIES["packages"].plural)
    # once per row store (router._ctx: same database + tenants + grants, 30 s; ?fresh=1 after a title was tracked)
    return ctx.memo("software_register", lambda: _build(ctx))


def _build(ctx: Ctx) -> Dict[str, Any]:
    with_vulns = ctx.can(ENTITIES["findings"].permission)
    assets = ctx.index("assets")
    titles: Dict[str, Dict[str, Any]] = {}
    for p in ctx.rows("packages"):
        name, version, publisher = p["pkg"][0]
        key = name.lower()
        t = titles.setdefault(key, {"key": key, "name": name, "product": product_of(name), "publishers": [],
                                    "versions": [], "asset_ids": set(), "finding_ids": set(), "hosts": []})
        if publisher and publisher not in t["publishers"]:
            t["publishers"].append(publisher)
        aids = sorted(p["asset_ids"])
        fids = sorted(related(ctx, "packages", "findings", p["id"])) if with_vulns else []
        t["versions"].append({"id": p["id"], "version": version, "asset_ids": aids, "finding_ids": fids})
        t["asset_ids"].update(aids)
        t["finding_ids"].update(fids)
    sw_of: Dict[tuple, list] = {}   # (asset id, title key) -> its installed entries: one pass, not one per title
    for aid in {a for t in titles.values() for a in t["asset_ids"]}:
        for e in assets[aid].get("sw") or ():
            sw_of.setdefault((aid, e[0]), []).append(e)
    for t in titles.values():
        for aid in sorted(t["asset_ids"]):
            host = assets[aid]
            for item in sw_of.get((aid, t["key"]), ()):
                lname, version, sw_key, promoted, bench = item[:5]
                child = assets.get(promoted) if promoted else None
                t["hosts"].append({
                    "asset_id": aid, "asset_name": host["title"], "version": version, "software_key": sw_key,
                    "benchmark": bench, "tracked_asset_id": promoted,
                    "tracked_asset_name": child["title"] if child else None,
                    "login_pending": bool(item[5]) if len(item) > 5 else False,
                })
        t["versions"].sort(key=lambda v: v["version"])
    rows: List[Dict[str, Any]] = []
    for t in sorted(titles.values(), key=lambda x: x["name"].lower()):
        rows.append({**t, "asset_ids": sorted(t["asset_ids"]),
                     "finding_ids": sorted(t["finding_ids"]) if with_vulns else None,
                     "tracked": sum(1 for h in t["hosts"] if h["tracked_asset_id"])})
    return {"rows": rows, "total": len(rows), "with_vulns": with_vulns, "vuln_basis": VULN_BASIS}
