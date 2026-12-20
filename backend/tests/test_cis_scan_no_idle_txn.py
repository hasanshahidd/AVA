"""A CIS scan's coordinator must not sit idle-in-transaction while its rule workers run: a schema self-heal ALTER
from another process would queue behind it and every worker's read behind the ALTER (seen on a fresh bank install:
first agentless CIS stuck at 10 "running" rows for good)."""
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset, Tenant
from grc.modules.compliance_plugins.router import _end_read_transaction


def _session():
    engine = create_engine("sqlite://")
    Tenant.__table__.create(engine)
    ITAsset.__table__.create(engine)
    return engine, sessionmaker(bind=engine, future=True)()


def test_the_coordinator_leaves_its_transaction_and_keeps_what_it_loaded():
    engine, db = _session()
    db.add(Tenant(id=1, name="t", slug="t"))
    db.add(ITAsset(id=7, tenant_id=1, name="host-7", asset_type="server", ip_address="10.0.0.7"))
    db.commit()
    asset = db.get(ITAsset, 7)
    assert db.in_transaction()

    _end_read_transaction(db)

    assert not db.in_transaction()
    assert db.expire_on_commit is True   # the session's own setting is back
    sql = []
    event.listen(engine, "before_cursor_execute", lambda *a: sql.append(a[2]))
    assert (asset.name, asset.ip_address) == ("host-7", "10.0.0.7")   # still loaded for the worker threads
    assert sql == [] and not db.in_transaction()


def test_pending_writes_are_kept_not_dropped():
    engine, db = _session()
    db.add(Tenant(id=1, name="t", slug="t"))
    _end_read_transaction(db)
    db.close()
    assert sessionmaker(bind=engine)().get(Tenant, 1) is not None
