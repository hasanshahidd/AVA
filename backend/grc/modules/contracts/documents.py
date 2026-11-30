"""Contract document repository: the signed contract, its addenda and other papers.

Reuses the Help Desk attachment store and its checks as-is (helpdesk_native.attachments):
the same extension + content-type allowlist, the 10 MB cap, a random 32-hex storage_key
as the on-disk name under the tenant's own directory, and a sanitized display filename.
Only metadata is in the DB (grc_contract_documents). Each upload is a new version per
(contract, doc_type); nothing is overwritten.

GET    /contracts/{id}/documents                list (newest version first)
POST   /contracts/{id}/documents                upload (multipart: file, doc_type)
GET    /contracts/documents/{doc_id}/download   stream one file
DELETE /contracts/{id}/documents/{doc_id}       remove a wrong upload
"""
from __future__ import annotations

import logging
import os
from typing import Iterable, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.modules.helpdesk_native import attachments as store
from grc.modules.helpdesk_native.audit import hd_audit
from grc.routers.auth_router import get_user_primary_tenant, require_auth, require_tenant_permission

from .models import Contract, ContractDocument

logger = logging.getLogger(__name__)
router = APIRouter()

DOC_TYPES = ("contract", "addendum", "other")
_can_view = require_tenant_permission("helpdesk:tickets:view")
_can_manage = require_tenant_permission("helpdesk:settings:manage")


def _tenant(user: GRCUser, db: Session) -> int:
    tid = get_user_primary_tenant(user, db)
    if not tid:
        raise HTTPException(status_code=400, detail="User is not assigned to any tenant.")
    return tid


def _contract(db: Session, tid: int, cid: int) -> Contract:
    c = db.query(Contract).filter(Contract.id == cid, Contract.tenant_id == tid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Contract not found.")
    return c


def _path(tid: int, key: Optional[str]) -> Optional[str]:
    if not key or not store._STORAGE_KEY_RE.match(key):
        return None
    return os.path.join(store._storage_dir(tid), key)


def remove_files(tid: int, keys: Iterable[str]) -> None:
    for k in keys:
        p = _path(tid, k)
        try:
            if p and os.path.isfile(p):
                os.remove(p)
        except OSError:
            logger.warning("contracts: could not remove document file %s", k, exc_info=True)


def _doc(d: ContractDocument) -> dict:
    return {"id": d.id, "doc_type": d.doc_type, "version": d.version, "filename": d.filename,
            "content_type": d.content_type, "size_bytes": d.size_bytes, "uploaded_by": d.uploaded_by,
            "created_at": d.created_at.isoformat() if d.created_at else None}


def attach(db: Session, tid: int, contract_id: int, doc_type: str, key: str, size: int, name: str,
           content_type: Optional[str], actor: Optional[str]) -> ContractDocument:
    """The next version of (contract, doc_type) for a file already in the store; audited, not committed."""
    version = 1 + (db.query(func.max(ContractDocument.version))
                   .filter(ContractDocument.tenant_id == tid, ContractDocument.contract_id == contract_id,
                           ContractDocument.doc_type == doc_type).scalar() or 0)
    row = ContractDocument(tenant_id=tid, contract_id=contract_id, doc_type=doc_type, version=version,
                           filename=name, content_type=content_type or None, size_bytes=size,
                           storage_key=key, uploaded_by=actor)
    db.add(row)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="contract.document.upload",
             entity="contract", entity_id=contract_id,
             after={"document_id": row.id, "doc_type": doc_type, "version": version})
    return row


@router.get("/{contract_id}/documents", dependencies=[Depends(_can_view)])
def list_documents(contract_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(user, db)
    _contract(db, tid, contract_id)
    rows = (db.query(ContractDocument)
            .filter(ContractDocument.tenant_id == tid, ContractDocument.contract_id == contract_id)
            .order_by(ContractDocument.doc_type, ContractDocument.version.desc()).all())
    return {"documents": [_doc(d) for d in rows], "allowed": sorted(store.ALLOWED_EXTS),
            "max_mb": store.MAX_SIZE_BYTES // (1024 * 1024)}


@router.post("/{contract_id}/documents", dependencies=[Depends(_can_manage)])
async def upload_document(contract_id: int, file: UploadFile = File(...), doc_type: str = Form("contract"),
                          db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(user, db)
    _contract(db, tid, contract_id)
    doc_type = (doc_type or "").strip().lower()
    if doc_type not in DOC_TYPES:
        raise HTTPException(status_code=400, detail=f"doc_type must be one of {', '.join(DOC_TYPES)}.")
    key, size, name = await store.write_upload(tid, file)   # 415 / 413 / 400 before any row
    try:
        row = attach(db, tid, contract_id, doc_type, key, size, name, file.content_type, user.email)
        db.commit()
    except Exception:
        db.rollback()
        remove_files(tid, [key])   # no orphan file when the row failed
        raise
    return {"ok": True, "document": _doc(row)}


@router.get("/documents/{doc_id}/download", dependencies=[Depends(_can_view)])
def download_document(doc_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(user, db)
    d = db.query(ContractDocument).filter(ContractDocument.id == doc_id, ContractDocument.tenant_id == tid).first()
    p = _path(tid, d.storage_key) if d else None
    if not p or not os.path.isfile(p):
        raise HTTPException(status_code=404, detail="Document not found.")
    return FileResponse(path=p, media_type=d.content_type or "application/octet-stream",
                        filename=store._safe_filename(d.filename))


@router.delete("/{contract_id}/documents/{doc_id}", dependencies=[Depends(_can_manage)])
def delete_document(contract_id: int, doc_id: int, db: Session = Depends(get_db),
                    user: GRCUser = Depends(require_auth)):
    tid = _tenant(user, db)
    d = (db.query(ContractDocument)
         .filter(ContractDocument.id == doc_id, ContractDocument.tenant_id == tid,
                 ContractDocument.contract_id == contract_id).first())
    if not d:
        raise HTTPException(status_code=404, detail="Document not found.")
    key = d.storage_key
    db.delete(d)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="contract.document.delete",
             entity="contract", entity_id=contract_id, before={"document_id": doc_id, "version": d.version})
    db.commit()
    remove_files(tid, [key])
    return {"ok": True}
