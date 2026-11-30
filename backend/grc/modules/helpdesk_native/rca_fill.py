"""Approving an RCA fills the Problem record (rd-rca-kb, owner item D4).

On a Problem, approval writes the approved root cause, and the workaround and permanent fix the analyst
accepted, into the Problem record. A field that already holds text is never overwritten unless the analyst
ticked "replace" for it (the approve dialog asks); the same text is left alone. What was filled is kept on the
analysis run (``report_meta["record_filled"]``) so the record can show "Filled from approved RCA" while its text
is still the approved one.
"""
from __future__ import annotations

from .html_sanitize import html_to_text

FILLABLE = ("root_cause", "workaround", "problem_resolution")
LABELS = {"root_cause": "Root cause", "workaround": "Workaround", "problem_resolution": "Permanent fix"}


def has_text(value) -> bool:
    return bool(value) and bool(html_to_text(value, force=True).strip())


def fill_plan(current: dict, proposed: dict, replace) -> tuple[dict, list]:
    """(the fields to write, the fields kept because they already hold other text and were not to be replaced)."""
    writes, kept = {}, []
    for field in FILLABLE:
        value = proposed.get(field)
        if not has_text(value):
            continue
        now = current.get(field)
        if has_text(now) and now != value and field not in replace:
            kept.append(field)
        elif now != value:
            writes[field] = value
    return writes, kept
