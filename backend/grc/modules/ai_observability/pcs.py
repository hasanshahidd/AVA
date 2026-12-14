"""AI Observability > PCs: per PC (inventory asset), every piece of AI evidence CAIVA holds for it, side by side.

  keys      AI provider keys found on it (grc_ai_key_sightings: fingerprint + last 4 only), matched to a bank account
  traffic   which program talked to which AI service (network watch, grc_ai_obs_net_usage)
  gateway   its calls through the AI gateway (metadata and guardrail names only) and calls the gateway refused
  apps      AI apps read on it (grc_ai_obs_sources) with their chats (listed sessions only) and rule hits

Read only. Never a key (none is stored) and never captured text: chats link to the session page, gateway calls to
the request log, which keep their own permission for the text."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, case, distinct, exists, func, or_, select, union_all
from sqlalchemy.orm import Session

from .models import AiObsNetUsage, AiObsRuleHit, AiObsSession, AiObsSource, AiObsTurn
from .net_usage import AI_SERVICES, SOURCE_NAME as NET_SOURCE, usage as net_usage
from .stats import iso, source_label

DEFAULT_DAYS = 30
MAX_DAYS = 90
PAGE_MAX = 50
GATEWAY_ROWS = 50
REFUSED_ROWS = 20


def _like(text: str) -> str:
    return "%" + text.strip()[:100].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _blocked(R):
    return or_(R.guardrail_decision == "blocked", R.outcome == "blocked")


def _evidence(tid: int, since: datetime):
    """(host id, last seen) for every PC with AI evidence: apps and keys at any time, traffic in the window.
    Each table is grouped by PC first, so the union stays one row per PC per table."""
    from grc.ai_gateway.customer.models import AiGatewayRefusal as F, AiGatewayRequest as R
    from grc.modules.ai_keys.models import AiKeySighting as K
    S, N = AiObsSource, AiObsNetUsage
    parts = [
        select(S.host_asset_id.label("h"), func.max(S.last_seen).label("at"))
        .where(S.tenant_id == tid, S.host_asset_id.isnot(None)).group_by(S.host_asset_id),
        select(K.host_asset_id, func.max(K.last_seen)).where(K.tenant_id == tid).group_by(K.host_asset_id),
        select(N.host_asset_id, func.max(N.last_seen))
        .where(N.tenant_id == tid, N.last_seen >= since, N.day >= since.date()).group_by(N.host_asset_id),
        select(R.host_asset_id, func.max(R.created_at))
        .where(R.tenant_id == tid, R.host_asset_id.isnot(None), R.created_at >= since).group_by(R.host_asset_id),
        select(F.host_asset_id, func.max(F.last_at))
        .where(F.tenant_id == tid, F.host_asset_id.isnot(None), F.last_at >= since).group_by(F.host_asset_id),
    ]
    u = union_all(*parts).subquery()
    return select(u.c.h, func.max(u.c.at).label("last")).group_by(u.c.h).subquery()


def _counts(db: Session, tid: int, ids: List[int], since: datetime) -> Dict[int, Dict[str, Any]]:
    """The list's columns for one page of PCs (at most PAGE_MAX): grouped in SQL, per table."""
    from grc.ai_gateway.customer.models import AiGatewayRefusal as F, AiGatewayRequest as R
    from grc.modules.ai_keys.models import AiKeySighting as K
    S, N, Se = AiObsSource, AiObsNetUsage, AiObsSession
    out: Dict[int, Dict[str, Any]] = {i: {"apps": [], "key_providers": set(), "keys": 0, "services": set(), "gateway_calls": 0,
                                          "gateway_blocked": 0, "refused": 0, "chats": 0, "source_name": None,
                                          "source_ip": None} for i in ids}
    for h, agent, service, hname, hip in (db.query(S.host_asset_id, S.agent_name, S.service_name, S.host_name, S.host_ip)
                                          .filter(S.tenant_id == tid, S.host_asset_id.in_(ids))):
        o = out[h]
        o["source_name"], o["source_ip"] = o["source_name"] or hname, o["source_ip"] or hip
        if service != NET_SOURCE and (agent or service) not in o["apps"]:
            o["apps"].append(agent or service)
    for h, provider, n in (db.query(K.host_asset_id, K.provider, func.count(distinct(K.fp)))
                           .filter(K.tenant_id == tid, K.host_asset_id.in_(ids), K.gone_at.is_(None))
                           .group_by(K.host_asset_id, K.provider)):
        out[h]["keys"] += int(n)
        out[h]["key_providers"].add(provider)
    for h, service in (db.query(N.host_asset_id, N.service).filter(N.tenant_id == tid, N.host_asset_id.in_(ids),
                                                                   N.last_seen >= since, N.day >= since.date()).distinct()):
        out[h]["services"].add(AI_SERVICES.get(service, {}).get("name", service))
    for h, n, blocked in (db.query(R.host_asset_id, func.count(R.id), func.sum(case((_blocked(R), 1), else_=0)))
                          .filter(R.tenant_id == tid, R.host_asset_id.in_(ids), R.created_at >= since)
                          .group_by(R.host_asset_id)):
        out[h]["gateway_calls"], out[h]["gateway_blocked"] = int(n), int(blocked or 0)
    for h, n in (db.query(F.host_asset_id, func.sum(F.count))
                 .filter(F.tenant_id == tid, F.host_asset_id.in_(ids), F.last_at >= since).group_by(F.host_asset_id)):
        out[h]["refused"] = int(n or 0)
    for h, n in (db.query(S.host_asset_id, func.count(Se.id)).join(S, S.id == Se.source_id)
                 .filter(Se.tenant_id == tid, S.host_asset_id.in_(ids), *_listed(Se, since)).group_by(S.host_asset_id)):
        out[h]["chats"] = int(n)
    return out


def _listed(Se, since: datetime) -> list:
    """The chats the Sessions tab lists: not a copy filed under another chat or an app's own job (merged_into), with
    at least one turn, active in the window."""
    return [Se.merged_into.is_(None), Se.last_at >= since, exists().where(AiObsTurn.session_id == Se.id)]


def pc_list(db: Session, tid: int, q: Optional[str] = None, limit: int = PAGE_MAX, offset: int = 0,
            days: int = DEFAULT_DAYS) -> Dict[str, Any]:
    """PCs with any AI evidence, most recent first, whose name or IP holds q; at most limit (<= PAGE_MAX) a page."""
    from grc.models import ITAsset as A
    since = datetime.utcnow() - timedelta(days=days)
    ev = _evidence(tid, since)
    name = func.coalesce(A.host_name, A.name)
    qry = db.query(ev.c.h, name, A.ip_address, ev.c.last).outerjoin(A, and_(A.id == ev.c.h, A.tenant_id == tid))
    if q and q.strip():
        like = _like(q)
        qry = qry.filter(or_(*(c.ilike(like, escape="\\") for c in (A.host_name, A.name, A.ip_address))))
    total = qry.order_by(None).count()
    rows = qry.order_by(ev.c.last.desc(), ev.c.h).offset(offset).limit(min(limit, PAGE_MAX)).all()
    counts = _counts(db, tid, [r[0] for r in rows], since)
    out = []
    for h, n, ip, last in rows:
        c = counts[h]
        out.append({"host_id": h, "host_name": n or c["source_name"] or f"PC {h}", "ip": ip or c["source_ip"],
                    "apps": {"count": len(c["apps"]), "names": sorted(c["apps"], key=str.lower)},
                    "keys": {"count": c["keys"], "providers": sorted(c["key_providers"])},
                    "ai_services": sorted(c["services"]),
                    "gateway": {"calls": c["gateway_calls"], "blocked": c["gateway_blocked"], "refused": c["refused"]},
                    "chats": c["chats"], "last_seen": iso(last)})
    return {"total": total, "offset": offset, "limit": min(limit, PAGE_MAX), "days": days, "rows": out}


# ─── one PC ──────────────────────────────────────────────────────────────────

def _keys(db: Session, tid: int, host_id: int) -> List[Dict[str, Any]]:
    from grc.modules.ai_keys.models import AiKeySighting as K
    from grc.modules.ai_keys.service import bank_fps
    from grc.modules.ai_keys.views import PROVIDER_LABELS, _place
    fps = bank_fps(db, tid)
    rows = (db.query(K).filter(K.tenant_id == tid, K.host_asset_id == host_id)
            .order_by(K.gone_at.isnot(None), K.last_seen.desc()).all())
    out = []
    for s in rows:
        acc = fps.get(s.fp)
        place = {k: v for k, v in _place(s, {}).items() if k not in ("host_id", "host_name")}
        out.append({"provider": s.provider, "provider_label": PROVIDER_LABELS.get(s.provider, s.provider), "hint": s.hint,
                    "fp": s.fp, "bank": acc is not None, "account": {"id": acc.id, "name": acc.name} if acc else None,
                    **place})
    return out


def _gateway(db: Session, tid: int, host_id: int, since: datetime) -> Dict[str, Any]:
    from grc.ai_gateway.customer import refusals
    from grc.ai_gateway.customer.models import AiGatewayRequest as R
    from grc.ai_gateway.customer.stats import request_view
    f = [R.tenant_id == tid, R.host_asset_id == host_id, R.created_at >= since]
    n, blocked, redacted = db.query(func.count(R.id), func.sum(case((_blocked(R), 1), else_=0)),
                                    func.sum(case((R.guardrail_decision == "redacted", 1), else_=0))).filter(*f).one()
    calls = []
    for r in db.query(R).filter(*f).order_by(R.created_at.desc(), R.id.desc()).limit(GATEWAY_ROWS):
        v = {k: x for k, x in request_view(r).items() if k not in ("host", "machine")}
        # rule names and what was done only: a hit's detail can name what was found
        v["guardrails"] = [{"guardrail": x.get("guardrail"), "action": x.get("action"), "stage": x.get("stage"),
                            "count": x.get("count")} for x in (r.guardrail_hits or []) if isinstance(x, dict)]
        calls.append(v)
    ref = refusals.listed(db, tid, since, 1, REFUSED_ROWS, host_id=host_id)
    return {"calls": int(n or 0), "blocked": int(blocked or 0), "redacted": int(redacted or 0), "recent": calls,
            "refused": {"total": ref["total"], "attempts": ref["attempts"],
                        "items": [{k: x for k, x in i.items() if k not in ("host", "machine")} for i in ref["items"]]}}


def _apps(db: Session, tid: int, host_id: int, since: datetime) -> Dict[str, Any]:
    S, Se, H = AiObsSource, AiObsSession, AiObsRuleHit
    srcs = db.query(S).filter(S.tenant_id == tid, S.host_asset_id == host_id).all()
    ids = [s.id for s in srcs] or [-1]
    chats: Dict[int, Dict[str, Any]] = defaultdict(lambda: {"count": 0, "users": set(), "last": None})
    for sid, cid, at, title, who in (db.query(Se.source_id, Se.id, Se.last_at, Se.title, Se.user_name)
                                     .filter(Se.tenant_id == tid, Se.source_id.in_(ids), *_listed(Se, since))
                                     .order_by(Se.last_at.asc())):
        c = chats[sid]
        c["count"] += 1
        if who:
            c["users"].add(who)
        c["last"] = {"id": cid, "at": iso(at), "title": title}
    apps = []
    for s in sorted(srcs, key=lambda s: s.last_seen or datetime.min, reverse=True):
        if s.service_name == NET_SOURCE:
            continue
        c = chats.get(s.id) or {"count": 0, "users": set(), "last": None}
        apps.append({"source_id": s.id, "name": source_label(s), "catalogue_key": s.catalogue_key, "origin": s.sync_origin,
                     "models": list(s.models_seen or []), "first_seen": iso(s.first_seen), "last_seen": iso(s.last_seen),
                     "chats": c["count"], "users": sorted(c["users"]), "last_chat": c["last"]})
    by_rule = dict(db.query(H.rule, func.count(H.id)).filter(H.tenant_id == tid, H.source_id.in_(ids),
                                                             H.superseded.is_(False), H.created_at >= since)
                   .group_by(H.rule).all())
    return {"apps": apps, "rule_hits": {"total": sum(by_rule.values()), "by_rule": by_rule}}


def pc_detail(db: Session, tid: int, host_id: int, days: int = DEFAULT_DAYS) -> Optional[Dict[str, Any]]:
    """One PC's keys, AI traffic, gateway calls and AI apps with their chats over the last `days`. None: the PC is not
    this tenant's asset and has no AI evidence here."""
    from grc.models import ITAsset as A
    now = datetime.utcnow()
    since = now - timedelta(days=days)
    a = db.query(A).filter(A.tenant_id == tid, A.id == host_id).first()
    if a is None:
        ev = _evidence(tid, since)
        if db.query(ev.c.h).filter(ev.c.h == host_id).first() is None:
            return None
    keys = _keys(db, tid, host_id)
    traffic = net_usage(db, tid, host_id, since, now)
    for r in traffic["rows"]:
        r.pop("host_id", None), r.pop("host_name", None)
    apps = _apps(db, tid, host_id, since)
    src = next((x for x in db.query(AiObsSource.host_name, AiObsSource.host_ip)
                .filter(AiObsSource.tenant_id == tid, AiObsSource.host_asset_id == host_id).limit(1)), (None, None))
    return {"host": {"id": host_id, "name": (a.host_name or a.name) if a is not None else src[0] or f"PC {host_id}",
                     "ip": (a.ip_address if a is not None else None) or src[1], "in_inventory": a is not None},
            "days": days, "since": iso(since), "keys": keys, "traffic": traffic,
            "gateway": _gateway(db, tid, host_id, since), **apps}
