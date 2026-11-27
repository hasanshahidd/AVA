"""KMBL RFP (rfp-b) contract features: parent/child tree + cycle guard, inheritance,
owners + contacts, the 90/60/30 expiry windows (each fires once, to accountable AND
responsible owners), bulk import with parents and per-row errors, and the document
repository allowlist. In-memory SQLite with only the tables touched."""
import asyncio
import io
import os
from datetime import datetime

os.environ.setdefault("SESSION_SECRET", "test-hd-contracts-rfp")

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.datastructures import Headers

from grc.models import Base, GRCUser, ITAsset, Team, TeamMember
from grc.models._34_workflow_automation_engine_standalone_config_driven import WorkflowNotification
from grc.models._60_helpdesk_native_models import HDCustomer, HDDepartment, HDServiceLevelAgreement
from grc.modules.contracts import documents, importer
from grc.modules.contracts import service as S
from grc.modules.contracts.models import Contract, ContractAsset, ContractDocument

TID = 1
NOW = datetime(2026, 11, 25, 12, 0, 0)


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    # pysqlite otherwise opens no transaction before a SAVEPOINT, so a released savepoint
    # would autocommit; Postgres needs none of this (SQLAlchemy's documented pysqlite recipe)
    event.listen(engine, "connect", lambda c, _r: setattr(c, "isolation_level", None))
    event.listen(engine, "begin", lambda c: c.exec_driver_sql("BEGIN"))
    Base.metadata.create_all(engine, tables=[
        GRCUser.__table__, ITAsset.__table__, Team.__table__, TeamMember.__table__, HDCustomer.__table__,
        HDDepartment.__table__, HDServiceLevelAgreement.__table__, WorkflowNotification.__table__,
        Contract.__table__, ContractAsset.__table__, ContractDocument.__table__,
    ])
    monkeypatch.setattr(S, "_now", lambda: NOW)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def mk(db, ref, **kw):
    d = dict(reference=ref, title=f"T {ref}", kind="supplier", supplier_name="Temenos",
             start_date="2026-01-01", end_date="2028-01-01")
    d.update(kw)
    return S.create_contract(db, TID, d, user="t@x")


# ── tree ────────────────────────────────────────────────────────────────────

def test_child_gets_addendum_relation_and_unknown_or_foreign_parent_rejected(db):
    m = mk(db, "MSA")
    c = mk(db, "A1", parent_id=m.id)
    assert (c.parent_id, c.relation) == (m.id, "addendum")
    assert mk(db, "R1", parent_id=m.id, relation="renewal").relation == "renewal"
    with pytest.raises(ValueError, match="relation"):
        mk(db, "X1", parent_id=m.id, relation="sidecar")
    with pytest.raises(ValueError, match="Unknown parent"):
        mk(db, "X2", parent_id=9999)
    db.rollback()
    other = Contract(tenant_id=2, reference="OT", title="other tenant", kind="supplier", supplier_name="V",
                     contract_type="support", status="active", notice_days=30, currency="USD", auto_renew=False)
    db.add(other); db.commit()
    with pytest.raises(ValueError, match="Unknown parent"):
        mk(db, "X3", parent_id=other.id)


def test_cycle_prevention(db):
    a = mk(db, "A")
    b = mk(db, "B", parent_id=a.id)
    c = mk(db, "C", parent_id=b.id)
    with pytest.raises(ValueError, match="own parent"):
        S.update_contract(db, TID, a.id, {"parent_id": a.id})
    db.rollback()
    with pytest.raises(ValueError, match="cycle"):
        S.update_contract(db, TID, a.id, {"parent_id": c.id})     # A -> C -> B -> A
    db.rollback()
    assert db.get(Contract, a.id).parent_id is None


def test_child_inherits_blank_party_and_dates_from_parent(db):
    m = mk(db, "MSA", supplier_name="Oracle", start_date="2026-02-01", end_date="2029-01-31")
    c = S.create_contract(db, TID, {"reference": "MSA-A1", "title": "Addendum", "parent_id": m.id})
    assert (c.kind, c.supplier_name) == ("supplier", "Oracle")
    assert (c.start_date, c.end_date) == (m.start_date, m.end_date)
    # what the child sets itself is kept
    c2 = S.create_contract(db, TID, {"reference": "MSA-A2", "title": "A2", "parent_id": m.id,
                                      "end_date": "2027-06-30"})
    assert c2.end_date == datetime(2027, 6, 30) and c2.start_date == m.start_date
    # deleting the master leaves children standalone with their copies
    S.delete_contract(db, TID, m.id)
    c = db.get(Contract, c.id)
    assert (c.parent_id, c.relation, c.supplier_name) == (None, None, "Oracle")


def test_owners_contacts_and_legacy_owner_read(db):
    db.add(GRCUser(id=7, username="u7", email="u7@x.test")); db.commit()
    team = Team(tenant_id=TID, name="Legal"); db.add(team); db.commit()
    c = mk(db, "O1", accountable_type="user", accountable_id=7, responsible_type="team", responsible_id=team.id,
           primary_contact={"name": "Jane", "email": "jane@v.test", "phone": "1", "role": "AM"})
    assert c.owner_user_id == 7                      # legacy column mirrors an accountable user
    assert S.get_contract(db, TID, c.id)["primary_contact"]["name"] == "Jane"
    with pytest.raises(ValueError, match="email"):
        mk(db, "O2", secondary_contact={"email": "nope"})
    with pytest.raises(ValueError, match="Unknown responsible team"):
        mk(db, "O3", responsible_type="team", responsible_id=999)
    db.rollback()
    legacy = mk(db, "O4", owner_user_id=7)          # an old client sending only owner_user_id
    r = S.get_contract(db, TID, legacy.id)
    assert (r["accountable_type"], r["accountable_id"], r["alert_days"]) == ("user", 7, "90,60,30")


# ── expiry windows ──────────────────────────────────────────────────────────

def test_each_window_fires_once_to_accountable_and_responsible(db, monkeypatch):
    db.add_all([GRCUser(id=7, username="acc", email="acc@x.test"), GRCUser(id=8, username="lead", email="l@x.test"),
                GRCUser(id=9, username="mem", email="m@x.test")])
    team = Team(id=3, tenant_id=TID, name="Legal Ops", lead_user_id=8); db.add(team); db.commit()
    db.add(TeamMember(team_id=3, user_id=9)); db.commit()
    dept = HDDepartment(tenant_id=TID, name="Legal", default_team_id=3); db.add(dept); db.commit()
    calls = []
    import grc.modules.helpdesk_native.notify as notify
    monkeypatch.setattr(notify, "notify_users", lambda db, tid, **kw: calls.append(kw) or {"in_app": 1})

    mk(db, "W1", end_date="2027-02-20", accountable_type="user", accountable_id=7,
       responsible_type="department", responsible_id=dept.id)          # 87 days out
    mk(db, "W2", end_date="2027-02-20")                                   # nobody to tell

    def at(y, m, d):
        monkeypatch.setattr(S, "_now", lambda: datetime(y, m, d, 12))
        return S.send_renewal_alerts(db, TID)

    assert at(2026, 11, 25) == 1 and "90-day" in calls[-1]["subject"]
    assert set(calls[-1]["user_ids"]) == {7, 8, 9}                        # accountable + responsible dept team
    assert at(2026, 11, 26) == 0                                          # same window: once
    assert at(2026, 12, 23) == 1 and "60-day" in calls[-1]["subject"]
    assert at(2026, 12, 24) == 0
    assert at(2027, 1, 22) == 1 and "30-day" in calls[-1]["subject"]
    assert at(2027, 1, 23) == 0
    assert len(calls) == 3


def test_late_contract_gets_one_alert_for_nearest_window_and_custom_days(db, monkeypatch):
    db.add(GRCUser(id=7, username="acc", email="acc@x.test")); db.commit()
    calls = []
    import grc.modules.helpdesk_native.notify as notify
    monkeypatch.setattr(notify, "notify_users", lambda db, tid, **kw: calls.append(kw))
    mk(db, "L1", end_date="2026-12-10", accountable_type="user", accountable_id=7)    # 15 days out
    mk(db, "L2", end_date="2027-01-20", accountable_type="user", accountable_id=7, alert_days="45, 14")
    assert S.send_renewal_alerts(db, TID) == 1 and "30-day" in calls[0]["subject"]   # L1 only; L2 at 56d
    assert S.send_renewal_alerts(db, TID) == 0
    with pytest.raises(ValueError, match="alert_days"):
        mk(db, "L3", alert_days="soon")


# ── bulk import ─────────────────────────────────────────────────────────────

CSV = (
    "Contract No,Title,Parent,Supplier,End date,Accountable\n"
    "A1-ADD,Addendum before its master,MSA-9,,,\n"          # child listed first: parent is created first
    "MSA-9,Master services,,Infosys,31/12/2028,acc@x.test\n"
    "BAD-1,,,Wipro,,\n"                                       # no title
    "BAD-2,Orphan,NOPE,,,\n"                                  # unknown parent
    "BAD-3,Bad owner,,Wipro,,ghost@x.test\n"
)
MAP = {"Contract No": "reference", "Title": "title", "Parent": "parent_reference", "Supplier": "supplier_name",
       "End date": "end_date", "Accountable": "accountable"}


def test_import_analyze_suggests_mapping(db):
    a = importer.analyze(CSV.encode(), "c.csv")
    assert a["row_count"] == 5
    assert a["suggested_mapping"]["Contract No"] == "reference"
    assert a["suggested_mapping"]["Parent"] == "parent_reference"
    tpl = importer.template_csv().splitlines()
    assert tpl[0].split(",") == list(importer.FIELDS) and len(tpl) == 3


def test_import_preview_reports_row_errors_and_commits_nothing(db):
    db.add(GRCUser(id=7, username="acc", email="acc@x.test")); db.commit()
    res = importer.run(db, TID, CSV.encode(), "c.csv", MAP, commit=True)
    by = {r["reference"]: r for r in res["rows"]}
    assert by["A1-ADD"]["ok"] and by["MSA-9"]["ok"]
    assert "title" in by["BAD-1"]["error"] and by["BAD-1"]["row"] == 4
    assert "NOPE" in by["BAD-2"]["error"]
    assert "ghost" in by["BAD-3"]["error"]
    assert (res["errors"], res["committed"]) == (3, False)
    assert db.query(Contract).count() == 0                    # all-or-nothing


def test_import_commit_builds_tree_with_inheritance(db):
    db.add(GRCUser(id=7, username="acc", email="acc@x.test")); db.commit()
    mk(db, "OLD-1")                                           # parent already in the register
    good = "\n".join(CSV.splitlines()[:3]) + "\nOLD-1-A,Addendum to saved,OLD-1,,,\n"
    res = importer.run(db, TID, good.encode(), "c.csv", MAP, commit=True)
    assert (res["committed"], res["created"]) == (True, 3)
    m = db.query(Contract).filter_by(reference="MSA-9").one()
    a = db.query(Contract).filter_by(reference="A1-ADD").one()
    assert (a.parent_id, a.relation, a.supplier_name, a.end_date) == (m.id, "addendum", "Infosys", datetime(2028, 12, 31))
    assert m.accountable_type == "user" and m.accountable_id == 7
    assert db.query(Contract).filter_by(reference="OLD-1-A").one().parent_id is not None


def test_import_parent_cycle_in_file_and_missing_required_mapping(db):
    cyc = "Contract No,Title,Parent,Supplier\nP,p,Q,V\nQ,q,P,V\n"
    res = importer.run(db, TID, cyc.encode(), "c.csv", MAP, commit=False)
    assert res["errors"] == 2 and all("cycle" in r["error"] for r in res["rows"])
    with pytest.raises(ValueError, match="Title"):
        importer.run(db, TID, cyc.encode(), "c.csv", {"Contract No": "reference"}, commit=False)


# ── documents ───────────────────────────────────────────────────────────────

def _upload(db, cid, name, ctype, data=b"%PDF-1.4 signed", doc_type="contract"):
    f = UploadFile(file=io.BytesIO(data), filename=name, headers=Headers({"content-type": ctype}))
    user = GRCUser(email="legal@x.test")
    return asyncio.run(documents.upload_document(cid, f, doc_type, db, user))


def test_documents_allowlist_versioning_and_disk_storage(db, monkeypatch, tmp_path):
    monkeypatch.setattr(documents.store, "ATTACH_ROOT", str(tmp_path))
    monkeypatch.setattr(documents, "_tenant", lambda u, d: TID)
    monkeypatch.setattr(documents, "hd_audit", lambda *a, **k: None)
    c = mk(db, "D1")
    for name, ctype in (("evil.exe", "application/octet-stream"), ("page.html", "text/html"),
                        ("ok.pdf", "text/html")):
        with pytest.raises(HTTPException) as e:
            _upload(db, c.id, name, ctype)
        assert e.value.status_code == 415
    with pytest.raises(HTTPException) as e:
        _upload(db, c.id, "big.pdf", "application/pdf", data=b"x" * (documents.store.MAX_SIZE_BYTES + 1))
    assert e.value.status_code == 413
    with pytest.raises(HTTPException) as e:
        _upload(db, c.id, "x.pdf", "application/pdf", doc_type="poem")
    assert e.value.status_code == 400

    v1 = _upload(db, c.id, "../../signed.pdf", "application/pdf")["document"]
    v2 = _upload(db, c.id, "signed-v2.pdf", "application/pdf")["document"]
    ad = _upload(db, c.id, "addendum.docx",
                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document", doc_type="addendum")["document"]
    assert (v1["version"], v2["version"], ad["version"]) == (1, 2, 1)
    assert v1["filename"] == "signed.pdf"                     # path stripped
    row = db.get(ContractDocument, v1["id"])
    assert (tmp_path / str(TID) / row.storage_key).read_bytes() == b"%PDF-1.4 signed"   # bytes on disk, not DB
    with pytest.raises(HTTPException):
        documents.download_document(v1["id"] + 999, db, GRCUser(email="x"))
    S.delete_contract(db, TID, c.id)                          # files go with the contract
    assert not any((tmp_path / str(TID)).iterdir())
