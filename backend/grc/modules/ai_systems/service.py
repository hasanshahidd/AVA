"""AI systems and AI use cases (gap 3). Never commits: the router owns the transaction.

Systems are hand-entered (grc_ai_systems). Use cases are the Help Desk "Register an AI use case" tickets, read live
from the ticket's form answers; the only thing stored here is which system a use case belongs to (grc_ai_use_case_links).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import GRCUser, HDCustomField, HDRequestItem, HDTicket

from ..ai_inventory.catalogue import entry
from ..ai_inventory.seed import DATA_CLASSES, USECASE_CODE, USECASE_FORM, USECASE_PURPOSE
from .models import AiSystem, AiUseCaseLink

STAGES = [("planned", "Planned"), ("building", "Building"), ("testing", "Testing"), ("live", "Live"),
          ("retired", "Retired")]
KINDS = [("vendor", "From a vendor"), ("in_house", "Built in-house")]
AFFECTED = next(o for (label, _t, o, *_r) in USECASE_FORM if label == "Who is affected")
MAX_LINKS = 50
MAX_USE_CASES = 1000


class NotFound(LookupError):
    pass


def users(db: Session) -> Dict[int, str]:
    """{id: display name} of the active users of this tenant."""
    return {u.id: u.display_name or u.username or u.email
            for u in db.query(GRCUser).filter(GRCUser.is_active.isnot(False)).all()}


def check_user(db: Session, user_id: Optional[int]) -> Optional[int]:
    if user_id is not None and not db.query(GRCUser.id).filter(GRCUser.id == user_id).first():
        raise ValueError("That owner is not a user of this organisation.")
    return user_id


# ─── systems ─────────────────────────────────────────────────────────────────

def get_system(db: Session, tid: int, sid: int) -> AiSystem:
    s = db.query(AiSystem).filter(AiSystem.tenant_id == tid, AiSystem.id == sid).first()
    if s is None:
        raise NotFound("AI system not found")
    return s


def _clean_keys(keys: Optional[Iterable[str]]) -> List[str]:
    out = []
    for k in keys or []:
        e = entry(k)
        if not e:
            raise ValueError(f"Unknown AI tool: {k}")
        out.append(e["key"])
    return list(dict.fromkeys(out))[:MAX_LINKS]


def _clean_routes(db: Session, tid: int, ids: Optional[Iterable[int]]) -> List[int]:
    from grc.ai_gateway.customer.models import AiGatewayRoute
    want = list(dict.fromkeys(ids or []))[:MAX_LINKS]
    if not want:
        return []
    have = {i for (i,) in db.query(AiGatewayRoute.id).filter(AiGatewayRoute.tenant_id == tid,
                                                            AiGatewayRoute.id.in_(want))}
    if set(want) - have:
        raise ValueError("A gateway route you picked no longer exists.")
    return want


def _clean_hosts(db: Session, tid: int, ids: Optional[Iterable[int]]) -> List[int]:
    from grc.models import ITAsset
    want = list(dict.fromkeys(ids or []))[:MAX_LINKS]
    if not want:
        return []
    have = {i for (i,) in db.query(ITAsset.id).filter(ITAsset.tenant_id == tid, ITAsset.id.in_(want))}
    if set(want) - have:
        raise ValueError("A PC or server you picked is no longer in the inventory.")
    return want


def _clean_criticality(db: Session, tid: int, cid: Optional[int]) -> Optional[int]:
    from ..ai_inventory.models import AiCriticalityItem
    if cid is not None and not db.query(AiCriticalityItem.id).filter(AiCriticalityItem.tenant_id == tid,
                                                                     AiCriticalityItem.id == cid).first():
        raise ValueError("That criticality assessment no longer exists.")
    return cid


def apply_system(db: Session, tid: int, s: AiSystem, data: Dict[str, Any]) -> AiSystem:
    """Validate and copy the entered fields onto `s` (new or existing). Raises ValueError with a plain message."""
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Give the AI system a name.")
    clash = db.query(AiSystem.id).filter(AiSystem.tenant_id == tid, func.lower(AiSystem.name) == name.lower(),
                                         AiSystem.id != (s.id or 0)).first()
    if clash:
        raise ValueError(f"An AI system named \"{name}\" is already registered.")
    if data.get("stage") not in dict(STAGES):
        raise ValueError("Pick a lifecycle stage.")
    if data.get("kind") not in dict(KINDS):
        raise ValueError("Pick whether it is built in-house or from a vendor.")
    bad = [c for c in data.get("data_classes") or [] if c not in DATA_CLASSES]
    if bad:
        raise ValueError(f"Unknown data class: {bad[0]}")
    s.tenant_id = tid
    s.name = name
    s.kind, s.stage = data["kind"], data["stage"]
    for f in ("purpose", "model", "vendor", "data_notes", "notes"):
        setattr(s, f, (data.get(f) or "").strip() or None)
    s.data_classes = list(dict.fromkeys(data.get("data_classes") or []))
    s.owner_user_id = check_user(db, data.get("owner_user_id"))
    s.ai_item_keys = _clean_keys(data.get("ai_item_keys"))
    s.gateway_route_ids = _clean_routes(db, tid, data.get("gateway_route_ids"))
    s.host_ids = _clean_hosts(db, tid, data.get("host_ids"))
    s.criticality_item_id = _clean_criticality(db, tid, data.get("criticality_item_id"))
    return s


def _routes(db: Session, tid: int) -> Dict[int, Dict[str, Any]]:
    """{route id: {id, name, model, side}}; side says whose account it runs on, never mixed (owner rule)."""
    from grc.ai_gateway.customer.models import AiGatewayRoute
    from ..ai_models.models import CAIVA_SOURCE, AiModelConnection
    src = {i: s for i, s in db.query(AiModelConnection.id, AiModelConnection.source)
           .filter(AiModelConnection.tenant_id == tid)}
    return {r.id: {"id": r.id, "name": r.name, "model": r.model,
                   "side": "caiva" if src.get(r.connection_id) == CAIVA_SOURCE else "own"}
            for r in db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == tid).order_by(AiGatewayRoute.name)}


def _criticality(db: Session, tid: int, ids: Optional[Iterable[int]] = None) -> Dict[int, Dict[str, Any]]:
    from ..ai_inventory.models import AiCriticalityItem as C
    q = db.query(C).filter(C.tenant_id == tid)
    if ids is not None:
        q = q.filter(C.id.in_(list(ids) or [0]))
    return {c.id: {"id": c.id, "name": c.name, "level": c.criticality_level, "status": c.approval_status,
                   "score": c.total_score} for c in q.order_by(C.name)}


def tool_name(key: str) -> str:
    return (entry(key) or {}).get("name") or key


def ai_hosts(db: Session, tid: int, ids: Optional[Iterable[int]] = None) -> Dict[int, Dict[str, Any]]:
    """{asset id: {id, name, ip, tools, users}}: the PCs and servers discovery found AI on, each with its AI tools and
    the computer users seen running them (the agent's local readers). ids: only these assets."""
    from ..ai_inventory.service import hosts_with_ai
    out: Dict[int, Dict[str, Any]] = {}
    for h in hosts_with_ai(db, tid, ids):
        items = [it for it in h.platform_properties.get("ai_items") or []
                 if isinstance(it, dict) and it.get("key") and it.get("status") != "removed"]
        if items:
            out[h.id] = {"id": h.id, "name": h.host_name or h.name or h.ip_address or f"Asset {h.id}", "ip": h.ip_address,
                         "tools": [{"key": it["key"], "name": it.get("name") or tool_name(it["key"]),
                                    "users": [u for u in it.get("users") or [] if isinstance(u, str)][:20]} for it in items]}
    return out


def _host_view(h: Dict[str, Any], keys: List[str]) -> Dict[str, Any]:
    """A linked machine as the system sees it: its AI tools this system uses (all of them when it names none) and
    the users seen running those."""
    tools = [t for t in h.get("tools") or [] if not keys or t["key"] in keys]
    users = sorted({u for t in tools for u in t["users"]}, key=str.lower)
    return {"id": h["id"], "name": h["name"], "ip": h.get("ip"), "tools": [{"key": t["key"], "name": t["name"]} for t in tools],
            "users": users}


def _linked_hosts(db: Session, tid: int, ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
    """The linked machines: AI hosts with their tools; one AI has left shows by name only."""
    from grc.ai_gateway.customer.stats import host_names
    ids = list({i for i in ids})
    hosts = ai_hosts(db, tid, ids) if ids else {}
    for i, n in host_names(db, tid, [i for i in ids if i not in hosts]).items():
        hosts[i] = {"id": i, "name": n, "ip": None, "tools": []}
    return hosts


def system_view(s: AiSystem, people: Dict[int, str], routes: Dict[int, Dict[str, Any]],
                crit: Dict[int, Dict[str, Any]], use_cases: int = 0, risks: Optional[Dict[str, Any]] = None,
                hosts: Optional[Dict[int, Dict[str, Any]]] = None) -> Dict[str, Any]:
    hosts = hosts or {}
    return {
        "id": s.id, "name": s.name, "kind": s.kind, "purpose": s.purpose, "model": s.model, "vendor": s.vendor,
        "owner_user_id": s.owner_user_id, "owner": people.get(s.owner_user_id) if s.owner_user_id else None,
        "data_classes": s.data_classes or [], "data_notes": s.data_notes, "stage": s.stage, "notes": s.notes,
        "ai_items": [{"key": k, "name": tool_name(k)} for k in s.ai_item_keys or []],
        "gateway_routes": [routes[i] for i in s.gateway_route_ids or [] if i in routes],
        "hosts": [_host_view(hosts[i], s.ai_item_keys or []) for i in s.host_ids or [] if i in hosts],
        "criticality": crit.get(s.criticality_item_id) if s.criticality_item_id else None,
        "use_cases": use_cases, "risks": risks or {"open": 0, "top_score": None},
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
    }


def list_systems(db: Session, tid: int) -> List[Dict[str, Any]]:
    from .risks import open_by_system
    rows = db.query(AiSystem).filter(AiSystem.tenant_id == tid).order_by(func.lower(AiSystem.name)).all()
    people, routes = users(db), _routes(db, tid)
    crit = _criticality(db, tid, {s.criticality_item_id for s in rows if s.criticality_item_id})
    counts = dict(db.query(AiUseCaseLink.system_id, func.count(AiUseCaseLink.id))
                  .filter(AiUseCaseLink.tenant_id == tid).group_by(AiUseCaseLink.system_id).all())
    risks = open_by_system(db, tid)
    hosts = _linked_hosts(db, tid, (i for s in rows for i in s.host_ids or []))
    return [system_view(s, people, routes, crit, counts.get(s.id, 0), risks.get(s.id), hosts) for s in rows]


def system_usage(db: Session, tid: int, s: AiSystem, days: int = 30) -> Dict[str, Any]:
    """What the gateway saw of this system's linked routes over the last `days`: calls, failures, blocked calls,
    calls with personal data hidden, tokens and cost; per route, and the top keys and machines that called.
    Aggregates only: no prompt, reply or person's name."""
    from datetime import datetime, timedelta
    from grc.ai_gateway.customer import stats as S
    from grc.ai_gateway.customer.models import AiGatewayRequest as R
    routes = _routes(db, tid)
    linked = [routes[i] for i in s.gateway_route_ids or [] if i in routes]
    out: Dict[str, Any] = {"days": days, "routes": [], "keys": [], "machines": [], "total": None}
    if not linked:
        return out
    now = datetime.utcnow()
    f = S._window(tid, now - timedelta(days=days), now) + [R.route_name.in_([r["name"] for r in linked])]
    masked = dict(db.query(R.route_name, func.count(R.id)).filter(*f, R.guardrail_decision == "redacted")
                  .group_by(R.route_name).all())
    per = S._grouped(db, f, [R.route_name])
    out["total"] = {**S._grouped(db, f, []).get((), S._empty()), "masked": sum(masked.values())}
    out["routes"] = [{**r, **per.get((r["name"],), S._empty()), "masked": masked.get(r["name"], 0)} for r in linked]
    keys = S._grouped(db, f + [R.key_name.isnot(None)], [R.key_name])
    out["keys"] = sorted(({"name": k[0], "requests": v["requests"], "cost_usd": v["cost_usd"]} for k, v in keys.items()),
                         key=lambda r: -r["requests"])[:5]
    out["machines"] = [{"id": m["id"], "label": m["label"], "requests": m["requests"]} for m in S.by_host(db, tid, f)[:5]]
    return out


def delete_system(db: Session, tid: int, s: AiSystem) -> None:
    """Delete a system: its use cases are unlinked (the tickets stay) and its risks lose the link (they stay)."""
    from .risks import detach_system
    db.query(AiUseCaseLink).filter(AiUseCaseLink.tenant_id == tid, AiUseCaseLink.system_id == s.id) \
        .delete(synchronize_session=False)
    detach_system(db, tid, s.id)
    db.delete(s)


def discovered_tools(db: Session, tid: int) -> List[Dict[str, Any]]:
    """The AI tools discovery found: one per catalogue key, with how many hosts carry it."""
    from ..ai_inventory.service import hosts_with_ai
    seen: Dict[str, Dict[str, Any]] = {}
    for h in hosts_with_ai(db, tid):
        for it in h.platform_properties.get("ai_items") or []:
            k = it.get("key") if isinstance(it, dict) else None
            if not k or it.get("status") == "removed":
                continue
            row = seen.setdefault(k, {"key": k, "name": it.get("name") or tool_name(k), "hosts": 0})
            row["hosts"] += 1
    return sorted(seen.values(), key=lambda r: r["name"].lower())


# ─── use cases (Help Desk tickets) ───────────────────────────────────────────

def usecase_item(db: Session, tid: int) -> Optional[HDRequestItem]:
    return db.query(HDRequestItem).filter(HDRequestItem.tenant_id == tid, HDRequestItem.code == USECASE_CODE).first()


def _answer_reader(defs: List[HDCustomField]):
    """The ticket form's answers by meaning, found the way the use-case workflow action finds them (an admin may
    rename or reorder questions; the type still tells them apart)."""
    def pick(pred):
        return next((str(d.id) for d in defs if pred(d)), None)
    return {
        "purpose": pick(lambda d: d.label == USECASE_PURPOSE) or pick(lambda d: d.field_type == "textarea"),
        "owner": pick(lambda d: d.field_type == "user"),
        "data_classes": pick(lambda d: d.field_type == "multiselect"),
        "affected": pick(lambda d: d.label == "Who is affected") or pick(lambda d: d.field_type == "select"),
        "tools": pick(lambda d: d.field_type == "aitool"),
        "known_risks": pick(lambda d: d.field_type == "yesno"),
        "risk_notes": pick(lambda d: d.label == "Risks and how they are controlled"),
    }


def _decision(t: HDTicket) -> str:
    """approved | rejected | waiting | <ticket status>, in plain words on screen."""
    a = (t.approval_state or "").lower()
    if a in ("approved", "rejected"):
        return a
    if a == "pending_approval":
        return "waiting"
    return (t.status_category or "open").lower()


def use_case_tickets(db: Session, tid: int, ids: Optional[Iterable[int]] = None) -> List[HDTicket]:
    item = usecase_item(db, tid)
    if item is None:
        return []
    q = db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.request_item_id == item.id)
    if ids is not None:
        q = q.filter(HDTicket.id.in_(list(ids) or [0]))
    return q.order_by(HDTicket.id.desc()).limit(MAX_USE_CASES).all()


def list_use_cases(db: Session, tid: int, ids: Optional[Iterable[int]] = None) -> List[Dict[str, Any]]:
    from ..helpdesk_native.custom_fields import loads
    from ..helpdesk_native.portal_home import person_names
    from .risks import open_by_use_case
    item = usecase_item(db, tid)
    tickets = use_case_tickets(db, tid, ids)
    if item is None or not tickets:
        return []
    defs = (db.query(HDCustomField).filter(HDCustomField.tenant_id == tid, HDCustomField.request_item_id == item.id)
            .order_by(HDCustomField.sort_order, HDCustomField.id).all())
    at = _answer_reader(defs)

    def answers_of(t: HDTicket) -> Dict[str, Any]:
        raw = loads(t.custom_fields)
        return {what: raw.get(fid) if fid else None for what, fid in at.items()}
    answers = {t.id: answers_of(t) for t in tickets}
    owners = person_names(db, [a["owner"] for a in answers.values() if isinstance(a["owner"], str)])
    links = dict(db.query(AiUseCaseLink.ticket_id, AiUseCaseLink.system_id).filter(AiUseCaseLink.tenant_id == tid))
    names = dict(db.query(AiSystem.id, AiSystem.name).filter(AiSystem.tenant_id == tid))
    risks = open_by_use_case(db, tid)

    def text(v: Any) -> Optional[str]:
        return v if isinstance(v, str) and v.strip() else None

    def items(v: Any) -> list:
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    out = []
    for t in tickets:
        a = answers[t.id]
        owner, sid = text(a["owner"]), links.get(t.id)
        out.append({
            "ticket_id": t.id, "subject": t.subject, "requested_by": t.raised_by,
            "requested_at": t.created_at.isoformat() if t.created_at else None, "decision": _decision(t),
            "purpose": text(a["purpose"]), "owner": owners.get(owner.strip().lower(), owner) if owner else None,
            "owner_email": owner, "data_classes": items(a["data_classes"]), "affected": text(a["affected"]),
            "ai_tools": [{"key": k, "name": tool_name(k)} for k in items(a["tools"])],
            "known_risks": a["known_risks"] if isinstance(a["known_risks"], bool) else None,
            "risk_notes": text(a["risk_notes"]),
            "system": {"id": sid, "name": names[sid]} if sid in names else None,
            "risks": risks.get(t.id, {"open": 0, "top_score": None}),
        })
    return out


def set_use_case_system(db: Session, tid: int, ticket_id: int, system_id: Optional[int], user_id: Optional[int]) -> None:
    if not use_case_tickets(db, tid, [ticket_id]):
        raise NotFound("Use case not found")
    link = db.query(AiUseCaseLink).filter(AiUseCaseLink.tenant_id == tid, AiUseCaseLink.ticket_id == ticket_id).first()
    if system_id is None:
        if link is not None:
            db.delete(link)
        return
    get_system(db, tid, system_id)
    if link is None:
        db.add(AiUseCaseLink(tenant_id=tid, ticket_id=ticket_id, system_id=system_id, updated_by=user_id))
    else:
        link.system_id, link.updated_by = system_id, user_id


def usecase_form(db: Session, tid: int) -> Optional[Dict[str, Any]]:
    """Where the Help Desk "Register an AI use case" form is (the Add button opens it), or None when not seeded."""
    item = usecase_item(db, tid)
    if item is None or item.enabled is False:
        return None
    return {"item_id": item.id, "category_id": item.category_id, "service_id": item.business_service_id,
            "name": item.name}


def meta(db: Session, tid: int) -> Dict[str, Any]:
    from .risks import CATEGORIES, STATUSES
    return {
        "stages": [{"value": v, "label": l} for v, l in STAGES], "kinds": [{"value": v, "label": l} for v, l in KINDS],
        "data_classes": DATA_CLASSES, "affected": AFFECTED,
        "risk_categories": CATEGORIES, "risk_statuses": [{"value": v, "label": l} for v, l in STATUSES],
        "users": [{"id": i, "name": n} for i, n in sorted(users(db).items(), key=lambda x: (x[1] or "").lower())],
        "ai_tools": discovered_tools(db, tid), "gateway_routes": list(_routes(db, tid).values()),
        "hosts": sorted(({"id": h["id"], "name": h["name"], "ip": h["ip"],
                          "tools": [{"key": t["key"], "name": t["name"]} for t in h["tools"]],
                          "users": sorted({u for t in h["tools"] for u in t["users"]}, key=str.lower)}
                         for h in ai_hosts(db, tid).values()), key=lambda h: h["name"].lower()),
        "criticality": list(_criticality(db, tid).values()),
        "systems": [{"id": i, "name": n} for i, n in db.query(AiSystem.id, AiSystem.name)
                    .filter(AiSystem.tenant_id == tid).order_by(func.lower(AiSystem.name))],
        "usecase_form": usecase_form(db, tid),
    }
