"""
Connection layer for per-database-per-tenant Postgres.

- `master_engine` / `MasterSession` — the catalog DB (`grc_master`) holding the tenants registry.
- `get_tenant_engine(slug)` — lazy, cached per-slug engine for a tenant's own database.
- `get_master_db()` — FastAPI dependency yielding a master-DB session.
- `get_tenant_db(request)` — FastAPI dependency yielding a session bound to the
  tenant resolved by `TenantMiddleware` (via `request.state.tenant_slug`).

Tenant DB names follow the template in `TENANT_DB_URL_TEMPLATE` (default `grc_{slug}`).
"""

import os
import re
import logging
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Dict, Iterator, Optional

from fastapi import HTTPException, Request, status
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

# Postgres advisory-lock class for tenant schema init (ASCII 'GRCS').
# Paired with hashtext(slug) so concurrent uvicorn workers serialize
# create_all / column ensures per tenant DB and avoid pg_type races.
_SCHEMA_INIT_LOCK_CLASS = 0x47524353

# When this process started (naive UTC, like the models' created_at). Every uvicorn worker (--workers N) runs the start-up resume steps
# itself, and a worker's start-up can end minutes after a sibling began serving, so those steps must leave a row a live sibling made.
PROCESS_STARTED_AT = datetime.utcnow()


def made_after_this_process_started(created_at: Optional[datetime]) -> bool:
    """True for a row created after this process started: a live sibling worker made it, so it is not left over from a restart.
    shortcut: a worker that crashes and is respawned still treats older rows of a live sibling as left over; an owner id on the row would fix that."""
    return created_at is not None and created_at >= PROCESS_STARTED_AT


def _normalize_pg_url(url: str) -> str:
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


POSTGRES_ADMIN_URL = _normalize_pg_url(
    os.environ.get("POSTGRES_ADMIN_URL", "postgresql://postgres:postgres@localhost:5432/postgres")
)
MASTER_DATABASE_URL = _normalize_pg_url(
    os.environ.get("MASTER_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/grc_master")
)
TENANT_DB_URL_TEMPLATE = _normalize_pg_url(
    os.environ.get("TENANT_DB_URL_TEMPLATE", "postgresql://postgres:postgres@localhost:5432/grc_{slug}")
)


# Slug must be safe for use as a Postgres database name (we still quote it on CREATE,
# but a strict character set is the real defence against injection).
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def validate_slug(slug: str) -> str:
    if not slug or not _SLUG_RE.match(slug):
        raise ValueError(
            f"Invalid tenant slug {slug!r}: must be 1-40 chars, lowercase a-z/0-9/_/-, starting alphanumeric"
        )
    return slug


def tenant_db_name(slug: str) -> str:
    """Database name for a tenant slug (e.g. 'acme' -> 'grc_acme')."""
    validate_slug(slug)
    # Pull just the database segment from the template.
    # e.g. postgresql://.../grc_{slug} -> grc_{slug} -> grc_acme
    return TENANT_DB_URL_TEMPLATE.rsplit("/", 1)[-1].format(slug=slug)


def tenant_db_url(slug: str) -> str:
    validate_slug(slug)
    return TENANT_DB_URL_TEMPLATE.format(slug=slug)


# ----- Master engine ---------------------------------------------------------

master_engine: Engine = create_engine(MASTER_DATABASE_URL, pool_pre_ping=True, future=True)
MasterSession = sessionmaker(autocommit=False, autoflush=False, bind=master_engine, future=True)


async def get_master_db():
    """FastAPI dependency: yields a session bound to the master catalog DB."""
    # ASYNC on purpose: a sync yield-dependency never closes its session when the client abandons the
    # request (CancelledError skips FastAPI's threadpool __exit__) -> leaked 'idle in transaction'
    # connections exhaust the pool. An async generator's finally always runs.
    db = MasterSession()
    try:
        yield db
    finally:
        db.close()


# ----- Per-tenant engine cache ----------------------------------------------

_tenant_engines: Dict[str, Engine] = {}
_tenant_sessions: Dict[str, sessionmaker] = {}
_tenant_cache_lock = threading.Lock()


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        yield cur
        seen.add(id(cur))
        nxt = getattr(cur, "orig", None)
        if nxt is None:
            nxt = cur.__cause__ or cur.__context__
        cur = nxt if isinstance(nxt, BaseException) else None


def is_schema_already_exists_error(exc: BaseException) -> bool:
    """True for concurrent DDL races: duplicate table / type / column / relation.

    Postgres SERIAL/CREATE TABLE registers a composite type named like the
    table; two workers racing create_all hit UniqueViolation on
    ``pg_type_typname_nsp_index``. DuplicateColumn races hit ALTER TABLE ADD.
    """
    for err in _exception_chain(exc):
        pgcode = getattr(err, "pgcode", None)
        # 42P07 duplicate_table, 42701 duplicate_column, 42710 duplicate_object,
        # 23505 unique_violation (pg_type name collision during CREATE TABLE)
        if pgcode in ("42P07", "42701", "42710", "23505"):
            return True
        msg = str(err).lower()
        if (
            "already exists" in msg
            or "duplicate column" in msg
            or "duplicate key value violates unique constraint" in msg
            or "pg_type_typname_nsp_index" in msg
        ):
            return True
    return False


def _drop_orphan_relation_type(engine: Engine, table_name: str) -> bool:
    """Drop a leftover composite type when the matching table is missing.

    Aborted concurrent CREATE TABLE can leave ``pg_type.typname = table`` with
    no relation; subsequent create_all then fails on UniqueViolation.
    """
    if engine.dialect.name != "postgresql":
        return False
    # Only allow safe identifier characters from our own metadata names.
    if not re.match(r"^[a-z_][a-z0-9_]*$", table_name):
        return False
    try:
        with engine.begin() as conn:
            has_table = conn.execute(
                text(
                    "SELECT EXISTS ("
                    "  SELECT 1 FROM pg_class c"
                    "  JOIN pg_namespace n ON n.oid = c.relnamespace"
                    "  WHERE n.nspname = 'public' AND c.relname = :n"
                    "    AND c.relkind IN ('r', 'p')"
                    ")"
                ),
                {"n": table_name},
            ).scalar()
            if has_table:
                return False
            has_type = conn.execute(
                text(
                    "SELECT EXISTS ("
                    "  SELECT 1 FROM pg_type t"
                    "  JOIN pg_namespace n ON n.oid = t.typnamespace"
                    "  WHERE n.nspname = 'public' AND t.typname = :n AND t.typtype = 'c'"
                    ")"
                ),
                {"n": table_name},
            ).scalar()
            if not has_type:
                return False
            conn.execute(text(f'DROP TYPE IF EXISTS "{table_name}" CASCADE'))
        logger.warning(
            "Dropped orphan PG composite type %s (table missing) on %s",
            table_name,
            getattr(engine.url, "database", "?"),
        )
        return True
    except Exception:
        logger.debug(
            "orphan type cleanup failed for %s on %s",
            table_name,
            getattr(engine.url, "database", "?"),
            exc_info=True,
        )
        return False


def create_all_batched(engine: Engine) -> None:
    """create_all with each DDL statement committed on its own (autocommit). One transaction for all
    ~460 tables holds a lock per table / index / sequence until the end and exceeds Postgres' default
    lock table (max_locks_per_transaction=64) on a fresh database: "out of shared memory".
    Same FK ordering (incl. cycles) as a plain create_all; a partial run is finished by checkfirst."""
    from .models import Base as _Base

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        _Base.metadata.create_all(bind=conn, checkfirst=True)


def safe_metadata_create_all(engine: Engine, *, slug: str, attempts: int = 3) -> None:
    """Race-tolerant ``Base.metadata.create_all`` for multi-worker startup.

    Prefer calling under :func:`_tenant_schema_init_lock`. Retries after
    benign duplicate-type/table errors and cleans orphaned composite types.
    """
    from .models import Base as _Base

    last_err: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            create_all_batched(engine)
            return
        except Exception as e:
            last_err = e
            if not is_schema_already_exists_error(e):
                raise
            logger.info(
                "create_all benign schema race for slug=%s (attempt %s/%s): %s",
                slug,
                attempt,
                attempts,
                e,
            )
            # Recover orphaned types from a prior aborted CREATE TABLE.
            try:
                from sqlalchemy import inspect as sa_inspect

                inspector = sa_inspect(engine)
                for table in _Base.metadata.sorted_tables:
                    if not inspector.has_table(table.name):
                        _drop_orphan_relation_type(engine, table.name)
            except Exception:
                logger.debug(
                    "create_all orphan-type scan failed for slug=%s", slug, exc_info=True
                )
            if attempt >= attempts:
                # Winner likely finished; treat as success so migrations/seeds continue.
                return
    if last_err is not None:
        raise last_err


def _ensure_vulnerability_host_identity(engine: Engine) -> None:
    """Additive column for tenants created before `host_identity` existed on
    grc_vulnerabilities. Holds the scanned machine's real {host_name,fqdn,ip} so
    a finding can auto-link to its asset when that asset is discovered LATER
    (affected_host stays the scanner's internal id — load-bearing elsewhere)."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_vulnerabilities"):
        return
    # Skip the ALTER when the column already exists. `ADD COLUMN IF NOT EXISTS`
    # still acquires an ACCESS EXCLUSIVE lock on the table even as a no-op, which
    # deadlocks against any concurrent open transaction holding a lock on
    # grc_vulnerabilities (e.g. the CTEM AI mapper's still-open finding SELECT
    # while its worker threads trigger this self-heal via usage logging). The
    # existence check is metadata-only (no table lock), so the already-migrated
    # path — the normal case — never locks grc_vulnerabilities.
    if any(c["name"] == "host_identity" for c in inspector.get_columns("grc_vulnerabilities")):
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE grc_vulnerabilities ADD COLUMN IF NOT EXISTS host_identity JSON"
        ))


def _ensure_vulnerability_exploit_class(engine: Engine) -> None:
    """Additive nullable columns for AVA pentest's persisted exploitability verdict
    (exploit_class + exploit_status), classified once at scan-ingest so the pentest assess()
    hot-path reads a cached class instead of recomputing per finding on every page load.
    MUST exist before any Vulnerability INSERT: SQLAlchemy emits unset mapped columns as NULL,
    so an app-wide insert on an un-migrated DB would reference a physical column that isn't there
    and fail. Existence check first — it's metadata-only (no ACCESS EXCLUSIVE lock), so the
    already-migrated path never locks grc_vulnerabilities."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_vulnerabilities"):
        return
    cols = {c["name"] for c in inspector.get_columns("grc_vulnerabilities")}
    if {"exploit_class", "exploit_status", "seen_by"} <= cols:
        return
    with engine.begin() as conn:
        # never queue behind a long query and block every page that reads findings; a timeout retries next start
        conn.execute(text("SET LOCAL lock_timeout = '10s'"))
        conn.execute(text(
            "ALTER TABLE grc_vulnerabilities ADD COLUMN IF NOT EXISTS exploit_class VARCHAR(40)"
        ))
        conn.execute(text(
            "ALTER TABLE grc_vulnerabilities ADD COLUMN IF NOT EXISTS exploit_status VARCHAR(30)"
        ))
        # every source reporting the finding (services/same_finding.py)
        conn.execute(text("ALTER TABLE grc_vulnerabilities ADD COLUMN IF NOT EXISTS seen_by JSON"))


def _ensure_workflow_columns(engine: Engine) -> None:
    """Additive nullable columns on the workflow tables (create_all only makes new tables)."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    cols = {
        "wf_workflows": ["max_concurrent_runs INTEGER", "timezone VARCHAR(64)", "business_hours JSON",
                         "access JSON"],
        "wf_runs": ["dry_run BOOLEAN DEFAULT FALSE"],
    }
    with engine.begin() as conn:
        for table, defs in cols.items():
            if not inspector.has_table(table):
                continue
            for d in defs:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {d}"))


def _ensure_pentest_run_columns(engine: Engine) -> None:
    """Additive nullable columns on grc_pentest_runs. create_all only makes tables, so an
    already-provisioned DB needs these added or the mapped-column SELECT on every run read 500s.
    Additive + nullable → no backfill:
      * classified_at   — first authoritative LLM classify timestamp (provisional-count gate)
      * credentialed_mode (FIX A) — off|on|auto run-wide credential posture; NULL reads as 'auto',
        so existing runs keep today's have_profile behavior."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_pentest_runs"):
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE grc_pentest_runs ADD COLUMN IF NOT EXISTS classified_at TIMESTAMP"
        ))
        conn.execute(text(
            "ALTER TABLE grc_pentest_runs ADD COLUMN IF NOT EXISTS credentialed_mode VARCHAR(8)"
        ))


def _ensure_pentest_run_asset_columns(engine: Engine) -> None:
    """Additive count columns on grc_pentest_run_assets (FIX D): exploitable_count + armed_count,
    stamped from assess().summary when an asset finishes scanning. GET /runs/{id} and by_type SELECT
    the mapped columns, so on an already-provisioned DB (create_all only makes tables) they MUST exist
    or every run read 500s. Default 0 so existing rows report an honest zero until re-scanned."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_pentest_run_assets"):
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE grc_pentest_run_assets ADD COLUMN IF NOT EXISTS exploitable_count INTEGER DEFAULT 0"
        ))
        conn.execute(text(
            "ALTER TABLE grc_pentest_run_assets ADD COLUMN IF NOT EXISTS armed_count INTEGER DEFAULT 0"
        ))


def _ensure_asset_origin_source(engine: Engine) -> None:
    """Additive column: how an asset was BORN (easm | network_sweep | connect |
    agent | manual). last_seen_source mutates on every sync, so it cannot answer
    "where did this asset come from"; origin_source is stamped at creation and
    never updated."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_it_assets"):
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE grc_it_assets ADD COLUMN IF NOT EXISTS origin_source VARCHAR(30)"
        ))


def _ensure_asset_ephi_environment(engine: Engine) -> None:
    """HIPAA ePHI flag: colleague added a non-nullable bool, but existing asset
    rows hold NULL. Backfill those to false and pin a server default so GET
    /assets cannot 500 on ResponseValidationError. Schema remains Optional."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_it_assets"):
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE grc_it_assets ADD COLUMN IF NOT EXISTS ephi_environment BOOLEAN"
        ))
        conn.execute(text(
            "UPDATE grc_it_assets SET ephi_environment = false WHERE ephi_environment IS NULL"
        ))
        conn.execute(text(
            "ALTER TABLE grc_it_assets ALTER COLUMN ephi_environment SET DEFAULT false"
        ))


def _ensure_asset_dns_aliases(engine: Engine) -> None:
    """Additive column holding other DNS names that resolve to the same host, so
    the host-centric model can carry ftp/www/mail as aliases on one asset row."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_it_assets"):
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE grc_it_assets ADD COLUMN IF NOT EXISTS dns_aliases JSON"
        ))
        # agent >= 1.3.6 / credentialed scan: an in-depth read of every installed program (kept out of list responses)
        conn.execute(text(
            "ALTER TABLE grc_it_assets ADD COLUMN IF NOT EXISTS software_details_json JSON"
        ))


def _ensure_credential_everywhere(engine: Engine) -> None:
    """Saved login: the operator's explicit "try on every device" choice (NULL = saved before the choice existed)."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    if not sa_inspect(engine).has_table("grc_credential_profiles"):
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE grc_credential_profiles ADD COLUMN IF NOT EXISTS try_every_device BOOLEAN"))


def _ensure_hosted_scan_columns(engine: Engine) -> None:
    """Flow 1 two-way-closure counts: vulns_closed / vulns_reopened were added to
    the existing grc_hosted_scan_runs table. create_all only makes tables, so an
    already-provisioned DB needs the columns added or every hosted-scan read
    (which selects the mapped columns) 500s. Additive + nullable → no backfill."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_hosted_scan_runs"):
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE grc_hosted_scan_runs ADD COLUMN IF NOT EXISTS vulns_closed INTEGER"
        ))
        conn.execute(text(
            "ALTER TABLE grc_hosted_scan_runs ADD COLUMN IF NOT EXISTS vulns_reopened INTEGER"
        ))


def _ensure_tenant_risk_weight_columns(engine: Engine) -> None:
    """Additive EASM weight columns on grc_tenant_risk_weights. External assets
    are tunable per-tenant now (hygiene/exploit/exposure/business). create_all
    only makes tables, so an already-provisioned DB needs these or GET/PUT
    /risk-posture/weights 500s selecting the mapped columns. Nullable → no
    backfill; NULL reads as the fixed EASM defaults in risk_posture/service.py."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_tenant_risk_weights"):
        return
    with engine.begin() as conn:
        for col in ("weight_easm_hygiene", "weight_easm_exploit",
                    "weight_easm_exposure", "weight_easm_business"):
            conn.execute(text(
                f"ALTER TABLE grc_tenant_risk_weights ADD COLUMN IF NOT EXISTS {col} NUMERIC(5,2)"
            ))


def _ensure_tenant_profile_columns(engine: Engine) -> None:
    """Company-profile address/website on grc_tenants (Administration > Organization
    shows and saves them). create_all only makes tables, so older DBs need the
    columns or the profile save silently drops them. Nullable, no backfill."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_tenants"):
        return
    have = {c["name"] for c in inspector.get_columns("grc_tenants")}
    if {"address", "website"} <= have:
        return  # skip the ALTER: even a no-op ADD COLUMN takes an ACCESS EXCLUSIVE lock
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE grc_tenants ADD COLUMN IF NOT EXISTS address TEXT"))
        conn.execute(text("ALTER TABLE grc_tenants ADD COLUMN IF NOT EXISTS website VARCHAR(255)"))


def _ensure_scheduled_report_scope(engine: Engine) -> None:
    """Additive nullable `scope` JSON on grc_scheduled_reports: the Report Builder's
    picked assets / asset categories for an inline schedule. NULL = every asset
    (the inventory default), so no backfill."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    if not inspector.has_table("grc_scheduled_reports"):
        return
    if any(c["name"] == "scope" for c in inspector.get_columns("grc_scheduled_reports")):
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE grc_scheduled_reports ADD COLUMN IF NOT EXISTS scope JSON"))


_AI_GATEWAY_COLUMNS = {     # columns added after the gateway tables first shipped on a branch (F18)
    "grc_ai_gateway_keys": [("capture", "BOOLEAN NOT NULL DEFAULT TRUE"), ("max_concurrent", "INTEGER"),
                            ("max_output_tokens", "INTEGER")],
    "grc_ai_gateway_routes": [("max_output_tokens", "INTEGER")],
    "grc_ai_gateway_requests": [("usage_estimated", "BOOLEAN NOT NULL DEFAULT FALSE"), ("finish_reason", "VARCHAR(20)"),
                                ("timings", "JSON"), ("content_deleted_by", "VARCHAR(200)"),
                                ("content_deleted_at", "TIMESTAMP")],
    # LLM evaluations of real usage (ai_evaluations/captured.py)
    "grc_ai_eval_experiments": [("data_source", "VARCHAR(16)"), ("source_filter", "JSON"), ("source_refs", "JSON"),
                                ("items", "JSON")],                       # one-question tests
    "grc_ai_eval_scorers": [("builtin_key", "VARCHAR(40)"), ("enabled", "BOOLEAN NOT NULL DEFAULT TRUE")],
    "grc_ai_eval_results": [("review", "JSON"), ("origin", "JSON")],      # a person's mark; real usage's source
    "grc_ai_approvals": [("block_on_pcs", "BOOLEAN"),                   # "Also block on PCs" (ai_inventory/pc_block.py)
                         ("block_mode", "VARCHAR(16)")],                # "Stop + keep stopped" (pc_block.py, agent 1.5.4)
    "grc_compliance_agents": [("privileged", "BOOLEAN")],                # agent runs as admin/root (software_enforce/)
    "grc_software_actions": [("sig", "TEXT")],                           # agentless actions (software_enforce/agentless.py)
    "grc_software_blocks": [("via", "VARCHAR(16)"), ("target", "TEXT"), ("applied", "JSON")],
    "grc_ai_systems": [("host_ids", "JSON")],                           # the exact PCs and servers a system runs on
}


# The CIS library has no Rocky or CentOS Stream benchmark that can run; the same-major AlmaLinux / RHEL one checks the same settings.
RHEL_REBUILD_BENCHMARKS = (
    ("rockylinux-8", "CIS_ALMALINUX_OS_8_v4.0.0"),
    ("rockylinux-10", "CIS_ALMALINUX_OS_10_v1.0.0"),
    ("centos-8", "CIS_Red_Hat_Enterprise_Linux_8_Benchmark_v4.0.0"),
    ("centos-9", "CIS_Red_Hat_Enterprise_Linux_9_Benchmark_v2.0.0"),
    ("centos-10", "CIS_Red_Hat_Enterprise_Linux_10_Benchmark_v1.0.1"),
)


def _ensure_rhel_rebuild_benchmarks(engine: Engine) -> None:
    """Rocky / CentOS Stream hosts now carry their own name, so they need their own benchmark rows. Only a pattern
    that has no row at all is added: a customer's own choice, also a switched-off one, stays."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        for pattern, benchmark in RHEL_REBUILD_BENCHMARKS:
            conn.execute(text(
                "INSERT INTO grc_benchmark_os_mappings (os_pattern, benchmark_name, priority, is_active, notes, created_at, updated_at) "
                "SELECT CAST(:p AS varchar), CAST(:b AS varchar), 50, true, 'same-major rebuild', now(), now() "
                "WHERE EXISTS (SELECT 1 FROM grc_compliance_plugins WHERE benchmark = :b) "
                "AND NOT EXISTS (SELECT 1 FROM grc_benchmark_os_mappings WHERE lower(os_pattern) = :p)"), {"p": pattern, "b": benchmark})


def _ensure_selection_control_id_width(engine: Engine) -> None:
    """Installs made before the column grew to 512 still have 128: one longer CIS rule key then fails the whole result
    batch. Only widens, so it does nothing on a second start or on a new install."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        width = conn.execute(text(
            "SELECT character_maximum_length FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = 'grc_asset_security_compliance_selections' AND column_name = 'control_id'")).scalar()
        if width is not None and width < 512:
            conn.execute(text("SET LOCAL lock_timeout = '10s'"))
            conn.execute(text("ALTER TABLE grc_asset_security_compliance_selections ALTER COLUMN control_id TYPE VARCHAR(512)"))


def _ensure_ai_gateway_columns(engine: Engine) -> None:
    """Additive columns on the customer AI gateway tables (create_all only makes new tables). PostgreSQL uses
    ADD COLUMN IF NOT EXISTS; other databases (the tests' sqlite) add only the columns the table lacks."""
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(engine)
    pg = engine.dialect.name == "postgresql"
    with engine.begin() as conn:
        for table, cols in _AI_GATEWAY_COLUMNS.items():
            if not inspector.has_table(table):
                continue
            have = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in cols:
                if pg:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {ddl}"))
                elif name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def _ensure_statutory_audit_tables(engine: Engine) -> None:
    """Focused IF NOT EXISTS / checkfirst ensure for statutory-audit tables.

    create_all remains the primary path; this backstops races and orphaned
    types for the grc_audit_observation* family specifically.
    """
    try:
        from .models import (
            AuditObservation,
            AuditObservationActivity,
            AuditObservationControlLink,
            AuditObservationDocumentLink,
            AuditObservationEvidenceLink,
            AuditObservationIssueLink,
            AuditObservationRiskLink,
        )
    except Exception:
        logger.debug("statutory audit models unavailable for ensure", exc_info=True)
        return

    models = (
        AuditObservation,
        AuditObservationEvidenceLink,
        AuditObservationControlLink,
        AuditObservationRiskLink,
        AuditObservationIssueLink,
        AuditObservationDocumentLink,
        AuditObservationActivity,
    )
    try:
        from sqlalchemy import inspect as sa_inspect

        inspector = sa_inspect(engine)
        for model in models:
            table = model.__table__
            if inspector.has_table(table.name):
                continue
            try:
                table.create(bind=engine, checkfirst=True)
            except Exception as te:
                if is_schema_already_exists_error(te):
                    logger.debug(
                        "statutory audit table %s already exists (race)", table.name
                    )
                    continue
                if _drop_orphan_relation_type(engine, table.name):
                    try:
                        table.create(bind=engine, checkfirst=True)
                        continue
                    except Exception as te2:
                        if is_schema_already_exists_error(te2):
                            continue
                        logger.warning(
                            "statutory audit create %s failed after orphan cleanup: %s",
                            table.name,
                            te2,
                        )
                        continue
                logger.warning("statutory audit create %s failed: %s", table.name, te)
        # Additive column for tenants that got the table before `category` existed.
        if engine.dialect.name == "postgresql" and inspector.has_table(
            AuditObservation.__tablename__
        ):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "ALTER TABLE grc_audit_observations "
                        "ADD COLUMN IF NOT EXISTS category VARCHAR(120)"
                    )
                )
    except Exception:
        logger.warning(
            "statutory audit table ensure failed on %s",
            getattr(engine.url, "database", "?"),
            exc_info=True,
        )


@contextmanager
def _tenant_schema_init_lock(engine: Engine, slug: str) -> Iterator[None]:
    """Serialize schema init across uvicorn workers via a PG session advisory lock."""
    if engine.dialect.name != "postgresql":
        yield
        return
    lock_key = f"grc:schema_init:{slug}"
    conn = engine.connect()
    try:
        conn.execute(
            text("SELECT pg_advisory_lock(:c, hashtext(:k))"),
            {"c": _SCHEMA_INIT_LOCK_CLASS, "k": lock_key},
        )
        conn.commit()
        try:
            yield
        finally:
            try:
                conn.execute(
                    text("SELECT pg_advisory_unlock(:c, hashtext(:k))"),
                    {"c": _SCHEMA_INIT_LOCK_CLASS, "k": lock_key},
                )
                conn.commit()
            except Exception:
                logger.debug("advisory unlock failed for slug=%s", slug, exc_info=True)
    finally:
        conn.close()


def _init_tenant_schema(engine: Engine, slug: str) -> None:
    """create_all + column self-heals under a per-tenant advisory lock."""
    with _tenant_schema_init_lock(engine, slug):
        try:
            safe_metadata_create_all(engine, slug=slug)
        except Exception:
            logger.exception("create_all failed for slug=%s", slug)
        try:
            _ensure_statutory_audit_tables(engine)
        except Exception:
            logger.exception("statutory audit schema ensure failed for slug=%s", slug)
        try:
            _ensure_vulnerability_host_identity(engine)
        except Exception:
            logger.exception("vulnerability host_identity ensure failed for slug=%s", slug)
        try:
            _ensure_vulnerability_exploit_class(engine)
        except Exception:
            logger.exception("vulnerability exploit_class ensure failed for slug=%s", slug)
        try:
            _ensure_workflow_columns(engine)
        except Exception:
            logger.exception("workflow columns ensure failed for slug=%s", slug)
        try:
            _ensure_pentest_run_columns(engine)
        except Exception:
            logger.exception("pentest_run column ensure failed for slug=%s", slug)
        try:
            _ensure_pentest_run_asset_columns(engine)
        except Exception:
            logger.exception("pentest_run_asset column ensure failed for slug=%s", slug)
        try:
            _ensure_asset_origin_source(engine)
        except Exception:
            logger.exception("asset origin_source ensure failed for slug=%s", slug)
        try:
            _ensure_asset_dns_aliases(engine)
        except Exception:
            logger.exception("asset dns_aliases ensure failed for slug=%s", slug)
        try:
            _ensure_asset_ephi_environment(engine)
        except Exception:
            logger.exception("asset ephi_environment ensure failed for slug=%s", slug)
        try:
            _ensure_credential_everywhere(engine)
        except Exception:
            logger.exception("credential try_every_device ensure failed for slug=%s", slug)
        try:
            _ensure_hosted_scan_columns(engine)
        except Exception:
            logger.exception("hosted_scan columns ensure failed for slug=%s", slug)
        try:
            _ensure_tenant_risk_weight_columns(engine)
        except Exception:
            logger.exception("tenant_risk_weight EASM columns ensure failed for slug=%s", slug)
        try:
            _ensure_scheduled_report_scope(engine)
        except Exception:
            logger.exception("scheduled_report scope ensure failed for slug=%s", slug)
        try:
            _ensure_tenant_profile_columns(engine)
        except Exception:
            logger.exception("tenant profile columns ensure failed for slug=%s", slug)
        try:
            _ensure_rhel_rebuild_benchmarks(engine)
        except Exception:
            logger.exception("Rocky/CentOS benchmark mapping ensure failed for slug=%s", slug)
        try:
            _ensure_selection_control_id_width(engine)
        except Exception:
            logger.exception("compliance selection control_id width ensure failed for slug=%s", slug)
        try:
            _ensure_ai_gateway_columns(engine)
        except Exception:
            logger.exception("AI gateway columns ensure failed for slug=%s", slug)
        try:
            from .modules.ai_models.service import ensure_caiva_name
            ensure_caiva_name(engine)       # the built-in account's old name -> "CAIVA's own model"
        except Exception:
            logger.exception("AI built-in account rename failed for slug=%s", slug)
        try:
            from .modules.ai_observability.schema import ensure as _ensure_ai_observability_schema
            _ensure_ai_observability_schema(engine)
        except Exception:
            logger.exception("AI observability schema ensure failed for slug=%s", slug)
        try:
            from .modules.ai_keys.schema import ensure as _ensure_ai_keys_schema
            _ensure_ai_keys_schema(engine)
        except Exception:
            logger.exception("AI keys schema ensure failed for slug=%s", slug)
        try:
            from .modules.cis_dashboard.schema import ensure as _ensure_cis_dashboard_schema
            _ensure_cis_dashboard_schema(engine)
        except Exception:
            logger.exception("CIS dashboard schema ensure failed for slug=%s", slug)
        # Ava: compliance schema self-heal removed with the compliance module.
        try:
            from .modules.identity.schema_migrations import (
                _ensure_for_engine as _ensure_identity_for_engine,
            )

            _ensure_identity_for_engine(engine)
        except Exception:
            logger.exception("identity schema self-heal failed for slug=%s", slug)
        try:
            from .modules.advisories.schema import ensure_advisory_columns

            ensure_advisory_columns(engine)
        except Exception:
            logger.exception("advisory schema self-heal failed for slug=%s", slug)
        try:
            from .ai_gateway.capture import ensure_columns as ensure_ai_call_log_columns

            ensure_ai_call_log_columns(engine)
        except Exception:
            logger.exception("AI call log columns ensure failed for slug=%s", slug)


def get_tenant_engine(slug: str) -> Engine:
    validate_slug(slug)
    if slug in _tenant_engines:
        return _tenant_engines[slug]
    with _tenant_cache_lock:
        if slug not in _tenant_engines:
            url = tenant_db_url(slug)
            # Pool sized for the CIS scan-all path. Each parallel scan
            # worker holds a tenant connection for the duration of its
            # WinRM/SSH probe (seconds, sometimes minutes per rule). With
            # the default pool (5 + 10 overflow = 15 max), a 10-worker
            # scan + concurrent UI polls (per-user-summary, auth/me,
            # workflow notifications…) exhausted the pool in seconds and
            # every request started returning 500 with
            # ``QueuePool limit reached, timed out``. The CIS handoff
            # ships ``AVA_SCAN_CONCURRENCY=10`` by default, so we
            # provision 20 + 20 = 40 to keep ~half the pool free for
            # request-serving even during the largest scan. Per-engine
            # is per-tenant, so multi-tenant deployments multiply this
            # by tenant count against Postgres' ``max_connections`` (100
            # by default) — bump pg's setting if you onboard >5 tenants
            # scanning concurrently.
            engine = create_engine(
                url,
                pool_pre_ping=True,
                future=True,
                pool_size=20,
                max_overflow=20,
                pool_timeout=30,       # queue a load peak instead of failing it (the leak this once hid is fixed)
                pool_recycle=3600,     # recycle every hour to avoid stale-connection edge cases
            )
            _tenant_engines[slug] = engine
            _tenant_sessions[slug] = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
            # Registers the asset change-journal listener in every process that
            # opens a tenant DB (API and workers). Local import: it imports models.
            from .services import asset_change_log  # noqa: F401
            # Run any registered idempotent schema self-heals so this engine
            # is safe to use immediately. Local import avoids a circular
            # dependency at module-load time (the migrations module imports
            # from this file). Serialized across workers via PG advisory lock.
            _init_tenant_schema(engine, slug)
        return _tenant_engines[slug]


def get_tenant_session_factory(slug: str) -> sessionmaker:
    if slug not in _tenant_sessions:
        get_tenant_engine(slug)
    return _tenant_sessions[slug]


def dispose_tenant_engine(slug: str) -> None:
    with _tenant_cache_lock:
        engine = _tenant_engines.pop(slug, None)
        _tenant_sessions.pop(slug, None)
    if engine is not None:
        engine.dispose()


def open_tenant_session(slug: str) -> Session:
    """Open a Session for a tenant DB. Caller is responsible for closing it."""
    validate_slug(slug)
    db = get_tenant_session_factory(slug)()
    db.info["tenant_schema"] = slug
    db.info["tenant_slug"] = slug
    return db


def release_after_endpoint(request, db) -> None:
    """End the session's transaction as soon as the endpoint has BUILT its response (FastAPI's function
    exit stack), not after the response is SENT: when the client has gone, sending through the
    BaseHTTPMiddleware chain can block forever, so request-scoped cleanup never runs and the pooled
    connection stays 'idle in transaction' until the pool is exhausted. Rollback (not close) returns the
    connection yet keeps the session usable for a StreamingResponse that queries later."""
    stack = request.scope.get("fastapi_function_astack") if request is not None else None
    if stack is None:
        return

    def _release():
        try:
            db.rollback()
        except Exception as e:  # noqa: BLE001 — never turn a built response into an error
            logger.warning("session release after endpoint failed: %s", e)

    stack.callback(_release)


async def get_tenant_db(request: Request):
    """FastAPI dependency: yields a session bound to the request's tenant DB.

    Resolution order:
      1. `request.state.tenant_slug` set by TenantMiddleware (subdomain or X-Tenant-Slug).
      2. Otherwise raises 400.
    """
    slug: Optional[str] = getattr(request.state, "tenant_slug", None) if request else None
    if not slug:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant context required. Provide X-Tenant-Slug header or access via tenant subdomain.",
        )
    db = open_tenant_session(slug)
    try:
        from .services.ai_usage import bind_tenant
        bind_tenant(slug)  # ensure AI-usage capture can attribute this request's tenant
    except Exception:
        pass
    release_after_endpoint(request, db)
    try:
        yield db
    finally:
        db.close()


# ----- DB provisioning helpers ----------------------------------------------

def _ensure_database(admin_url: str, db_name: str) -> bool:
    """CREATE DATABASE if it doesn't exist. Returns True if created, False if it already existed."""
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT", future=True)
    try:
        with admin_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"),
                {"n": db_name},
            ).scalar()
            if exists:
                return False
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))
            return True
    finally:
        admin_engine.dispose()


def _drop_database(admin_url: str, db_name: str) -> None:
    """Force-drop a database. Used for failed-provisioning cleanup and dev resets."""
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT", future=True)
    try:
        with admin_engine.connect() as conn:
            # Disconnect any sessions still holding the DB.
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :n AND pid <> pg_backend_pid()"
                ),
                {"n": db_name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
    finally:
        admin_engine.dispose()


def ensure_master_database() -> None:
    """Make sure the master DB exists. Called at app startup."""
    master_db_name = MASTER_DATABASE_URL.rsplit("/", 1)[-1]
    created = _ensure_database(POSTGRES_ADMIN_URL, master_db_name)
    if created:
        logger.info("Master database %s created.", master_db_name)


def create_tenant_database(slug: str) -> str:
    """Create a brand-new Postgres database for a tenant. Returns the DB name."""
    db_name = tenant_db_name(slug)
    created = _ensure_database(POSTGRES_ADMIN_URL, db_name)
    if not created:
        raise RuntimeError(f"Tenant database {db_name!r} already exists")
    logger.info("Tenant database %s created for slug=%s", db_name, slug)
    return db_name


def drop_tenant_database(slug: str) -> None:
    """Drop a tenant's database. Used on rollback or admin teardown."""
    dispose_tenant_engine(slug)
    db_name = tenant_db_name(slug)
    _drop_database(POSTGRES_ADMIN_URL, db_name)
    logger.info("Tenant database %s dropped for slug=%s", db_name, slug)


def iter_tenant_sessions(include_inactive: bool = False):
    """Yield (tenant_id, slug, session) for every tenant DB; each session is closed after
    the caller's loop body. A tenant whose DB can't be opened is logged and skipped."""
    from .models import Tenant

    master = MasterSession()
    try:
        q = master.query(Tenant.id, Tenant.slug)
        if not include_inactive:
            q = q.filter(Tenant.is_active.is_(True))
        rows = [(t.id, t.slug) for t in q.all() if t.slug]
    finally:
        master.close()
    for tid, slug in rows:
        try:
            sess = open_tenant_session(slug)
        except Exception:  # noqa: BLE001
            logger.warning("iter_tenant_sessions: cannot open tenant %s", slug, exc_info=True)
            continue
        try:
            yield tid, slug, sess
        finally:
            sess.close()
