"""The evidence shapes the RCA reads (Avacom's EvidenceQuery / EvidenceRecord), for CAIVA's own sources.

A question to every source: what did it record about these hosts, services and users in this window?
One answer shape: ``EvidenceRecord``. CAIVA's sources (``rca.sources``) inherit ``EvidenceSource``.
"""
import datetime
import json
import re
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

MAX_WINDOW = datetime.timedelta(days=7)
MAX_RECORDS = 1000
DEFAULT_RECORDS = 200
MAX_NAMES = 100
MAX_ATTRIBUTES_BYTES = 16 * 1024
TEXT_ALONE_GAP = "it cannot search by text alone"
_NAME = re.compile(r'[^*?"\x00-\x1f\x7f]{1,255}')  # a name, not a pattern


def _utc(value: datetime.datetime) -> datetime.datetime:
    return value.replace(tzinfo=datetime.timezone.utc) if value.tzinfo is None else value.astimezone(
        datetime.timezone.utc)


def valid_name(name: str) -> bool:
    return bool(_NAME.fullmatch(name))


def _names(value) -> tuple[str, ...]:
    if value is None:
        return ()
    items = value.split(",") if isinstance(value, str) else value
    names = tuple(dict.fromkeys(str(item).strip() for item in items if str(item).strip()))
    if len(names) > MAX_NAMES:
        raise ValueError(f"at most {MAX_NAMES} names of each kind")
    for name in names:
        if not valid_name(name):
            raise ValueError(f"not a name: {name[:40]!r}")
    return names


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
    def _in_utc(cls, value):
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
    def _bounded(self):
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
    """Records anywhere whose text names this (for an alert that names only what its tool tests)."""

    def _names_something(self) -> bool:
        return bool(self.text)


class EvidenceRecord(BaseModel):
    timestamp: datetime.datetime
    source: str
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
    reference: dict[str, Any] = Field(default_factory=dict)  # how to find it again in CAIVA
    tamper_evident: bool = False
    verified: bool | None = None
    verified_at: datetime.datetime | None = None

    @field_validator("timestamp")
    @classmethod
    def _in_utc(cls, value):
        return _utc(value)

    @field_validator("attributes")
    @classmethod
    def _bounded(cls, value):
        size = len(json.dumps(value, default=str))
        return value if size <= MAX_ATTRIBUTES_BYTES else {"truncated": True, "original_bytes": size}

    @computed_field
    @property
    def module(self) -> str:
        """The part of CAIVA that recorded it (Avacom: the MSN stream)."""
        stream = self.reference.get("stream")
        return stream.strip()[:100] if isinstance(stream, str) and stream.strip() else self.source


class EvidenceGap(NamedTuple):
    kind: Literal["truncated", "partial"]
    text: str


class EvidenceSource:
    """A CAIVA source: ``_query_evidence`` answers for the query's entities; newest first, at most its limit."""
    EVIDENCE_TEXT_ALONE = False
    LABEL = ""

    def __init__(self, tenant_id, provider_id: str):
        self.tenant_id, self.provider_id = tenant_id, provider_id
        self.evidence_gaps: list[EvidenceGap] = []
        self.evidence_queries: list[dict] = []

    def evidence(self, query: EvidenceQuery) -> list[EvidenceRecord]:
        if isinstance(query, TextQuestion) and not self.EVIDENCE_TEXT_ALONE:
            self.evidence_gaps.append(EvidenceGap("partial", TEXT_ALONE_GAP))
            return []
        records = [r for r in self._query_evidence(query) if query.start <= r.timestamp <= query.end]
        records.sort(key=lambda record: record.timestamp, reverse=True)
        if len(records) > query.limit:
            self.evidence_gaps.append(EvidenceGap("truncated", f"held more than {query.limit} records"))
        return records[: query.limit]

    def _query_evidence(self, query: EvidenceQuery) -> list[EvidenceRecord]:
        raise NotImplementedError
