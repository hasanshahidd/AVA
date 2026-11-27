# Ported from Avacom (avacom/providers/base/base_evidence_provider.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Evidence for an incident's root cause analysis.

One question for every source: what did it record about these hosts, services
and users in this time window? One answer shape: ``EvidenceRecord``. A
provider takes part by inheriting ``EvidenceProviderMixin`` (next to
``BaseProvider``), listing ``EVIDENCE_METHOD`` in ``PROVIDER_METHODS`` (so it
can be tried from the provider's page) and implementing ``_query_evidence``.
``avacom.api.bl.evidence_bl`` asks every installed evidence provider at once.
"""

import abc
import datetime
import json
import logging
import re
from typing import Any, Callable, Iterable, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from grc.modules.helpdesk_native.rca.compat.providers import ProviderMethod

MAX_WINDOW = datetime.timedelta(days=7)
MAX_RECORDS = 1000
DEFAULT_RECORDS = 200
MAX_NAMES = 100                 # hosts, services or users per query
MAX_ATTRIBUTES_BYTES = 16 * 1024
MAX_MODULE_CHARS = 100
MAX_QUERY_CHARS = 8000          # of one query noted for evidence links
# a name, not a pattern: no wildcards (Splunk treats * in a value as one), quotes or control characters
_NAME = re.compile(r'[^*?"\x00-\x1f\x7f]{1,255}')
logger = logging.getLogger(__name__)

EVIDENCE_METHOD = ProviderMethod(
    name="Query evidence",
    func_name="query_evidence",
    description="What this source recorded about hosts, services or users in a time window",
    type="view",
)


def _utc(value: datetime.datetime) -> datetime.datetime:
    return value.replace(tzinfo=datetime.timezone.utc) if value.tzinfo is None else value.astimezone(
        datetime.timezone.utc)


def valid_name(name: str) -> bool:
    """Whether a query can name this host, service or user."""
    return bool(_NAME.fullmatch(name))


def _names(value) -> tuple[str, ...]:
    """A list, or comma-separated text (as the provider method form sends it)."""
    if value is None:
        return ()
    items = value.split(",") if isinstance(value, str) else value
    names = tuple(dict.fromkeys(str(item).strip() for item in items if str(item).strip()))
    if len(names) > MAX_NAMES:
        raise ValueError(f"at most {MAX_NAMES} names of each kind")
    for name in names:
        if not valid_name(name):
            raise ValueError(f"not a name: {name[:40]!r} (no *, ?, quotes or line breaks; at most 255 characters)")
    return names


def build_records(items: Iterable, build: Callable[[Any], "EvidenceRecord"], source: str = "") -> list:
    """``build`` each item; one that cannot be read is skipped (and counted in the log), not fatal."""
    records, skipped = [], 0
    for item in items:
        try:
            records.append(build(item))
        except Exception:
            skipped += 1
    if skipped:
        logger.warning("skipped evidence records that could not be read", extra={"source": source, "skipped": skipped})
    return records


TEXT_ALONE_GAP = "it cannot search by text alone"


class EvidenceQuery(BaseModel):
    """Records about any of these entities (host OR service OR user) in [start, end]."""

    model_config = ConfigDict(frozen=True)

    start: datetime.datetime
    end: datetime.datetime
    hosts: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    users: tuple[str, ...] = ()
    text: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=DEFAULT_RECORDS, ge=1, le=MAX_RECORDS)

    @field_validator("start", "end")
    @classmethod
    def _in_utc(cls, value: datetime.datetime) -> datetime.datetime:
        return _utc(value)

    @field_validator("hosts", "services", "users", mode="before")
    @classmethod
    def _entity_names(cls, value):
        return _names(value)

    @field_validator("text", mode="before")
    @classmethod
    def _blank_is_none(cls, value):
        return value.strip() or None if isinstance(value, str) else value

    @model_validator(mode="after")
    def _bounded(self) -> "EvidenceQuery":
        if self.start > self.end:
            raise ValueError("start is after end")
        if self.end - self.start > MAX_WINDOW:
            raise ValueError(f"the window can be at most {MAX_WINDOW.days} days")
        if not self._names_something():
            raise ValueError("name at least one host, service or user")
        return self

    def _names_something(self) -> bool:
        return bool(self.hosts or self.services or self.users)


class TextQuestion(EvidenceQuery):
    """Records anywhere whose text names this: for an alert that names only what its tool tests. The collector asks
    it (``grc.modules.helpdesk_native.rca.rca.evidence``); the evidence API and the drill-down stay on named entities."""

    def _names_something(self) -> bool:
        return bool(self.text)


class EvidenceRecord(BaseModel):
    """One log record from one source, in the same shape whatever the source."""

    timestamp: datetime.datetime
    source: str                                   # provider type, e.g. "msn", "splunk"
    provider_id: str | None = None
    message: str = ""
    host: str | None = None
    service: str | None = None
    user: str | None = None
    severity: str | None = None
    category: str | None = None
    action: str | None = None
    outcome: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    reference: dict[str, Any] = Field(default_factory=dict)   # how to find it again in its source
    tamper_evident: bool = False                  # kept in an append-only, hash-chained store (MSN)
    verified: bool | None = None                  # checked as untouched; None: not (yet) checkable
    verified_at: datetime.datetime | None = None  # when that check ran

    @field_validator("timestamp")
    @classmethod
    def _in_utc(cls, value: datetime.datetime) -> datetime.datetime:
        return _utc(value)

    @field_validator("attributes")
    @classmethod
    def _bounded(cls, value: dict) -> dict:
        size = len(json.dumps(value, default=str))
        return value if size <= MAX_ATTRIBUTES_BYTES else {"truncated": True, "original_bytes": size}

    @computed_field  # in every answer, not only in code
    @property
    def module(self) -> str:
        """The tool that recorded it: for MSN, the stream it came in on (solarwinds, dynatrace, ...);
        for any other source, the source itself."""
        stream = self.reference.get("stream")
        return stream.strip()[:MAX_MODULE_CHARS] if isinstance(stream, str) and stream.strip() else self.source

    def as_row(self) -> dict:
        row = self.model_dump(mode="json")
        row["timestamp"] = self.timestamp.strftime("%Y-%m-%dT%H:%M:%S") + (
            f".{self.timestamp.microsecond // 1000:03d}Z" if self.timestamp.microsecond else "Z")
        return row


class EvidenceGap(NamedTuple):
    """What an answer cannot show: a cap the source reached (truncated) or a part that did not answer (partial)."""

    kind: Literal["truncated", "partial"]
    text: str  # plain words, without hosts or error details: the RCA repeats them


class EvidenceProviderMixin(abc.ABC):
    """Mixed into a provider that can answer evidence queries."""

    EVIDENCE_TEXT_ALONE = False   # it can answer a TextQuestion: most sources need a host or service to narrow by

    def query_evidence(
        self,
        start: datetime.datetime,
        end: datetime.datetime,
        hosts: str = "",
        services: str = "",
        users: str = "",
        text: str = "",
        limit: int = DEFAULT_RECORDS,
    ) -> list[dict]:
        """Hosts, services and users: comma-separated. Newest first."""
        query = EvidenceQuery(start=start, end=end, hosts=hosts, services=services, users=users,
                              text=text, limit=limit)
        return [record.as_row() for record in self.evidence(query)]

    def evidence(self, query: EvidenceQuery) -> list[EvidenceRecord]:
        self.evidence_gaps: list[EvidenceGap] = []
        self.evidence_queries: list[dict] = []
        if isinstance(query, TextQuestion) and not self.EVIDENCE_TEXT_ALONE:
            self.add_evidence_gap("partial", TEXT_ALONE_GAP)
            return []
        records = [r for r in self._query_evidence(query) if query.start <= r.timestamp <= query.end]
        records.sort(key=lambda record: record.timestamp, reverse=True)
        provider_id = getattr(self, "provider_id", None)
        return [r if r.provider_id else r.model_copy(update={"provider_id": provider_id})
                for r in records[: query.limit]]

    def add_evidence_gap(self, kind: Literal["truncated", "partial"], text: str) -> None:
        """Note what this answer cannot show (see EvidenceGap)."""
        self.__dict__.setdefault("evidence_gaps", []).append(EvidenceGap(kind, text))

    def add_evidence_query(self, language: str, text: str, **params) -> None:
        """Note a query exactly as this source was sent it, so a reader can run it again in the tool
        (``grc.modules.helpdesk_native.rca.rca.evidence_links``): ``language`` names its syntax (promql, logql, spl, ...); ``params``
        hold what else it needs (a datasource, an index, bound values)."""
        text = str(text)
        entry = {"language": language, "text": text[:MAX_QUERY_CHARS],
                 **{name: value for name, value in params.items() if value not in (None, "", [], {})},
                 # cut short, it is no longer the query that was sent: nothing offers it
                 **({"truncated": True} if len(text) > MAX_QUERY_CHARS else {})}
        self.__dict__.setdefault("evidence_queries", []).append(entry)

    @abc.abstractmethod
    def _query_evidence(self, query: EvidenceQuery) -> list[EvidenceRecord]:
        """The source's records about any of the query's entities in its window."""
        raise NotImplementedError
