"""Contracts PO number + PO date (RFP row 29, round-3 reports): saved through the form path,
returned by the list, validated, mapped by the bulk importer and in the import template.
In-memory SQLite with only the tables touched."""
import os
from datetime import datetime

os.environ.setdefault("SESSION_SECRET", "test-hd-contracts-po")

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
from grc.modules.helpdesk_native import itsm_seed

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


def test_po_saved_and_listed(db):
    c = _mk(db, po_number="  PO-2026-0417 ", po_date="2025-12-15")
    assert (c.po_number, c.po_date) == ("PO-2026-0417", datetime(2025, 12, 15))
    row = S.list_contracts(db, TID)[0]
    assert row["po_number"] == "PO-2026-0417" and row["po_date"].startswith("2025-12-15")


def test_po_cleared_and_validated(db):
    c = _mk(db, po_number="PO-1", po_date="2025-12-15")
    S.update_contract(db, TID, c.id, {"po_number": "", "po_date": ""})
    db.refresh(c)
    assert (c.po_number, c.po_date) == (None, None)
    with pytest.raises(ValueError, match="po_number"):
        _mk(db, reference="MSA-2", po_number="P" * 121)
    with pytest.raises(ValueError, match="Invalid date"):
        _mk(db, reference="MSA-3", po_date="not a date")


def test_import_maps_and_saves_po(db):
    csv = ("Contract No,Title,Supplier,PO Number,Purchase order date\n"
           "IMP-1,Imported,Infosys,PO-77,2026-02-01\n")
    a = importer.analyze(csv.encode(), "c.csv")
    assert a["suggested_mapping"]["PO Number"] == "po_number"
    assert a["suggested_mapping"]["Purchase order date"] == "po_date"
    res = importer.run(db, TID, csv.encode(), "c.csv", a["suggested_mapping"], commit=True)
    assert res["committed"], res
    c = db.query(Contract).filter_by(reference="IMP-1").one()
    assert (c.po_number, c.po_date) == ("PO-77", datetime(2026, 2, 1))


def test_import_bad_po_date_is_a_row_error(db):
    csv = "Contract No,Title,Supplier,PO date\nIMP-2,X,Infosys,someday\n"
    m = {"Contract No": "reference", "Title": "title", "Supplier": "supplier_name", "PO date": "po_date"}
    res = importer.run(db, TID, csv.encode(), "c.csv", m, commit=True)
    assert res["errors"] == 1 and "po_date" in res["rows"][0]["error"]


def test_template_and_boot_heal_carry_po():
    tpl = importer.template_csv().splitlines()
    head = tpl[0].split(",")
    assert head[-2:] == ["po_number", "po_date"] and tpl[1].split(",")[-2:] == ["PO-4471", "2025-12-15"]
    cols = dict(itsm_seed._CONTRACT_ALTER_COLUMNS)
    assert cols["po_number"] == "VARCHAR(120)" and cols["po_date"] == "TIMESTAMP"
