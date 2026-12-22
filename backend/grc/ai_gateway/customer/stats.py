"""Read side of the customer AI gateway: the monitoring overview, the request log, key and route views, the AI
inventory rows for routes, the ``ai_gateway_usage`` report rows and the retention purge.

Counts and sums are SQL aggregates. Latency percentiles use percentile_cont on PostgreSQL; other databases (the
test suite's sqlite) compute them in Python from the same rows.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import String, case, cast, func, literal, or_, select
from sqlalchemy.orm import Session

from . import keys as K
from .limits import RESERVATION_TTL_S, budget_state, month_usage
from .models import AiGatewayKey, AiGatewayPayload, AiGatewayRequest, AiGatewayReservation, AiGatewayRoute

R = AiGatewayRequest
RANGES = {"24h": (timedelta(hours=24), "hour"), "7d": (timedelta(days=7), "hour"), "30d": (timedelta(days=30), "day")}
SPLIT_GROUPS = 5
BREAKDOWN_ROWS = 10
LIST_ROWS = 10                  # slowest requests, recent errors
PURGE_BATCH = 1000              # rows per purge statement (short locks on a big log)
NO_APP = "(no app tag)"
NO_USER = "(no user)"
UNKNOWN_HOST = "Unknown machine"
SERVER_HOST = "CAIVA server"    # a call from the CAIVA box itself (loopback)
HOST_ROWS = 200                 # the By PC list
_FMT = {"day": "%Y-%m-%d 00:00:00", "hour": "%Y-%m-%d %H:00:00", "minute": "%Y-%m-%d %H:%M:00"}


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def machine_label(ip: Optional[str], asset_name: Optional[str] = None) -> Optional[str]:
    """How the calling machine reads: its inventory asset, "CAIVA server" (loopback), "Unknown machine", or None
    when no address was recorded."""
    from .callers import is_server
    return asset_name or (SERVER_HOST if is_server(ip) else UNKNOWN_HOST if ip else None)


def provider_label(code: Optional[str]) -> Optional[str]:
    from grc.modules.ai_models.adapters import PROVIDERS
    return PROVIDERS.get(code, code) if code else None


# ─── the account a call ran on (owner 2026-12-14) ────────────────────────────
# 1A: CAIVA's own model (the built-in connection, CAIVA's key and bill). 1B: one of the organization's own AI accounts
# (its key, billed to it by the provider). The request row's connection_id says which.

def _caiva_ids(tenant_id: int):
    from grc.modules.ai_models.models import CAIVA_SOURCE, AiModelConnection as C
    return select(C.id).where(C.tenant_id == tenant_id, C.source == CAIVA_SOURCE)


def account_filter(tenant_id: int, account: Optional[str]) -> list:
    """account: "caiva" (CAIVA's own model), "own" (any of the organization's own accounts) or a connection id."""
    if not account:
        return []
    if account == "caiva":
        return [R.connection_id.in_(_caiva_ids(tenant_id))]
    if account == "own":
        return [R.connection_id.isnot(None), R.connection_id.notin_(_caiva_ids(tenant_id))]
    return [R.connection_id == int(account)]


def accounts(db: Session, tenant_id: int) -> Dict[int, Dict[str, Any]]:
    """{connection id: kind (caiva | own), name, provider_label, label} of the tenant's AI accounts."""
    from grc.modules.ai_models.models import CAIVA_SOURCE, AiModelConnection as C
    out = {}
    for c in db.query(C).filter(C.tenant_id == tenant_id).order_by(C.name):
        caiva = c.source == CAIVA_SOURCE
        out[c.id] = {"kind": "caiva" if caiva else "own", "name": c.name, "provider_label": provider_label(c.provider),
                     "label": "CAIVA's own" if caiva else f"Your account: {c.name}"}
    return out


def key_account(k: AiGatewayKey, accts: Optional[Dict[int, Dict[str, Any]]]) -> Dict[str, Any]:
    """A key's account: caiva | own, or "mixed" when it is not bound to one (an older key) or its account is gone."""
    a = (accts or {}).get(k.connection_id) if k.connection_id is not None else None
    return {"account_kind": a["kind"] if a else "mixed", "connection_id": k.connection_id,
            "connection_name": a["name"] if a else None, "provider_label": a["provider_label"] if a else None}


def _floor(dt: datetime, unit: str) -> datetime:
    dt = dt.replace(minute=0, second=0, microsecond=0)
    return dt.replace(hour=0) if unit == "day" else dt


def _pg(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _bucket(db: Session, unit: str):
    if _pg(db):
        return func.date_trunc(unit, R.created_at)
    return func.strftime(_FMT[unit], R.created_at)


def _as_dt(v: Any) -> datetime:
    return v.replace(tzinfo=None) if isinstance(v, datetime) else datetime.strptime(str(v)[:19], "%Y-%m-%d %H:%M:%S")


def _pct(values: List[int], q: float) -> Optional[int]:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    pos = (len(vals) - 1) * q          # linear interpolation, as percentile_cont
    lo, hi = int(pos), min(int(pos) + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (pos - lo))


def _metrics():
    return [func.count(R.id), func.coalesce(func.sum(case((R.outcome == "error", 1), else_=0)), 0),
            func.coalesce(func.sum(case((R.outcome == "blocked", 1), else_=0)), 0),
            func.coalesce(func.sum(R.tokens_in), 0), func.coalesce(func.sum(R.tokens_out), 0),
            func.coalesce(func.sum(R.cost_usd), 0.0),
            func.coalesce(func.sum(case(((R.cost_usd.is_(None)) & (R.tokens_in.isnot(None)), 1), else_=0)), 0)]


def _row(vals) -> Dict[str, Any]:
    n, err, blk, ti, to, cost, unpriced = vals
    n = int(n or 0)
    return {"requests": n, "errors": int(err or 0), "blocked": int(blk or 0),
            "error_rate": round(int(err or 0) / n, 4) if n else 0.0, "tokens_in": int(ti or 0),
            "tokens_out": int(to or 0), "cost_usd": round(float(cost or 0), 6), "unpriced_requests": int(unpriced or 0)}


def _grouped(db: Session, filters, groups: list) -> Dict[tuple, Dict[str, Any]]:
    """{group values: metrics + p50_ms + p95_ms}."""
    lat = []
    if _pg(db):
        lat = [func.percentile_cont(0.5).within_group(R.latency_ms), func.percentile_cont(0.95).within_group(R.latency_ms)]
    q = db.query(*groups, *_metrics(), *lat).filter(*filters)
    if groups:
        q = q.group_by(*groups)
    out = {}
    for r in q.all():
        g, rest = tuple(r[:len(groups)]), r[len(groups):]
        row = _row(rest[:7])
        if lat:
            row["p50_ms"] = round(rest[7]) if rest[7] is not None else None
            row["p95_ms"] = round(rest[8]) if rest[8] is not None else None
        out[g] = row
    if not lat:
        values: Dict[tuple, List[int]] = {}
        for r in db.query(*groups, R.latency_ms).filter(*filters, R.latency_ms.isnot(None)).all():
            values.setdefault(tuple(r[:len(groups)]), []).append(r[-1])
        for g, row in out.items():
            row["p50_ms"], row["p95_ms"] = _pct(values.get(g, []), 0.5), _pct(values.get(g, []), 0.95)
    return out


def _window(tenant_id: int, since: datetime, until: datetime) -> list:
    """Model traffic only: a /models listing is not a model call (it stays in the request log)."""
    return [R.tenant_id == tenant_id, R.created_at >= since, R.created_at < until, R.endpoint != "models"]


def _empty() -> Dict[str, Any]:
    return {**_row((0, 0, 0, 0, 0, 0.0, 0)), "p50_ms": None, "p95_ms": None}


def overview(db: Session, tenant_id: int, rng: str, by: Optional[str] = None, metric: str = "requests",
             now: Optional[datetime] = None, account: Optional[str] = None) -> Dict[str, Any]:
    span, unit = RANGES[rng]
    now = now or datetime.utcnow()
    since, until = now - span, now
    acc = account_filter(tenant_id, account)
    f = _window(tenant_id, since, until) + acc
    totals = _grouped(db, f, []).get((), _empty())
    previous = _grouped(db, _window(tenant_id, since - span, since) + acc, []).get((), _empty())
    # the two figures never added together for the bill: CAIVA's own model, and the organization's own accounts
    side = case((R.connection_id.in_(_caiva_ids(tenant_id)), "caiva"), (R.connection_id.isnot(None), "own"),
                else_="none").label("side")
    sides = {g[0]: row for g, row in _grouped(db, f, [side]).items()}
    b = _bucket(db, unit).label("b")
    per = {_as_dt(g[0]): row for g, row in _grouped(db, f, [b]).items()}
    step = timedelta(hours=1) if unit == "hour" else timedelta(days=1)
    t, timeline = _floor(since, unit), []
    while t <= now:
        timeline.append({"t": iso(t), **per.get(t, _empty())})
        t += step
    dims = {"key": (R.key_id,), "model": (R.model, R.provider), "app": (R.app_tag,), "user": (R.user_ref,),
            "account": (R.connection_id,)}
    names = dict(db.query(AiGatewayKey.id, AiGatewayKey.name).filter(AiGatewayKey.tenant_id == tenant_id).all())
    accts = accounts(db, tenant_id)
    labels = {i: a["label"] for i, a in accts.items()}
    breakdown = {name: _breakdown(db, f, cols, name, labels if name == "account" else names, metric)
                 for name, cols in dims.items()}
    m = _bucket(db, "minute").label("m")
    peak = db.query(func.count(R.id)).filter(*f).group_by(m).order_by(func.count(R.id).desc()).limit(1).scalar()
    totals["rpm_avg"] = round(totals["requests"] / (span.total_seconds() / 60), 3)
    totals["rpm_peak"] = int(peak or 0)
    rows = lambda *w, order: [request_view(r, accounts=accts)
                              for r in db.query(R).filter(*f, *w).order_by(order, R.id.desc()).limit(LIST_ROWS)]
    out = {"range": rng, "bucket": unit, "from": iso(since), "to": iso(until), "totals": totals, "previous": previous,
           "by_account": {"caiva": sides.get("caiva", _empty()), "own": sides.get("own", _empty())},
           "timeline": timeline, "breakdown": breakdown,
           "slowest": rows(R.outcome == "ok", R.latency_ms.isnot(None), order=R.latency_ms.desc().nullslast()),
           "recent_errors": rows(R.outcome == "error", order=R.created_at.desc()),
           "by_host": by_host(db, tenant_id, f)}
    if by in dims:
        out["split"] = _split(db, f, b, by, dims[by][0], metric, timeline, breakdown[by])
    return out


def _label(name: str, g: tuple, names: Dict[int, str]) -> Dict[str, Any]:
    if name == "key":
        return {"id": g[0], "label": names.get(g[0], f"Key {g[0]}") if g[0] is not None else "(no key)"}
    if name == "model":
        return {"id": g[0], "label": g[0] or "(no model)", "provider": provider_label(g[1])}
    if name == "user":
        return {"id": g[0], "label": g[0] or NO_USER}
    if name == "account":
        return {"id": g[0], "label": names.get(g[0], "Removed account") if g[0] is not None else "(no account)"}
    return {"id": g[0], "label": g[0] or NO_APP}


_RANK = {"requests": lambda r: r["requests"], "tokens": lambda r: r["tokens_in"] + r["tokens_out"],
         "cost": lambda r: r["cost_usd"]}


def _breakdown(db: Session, f, cols, name: str, names: Dict[int, str], metric: str = "requests") -> List[Dict[str, Any]]:
    """The top groups of a dimension, ranked by the chosen metric (requests, tokens or cost)."""
    rows = _grouped(db, f, list(cols))
    rank = _RANK.get(metric, _RANK["requests"])
    items = sorted(({**_label(name, g, names), **row} for g, row in rows.items()), key=lambda r: (-rank(r), -r["requests"]))
    return items[:BREAKDOWN_ROWS]


def _split(db: Session, f, b, by: str, col, metric: str, timeline, top: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The timeline split into the top groups of a dimension (+ "Other") for a stacked chart."""
    field = "cost_usd" if metric == "cost" else "tokens" if metric == "tokens" else "requests"
    groups = top[:SPLIT_GROUPS]
    ids = [g["id"] for g in groups]
    labels = {g["id"]: g["label"] for g in groups}
    agg = {"requests": func.count(R.id), "cost_usd": func.coalesce(func.sum(R.cost_usd), 0.0),
           "tokens": func.coalesce(func.sum(R.tokens_in), 0) + func.coalesce(func.sum(R.tokens_out), 0)}[field]
    series: Dict[datetime, Dict[str, float]] = {}
    for bucket, gid, v in db.query(b, col, agg).filter(*f).group_by(b, col).all():
        name = labels.get(gid, "Other")
        slot = series.setdefault(_as_dt(bucket), {})
        slot[name] = round(slot.get(name, 0) + float(v or 0), 6)
    names = [labels[i] for i in ids] + (["Other"] if any("Other" in s for s in series.values()) else [])
    points = [{"t": p["t"], **{n: series.get(_as_dt(p["t"][:19].replace("T", " ")), {}).get(n, 0) for n in names}}
              for p in timeline]
    return {"by": by, "metric": field, "groups": names, "timeline": points}


# ─── the calling PC or server ────────────────────────────────────────────────

def host_names(db: Session, tenant_id: int, ids: Iterable[Optional[int]]) -> Dict[int, str]:
    """{asset id: its display name} for the inventory assets of this tenant among ids."""
    from grc.models import ITAsset as A
    ids = list({i for i in ids if i is not None})
    if not ids:
        return {}
    return {i: (h or n or ip or f"Asset {i}") for i, h, n, ip in
            db.query(A.id, A.host_name, A.name, A.ip_address).filter(A.tenant_id == tenant_id, A.id.in_(ids))}


def by_host(db: Session, tenant_id: int, f: list) -> List[Dict[str, Any]]:
    """Traffic per calling machine: an inventory asset, else its address ("Unknown machine"), most requests first.
    Requests, errors, distinct users and keys, tokens, cost, last seen."""
    gid = func.coalesce(literal("a:").concat(cast(R.host_asset_id, String)),
                        literal("ip:").concat(func.coalesce(R.client_ip, "")))
    q = (db.query(gid.label("g"), func.count(R.id), func.coalesce(func.sum(case((R.outcome == "error", 1), else_=0)), 0),
                  func.count(func.distinct(R.user_ref)), func.count(func.distinct(R.key_id)),
                  func.coalesce(func.sum(R.tokens_in), 0), func.coalesce(func.sum(R.tokens_out), 0),
                  func.coalesce(func.sum(R.cost_usd), 0.0), func.max(R.created_at), _metrics()[6])
         .filter(*f).group_by(gid).order_by(func.count(R.id).desc()).limit(HOST_ROWS).all())
    ids = [int(g[2:]) for g, *_ in q if g.startswith("a:")]
    names = host_names(db, tenant_id, ids)
    ips = dict(db.query(R.host_asset_id, func.max(R.client_ip)).filter(*f, R.host_asset_id.in_(ids or [-1]))
               .group_by(R.host_asset_id).all())
    out = []
    for g, n, err, users, keys, ti, to, cost, last, unpriced in q:
        asset = int(g[2:]) if g.startswith("a:") else None
        ip = ips.get(asset) if asset is not None else (g[3:] or None)
        out.append({"key": g, "id": asset, "ip": ip,
                    "label": names.get(asset, f"Asset {asset}") if asset is not None else machine_label(ip) or UNKNOWN_HOST,
                    "requests": int(n), "errors": int(err or 0), "error_rate": round(int(err or 0) / n, 4) if n else 0.0,
                    "users": int(users or 0), "keys": int(keys or 0), "tokens_in": int(ti or 0), "tokens_out": int(to or 0),
                    "cost_usd": round(float(cost or 0), 6), "unpriced_requests": int(unpriced or 0),
                    "last_seen": iso(_as_dt(last)) if last else None})
    return out


# ─── request log ─────────────────────────────────────────────────────────────

SORTS = {"created_at": R.created_at, "latency_ms": R.latency_ms, "tokens": R.tokens_in, "cost_usd": R.cost_usd,
         "status_code": R.status_code}


def request_filters(tenant_id: int, *, since: Optional[datetime] = None, until: Optional[datetime] = None,
                    outcome: Optional[str] = None, key_id: Optional[int] = None, app_tag: Optional[str] = None,
                    route: Optional[str] = None, model: Optional[str] = None, provider: Optional[str] = None,
                    error_class: Optional[str] = None, endpoint: Optional[str] = None, guardrail: Optional[str] = None,
                    q: Optional[str] = None, host_id: Optional[int] = None, account: Optional[str] = None) -> list:
    f = [R.tenant_id == tenant_id] + account_filter(tenant_id, account)
    if since:
        f.append(R.created_at >= since)
    if until:
        f.append(R.created_at < until)
    for col, v in ((R.outcome, outcome), (R.key_id, key_id), (R.route_name, route), (R.model, model),
                   (R.provider, provider), (R.error_class, error_class), (R.endpoint, endpoint),
                   (R.guardrail_decision, guardrail), (R.host_asset_id, host_id)):
        if v is not None and v != "":
            f.append(col == v)
    if app_tag:
        f.append(R.app_tag.is_(None) if app_tag == NO_APP else R.app_tag == app_tag)
    if q and q.strip():
        like = f"%{q.strip()[:100].lower()}%"
        f.append(or_(func.lower(R.request_id).like(like), func.lower(R.user_ref).like(like),
                     func.lower(R.key_name).like(like), func.lower(R.route_name).like(like),
                     func.lower(R.client_ip).like(like)))
    return f


def request_view(r: AiGatewayRequest, full: bool = False, hosts: Optional[Dict[int, str]] = None,
                 accounts: Optional[Dict[int, Dict[str, Any]]] = None) -> Dict[str, Any]:
    a = (accounts or {}).get(r.connection_id) if r.connection_id is not None else None
    out = {"id": r.id, "request_id": r.request_id, "created_at": iso(r.created_at), "endpoint": r.endpoint,
           "key_id": r.key_id, "key_name": r.key_name, "app_tag": r.app_tag, "user": r.user_ref,
           "route": r.route_name, "provider": r.provider, "model": r.model, "upstream_model": r.upstream_model,
           "stream": bool(r.stream), "status_code": r.status_code, "outcome": r.outcome, "error_class": r.error_class,
           "tokens_in": r.tokens_in, "tokens_out": r.tokens_out, "cost_usd": r.cost_usd, "cost_basis": r.cost_basis,
           "provider_label": provider_label(r.provider), "latency_ms": r.latency_ms,
           "ttft_ms": r.ttft_ms, "guardrail_mode": r.guardrail_mode, "guardrail_decision": r.guardrail_decision,
           "guardrail_count": len(r.guardrail_hits or []), "usage_estimated": bool(r.usage_estimated),
           "client_ip": r.client_ip,
           "host": {"id": r.host_asset_id, "name": (hosts or {}).get(r.host_asset_id)} if r.host_asset_id else None,
           "machine": machine_label(r.client_ip, (hosts or {}).get(r.host_asset_id) if r.host_asset_id else None),
           "connection_id": r.connection_id, "failovers": r.failovers or 0,
           "account": ({"kind": a["kind"], "name": a["name"], "label": a["label"]} if a
                       else {"kind": "removed", "name": None, "label": "Removed account"} if r.connection_id else None)}
    if full:
        from .health import tokens_per_s
        total = (r.tokens_in or 0) + (r.tokens_out or 0) if r.tokens_in is not None or r.tokens_out is not None else None
        out.update(error_message=r.error_message, guardrail_hits=r.guardrail_hits or [],
                   finish_reason=r.finish_reason, timings=r.timings or {}, tokens_total=total,
                   tokens_per_s=tokens_per_s(r), content_deleted_by=r.content_deleted_by,
                   attempts=[{**t, "account": ((accounts or {}).get(t.get("connection_id")) or {}).get("label",
                                                                                                  "Removed account")}
                             for t in r.attempts or [] if isinstance(t, dict)],
                   content_deleted_at=iso(r.content_deleted_at))
    return out


def list_requests(db: Session, f: list, page: int, page_size: int, sort: str, tenant_id: Optional[int] = None) -> Dict[str, Any]:
    desc = sort.startswith("-")
    col = SORTS.get(sort.lstrip("-"), R.created_at)
    q = db.query(R).filter(*f)
    total = q.count()
    order = (col.desc() if desc else col.asc()).nullslast()       # rows with no value last, both directions
    rows = q.order_by(order, R.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    hosts = host_names(db, tenant_id, (r.host_asset_id for r in rows)) if tenant_id is not None else {}
    accts = accounts(db, tenant_id) if tenant_id is not None else {}
    return {"items": [request_view(r, hosts=hosts, accounts=accts) for r in rows], "total": total, "page": page, "page_size": page_size}


def facets(db: Session, tenant_id: int, since: Optional[datetime]) -> Dict[str, Any]:
    f = [R.tenant_id == tenant_id] + ([R.created_at >= since] if since else [])

    def distinct(col):
        return sorted({v for (v,) in db.query(col).filter(*f).distinct().all() if v})
    keys = {kid: name for kid, name in db.query(AiGatewayKey.id, AiGatewayKey.name).filter(AiGatewayKey.tenant_id == tenant_id)}
    return {"keys": [{"id": i, "name": n} for i, n in sorted(keys.items(), key=lambda kv: kv[1].lower())],
            "apps": distinct(R.app_tag) + ([NO_APP] if db.query(R.id).filter(*f, R.app_tag.is_(None)).first() else []),
            "routes": distinct(R.route_name), "models": distinct(R.model), "providers": distinct(R.provider),
            "error_classes": distinct(R.error_class),
            "accounts": [{"id": i, "name": a["name"], "kind": a["kind"]} for i, a in accounts(db, tenant_id).items()],
            "hosts": sorted(({"id": i, "name": n} for i, n in host_names(db, tenant_id, distinct(R.host_asset_id)).items()),
                            key=lambda h: h["name"].lower())}


# ─── keys and routes ─────────────────────────────────────────────────────────

def key_view(k: AiGatewayKey, used: Optional[Dict[str, float]] = None, refused: Optional[Dict[str, Any]] = None,
             accts: Optional[Dict[int, Dict[str, Any]]] = None) -> Dict[str, Any]:
    used = used or {"requests": 0, "tokens": 0, "cost_usd": 0.0}
    return {"id": k.id, "name": k.name, "owner": k.owner, "owner_type": k.owner_type, "owner_email": k.owner_email,
            "owner_team": k.owner_team, "owner_user_id": k.owner_user_id, "app_tag": k.app_tag,
            "prefix": k.key_prefix, "last4": k.key_last4, "status": K.state(k),
            "allowed_routes": k.allowed_routes, "capture": k.capture is not False, "budget_tokens": k.budget_tokens, "budget_usd": k.budget_usd,
            "budget_mode": k.budget_mode, "rpm_limit": k.rpm_limit, "tpm_limit": k.tpm_limit,
            "max_concurrent": k.max_concurrent, "max_output_tokens": k.max_output_tokens,
            "expires_at": iso(k.expires_at), "revoked_at": iso(k.revoked_at), "last_used_at": iso(k.last_used_at),
            "created_at": iso(k.created_at), "month": used, "budget": budget_state(k, used), "refused": refused,
            **key_account(k, accts)}


def keys_listed(db: Session, tenant_id: int) -> List[Dict[str, Any]]:
    rows = db.query(AiGatewayKey).filter(AiGatewayKey.tenant_id == tenant_id).order_by(AiGatewayKey.created_at.desc()).all()
    from .refusals import by_key
    used = month_usage(db, tenant_id, [k.id for k in rows])
    refused = by_key(db, tenant_id, [k.id for k in rows])
    # calls this month on a model with no price: their cost is unknown, not $0 (the counter only sums priced costs)
    start = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    unpriced = dict(db.query(R.key_id, func.count(R.id)).filter(
        R.tenant_id == tenant_id, R.created_at >= start, R.cost_usd.is_(None), R.tokens_in.isnot(None)).group_by(R.key_id).all())
    for kid, n in unpriced.items():
        if kid in used:
            used[kid] = {**used[kid], "unpriced": int(n)}
    accts = accounts(db, tenant_id)
    return [key_view(k, used.get(k.id), refused.get(k.id), accts) for k in rows]


def own_usage(db: Session, tenant_id: int, since: datetime, until: datetime) -> Dict[str, Any]:
    """1B: calls, tokens and cost per own AI account and per CAIVA key on it, from the gateway's request log. Billed
    by the provider to the organization, so never part of CAIVA's AI usage. Every own account is listed, used or not."""
    per = _grouped(db, _window(tenant_id, since, until) + account_filter(tenant_id, "own"), [R.connection_id, R.key_id])
    names = dict(db.query(AiGatewayKey.id, AiGatewayKey.name).filter(AiGatewayKey.tenant_id == tenant_id).all())
    out = {i: {"connection_id": i, "name": a["name"], "provider_label": a["provider_label"], "keys": []}
           for i, a in accounts(db, tenant_id).items() if a["kind"] == "own"}
    for (cid, kid), row in per.items():
        acct = out.setdefault(cid, {"connection_id": cid, "name": "Removed account", "provider_label": None, "keys": []})
        acct["keys"].append({"key_id": kid, "name": names.get(kid, f"Key {kid}") if kid is not None else "(no key)", **row})
    fields = ("requests", "errors", "tokens_in", "tokens_out", "unpriced_requests")
    for a in out.values():
        a["keys"].sort(key=lambda r: (-(r["tokens_in"] + r["tokens_out"]), -r["requests"]))
        a.update({f: sum(r[f] for r in a["keys"]) for f in fields}, cost_usd=round(sum(r["cost_usd"] for r in a["keys"]), 6))
    items = sorted(out.values(), key=lambda a: (-(a["tokens_in"] + a["tokens_out"]), a["name"].lower()))
    totals = {f: sum(a[f] for a in items) for f in fields}
    return {"from": iso(since), "to": iso(until), "accounts": items,
            "totals": {**totals, "cost_usd": round(sum(a["cost_usd"] for a in items), 6)}}


def route_view(r: AiGatewayRoute, conn: Any = None, stats: Optional[Dict[str, Any]] = None,
               overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """price_basis: tenant | list (the model's price, by name when the provider has none) | None: no price set."""
    from grc.modules.ai_models import pricing
    from grc.modules.ai_models.adapters import PROVIDERS
    p = pricing.call_price(conn.provider, r.model, overrides, by_name=True) if conn else None
    return {"id": r.id, "name": r.name, "connection_id": r.connection_id, "model": r.model, "description": r.description,
            "max_output_tokens": r.max_output_tokens, "enabled": bool(r.enabled), "fallbacks": list(r.fallbacks or []), "balance": r.balance or "off", "created_at": iso(r.created_at), "updated_at": iso(r.updated_at),
            "connection": ({"id": conn.id, "name": conn.name, "provider": conn.provider,
                            "provider_label": PROVIDERS.get(conn.provider, conn.provider)} if conn else None),
            "price_basis": p["set_by"] if p else None,
            "last_7d": stats or {"requests": 0, "errors": 0, "cost_usd": 0.0}}


def routes_listed(db: Session, tenant_id: int) -> List[Dict[str, Any]]:
    from grc.modules.ai_models.models import AiModelConnection
    rows = db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == tenant_id).order_by(AiGatewayRoute.name).all()
    conns = {c.id: c for c in db.query(AiModelConnection).filter(AiModelConnection.tenant_id == tenant_id)}
    since = datetime.utcnow() - timedelta(days=7)
    stats = {name: {"requests": int(n), "errors": int(e), "cost_usd": round(float(c or 0), 6)}
             for name, n, e, c in db.query(R.route_name, func.count(R.id),
                                           func.coalesce(func.sum(case((R.outcome == "error", 1), else_=0)), 0),
                                           func.coalesce(func.sum(R.cost_usd), 0.0))
             .filter(R.tenant_id == tenant_id, R.created_at >= since).group_by(R.route_name)}
    from grc.modules.ai_models import pricing
    overrides = pricing.tenant_overrides(db, tenant_id)
    return [route_view(r, conns.get(r.connection_id), stats.get(r.name), overrides) for r in rows]


# ─── AI inventory: gateway routes are sanctioned AI items (plan §8.23, read time) ─

def inventory_rows(db: Session, tenant_id: int) -> List[Dict[str, Any]]:
    """One AI inventory row per enabled route, in the shape of ai_inventory.router._row. No host, no findings, no
    risk score, no Track as asset; approval is "approved" (a route is sanctioned by being set up)."""
    from grc.modules.ai_models.models import AiModelConnection
    from grc.modules.ai_models.adapters import PROVIDERS
    routes = (db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == tenant_id, AiGatewayRoute.enabled.is_(True))
              .order_by(AiGatewayRoute.name).all())
    if not routes:
        return []
    conns = {c.id: c for c in db.query(AiModelConnection).filter(AiModelConnection.tenant_id == tenant_id)}
    last = dict(db.query(R.route_name, func.max(R.created_at)).filter(R.tenant_id == tenant_id).group_by(R.route_name).all())
    out = []
    for r in routes:
        c = conns.get(r.connection_id)
        seen = {"first_seen": iso(r.created_at), "last_seen": iso(last.get(r.name) or r.updated_at or r.created_at)}
        out.append({
            "id": f"gateway:{r.id}", "host_asset_id": None, "host_name": None, "host_ip": None, "tracked_asset_id": None,
            "software_key": None, "key": f"gateway:{r.name}", "category": "model_api",
            "category_label": "Model API (gateway)", "name": r.name, "version": None, "users": [], "running": True,
            "exposed": False, "listen": [], "models": [{"name": r.model}], "model_count": 1, "mcp_servers": [],
            "approval": {"status": "approved", "conditions": None}, "needs_approval": False, "sources": ["gateway"],
            "source_detail": {"gateway": seen}, "status": "present", "removed_at": None, **seen,
            "factor_scores": {}, "risk": 0.0, "scored_at": None,
            "provider": PROVIDERS.get(c.provider, c.provider) if c else None, "deployment": "gateway route",
            "data_flow": None, "model_connection": False, "read_only": True,
            "gateway": {"route_id": r.id, "route": r.name, "model": r.model, "description": r.description,
                        "connection_id": r.connection_id, "connection_name": c.name if c else None,
                        "link": "/ai/gateway?tab=routes"}})
    return out


# ─── report dataset ai_gateway_usage ─────────────────────────────────────────

USAGE_FIELDS = [("day", "Day (UTC)"), ("key_name", "Key"), ("app_tag", "App"), ("route_name", "Route"),
                ("model", "Model"), ("provider", "Provider"), ("requests", "Requests"), ("errors", "Errors"),
                ("blocked", "Blocked"), ("tokens_in", "Tokens in"), ("tokens_out", "Tokens out"),
                ("cost_usd", "Cost (USD)"), ("p95_latency_ms", "p95 latency (ms)")]


def usage_rows(db: Session, rows: Iterable[AiGatewayRequest]) -> List[Dict[str, Any]]:
    """One row per (day, key, app tag, route, model) over the request rows the report's filters selected."""
    groups: Dict[tuple, Dict[str, Any]] = {}
    lat: Dict[tuple, List[int]] = {}
    for r in rows:
        g = ((r.created_at or datetime.utcnow()).date().isoformat(), r.key_id, r.app_tag, r.route_name, r.model)
        cur = groups.setdefault(g, {"day": g[0], "key_name": r.key_name, "app_tag": r.app_tag or NO_APP,
                                    "route_name": r.route_name, "model": r.model, "provider": r.provider,
                                    "requests": 0, "errors": 0, "blocked": 0, "tokens_in": 0, "tokens_out": 0,
                                    "cost_usd": None})
        cur["requests"] += 1
        cur["errors"] += r.outcome == "error"
        cur["blocked"] += r.outcome == "blocked"
        cur["tokens_in"] += r.tokens_in or 0
        cur["tokens_out"] += r.tokens_out or 0
        if r.cost_usd is not None:
            cur["cost_usd"] = round((cur["cost_usd"] or 0) + r.cost_usd, 6)
        if r.latency_ms is not None:
            lat.setdefault(g, []).append(r.latency_ms)
    for g, cur in groups.items():
        cur["p95_latency_ms"] = _pct(lat.get(g, []), 0.95)
    return sorted(groups.values(), key=lambda x: (x["day"], -x["requests"]), reverse=True)


# ─── retention ───────────────────────────────────────────────────────────────

def purge(db: Session, tenant_id: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """Delete captured prompts and replies past the payload retention (their request rows then say "deleted by the
    retention policy"), log rows past the request-log retention (with whatever payload is left), and reservations
    of calls that never got logged. In batches of PURGE_BATCH, committing each. The monthly usage counters stay."""
    from grc.models import Tenant
    P = AiGatewayPayload
    now = now or datetime.utcnow()
    cfg = K.settings_of(db.query(Tenant).filter(Tenant.id == tenant_id).first())
    content_cut = now - timedelta(days=cfg["payload_retention_days"])
    log_cut = now - timedelta(days=cfg["retention_days"])
    payloads = deleted = 0
    while True:                 # payloads past their own retention: the request row stays and records why
        ids = [i for (i,) in db.query(P.request_pk).filter(P.tenant_id == tenant_id, P.created_at < content_cut)
               .limit(PURGE_BATCH)]
        if not ids:
            break
        payloads += db.query(P).filter(P.tenant_id == tenant_id, P.request_pk.in_(ids)).delete(synchronize_session=False)
        db.query(R).filter(R.tenant_id == tenant_id, R.id.in_(ids), R.created_at >= log_cut).update(
            {"content_deleted_by": "retention policy", "content_deleted_at": now}, synchronize_session=False)
        db.commit()
    while True:                 # log rows past the log retention, with their payloads
        ids = [i for (i,) in db.query(R.id).filter(R.tenant_id == tenant_id, R.created_at < log_cut).limit(PURGE_BATCH)]
        if not ids:
            break
        payloads += db.query(P).filter(P.tenant_id == tenant_id, P.request_pk.in_(ids)).delete(synchronize_session=False)
        deleted += db.query(R).filter(R.tenant_id == tenant_id, R.id.in_(ids)).delete(synchronize_session=False)
        db.commit()
    from .models import AiGatewayRefusal as F
    db.query(F).filter(F.tenant_id == tenant_id, F.last_at < log_cut).delete(synchronize_session=False)
    from .mcp import purge as purge_mcp
    purge_mcp(db, tenant_id, log_cut)        # MCP tool calls: same retention as the request log
    Rv = AiGatewayReservation
    db.query(Rv).filter(Rv.tenant_id == tenant_id, Rv.created_at < now - timedelta(seconds=RESERVATION_TTL_S)).delete(
        synchronize_session=False)
    db.commit()
    return {"deleted": deleted, "payloads_deleted": payloads}
