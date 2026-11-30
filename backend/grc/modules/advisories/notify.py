"""Tell people when an advisory starts affecting their assets.

Called after a re-check with the ids whose affected count went from 0 to >0. Each advisory
is announced once (an AdvisoryEvent ``notified`` marks it): a bell to every Administrator and
every holder of a vulnerability-management role, plus an email when it is critical or high.
Never raises and never commits; the rows ride the caller's transaction.
"""
from __future__ import annotations

import logging
from typing import Iterable, List

from sqlalchemy.orm import Session

from ...models import GRCUser, Permission, Role, RolePermission, UserRole
from .events import record_event
from .models import Advisory, AdvisoryEvent

logger = logging.getLogger(__name__)

_MAX_CVES_SHOWN = 5


def _recipient_ids(db: Session, tenant_id: int) -> List[int]:
    """Active users holding Administrator or any role with a vulnerabilities:* permission
    (advisories have no permission of their own; the vuln register is their home)."""
    vuln_roles = (db.query(RolePermission.role_id)
                  .join(Permission, Permission.id == RolePermission.permission_id)
                  .filter(Permission.name.like("vulnerabilities:%")))
    rows = (db.query(UserRole.user_id)
            .join(Role, Role.id == UserRole.role_id)
            .join(GRCUser, GRCUser.id == UserRole.user_id)
            .filter(UserRole.tenant_id == tenant_id, GRCUser.is_active.isnot(False),
                    (Role.name == "Administrator") | Role.id.in_(vuln_roles))
            .distinct().all())
    return sorted(u for (u,) in rows)


def notify_newly_affected(db: Session, tenant_id: int, advisory_ids: Iterable[int]) -> int:
    """Bell (+ email when critical/high) for each newly affected advisory not yet announced.
    Returns how many advisories were announced."""
    ids = sorted({int(i) for i in advisory_ids or [] if i})
    if not ids:
        return 0
    from ..helpdesk_native.notify import notify_users  # lazy: Help Desk pulls in a lot

    sent = 0
    try:
        done = {a for (a,) in db.query(AdvisoryEvent.advisory_id)
                .filter(AdvisoryEvent.tenant_id == tenant_id, AdvisoryEvent.event == "notified",
                        AdvisoryEvent.advisory_id.in_(ids)).all()}
        todo = [i for i in ids if i not in done]
        if not todo:
            return 0
        users = _recipient_ids(db, tenant_id)
        advisories = db.query(Advisory).filter(Advisory.tenant_id == tenant_id, Advisory.id.in_(todo)).all()
    except Exception:  # noqa: BLE001 - a notification problem must never break the re-check
        logger.warning("advisory notify: lookup failed tenant=%s", tenant_id, exc_info=True)
        return 0

    for adv in advisories:
        try:
            cves = sorted(c.cve_id for c in adv.cves)
            shown = ", ".join(cves[:_MAX_CVES_SHOWN]) or "No CVE listed"
            if len(cves) > _MAX_CVES_SHOWN:
                shown += f" and {len(cves) - _MAX_CVES_SHOWN} more"
            n = adv.asset_affected_count or 0
            link = f"/advisories/{adv.id}"
            urgent = (adv.severity or "").lower() in ("critical", "high")
            res = notify_users(
                db, tenant_id, user_ids=users, kind="warning" if urgent else "info", link_path=link,
                send_email=urgent, subject=f"Advisory affects your assets: {adv.title}",
                message=f"{shown}. {n} asset{'' if n == 1 else 's'} affected. Open {link}")
            if res.get("error"):
                continue  # not marked, so a later call for this advisory retries
            record_event(db, tenant_id=tenant_id, advisory_id=adv.id, event="notified",
                         detail={"in_app": res.get("in_app", 0), "emailed": bool((res.get("email") or {}).get("sent")),
                                 "assets": n})
            db.flush()  # the "notified" mark must be visible to the next dedupe query
            sent += 1
        except Exception:  # noqa: BLE001
            logger.warning("advisory notify: failed advisory=%s", adv.id, exc_info=True)
    return sent
