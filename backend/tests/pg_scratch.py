"""Throwaway Postgres database for tests whose SQL is Postgres-only (jsonb, lateral).

Uses POSTGRES_ADMIN_URL (as grc.db does) or backend/.env. Skips the test when no
server is reachable, so the suite still runs on a laptop without Postgres.
"""
from __future__ import annotations

import contextlib
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker


def _admin_url() -> str:
    if not os.environ.get("POSTGRES_ADMIN_URL"):
        try:
            from dotenv import load_dotenv
            load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
        except Exception:
            pass
    return os.environ.get("POSTGRES_ADMIN_URL", "postgresql://postgres:postgres@localhost:5432/postgres")


@contextlib.contextmanager
def scratch_session(ddl: str = "", full_schema: bool = False):
    """Yield a Session on a fresh database built from `ddl` (or the app's full
    schema when `full_schema`); drop it afterwards."""
    admin_url = _admin_url()
    try:
        admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Postgres not reachable: {exc.__class__.__name__}")
    name = "grc_pytest_" + uuid.uuid4().hex[:10]
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    eng = create_engine(admin_url.rsplit("/", 1)[0] + "/" + name)
    try:
        if full_schema:
            from grc.db import create_all_batched
            create_all_batched(eng)
        with eng.begin() as c:
            for stmt in [s for s in ddl.split(";") if s.strip()]:
                c.execute(text(stmt))
        db = sessionmaker(bind=eng)()
        try:
            yield db
        finally:
            db.close()
    finally:
        eng.dispose()
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


ASSETS_DDL = """
CREATE TABLE grc_it_assets (
  id serial PRIMARY KEY, tenant_id int NOT NULL, name text NOT NULL, host_name text, ip_address text,
  os_family text, os_version text, asset_type text, asset_role text, status text, criticality text,
  internet_facing boolean, detected_software_json json, platform_properties json
)
"""
