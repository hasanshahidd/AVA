"""Release management, ITIL lite (night-e).

A release (grc_hd_release) groups changes that ship together: name, version,
planned window, status, release manager and notes. A change belongs to at most
one release (grc_hd_release_change). The release is READY when it has at least one
change and every linked change is Approved or Scheduled; a Planned release can only
move to In progress or Deployed when it is ready. Releases show on the change
calendar and on each linked change. Gates match the changes API: processes:view to
read, processes:manage to write. Every write is audited.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, HDRelease, HDReleaseChange, HDTicket, get_db
from ...routers.auth_router import require_auth
from . import tickets
from .audit import hd_audit
from .html_sanitize import RICH_MAX, clean_rich  # rte
from .common import iso, require_processes_manage, require_processes_view, tenant_id

router = APIRouter(prefix="/helpdesk/releases", tags=["Help Desk releases (native)"])

STATUSES = ("planned", "in_progress", "deployed", "rolled_back", "cancelled")
READY_STATES = {"approved", "scheduled"}
CLOSED_CHANGE_STATES = {"closed", "cancelled", "rejected"}
_FIELDS = ("name", "version", "planned_start", "planned_end", "status", "release_manager", "notes")


def _naive(d: Optional[datetime]) -> Optional[datetime]:
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d is not None and d.tzinfo else d


# ─── reads ───────────────────────────────────────────────────────────────────
def _get(db: Session, tid: int, rid: int) -> HDRelease:
    r = db.query(HDRelease).filter(HDRelease.id == rid, HDRelease.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="Release not found")
    return r


def _changes(db: Session, tid: int, rid: int) -> List[HDTicket]:
    return (db.query(HDTicket)
            .join(HDReleaseChange, HDReleaseChange.ticket_id == HDTicket.id)
            .filter(HDReleaseChange.tenant_id == tid, HDReleaseChange.release_id == rid, HDTicket.tenant_id == tid)
            .order_by(HDTicket.planned_start.asc(), HDTicket.id.asc()).all())


def readiness(changes: List[HDTicket]) -> dict:
    blocking = [str(c.id) for c in changes if (c.approval_state or "draft") not in READY_STATES]
    return {"ready": bool(changes) and not blocking, "blocking": blocking, "total": len(changes)}


def _row(r: HDRelease, changes: Optional[List[HDTicket]] = None) -> dict:
    out = {"id": r.id, "name": r.name, "version": r.version, "status": r.status,
           "planned_start": iso(r.planned_start), "planned_end": iso(r.planned_end),
           "release_manager": r.release_manager, "notes": r.notes, "created_by": r.created_by,
           "created": iso(r.created_at), "modified": iso(r.updated_at)}
    if changes is not None:
        out["readiness"] = readiness(changes)
    return out


def _change_row(c: HDTicket) -> dict:
    return {"name": str(c.id), "subject": c.subject, "approval_state": c.approval_state or "draft",
            "change_type": c.change_type, "change_risk": c.change_risk,
            "planned_start": iso(c.planned_start), "planned_end": iso(c.planned_end)}


def list_releases(db: Session, tid: int) -> dict:
    # shortcut: one change query per release; batch it if a tenant ever has hundreds of releases.
    rows = db.query(HDRelease).filter(HDRelease.tenant_id == tid).order_by(HDRelease.id.desc()).all()
    return {"releases": [_row(r, _changes(db, tid, r.id)) for r in rows]}


def detail(db: Session, tid: int, rid: int) -> dict:
    r = _get(db, tid, rid)
    changes = _changes(db, tid, rid)
    taken = db.query(HDReleaseChange.ticket_id).filter(HDReleaseChange.tenant_id == tid)
    available = (db.query(HDTicket)
                 .filter(HDTicket.tenant_id == tid, HDTicket.process == "change", ~HDTicket.id.in_(taken))
                 .order_by(HDTicket.id.desc()).limit(500).all())
    return {"release": _row(r, changes), "changes": [_change_row(c) for c in changes],
            "available_changes": [_change_row(c) for c in available
                                  if (c.approval_state or "draft") not in CLOSED_CHANGE_STATES]}


def for_change(db: Session, tid: int, t: HDTicket) -> Optional[dict]:
    """Ticket-detail block: the release a change belongs to, else None."""
    if t.process != "change":
        return None
    link = (db.query(HDReleaseChange)
            .filter(HDReleaseChange.tenant_id == tid, HDReleaseChange.ticket_id == t.id).first())
    if not link:
        return None
    r = _get(db, tid, link.release_id)
    return _row(r, _changes(db, tid, r.id))


def calendar_rows(db: Session, tid: int, start: Optional[datetime], end: Optional[datetime]) -> List[dict]:
    q = db.query(HDRelease).filter(HDRelease.tenant_id == tid, HDRelease.planned_start.isnot(None))
    if end:
        q = q.filter(HDRelease.planned_start < end)
    rows = [r for r in q.all() if not start or (r.planned_end or r.planned_start) >= start]
    return [{k: v for k, v in _row(r, _changes(db, tid, r.id)).items() if k != "notes"}
            for r in sorted(rows, key=lambda x: x.planned_start)]


# ─── writes ──────────────────────────────────────────────────────────────────
class ReleaseIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    version: Optional[str] = Field(None, max_length=40)
    planned_start: Optional[datetime] = None
    planned_end: Optional[datetime] = None
    status: Literal["planned", "in_progress", "deployed", "rolled_back", "cancelled"] = "planned"
    release_manager: Optional[str] = Field(None, max_length=255)
    notes: Optional[str] = Field(None, max_length=RICH_MAX)  # rte: editor HTML


class ChangesBody(BaseModel):
    ticket_ids: List[int] = Field(..., min_length=1, max_length=200)


def _clean(body: ReleaseIn) -> dict:
    d = body.model_dump()
    d["name"] = d["name"].strip()
    if not d["name"]:
        raise HTTPException(status_code=400, detail="Name is required")
    d["version"] = (d["version"] or "").strip() or None
    d["notes"] = clean_rich((d["notes"] or "").strip()) or None  # rte
    mgr = (d["release_manager"] or "").strip().lower() or None
    if mgr and "@" not in mgr:
        raise HTTPException(status_code=400, detail="The release manager must be a user's email")
    d["release_manager"] = mgr
    d["planned_start"], d["planned_end"] = _naive(d["planned_start"]), _naive(d["planned_end"])
    if d["planned_start"] and d["planned_end"] and d["planned_end"] < d["planned_start"]:
        raise HTTPException(status_code=400, detail="The planned window must end after it starts")
    return d


def _check_ready(db: Session, tid: int, r: HDRelease, new_status: str) -> None:
    if (r.status or "planned") == "planned" and new_status in ("in_progress", "deployed"):
        ready = readiness(_changes(db, tid, r.id))
        if not ready["ready"]:
            why = (f"change(s) #{', #'.join(ready['blocking'])} not approved or scheduled" if ready["blocking"]
                   else "it has no changes")
            raise HTTPException(status_code=400, detail=f"This release isn't ready to deploy: {why}.")


def create(db: Session, tid: int, body: ReleaseIn, actor: Optional[str]) -> dict:
    d = _clean(body)
    if d["status"] in ("in_progress", "deployed"):
        raise HTTPException(status_code=400, detail="A new release starts Planned; add its changes first.")
    r = HDRelease(tenant_id=tid, created_by=actor, **d)
    db.add(r)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="release.create", entity="release", entity_id=r.id,
             after={k: d[k] for k in ("status", "release_manager")} | {"has_window": bool(d["planned_start"])})
    db.commit()
    return {"ok": True, "release": _row(r)}


def update(db: Session, tid: int, rid: int, body: ReleaseIn, actor: Optional[str]) -> dict:
    r = _get(db, tid, rid)
    d = _clean(body)
    _check_ready(db, tid, r, d["status"])
    changed = [k for k in _FIELDS if getattr(r, k) != d[k]]
    before = {"status": r.status, "release_manager": r.release_manager}
    for k in _FIELDS:
        setattr(r, k, d[k])
    hd_audit(db, tenant_id=tid, actor_email=actor, action="release.update", entity="release", entity_id=r.id,
             before=before, after={"status": r.status, "release_manager": r.release_manager, "fields": changed})
    db.commit()
    return {"ok": True, "release": _row(r)}


def add_changes(db: Session, tid: int, rid: int, ids: List[int], actor: Optional[str]) -> dict:
    r = _get(db, tid, rid)
    added, skipped = [], []
    for cid in dict.fromkeys(ids):
        c = db.query(HDTicket).filter(HDTicket.id == cid, HDTicket.tenant_id == tid).first()
        link = (db.query(HDReleaseChange)
                .filter(HDReleaseChange.tenant_id == tid, HDReleaseChange.ticket_id == cid).first()) if c else None
        err = ("not found" if c is None
               else "not a change" if c.process != "change"
               else "already in this release" if link and link.release_id == r.id
               else f"already in release #{link.release_id}" if link else None)
        if err:
            skipped.append({"name": str(cid), "error": err})
            continue
        db.add(HDReleaseChange(tenant_id=tid, release_id=r.id, ticket_id=c.id, added_by=actor))
        tickets._activity(db, tid, c, f"added to release #{r.id} {r.name}{f' {r.version}' if r.version else ''}")
        added.append(str(c.id))
    if added:
        hd_audit(db, tenant_id=tid, actor_email=actor, action="release.add_changes", entity="release",
                 entity_id=r.id, after={"changes": added})
    db.commit()
    return {"ok": True, "added": added, "skipped": skipped}


def remove_change(db: Session, tid: int, rid: int, cid: int, actor: Optional[str]) -> dict:
    r = _get(db, tid, rid)
    link = (db.query(HDReleaseChange)
            .filter(HDReleaseChange.tenant_id == tid, HDReleaseChange.release_id == r.id,
                    HDReleaseChange.ticket_id == cid).first())
    if not link:
        raise HTTPException(status_code=404, detail="That change isn't in this release")
    c = db.query(HDTicket).filter(HDTicket.id == cid, HDTicket.tenant_id == tid).first()
    db.delete(link)
    if c:
        tickets._activity(db, tid, c, f"removed from release #{r.id} {r.name}")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="release.remove_change", entity="release",
             entity_id=r.id, after={"change": cid})
    db.commit()
    return {"ok": True}


# ─── HTTP ────────────────────────────────────────────────────────────────────
@router.get("")
def r_list(db: Session = Depends(get_db), _: bool = Depends(require_processes_view)):
    return list_releases(db, tenant_id(db))


@router.post("")
def r_create(body: ReleaseIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
             _: bool = Depends(require_processes_manage)):
    return create(db, tenant_id(db), body, user.email)


@router.get("/{rid}")
def r_detail(rid: int, db: Session = Depends(get_db), _: bool = Depends(require_processes_view)):
    return detail(db, tenant_id(db), rid)


@router.put("/{rid}")
def r_update(rid: int, body: ReleaseIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
             _: bool = Depends(require_processes_manage)):
    return update(db, tenant_id(db), rid, body, user.email)


@router.post("/{rid}/changes")
def r_add_changes(rid: int, body: ChangesBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_processes_manage)):
    return add_changes(db, tenant_id(db), rid, body.ticket_ids, user.email)


@router.delete("/{rid}/changes/{cid}")
def r_remove_change(rid: int, cid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_processes_manage)):
    return remove_change(db, tenant_id(db), rid, cid, user.email)
