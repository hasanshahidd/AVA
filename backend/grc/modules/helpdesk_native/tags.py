"""Tags — native conversion of Frappe `helpdesk/api/tags.py`.

Frappe tagged docs through core `Tag` (a shared master, claimed for the app via
`app="helpdesk"` + a colour) and core `Tag Link` (the doc↔tag join), with the
labels also cached on the doc's comma-separated `_user_tags` column. The native
engine replaces both with real tables: `HDTag` (tenant-scoped master, unique name
per tenant) and `HDTicketTag` (the join). `_user_tags` disappears — the join rows
ARE the source of truth — so the comma guard Frappe needed (a comma would split
`_user_tags`) is dropped; a join column has no such hazard. See GAP note below.

Source fns converted:
  * `update_tags`   -> update_tags()   (batch add/remove + activity log)
  * `apply_tag`     -> apply_tag()     (claim-or-create the master w/ colour, link)
  * `parse_tags`    -> parse_tags()    (comma string -> labels; kept 1:1)
  * core add_tag/remove_tag -> HDTicketTag insert/delete
  * `log_tag_activity` -> _log_tag_activity() (one HDTicketActivity row per batch)
Also exposes `serialize_ticket_tags()` (ticket detail) and `tag_map()` (ticket list)
(common.ticket_row has no tag field, so these fill it in).

Tenant scope: HDTag carries tenant_id; HDTicketTag is scoped through its ticket,
which is resolved WITH the tenant filter first (an out-of-tenant id -> 404, never
touches another tenant's rows). Mutations return {"ok": true}; reads never 4xx.
"""
from __future__ import annotations


import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, HDTag, HDTicket, HDTicketActivity, HDTicketTag, get_db
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .common import iso, require_edit, require_settings_manage, require_view, tenant_id

router = APIRouter()
logger = logging.getLogger(__name__)

# The chip palette the UI renders (Frappe tag colours); anything else falls back to Gray.
TAG_COLORS = ("Gray", "Blue", "Green", "Red", "Orange", "Yellow", "Purple", "Pink", "Cyan")
MAX_TAG_LEN = 140  # HDTag.name is String(140)


class TagUpdate(BaseModel):
    added: Optional[list[dict]] = Field(None, max_length=50)   # [{"name": ..., "color": ...}]
    removed: Optional[list[str]] = Field(None, max_length=50)  # ["Tag1", "Tag2"]


class TagEdit(BaseModel):
    name: Optional[str] = Field(None, max_length=MAX_TAG_LEN)
    color: Optional[str] = None


def _check_label(label) -> str:
    """Trust boundary for a tag label: a non-empty string that fits the column."""
    if not isinstance(label, str) or not label.strip():
        raise HTTPException(status_code=400, detail="tag name is required")
    label = label.strip()
    if len(label) > MAX_TAG_LEN:
        raise HTTPException(status_code=400, detail=f"tag name must be at most {MAX_TAG_LEN} characters")
    return label


def parse_tags(user_tags: Optional[str]) -> list[str]:
    """Frappe `parse_tags`: comma-separated `_user_tags` -> label list. Kept for
    callers importing a legacy `_user_tags` string; the native store is the join."""
    return [label.strip() for label in (user_tags or "").split(",") if label.strip()]


def _ticket(db: Session, tid: int, name: str) -> Optional[HDTicket]:
    """Tenant-scoped ticket fetch by contract `name` (integer PK as string)."""
    try:
        pk = int(name)
    except (TypeError, ValueError):
        return None
    return db.query(HDTicket).filter(HDTicket.id == pk, HDTicket.tenant_id == tid).first()


def _claim_tag(db: Session, tid: int, label: str, color: str) -> Optional[HDTag]:
    """Frappe `apply_tag`'s master half: create the tenant's tag master if absent
    (with colour), or fill a colour it is missing; an existing coloured tag keeps
    its colour."""
    label = (label or "").strip()
    if not label:
        return None
    color = color if color in TAG_COLORS else "Gray"
    tag = db.query(HDTag).filter(HDTag.tenant_id == tid, HDTag.name == label).first()
    if tag is None:
        tag = HDTag(tenant_id=tid, name=label, color=color)
        db.add(tag)
        db.flush()
    elif not tag.color:
        tag.color = color
    return tag


def apply_tag(db: Session, tid: int, ticket_id: int, label: str, color: str = "Gray") -> Optional[str]:
    """Frappe `apply_tag` + core `add_tag`: claim/create the master, then ensure the
    ticket↔tag join row exists. Returns the label, or None for an empty label."""
    tag = _claim_tag(db, tid, label, color)
    if tag is None:
        return None
    exists = (
        db.query(HDTicketTag)
        .filter(HDTicketTag.ticket_id == ticket_id, HDTicketTag.tag_id == tag.id)
        .first()
    )
    if not exists:
        db.add(HDTicketTag(ticket_id=ticket_id, tag_id=tag.id))
    return tag.name


def _remove_tag(db: Session, tid: int, ticket_id: int, label: str) -> None:
    """Core `remove_tag`: drop the ticket↔tag join (the master is left intact,
    matching Frappe, which only unlinks)."""
    label = (label or "").strip()
    if not label:
        return
    tag = db.query(HDTag).filter(HDTag.tenant_id == tid, HDTag.name == label).first()
    if not tag:
        return
    db.query(HDTicketTag).filter(
        HDTicketTag.ticket_id == ticket_id, HDTicketTag.tag_id == tag.id
    ).delete(synchronize_session=False)


def _log_tag_activity(db: Session, tid: int, ticket_id: int, added: list[str], removed: list[str]) -> None:
    """Frappe `log_tag_activity`: one activity entry per batch. Frappe wrote an
    Info comment; natively that feed is HDTicketActivity (see _60 model note)."""
    parts = []
    if added:
        parts.append(f"added tag{'s' if len(added) > 1 else ''} {', '.join(added)}")
    if removed:
        parts.append(f"removed tag{'s' if len(removed) > 1 else ''} {', '.join(removed)}")
    if parts:
        db.add(HDTicketActivity(tenant_id=tid, ticket_id=ticket_id, action=" & ".join(parts)))


def _ticket_tags(db: Session, ticket_id: int) -> list[HDTag]:
    return (
        db.query(HDTag)
        .join(HDTicketTag, HDTicketTag.tag_id == HDTag.id)
        .filter(HDTicketTag.ticket_id == ticket_id)
        .order_by(HDTag.name)
        .all()
    )


def serialize_ticket_tags(db: Session, ticket_id: int) -> list[dict]:
    """A ticket's tags as [{"name","color"}] — for the ticket detail."""
    return [{"name": t.name, "color": t.color} for t in _ticket_tags(db, ticket_id)]


def tag_map(db: Session, tid: int) -> dict:
    """{ticket_id: [label, ...]} for every tagged ticket of the tenant — one query for the list.
    Never raises (savepoint): the list must render even if the tag tables are missing."""
    out: dict = {}
    try:
        with db.begin_nested():
            rows = (db.query(HDTicketTag.ticket_id, HDTag.name)
                    .join(HDTag, HDTag.id == HDTicketTag.tag_id)
                    .filter(HDTag.tenant_id == tid).order_by(HDTag.name).all())
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk tags: list tag lookup failed", exc_info=True)
        return out
    for ticket_id, label in rows:
        out.setdefault(ticket_id, []).append(label)
    return out


def update_tags(db: Session, tid: int, name: str, added: Optional[list[dict]], removed: Optional[list[str]],
                actor_email: Optional[str] = None) -> dict:
    """Frappe `update_tags`: apply a batch of add/remove changes to one ticket and
    log the net change. Frappe returned the new `_user_tags` string; the native
    contract returns {"ok": true} (the ticket's tags are read back via the list/
    detail serializer)."""
    t = _ticket(db, tid, name)
    if not t:
        raise HTTPException(status_code=404, detail="not found")

    added = [{"name": _check_label(tag.get("name")), "color": tag.get("color")} for tag in added or []]
    removed = [label for label in removed or [] if isinstance(label, str)]
    before = {tag.name for tag in _ticket_tags(db, t.id)}
    for tag in added:
        apply_tag(db, tid, t.id, tag["name"], tag["color"] or "Gray")
    for label in removed:
        _remove_tag(db, tid, t.id, label)

    new_labels = [tag["name"] for tag in added if tag["name"] not in before]
    removed_present = [label for label in removed if label in before]
    _log_tag_activity(db, tid, t.id, new_labels, removed_present)
    db.commit()
    if new_labels or removed_present:
        hd_audit(db, tenant_id=tid, actor_email=actor_email, action="ticket.tags", entity="ticket",
                 entity_id=t.id, before={"tags": sorted(before)},
                 after={"tags": sorted(x.name for x in _ticket_tags(db, t.id))})
        db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return {"ok": True}


def _get_tag(db: Session, tid: int, tag_id: int) -> HDTag:
    tag = db.query(HDTag).filter(HDTag.id == tag_id, HDTag.tenant_id == tid).first()
    if tag is None:
        raise HTTPException(status_code=404, detail="tag not found")
    return tag


def edit_tag(db: Session, tid: int, tag_id: int, name: Optional[str], color: Optional[str],
             actor_email: Optional[str] = None) -> dict:
    """Rename and/or recolour a tag master. A rename keeps every ticket link (they
    point at the tag id); a name another tag already uses is refused."""
    tag = _get_tag(db, tid, tag_id)
    before = {"name": tag.name, "color": tag.color}
    if name is not None:
        label = _check_label(name)
        clash = db.query(HDTag).filter(HDTag.tenant_id == tid, HDTag.name == label, HDTag.id != tag.id).first()
        if clash:
            raise HTTPException(status_code=400, detail=f"a tag named '{label}' already exists")
        tag.name = label
    if color is not None:
        if color not in TAG_COLORS:
            raise HTTPException(status_code=400, detail=f"color must be one of {', '.join(TAG_COLORS)}")
        tag.color = color
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor_email, action="tag.update", entity="tag",
             entity_id=tag.id, before=before, after={"name": tag.name, "color": tag.color})
    db.commit()  # persist the audit row
    return {"ok": True}


def delete_tag(db: Session, tid: int, tag_id: int, actor_email: Optional[str] = None) -> dict:
    """Delete a tag master and unlink it from every ticket."""
    tag = _get_tag(db, tid, tag_id)
    label = tag.name
    unlinked = db.query(HDTicketTag).filter(HDTicketTag.tag_id == tag.id).delete(synchronize_session=False)
    db.delete(tag)
    db.commit()
    hd_audit(db, tenant_id=tid, actor_email=actor_email, action="tag.delete", entity="tag",
             entity_id=tag_id, before={"name": label}, after={"tickets_unlinked": unlinked})
    db.commit()  # persist the audit row
    return {"ok": True}


# ─── endpoints ─────────────────────────────────────────────────────────────
@router.get("/helpdesk/tags")
def list_tags(db: Session = Depends(get_db), _: bool = Depends(require_view)):
    """The tenant's tag master list (the picker + Settings → Tags) with how many
    tickets carry each tag. 200 + empty on none."""
    tid = tenant_id(db)
    rows = db.query(HDTag).filter(HDTag.tenant_id == tid).order_by(HDTag.name).all()
    counts = dict(db.query(HDTicketTag.tag_id, func.count(HDTicketTag.id))
                  .join(HDTag, HDTag.id == HDTicketTag.tag_id)
                  .filter(HDTag.tenant_id == tid).group_by(HDTicketTag.tag_id).all())
    return {"tags": [{"id": r.id, "name": r.name, "color": r.color, "tickets": int(counts.get(r.id) or 0),
                      "modified": iso(r.updated_at)} for r in rows]}


@router.post("/helpdesk/tickets/{name}/tags")
def update_ticket_tags(
    name: str,
    body: TagUpdate,
    db: Session = Depends(get_db),
    _user: GRCUser = Depends(require_auth),
    _: bool = Depends(require_edit),
):
    return update_tags(db, tenant_id(db), name, body.added, body.removed, _user.email)


@router.put("/helpdesk/tags/{tag_id}")
def put_tag(tag_id: int, body: TagEdit, db: Session = Depends(get_db),
            user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return edit_tag(db, tenant_id(db), tag_id, body.name, body.color, user.email)


@router.delete("/helpdesk/tags/{tag_id}")
def remove_tag(tag_id: int, db: Session = Depends(get_db),
               user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return delete_tag(db, tenant_id(db), tag_id, user.email)
