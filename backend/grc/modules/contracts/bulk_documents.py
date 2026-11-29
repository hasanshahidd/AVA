"""Bulk signed-document upload: migrate an existing repository's files (Contracts -> Import).

A ZIP of files plus a mapping to contracts:
  * a manifest CSV with the columns reference, file, kind, uploaded beside the ZIP or put
    at the ZIP's top level as manifest.csv; `file` is the path inside the ZIP (a bare
    file name also matches a file in a folder when only one file has that name);
  * without a manifest, each file's name without its extension is the contract
    reference ("MSA-2024-001.pdf" -> contract MSA-2024-001), kind "contract".
Each file attaches through documents.attach, so it gets exactly what a one-at-a-time
upload gets: the Help Desk store's extension allowlist and 10 MB cap, a random storage
key on disk, a new version per (contract, kind) and an audit row. Files are independent:
one bad file is reported and the rest still attach. A dry run reports the same outcome
and writes nothing.

ZIP safety: a member name is never used as a path (bytes go to a random storage key),
and names that are absolute, carry a drive letter or a ".." part are rejected anyway.
Caps: entries per ZIP, the declared total uncompressed size, and every read is bounded
to the per-file cap, so a member that lies about its size cannot blow up memory.
Password-protected members and nested archives (not on the allowlist) are rejected.

POST /contracts/import/documents            multipart: file (.zip), manifest (.csv, optional), dry_run
GET  /contracts/import/documents/template   the manifest CSV template
"""
from __future__ import annotations

import csv
import io
import mimetypes
import posixpath
import re
import zipfile
from typing import BinaryIO, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.modules.helpdesk_native import attachments as store
from grc.routers.auth_router import require_auth

from . import documents
from .models import Contract

router = APIRouter()

MAX_ZIP_BYTES = 200 * 1024 * 1024          # the upload itself
MAX_FILES = 500                            # entries per ZIP
MAX_TOTAL_BYTES = 1024 * 1024 * 1024       # declared uncompressed total (zip-bomb guard)
MAX_MANIFEST_BYTES = 1024 * 1024
MANIFEST_NAME = "manifest.csv"
_DRIVE = re.compile(r"^[A-Za-z]:")
_JUNK = ("__macosx/", ".ds_store", "thumbs.db")


def manifest_template() -> str:
    return ("reference,file,kind\n"
            "MSA-2024-001,MSA-2024-001 signed.pdf,contract\n"
            "MSA-2024-001,addenda/MSA-2024-001 addendum 1.pdf,addendum\n")


def _norm(name: str) -> str:
    return re.sub(r"^(\./)+", "", name.replace("\\", "/").strip()).lower() if name else ""


def _unsafe(name: str) -> bool:
    n = name.replace("\\", "/")
    return (not n or n.startswith("/") or bool(_DRIVE.match(n)) or "\x00" in n
            or ".." in n.split("/"))


def _junk(name: str) -> bool:
    n = _norm(name)
    base = posixpath.basename(n)
    return n.startswith(_JUNK[0]) or base in _JUNK[1:] or base.startswith("._")


def read_manifest(data: bytes) -> Dict[str, Tuple[str, str, int]]:
    """{normalised file path: (reference, kind, csv line)}. Raises ValueError for the whole
    manifest (bad header, bad kind, duplicates, too many rows) with the line to fix."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("The manifest must be a UTF-8 CSV file.")
    reader = csv.DictReader(io.StringIO(text))
    cols = {(c or "").strip().lower(): c for c in (reader.fieldnames or [])}
    if "reference" not in cols or "file" not in cols:
        raise ValueError("The manifest needs the columns reference, file and kind (kind is optional).")
    out: Dict[str, Tuple[str, str, int]] = {}
    for line, row in enumerate(reader, start=2):
        ref = (row.get(cols["reference"]) or "").strip()
        path = _norm(row.get(cols["file"]) or "")
        kind = (row.get(cols.get("kind", "")) or "contract").strip().lower() or "contract"
        if not ref and not path:
            continue
        if not ref or not path:
            raise ValueError(f"Manifest line {line}: both reference and file are needed.")
        if kind not in documents.DOC_TYPES:
            raise ValueError(f"Manifest line {line}: kind must be one of {', '.join(documents.DOC_TYPES)}.")
        if path in out:
            raise ValueError(f"Manifest line {line}: {row.get(cols['file'])} is listed twice.")
        if len(out) >= MAX_FILES:
            raise ValueError(f"The manifest has more than {MAX_FILES} rows; split the upload.")
        out[path] = (ref, kind, line)
    if not out:
        raise ValueError("The manifest has no rows.")
    return out


def _lookup(manifest: Dict[str, Tuple[str, str, int]], name: str, basenames: Dict[str, int]):
    """The manifest row for a ZIP member: its full path, else a bare file name in the
    manifest that matches exactly one member's base name."""
    full = _norm(name)
    if full in manifest:
        return full
    base = posixpath.basename(full)
    return base if base in manifest and basenames.get(base) == 1 else None


def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    with zf.open(info) as fh:
        return fh.read(store.MAX_SIZE_BYTES + 1)   # bounded: never trusts the header's size


def run(db: Session, tid: int, zip_file: BinaryIO, manifest_bytes: Optional[bytes], actor: Optional[str],
        dry_run: bool = False) -> dict:
    try:
        zf = zipfile.ZipFile(zip_file)
    except (zipfile.BadZipFile, OSError):
        raise ValueError("That file is not a readable ZIP archive.")
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir() and not _junk(i.filename)]
        if not manifest_bytes:
            m = next((i for i in infos if _norm(i.filename) == MANIFEST_NAME), None)
            if m is not None:
                if m.file_size > MAX_MANIFEST_BYTES:
                    raise ValueError("manifest.csv is larger than 1 MB.")
                manifest_bytes = _read_member(zf, m)
                infos = [i for i in infos if i is not m]
        if not infos:
            raise ValueError("The ZIP has no files in it.")
        if len(infos) > MAX_FILES:
            raise ValueError(f"The ZIP has {len(infos)} files; the limit is {MAX_FILES} per upload. Split it into "
                             "smaller ZIPs.")
        if sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
            raise ValueError(f"The files in the ZIP add up to more than {MAX_TOTAL_BYTES // (1024 ** 3)} GB "
                             "uncompressed. Split it into smaller ZIPs.")
        manifest = read_manifest(manifest_bytes) if manifest_bytes else None
        return _attach_all(db, tid, zf, infos, manifest, actor, dry_run)


def _attach_all(db: Session, tid: int, zf: zipfile.ZipFile, infos: List[zipfile.ZipInfo],
                manifest: Optional[Dict[str, Tuple[str, str, int]]], actor: Optional[str], dry_run: bool) -> dict:
    refs = {r.strip().lower(): (cid, r) for cid, r in
            db.query(Contract.id, Contract.reference).filter(Contract.tenant_id == tid)}
    basenames: Dict[str, int] = {}
    for i in infos:
        b = posixpath.basename(_norm(i.filename))
        basenames[b] = basenames.get(b, 0) + 1
    used, results, keys = set(), [], []
    read_total = 0
    try:
        for info in infos:
            res = _one(db, tid, zf, info, manifest, basenames, refs, used, actor, dry_run, read_total)
            read_total += res.pop("_bytes", 0)
            if res.get("_stored"):
                keys.append(res.pop("_stored"))
            results.append(res)
        for path, (ref, kind, line) in (manifest or {}).items():
            if path not in used:
                results.append({"file": path, "reference": ref, "kind": kind, "status": "rejected",
                                "reason": f"Listed on manifest line {line} but not found in the ZIP."})
        counts = {k: sum(1 for r in results if r["status"] == k)
                  for k in ("attached", "ready", "no_contract", "rejected", "skipped")}
        if not dry_run:
            documents.hd_audit(db, tenant_id=tid, actor_email=actor, action="contract.document.bulk_upload",
                               entity="contract", entity_id=None,
                               after={"attached": counts["attached"], "files": len(infos)})
            db.commit()
    except Exception:
        db.rollback()
        documents.remove_files(tid, keys)   # no orphan files when the batch fails
        raise
    return {"dry_run": dry_run, "mode": "manifest" if manifest else "filename", **counts, "files": results}


def _one(db, tid, zf, info, manifest, basenames, refs, used, actor, dry_run, read_total) -> dict:
    name = info.filename
    display = store._safe_filename(posixpath.basename(name.replace("\\", "/")))
    out = {"file": name[:300], "reference": None, "kind": None, "status": "rejected", "reason": None}
    if _unsafe(name):
        return {**out, "reason": "Unsafe file path in the ZIP (absolute or contains '..'); not read."}
    if manifest is not None:
        key = _lookup(manifest, name, basenames)
        if key is None:
            return {**out, "status": "skipped", "reason": "Not listed in the manifest."}
        used.add(key)
        ref, kind, _line = manifest[key]
    else:
        ref, kind = posixpath.splitext(display)[0].strip(), "contract"
    out.update(reference=ref, kind=kind)
    hit = refs.get(ref.lower())
    if hit is None:
        return {**out, "status": "no_contract", "reason": f"No contract with the reference {ref}."}
    out.update(reference=hit[1], contract_id=hit[0])
    try:
        store._validate_file(display, "")
    except HTTPException as exc:
        return {**out, "reason": exc.detail}
    if info.flag_bits & 0x1:
        return {**out, "reason": "Password-protected file; add it without a password."}
    if info.file_size > store.MAX_SIZE_BYTES:
        return {**out, "reason": f"Larger than the {store.MAX_SIZE_BYTES // (1024 * 1024)} MB limit."}
    try:
        data = _read_member(zf, info)
    except (zipfile.BadZipFile, NotImplementedError, OSError, RuntimeError):
        return {**out, "reason": "Could not read this file from the ZIP (damaged or unsupported compression)."}
    if len(data) > store.MAX_SIZE_BYTES:
        return {**out, "reason": f"Larger than the {store.MAX_SIZE_BYTES // (1024 * 1024)} MB limit.", "_bytes": len(data)}
    if not data:
        return {**out, "reason": "Empty file."}
    if read_total + len(data) > MAX_TOTAL_BYTES:
        return {**out, "reason": "The upload's total size limit was reached; upload the rest in another ZIP."}
    if dry_run:
        return {**out, "status": "ready", "reason": None, "_bytes": len(data)}
    key, size, fname = store.save_bytes(tid, display, data)
    ctype = mimetypes.guess_type(fname)[0]
    try:
        documents.attach(db, tid, hit[0], kind, key, size, fname, ctype, actor)
    except Exception:
        documents.remove_files(tid, [key])
        raise
    return {**out, "status": "attached", "reason": None, "_bytes": size, "_stored": key}


# ── endpoints ───────────────────────────────────────────────────────────────

@router.get("/import/documents/template", dependencies=[Depends(documents._can_manage)])
def documents_manifest_template():
    return Response(manifest_template(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="contract-documents-manifest.csv"'})


@router.post("/import/documents", dependencies=[Depends(documents._can_manage)])
async def bulk_upload_documents(file: UploadFile = File(...), manifest: Optional[UploadFile] = File(None),
                                dry_run: bool = Form(False), db: Session = Depends(get_db),
                                user: GRCUser = Depends(require_auth)):
    tid = documents._tenant(user, db)
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Choose a .zip file of the signed documents.")
    fh = file.file
    fh.seek(0, 2)
    size = fh.tell()
    fh.seek(0)
    if size > MAX_ZIP_BYTES:
        raise HTTPException(status_code=413, detail=f"The ZIP is larger than {MAX_ZIP_BYTES // (1024 * 1024)} MB. "
                                                    "Split it into smaller ZIPs.")
    if not size:
        raise HTTPException(status_code=400, detail="The ZIP is empty.")
    mbytes = None
    if manifest is not None and manifest.filename:
        if not manifest.filename.lower().endswith(".csv"):
            raise HTTPException(status_code=400, detail="The manifest must be a .csv file.")
        mbytes = await manifest.read(MAX_MANIFEST_BYTES + 1)
        if len(mbytes) > MAX_MANIFEST_BYTES:
            raise HTTPException(status_code=413, detail="The manifest is larger than 1 MB.")
        if not mbytes.strip():
            raise HTTPException(status_code=400, detail="The manifest is empty.")
    try:
        return run(db, tid, fh, mbytes, user.email, dry_run=dry_run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
