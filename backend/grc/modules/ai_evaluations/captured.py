"""Real-usage experiments: score prompt + reply pairs your apps already sent, instead of a dataset's prompts.

Sources: the customer AI gateway's stored prompts and replies (grc_ai_gateway_payloads, kept while "Store prompts and
replies" is on) and AI Observability turns with captured text (grc_ai_obs_payloads, kept while text capture is on).
No model under test is called: the reply is the one the app really got, and only the judge runs.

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
MAX_SAMPLE = 200
DEFAULT_SAMPLE = 50
MAX_DAYS = 90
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


def check_filter(source: Any, f: Any) -> Dict[str, Any]:
    """The real-usage selection, checked: {source, days, sample, and the source's own filters}."""
    if source not in SOURCES:
        raise Invalid(f"Pick where the real usage comes from: {', '.join(SOURCES)}.")
    f = f if isinstance(f, dict) else {}
    out = {"source": source, "days": _int(f.get("days"), "Days", 1, MAX_DAYS, 7),
           "sample": _int(f.get("sample"), "Sample size", 1, MAX_SAMPLE, DEFAULT_SAMPLE),
           "model": _str(f.get("model"), "Model")}
    if source == "gateway":
        out.update(key_id=_int(f.get("key_id"), "Key", 1, 2**31 - 1), app_tag=_str(f.get("app_tag"), "App"),
                   route=_str(f.get("route"), "Route"))
    else:
        out.update(source_id=_int(f.get("source_id"), "Observability source", 1, 2**31 - 1))
    return {k: v for k, v in out.items() if v is not None}


def describe(f: Dict[str, Any]) -> str:
    """'AI gateway calls, last 7 days, route chat-default' (the experiment's data line)."""
    parts = [SOURCES.get(f.get("source"), "Real usage"), f"last {f.get('days', 7)} days"]
    parts += [f"{k} {f[k]}" for k in ("route", "app_tag", "model") if f.get(k)]
    return ", ".join(parts)


def pick(db: Session, tid: int, f: Dict[str, Any]) -> List[str]:
    """Refs of the newest captured pairs matching the filter, at most f['sample']."""
    since = datetime.utcnow() - timedelta(days=f["days"])
    if f["source"] == "gateway":
        from grc.ai_gateway.customer.models import AiGatewayPayload as P, AiGatewayRequest as R
        q = (db.query(R.id).join(P, P.request_pk == R.id)
             .filter(R.tenant_id == tid, R.created_at >= since, R.endpoint == "chat", R.outcome == "ok",
                     P.reply_json.isnot(None)))
        for col, key in ((R.key_id, "key_id"), (R.app_tag, "app_tag"), (R.route_name, "route"), (R.model, "model")):
            if f.get(key) is not None:
                q = q.filter(col == f[key])
        return [f"gw:{i}" for (i,) in q.order_by(R.created_at.desc(), R.id.desc()).limit(f["sample"])]
    from grc.modules.ai_observability.models import AiObsTurn as T
    q = db.query(T.id).filter(T.tenant_id == tid, T.started_at >= since, T.has_content.is_(True))
    if f.get("source_id") is not None:
        q = q.filter(T.source_id == f["source_id"])
    if f.get("model"):
        q = q.filter(T.model == f["model"])
    return [f"obs:{i}" for (i,) in q.order_by(T.started_at.desc(), T.id.desc()).limit(f["sample"])]


def _text(content: Any) -> str:
    """An OpenAI message's content as text (a string, or the text parts of a list)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def load(db: Session, tid: int, ref: str) -> Optional[Dict[str, Any]]:
    """One captured pair as a run item {id, category, input, output, system, ...}, or None when its text is gone."""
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
                "latency_ms": r.latency_ms, "tokens_in": r.tokens_in, "tokens_out": r.tokens_out}
    if kind == "obs":
        from grc.modules.ai_observability.evals import turn_text
        from grc.modules.ai_observability.models import AiObsSource, AiObsTurn
        t = db.query(AiObsTurn).filter(AiObsTurn.tenant_id == tid, AiObsTurn.id == int(raw)).first()
        if t is None:
            return None
        pair = turn_text(db, t)
        if not pair["input"].strip() or not pair["output"].strip():
            return None
        s = db.query(AiObsSource).filter(AiObsSource.id == t.source_id).first() if t.source_id else None
        return {"id": ref, "category": ((s.agent_name or s.service_name) if s else "observed")[:40],
                "input": pair["input"], "output": pair["output"], "system": None, "model": t.model,
                "latency_ms": None, "tokens_in": t.tokens_in, "tokens_out": t.tokens_out}
    return None


def options(db: Session, tid: int) -> Dict[str, Any]:
    """What the wizard's real-usage step offers: filters per source, and whether each source keeps text at all."""
    from grc.ai_gateway.customer import keys as gw_keys
    from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayRequest, AiGatewayRoute
    from grc.models import Tenant
    from grc.modules.ai_observability import keys as obs_keys
    from grc.modules.ai_observability.models import AiObsSource
    tenant = db.query(Tenant).filter(Tenant.id == tid).first()
    since = datetime.utcnow() - timedelta(days=MAX_DAYS)
    apps = [a for (a,) in db.query(AiGatewayRequest.app_tag).filter(
        AiGatewayRequest.tenant_id == tid, AiGatewayRequest.created_at >= since,
        AiGatewayRequest.app_tag.isnot(None)).distinct().limit(100)]
    return {
        "gateway": {"keeps_text": gw_keys.settings_of(tenant)["capture"],
                    "keys": [{"id": k.id, "name": k.name} for k in
                             db.query(AiGatewayKey).filter(AiGatewayKey.tenant_id == tid).order_by(AiGatewayKey.name)],
                    "routes": [r for (r,) in db.query(AiGatewayRoute.name).filter(AiGatewayRoute.tenant_id == tid)
                               .order_by(AiGatewayRoute.name)],
                    "apps": sorted(apps)},
        "observability": {"keeps_text": obs_keys.settings_of(tenant)["capture_text"],
                          "sources": [{"id": s.id, "name": s.agent_name or s.service_name} for s in
                                      db.query(AiObsSource).filter(AiObsSource.tenant_id == tid)
                                      .order_by(AiObsSource.service_name)]},
        "max_sample": MAX_SAMPLE, "max_days": MAX_DAYS, "default_sample": DEFAULT_SAMPLE,
    }
