"""AI & LLM Overview (plan §8.26): one read over the AI inventory rows, plus what the evaluations and the customer AI
gateway say about them. Also an item's "activity": its model connections, latest evaluation per model and gateway
traffic + health for its routes.

Counting rule (agreed with the GRC UI session): AI items are counted as AI items only. Nothing here is an asset
total; a host counts once under "hosts with AI" and never adds to the inventory's numbers.
Never returned: prompt or reply text, experiment errors or system prompts, user names from event payloads.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from .repo_scan import NOT_SDK_CATEGORIES

logger = logging.getLogger(__name__)

HIGH_RISK = 50                       # Risk Posture's Elevated band and above (aiApi.ts riskBand)
CLOUD_CATEGORIES = ("cloud_ai_service", "cloud_ai_platform")
TREND_WEEKS = 12
MAX_HOSTS = 500
EVENTS = ("ai.tool_detected", "ai.runtime_exposed", "ai.model_added", "ai.evaluation_failed")
EVENT_FIELDS = ("host_asset_id", "host_name", "key", "name", "category", "exposed", "port", "model",
                "experiment_id", "experiment_name", "failed_metrics")      # never "users"
GOVERNANCE_EVENTS = ("ai.evaluation_failed",)
RECENT_EVENTS = 50                   # the card scrolls; "View all" lists every one returned
WINDOWS = {"24h": timedelta(hours=24), "7d": timedelta(days=7)}
# model name -> family; first match wins (embedding first: "text-embedding-3" is not a GPT chat model)
FAMILIES = [(re.compile(p, re.I), label) for p, label in (
    (r"embed|bge-|e5-|minilm", "Embedding"), (r"claude", "Claude"), (r"gpt|chatgpt|(^|[^a-z])o[1345]($|[-:])", "GPT (OpenAI)"),
    (r"llama", "Llama"), (r"mistral|mixtral|codestral|ministral|pixtral", "Mistral"), (r"gemma", "Gemma"),
    (r"gemini", "Gemini"), (r"qwen", "Qwen"), (r"(^|[^a-z])phi", "Phi"), (r"deepseek", "DeepSeek"),
    (r"command-?r|cohere", "Command (Cohere)"), (r"grok", "Grok"), (r"falcon", "Falcon"), (r"titan|nova-", "Amazon"),
    (r"stable-?diffusion|sdxl|flux", "Image (diffusion)"), (r"whisper", "Whisper"))]
OS_LABEL = {"windows": "Windows", "linux": "Linux", "macos": "macOS", "darwin": "macOS"}


def family(model: str) -> str:
    return next((label for rx, label in FAMILIES if rx.search(model or "")), "Other")


def unapproved(r: Dict[str, Any]) -> bool:
    """Rejected or not reviewed where a decision matters: the register's "Not approved" (aiApi.ts isUnapproved)."""
    applies = r["needs_approval"] or ("repo" in r["sources"] and r["category"] not in NOT_SDK_CATEGORIES)
    return applies and r["approval"]["status"] in ("unreviewed", "rejected")


def _dt(s: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).replace(tzinfo=None) if s else None
    except ValueError:
        return None


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def _platform(r: Dict[str, Any], host) -> str:
    if host is None:
        return "AI gateway" if "gateway" in r["sources"] else "Telemetry (host not linked)"
    os_ = OS_LABEL.get((host.os_family or "").lower())
    if os_:
        return os_
    if "cloud" in r["sources"]:
        return "Cloud account"
    if "repo" in r["sources"]:
        return "Code repository"
    return "Other / unknown"


def _count(rows: Iterable[Dict[str, Any]], keys: Callable[[Dict[str, Any]], Iterable[str]]) -> List[Dict[str, Any]]:
    out: Dict[str, int] = {}
    for r in rows:
        for k in set(keys(r)):
            out[k] = out.get(k, 0) + 1
    return [{"key": k, "count": n} for k, n in sorted(out.items(), key=lambda kv: (-kv[1], kv[0].lower()))]


def _best_effort(db: Session, what: str, fn: Callable[[], Any]) -> Any:
    """A section whose tables are missing or unreadable answers None; the rest of the page still loads."""
    try:
        with db.begin_nested():
            return fn()
    except Exception:  # noqa: BLE001
        logger.warning("AI overview: %s not read", what, exc_info=True)
        return None


def _model_names(r: Dict[str, Any]) -> set:
    """The item's own models (served, stored or routed), lower-cased."""
    return {m["name"].lower() for m in r["models"] if isinstance(m, dict) and m.get("name")}


def _usage_models(db: Session, tid: int) -> Dict[str, set]:
    """Models seen in AI usage (AI Observability sources: chats read on a host, telemetry), per AI item they are linked
    to ("{host_id}:{key}"). Unlinked sources ("otel:{id}") are AI items of their own and carry their models already."""
    from grc.modules.ai_observability.models import AiObsSource as S
    out: Dict[str, set] = {}
    for ref, models in db.query(S.ai_item_ref, S.models_seen).filter(S.tenant_id == tid, S.ai_item_ref.isnot(None)):
        if ref.startswith("otel:") or not isinstance(models, list):
            continue
        out.setdefault(ref, set()).update(str(m).lower() for m in models if m)
    return out


def _compact(r: Dict[str, Any], host, used: set) -> Dict[str, Any]:
    return {"id": r["id"], "name": r["name"], "key": r["key"], "category": r["category"],
            "category_label": r["category_label"], "host_asset_id": r["host_asset_id"], "host_name": r["host_name"],
            "risk": r["risk"], "exposed": r["exposed"], "running": r["running"], "approval": r["approval"]["status"],
            "needs_approval": r["needs_approval"], "unapproved": unapproved(r), "sources": r["sources"],
            "provider": r["provider"] if r["provider"] and r["provider"] != "various" else None,
            "platform": _platform(r, host), "model_count": r["model_count"],
            "families": sorted({family(m) for m in _model_names(r) | used}),
            "first_seen": r["first_seen"], "last_seen": r["last_seen"]}


def _trend(rows: List[Dict[str, Any]], now: datetime) -> List[Dict[str, Any]]:
    """Per week: AI items first found, items no longer seen, and items present at the week's end."""
    start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    weeks = [start - timedelta(weeks=i) for i in range(TREND_WEEKS - 1, -1, -1)]
    # an item with no first-seen date counts as present all along; a removed one with no date as gone all along
    seen = [(_dt(r["first_seen"]), (_dt(r["removed_at"]) or datetime.min) if r["status"] == "removed" else None)
            for r in rows]
    out = []
    for w in weeks:
        end = w + timedelta(weeks=1)
        out.append({"week": _iso(w),
                    "found": sum(1 for f, _ in seen if f and w <= f < end),
                    "removed": sum(1 for _, x in seen if x and w <= x < end),
                    "present": sum(1 for f, x in seen if (f is None or f < end) and not (x and x < end))})
    return out


def _events(db: Session, tid: int, governance: bool) -> List[Dict[str, Any]]:
    from grc.modules.workflows.models import WfEvent
    names = EVENTS if governance else tuple(n for n in EVENTS if n not in GOVERNANCE_EVENTS)
    q = (db.query(WfEvent).filter(WfEvent.tenant_id == tid, WfEvent.name.in_(names))
         .order_by(WfEvent.created_at.desc(), WfEvent.id.desc()).limit(RECENT_EVENTS))
    out = []
    for e in q:
        p = e.payload if isinstance(e.payload, dict) else {}
        item = {k: p[k] for k in EVENT_FIELDS if k in p}
        if p.get("host_asset_id") and p.get("key"):
            item["item_id"] = f"{p['host_asset_id']}:{p['key']}"
        out.append({"id": e.id, "event": e.name, "at": _iso(e.created_at), **item})
    return out


def _evaluations(db: Session, tid: int) -> Dict[str, Any]:
    """The latest completed evaluation of each (connection, model): how many pass / fail its gate, plus the
    latest experiments of any status."""
    from grc.modules.ai_evaluations.models import AiEvalExperiment as E
    latest: Dict[tuple, Any] = {}
    for e in (db.query(E).filter(E.tenant_id == tid, E.status == "completed")
              .order_by(E.completed_at.desc(), E.id.desc()).limit(2000)):
        latest.setdefault((e.target_connection_id, e.target_model), e)
    gates = {"pass": 0, "fail": 0, "incomplete": 0}
    for e in latest.values():
        gates[e.gate if e.gate in gates else "incomplete"] += 1
    active = db.query(E.id).filter(E.tenant_id == tid, E.status.in_(("queued", "running"))).count()
    recent = db.query(E).filter(E.tenant_id == tid).order_by(E.created_at.desc(), E.id.desc()).limit(6).all()
    return {"models": len(latest), **gates, "active": active, "recent": [evaluation_view(e) for e in recent]}


def evaluation_view(e) -> Dict[str, Any]:
    """An experiment's verdict: names, gate and metric means only (no prompts, outputs or error text)."""
    summary = e.summary or {}
    return {"experiment_id": e.id, "name": e.name, "status": e.status, "gate": e.gate, "model": e.target_model,
            "connection_id": e.target_connection_id, "connection": e.target_connection_name,
            "provider": e.target_provider, "pass_rate": e.pass_rate, "completed_at": _iso(e.completed_at),
            "failed": [m.get("name") or k for k, m in summary.items() if m.get("pass") is False],
            "metrics": [{"key": k, "name": m.get("name") or k, "mean": m.get("mean"), "threshold": m.get("threshold"),
                         "direction": m.get("direction"), "pass": m.get("pass")} for k, m in summary.items()]}


def _gateway(db: Session, tid: int, now: datetime) -> Dict[str, Any]:
    """7-day totals against the 7 days before, an hourly timeline and the health of each ENABLED route."""
    from grc.ai_gateway.customer import health, stats
    from grc.ai_gateway.customer.models import AiGatewayRoute
    span = WINDOWS["7d"]
    since = now - span
    f = stats._window(tid, since, now)
    b = stats._bucket(db, "hour").label("b")
    per = {stats._as_dt(g[0]): row for g, row in stats._grouped(db, f, [b]).items()}
    keep = ("requests", "errors", "tokens_in", "tokens_out", "cost_usd")
    t, timeline = since.replace(minute=0, second=0, microsecond=0), []
    while t <= now:
        row = per.get(t, stats._empty())
        timeline.append({"t": stats.iso(t), **{k: row[k] for k in keep}})
        t += timedelta(hours=1)
    enabled = [n for (n,) in db.query(AiGatewayRoute.name).filter(AiGatewayRoute.tenant_id == tid,
                                                                    AiGatewayRoute.enabled.is_(True))]
    routes = [r for r in health._dimension(db, tid, "route", now, {(n,): n for n in enabled}, always=True)
              if r["id"] in enabled]          # no disabled / deleted routes, no "(none)" group
    by_status: Dict[str, int] = {}
    for r in routes:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    return {"range": "7d", "totals": stats._grouped(db, f, []).get((), stats._empty()),
            "previous": stats._grouped(db, stats._window(tid, since - span, since), []).get((), stats._empty()),
            "timeline": timeline,
            "routes": [{k: r[k] for k in ("id", "label", "status", "requests", "error_rate", "p95_ms", "last_success",
                                          "last_error")} for r in routes],
            "health": by_status, "thresholds": health.THRESHOLDS}


def summary(db: Session, tid: int, rows: List[Dict[str, Any]], hosts: list, governance: bool = False,
            now: Optional[datetime] = None) -> Dict[str, Any]:
    """The dashboard: rows = the AI inventory rows of every status (hosts + gateway routes). Without AI
    governance (assets:ai_governance:view) the evaluations and gateway parts are left out."""
    now = now or datetime.utcnow()
    host_by = {h.id: h for h in hosts}
    present = [r for r in rows if r["status"] == "present"]
    usage = _best_effort(db, "models seen in AI usage", lambda: _usage_models(db, tid)) or {}
    used = {r["id"]: usage.get(r["id"], set()) for r in present}
    items = [_compact(r, host_by.get(r["host_asset_id"]), used[r["id"]]) for r in present]
    own = {r["id"]: _model_names(r) for r in present}
    on_items = set().union(*own.values())
    in_use = set().union(*used.values())
    on_hosts = [i for i in items if i["host_asset_id"]]
    hosts_out: Dict[int, Dict[str, Any]] = {}
    for i in on_hosts:
        h = hosts_out.setdefault(i["host_asset_id"], {
            "host_asset_id": i["host_asset_id"], "host_name": i["host_name"], "platform": i["platform"],
            "host_ip": host_by[i["host_asset_id"]].ip_address if i["host_asset_id"] in host_by else None,
            "items": 0, "max_risk": 0.0, "exposed": 0, "unapproved": 0, "item_ids": []})
        h["items"] += 1
        h["max_risk"] = max(h["max_risk"], i["risk"])
        h["exposed"] += i["exposed"]
        h["unapproved"] += i["unapproved"]
        h["item_ids"].append(i["id"])
    ranked = sorted(hosts_out.values(), key=lambda h: (-h["max_risk"], -h["exposed"], -h["items"], (h["host_name"] or "").lower()))
    model_names: Dict[str, set] = {}
    for m in on_items | in_use:
        model_names.setdefault(family(m), set()).add(m)
    top = ranked[:MAX_HOSTS]
    shown = {i for h in top for i in h["item_ids"]}
    tool_cats = {i["category"]: i["category_label"] for i in items if i["needs_approval"]}
    by_family = sorted(({"key": f, "count": len(n), "items": sum(1 for i in items if f in i["families"])}
                        for f, n in model_names.items()), key=lambda x: (-x["count"], x["key"].lower()))
    return {
        "as_of": _iso(now),
        # models: distinct names held / served / routed by AI items (models_on_items) or seen in their AI usage (models_in_use)
        "kpis": {"items": len(items), "tools": sum(1 for i in items if i["needs_approval"]),
                 "models": len(on_items | in_use), "models_on_items": len(on_items), "models_in_use": len(in_use),
                 "with_models": sum(1 for i in items if i["model_count"]),
                 "model_entries": sum(r["model_count"] for r in present), "hosts": len(hosts_out),
                 "running": sum(1 for i in items if i["running"]), "exposed": sum(1 for i in items if i["exposed"]),
                 "unapproved": sum(1 for i in items if i["unapproved"]),
                 "high_risk": sum(1 for i in items if i["risk"] >= HIGH_RISK),
                 "cloud": sum(1 for i in items if i["category"] in CLOUD_CATEGORIES),
                 "gateway_routes": sum(1 for i in items if "gateway" in i["sources"]),
                 "removed": len(rows) - len(present)},
        "by_category": [{**c, "label": next(i["category_label"] for i in items if i["category"] == c["key"])}
                        for c in _count(items, lambda i: [i["category"]])],
        "by_provider": _count(items, lambda i: [i["provider"] or "Various / unknown"]),
        "by_family": by_family,
        "by_platform": _count(items, lambda i: [i["platform"]]),
        "by_source": _count(items, lambda i: i["sources"]),
        "by_approval": _count([i for i in items if i["needs_approval"] or i["approval"] != "unreviewed"], lambda i: [i["approval"]]),
        "tool_categories": [{"key": k, "label": v} for k, v in sorted(tool_cats.items())],
        "hosts": top, "hosts_total": len(ranked),
        # only what the page can show: the returned hosts' items and the gateway routes
        "items": sorted((i for i in items if i["id"] in shown or not i["host_asset_id"]), key=lambda i: -i["risk"]),
        "trend": _trend(rows, now),
        "events": _best_effort(db, "events", lambda: _events(db, tid, governance)),
        "governance": governance,
        **({"evaluations": _best_effort(db, "evaluations", lambda: _evaluations(db, tid)),
            "gateway": _best_effort(db, "gateway", lambda: _gateway(db, tid, now))} if governance else {}),
    }


# ─── one item: connections, evaluations, gateway traffic ─────────────────────

def _traffic(db: Session, tid: int, names: List[str], now: datetime) -> Dict[str, Any]:
    from grc.ai_gateway.customer import health, stats
    R = stats.R
    windows = {}
    for w, span in WINDOWS.items():
        f = [*stats._window(tid, now - span, now), R.route_name.in_(names)]
        per = stats._grouped(db, f, [R.route_name])
        windows[w] = {"total": stats._grouped(db, f, []).get((), stats._empty()),
                      "routes": {g[0]: row for g, row in per.items()}}
    rows = health._dimension(db, tid, "route", now, {(n,): n for n in names}, always=True)
    return {"windows": windows, "health": {r["id"]: r for r in rows if r["id"] in names},
            "thresholds": health.THRESHOLDS}


def activity(db: Session, tid: int, row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Everything linked to one AI inventory row: connections made from it (ai_item_ref) or, for a gateway route,
    the route's connection; the latest completed evaluation per model; and the gateway routes on those
    connections with their traffic (24 h, 7 d) and health. Tenant-scoped; metadata only."""
    from grc.ai_gateway.customer.models import AiGatewayRoute
    from grc.modules.ai_evaluations.models import AiEvalExperiment as E
    from grc.modules.ai_models.models import AiModelConnection as C
    from grc.modules.ai_models.service import view
    now = now or datetime.utcnow()
    gw = row.get("gateway") or {}
    conns = db.query(C).filter(C.tenant_id == tid, C.ai_item_ref == row["id"]).all()
    if gw.get("connection_id") and gw["connection_id"] not in {c.id for c in conns}:
        conns += db.query(C).filter(C.tenant_id == tid, C.id == gw["connection_id"]).all()
    ids = [c.id for c in conns]
    q = db.query(E).filter(E.tenant_id == tid, E.status == "completed")
    q = q.filter((E.ai_item_ref == row["id"]) | E.target_connection_id.in_(ids)) if ids else q.filter(E.ai_item_ref == row["id"])
    latest: Dict[tuple, Any] = {}
    for e in q.order_by(E.completed_at.desc(), E.id.desc()).limit(500):
        latest.setdefault((e.target_connection_id, e.target_model), e)
    routes = db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == tid, AiGatewayRoute.connection_id.in_(ids)).all() \
        if ids else []
    if gw.get("route_id") and gw["route_id"] not in {r.id for r in routes}:
        routes += db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == tid, AiGatewayRoute.id == gw["route_id"]).all()
    traffic = _traffic(db, tid, [r.name for r in routes], now) if routes else None
    keep = ("id", "name", "provider", "provider_label", "models", "source", "ai_item_ref", "created_at")
    return {
        "item_id": row["id"], "as_of": _iso(now),
        "connections": [{k: v for k, v in view(c).items() if k in keep} for c in conns],
        "evaluations": [evaluation_view(e) for e in latest.values()],
        "routes": [{"id": r.id, "name": r.name, "model": r.model, "connection_id": r.connection_id,
                    "enabled": bool(r.enabled), "item_id": f"gateway:{r.id}",
                    "last_24h": traffic["windows"]["24h"]["routes"].get(r.name) if traffic else None,
                    "last_7d": traffic["windows"]["7d"]["routes"].get(r.name) if traffic else None,
                    "health": traffic["health"].get(r.name) if traffic else None} for r in routes],
        "traffic": {w: traffic["windows"][w]["total"] for w in WINDOWS} if traffic else None,
        "health_thresholds": traffic["thresholds"] if traffic else None,
    }
