"""Shared sqlite session + pentest-writer stubs for the AI inventory tests (not a test module)."""
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, ITAsset, Tenant, Vulnerability, VulnerabilityAssetLink
from grc.modules.ai_inventory.models import AiApproval


def make_db(threaded: bool = False, path: str = ""):
    # threaded: one shared connection usable from TestClient's worker thread (an in-memory DB is per connection)
    # path: a file database, so code that opens its own session gets its own connection (as on Postgres)
    eng = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False}) if path else \
        create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool) if threaded \
        else create_engine("sqlite://")

    # pysqlite's own BEGIN handling breaks SAVEPOINT; let SQLAlchemy emit BEGIN (documented SQLAlchemy recipe)
    @event.listens_for(eng, "connect")
    def _connect(dbapi_conn, _rec):
        dbapi_conn.isolation_level = None
        if path:
            dbapi_conn.execute("PRAGMA journal_mode=WAL")   # a reader never blocks the other session's write

    @event.listens_for(eng, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

    from grc.modules.contracts.models import Contract
    from grc.modules.workflows.models import WfEvent
    ITAsset.__table__.metadata.create_all(eng, tables=[
        ITAsset.__table__, AuditLog.__table__, Vulnerability.__table__, VulnerabilityAssetLink.__table__,
        AiApproval.__table__, Tenant.__table__, WfEvent.__table__, Contract.__table__])
    return sessionmaker(bind=eng, autoflush=False, future=True)()


def stub_pentest(monkeypatch):
    """The finding writer's side calls that need a scan engine / profiles: classification and scan mode."""
    from grc.modules.pentest import service as pt
    monkeypatch.setattr(pt, "_classify_and_store", lambda v: None)
    monkeypatch.setattr(pt, "_scan_mode", lambda db, t, a: "surface")


def host(db, **kw):
    a = ITAsset(tenant_id=1, name=kw.pop("name", "ws01"), host_name=kw.pop("host_name", "ws01"), asset_type="server",
                ip_address=kw.pop("ip_address", "10.0.0.5"), **kw)
    db.add(a)
    db.commit()
    return a


def collect(db, a, items, source="agent", **kw):
    """What a collector does: ingest (no commit), commit its own transaction, then sync findings at top level."""
    from grc.modules.ai_inventory.service import ingest_ai_items, sync_ai_findings
    out = ingest_ai_items(db, a, items, source, **kw)
    db.commit()
    if out["findings_due"]:
        sync_ai_findings(db, a)
    return out
