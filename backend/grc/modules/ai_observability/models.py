"""AI Observability tables (plan §8.27), registered by one star-import in grc/models/__init__.py; create_all builds
them. Every row carries tenant_id and every query filters on it.

grc_ai_obs_keys          OTLP ingest keys: only the sha256 of the key, plus a display prefix and last four.
grc_ai_obs_sources       one AI agent / LLM app sending telemetry (service x host x agent), linked to its AI item.
grc_ai_obs_sessions      one conversation of a source (session.id, else the trace).
grc_ai_obs_turns         one prompt and its answer = one trace.
grc_ai_obs_spans         one step of a turn (invoke_agent / chat / execute_tool / other). No text here.
grc_ai_obs_payloads      prompt / reply / tool text of a turn: only when the tenant turns capture on, always masked.
grc_ai_obs_metric_points metric samples (e.g. claude_code.token.usage) as deltas, so sums are true.
grc_ai_obs_rule_hits     governance rule hits (metadata only): the evidence dataset and the findings' source.
grc_ai_obs_eval_jobs     scheduled online evaluations of new turns with F17 scorers.
grc_ai_obs_review_queues named human review queues: score configs to fill, a target dataset, an auto-feed filter.
grc_ai_obs_net_usage     AI network watch: per host, UTC day, AI service, user and program, the minutes it was seen.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (JSON, BigInteger, Boolean, Column, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)

from grc.models._00_base import Base

__all__ = ["AiObsKey", "AiObsSource", "AiObsSession", "AiObsTurn", "AiObsSpan", "AiObsPayload", "AiObsMetricPoint",
           "AiObsRuleHit", "AiObsEvalJob", "AiObsReviewQueue", "AiObsNetUsage"]


class AiObsKey(Base):
    __tablename__ = "grc_ai_obs_keys"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    key_hash = Column(String(64), nullable=False, unique=True)
    key_prefix = Column(String(80), nullable=False)
    key_last4 = Column(String(4), nullable=False)
    rpm_limit = Column(Integer, nullable=True)               # export batches per minute (None = the default)
    allowed_hosts = Column(JSON, nullable=True)              # host names / IPs whose sources link to their asset at once
    revoked_at = Column(DateTime, nullable=True)
    revoked_by = Column(Integer, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class AiObsSource(Base):
    __tablename__ = "grc_ai_obs_sources"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    fingerprint = Column(String(64), nullable=False)         # sha256(service | host | agent | key id)
    service_name = Column(String(200), nullable=False)
    service_version = Column(String(64), nullable=True)
    host_name = Column(String(255), nullable=True)
    host_ip = Column(String(64), nullable=True)
    agent_name = Column(String(200), nullable=True)          # gen_ai.agent.name, when the app sends one
    stream = Column(String(64), nullable=True)               # the stream-name header
    key_id = Column(Integer, nullable=True)                  # the key that created it; never changes
    catalogue_key = Column(String(64), nullable=True)        # AI catalogue key of the tool (claude-code, cursor, ...)
    host_asset_id = Column(Integer, nullable=True, index=True)   # set only when the link is trusted (auto or confirmed)
    host_link = Column(String(12), nullable=True)            # auto (key's allowed hosts) | confirmed (by an admin)
    suggested_host_id = Column(Integer, nullable=True)       # a name / IP match waiting for an admin to confirm it
    host_link_by = Column(String(200), nullable=True)
    host_link_at = Column(DateTime, nullable=True)
    linked_at = Column(DateTime, nullable=True)              # last link attempt (unlinked sources retry every 10 min)
    ai_item_ref = Column(String(200), nullable=True)         # "{host_id}:{key}" or "otel:{id}" (unregistered)
    linked_models = Column(JSON, nullable=True)              # the models last pushed to the AI item
    models_seen = Column(JSON, nullable=True)
    has_traces = Column(Boolean, nullable=False, default=False)
    approval = Column(String(24), nullable=False, default="unreviewed")   # unregistered sources only
    approval_by = Column(String(200), nullable=True)
    approval_at = Column(DateTime, nullable=True)
    budget_usd = Column(Float, nullable=True)                # monthly budget for this source (overrides the rule's)
    month = Column(String(7), nullable=True)                 # YYYY-MM of the counters below
    month_span_usd = Column(Float, nullable=False, default=0.0)     # month-to-date cost from spans
    month_metric_usd = Column(Float, nullable=False, default=0.0)   # month-to-date cost from cost metrics
    texts_unscanned = Column(Integer, nullable=False, default=0)     # texts past a batch's scan budget (never scanned)
    sync_done = Column(BigInteger, nullable=True)            # session-file bytes read so far (agent / agentless)
    sync_total = Column(BigInteger, nullable=True)           # session-file bytes on the host within retention
    sync_files = Column(Integer, nullable=True)
    synced_at = Column(DateTime, nullable=True)
    sync_origin = Column(String(12), nullable=True)          # agent | agentless
    sync_state = Column(JSON, nullable=True)                 # agentless read positions {path: bytes read}
    deleted_keys = Column(JSON, nullable=True)             # sessions an admin deleted: never recorded again
    read_rev = Column(Integer, nullable=True)                # the reading rules this source's history was read with
    sync_ahead = Column(BigInteger, nullable=True)           # bytes of new / last-24-hour history not read yet
    sync_range = Column(BigInteger, nullable=True)           # bytes of the days a user asked for (want_since on)
    sync_range_left = Column(BigInteger, nullable=True)      # ... of them not read yet (None: not reported yet)
    want_at = Column(DateTime, nullable=True)                # when a user confirmed that request
    want_by = Column(String(200), nullable=True)             # who confirmed it
    want_sent_at = Column(DateTime, nullable=True)           # when the PC got it (agent reply / agentless read began)
    want_error = Column(String(200), nullable=True)          # why an agentless read of those days cannot go on (None: fine)
    want_since = Column(DateTime, nullable=True)             # a user asked for history back to here: read it next
    unscanned_at = Column(DateTime, nullable=True)                  # the last time that happened
    first_seen = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_seen = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "fingerprint", name="uq_ai_obs_source_fp"),)


class AiObsSession(Base):
    __tablename__ = "grc_ai_obs_sessions"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    source_id = Column(Integer, ForeignKey("grc_ai_obs_sources.id", ondelete="CASCADE"), nullable=False, index=True)
    session_key = Column(String(128), nullable=False)
    user_hash = Column(String(32), nullable=True)            # salted hash of the e-mail / account id
    started_at = Column(DateTime, nullable=False)
    last_at = Column(DateTime, nullable=False)
    turns = Column(Integer, nullable=False, default=0)
    errors = Column(Integer, nullable=False, default=0)            # failed answers (sum of the turns')
    failed_steps = Column(Integer, nullable=False, default=0)     # tool steps that failed
    duration_ms = Column(BigInteger, nullable=False, default=0)   # sum of the turns' durations
    tokens_in = Column(BigInteger, nullable=False, default=0)
    tokens_out = Column(BigInteger, nullable=False, default=0)
    cache_read = Column(BigInteger, nullable=False, default=0)
    cache_write = Column(BigInteger, nullable=False, default=0)
    cost_usd = Column(Float, nullable=True)
    rule_hits = Column(Integer, nullable=False, default=0)
    content_deleted_by = Column(String(200), nullable=True)
    content_deleted_at = Column(DateTime, nullable=True)
    user_name = Column(String(128), nullable=True)           # the host user whose files hold it (agent / agentless)
    file_path = Column(String(500), nullable=True)           # where the program stores it on the host
    project = Column(String(500), nullable=True)             # the folder it worked in
    app_version = Column(String(64), nullable=True)
    origin = Column(String(12), nullable=True)
    git_branch = Column(String(200), nullable=True)
    title = Column(String(300), nullable=True)               # the chat's name in the app (or its first prompt), masked
    activity = Column(JSON, nullable=True)      # {tools, mcp, files, commands, web, subagents: {name: count}} (local usage)               # agent | agentless (None = telemetry)
    # not a chat of its own: > 0 the chat it is part of (a resumed / forked copy of that chat's file; its later lines are
    # filed there), 0 not a chat at all (the app's own job, e.g. a summary of a session); such rows are not listed
    merged_into = Column(Integer, nullable=True)

    __table_args__ = (UniqueConstraint("tenant_id", "source_id", "session_key", name="uq_ai_obs_session_key"),
                      Index("ix_ai_obs_session_time", "tenant_id", "last_at"))


class AiObsTurn(Base):
    __tablename__ = "grc_ai_obs_turns"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    session_id = Column(Integer, ForeignKey("grc_ai_obs_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    source_id = Column(Integer, nullable=False, index=True)
    trace_id = Column(String(64), nullable=False)            # 32 hex; "log:<prompt id>" for turns built from log events
    started_at = Column(DateTime, nullable=False)
    ended_at = Column(DateTime, nullable=False)
    duration_ms = Column(Integer, nullable=False, default=0)
    model = Column(String(200), nullable=True)               # the model that did most of the work
    spans = Column(Integer, nullable=False, default=0)
    tool_calls = Column(Integer, nullable=False, default=0)
    tokens_in = Column(BigInteger, nullable=False, default=0)
    tokens_out = Column(BigInteger, nullable=False, default=0)
    cache_read = Column(BigInteger, nullable=False, default=0)
    cache_write = Column(BigInteger, nullable=False, default=0)
    cost_usd = Column(Float, nullable=True)
    status = Column(String(8), nullable=False, default="ok")     # ok | error
    errors = Column(Integer, nullable=False, default=0)            # failed answers: a model call or the turn itself (API error, crash)
    failed_steps = Column(Integer, nullable=False, default=0)     # tool steps that failed (a command exiting 1): not an error
    rule_hits = Column(Integer, nullable=False, default=0)
    has_content = Column(Boolean, nullable=False, default=False)
    prompt_length = Column(Integer, nullable=True)               # characters of the user prompt (sent even with text off)
    first_token_ms = Column(Integer, nullable=True)              # prompt -> first model reply (session-file usage)
    by_person = Column(Boolean, nullable=True)                   # False: begun by a background task or another session
    review_status = Column(String(12), nullable=True)            # queued | reviewed
    queue_id = Column(Integer, nullable=True)                    # the review queue it is in (one at a time)
    review = Column(JSON, nullable=True)                         # {label, score, scores{key: value}, note, by, at}
    evaluation = Column(JSON, nullable=True)                     # {job_id, at, metrics{key:{score,passed}}, passed}

    __table_args__ = (UniqueConstraint("tenant_id", "source_id", "trace_id", name="uq_ai_obs_turn_trace"),
                      Index("ix_ai_obs_turn_time", "tenant_id", "started_at"))


class AiObsSpan(Base):
    __tablename__ = "grc_ai_obs_spans"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    turn_id = Column(Integer, ForeignKey("grc_ai_obs_turns.id", ondelete="CASCADE"), nullable=False, index=True)
    span_id = Column(String(32), nullable=False)
    parent_span_id = Column(String(32), nullable=True)
    kind = Column(String(16), nullable=False)                # invoke_agent | chat | execute_tool | other
    name = Column(String(200), nullable=False)
    started_at = Column(DateTime, nullable=False)
    duration_ms = Column(Integer, nullable=False, default=0)
    model = Column(String(200), nullable=True)
    provider = Column(String(32), nullable=True)
    agent_name = Column(String(200), nullable=True)
    tool_name = Column(String(200), nullable=True)
    tokens_in = Column(Integer, nullable=True)
    tokens_out = Column(Integer, nullable=True)
    cache_read = Column(Integer, nullable=True)
    cache_write = Column(Integer, nullable=True)
    cost_usd = Column(Float, nullable=True)
    cost_source = Column(String(8), nullable=True)           # sent | priced (from the price table)
    status = Column(String(8), nullable=False, default="ok")
    error_type = Column(String(120), nullable=True)

    __table_args__ = (UniqueConstraint("turn_id", "span_id", name="uq_ai_obs_span"),
                      Index("ix_ai_obs_span_time", "tenant_id", "started_at"))


class AiObsPayload(Base):
    __tablename__ = "grc_ai_obs_payloads"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    turn_id = Column(Integer, ForeignKey("grc_ai_obs_turns.id", ondelete="CASCADE"), nullable=False, index=True)
    span_id = Column(String(32), nullable=True)
    role = Column(String(12), nullable=False)                # prompt | reply | tool_input | tool_output | event
    text = Column(Text, nullable=False)                      # masked
    truncated = Column(Boolean, nullable=False, default=False)
    secrets_masked = Column(Integer, nullable=False, default=0)
    pii_masked = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    at = Column(DateTime, nullable=True)                     # when the line was written (chat order); None: stored before
    # a sub-agent's own lines: its id; the parent's tool output that started it: "@" + its id
    agent = Column(String(40), nullable=True)
    deleted_at = Column(DateTime, nullable=True)   # one item deleted by an admin: kept empty so a re-read skips it


class AiObsMetricPoint(Base):
    __tablename__ = "grc_ai_obs_metric_points"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    source_id = Column(Integer, ForeignKey("grc_ai_obs_sources.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(200), nullable=False)
    ts = Column(DateTime, nullable=False)
    value = Column(Float, nullable=False)                    # the delta for cumulative sums
    raw = Column(Float, nullable=True)                       # the cumulative value as sent
    series = Column(String(64), nullable=False)              # sha256 of name + attributes + start time
    kind = Column(String(16), nullable=True)                 # token type (input, output, cacheRead, ...) when given
    model = Column(String(200), nullable=True)
    session_key = Column(String(128), nullable=True)

    __table_args__ = (Index("ix_ai_obs_metric_time", "tenant_id", "ts"),
                      Index("uq_ai_obs_metric_series_ts", "series", "ts", unique=True))


class AiObsRuleHit(Base):
    __tablename__ = "grc_ai_obs_rule_hits"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    rule = Column(String(24), nullable=False)                # model_allowlist | risky_tool | data_leak | budget | unscanned
    severity = Column(String(12), nullable=False)
    source_id = Column(Integer, nullable=False, index=True)
    session_id = Column(Integer, nullable=True, index=True)
    turn_id = Column(Integer, nullable=True)
    span_id = Column(String(32), nullable=True)
    host_asset_id = Column(Integer, nullable=True)
    host_unconfirmed = Column(Boolean, nullable=False, default=False)   # on a suggested host: no finding until confirmed
    judged_host_id = Column(Integer, nullable=True)          # risky_tool: the host whose sensitivity was judged
    retired = Column(Boolean, nullable=False, default=False)  # the sweep can never write its finding (host gone / other)
    # counted by the older, wider data-leak check (any masked text: paths, "session = ..."): kept, not listed or counted;
    # set false to list it again
    superseded = Column(Boolean, nullable=False, default=False)
    ai_item_ref = Column(String(200), nullable=True)
    subject = Column(String(200), nullable=True)             # the model, the tool, "secret" / "personal data", the month
    detail = Column(String(500), nullable=True)              # names and counts only, never captured text
    vuln_id = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (Index("ix_ai_obs_hit_time", "tenant_id", "created_at"),)


class AiObsEvalJob(Base):
    __tablename__ = "grc_ai_obs_eval_jobs"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    source_id = Column(Integer, nullable=True)               # None = every source
    judge_connection_id = Column(Integer, nullable=False)
    judge_model = Column(String(200), nullable=False)
    scorers = Column(JSON, nullable=False, default=list)     # F17 scorer keys
    sample_pct = Column(Integer, nullable=False, default=100)
    max_turns_per_run = Column(Integer, nullable=False, default=20)
    max_usd_per_day = Column(Float, nullable=False, default=1.0)
    spent_day = Column(String(10), nullable=True)            # YYYY-MM-DD the spend below belongs to
    spent_usd = Column(Float, nullable=False, default=0.0)
    last_run_at = Column(DateTime, nullable=True)
    running_until = Column(DateTime, nullable=True)          # run lock: set while a run holds the job (lease)
    last_turn_id = Column(Integer, nullable=False, default=0)
    last_result = Column(JSON, nullable=True)                # {scored, passed, failed, skipped, errors, cost_usd}
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class AiObsReviewQueue(Base):
    __tablename__ = "grc_ai_obs_review_queues"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    score_configs = Column(JSON, nullable=False, default=list)   # keys: evals.REVIEW_CONFIGS or F17 scorer keys
    dataset_id = Column(Integer, nullable=True)                  # F17 dataset reviewed turns are added to
    auto_feed = Column(JSON, nullable=True)                      # Discovery kinds the hourly job queues here
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_ai_obs_queue_name"),)


class AiObsNetUsage(Base):
    """AI network watch (net_usage.py): one row per host, UTC day, AI service, user and program. No content."""
    __tablename__ = "grc_ai_obs_net_usage"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    host_asset_id = Column(Integer, nullable=False)
    day = Column(Date, nullable=False)                       # UTC
    service = Column(String(40), nullable=False)             # net_usage.AI_SERVICES key
    user_name = Column(String(128), nullable=False, default="")   # "" = not known (part of the unique key)
    process = Column(String(200), nullable=False, default="")
    process_path = Column(String(500), nullable=True)
    match = Column(String(4), nullable=False, default="ip")  # dns (the PC's DNS cache names it) | ip (address only)
    origin = Column(String(12), nullable=False)              # agent | agentless
    first_seen = Column(DateTime, nullable=False)
    last_seen = Column(DateTime, nullable=False)
    minutes = Column(Integer, nullable=False, default=0)     # sample minutes it was seen in
    connections = Column(Integer, nullable=False, default=0)  # connections open at those minutes, added up
    last_minute = Column(BigInteger, nullable=False, default=0)   # unix minute last counted: a resent minute is skipped

    __table_args__ = (UniqueConstraint("tenant_id", "host_asset_id", "day", "service", "user_name", "process",
                                       name="uq_ai_obs_net_usage"),
                      Index("ix_ai_obs_net_time", "tenant_id", "last_seen"))
