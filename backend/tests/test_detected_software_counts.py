"""The detected-software endpoint counts runnable rules per benchmark in ONE
grouped query; it must match the old per-row count under the same exclusions."""
import pytest
from sqlalchemy import String, cast, create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import CompliancePlugin
from grc.modules.compliance_plugins.services.software_normaliser import runnable_rule_counts


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    CompliancePlugin.__table__.metadata.create_all(eng, tables=[CompliancePlugin.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _rule(db, bench, i, **kw):
    base = dict(tenant_id=None, plugin_key=f"{bench}-{i}", benchmark=bench, rule_id=str(i),
                title="t", runner_type="linux_ssh", enabled=True,
                check_definition={"command": "x", "expect": {"kind": "eq", "value": "1"}})
    base.update(kw)
    db.add(CompliancePlugin(**base))


def _per_row_count(db, tid, bench):
    cdef = cast(CompliancePlugin.check_definition, String)
    return db.query(CompliancePlugin).filter(
        CompliancePlugin.benchmark == bench,
        CompliancePlugin.enabled.is_(True),
        (CompliancePlugin.tenant_id == tid) | (CompliancePlugin.tenant_id.is_(None)),
        CompliancePlugin.runner_type != "manual",
        ~cdef.ilike("%TODO%"),
        ~cdef.ilike('%"kind": "any"%'),
        ~cdef.ilike('%"kind":"any"%'),
    ).count()


def test_grouped_counts_match_per_row_rule_on_two_benchmarks(db):
    for i in range(3):
        _rule(db, "postgresql", i)
    _rule(db, "postgresql", 10, runner_type="manual")
    _rule(db, "postgresql", 11, enabled=False)
    _rule(db, "postgresql", 12, tenant_id=99)                 # another tenant's rule
    _rule(db, "postgresql", 13, tenant_id=7)                  # ours
    _rule(db, "nginx", 0, check_definition={"expect": {"kind": "any"}})
    _rule(db, "nginx", 1, check_definition={"command": "TODO_expected_value"})
    _rule(db, "nginx", 2)
    _rule(db, "redis", 0)                                     # not requested
    db.commit()

    got = runnable_rule_counts(db, 7, {"postgresql", "nginx", None, "absent-benchmark"})

    assert got == {"postgresql": _per_row_count(db, 7, "postgresql"), "nginx": _per_row_count(db, 7, "nginx")}
    assert got == {"postgresql": 4, "nginx": 1}
    assert runnable_rule_counts(db, 7, set()) == {}
