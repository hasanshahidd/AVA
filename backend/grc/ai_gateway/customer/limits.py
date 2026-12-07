"""Monthly budgets (calendar month, UTC) and per-minute rate limits of a virtual key. Both are checked before the
upstream call.

Rate limits count in Redis when it answers (one fixed window per minute, shared by every API worker); otherwise from
the request log over the last 60 seconds. A Redis failure is remembered for a minute so a dead Redis costs one
connect timeout a minute, not one per call.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import AiGatewayKey, AiGatewayRequest

logger = logging.getLogger(__name__)

_REDIS_RETRY_S = 60.0
_redis_state: Dict[str, Any] = {"client": None, "down_until": 0.0}


def month_start(now: Optional[datetime] = None) -> datetime:
    return (now or datetime.utcnow()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def month_tag(now: Optional[datetime] = None) -> str:
    return (now or datetime.utcnow()).strftime("%Y-%m")


def month_usage(db: Session, tenant_id: int, key_ids=None, now: Optional[datetime] = None) -> Dict[int, Dict[str, float]]:
    """{key_id: {requests, tokens, cost_usd}} since the start of this month."""
    R = AiGatewayRequest
    q = (db.query(R.key_id, func.count(R.id), func.coalesce(func.sum(R.tokens_in), 0),
                  func.coalesce(func.sum(R.tokens_out), 0), func.coalesce(func.sum(R.cost_usd), 0.0))
         .filter(R.tenant_id == tenant_id, R.created_at >= month_start(now), R.key_id.isnot(None)))
    if key_ids is not None:
        q = q.filter(R.key_id.in_(list(key_ids) or [-1]))
    return {kid: {"requests": int(n), "tokens": int(ti) + int(to), "cost_usd": float(c)}
            for kid, n, ti, to, c in q.group_by(R.key_id).all()}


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


def check_rate(db: Session, slug: str, k: AiGatewayKey) -> Optional[int]:
    """None when the call may go ahead, else the seconds to wait (RPM: this call counted; TPM: tokens used)."""
    if not k.rpm_limit and not k.tpm_limit:
        return None
    wait = 60 - int(time.time()) % 60 or 1
    r = _redis()
    if r is not None:
        try:
            w = _window(slug, k.id)
            pipe = r.pipeline()
            pipe.incr(f"{w}:r")
            pipe.expire(f"{w}:r", 120)
            pipe.get(f"{w}:t")
            calls, _ok, tokens = pipe.execute()
            if (k.rpm_limit and int(calls) > k.rpm_limit) or (k.tpm_limit and int(tokens or 0) >= k.tpm_limit):
                return wait
            return None
        except Exception:  # noqa: BLE001
            _redis_failed()
    R = AiGatewayRequest
    since = datetime.utcnow() - timedelta(seconds=60)
    n, toks, oldest = (db.query(func.count(R.id), func.coalesce(func.sum(R.tokens_in), 0) + func.coalesce(func.sum(R.tokens_out), 0),
                                func.min(R.created_at))
                       .filter(R.tenant_id == k.tenant_id, R.key_id == k.id, R.created_at >= since).one())
    if (k.rpm_limit and n + 1 > k.rpm_limit) or (k.tpm_limit and int(toks or 0) >= k.tpm_limit):
        return max(1, int(((oldest or since) + timedelta(seconds=60) - datetime.utcnow()).total_seconds()) + 1)
    return None


def add_tokens(slug: str, k_id: int, tpm_limit: Optional[int], tokens: int) -> None:
    """After a call: count its tokens in this minute's Redis window (the log is the fallback's source)."""
    if not tpm_limit or tokens <= 0:
        return
    r = _redis()
    if r is None:
        return
    try:
        w = _window(slug, k_id)
        pipe = r.pipeline()
        pipe.incrby(f"{w}:t", tokens)
        pipe.expire(f"{w}:t", 120)
        pipe.execute()
    except Exception:  # noqa: BLE001
        _redis_failed()
