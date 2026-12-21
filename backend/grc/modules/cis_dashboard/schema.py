"""Additive schema for the CIS dashboard on an existing tenant DB (create_all makes the new tables; this adds the run
column and index). Only what is missing is added, checked with the inspector first, and each statement waits at most
LOCK_TIMEOUT for its lock, so a busy runs table fails this step (logged by the caller, retried next start) instead
of stalling scans."""
from __future__ import annotations

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.engine import Engine

LOCK_TIMEOUT = "5s"
RUNS = "grc_compliance_plugin_runs"
# the session builder and backfill read one asset's runs in time order; there was no index on started_at
INDEX = ("ix_plugin_run_tenant_asset_started",
         f"CREATE INDEX IF NOT EXISTS ix_plugin_run_tenant_asset_started ON {RUNS} (tenant_id, asset_id, started_at)")


def ensure(engine: Engine) -> None:
    if engine.dialect.name != "postgresql":
        return
    insp = sa_inspect(engine)
    if not insp.has_table(RUNS):
        return
    have_col = any(c["name"] == "scan_session_id" for c in insp.get_columns(RUNS))
    have_idx = any(i["name"] == INDEX[0] for i in insp.get_indexes(RUNS))
    if have_col and have_idx:
        return
    with engine.begin() as conn:
        conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        if not have_col:
            conn.execute(text(f"ALTER TABLE {RUNS} ADD COLUMN IF NOT EXISTS scan_session_id VARCHAR(64)"))
        if not have_idx:
            conn.execute(text(INDEX[1]))
