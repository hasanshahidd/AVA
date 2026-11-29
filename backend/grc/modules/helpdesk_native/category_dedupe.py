"""Duplicate category clean-up (incident / problem / change category trees).

The workbook import keys a category "hardware" while the canonical seed keyed it
"HARDWARE", so a tenant that had both got every shared category twice. The seed
now matches on the name too (itsm_seed._ensure_process_categories); this module
merges what already exists and keeps pickers duplicate-free.

A duplicate's children move to the kept row (the oldest), and tickets pointing at
the duplicate itself keep pointing at it: a duplicate that tickets still reference
is only disabled, never deleted.
"""
from __future__ import annotations

from typing import Iterable, List

from sqlalchemy.orm import Session

from ...models import HDChangeCategory, HDIncidentCategory, HDProblemCategory, HDTicket

_TICKET_COL = {HDIncidentCategory: HDTicket.incident_category_id,
               HDProblemCategory: HDTicket.problem_category_id,
               HDChangeCategory: HDTicket.change_category_id}


def _key(name) -> str:
    return " ".join((name or "").split()).lower()


def unique_by_name(rows: Iterable) -> List:
    """First row per case-insensitive name, in the given order."""
    seen, out = set(), []
    for r in rows:
        k = _key(r.name)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def merge(db: Session, tid: int, model) -> int:
    """Merge duplicate top-level categories of one tree. Returns rows removed or disabled."""
    tops = (db.query(model).filter(model.tenant_id == tid, model.level == "category", model.parent_id.is_(None))
            .order_by(model.id).all())
    keep = {}
    changed = 0
    for row in tops:
        k = _key(row.name)
        if k not in keep:
            keep[k] = row
            continue
        target = keep[k]
        names = {_key(c.name) for c in db.query(model).filter(model.tenant_id == tid, model.parent_id == target.id)}
        for child in db.query(model).filter(model.tenant_id == tid, model.parent_id == row.id).all():
            if _key(child.name) not in names:
                child.parent_id = target.id
                names.add(_key(child.name))
        db.flush()
        has_children = db.query(model.id).filter(model.tenant_id == tid, model.parent_id == row.id).first()
        in_use = db.query(HDTicket.id).filter(HDTicket.tenant_id == tid, _TICKET_COL[model] == row.id).first()
        if has_children or in_use:
            if row.enabled is not False:
                row.enabled = False
                changed += 1
        else:
            db.delete(row)
            changed += 1
    db.commit()
    return changed


def heal(db: Session, tid: int) -> int:
    """Boot heal over all three trees."""
    return sum(merge(db, tid, m) for m in _TICKET_COL)
