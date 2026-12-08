"""One OTLP export batch, end to end: normalise and store, link sources to their host and the AI inventory, run
the governance rules (with the links just made), aggregate, check budgets, commit; then (after the commit) write
findings and sync the AI items' own findings."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from . import ingest, link, rules
from .models import AiObsKey

logger = logging.getLogger(__name__)


def store_batch(db: Session, tenant_id: int, key_id: Optional[int], stream: Optional[str], kind: str,
                data: Dict[str, Any]) -> Dict[str, int]:
    b = ingest.Batch(db, tenant_id, key_id, stream)
    ingest.INGESTERS[kind](b, data)
    db.flush()
    hosts = link.link_batch(db, list(b.sources.values()), b.new_sources)
    hits = rules.evaluate(db, b)
    ingest.finish(b)
    rules.budgets(db, b, hits)
    if key_id:
        db.query(AiObsKey).filter(AiObsKey.id == key_id).update({"last_used_at": datetime.utcnow()},
                                                                synchronize_session=False)
    db.commit()
    findings = 0
    if hits.rows:
        try:
            findings = rules.write_findings(db, tenant_id, hits)
        except Exception:  # noqa: BLE001 - the hits are stored; a finding write failure must not lose the batch
            db.rollback()
            logger.warning("AI observability: findings not written", exc_info=True)
    if hosts:
        from grc.modules.ai_inventory.service import sync_after_commit
        sync_after_commit(db, hosts)
    return {**b.counts, "rule_hits": len(hits.rows), "hits_dropped": hits.dropped, "findings": findings}
