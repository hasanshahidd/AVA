"""Uncredentialed sweep hosts are NOT inventory (owner rule).

Locks the shared `not_uncredentialed` predicate that the Performance dashboard,
Risk Posture rollup, inventory scorecard and /assets/dashboard splat into their
asset queries: a host born from a network sweep that was never connected
(discovery_state != 'managed') drops out; EASM, credentialed, agent-managed and
manual/imported assets all stay. Same derivation as assets_router._scan_mode.
"""
import pytest
from sqlalchemy import and_, create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset
from grc.modules.vuln_management._adhoc_filter import not_uncredentialed
from grc.routers.assets_router import _scan_mode

CASES = [
    # name, origin_source, discovery_state, kept?
    ("sweep-never-connected", "network_sweep", "discovered", False),
    ("sweep-unmanaged", "network_sweep", "unmanaged", False),
    ("sweep-null-state", "network_sweep", None, False),
    ("sweep-then-connected", "network_sweep", "managed", True),
    ("easm-domain", "easm", None, True),
    ("typed-connect", "connect", "managed", True),
    ("manual-import", None, None, True),
]


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.create(eng)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    for name, origin, state, _ in CASES:
        s.add(ITAsset(tenant_id=1, name=name, asset_type="server", origin_source=origin, discovery_state=state))
    s.commit()
    yield s
    s.close()


def test_predicate_keeps_everything_but_uncredentialed_sweep_hosts(db):
    kept = {a.name for a in db.query(ITAsset).filter(*not_uncredentialed()).all()}
    assert kept == {n for n, _, _, keep in CASES if keep}


def test_predicate_negation_is_exactly_the_uncredential_scan_mode(db):
    dropped = db.query(ITAsset).filter(~and_(*not_uncredentialed())).all()
    assert {a.name for a in dropped} == {n for n, _, _, keep in CASES if not keep}
    assert all(_scan_mode(a) == "uncredential" for a in dropped)
    assert all(_scan_mode(a) != "uncredential" for a in db.query(ITAsset).filter(*not_uncredentialed()).all())
