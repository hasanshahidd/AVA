"""Start-up self-heal for the "where is the key used" columns on grc_ai_model_connections (create_all only makes new
tables; grc_ai_key_* are new tables and need nothing here). Each ALTER waits at most LOCK_TIMEOUT on PostgreSQL.
Then key_fp is filled in for saved keys that have none (connections saved before key_fp existed)."""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

LOCK_TIMEOUT = "5s"
TABLE = "grc_ai_model_connections"
COLUMNS = [("key_fp", "VARCHAR(32)"), ("watch_usage", "BOOLEAN NOT NULL DEFAULT FALSE"), ("usage_key_enc", "TEXT"),
           ("usage_key_hint", "VARCHAR(8)"), ("usage_pulled_at", "TIMESTAMP"), ("usage_error", "VARCHAR(300)")]


def ensure(engine: Engine) -> None:
    inspector = sa_inspect(engine)
    if not inspector.has_table(TABLE):
        return
    pg = engine.dialect.name == "postgresql"
    have = {c["name"] for c in inspector.get_columns(TABLE)}
    missing = [(n, d) for n, d in COLUMNS if n not in have]
    if missing:
        with engine.begin() as conn:
            if pg:
                conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
            for name, ddl in missing:
                conn.execute(text(f"ALTER TABLE {TABLE} ADD COLUMN {'IF NOT EXISTS ' if pg else ''}{name} {ddl}"))
    backfill(engine)


def backfill(engine: Engine) -> int:
    """key_fp for every saved key without one. A key that cannot be read is skipped (it shows "enter it again")."""
    from grc.modules.ai_models.models import AiModelConnection, KeyUnreadable
    from .service import fingerprint
    done = 0
    with Session(engine) as db:
        for c in db.query(AiModelConnection).filter(AiModelConnection.api_key_enc.isnot(None),
                                                    AiModelConnection.key_fp.is_(None)):
            try:
                key = c.secret()
            except KeyUnreadable:
                continue
            c.key_fp = fingerprint(key)
            done += 1
        db.commit()
    return done
