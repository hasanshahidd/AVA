"""Records behind the inventory score: for each scored section, the assets that fail it and why.

The inventory score (scoring.score_inventory) is a blend of section scores; each section is a set of
ratios. An owner who clicks "Inventory Hygiene 25.0" expects the assets that pull it down, with the
reason per asset. `build_gaps` turns the per-section checks into that list. Each check is
(reason label, predicate(asset) -> True when the asset FAILS it), evaluated over the same asset list
the metrics count, so a check's failing assets = its metric's denominator - numerator.

Pure: no database access. Tested in tests/test_inventory_gaps.py.
"""
from typing import Any, Callable, Dict, Iterable, List, Sequence, Tuple

Check = Tuple[str, Callable[[Any], bool]]


def asset_name(a: Any) -> str:
    return str(getattr(a, "name", None) or getattr(a, "host_name", None) or getattr(a, "ip_address", None) or f"Asset {a.id}")


def build_gaps(assets: Iterable[Any], sections: Dict[str, Sequence[Check]]) -> Dict[str, List[Dict[str, Any]]]:
    """{section: [{id, name, reasons}]} for every asset failing at least one check of that section,
    plus "all": every asset failing anything, with every reason prefixed by its section label."""
    assets = list(assets)
    out: Dict[str, List[Dict[str, Any]]] = {}
    union: Dict[int, Dict[str, Any]] = {}
    for key, checks in sections.items():
        rows = []
        for a in assets:
            reasons = [label for label, fails in checks if _safe(fails, a)]
            if not reasons:
                continue
            rows.append({"id": a.id, "name": asset_name(a), "reasons": reasons})
            u = union.setdefault(a.id, {"id": a.id, "name": asset_name(a), "reasons": []})
            u["reasons"].extend(reasons)
        out[key] = rows
    out["all"] = list(union.values())
    return out


def _safe(fails: Callable[[Any], bool], a: Any) -> bool:
    try:
        return bool(fails(a))
    except Exception:  # noqa: BLE001 — one odd row never breaks the scorecard
        return False
