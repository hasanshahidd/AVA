"""Idempotent schema self-heal for AI Observability tables that already exist (create_all only makes new tables).
Called from grc/db.py's per-tenant schema init. PostgreSQL uses IF NOT EXISTS; other databases add what is missing."""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

_FLOAT0 = "DOUBLE PRECISION NOT NULL DEFAULT 0"
COLUMNS = {
    "grc_ai_obs_keys": [("allowed_hosts", "JSON")],
    "grc_ai_obs_sources": [("host_link", "VARCHAR(12)"), ("suggested_host_id", "INTEGER"), ("host_link_by", "VARCHAR(200)"),
                           ("host_link_at", "TIMESTAMP"), ("linked_at", "TIMESTAMP"), ("month", "VARCHAR(7)"),
                           ("month_span_usd", _FLOAT0), ("month_metric_usd", _FLOAT0)],
    "grc_ai_obs_rule_hits": [("host_unconfirmed", "BOOLEAN NOT NULL DEFAULT FALSE")],
    "grc_ai_obs_eval_jobs": [("running_until", "TIMESTAMP")],
}
INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_ai_obs_span_time ON grc_ai_obs_spans (tenant_id, started_at)",
    "CREATE INDEX IF NOT EXISTS ix_grc_ai_obs_rule_hits_session_id ON grc_ai_obs_rule_hits (session_id)",
]
# duplicates first (a retried batch before the unique index existed), then the unique index
DEDUPE_POINTS = ("DELETE FROM grc_ai_obs_metric_points a USING grc_ai_obs_metric_points b "
                 "WHERE a.series = b.series AND a.ts = b.ts AND a.id > b.id")
UNIQUE_POINTS = "CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_obs_metric_series_ts ON grc_ai_obs_metric_points (series, ts)"


def ensure(engine: Engine) -> None:
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_ai_obs_sources"):
        return
    pg = engine.dialect.name == "postgresql"
    with engine.begin() as conn:
        for table, cols in COLUMNS.items():
            if not inspector.has_table(table):
                continue
            have = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in cols:
                if pg:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {ddl}"))
                elif name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl.replace('DOUBLE PRECISION', 'FLOAT')}"))
        for ddl in INDEXES:
            conn.execute(text(ddl))
    if pg:
        try:
            with engine.begin() as conn:
                conn.execute(text(DEDUPE_POINTS))
                conn.execute(text(UNIQUE_POINTS))
                conn.execute(text("DROP INDEX IF EXISTS ix_ai_obs_metric_series"))   # the unique one replaces it
        except Exception:  # noqa: BLE001 - lookups still work without it; ingest dedupes by query as well
            logger.warning("AI observability: unique metric index not created", exc_info=True)
