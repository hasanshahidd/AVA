"""Budget (80 % / 100 % of a key's monthly budget) and error-spike alerts: bell + e-mail through the Help Desk
``notify_users`` to the tenant's Administrators (and the key's owner when it is an e-mail address), plus the
workflow event ``ai.gateway_budget`` for budget alerts. Each budget threshold alerts once per key per month (the
key's row is locked while checking, so two workers cannot both send it); an error spike, measured on the failing
call's route, at most once per key per hour. A call that failed over to a backup counts toward the spike (the
route's own model failed), and the alert says how many calls a backup answered. Never raises: an alert must not fail a call."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy import case, func
from sqlalchemy.orm import Session

from . import keys as K
from .limits import budget_state, month_tag, month_usage
from .models import AiGatewayKey, AiGatewayRequest

logger = logging.getLogger(__name__)
LINK = "/ai/gateway"


def _recipients(db: Session, k: AiGatewayKey):
    from grc.models import GRCUser, Role, Tenant, UserRole
    ids = sorted(u for (u,) in db.query(UserRole.user_id).join(Role, Role.id == UserRole.role_id)
                 .join(GRCUser, GRCUser.id == UserRole.user_id)
                 .filter(UserRole.tenant_id == k.tenant_id, Role.name == "Administrator", GRCUser.is_active.isnot(False))
                 .distinct().all())
    t = db.query(Tenant).first()
    emails: List[str] = list(dict.fromkeys(e for e in ((t.primary_contact_email if t else None), k.owner, k.owner_email)
                                         if e and "@" in e))
    return ids, emails


def _notify(db: Session, k: AiGatewayKey, subject: str, message: str) -> None:
    from grc.modules.helpdesk_native.notify import notify_users
    ids, emails = _recipients(db, k)
    if ids or emails:
        notify_users(db, k.tenant_id, user_ids=ids, emails=emails, kind="warning", link_path=LINK,
                     subject=subject[:200], message=message)


def after_call(db: Session, key_id: int, *, failed: bool, failed_over: bool = False, route: Optional[str] = None,
               now: Optional[datetime] = None) -> None:
    """Run the budget and error-spike checks for a key after its call was logged. Commits (releasing the lock)."""
    try:
        k = db.query(AiGatewayKey).filter(AiGatewayKey.id == key_id).with_for_update().first()
        if k is None:
            return
        now = now or datetime.utcnow()
        _budget(db, k, now)
        if failed or failed_over:
            _spike(db, k, now, route)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("AI gateway: alert check failed for key %s", key_id, exc_info=True)


def _budget(db: Session, k: AiGatewayKey, now: datetime) -> bool:
    if not (k.budget_tokens or k.budget_usd):
        return False
    used = month_usage(db, k.tenant_id, [k.id], now).get(k.id, {"tokens": 0, "cost_usd": 0.0, "requests": 0})
    st = budget_state(k, used)
    tag, sent = month_tag(now), set(k.budget_alerts_sent or [])
    due = [t for t in K.alerts_of(K.tenant_row(db))["budget_pcts"] if (st["pct"] or 0) >= t and f"{tag}:{t}" not in sent]
    if not due:
        return False
    top = max(due)
    parts = []
    if k.budget_tokens:
        parts.append(f"{int(used['tokens']):,} of {k.budget_tokens:,} tokens")
    if k.budget_usd:
        parts.append(f"${used['cost_usd']:,.2f} of ${k.budget_usd:,.2f}")
    what = "is blocked until next month" if top >= 100 and k.budget_mode == "block" else (
        "is over budget (alert only, calls continue)" if top >= 100 else "is close to its budget")
    _notify(db, k, f"AI gateway key '{k.name}' has used {top}% of its monthly budget",
            f"Key '{k.name}'{f' ({k.app_tag})' if k.app_tag else ''} {what}: {', '.join(parts)} used this month (UTC).")
    from grc.modules.ai_inventory.service import _emit
    _emit(db, k.tenant_id, [("ai.gateway_budget", {
        "key_id": k.id, "key_name": k.name, "app_tag": k.app_tag, "owner": k.owner, "threshold": top,
        "percent_used": round(st["pct"], 1), "tokens_used": int(used["tokens"]), "cost_used_usd": round(used["cost_usd"], 4),
        "budget_tokens": k.budget_tokens, "budget_usd": k.budget_usd, "budget_mode": k.budget_mode, "month": tag},
        f"ai.gateway_budget:{k.id}:{tag}:{top}")])
    k.budget_alerts_sent = sorted(sent | {f"{tag}:{t}" for t in due})
    return True


def _spike(db: Session, k: AiGatewayKey, now: datetime, route: Optional[str] = None) -> bool:
    """The failing call's route (key + route): a key spread over routes alerts on the one that fails."""
    if k.last_spike_alert_at and k.last_spike_alert_at > now - timedelta(minutes=K.SPIKE_COOLDOWN_MIN):
        return False
    R = AiGatewayRequest
    a = K.alerts_of(K.tenant_row(db))
    since = now - timedelta(minutes=a["spike_window_min"])
    scope = R.route_name == route if route is not None else R.route_name.is_(None)
    total, errors, saved = db.query(
        func.count(R.id), func.coalesce(func.sum(case((R.outcome == "error", 1), else_=0)), 0),
        func.coalesce(func.sum(case(((R.outcome != "error") & (R.failovers > 0), 1), else_=0)), 0)).filter(
        R.tenant_id == k.tenant_id, R.key_id == k.id, scope, R.created_at >= since).one()
    failing = errors + saved          # a call a backup answered still means the route's own model failed
    if total < a["spike_min_calls"] or failing / total < a["spike_error_pct"] / 100:
        return False
    on = f" on route '{route}'" if route else ""
    backup = f" ({saved} of them answered by a backup model)" if saved else ""
    _notify(db, k, f"AI gateway errors: key '{k.name}' failed {round(100 * failing / total)}% of calls{on}",
            f"{failing} of {total} calls with key '{k.name}'{on} failed in the last {a['spike_window_min']} minutes"
            f"{backup}. Open the request log to see the error classes.")
    k.last_spike_alert_at = now
    return True

