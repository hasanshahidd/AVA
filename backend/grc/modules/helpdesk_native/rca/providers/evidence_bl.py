# Ported from Avacom (avacom/api/bl/evidence_bl.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Collect evidence from every installed evidence provider at once.

Each source is asked in its own thread with a time limit: a slow or broken
SIEM must not hold up the others. The report says, per source, whether it
answered and whether it hit the record limit, so an RCA can say what it could
not see. Error details stay in the server log: they can name internal hosts.
"""

import datetime
import logging
from concurrent.futures import wait

from grc.modules.helpdesk_native.rca.compat.threads import ThreadPoolExecutor  # copies the tenant context into its threads
from typing import Literal

from pydantic import BaseModel

from grc.modules.helpdesk_native.rca.compat.providers import ProviderException
from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import (
    EvidenceGap,
    EvidenceProviderMixin,
    EvidenceQuery,
    EvidenceRecord,
)
from grc.modules.helpdesk_native.rca.compat.providers import ProvidersFactory

DEFAULT_TIMEOUT_S = 30
MAX_WORKERS = 16
logger = logging.getLogger(__name__)


class SourceReport(BaseModel):
    provider_id: str
    provider_type: str
    name: str | None = None
    status: Literal["ok", "error", "timeout"]
    records: int = 0
    truncated: bool = False  # it returned as many records as the query's limit, or reached a cap of its own
    error: str | None = None
    gaps: list[str] = []     # what an answer that came cannot show: a cap reached, a part that did not answer
    # how the answer was obtained: the queries exactly as the source was sent them, and the window asked about
    # (``EvidenceProviderMixin.add_evidence_query``); evidence links are built from them
    queries: list[dict] = []
    start: datetime.datetime | None = None
    end: datetime.datetime | None = None


class EvidenceReport(BaseModel):
    records: list[EvidenceRecord]
    sources: list[SourceReport]


class EvidenceBl:
    def __init__(self, tenant_id: str, timeout_s: float = DEFAULT_TIMEOUT_S):
        self.tenant_id = tenant_id
        self.timeout_s = timeout_s

    def evidence_providers(self, provider_ids: list[str] | None = None) -> list:
        installed = ProvidersFactory.get_installed_providers(tenant_id=self.tenant_id, include_details=False)
        chosen = [p for p in installed if not provider_ids or p.id in provider_ids]
        return [p for p in chosen if _is_evidence_provider(p.type)]

    def collect(self, query: EvidenceQuery, provider_ids: list[str] | None = None) -> EvidenceReport:
        providers = self.evidence_providers(provider_ids)
        pool = ThreadPoolExecutor(max_workers=max(1, min(MAX_WORKERS, len(providers))),
                                  thread_name_prefix="evidence")
        try:
            futures = {pool.submit(self._ask, provider, query): provider for provider in providers}
            wait(futures, timeout=self.timeout_s)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)  # do not wait for a source past its time
        records, sources = [], []
        for future, provider in futures.items():
            source = _source(provider, query)
            if future.cancelled() or not future.done():
                sources.append(source(status="timeout", error=f"no answer within {self.timeout_s:g} s"))
            elif future.exception() is not None:
                exc = future.exception()
                logger.warning("evidence query failed", extra={"provider_id": provider.id, "error": str(exc)})
                sources.append(source(status="error", error=failure_category(exc)))
            else:
                found, gaps, queries = future.result()
                records += found
                at_limit, capped = len(found) >= query.limit, any(gap.kind == "truncated" for gap in gaps)
                texts = [gap.text for gap in gaps]
                if at_limit and texts and not capped:  # the notes then list the gaps alone: say the limit too
                    texts.append(f"returned {len(found)} records, the limit: it may hold more")
                sources.append(source(status="ok", records=len(found), gaps=texts, truncated=at_limit or capped,
                                      queries=queries))
        records.sort(key=lambda record: record.timestamp, reverse=True)
        return EvidenceReport(records=records, sources=sources)

    def _ask(self, provider, query: EvidenceQuery) -> tuple[list[EvidenceRecord], list[EvidenceGap], list[dict]]:
        instance = ProvidersFactory.get_installed_provider(
            tenant_id=self.tenant_id, provider_id=provider.id, provider_type=provider.type)
        try:
            found = instance.evidence(query)
            return found, list(getattr(instance, "evidence_gaps", [])), list(getattr(instance, "evidence_queries", []))
        finally:
            try:
                instance.dispose()
            except Exception:
                logger.exception("could not dispose of provider", extra={"provider_id": provider.id})


def _is_evidence_provider(provider_type: str) -> bool:
    try:
        provider_class = ProvidersFactory.get_provider_class(provider_type)
    except Exception:  # a provider that no longer exists in this version
        return False
    return isinstance(provider_class, type) and issubclass(provider_class, EvidenceProviderMixin)


def failure_category(exc: Exception) -> str:
    """What went wrong, without the detail (an exception can carry URLs, hosts or keys)."""
    if isinstance(exc, (ConnectionError, TimeoutError)) or "connect" in type(exc).__name__.lower():
        kind = "unreachable"
    elif isinstance(exc, ProviderException):
        kind = "the source refused the query"
    else:
        kind = "failed"
    return f"{kind} ({type(exc).__name__})"


def _source(provider, query: EvidenceQuery):
    details = getattr(provider, "details", None) or {}

    def report(**fields) -> SourceReport:
        return SourceReport(provider_id=provider.id, provider_type=provider.type, name=details.get("name"),
                            start=query.start, end=query.end, **fields)

    return report
