"""Workflow template library — CAIVA-authored starting points, NEVER auto-installed.

A user picks a template in the UI ("Use template"); that creates their own workflow,
DISABLED, which they review (pick approvers / recipients) and enable. Templates that
need people leave those fields empty on purpose, so validation asks for them.

Templates are written with small helpers: `chain` lays out nodes top-to-bottom and
branches side by side, so each template is just its steps and edges.
"""
from __future__ import annotations

from typing import Dict, List, Optional

# ── graph helpers ──────────────────────────────────────────────────────────


def T(label: str = "Trigger") -> dict:
    return {"id": "trigger", "type": "trigger", "label": label, "config": {}}


def act(id_: str, label: str, action: str, **params) -> dict:
    return {"id": id_, "type": "action", "label": label, "config": {"action": action, "params": params}}


def cond(id_: str, label: str, *rules, match: str = "all") -> dict:
    return {"id": id_, "type": "condition", "label": label,
            "config": {"match": match, "rules": [{"field": f, "op": o, "value": v} for f, o, v in rules]}}


def switch(id_: str, label: str, value: str, cases: List[str]) -> dict:
    return {"id": id_, "type": "switch", "label": label, "config": {"value": value, "cases": cases}}


def wait(id_: str, label: str, amount: float, unit: str) -> dict:
    return {"id": id_, "type": "wait", "label": label, "config": {"amount": amount, "unit": unit}}


def approval(id_: str, label: str, title: str, message: str = "", timeout_hours: Optional[float] = None,
             on_timeout: str = "reject") -> dict:
    cfg = {"approver_user_ids": [], "title": title, "message": message, "on_timeout": on_timeout}
    if timeout_hours:
        cfg["timeout_hours"] = timeout_hours
    return {"id": id_, "type": "approval", "label": label, "config": cfg}


def each(id_: str, label: str, items: str) -> dict:
    return {"id": id_, "type": "for_each", "label": label, "config": {"items": items}}


def end(id_: str = "end", label: str = "Done") -> dict:
    return {"id": id_, "type": "end", "label": label, "config": {}}


def E(source: str, target: str, label: str = "") -> dict:
    return {"source": source, "target": target, "label": label}


def _layout(nodes: List[dict], edges: List[dict]) -> None:
    """Depth from the trigger -> y; siblings at the same depth spread on x."""
    depth = {"trigger": 0}
    queue = ["trigger"]
    while queue:
        cur = queue.pop(0)
        for e in edges:
            if e["source"] == cur and e["target"] not in depth:
                depth[e["target"]] = depth[cur] + 1
                queue.append(e["target"])
    rows: Dict[int, List[str]] = {}
    for n in nodes:
        rows.setdefault(depth.get(n["id"], max(depth.values(), default=0) + 1), []).append(n["id"])
    for d, ids in rows.items():
        for i, nid in enumerate(ids):
            n = next(x for x in nodes if x["id"] == nid)
            n["position"] = {"x": (i - (len(ids) - 1) / 2) * 280, "y": d * 150}


def graph(nodes: List[dict], edges: List[dict]) -> dict:
    _layout(nodes, edges)
    return {"nodes": nodes, "edges": edges}


def tpl(key: str, name: str, module: str, description: str, *, trigger_type: str, nodes: List[dict],
        edges: List[dict], event: Optional[str] = None, filter_rules: Optional[list] = None,
        match: str = "all", cron: Optional[str] = None, setup: Optional[List[str]] = None) -> dict:
    return {"key": key, "name": name, "module": module, "description": description,
            "trigger_type": trigger_type, "trigger_event": event,
            "trigger_filter": {"match": match, "rules": [{"field": f, "op": o, "value": v} for f, o, v in (filter_rules or [])]},
            "schedule_cron": cron, "graph": graph(nodes, edges), "setup": setup or []}


TEMPLATES: List[dict] = []  # filled in templates_library.py


def get(key: str) -> Optional[dict]:
    return next((t for t in TEMPLATES if t["key"] == key), None)
