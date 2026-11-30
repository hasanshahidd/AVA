"""Contracts -> Import -> signed documents: a ZIP mapped by file name or manifest, attached
through the normal document repository, with zip-slip / zip-bomb / type guards."""
import io
import os
import zipfile

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base
from grc.models._60_helpdesk_native_models import HDCustomer, HDDepartment, HDServiceLevelAgreement
from grc.modules.contracts import bulk_documents as B
from grc.modules.contracts import documents
from grc.modules.contracts.models import Contract, ContractDocument

TID = 1
PDF = b"%PDF-1.7 signed"


@pytest.fixture()
def db(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[HDCustomer.__table__, HDDepartment.__table__,
                                             HDServiceLevelAgreement.__table__, Contract.__table__,
                                             ContractDocument.__table__])
    monkeypatch.setattr(documents.store, "ATTACH_ROOT", str(tmp_path))
    s = sessionmaker(bind=engine)()
    s.audits = []
    monkeypatch.setattr(documents, "hd_audit", lambda _db, **kw: s.audits.append(kw))
    for ref in ("MSA-1", "SLA-7"):
        s.add(Contract(tenant_id=TID, reference=ref, title=ref))
    s.add(Contract(tenant_id=2, reference="OTHER-1", title="another tenant's"))
    s.commit()
    s.tmp = tmp_path
    yield s
    s.close()


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    buf.seek(0)
    return buf


def by_file(res):
    return {r["file"]: r for r in res["files"]}


def stored_files(db):
    d = os.path.join(str(db.tmp), str(TID))
    return os.listdir(d) if os.path.isdir(d) else []


def test_filename_mode_attaches_and_reports_each_file(db):
    z = make_zip({"MSA-1.pdf": PDF, "folder/sla-7.docx": b"PK-docx", "NOPE-9.pdf": PDF, "OTHER-1.pdf": PDF,
                  "MSA-1.exe": b"MZ", "empty/MSA-1.txt": b"", "__MACOSX/._MSA-1.pdf": b"junk"})
    res = B.run(db, TID, z, None, "admin@bank.local")
    r = by_file(res)
    assert res["mode"] == "filename" and (res["attached"], res["no_contract"], res["rejected"]) == (2, 2, 2)
    assert r["MSA-1.pdf"]["status"] == "attached" and r["folder/sla-7.docx"]["reference"] == "SLA-7"
    assert r["OTHER-1.pdf"]["status"] == "no_contract"              # another tenant's contract is invisible
    assert "not allowed" in r["MSA-1.exe"]["reason"] and r["empty/MSA-1.txt"]["reason"] == "Empty file."
    assert "__MACOSX/._MSA-1.pdf" not in r
    docs = db.query(ContractDocument).order_by(ContractDocument.id).all()
    assert [(d.filename, d.doc_type, d.version) for d in docs] == [("MSA-1.pdf", "contract", 1),
                                                                    ("sla-7.docx", "contract", 1)]
    assert docs[0].content_type == "application/pdf" and docs[0].uploaded_by == "admin@bank.local"
    assert len(stored_files(db)) == 2 and all(len(k) == 32 for k in stored_files(db))   # random keys, not names
    actions = [a["action"] for a in db.audits]
    assert actions.count("contract.document.upload") == 2 and actions[-1] == "contract.document.bulk_upload"


def test_manifest_maps_files_kinds_and_versions(db):
    manifest = ("Reference,File,Kind\n"
                "MSA-1,signed/master.pdf,contract\n"
                "MSA-1,addendum 1.pdf,addendum\n"
                "MSA-1,addendum 2.pdf,addendum\n"
                "SLA-7,missing.pdf,other\n"
                "GONE-1,orphan.pdf,contract\n").encode("utf-8-sig")
    z = make_zip({"signed/master.pdf": PDF, "repo/addendum 1.pdf": PDF, "addendum 2.pdf": PDF,
                  "orphan.pdf": PDF, "unlisted.pdf": PDF})
    res = B.run(db, TID, z, manifest, "admin@bank.local")
    r = by_file(res)
    assert res["mode"] == "manifest" and res["attached"] == 3
    assert r["unlisted.pdf"]["status"] == "skipped" and r["orphan.pdf"]["status"] == "no_contract"
    assert r["missing.pdf"]["status"] == "rejected" and "not found in the ZIP" in r["missing.pdf"]["reason"]
    add = (db.query(ContractDocument).filter_by(doc_type="addendum").order_by(ContractDocument.version).all())
    assert [d.version for d in add] == [1, 2]


def test_manifest_inside_the_zip_and_bad_manifest(db):
    z = make_zip({"manifest.csv": b"reference,file\nSLA-7,x.pdf\n", "x.pdf": PDF})
    res = B.run(db, TID, z, None, "a")
    assert res["mode"] == "manifest" and res["attached"] == 1 and "manifest.csv" not in by_file(res)
    with pytest.raises(ValueError, match="kind must be one of"):
        B.run(db, TID, make_zip({"x.pdf": PDF}), b"reference,file,kind\nSLA-7,x.pdf,secret\n", "a")
    with pytest.raises(ValueError, match="needs the columns"):
        B.run(db, TID, make_zip({"x.pdf": PDF}), b"ref,name\nSLA-7,x.pdf\n", "a")


def test_dry_run_writes_nothing(db):
    res = B.run(db, TID, make_zip({"MSA-1.pdf": PDF}), None, "a", dry_run=True)
    assert res["ready"] == 1 and res["attached"] == 0
    assert db.query(ContractDocument).count() == 0 and not stored_files(db) and not db.audits


def test_zip_slip_names_are_rejected_unread(db):
    z = make_zip({"../../etc/MSA-1.pdf": PDF, "/abs/MSA-1.pdf": PDF, "C:/win/MSA-1.pdf": PDF,
                  "ok/../MSA-1.pdf": PDF})
    res = B.run(db, TID, z, None, "a")
    assert res["rejected"] == 4 and res["attached"] == 0
    assert all("Unsafe file path" in f["reason"] for f in res["files"])
    assert db.query(ContractDocument).count() == 0 and not stored_files(db)


def test_zip_bomb_and_count_caps(db, monkeypatch):
    big = b"\0" * (documents.store.MAX_SIZE_BYTES + 10)        # compresses to almost nothing
    res = B.run(db, TID, make_zip({"MSA-1.pdf": big}), None, "a")
    assert res["rejected"] == 1 and "limit" in res["files"][0]["reason"]
    monkeypatch.setattr(B, "MAX_TOTAL_BYTES", 30)
    with pytest.raises(ValueError, match="uncompressed"):
        B.run(db, TID, make_zip({"MSA-1.pdf": PDF, "SLA-7.pdf": PDF * 3}), None, "a")
    monkeypatch.setattr(B, "MAX_FILES", 2)
    with pytest.raises(ValueError, match="limit is 2"):
        B.run(db, TID, make_zip({"a.pdf": PDF, "b.pdf": PDF, "c.pdf": PDF}), None, "a")


def test_not_a_zip_and_empty_zip(db):
    with pytest.raises(ValueError, match="not a readable ZIP"):
        B.run(db, TID, io.BytesIO(b"plain text"), None, "a")
    with pytest.raises(ValueError, match="no files"):
        B.run(db, TID, make_zip({}), None, "a")


def test_failed_commit_leaves_no_orphan_files(db, monkeypatch):
    monkeypatch.setattr(db, "commit", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    with pytest.raises(RuntimeError):
        B.run(db, TID, make_zip({"MSA-1.pdf": PDF, "SLA-7.pdf": PDF}), None, "a")
    assert not stored_files(db)
