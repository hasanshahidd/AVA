"""Monthly budgets (calendar month, UTC), per-minute rate limits and the in-flight cap of a virtual key, all checked
before the upstream call while the key's row is locked (proxy._admit), so concurrent calls see each other.

A call in flight holds a reservation (its estimated tokens and cost); budgets, TPM and the concurrency cap count
reservations, and the logged call replaces its reservation with its real usage. Monthly usage is a per-key counter
(grc_ai_gateway_key_usage) that log retention and request deletes do not touch.

Rate limits count in Redis when it answers (one fixed window per minute, shared by every API worker); otherwise from
the request log over the last 60 seconds. A Redis failure is remembered for a minute so a dead Redis costs one
connect timeout a minute, not one per call.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import AiGatewayKey, AiGatewayKeyUsage, AiGatewayRequest, AiGatewayReservation

logger = logging.getLogger(__name__)

_REDIS_RETRY_S = 60.0
RESERVATION_TTL_S = 360         # proxy.UPSTREAM_TIMEOUT_S + a minute: an older reservation is a lost call, not in flight
_redis_state: Dict[str, Any] = {"client": None, "down_until": 0.0}


def month_tag(now: Optional[datetime] = None) -> str:
    return (now or datetime.utcnow()).strftime("%Y-%m")


def month_usage(db: Session, tenant_id: int, key_ids=None, now: Optional[datetime] = None) -> Dict[int, Dict[str, float]]:
    """{key_id: {requests, tokens, cost_usd}} this month (UTC), from the per-key counter."""
    U = AiGatewayKeyUsage
    q = db.query(U.key_id, U.requests, U.tokens, U.cost_usd).filter(U.tenant_id == tenant_id, U.month == month_tag(now))
    if key_ids is not None:
        q = q.filter(U.key_id.in_(list(key_ids) or [-1]))
    return {kid: {"requests": int(n or 0), "tokens": int(t or 0), "cost_usd": float(c or 0)} for kid, n, t, c in q.all()}


def count_usage(db: Session, tenant_id: int, key_id: int, tokens: int, cost: float, now: Optional[datetime] = None) -> None:
    """Add one logged call to its key's month counter: one atomic UPDATE; the month's first call inserts the row
    under the key's row lock. The caller commits."""
    U = AiGatewayKeyUsage
    tag = month_tag(now)
    add = {U.requests: U.requests + 1, U.tokens: U.tokens + tokens, U.cost_usd: U.cost_usd + cost}
    q = db.query(U).filter(U.key_id == key_id, U.month == tag)
    if q.update(add, synchronize_session=False):
        return
    db.query(AiGatewayKey.id).filter(AiGatewayKey.id == key_id).with_for_update().first()
    if not q.update(add, synchronize_session=False):
        db.add(U(tenant_id=tenant_id, key_id=key_id, month=tag, requests=1, tokens=tokens, cost_usd=cost))
        db.flush()


def in_flight(db: Session, k: AiGatewayKey, now: Optional[datetime] = None) -> Tuple[int, int, float]:
    """(calls, reserved tokens, reserved USD) of the key's calls in flight."""
    Rv = AiGatewayReservation
    since = (now or datetime.utcnow()) - timedelta(seconds=RESERVATION_TTL_S)
    n, t, c = (db.query(func.count(Rv.id), func.coalesce(func.sum(Rv.tokens), 0), func.coalesce(func.sum(Rv.cost_usd), 0.0))
               .filter(Rv.tenant_id == k.tenant_id, Rv.key_id == k.id, Rv.created_at >= since).one())
    return int(n or 0), int(t or 0), float(c or 0)


def budget_state(k: AiGatewayKey, used: Dict[str, float]) -> Dict[str, Any]:
    """Percent of each budget used and whether the key is over a budget."""
    tok = (100.0 * used.get("tokens", 0) / k.budget_tokens) if k.budget_tokens else None
    usd = (100.0 * used.get("cost_usd", 0) / k.budget_usd) if k.budget_usd else None
    pct = max((p for p in (tok, usd) if p is not None), default=None)
    return {"pct_tokens": tok, "pct_cost": usd, "pct": pct, "exceeded": pct is not None and pct >= 100}


# ─── rate limits ─────────────────────────────────────────────────────────────

def _redis():
    now = time.monotonic()
    if now < _redis_state["down_until"]:
        return None
    if _redis_state["client"] is None:
        try:
            import redis
            from grc.config import REDIS_URL
            _redis_state["client"] = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.3, socket_timeout=0.3)
        except Exception:  # noqa: BLE001
            _redis_state["down_until"] = now + _REDIS_RETRY_S
            return None
    return _redis_state["client"]


def _redis_failed() -> None:
    logger.warning("AI gateway: Redis unavailable for rate limits; counting from the request log", exc_info=True)
    _redis_state["down_until"] = time.monotonic() + _REDIS_RETRY_S


def _window(slug: str, key_id: int) -> str:
    return f"aigw:{slug}:{key_id}:{int(time.time() // 60)}"


def check_rate(db: Session, slug: str, k: AiGatewayKey, tokens: int = 0,
               flight: Tuple[int, int] = (0, 0)) -> Tuple[Optional[int], Optional[str]]:
    """(None, Redis window) when the call may go ahead, else (seconds to wait, None). RPM counts this call; TPM
    refuses once the minute's tokens, in-flight estimates included, reach the limit. In Redis the call's estimate
    (tokens) is added to the window at once (INCRBY, atomic across workers) and settled when the call is logged.
    The log fallback runs under the key's row lock and adds flight (calls, tokens in flight)."""
    if not k.rpm_limit and not k.tpm_limit:
        return None, None
    wait = 60 - int(time.time()) % 60 or 1
    r = _redis()
    if r is not None:
        try:
            w = _window(slug, k.id)
            pipe = r.pipeline()
            pipe.incr(f"{w}:r")
            pipe.expire(f"{w}:r", 120)
            pipe.incrby(f"{w}:t", tokens)
            pipe.expire(f"{w}:t", 120)
            calls, _ok, total, _ok2 = pipe.execute()
            if (k.rpm_limit and int(calls) > k.rpm_limit) or (k.tpm_limit and int(total) - tokens >= k.tpm_limit):
                if tokens:
                    undo = r.pipeline()
                    undo.incrby(f"{w}:t", -tokens)
                    undo.execute()
                return wait, None
            return None, w
        except Exception:  # noqa: BLE001
            _redis_failed()
    R = AiGatewayRequest
    since = datetime.utcnow() - timedelta(seconds=60)
    n, toks, oldest = (db.query(func.count(R.id), func.coalesce(func.sum(R.tokens_in), 0) + func.coalesce(func.sum(R.tokens_out), 0),
                                func.min(R.created_at))
                       .filter(R.tenant_id == k.tenant_id, R.key_id == k.id, R.created_at >= since).one())
    if (k.rpm_limit and n + flight[0] + 1 > k.rpm_limit) or (k.tpm_limit and int(toks or 0) + flight[1] >= k.tpm_limit):
        return max(1, int(((oldest or since) + timedelta(seconds=60) - datetime.utcnow()).total_seconds()) + 1), None
    return None, None


def settle_tokens(slug: str, k_id: int, tpm_limit: Optional[int], window: Optional[str], reserved: int,
                  actual: int) -> None:
    """After a call: replace its estimate in the window it was admitted in with its real tokens (no window: Redis
    was down then; count the tokens in this minute's window). The log is the fallback's source."""
    w, delta = (window, actual - reserved) if window else (_window(slug, k_id), actual)
    if not tpm_limit or delta == 0:
        return
    r = _redis()
    if r is None:
        return
    try:
        pipe = r.pipeline()
        pipe.incrby(f"{w}:t", delta)
        pipe.expire(f"{w}:t", 120)
        pipe.execute()
    except Exception:  # noqa: BLE001
        _redis_failed()
