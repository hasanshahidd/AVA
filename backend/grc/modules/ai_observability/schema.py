"""Idempotent schema self-heal for AI Observability tables that already exist (create_all only makes new tables).
Called from grc/db.py's per-tenant schema init. Only what is missing is added (checked with the inspector first), and
every DDL statement waits at most LOCK_TIMEOUT for its lock on PostgreSQL, so a busy table fails this step (logged by
the caller, retried at the next start) instead of stalling ingest behind it."""
from __future__ import annotations

import logging
from contextlib import contextmanager

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

LOCK_TIMEOUT = "5s"
_FLOAT0 = "DOUBLE PRECISION NOT NULL DEFAULT 0"
COLUMNS = {
    "grc_ai_obs_keys": [("allowed_hosts", "JSON")],
    "grc_ai_obs_sources": [("deleted_keys", "JSON"), ("host_link", "VARCHAR(12)"), ("suggested_host_id", "INTEGER"), ("host_link_by", "VARCHAR(200)"),
                           ("host_link_at", "TIMESTAMP"), ("linked_at", "TIMESTAMP"), ("month", "VARCHAR(7)"),
                           ("month_span_usd", _FLOAT0), ("month_metric_usd", _FLOAT0),
                           ("texts_unscanned", "INTEGER NOT NULL DEFAULT 0"), ("unscanned_at", "TIMESTAMP"),
                           ("sync_done", "BIGINT"), ("sync_total", "BIGINT"), ("sync_files", "INTEGER"),
                           ("synced_at", "TIMESTAMP"), ("sync_origin", "VARCHAR(12)"), ("sync_state", "JSON"),
                           ("want_since", "TIMESTAMP"), ("want_at", "TIMESTAMP"), ("want_by", "VARCHAR(200)"), ("want_sent_at", "TIMESTAMP"), ("want_error", "VARCHAR(200)"), ("sync_ahead", "BIGINT"),
                           ("sync_range", "BIGINT"), ("sync_range_left", "BIGINT"), ("read_rev", "INTEGER")],
    "grc_ai_obs_payloads": [("at", "TIMESTAMP"), ("agent", "VARCHAR(40)"), ("deleted_at", "TIMESTAMP")],
    "grc_ai_obs_sessions": [("user_name", "VARCHAR(128)"), ("file_path", "VARCHAR(500)"), ("project", "VARCHAR(500)"),
                            ("app_version", "VARCHAR(64)"), ("origin", "VARCHAR(12)"), ("git_branch", "VARCHAR(200)"),
                            ("activity", "JSON"), ("title", "VARCHAR(300)"), ("merged_into", "INTEGER"),
                            ("failed_steps", "INTEGER NOT NULL DEFAULT 0")],
    "grc_ai_obs_rule_hits": [("host_unconfirmed", "BOOLEAN NOT NULL DEFAULT FALSE"), ("judged_host_id", "INTEGER"),
                             ("retired", "BOOLEAN NOT NULL DEFAULT FALSE"), ("superseded", "BOOLEAN NOT NULL DEFAULT FALSE")],
    "grc_ai_obs_eval_jobs": [("running_until", "TIMESTAMP")],
    "grc_ai_obs_turns": [("failed_steps", "INTEGER NOT NULL DEFAULT 0"), ("prompt_length", "INTEGER"), ("queue_id", "INTEGER"), ("first_token_ms", "INTEGER"),
                         ("by_person", "BOOLEAN")],
    # F17 scorers (no ensure of their own): score types; existing scorers stay numeric
    "grc_ai_eval_scorers": [("score_type", "VARCHAR(10) NOT NULL DEFAULT 'numeric'"), ("categories", "JSON"),
                            ("healthy", "JSON")],
}
INDEXES = [
    ("grc_ai_obs_spans", "ix_ai_obs_span_time", "CREATE INDEX IF NOT EXISTS ix_ai_obs_span_time ON grc_ai_obs_spans (tenant_id, started_at)"),
    ("grc_ai_obs_rule_hits", "ix_grc_ai_obs_rule_hits_session_id",
     "CREATE INDEX IF NOT EXISTS ix_grc_ai_obs_rule_hits_session_id ON grc_ai_obs_rule_hits (session_id)"),
]
# links made before a host link needed trust (no host_link) become suggestions; ai_item_ref keeps the old host, so the
# next link check removes the AI item it created there. Nothing else writes host_asset_id without host_link: a no-op after
DEMOTE_LINKS = ("UPDATE grc_ai_obs_sources SET suggested_host_id = host_asset_id, host_asset_id = NULL, linked_at = NULL "
                "WHERE host_link IS NULL AND host_asset_id IS NOT NULL")
# duplicates first (a retried batch before the unique index existed), then the unique index; only while it is missing
UNIQUE_POINTS_NAME = "uq_ai_obs_metric_series_ts"
DEDUPE_POINTS = ("DELETE FROM grc_ai_obs_metric_points a USING grc_ai_obs_metric_points b "
                 "WHERE a.series = b.series AND a.ts = b.ts AND a.id > b.id")
UNIQUE_POINTS = f"CREATE UNIQUE INDEX IF NOT EXISTS {UNIQUE_POINTS_NAME} ON grc_ai_obs_metric_points (series, ts)"

# a turn's errors are its failed answers (model calls, the turn itself); its failed tool steps are counted apart
SPLIT_ERRORS = (
    "UPDATE grc_ai_obs_turns SET failed_steps = (SELECT COUNT(*) FROM grc_ai_obs_spans s WHERE s.turn_id = grc_ai_obs_turns.id "
    "AND s.status = 'error' AND s.kind IN ('execute_tool', 'other')), errors = (SELECT COUNT(*) FROM grc_ai_obs_spans s "
    "WHERE s.turn_id = grc_ai_obs_turns.id AND s.status = 'error' AND s.kind IN ('chat', 'invoke_agent')) WHERE errors > 0",
    "UPDATE grc_ai_obs_turns SET status = CASE WHEN errors > 0 THEN 'error' ELSE 'ok' END",
    "UPDATE grc_ai_obs_sessions SET failed_steps = COALESCE((SELECT SUM(t.failed_steps) FROM grc_ai_obs_turns t "
    "WHERE t.session_id = grc_ai_obs_sessions.id), 0), errors = COALESCE((SELECT SUM(t.errors) FROM grc_ai_obs_turns t "
    "WHERE t.session_id = grc_ai_obs_sessions.id), 0) WHERE errors > 0",
)

# data-leak hits counted before leaks.py (every masked text): hidden, not deleted; the turns' and sessions' counts follow
SUPERSEDE_LEAKS = (
    "UPDATE grc_ai_obs_rule_hits SET superseded = TRUE WHERE rule = 'data_leak'",
    "UPDATE grc_ai_obs_turns SET rule_hits = (SELECT COUNT(*) FROM grc_ai_obs_rule_hits h WHERE h.turn_id = grc_ai_obs_turns.id "
    "AND h.superseded = FALSE) WHERE rule_hits > 0",
    "UPDATE grc_ai_obs_sessions SET rule_hits = COALESCE((SELECT SUM(t.rule_hits) FROM grc_ai_obs_turns t "
    "WHERE t.session_id = grc_ai_obs_sessions.id), 0) WHERE rule_hits > 0",
)

# the Claude app's own summary jobs stored before they were told apart, whose files are gone (no re-read reaches them):
# its prompt is the job's and it holds no other prompt (a job whose model call failed made one turn of its own).
# Not listed (merged_into = 0); set it back to NULL to list one again
_JOB_TEXT = "'Below is a conversation log from a Claude Code coding session%'"
HIDE_APP_JOBS = ("UPDATE grc_ai_obs_sessions SET merged_into = 0 WHERE merged_into IS NULL AND EXISTS ("
                 "SELECT 1 FROM grc_ai_obs_turns t JOIN grc_ai_obs_payloads p ON p.turn_id = t.id "
                 "WHERE t.session_id = grc_ai_obs_sessions.id AND p.role = 'prompt' "
                 f"AND p.text LIKE {_JOB_TEXT}) AND NOT EXISTS ("
                 "SELECT 1 FROM grc_ai_obs_turns t WHERE t.session_id = grc_ai_obs_sessions.id AND (t.by_person = TRUE "
                 "OR EXISTS (SELECT 1 FROM grc_ai_obs_payloads p WHERE p.turn_id = t.id AND p.role = 'prompt' "
                 f"AND p.text NOT LIKE {_JOB_TEXT})))")


@contextmanager
def _begin(engine: Engine, pg: bool):
    with engine.begin() as conn:
        if pg:
            conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        yield conn


def ensure(engine: Engine) -> None:
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_ai_obs_sources"):
        return
    pg = engine.dialect.name == "postgresql"

    def indexes(table: str) -> set:
        return {i["name"] for i in inspector.get_indexes(table)} if inspector.has_table(table) else set()

    missing = []
    for table, cols in COLUMNS.items():
        if inspector.has_table(table):
            have = {c["name"] for c in inspector.get_columns(table)}
            missing += [(table, name, ddl) for name, ddl in cols if name not in have]
    if missing:
        with _begin(engine, pg) as conn:
            for table, name, ddl in missing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} "
                                  f"{ddl if pg else ddl.replace('DOUBLE PRECISION', 'FLOAT')}"))
    span_cols = {c["name"] for c in inspector.get_columns("grc_ai_obs_spans")} if inspector.has_table("grc_ai_obs_spans") else set()
    if ("grc_ai_obs_turns", "failed_steps") in {(t, n) for t, n, _ in missing} and {"turn_id", "status", "kind"} <= span_cols:
        with _begin(engine, pg) as conn:      # once, when the column appears: errors no longer count failed tool steps
            for sql in SPLIT_ERRORS:
                conn.execute(text(sql))
    hit_cols = {c["name"] for c in inspector.get_columns("grc_ai_obs_rule_hits")} \
        if inspector.has_table("grc_ai_obs_rule_hits") else set()
    if ("grc_ai_obs_rule_hits", "superseded") in {(t, n) for t, n, _ in missing} and {"turn_id", "rule"} <= hit_cols:
        with _begin(engine, pg) as conn:      # once: the wide check's leak hits step aside (kept; see the column)
            for sql in SUPERSEDE_LEAKS:
                conn.execute(text(sql))
    with _begin(engine, pg) as conn:
        for table, name, ddl in INDEXES:
            if inspector.has_table(table) and name not in indexes(table):
                conn.execute(text(ddl))
        conn.execute(text(DEMOTE_LINKS))
    def cols(table: str) -> set:
        return {c["name"] for c in sa_inspect(engine).get_columns(table)} if inspector.has_table(table) else set()
    if {"turns", "merged_into"} <= cols("grc_ai_obs_sessions") and {"session_id"} <= cols("grc_ai_obs_turns") \
            and {"turn_id", "role", "text"} <= cols("grc_ai_obs_payloads"):
        with _begin(engine, pg) as conn:
            conn.execute(text(HIDE_APP_JOBS))
    if pg and UNIQUE_POINTS_NAME not in indexes("grc_ai_obs_metric_points"):
        try:
            with _begin(engine, pg) as conn:
                conn.execute(text(DEDUPE_POINTS))
                conn.execute(text(UNIQUE_POINTS))
                conn.execute(text("DROP INDEX IF EXISTS ix_ai_obs_metric_series"))   # the unique one replaces it
        except Exception:  # noqa: BLE001 - lookups still work without it; ingest dedupes by query as well
            logger.warning("AI observability: unique metric index not created", exc_info=True)
