"""Duplicate category clean-up (incident / problem / change category trees).

The workbook import keys a category "hardware" while the canonical seed keyed it
"HARDWARE", so a tenant that had both got every shared category twice. The seed
now matches on the name too (itsm_seed._ensure_process_categories); this module
merges what already exists and keeps pickers duplicate-free.

A duplicate's children move to the kept row (the oldest), and tickets pointing at
the duplicate itself keep pointing at it: a duplicate that tickets still reference
is only disabled, never deleted.

Near-duplicate names ("Access" vs "Access & Accounts", "Email" vs "Email &
Collaboration") are folded into the fuller name: tickets, maintenance schedules,
skill requirements and pending AI suggestions are re-pointed to the kept row and
the short one is disabled (merge_aliases).
"""
from __future__ import annotations

from typing import Iterable, List

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import (
    HDAiSuggestion, HDChangeCategory, HDIncidentCategory, HDMaintenanceSchedule, HDProblemCategory,
    HDSkillRequirement, HDTicket,
)

_TICKET_COL = {HDIncidentCategory: HDTicket.incident_category_id,
               HDProblemCategory: HDTicket.problem_category_id,
               HDChangeCategory: HDTicket.change_category_id}
_PROCESS = {HDIncidentCategory: "incident", HDProblemCategory: "problem", HDChangeCategory: "change"}

# Near-duplicate top-level names (workbook import vs the canonical seed) -> the fuller name kept.
# The portal's "Not sure / other" placeholder stands for the canonical "Other" row (portal/report).
ALIASES = {"access": "access & accounts", "email": "email & collaboration"}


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


def picker_rows(rows: Iterable) -> List:
    """Rows a category picker may offer: enabled ones, one per label among siblings, and no short alias
    ("Access") beside its fuller twin ("Access & Accounts"). Order kept; the first row of a label wins.
    A guard for pickers until the boot heal has merged the data (and against duplicates made later)."""
    live = [r for r in rows if getattr(r, "enabled", True) is not False]
    tops = {_key(r.name) for r in live if r.parent_id is None}
    seen, out = set(), []
    for r in live:
        k = (r.level, r.parent_id, _key(r.name))
        if k in seen or (r.parent_id is None and ALIASES.get(k[2]) in tops):
            continue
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
    """Boot heal over all three trees: exact-name duplicates, then near-duplicate names."""
    return sum(merge(db, tid, m) + merge_aliases(db, tid, m) for m in _TICKET_COL)


# --- near-duplicate names: fold the short one into the fuller one ------------------------------------
def _repoint(db: Session, tid: int, model, old_id: int, new_id: int) -> None:
    """Everything that points at category old_id points at new_id instead."""
    col = _TICKET_COL[model]
    db.query(HDTicket).filter(HDTicket.tenant_id == tid, col == old_id).update(
        {col: new_id}, synchronize_session=False)
    process = _PROCESS[model]
    db.query(HDMaintenanceSchedule).filter(
        HDMaintenanceSchedule.tenant_id == tid, HDMaintenanceSchedule.process == process,
        HDMaintenanceSchedule.category_id == old_id).update({"category_id": new_id}, synchronize_session=False)
    if model is HDIncidentCategory:  # skills routing targets incident categories only
        have = {s.skill for s in db.query(HDSkillRequirement).filter_by(
            tenant_id=tid, target_kind="incident_category", target_id=new_id)}
        for req in db.query(HDSkillRequirement).filter_by(
                tenant_id=tid, target_kind="incident_category", target_id=old_id).all():
            if req.skill in have:
                db.delete(req)  # the kept category already requires that skill
            else:
                req.target_id = new_id
    # pending AI category suggestions on tickets of this process
    target = db.get(model, new_id)
    for s in (db.query(HDAiSuggestion).join(HDTicket, HDTicket.id == HDAiSuggestion.ticket_id)
              .filter(HDAiSuggestion.tenant_id == tid, HDAiSuggestion.status == "pending",
                      HDAiSuggestion.field == "category_id", HDAiSuggestion.value == str(old_id),
                      func.coalesce(HDTicket.process, "incident") == process)
              .all()):
        s.value, s.label = str(new_id), target.name


def _fold(db: Session, tid: int, model, row, target) -> None:
    """Move row's children under target (merging same-named ones), re-point references, disable row."""
    kids = {_key(c.name): c for c in db.query(model).filter(model.tenant_id == tid, model.parent_id == target.id)}
    for child in db.query(model).filter(model.tenant_id == tid, model.parent_id == row.id).all():
        same = kids.get(_key(child.name))
        if same is None:
            child.parent_id = target.id
            kids[_key(child.name)] = child
        else:
            _fold(db, tid, model, child, same)
    db.flush()
    _repoint(db, tid, model, row.id, target.id)
    row.enabled = False  # deactivated, never deleted: history and audit keep resolving it


def merge_aliases(db: Session, tid: int, model) -> int:
    """Fold each short-named top-level category (ALIASES) into its fuller-named twin. Idempotent:
    a folded row is disabled, so a re-run finds nothing. Returns rows folded."""
    tops = (db.query(model).filter(model.tenant_id == tid, model.level == "category", model.parent_id.is_(None),
                                   model.enabled.isnot(False)).order_by(model.id).all())
    by_name = {}
    for r in tops:
        by_name.setdefault(_key(r.name), r)
    folded = 0
    for short, full in ALIASES.items():
        row, target = by_name.get(short), by_name.get(full)
        if row is not None and target is not None:
            _fold(db, tid, model, row, target)
            folded += 1
    db.commit()
    return folded
