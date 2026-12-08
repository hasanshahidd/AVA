"""grc_ai_guardrail_events - one row per AI call that passed through the gateway (and per Test-a-prompt run).

Tenant-local like ai_usage_events. Holds no prompt or answer text: only which guardrails acted, how many
items were hidden, tokens, cost, time and the decision. Brand-new table: Base.metadata.create_all builds it
on every tenant DB at engine init (registered in grc/models/__init__.py), and the gateway also creates it on
first write (checkfirst) so a running prod box needs no manual DDL. Columns added later (module_key, trace,
content_deleted_*) are added to existing tables by capture.ensure_columns at engine init.

grc_ai_call_payloads - the captured prompt and reply of one of CAIVA's own AI calls (plan §8.25), 1:1 with an
event row; secrets always masked, personal data per tenant setting, 64 KB per side, own retention.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Index, Integer, Numeric, String, Text

from grc.models._00_base import Base


class AIGuardrailEvent(Base):
    __tablename__ = "grc_ai_guardrail_events"

    id = Column(Integer, primary_key=True)
    occurred_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    request_id = Column(String(64), nullable=True)
    actor_user_id = Column(Integer, nullable=True, index=True)
    actor_username = Column(String(150), nullable=True)
    feature_key = Column(String(80), nullable=False, index=True)
    callsite = Column(String(300), nullable=True)
    endpoint = Column(String(500), nullable=True)
    model = Column(String(150), nullable=True)
    decision = Column(String(20), nullable=False, index=True)      # allowed | warned | redacted | blocked
    stage = Column(String(20), nullable=False, default="call")      # call | test | policy
    status = Column(String(20), nullable=False, default="success")  # success | failed | blocked
    error_type = Column(String(150), nullable=True)
    guardrails = Column(JSON, nullable=False, default=list)         # keys that acted (any mode)
    hits = Column(JSON, nullable=False, default=list)               # [{guardrail, mode, action, detail, count}]
    redactions = Column(Integer, nullable=False, default=0)
    confidence = Column(String(10), nullable=True)                  # high | medium | low
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    estimated_cost = Column(Numeric(18, 8), nullable=True)
    latency_ms = Column(Integer, nullable=False, default=0)
    module_key = Column(String(100), nullable=True)                 # usage module (as on /admin/ai-usage)
    trace = Column(JSON, nullable=True)                             # {timings: {step: ms}, finish_reason, requested_model, stream}
    content_deleted_by = Column(String(200), nullable=True)         # who deleted the captured prompt and reply
    content_deleted_at = Column(DateTime, nullable=True)

    __table_args__ = (Index("ix_ai_guard_feature_time", "feature_key", "occurred_at"),)


class AICallPayload(Base):
    __tablename__ = "grc_ai_call_payloads"

    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, ForeignKey("grc_ai_guardrail_events.id", ondelete="CASCADE"), nullable=False, unique=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    request_json = Column(Text, nullable=True)                      # {"messages": [...], "tools": [...]}
    reply_json = Column(Text, nullable=True)                        # {"content": ..., "tool_calls": [...]} | {"blocked": true}
    request_truncated = Column(Boolean, nullable=False, default=False)
    reply_truncated = Column(Boolean, nullable=False, default=False)
    pii_masked = Column(Boolean, nullable=False, default=False)
    secrets_masked = Column(Integer, nullable=False, default=0)
