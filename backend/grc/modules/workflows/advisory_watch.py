"""Automatic advisory re-match, so the advisory triggers work without anyone pressing "Recheck".

CAIVA matches an advisory's CVEs to endpoints only when someone rechecks it. A scan that later finds
the CVE on another endpoint, or a new advisory for a CVE you already have, changed nothing until then.
Every few minutes (only while an enabled workflow listens for advisory events) this compares, per
advisory, the endpoints the register says are affected now with the endpoints last recorded, and
re-runs CAIVA's own matcher (recheck_advisory) for the advisories that differ. That updates the
advisory's counts and fires the usual triggers. Advisories last rechecked by hand with a narrowed
scope (a CTEM scope or picked assets) are left alone, so a person's choice is never overridden.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from typing import Dict, Set

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import WfWorkflow

logger = logging.getLogger(__name__)

EVENTS = ("advisory.assets_affected", "advisory.assets_cleared")
MAX_PER_PASS = 200  # ponytail: bounded per pass; the rest is picked up on the next pass


def _manual_scope(db: Session, tenant_id: int, advisory_ids) -> Set[int]:
    """Advisories whose latest recheck was done by hand with a narrowed scope."""
    from grc.modules.advisories.models import AdvisoryEvent
    latest: Dict[int, dict] = {}
    for ev in (db.query(AdvisoryEvent).filter(AdvisoryEvent.tenant_id == tenant_id, AdvisoryEvent.event == "rechecked",
                                              AdvisoryEvent.advisory_id.in_(list(advisory_ids)))
               .order_by(AdvisoryEvent.id)):
        latest[ev.advisory_id] = ev.detail or {}
    return {aid for aid, d in latest.items() if (d.get("scope") or "all") != "all"}


def changed_advisories(db: Session, tenant_id: int) -> Set[int]:
    """Advisories whose affected endpoints in the register differ from what was last recorded."""
    from grc.models import Vulnerability, VulnerabilityAssetLink
    from grc.modules.advisories.applicability import _still_open
    from grc.modules.advisories.models import AdvisoryAssetApplicability, AdvisoryCve

    now: Dict[int, Set[int]] = defaultdict(set)
    for adv_id, asset_id in (
            db.query(AdvisoryCve.advisory_id, VulnerabilityAssetLink.asset_id)
            .join(Vulnerability, func.upper(Vulnerability.cve_id) == func.upper(AdvisoryCve.cve_id))
            .join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
            .filter(AdvisoryCve.tenant_id == tenant_id, Vulnerability.tenant_id == tenant_id,
                    VulnerabilityAssetLink.link_source != "advisory", _still_open())
            .distinct()):
        now[adv_id].add(asset_id)
    recorded: Dict[int, Set[int]] = defaultdict(set)
    for adv_id, asset_id in (
            db.query(AdvisoryCve.advisory_id, AdvisoryAssetApplicability.asset_id)
            .join(AdvisoryAssetApplicability, AdvisoryAssetApplicability.advisory_cve_id == AdvisoryCve.id)
            .filter(AdvisoryCve.tenant_id == tenant_id, AdvisoryAssetApplicability.verdict == "affected")
            .distinct()):
        recorded[adv_id].add(asset_id)
    return {a for a in set(now) | set(recorded) if now[a] != recorded[a]}


def rematch(db: Session, tenant_id: int) -> int:
    """Re-match the advisories that changed. Returns how many were re-matched."""
    if not db.query(WfWorkflow.id).filter(WfWorkflow.tenant_id == tenant_id, WfWorkflow.enabled.is_(True),
                                          WfWorkflow.trigger_type == "event",
                                          WfWorkflow.trigger_event.in_(EVENTS)).first():
        return 0
    from grc.modules.advisories.applicability import recheck_advisory
    from grc.modules.advisories.events import record_event
    from grc.modules.advisories.models import Advisory

    ids = changed_advisories(db, tenant_id)
    ids -= _manual_scope(db, tenant_id, ids) if ids else set()
    n = 0
    for a in (db.query(Advisory).filter(Advisory.tenant_id == tenant_id, Advisory.id.in_(sorted(ids)[:MAX_PER_PASS]))):
        before = a.asset_affected_count or 0
        recheck_advisory(a, db)
        record_event(db, tenant_id=tenant_id, advisory_id=a.id, event="rechecked", actor=None,
                     detail={"affected": a.asset_affected_count, "total": a.asset_total_count, "scope": "all",
                             "automatic": True, "before": before})
        n += 1
    if n:
        db.commit()
        logger.info("workflows: re-matched %s advisories for tenant %s", n, tenant_id)
    return n
