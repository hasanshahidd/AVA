"""QA round 4 #4b: a contract's value can't be negative or absurd, its end must be after
its start, and bulk import refuses such rows one by one with a readable message while the
good rows still import. In-memory SQLite with only the tables touched."""
import os
from datetime import datetime

os.environ.setdefault("SESSION_SECRET", "test-hd-r4-contracts")

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, GRCUser, ITAsset, Team, TeamMember
from grc.models._34_workflow_automation_engine_standalone_config_driven import WorkflowNotification
from grc.models._60_helpdesk_native_models import HDCustomer, HDDepartment, HDServiceLevelAgreement
from grc.modules.contracts import importer
from grc.modules.contracts import service as S
from grc.modules.contracts.models import Contract, ContractAsset, ContractDocument

TID = 1


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _r: setattr(c, "isolation_level", None))
    event.listen(engine, "begin", lambda c: c.exec_driver_sql("BEGIN"))
    Base.metadata.create_all(engine, tables=[
        GRCUser.__table__, ITAsset.__table__, Team.__table__, TeamMember.__table__, HDCustomer.__table__,
        HDDepartment.__table__, HDServiceLevelAgreement.__table__, WorkflowNotification.__table__,
        Contract.__table__, ContractAsset.__table__, ContractDocument.__table__,
    ])
    monkeypatch.setattr(S, "_now", lambda: datetime(2026, 11, 25, 12))
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _mk(db, **kw):
    d = dict(reference="MSA-1", title="Core support", kind="supplier", supplier_name="Temenos",
             start_date="2026-01-01", end_date="2028-01-01")
    d.update(kw)
    return S.create_contract(db, TID, d, user="t@x")


@pytest.mark.parametrize("bad,msg", [
    ({"value": -500}, "can't be negative"),
    ({"value": "1e13"}, "too large"),
    ({"value": "nan"}, "must be a number"),
    ({"value": "lots"}, "must be a number"),
    ({"end_date": "2026-01-01"}, "end date must be after the start date"),   # same day
    ({"end_date": "2025-06-01"}, "end date must be after the start date"),
    ({"notice_days": -5}, "Renewal alert"),
])
def test_form_rejects_bad_value_and_dates(db, bad, msg):
    with pytest.raises(ValueError, match=msg):
        _mk(db, **bad)
    assert db.query(Contract).count() == 0


def test_valid_value_saved_and_edit_is_validated_too(db):
    c = _mk(db, value="12,500.50", notice_days=0)
    assert (c.value, c.notice_days) == (12500.5, 0)
    with pytest.raises(ValueError, match="can't be negative"):
        S.update_contract(db, TID, c.id, {"value": -1})


def test_import_rejects_bad_rows_per_row_and_commits_nothing(db):
    csv = ("Contract No,Title,Supplier,Start,End,Value\n"
           "OK-1,Good,Infosys,2026-01-01,2027-01-01,1000\n"
           "NEG-1,Negative,Infosys,2026-01-01,2027-01-01,-500\n"
           "ORD-1,Backwards,Infosys,2027-01-01,2026-01-01,10\n")
    m = {"Contract No": "reference", "Title": "title", "Supplier": "supplier_name",
         "Start": "start_date", "End": "end_date", "Value": "value"}
    res = importer.run(db, TID, csv.encode(), "c.csv", m, commit=True)
    by_ref = {r["reference"]: r for r in res["rows"]}
    assert by_ref["OK-1"]["ok"] and by_ref["OK-1"]["error"] is None
    assert by_ref["NEG-1"]["error"] == "Value can't be negative."
    assert by_ref["ORD-1"]["error"] == "The end date must be after the start date."
    assert (by_ref["NEG-1"]["row"], res["errors"], res["committed"]) == (3, 2, False)
    assert db.query(Contract).count() == 0   # any bad row = nothing committed (fix and re-run)
