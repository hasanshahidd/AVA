"""Real-usage experiments: score prompt + reply pairs your apps already sent, instead of a dataset's prompts.

Sources: the customer AI gateway's stored prompts and replies (grc_ai_gateway_payloads, kept while "Store prompts and
replies" is on) and AI Observability turns with captured text (grc_ai_obs_payloads, kept while "Keep prompt, reply and
tool text" is on). No model under test is called: the reply is the one the app really got, and only the judge runs.

Filters: gateway - period, key, user (X-User), app tag, model name (the name the app asked for, or the provider model);
observability - period, PC (host), app, person (the PC's user), and optionally the conversations ticked (session_ids,
the chats AI Observability -> Sessions lists). Every matching pair is scored, newest first, up to
MAX_SAMPLE; the cost estimate and the per-experiment cost limit are the guard, not a sample size.

An experiment keeps refs ("gw:<request id>" / "obs:<turn id>"), picked newest first when it is created; the runner
reads each ref's text when it reaches it, so text deleted by retention in between becomes an error row, not a crash.
The text is copied into the result rows (as the gateway stored it: secrets always masked, personal data when masking
is on), so creating one needs admin:settings:edit, like reading the text where it was captured.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

SOURCES = {"gateway": "AI gateway calls", "observability": "AI Observability conversations"}
SIDES = ("caiva", "own")     # CAIVA's own model (CAIVA pays) | your own AI account (you pay)
MAX_SAMPLE = 500                 # = service.MAX_ITEMS: the most pairs one experiment scores
MAX_DAYS = 90
MAX_OPTIONS = 200
MAX_SESSIONS = 200               # conversations listed by sessions(), and the most one experiment may tick
MODEL_LABEL = "as-used"          # target_model of a real-usage experiment: each reply came from whatever model served it
_MASKING_FAILED = "[masking failed]"


class Invalid(ValueError):
    pass


def _int(v: Any, what: str, lo: int, hi: int, default: Optional[int] = None) -> Optional[int]:
    if v is None or v == "":
        return default
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise Invalid(f"{what} is a whole number from {lo} to {hi}.")
    return v


def _str(v: Any, what: str) -> Optional[str]:
    if v is None or v == "":
        return None
    if not isinstance(v, str) or len(v) > 200:
        raise Invalid(f"{what} is text of at most 200 characters.")
    return v.strip() or None


def _ids(v: Any) -> Optional[List[int]]:
    """The ticked conversations: None (all matching) or 1 to MAX_SESSIONS session ids, without repeats."""
    if v is None or v == []:
        return None
    if not isinstance(v, list) or len(v) > MAX_SESSIONS or any(
            isinstance(i, bool) or not isinstance(i, int) or not 1 <= i <= 2**31 - 1 for i in v):
        raise Invalid(f"Conversations is a list of at most {MAX_SESSIONS} conversation ids.")
    return sorted(set(v))


def check_sessions(db: Session, tid: int, f: Dict[str, Any]) -> None:
    """Every ticked conversation is one of this organization's. Raises Invalid."""
    from grc.modules.ai_observability.models import AiObsSession as S
    ids = f.get("session_ids")
    if ids and db.query(S.id).filter(S.tenant_id == tid, S.id.in_(ids)).count() != len(ids):
        raise Invalid("A ticked conversation no longer exists; pick the conversations again.")


def check_filter(source: Any, f: Any) -> Dict[str, Any]:
    """The real-usage selection, checked: {source, days, sample, and the source's own filters}. `sample` and
    `route` / `source_id` are still read for experiments saved before the filters were simplified."""
    if source not in SOURCES:
        raise Invalid(f"Pick where the real usage comes from: {', '.join(SOURCES)}.")
    f = f if isinstance(f, dict) else {}
    out = {"source": source, "days": _int(f.get("days"), "Period (days)", 1, MAX_DAYS, 7),
           "sample": _int(f.get("sample"), "Sample size", 1, MAX_SAMPLE, MAX_SAMPLE),
           "model": _str(f.get("model"), "Model")}
    if source == "gateway":
        side = f.get("side") or None
        if side not in (None, *SIDES):
            raise Invalid("Whose model: CAIVA's own model or your own AI account.")
        out.update(side=side, key_id=_int(f.get("key_id"), "Key", 1, 2**31 - 1), app_tag=_str(f.get("app_tag"), "App"),
                   user=_str(f.get("user"), "User"), route=_str(f.get("route"), "Model"))
    else:
        out.update(source_id=_int(f.get("source_id"), "Observability source", 1, 2**31 - 1),
                   host=_str(f.get("host"), "PC"), app=_str(f.get("app"), "App"), person=_str(f.get("person"), "Person"),
                   session_ids=_ids(f.get("session_ids")))
    return {k: v for k, v in out.items() if v is not None}


def describe(f: Dict[str, Any]) -> str:
    """'AI gateway calls, last 7 days, model caiva-chat' (the experiment's data line)."""
    parts = [SOURCES.get(f.get("source"), "Real usage"), f"last {f.get('days', 7)} days"]
    if f.get("side"):
        parts.append("CAIVA's own model" if f["side"] == "caiva" else "your own AI accounts")
    labels = (("route", "model"), ("model", "model"), ("app_tag", "app"), ("user", "user"), ("host", "PC"),
              ("app", "app"), ("person", "person"))
    parts += [f"{label} {f[k]}" for k, label in labels if f.get(k)]
    if f.get("session_ids"):
        parts.append(f"{len(f['session_ids'])} conversation(s) picked")
    return ", ".join(parts)


def _gateway_query(db: Session, tid: int, f: Dict[str, Any], with_text: bool):
    from sqlalchemy import or_
    from grc.ai_gateway.customer.models import AiGatewayPayload as P, AiGatewayRequest as R
    since = datetime.utcnow() - timedelta(days=f["days"])
    q = db.query(R.id).filter(R.tenant_id == tid, R.created_at >= since, R.endpoint == "chat", R.outcome == "ok")
    if with_text:
        q = q.join(P, P.request_pk == R.id).filter(P.reply_json.isnot(None))
    for col, key in ((R.key_id, "key_id"), (R.app_tag, "app_tag"), (R.user_ref, "user"), (R.route_name, "route")):
        if f.get(key) is not None:
            q = q.filter(col == f[key])
    if f.get("model"):                        # the name the app called (gateway model name) or the provider model
        q = q.filter(or_(R.route_name == f["model"], R.model == f["model"]))
    if f.get("side"):                         # one side only: CAIVA's own model and own accounts never mix in a test
        q = q.filter(R.key_id.in_([k for k, s in key_sides(db, tid).items() if s == f["side"]] or [-1]))
    return q.order_by(R.created_at.desc(), R.id.desc()), R


def _conn_sides(db: Session, tid: int) -> Dict[int, str]:
    from grc.modules.ai_models.models import CAIVA_SOURCE, AiModelConnection as C
    return {i: ("caiva" if src == CAIVA_SOURCE else "own")
            for i, src in db.query(C.id, C.source).filter(C.tenant_id == tid)}


def key_sides(db: Session, tid: int) -> Dict[int, Optional[str]]:
    """{key id: "caiva" | "own" | None}: the side of the account each gateway key is bound to (None: an older key
    bound to no account)."""
    from grc.ai_gateway.customer.models import AiGatewayKey
    sides = _conn_sides(db, tid)
    return {i: sides.get(c) for i, c in db.query(AiGatewayKey.id, AiGatewayKey.connection_id)
            .filter(AiGatewayKey.tenant_id == tid)}


def _observability_query(db: Session, tid: int, f: Dict[str, Any], with_text: bool):
    from grc.modules.ai_observability.models import AiObsSession as S, AiObsSource as Src, AiObsTurn as T
    since = datetime.utcnow() - timedelta(days=f["days"])
    # only the chats AI Observability -> Sessions lists (not an app's own job or a copy filed under another chat)
    q = (db.query(T.id).join(S, S.id == T.session_id)
         .filter(T.tenant_id == tid, T.started_at >= since, S.tenant_id == tid, S.merged_into.is_(None)))
    if with_text:
        q = q.filter(T.has_content.is_(True))
    if f.get("session_ids"):
        q = q.filter(T.session_id.in_(f["session_ids"]))
    if f.get("source_id") is not None:
        q = q.filter(T.source_id == f["source_id"])
    if f.get("host") or f.get("app"):
        q = q.join(Src, Src.id == T.source_id)
        if f.get("host"):
            q = q.filter(Src.host_name == f["host"])
        if f.get("app"):
            q = q.filter(Src.service_name == f["app"])
    if f.get("person"):
        q = q.filter(S.user_name == f["person"])
    if f.get("model"):
        q = q.filter(T.model == f["model"])
    return q.order_by(T.started_at.desc(), T.id.desc()), T


def pick(db: Session, tid: int, f: Dict[str, Any]) -> List[str]:
    """Refs of the newest captured pairs matching the filter, at most f['sample']."""
    if f["source"] == "gateway":
        q, _ = _gateway_query(db, tid, f, True)
        return [f"gw:{i}" for (i,) in q.limit(f["sample"])]
    q, _ = _observability_query(db, tid, f, True)
    return [f"obs:{i}" for (i,) in q.limit(f["sample"])]


def count(db: Session, tid: int, f: Dict[str, Any]) -> Dict[str, Any]:
    """What matches before the cap: {matched (with text), without_text (any, text kept or not), conversations}."""
    from sqlalchemy import func
    if f["source"] == "gateway":
        q, _ = _gateway_query(db, tid, f, True)
        any_q, _ = _gateway_query(db, tid, f, False)
        return {"matched": q.order_by(None).count(), "any": any_q.order_by(None).count(), "conversations": None}
    q, T = _observability_query(db, tid, f, True)
    any_q, _ = _observability_query(db, tid, f, False)
    convs = q.order_by(None).with_entities(func.count(func.distinct(T.session_id))).scalar()
    return {"matched": q.order_by(None).count(), "any": any_q.order_by(None).count(), "conversations": convs or 0}


def sessions(db: Session, tid: int, f: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The conversations an AI Observability real-usage test can tick: those in the period matching PC, app and person
    (session_ids ignored) with kept text, newest first, at most MAX_SESSIONS: {id, title, app, host, person, at,
    prompts (the prompts with kept text in the period)}."""
    from sqlalchemy import func
    from grc.modules.ai_observability.models import AiObsSession as S, AiObsSource as Src
    q, T = _observability_query(db, tid, {**f, "session_ids": None}, True)
    counts = (q.order_by(None).with_entities(T.session_id, func.count(T.id), func.max(T.started_at))
              .group_by(T.session_id).order_by(func.max(T.started_at).desc()).limit(MAX_SESSIONS).all())
    if not counts:
        return []
    rows = {s.id: (s, src) for s, src in db.query(S, Src).outerjoin(Src, Src.id == S.source_id)
            .filter(S.tenant_id == tid, S.id.in_([c[0] for c in counts]))}
    out = []
    for sid, n, last in counts:
        s, src = rows.get(sid, (None, None))
        if s is None:
            continue
        out.append({"id": sid, "title": (s.title or "").strip()[:120] or f"Conversation {sid}",
                    "app": (src.agent_name or src.service_name) if src else None,
                    "host": src.host_name if src else None, "person": s.user_name,
                    "at": last.isoformat() + "Z" if last else None, "prompts": int(n)})
    return out


def _text(content: Any) -> str:
    """An OpenAI message's content as text (a string, or the text parts of a list)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def load(db: Session, tid: int, ref: str) -> Optional[Dict[str, Any]]:
    """One captured pair as a run item {id, category, input, output, system, origin, ...}, or None when its text is
    gone. origin says where it came from (the results link back to it and filter on it)."""
    kind, _, raw = ref.partition(":")
    if not raw.isdigit():
        return None
    if kind == "gw":
        from grc.ai_gateway.customer.models import AiGatewayPayload as P, AiGatewayRequest as R
        hit = (db.query(R, P).join(P, P.request_pk == R.id).filter(R.tenant_id == tid, R.id == int(raw)).first())
        if hit is None:
            return None
        r, p = hit
        try:
            req, rep = json.loads(p.request_json or "{}"), json.loads(p.reply_json or "{}")
        except ValueError:          # a side cut at 64 KB is no longer valid JSON
            return None
        msgs = [m for m in (req.get("messages") or []) if isinstance(m, dict)]
        users = [_text(m.get("content")) for m in msgs if m.get("role") == "user"]
        system = next((_text(m.get("content")) for m in msgs if m.get("role") in ("system", "developer")), None)
        reply = rep.get("content") if isinstance(rep, dict) else None
        if not users or not isinstance(reply, str) or not reply.strip() or _MASKING_FAILED in (users[-1] + reply):
            return None
        return {"id": ref, "category": (r.app_tag or r.key_name or "gateway")[:40], "input": users[-1],
                "output": reply, "system": system, "model": r.upstream_model or r.model,
                "latency_ms": r.latency_ms, "tokens_in": r.tokens_in, "tokens_out": r.tokens_out,
                "origin": {"request_id": r.id, "key": r.key_name, "app": r.app_tag, "person": r.user_ref,
                           "model": r.route_name or r.model, "at": r.created_at.isoformat() + "Z" if r.created_at else None}}
    if kind == "obs":
        from grc.modules.ai_observability.evals import turn_text
        from grc.modules.ai_observability.models import AiObsSession, AiObsSource, AiObsTurn
        t = db.query(AiObsTurn).filter(AiObsTurn.tenant_id == tid, AiObsTurn.id == int(raw)).first()
        if t is None:
            return None
        pair = turn_text(db, t)
        if not pair["input"].strip() or not pair["output"].strip():
            return None
        s = db.query(AiObsSource).filter(AiObsSource.id == t.source_id).first() if t.source_id else None
        sess = db.query(AiObsSession.user_name).filter(AiObsSession.id == t.session_id).first()
        app = (s.agent_name or s.service_name) if s else None
        return {"id": ref, "category": (app or "observed")[:40],
                "input": pair["input"], "output": pair["output"], "system": None, "model": t.model,
                "latency_ms": None, "tokens_in": t.tokens_in, "tokens_out": t.tokens_out,
                "origin": {"session_id": t.session_id, "turn_id": t.id, "host": s.host_name if s else None,
                           "app": app, "person": sess[0] if sess else None, "model": t.model,
                           "at": t.started_at.isoformat() + "Z" if t.started_at else None}}
    return None


def options(db: Session, tid: int) -> Dict[str, Any]:
    """What the real-usage filters offer, per source, and whether each source keeps text at all."""
    from sqlalchemy import func
    from grc.ai_gateway.customer import keys as gw_keys
    from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayRequest as R, AiGatewayRoute
    from grc.models import ITAsset, Tenant
    from grc.modules.ai_observability import keys as obs_keys
    from grc.modules.ai_observability.models import AiObsSession, AiObsSource
    tenant = db.query(Tenant).filter(Tenant.id == tid).first()
    since = datetime.utcnow() - timedelta(days=MAX_DAYS)

    def seen(col) -> List[str]:
        return sorted(v for (v,) in db.query(col).filter(R.tenant_id == tid, R.created_at >= since, col.isnot(None))
                      .distinct().limit(MAX_OPTIONS) if v)

    routes = db.query(AiGatewayRoute.name, AiGatewayRoute.connection_id).filter(AiGatewayRoute.tenant_id == tid).all()
    sides = _conn_sides(db, tid)
    gw_key_rows = db.query(AiGatewayKey).filter(AiGatewayKey.tenant_id == tid).order_by(AiGatewayKey.name).all()
    models = set(seen(R.route_name)) | {n for n, _ in routes}
    used: Dict[int, set] = {}
    for kid, name in (db.query(R.key_id, R.route_name).filter(R.tenant_id == tid, R.created_at >= since, R.outcome == "ok",
                                                             R.key_id.isnot(None), R.route_name.isnot(None)).distinct()):
        used.setdefault(kid, set()).add(name)

    def key_models(k) -> List[str]:
        """The models one key can call (its account's, within its allowed list) and the ones that answered it (a refused try is not one): the Model
        filter narrows to these once the key is picked, so CAIVA's own model and an own account never mix."""
        names = {n for n, c in routes if k.connection_id is None or c == k.connection_id}
        if k.allowed_routes:
            names &= set(k.allowed_routes)
        return sorted(names | used.get(k.id, set()))
    sources = db.query(AiObsSource).filter(AiObsSource.tenant_id == tid).all()
    asset_ids = {s.host_asset_id for s in sources if s.host_asset_id}
    assets = {i: n for i, n in db.query(ITAsset.id, func.coalesce(ITAsset.host_name, ITAsset.name))
              .filter(ITAsset.tenant_id == tid, ITAsset.id.in_(asset_ids))} if asset_ids else {}
    hosts: Dict[str, str] = {}          # host name -> the name Inventory gives the PC (the host name when not linked)
    for s in sources:
        if s.host_name:
            hosts[s.host_name] = assets.get(s.host_asset_id) or hosts.get(s.host_name) or s.host_name
    # which PC has which app and person, so the New test form narrows App by PC and Person by both
    combos = [{"host": h, "app": a, "person": p} for h, a, p in
              db.query(AiObsSource.host_name, AiObsSource.service_name, AiObsSession.user_name)
              .join(AiObsSession, AiObsSession.source_id == AiObsSource.id)
              .filter(AiObsSource.tenant_id == tid, AiObsSession.tenant_id == tid).distinct().limit(MAX_OPTIONS * 5)]
    people = [p for (p,) in db.query(AiObsSession.user_name).filter(
        AiObsSession.tenant_id == tid, AiObsSession.user_name.isnot(None)).distinct().limit(MAX_OPTIONS) if p]
    return {
        "gateway": {"keeps_text": gw_keys.settings_of(tenant)["capture"],
                    "keys": [{"id": k.id, "name": k.name, "models": key_models(k), "side": sides.get(k.connection_id)}
                             for k in gw_key_rows],
                    "side_models": {sd: sorted({m for k in gw_key_rows if sides.get(k.connection_id) == sd for m in key_models(k)}
                                               | {n for n, c in routes if sides.get(c) == sd}) for sd in SIDES},
                    "models": sorted(models), "apps": seen(R.app_tag), "users": seen(R.user_ref)},
        "observability": {"keeps_text": obs_keys.settings_of(tenant)["capture_text"],
                          "hosts": [{"host": h, "name": n} for h, n in sorted(hosts.items(), key=lambda x: x[1].lower())],
                          "apps": sorted({s.service_name for s in sources if s.service_name}),
                          "people": sorted(people), "combos": combos},
        "max_sample": MAX_SAMPLE, "max_days": MAX_DAYS,
    }
