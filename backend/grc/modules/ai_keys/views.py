"""Read views for AI Observability > Keys on PCs and AI Gateway > Providers: keys found on PCs (one group per
fingerprint, registered in CAIVA or not, with what CAIVA knows of their use) and, per provider account, where its key
is used (PCs holding it, PCs calling the provider directly, what the provider reports). Never a key: only the
fingerprint, the last 4 characters and the places."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from .models import AiKeySighting, AiKeyUsageDay
from .service import bank_fps
from .usage import AZURE_NOTE, DAYS, SUPPORTED

PROVIDER_LABELS = {"openai": "OpenAI", "anthropic": "Anthropic", "google": "Google Gemini", "azure_openai": "Azure OpenAI",
                   "groq": "Groq", "xai": "xAI", "mistral": "Mistral", "huggingface": "Hugging Face",
                   "openrouter": "OpenRouter", "other": "Other"}
DIRECT_DAYS = 30
# a key's provider -> the AI service (net_usage.AI_SERVICES) its direct traffic goes to
KEY_SERVICES = {"openai": "openai", "anthropic": "anthropic", "google": "google-gemini", "azure_openai": "azure-openai",
                "groq": "groq", "xai": "xai", "mistral": "mistral", "huggingface": "huggingface",
                "openrouter": "openrouter"}
WATCH_START = datetime(2000, 1, 1)      # direct traffic: everything kept since each PC's network watch began
# A key found only in test code, or whose last 4 read like a placeholder, is a made-up example: listed apart, not counted.
_TEST_PATH = re.compile(r"(^|[\\/])(tests?|__tests__|spec|fixtures?|mocks?|examples?)[\\/]"
                        r"|(^|[\\/])(test_[^\\/]*|[^\\/]*_test\.\w+|[^\\/]*\.(spec|test)\.\w+|conftest\.py)$", re.I)
_PLACEHOLDER_ENDS = {"1234", "2345", "3456", "4567", "5678", "6789", "7890", "0000", "abcd", "bcde", "cdef", "wxyz",
                     "qrst", "uvwx", "mnop", "xxxx", "test", "fake", "only", "tion", "mple", "here"}


def looks_like_example(hint: Optional[str], places: List[str]) -> bool:
    """True when every place is test code, or the key ends like a placeholder (sk-...123456, ...testing-only)."""
    if places and all(_TEST_PATH.search(w or "") for w in places):
        return True
    h = (hint or "").lower()
    return h in _PLACEHOLDER_ENDS or (len(h) == 4 and len(set(h)) == 1)


def _iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def _hosts(db: Session, tenant_id: int, ids) -> Dict[int, str]:
    from grc.models import ITAsset as A
    return {a.id: a.host_name or a.name or a.ip_address or f"asset-{a.id}"
            for a in db.query(A).filter(A.tenant_id == tenant_id, A.id.in_(list(ids) or [-1]))}


def _place(s: AiKeySighting, hosts: Dict[int, str]) -> Dict[str, Any]:
    return {"host_id": s.host_asset_id, "host_name": hosts.get(s.host_asset_id), "kind": s.kind, "where": s.where,
            "scope": s.scope, "user": s.os_user, "app": s.app, "origin": s.origin, "first_seen": _iso(s.first_seen),
            "last_seen": _iso(s.last_seen), "gone_at": _iso(s.gone_at)}


def _account(c) -> Optional[Dict[str, Any]]:
    if c is None:
        return None
    # caiva = CAIVA's own key (1A, never meant to sit on a PC); own = an account the organization added (1B)
    return {"id": c.id, "name": c.name, "provider": c.provider, "kind": "caiva" if getattr(c, "source", None) == "caiva" else "own"}


def sightings(db: Session, tenant_id: int, include_gone: bool = False) -> Dict[str, Any]:
    """Keys found on PCs, one group per fingerprint, the bank's first; with the estate summary."""
    q = db.query(AiKeySighting).filter(AiKeySighting.tenant_id == tenant_id)
    if not include_gone:
        q = q.filter(AiKeySighting.gone_at.is_(None))
    rows = q.order_by(AiKeySighting.last_seen.desc()).all()
    hosts = _hosts(db, tenant_id, {s.host_asset_id for s in rows})
    fps = bank_fps(db, tenant_id)
    by_fp: Dict[str, List[AiKeySighting]] = defaultdict(list)
    for s in rows:
        by_fp[s.fp].append(s)
    groups = []
    for fp, group in by_fp.items():
        acc = fps.get(fp)
        current = [s for s in group if s.gone_at is None]
        groups.append({"fp": fp, "provider": group[0].provider,
                       "provider_label": PROVIDER_LABELS.get(group[0].provider, group[0].provider),
                       "hint": group[0].hint, "bank": acc is not None, "account": _account(acc),
                       "pcs": len({s.host_asset_id for s in current}), "places": [_place(s, hosts) for s in group],
                       "last_seen": _iso(max((s.last_seen for s in group if s.last_seen), default=None)),
                       "example": acc is None and looks_like_example(group[0].hint, [x.where for x in group])})
    groups.sort(key=lambda g: (not g["bank"], -g["pcs"], g["provider"]))
    real = [g for g in groups if not g["example"]]
    examples = [g for g in groups if g["example"]]
    _add_use(db, tenant_id, real, fps)
    return {"groups": real, "examples": examples, "summary": summary_of(real)}


def _add_use(db: Session, tenant_id: int, groups: List[Dict[str, Any]], fps: Dict[str, Any]) -> None:
    """Each group's "use". A key is used straight with the vendor, so CAIVA cannot tie a call to it: what it shows is
    (registered keys) the provider's own report and the gateway calls through that account, and (every key) the
    holding PCs' direct traffic to the key's provider since their network watch began, by any key."""
    from grc.ai_gateway.customer.bypass import counts
    from grc.modules.ai_observability.net_usage import AI_SERVICES, direct_use
    now = datetime.utcnow()
    gw = _gateway_calls(db, tenant_id, [g["account"]["id"] for g in groups if g["account"]], now - timedelta(days=DIRECT_DAYS))
    direct: Dict[str, List[Dict[str, Any]]] = {}
    for service in {KEY_SERVICES[g["provider"]] for g in groups if g["provider"] in KEY_SERVICES}:
        holders = sorted({p["host_id"] for g in groups if KEY_SERVICES.get(g["provider"]) == service for p in g["places"]})
        direct[service] = direct_use(db, tenant_id, [service], WATCH_START, now, host_ids=holders)
    for g in groups:
        acc = fps.get(g["fp"])
        service = KEY_SERVICES.get(g["provider"])
        hosts = {p["host_id"] for p in g["places"]}
        rows = [r for r in direct.get(service, []) if r["host_id"] in hosts]
        g["use"] = {
            "provider_report": _report(db, acc) if acc is not None else None,
            "gateway": gw.get(acc.id, _no_calls()) if acc is not None else None,
            "direct": None if not service else {
                "service": service, "service_name": AI_SERVICES.get(service, {}).get("name", service),
                "rows": [{k: r[k] for k in ("host_id", "host_name", "user", "process", "minutes", "connections", "origin")}
                         | {"first_seen": _iso(r["first_seen"]), "last_seen": _iso(r["last_seen"]),
                            "browser_or_chat_app": not counts(r["process"])} for r in rows]},
        }


def _no_calls() -> Dict[str, Any]:
    return {"days": DIRECT_DAYS, "calls": 0, "tokens": 0, "cost_usd": 0.0, "last_at": None}


def _gateway_calls(db: Session, tenant_id: int, conn_ids: List[int], since: datetime) -> Dict[int, Dict[str, Any]]:
    """Calls through the AI gateway per provider account (connection) since `since`."""
    from sqlalchemy import func
    from grc.ai_gateway.customer.models import AiGatewayRequest as R
    if not conn_ids:
        return {}
    rows = (db.query(R.connection_id, func.count(R.id), func.sum(func.coalesce(R.tokens_in, 0) + func.coalesce(R.tokens_out, 0)),
                     func.sum(R.cost_usd), func.max(R.created_at))
            .filter(R.tenant_id == tenant_id, R.connection_id.in_(conn_ids), R.created_at >= since)
            .group_by(R.connection_id).all())
    return {c: {"days": DIRECT_DAYS, "calls": int(n), "tokens": int(t or 0), "cost_usd": round(float(cost or 0), 4),
                "last_at": _iso(last)} for c, n, t, cost, last in rows}


def _report(db: Session, c) -> Dict[str, Any]:
    """The provider's own usage report for the account, in short (the full one: account() > usage)."""
    u = _usage(db, c)
    out = {k: u.get(k) for k in ("supported", "watching", "pulled_at", "error", "days", "note")}
    if not u["supported"]:
        return out
    mine = u["account_key_by_day"]
    return {**out, "account_key_found": u["account_key_found"],
            "account": {"requests": sum(d["requests"] for d in u["by_day"]), "tokens": u["total_tokens"],
                        "cost_usd": u["total_cost_usd"]},
            "this_key": {"requests": sum(d["requests"] for d in mine),
                         "tokens": sum(d["input_tokens"] + d["output_tokens"] for d in mine)} if u["account_key_found"] else None}


def summary_of(groups: List[Dict[str, Any]]) -> Dict[str, Any]:
    def side(bank: bool) -> Dict[str, int]:
        mine = [g for g in groups if g["bank"] == bank and g["pcs"]]
        return {"keys": len(mine), "pcs": len({p["host_id"] for g in mine for p in g["places"] if not p["gone_at"]})}
    return {"bank_keys": side(True), "other_keys": side(False)}


def _direct(db: Session, tenant_id: int, provider: str) -> Dict[str, Any]:
    from grc.ai_gateway.customer.bypass import PROVIDER_SERVICES, counts, server_hosts
    from grc.modules.ai_observability.net_usage import direct_use
    service = PROVIDER_SERVICES.get(provider)
    if not service:
        return {"supported": False, "rows": []}
    now = datetime.utcnow()
    skip = server_hosts(db, tenant_id)
    found = [r for r in direct_use(db, tenant_id, [service], now - timedelta(days=DIRECT_DAYS), now)
             if r["host_id"] not in skip and counts(r["process"])]
    return {"supported": True, "days": DIRECT_DAYS, "pcs": len({r["host_id"] for r in found}),
            "rows": [{k: r[k] for k in ("host_id", "host_name", "user", "process", "minutes", "origin")}
                     | {"first_seen": _iso(r["first_seen"]), "last_seen": _iso(r["last_seen"])} for r in found]}


def _sum(rows: List[AiKeyUsageDay], key) -> List[Dict[str, Any]]:
    out: Dict[Any, Dict[str, Any]] = {}
    for r in rows:
        k = key(r)
        o = out.setdefault(k, {"key": k, "requests": 0, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0,
                               "cost_usd": 0.0})
        o["requests"] += r.requests or 0
        o["input_tokens"] += r.input_tokens or 0
        o["output_tokens"] += r.output_tokens or 0
        o["cached_tokens"] += r.cached_tokens or 0
        o["cost_usd"] = round(o["cost_usd"] + (r.cost_usd or 0.0), 6)
    return list(out.values())


def _usage(db: Session, c) -> Dict[str, Any]:
    base = {"supported": c.provider in SUPPORTED, "watching": bool(c.watch_usage), "usage_key_set": bool(c.usage_key_enc),
            "pulled_at": _iso(c.usage_pulled_at), "error": c.usage_error, "days": DAYS,
            "note": AZURE_NOTE if c.provider == "azure_openai" else None}
    if not base["supported"]:
        return base
    since = datetime.utcnow().date() - timedelta(days=DAYS - 1)
    rows = (db.query(AiKeyUsageDay).filter(AiKeyUsageDay.tenant_id == c.tenant_id, AiKeyUsageDay.connection_id == c.id,
                                           AiKeyUsageDay.day >= since).all())
    usage = [r for r in rows if r.kind == "usage"]
    cost = [r for r in rows if r.kind == "cost"]
    mine = [r for r in usage if r.is_account_key]
    by = lambda f: sorted(_sum(usage, f), key=lambda o: -(o["input_tokens"] + o["output_tokens"]))  # noqa: E731
    return {**base,
            "account_key_found": any(r.is_account_key for r in rows),
            "by_day": sorted(_sum(usage + cost, lambda r: r.day.isoformat()), key=lambda o: o["key"]),
            "account_key_by_day": sorted(_sum(mine, lambda r: r.day.isoformat()), key=lambda o: o["key"]),
            "by_model": by(lambda r: r.model or "unknown"),
            "by_user": by(lambda r: r.user_id or None),
            "by_project": by(lambda r: r.project_id or None),
            "by_key": sorted(({**o, "account_key": any(r.is_account_key for r in usage if r.api_key_label == o["key"])}
                              for o in _sum(usage, lambda r: r.api_key_label or r.api_key_id or None)),
                             key=lambda o: -(o["input_tokens"] + o["output_tokens"])),
            "cost_by_item": sorted(_sum(cost, lambda r: r.line_item or r.model or "other"), key=lambda o: -o["cost_usd"]),
            "total_cost_usd": round(sum(r.cost_usd or 0.0 for r in cost), 4),
            "total_tokens": sum((r.input_tokens or 0) + (r.output_tokens or 0) for r in usage)}


def account(db: Session, tenant_id: int, c) -> Dict[str, Any]:
    """Where one provider account's key is used."""
    held = []
    if c.key_fp:
        held = (db.query(AiKeySighting).filter(AiKeySighting.tenant_id == tenant_id, AiKeySighting.fp == c.key_fp)
                .order_by(AiKeySighting.gone_at.isnot(None), AiKeySighting.last_seen.desc()).all())
    hosts = _hosts(db, tenant_id, {s.host_asset_id for s in held})
    return {"account": {**_account(c), "api_key_hint": c.api_key_hint, "key_set": bool(c.api_key_enc),
                        "fingerprinted": bool(c.key_fp)},
            "holders": {"pcs": len({s.host_asset_id for s in held if s.gone_at is None}),
                        "places": [_place(s, hosts) for s in held]},
            "direct": _direct(db, tenant_id, c.provider),
            "usage": _usage(db, c)}
