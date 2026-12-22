"""Customer AI gateway tables (registered by one import in grc/models/__init__.py; create_all builds them).

grc_ai_gateway_keys      virtual keys: only the sha256 of the key is stored, plus a display prefix and last four.
grc_ai_gateway_routes    route name (what an app sends as "model") -> AI model connection + model, and its ordered
                         "If it fails, try" backups (fallbacks: same side only, see proxy._backups).
grc_ai_gateway_requests  one row per call: who, which route, outcome, tokens, cost, timing, guardrail verdicts.
                         No prompt or reply text: that is in the payload table, so the log stays light.
grc_ai_gateway_payloads  the captured request messages and reply (plan §8.24), 1:1 with a request row; secrets
                         always masked, personal data masked per tenant setting; 64 KB per side; own retention.
grc_ai_gateway_key_usage one row per key per calendar month (UTC): requests, tokens, cost. What budgets read; never
                         purged or deleted with the log, so retention and request deletes do not reset a budget.
grc_ai_gateway_reservations  one row per call in flight: its estimated tokens and cost, taken under the key's row
                         lock before the upstream call (budget, TPM and concurrency count them), removed when logged.
grc_ai_gateway_refusals  calls refused before a route (bad / unknown / revoked / expired key, blocked PC): one row per
                         minute, PC address, key prefix and reason, with a counter (refusals.py). Never the key.
grc_ai_gateway_blocked_hosts  PCs an administrator stopped from using the gateway (by address, and by inventory asset).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (JSON, BigInteger, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)

from grc.models._00_base import Base

__all__ = ["AiGatewayKey", "AiGatewayRoute", "AiGatewayRequest", "AiGatewayPayload", "AiGatewayKeyUsage",
           "AiGatewayReservation", "AiGatewayRefusal", "AiGatewayBlockedHost"]


class AiGatewayKey(Base):
    __tablename__ = "grc_ai_gateway_keys"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    owner = Column(String(200), nullable=True)               # the owner's name (an e-mail address gets the alerts)
    owner_type = Column(String(8), nullable=True)            # person | team | app
    owner_email = Column(String(200), nullable=True)         # gets the budget alerts too
    owner_team = Column(String(120), nullable=True)          # a person's team
    owner_user_id = Column(Integer, nullable=True)           # the CAIVA user who owns it (a person picked from Users)
    app_tag = Column(String(64), nullable=True, index=True)
    key_hash = Column(String(64), nullable=False, unique=True)   # sha256 hex of the whole key
    key_prefix = Column(String(80), nullable=False)          # "cvk_<tenant>." + first 4 of the secret
    key_last4 = Column(String(4), nullable=False)
    allowed_routes = Column(JSON, nullable=True)             # None = every route (of its account); else [route names]
    # The one AI account (grc_ai_model_connections.id) the key's calls go to: CAIVA's built-in one (1A) or one of the
    # organization's own (1B). None = an older key not bound yet ("uses both accounts: pick one"); it works as before.
    connection_id = Column(Integer, nullable=True, index=True)
    budget_tokens = Column(BigInteger, nullable=True)        # per calendar month (UTC)
    budget_usd = Column(Float, nullable=True)
    budget_mode = Column(String(8), nullable=False, default="block")   # block | alert
    rpm_limit = Column(Integer, nullable=True)
    tpm_limit = Column(Integer, nullable=True)
    max_concurrent = Column(Integer, nullable=True)          # calls in flight at once; None = no cap
    max_output_tokens = Column(Integer, nullable=True)       # caps an app's max_tokens; None = no cap
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by = Column(Integer, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    budget_alerts_sent = Column(JSON, nullable=True)         # ["2026-12:80", "2026-12:100"]
    last_spike_alert_at = Column(DateTime, nullable=True)
    capture = Column(Boolean, nullable=False, default=True)  # store prompt and reply (off e.g. for an HR app)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class AiGatewayRoute(Base):
    __tablename__ = "grc_ai_gateway_routes"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    connection_id = Column(Integer, nullable=False, index=True)    # grc_ai_model_connections.id (same tenant)
    model = Column(String(200), nullable=False)
    description = Column(String(300), nullable=True)
    max_output_tokens = Column(Integer, nullable=True)       # caps an app's max_tokens; None = no cap
    enabled = Column(Boolean, nullable=False, default=True)
    # "If it fails, try", in order: [{"connection_id": int, "model": str}], each the account + model of another route
    # on the same side (CAIVA's own model, or the organization's own accounts; never mixed). None = no backup.
    fallbacks = Column(JSON, nullable=True)
    # Spread calls over the route's model and its backups: None/"off" | "even" (take turns) | "fastest" (quickest first).
    # The rest of the list stays the failover order. Same targets as failover (proxy._backups), so the same side only.
    balance = Column(String(12), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_ai_gateway_route_name"),)


class AiGatewayRequest(Base):
    __tablename__ = "grc_ai_gateway_requests"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    request_id = Column(String(40), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    endpoint = Column(String(16), nullable=False)            # chat | embeddings | models
    key_id = Column(Integer, nullable=True)
    key_name = Column(String(120), nullable=True)            # at the time of the call
    app_tag = Column(String(64), nullable=True)
    user_ref = Column(String(200), nullable=True)            # X-User header (or the OpenAI "user" field)
    client_ip = Column(String(45), nullable=True)            # the calling PC or server (callers.client_ip)
    host_asset_id = Column(Integer, nullable=True)           # the inventory asset with that address, if any
    route_name = Column(String(100), nullable=True)
    connection_id = Column(Integer, nullable=True)
    provider = Column(String(32), nullable=True)
    model = Column(String(200), nullable=True)               # the model that answered (the route's, or a backup's)
    upstream_model = Column(String(200), nullable=True)      # what the provider said answered
    stream = Column(Boolean, nullable=False, default=False)
    status_code = Column(Integer, nullable=False)
    outcome = Column(String(8), nullable=False)              # ok | error | blocked
    error_class = Column(String(40), nullable=True)
    error_message = Column(String(300), nullable=True)       # safe text, never a key or a body
    tokens_in = Column(Integer, nullable=True)
    tokens_out = Column(Integer, nullable=True)
    usage_estimated = Column(Boolean, nullable=False, default=False)   # the provider sent no usage: chars / 4
    cost_usd = Column(Float, nullable=True)                  # None when the model has no known price
    cost_basis = Column(String(8), nullable=True)            # list | tenant: whose price cost_usd used
    latency_ms = Column(Integer, nullable=True)
    ttft_ms = Column(Integer, nullable=True)
    guardrail_mode = Column(String(12), nullable=True)       # enforced | buffered | observed
    guardrail_decision = Column(String(12), nullable=True)   # allowed | warned | redacted | blocked
    guardrail_hits = Column(JSON, nullable=True)             # [{stage: prompt|answer, guardrail, mode, action, ...}]
    finish_reason = Column(String(20), nullable=True)
    timings = Column(JSON, nullable=True)                    # {step: ms since received}, see proxy.STEPS
    # Failover: the targets that failed before the one in connection_id / model was tried, in order
    # [{connection_id, provider, model, error_class, status, message, ms}]; failovers = their count (0: none).
    attempts = Column(JSON, nullable=True)
    failovers = Column(Integer, nullable=True, default=0)
    content_deleted_by = Column(String(200), nullable=True)  # who deleted the captured prompt and reply
    content_deleted_at = Column(DateTime, nullable=True)

    __table_args__ = (Index("ix_ai_gw_req_tenant_time", "tenant_id", "created_at"),
                      Index("ix_ai_gw_req_key_time", "key_id", "created_at"))


class AiGatewayPayload(Base):
    __tablename__ = "grc_ai_gateway_payloads"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    request_pk = Column(Integer, ForeignKey("grc_ai_gateway_requests.id", ondelete="CASCADE"), nullable=False,
                        unique=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    request_json = Column(Text, nullable=True)               # {"messages": [...], "tools": [...], "input": [...]}
    reply_json = Column(Text, nullable=True)                 # {"content": ..., "tool_calls": [...]}
    request_truncated = Column(Boolean, nullable=False, default=False)
    reply_truncated = Column(Boolean, nullable=False, default=False)
    pii_masked = Column(Boolean, nullable=False, default=False)
    secrets_masked = Column(Integer, nullable=False, default=0)


class AiGatewayKeyUsage(Base):
    __tablename__ = "grc_ai_gateway_key_usage"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    key_id = Column(Integer, nullable=False)
    month = Column(String(7), nullable=False)                # "2026-12" (UTC)
    requests = Column(BigInteger, nullable=False, default=0)
    tokens = Column(BigInteger, nullable=False, default=0)
    cost_usd = Column(Float, nullable=False, default=0.0)

    __table_args__ = (UniqueConstraint("key_id", "month", name="uq_ai_gateway_key_usage_month"),)


class AiGatewayReservation(Base):
    __tablename__ = "grc_ai_gateway_reservations"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    key_id = Column(Integer, nullable=False)
    request_id = Column(String(40), nullable=False)
    tokens = Column(BigInteger, nullable=False, default=0)   # estimate: prompt chars / 4 + the max_tokens allowed
    cost_usd = Column(Float, nullable=False, default=0.0)
    window = Column(String(80), nullable=True)               # the Redis TPM window the estimate went into
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (Index("ix_ai_gw_resv_key_time", "key_id", "created_at"),)


class AiGatewayRefusal(Base):
    __tablename__ = "grc_ai_gateway_refusals"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    minute = Column(DateTime, nullable=False)                # the UTC minute the attempts fell in
    client_ip = Column(String(45), nullable=False, default="")    # "" when not known
    key_prefix = Column(String(40), nullable=False, default="")   # cvk_<tenant>.<first 4>, or 6 characters + "…"
    reason = Column(String(16), nullable=False)              # refusals.REASONS
    key_id = Column(Integer, nullable=True)                  # the key, when it is one of this tenant's
    host_asset_id = Column(Integer, nullable=True)
    endpoint = Column(String(24), nullable=True)
    count = Column(Integer, nullable=False, default=1)
    first_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "minute", "client_ip", "key_prefix", "reason", "key_id",
                                       name="uq_ai_gw_refusal_minute"),
                      Index("ix_ai_gw_refusal_tenant_time", "tenant_id", "last_at"),
                      Index("ix_ai_gw_refusal_key", "key_id"))


class AiGatewayBlockedHost(Base):
    __tablename__ = "grc_ai_gateway_blocked_hosts"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    client_ip = Column(String(45), nullable=True)            # the address blocked
    host_asset_id = Column(Integer, nullable=True)           # and the inventory asset (any of its addresses)
    label = Column(String(200), nullable=True)               # the PC's name when it was blocked
    note = Column(String(300), nullable=True)
    blocked_by = Column(String(200), nullable=True)
    blocked_at = Column(DateTime, nullable=False, default=datetime.utcnow)


# Columns added after these tables first shipped (create_all only makes new tables). Run per tenant engine at start
# (capture.ensure_columns calls ensure_columns).
NEW_COLUMNS = {
    "grc_ai_gateway_keys": [("owner_type", "VARCHAR(8)"), ("owner_email", "VARCHAR(200)"), ("owner_team", "VARCHAR(120)"),
                            ("connection_id", "INTEGER"), ("owner_user_id", "INTEGER")],
    "grc_ai_gateway_routes": [("fallbacks", "JSON"), ("balance", "VARCHAR(12)")],
    "grc_ai_gateway_requests": [("client_ip", "VARCHAR(45)"), ("host_asset_id", "INTEGER"), ("cost_basis", "VARCHAR(8)"),
                                ("attempts", "JSON"), ("failovers", "INTEGER")],
}


def ensure_columns(engine) -> None:
    """Add NEW_COLUMNS a table lacks, on any dialect. Skipped when present: even a no-op ADD COLUMN takes an
    exclusive lock. When the keys gain connection_id, the existing keys are bound once (bind_existing_keys)."""
    from sqlalchemy import inspect as sa_inspect, text
    inspector = sa_inspect(engine)
    pg = engine.dialect.name == "postgresql"
    for table, cols in NEW_COLUMNS.items():
        if not inspector.has_table(table):
            continue
        have = {c["name"] for c in inspector.get_columns(table)}
        missing = [(c, t) for c, t in cols if c not in have]
        if not missing:
            continue
        with engine.begin() as conn:
            if pg:
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            for c, t in missing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {'IF NOT EXISTS ' if pg else ''}{c} {t}"))
            if (table == AiGatewayKey.__tablename__ and any(c == "connection_id" for c, _ in missing)
                    and inspector.has_table(AiGatewayRoute.__tablename__)):
                bind_existing_keys(conn)


def bind_existing_keys(conn) -> int:
    """Give each unbound key its account when every route it may use is on one account (owner 2026-12-14). A key
    for every route, for no route, or for routes on two accounts stays unbound: shown "uses both accounts: pick
    one" and working as before until an administrator picks. conn: a Connection in a transaction. Returns the count."""
    import json
    from sqlalchemy import text
    on = {(t, n): c for t, n, c in conn.execute(text("SELECT tenant_id, name, connection_id FROM grc_ai_gateway_routes"))}
    bound = 0
    for kid, tid, allowed in conn.execute(text(
            "SELECT id, tenant_id, allowed_routes FROM grc_ai_gateway_keys WHERE connection_id IS NULL")).fetchall():
        names = json.loads(allowed) if isinstance(allowed, str) else allowed   # sqlite hands JSON back as text
        accounts = {on.get((tid, n)) for n in names or []}
        if len(accounts) == 1 and None not in accounts:
            conn.execute(text("UPDATE grc_ai_gateway_keys SET connection_id = :c WHERE id = :k"),
                         {"c": accounts.pop(), "k": kid})
            bound += 1
    return bound
