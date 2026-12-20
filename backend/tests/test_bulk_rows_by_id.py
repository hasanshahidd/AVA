"""The bulk enrich / MSRC tasks commit per row; walking the rows must survive that (yield_per's server cursor did not)."""
import pytest
from grc.models import Tenant
from grc.tasks.vulnerabilities import rows_by_id
from tests.pg_scratch import scratch_session


def test_every_row_is_walked_even_when_each_row_commits():
    with scratch_session(full_schema=True) as db:
        db.add_all([Tenant(id=i, name=f"T{i}", slug=f"t{i}", settings={}) for i in range(1, 451)]); db.commit()
        seen = []
        for t in rows_by_id(db, db.query(Tenant).filter(Tenant.id > 0)):
            seen.append(t.id)
            db.commit()   # what enrich_vulnerability / sync_patch_intel do per row
        assert seen == list(range(1, 451))


def test_the_old_server_cursor_breaks_on_a_per_row_commit():
    with scratch_session(full_schema=True) as db:
        db.add_all([Tenant(id=i, name=f"T{i}", slug=f"t{i}", settings={}) for i in range(1, 121)]); db.commit()
        with pytest.raises(Exception, match="named cursor"):
            for _ in db.query(Tenant).yield_per(50):
                db.commit()
