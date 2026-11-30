"""Ask every CAIVA evidence source at once (Avacom's EvidenceBl, over ``rca.sources``).

Each source runs in its own thread with a time limit; the report says, per source, whether it answered and
whether it hit its limit, so the RCA can say what it could not see. Error details stay in the server log.
"""
import datetime
import logging
from concurrent.futures import wait
from typing import Literal

from pydantic import BaseModel

from grc.modules.helpdesk_native.rca.compat.evidence import EvidenceQuery, EvidenceRecord
from grc.modules.helpdesk_native.rca.compat.threads import ThreadPoolExecutor

DEFAULT_TIMEOUT_S = 30
logger = logging.getLogger(__name__)


class SourceReport(BaseModel):
    provider_id: str
    provider_type: str
    name: str | None = None
    status: Literal["ok", "error", "timeout"]
    records: int = 0
    truncated: bool = False
    error: str | None = None
    gaps: list[str] = []
    queries: list[dict] = []
    start: datetime.datetime | None = None
    end: datetime.datetime | None = None


class EvidenceReport(BaseModel):
    records: list[EvidenceRecord]
    sources: list[SourceReport]


def failure_category(exc: Exception) -> str:
    """What went wrong, without the detail."""
    kind = "unreachable" if isinstance(exc, (ConnectionError, TimeoutError)) else "failed"
    return f"{kind} ({type(exc).__name__})"


class EvidenceBl:
    def __init__(self, tenant_id, timeout_s: float = DEFAULT_TIMEOUT_S):
        self.tenant_id, self.timeout_s = tenant_id, timeout_s

    def collect(self, query: EvidenceQuery, provider_ids: list[str] | None = None) -> EvidenceReport:
        from grc.modules.helpdesk_native.rca.sources import SOURCES
        chosen = [cls(self.tenant_id, kind) for kind, cls in SOURCES.items()
                  if not provider_ids or kind in provider_ids]
        pool = ThreadPoolExecutor(max_workers=max(1, len(chosen)), thread_name_prefix="evidence")
        try:
            futures = {pool.submit(source.evidence, query): source for source in chosen}
            wait(futures, timeout=self.timeout_s)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)  # do not wait for a source past its time
        records, sources = [], []
        for future, source in futures.items():
            base = dict(provider_id=source.provider_id, provider_type=source.provider_id, name=source.LABEL,
                        start=query.start, end=query.end)
            if future.cancelled() or not future.done():
                sources.append(SourceReport(**base, status="timeout",
                                            error=f"no answer within {self.timeout_s:g} s"))
            elif future.exception() is not None:
                logger.warning("evidence source failed", extra={"source": source.provider_id,
                                                                "error": str(future.exception())})
                sources.append(SourceReport(**base, status="error", error=failure_category(future.exception())))
            else:
                found = future.result()
                records += found
                gaps = source.evidence_gaps
                sources.append(SourceReport(**base, status="ok", records=len(found), gaps=[g.text for g in gaps],
                                            truncated=any(g.kind == "truncated" for g in gaps)))
        records.sort(key=lambda record: record.timestamp, reverse=True)
        return EvidenceReport(records=records, sources=sources)
