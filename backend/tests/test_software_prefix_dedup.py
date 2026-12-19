"""enrich_inventory's prefix dedup is only for one product seen by two layers
(a bare 'postgresql' listening process next to the installed 'postgresql-18').
It must never drop real packages from a dpkg/rpm list: 'apt' next to
'apt-utils' are two packages (agentless lost 34 of 541 on Ubuntu 24.04)."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import CompliancePlugin
from grc.modules.compliance_plugins.services import software_normaliser as sn
from grc.modules.compliance_plugins.services.software_normaliser import enrich_inventory


@pytest.fixture()
def db(monkeypatch):
    # The benchmark lookup is Postgres-only (JSONB) and not what is under test.
    monkeypatch.setattr(sn, "benchmark_for_software_key", lambda db, key: None)
    eng = create_engine("sqlite://")
    CompliancePlugin.__table__.metadata.create_all(eng, tables=[CompliancePlugin.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


@pytest.mark.parametrize("source", ["dpkg", "rpm"])
def test_package_list_keeps_every_package_whose_name_prefixes_another(db, source):
    names = ["apt", "apt-utils", "bash", "bash-completion", "perl", "perl-base",
             "python3", "python3-apt", "systemd", "systemd-timesyncd", "vim", "vim-common",
             "postgresql", "postgresql-16"]
    out = enrich_inventory(db, [{"name": n, "version": "1.0", "source": source} for n in names])
    assert sorted(e["name"] for e in out) == sorted(names)


def test_bare_listening_process_still_folds_into_the_versioned_install(db):
    out = enrich_inventory(db, [
        {"name": "PostgreSQL 18", "version": "18.1", "source": "registry"},
        {"name": "postgres", "version": None, "source": "listening_process"},
    ])
    assert [e["software_key"] for e in out] == ["postgresql-18"]


def test_installed_registry_apps_are_never_folded_into_each_other(db):
    out = enrich_inventory(db, [
        {"name": "Git", "version": "2.45", "source": "registry"},
        {"name": "Git LFS", "version": "3.5", "source": "registry"},
    ])
    assert len(out) == 2
