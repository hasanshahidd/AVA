"""The agent graph's detail, added to stats.graph's nodes (never instead of them): the sessions that used each node (count
and the latest few), the people whose sessions they were, the web hosts / shell programs / MCP servers an app's sessions
reached (local usage only), and the rule hits on each app, tool and model in the range."""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Dict, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import stats
from .models import AiObsRuleHit, AiObsSession, AiObsSpan, AiObsTurn

RECENT = 5           # latest sessions listed per node
TOP = 15             # web hosts / commands / MCP servers kept per app


def _node_key(kind: str, model: Optional[str], tool: Optional[str], name: str, agent: Optional[str]) -> Optional[str]:
    """The graph node a step counts towards (stats.graph's ids)."""
    if kind == "chat" and model:
        return f"model:{model}"
    if kind == "execute_tool":
        return f"tool:{tool or name}"
    if kind == "invoke_agent" and agent:
        return f"agent:{agent}"
    return None


def enrich(db: Session, tid: int, rng: str, g: Dict[str, Any], source_id: Optional[int] = None,
           stream: Optional[str] = None, agent: Optional[str] = None, host_id: Optional[int] = None) -> Dict[str, Any]:
    since, until, _ = stats.window(rng)
    sids = stats.scope_ids(db, tid, source_id, stream, host_id)
    S, T = AiObsSpan, AiObsTurn
    q = (db.query(S.kind, S.model, S.tool_name, S.name, S.agent_name, T.session_id, T.source_id, func.max(T.started_at))
         .join(T, T.id == S.turn_id).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until))
    q = stats._scoped(q, tid, since, sids, agent).group_by(S.kind, S.model, S.tool_name, S.name, S.agent_name,
                                                          T.session_id, T.source_id)
    last: Dict[str, Dict[int, Any]] = defaultdict(dict)           # node id -> {session id: latest turn start}
    for kind, model, tool, name, ag, sess, src, at in q.limit(stats.ROW_CAP).all():
        for key in (_node_key(kind, model, tool, name, ag), f"source:{src}"):
            if key and (sess not in last[key] or at > last[key][sess]):
                last[key][sess] = at
    nodes = {n["id"]: n for n in g["nodes"]}
    shown: set = set()
    for nid, n in nodes.items():
        seen = last.get(nid, {})
        n["sessions"] = len(seen)
        n["recent_sessions"] = [s for s, _ in sorted(seen.items(), key=lambda kv: kv[1], reverse=True)[:RECENT]]
        shown.update(n["recent_sessions"])
    roots = {int(nid.split(":", 1)[1]): n for nid, n in nodes.items() if nid.startswith("source:") and nid[7:].isdigit()}
    _apps(db, tid, since, until, roots)
    _hits(db, tid, since, until, roots, nodes)
    g["sessions"] = _session_rows(db, tid, shown)
    return g


def _apps(db: Session, tid: int, since, until, roots: Dict[int, Dict[str, Any]]) -> None:
    """Per app: the people whose sessions it ran, and what those sessions reached (from local usage's activity)."""
    X = AiObsSession
    acc = {sid: {"users": Counter(), "web": Counter(), "commands": Counter(), "mcp": Counter()} for sid in roots}
    if roots:
        rows = (db.query(X.source_id, X.user_name, X.activity)
                .filter(X.tenant_id == tid, X.source_id.in_(list(roots)), X.last_at >= since, X.started_at < until,
                        X.merged_into.is_(None)).limit(stats.ROW_CAP).all())
        for src, user, act in rows:
            a = acc[src]
            if user:
                a["users"][user] += 1
            for bucket in ("web", "commands", "mcp"):
                v = (act or {}).get(bucket)
                if isinstance(v, dict):
                    a[bucket].update({str(k): int(c) for k, c in v.items() if isinstance(c, (int, float))})
    for sid, n in roots.items():
        a = acc[sid]
        n["users"] = [u for u, _ in a["users"].most_common(TOP)]
        for bucket in ("web", "commands", "mcp"):
            n[bucket] = [{"name": k, "count": c} for k, c in a[bucket].most_common(TOP)]


def _hits(db: Session, tid: int, since, until, roots: Dict[int, Dict[str, Any]], nodes: Dict[str, Dict[str, Any]]) -> None:
    """Rule hits in the range: per app by rule, and on the tool / model a risky-tool or model rule named."""
    for n in nodes.values():
        n["rule_hits"] = 0
    if not roots:
        return
    H = AiObsRuleHit
    rows = (db.query(H.source_id, H.rule, H.subject, func.count(H.id))
            .filter(H.tenant_id == tid, H.created_at >= since, H.created_at < until, H.source_id.in_(list(roots)),
                    H.superseded.is_(False))   # hits the stricter leak rules replaced don't count
            .group_by(H.source_id, H.rule, H.subject).all())
    for n in roots.values():
        n["hits_by_rule"] = {}
    for src, rule, subject, c in rows:
        root = roots[src]
        root["rule_hits"] += c
        root["hits_by_rule"][rule] = root["hits_by_rule"].get(rule, 0) + c
        target = {"risky_tool": f"tool:{subject}", "model_allowlist": f"model:{subject}"}.get(rule)
        if target in nodes:
            nodes[target]["rule_hits"] += c


def _session_rows(db: Session, tid: int, ids: set) -> Dict[int, Dict[str, Any]]:
    if not ids:
        return {}
    X = AiObsSession
    rows = (db.query(X.id, X.title, X.user_name, X.last_at, X.turns)
            .filter(X.tenant_id == tid, X.id.in_(list(ids))).all())
    return {r.id: {"title": r.title, "user_name": r.user_name, "last_at": stats.iso(r.last_at), "turns": r.turns}
            for r in rows}

