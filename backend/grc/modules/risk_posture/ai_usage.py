"""AI usage as connector data: what CAIVA's AI governance knows about each PC, read per tenant in a few grouped
queries and scored 0-1 per check (telemetry.CATALOG["ai_usage"], one built-in source "caiva_ai").

Read only, never captured text or a key. Checks 1, 5 and 6 come pre-scored on the PC itself (ai_rollup.factor_scores,
written by AI discovery); the others are read here from the AI keys, AI observability and AI gateway tables.
Spend, usage volume and failed steps are context, not risk: not scored."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import or_

logger = logging.getLogger(__name__)

SOURCE_KEY = "caiva_ai"
SOURCE_LABEL = "CAIVA AI governance"
WINDOW_DAYS = 30
ROLLUP_KEYS = ("approval", "exposure", "mcp_capability")   # pre-scored on the PC by AI discovery
LEAK_SCORE = {"secret": 1.0, "personal data": 0.7}
FLAT = {"risky_tool": 0.8, "gateway_bypass": 0.7, "unapproved_service": 0.6, "gateway_blocks": 0.5, "unscanned": 0.3}
HIT_RULE = {"risky_tool": "risky_tool", "ai_service": "unapproved_service", "unscanned": "unscanned"}

Reading = Tuple[float, str, Optional[datetime]]   # (0-1, what was found, when)


def _put(out: Dict[int, Dict[str, Reading]], host: Optional[int], key: str, score: float, value: str, at: Optional[datetime]) -> None:
    """Keep the worst reading per PC and check (the newest at a tie)."""
    if host is None:
        return
    old = out.setdefault(int(host), {}).get(key)
    if old is None or score > old[0] or (score == old[0] and at and (old[2] is None or at > old[2])):
        out[int(host)][key] = (score, value, at)


def rollup_reading(pp: Dict[str, Any], key: str) -> Optional[Reading]:
    """Check 1, 5 or 6 from the PC's ai_rollup (None = AI discovery has not scored it)."""
    blk = pp.get("ai_rollup")
    if not isinstance(blk, dict) or blk.get("status") == "removed":
        return None
    s = (blk.get("factor_scores") or {}).get(key)
    if not isinstance(s, (int, float)) or isinstance(s, bool):
        return None
    from .telemetry import _when
    who = blk.get("riskiest_key") or "AI"
    return float(s), f"{who}: {'none' if s <= 0 else 'full' if s >= 1 else f'{s:.0%}'}", _when(blk.get("scored_at"))


def _keys(db, tid: int, out) -> None:
    from grc.modules.ai_keys.models import AiKeySighting as K
    from grc.modules.ai_keys.service import bank_fps
    bank = set(bank_fps(db, tid))
    for host, fp, provider, seen in (db.query(K.host_asset_id, K.fp, K.provider, K.last_seen)
                                     .filter(K.tenant_id == tid, K.gone_at.is_(None))):
        mine = fp in bank
        _put(out, host, "keys", 1.0 if mine else 0.8,
             f"{provider} key {'the bank registered in CAIVA' if mine else 'not registered in CAIVA'}", seen)


def _hits(db, tid: int, since: datetime, out) -> None:
    from grc.modules.ai_observability.models import AiObsRuleHit as H, AiObsSource as S
    rows = (db.query(H.rule, H.subject, H.created_at, H.host_asset_id, S.host_asset_id)
            .outerjoin(S, S.id == H.source_id)
            .filter(H.tenant_id == tid, H.created_at >= since, H.superseded.is_(False), H.host_unconfirmed.is_(False),
                    H.retired.is_(False), H.rule.in_(["data_leak", *HIT_RULE])))
    for rule, subject, at, h1, h2 in rows:
        host = h1 if h1 is not None else h2
        if rule == "data_leak":
            s = LEAK_SCORE.get((subject or "").strip().lower())
            if s is not None:
                _put(out, host, "data_leak", s, f"{subject} sent to AI", at)
        else:
            key = HIT_RULE[rule]
            _put(out, host, key, FLAT[key], subject or rule.replace("_", " "), at)


def _bypass(db, tid: int, since: datetime, now: datetime, out) -> None:
    from grc.ai_gateway.customer.bypass import rows
    for r in rows(db, tid, since, now):
        _put(out, r["host_id"], "gateway_bypass", FLAT["gateway_bypass"],
             f"{r.get('process') or 'a program'} called {r.get('service_name')} directly", r.get("last_seen"))


def _gateway(db, tid: int, since: datetime, out) -> None:
    from sqlalchemy import func
    from grc.ai_gateway.customer.models import AiGatewayRefusal as F, AiGatewayRequest as R
    bad = or_(R.guardrail_decision.in_(["blocked", "redacted"]), R.outcome == "blocked")
    for host, n, at in (db.query(R.host_asset_id, func.count(R.id), func.max(R.created_at))
                        .filter(R.tenant_id == tid, R.host_asset_id.isnot(None), R.created_at >= since, bad)
                        .group_by(R.host_asset_id)):
        _put(out, host, "gateway_blocks", FLAT["gateway_blocks"], f"{n} call(s) blocked or redacted", at)
    for host, n, at in (db.query(F.host_asset_id, func.sum(F.count), func.max(F.last_at))
                        .filter(F.tenant_id == tid, F.host_asset_id.isnot(None), F.last_at >= since)
                        .group_by(F.host_asset_id)):
        _put(out, host, "gateway_blocks", FLAT["gateway_blocks"], f"{int(n or 0)} call(s) refused (bad, revoked or expired key)", at)


def read(db, tid: int, now: Optional[datetime] = None) -> Dict[int, Dict[str, Reading]]:
    """{PC asset id: {check: (0-1, value, when)}} for checks 2-4 and 7-10. A part whose tables are missing (a
    tenant DB without that module) is skipped and logged; the rest still counts."""
    now = now or datetime.utcnow()
    since = now - timedelta(days=WINDOW_DAYS)
    out: Dict[int, Dict[str, Reading]] = {}
    for name, part in (("keys", lambda: _keys(db, tid, out)), ("rule hits", lambda: _hits(db, tid, since, out)),
                       ("gateway bypass", lambda: _bypass(db, tid, since, now, out)),
                       ("gateway", lambda: _gateway(db, tid, since, out))):
        try:
            with db.begin_nested():
                part()
        except Exception:  # noqa: BLE001 - one missing AI table must not stop risk scoring
            logger.warning("AI usage: %s not read for tenant %s", name, tid, exc_info=True)
    return out


def has_data(db, tid: int, readings: Optional[Dict[int, Any]] = None) -> bool:
    """Whether any PC of the tenant has AI usage evidence (the box shows as connected)."""
    from grc.models import ITAsset
    if readings:
        return True
    try:
        return db.query(ITAsset.id).filter(ITAsset.tenant_id == tid,
                                           ITAsset.platform_properties["ai_rollup"].as_string().isnot(None)).first() is not None
    except Exception:  # noqa: BLE001
        return False
