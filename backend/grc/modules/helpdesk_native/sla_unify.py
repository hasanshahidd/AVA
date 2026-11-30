"""One priority scale and one SLA source of truth.

Owner: "SLA has to match between settings and where it shows to users: same
wording, same type, same category, same counting."

* Priorities: the five from the owner's ITSM workbook, P1 – Critical ... P5 –
  Planning (CANON). Every screen shows HDTicketPriority.name, so renaming the
  rows (ids kept) fixes the wording everywhere; legacy names (Urgent/High/
  Medium/Low/Planning) map onto codes by LEGACY_CODE (Low -> P4, Planning -> P5).
* Targets: grc_hd_sla_target (Settings -> SLA & business hours -> Priority
  targets) is the one place response/resolution times live. The per-process SLA
  policies (condition "doc.process == '<p>'") are the clock the engine runs, so
  their per-priority rows MIRROR the targets:
    - targets -> policy on every target save and on the boot heal;
    - policy -> targets when an admin edits a process policy's hours.
  A target's service window counts too: "24x7" runs the clock round the clock,
  anything else uses the policy's working days and holiday list.
* Support tiers L1/L2/L3 are escalation groups, not priorities (escalation.py).

`unify(db, tid)` is the idempotent boot heal (run from itsm_seed).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import time as dtime
from types import SimpleNamespace
from typing import Dict, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ...models import (
    HDSavedReply, HDServiceLevelAgreement, HDServiceLevelPriority, HDSLATarget,
    HDTicketPriority, HDView, get_db,
)
from .common import _require_any, tenant_id

logger = logging.getLogger(__name__)

# (code, name, level, plain hint for requesters) — the workbook's priority sheet.
CANON = (
    ("P1", "P1 – Critical", "Urgent", "Business stopped: many people or a critical service can't work"),
    ("P2", "P2 – High", "High", "A team or an important service is badly affected"),
    ("P3", "P3 – Medium", "Medium", "Some people are affected, or there is a workaround"),
    ("P4", "P4 – Low", "Low", "A minor issue with little business impact"),
    ("P5", "P5 – Planning", "Low", "Planned work or a question, nothing is broken"),
)
NAMES: Dict[str, str] = {c[0]: c[1] for c in CANON}
LEGACY_CODE = {"urgent": "P1", "critical": "P1", "high": "P2", "medium": "P3",
               "low": "P4", "planning": "P5"}
_CODE_RE = re.compile(r"^\s*(P[1-5])\b", re.IGNORECASE)
_QUOTED_LEGACY = re.compile(r"(['\"])(Urgent|High|Medium|Low|Planning)\1")
_PROCESS_COND = re.compile(r"""^\s*doc\.process\s*==\s*['"](\w+)['"]\s*$""")
ROUND_THE_CLOCK = ("24x7", "24/7")
# Every weekday 00:00-24:00 for the policy calendar walk. sla._secs only reads
# hour/minute/second, so a 24:00 end (not a valid datetime.time) is exact.
_MIDNIGHT_END = SimpleNamespace(hour=24, minute=0, second=0)
_ALL_DAY = {d: SimpleNamespace(start_time=dtime(0, 0), end_time=_MIDNIGHT_END)
            for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")}


def code_for(label: Optional[str]) -> Optional[str]:
    """'P2 - High' / 'P2 – High' / 'High' -> 'P2'; a type label ('Emergency') -> None."""
    if not label or not isinstance(label, str):
        return None
    m = _CODE_RE.match(label)
    return m.group(1).upper() if m else LEGACY_CODE.get(label.strip().lower())


def canonical_name(label: Optional[str]) -> Optional[str]:
    code = code_for(label)
    return NAMES.get(code) if code else None


def _rewrite_legacy(text: Optional[str]) -> Optional[str]:
    """Quoted legacy priority names in a condition -> canonical ('High' -> 'P2 – High')."""
    if not text or "priority" not in text:
        return text
    return _QUOTED_LEGACY.sub(lambda m: f"{m.group(1)}{NAMES[LEGACY_CODE[m.group(2).lower()]]}{m.group(1)}", text)


def policy_process(sla) -> Optional[str]:
    """The process of a per-process policy ("doc.process == 'incident'"), else None."""
    m = _PROCESS_COND.match(getattr(sla, "condition", None) or "")
    return m.group(1) if m else None


# ─── priorities ──────────────────────────────────────────────────────────────
def ensure_canonical_priorities(db: Session, tid: int) -> Dict[str, int]:
    """Rename/create the five priority rows (ids kept, so tickets keep their
    priority). Returns {canonical name: id}. Flushes; the caller commits."""
    by_code: Dict[str, list] = {}
    for r in (db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid)
              .order_by(HDTicketPriority.id.asc()).all()):
        code = (r.code or "").upper() if _CODE_RE.match(r.code or "") else code_for(r.name)
        if code:
            by_code.setdefault(code, []).append(r)
    out: Dict[str, int] = {}
    for code, name, level, hint in CANON:
        group = sorted(by_code.get(code, []),
                       key=lambda r: (0 if (r.code or "").upper() == code else 1, r.id))
        if not group:
            keep = HDTicketPriority(tenant_id=tid, name=name, level=level, code=code,
                                    rank=int(code[1]), description=hint, disabled=False)
            db.add(keep)
            db.flush()
        else:
            keep = group[0]
            for k, v in (("name", name), ("code", code), ("rank", int(code[1])), ("level", level)):
                if getattr(keep, k) != v:
                    setattr(keep, k, v)
            if not keep.description:
                keep.description = hint
        for dup in group[1:]:
            # a second row for the same code: hide it so every picker shows one P-n
            dup.disabled = True
            if dup.name == name:
                dup.name = f"{name} (duplicate {dup.id})"
        out[name] = keep.id
    db.flush()
    return out


def _rename_references(db: Session, tid: int) -> None:
    """Old names stored as text: SLA conditions, macro 'Set Priority' values,
    saved-view priority filters."""
    for s in db.query(HDServiceLevelAgreement).filter(HDServiceLevelAgreement.tenant_id == tid).all():
        for f in ("condition", "condition_json"):
            new = _rewrite_legacy(getattr(s, f))
            if new != getattr(s, f):
                setattr(s, f, new)
    for r in db.query(HDSavedReply).filter(HDSavedReply.tenant_id == tid).all():
        acts = r.actions if isinstance(r.actions, list) else None
        if not acts:
            continue
        new = [dict(a, value=canonical_name(a.get("value")) or a.get("value"))
               if isinstance(a, dict) and a.get("action_type") == "Set Priority" else a for a in acts]
        if new != acts:
            r.actions = new
    for v in db.query(HDView).filter(HDView.tenant_id == tid, HDView.filters.like("%riority%")).all():
        try:
            f = json.loads(v.filters)
        except (TypeError, ValueError):
            continue
        if isinstance(f, dict) and isinstance(f.get("priority"), str) and canonical_name(f["priority"]):
            name = canonical_name(f["priority"])
            if name != f["priority"]:
                v.filters = json.dumps(dict(f, priority=name))
    db.flush()


# ─── SLA targets ─────────────────────────────────────────────────────────────
def target_code(t) -> Optional[str]:
    # The label decides: the old seed stored 'Low' with code P5 (P4 skipped).
    return code_for(t.priority_label) or ((t.priority_code or "").upper() or None)


def dedupe_targets(db: Session, tid: int) -> int:
    """Exactly one row per process x priority code, labelled canonically.

    When a workbook row and a seeded row both exist for a code, the WORKBOOK row
    wins (it is the owner's authoritative sheet) and the seeded row is deleted,
    even if their minutes differ. Workbook = imported (source_batch_id set; the
    newest import wins) or labelled 'Pn – ...'; ties go to the oldest id. Seeded legacy-label rows
    carried the policies' business-hours numbers, so their window becomes
    'business hours'. Change/request/problem TYPE rows (Emergency, Normal,
    Standard) have no code and are left alone. A process with P1..P4 but no P5
    gets a P5 row copying P4 — exactly what Planning tickets were already given.
    Returns rows deleted + created."""
    changed = 0
    rows = (db.query(HDSLATarget).filter(HDSLATarget.tenant_id == tid)
            .order_by(HDSLATarget.id.asc()).all())
    groups: Dict[tuple, list] = {}
    for t in rows:
        code = target_code(t)
        if code in NAMES:
            groups.setdefault((t.process, code), []).append(t)
    keep: Dict[tuple, HDSLATarget] = {}
    for key, group in groups.items():
        # imported first, the newest import first (a re-import carries the
        # current sheet), then a 'Pn – ...' label, then the oldest id
        group.sort(key=lambda t: (0 if t.source_batch_id else 1, -(t.source_batch_id or 0),
                                  0 if _CODE_RE.match(t.priority_label or "") else 1, t.id))
        keep[key] = group[0]
        for dup in group[1:]:
            db.delete(dup)
            changed += 1
    db.flush()  # deletes first, so a rename below can't hit the unique label index
    for (process, code), t in keep.items():
        if t.priority_label.strip().lower() in LEGACY_CODE and not t.source_batch_id:
            t.service_window = "business hours"
        for k, v in (("priority_label", NAMES[code]), ("priority_code", code), ("sort_order", int(code[1]))):
            if getattr(t, k) != v:
                setattr(t, k, v)
    for process in {p for p, _ in keep}:
        p4, p5 = keep.get((process, "P4")), keep.get((process, "P5"))
        if p4 and not p5:
            db.add(HDSLATarget(tenant_id=tid, process=process, priority_label=NAMES["P5"],
                               priority_code="P5", service_window=p4.service_window,
                               response_minutes=p4.response_minutes,
                               resolution_minutes=p4.resolution_minutes,
                               notes="Same as P4 – Low until you set a Planning target", sort_order=5))
            changed += 1
    db.flush()
    return changed


def _code_ids(db: Session, tid: int) -> Dict[str, int]:
    return {p.code: p.id for p in db.query(HDTicketPriority)
            .filter(HDTicketPriority.tenant_id == tid, HDTicketPriority.code.isnot(None),
                    HDTicketPriority.disabled.isnot(True)).all()}


def sync_policy_from_targets(db: Session, tid: int, process: Optional[str] = None) -> int:
    """targets -> the per-process policy rows (seconds). Flushes; caller commits."""
    ids = _code_ids(db, tid)
    changed = 0
    for sla in db.query(HDServiceLevelAgreement).filter(HDServiceLevelAgreement.tenant_id == tid).all():
        proc = policy_process(sla)
        if not proc or (process and proc != process):
            continue
        rows = {r.priority_id: r for r in sla.priorities}
        for t in (db.query(HDSLATarget).filter(HDSLATarget.tenant_id == tid, HDSLATarget.process == proc,
                                                HDSLATarget.priority_code.isnot(None)).all()):
            pid = ids.get(t.priority_code)
            if not pid:
                continue
            resp = t.response_minutes * 60.0 if t.response_minutes is not None else None
            reso = t.resolution_minutes * 60.0 if t.resolution_minutes is not None else None
            r = rows.get(pid)
            if r is None:
                sla.priorities.append(HDServiceLevelPriority(
                    priority_id=pid, idx=int(t.priority_code[1]), default_priority=False,
                    response_time=resp or 0, resolution_time=reso))
                changed += 1
                continue
            if resp is not None and r.response_time != resp:
                r.response_time = resp
                changed += 1
            if reso is not None and r.resolution_time != reso:
                r.resolution_time = reso
                changed += 1
    db.flush()
    return changed


def sync_targets_from_policy(db: Session, tid: int, sla) -> int:
    """An admin edited a per-process policy's hours: write them back to the
    targets so the Priority targets table never disagrees. Caller commits."""
    proc = policy_process(sla)
    if not proc:
        return 0
    codes = {p.id: p.code for p in db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid).all()}
    changed = 0
    for r in sla.priorities:
        code = codes.get(r.priority_id)
        if code not in NAMES:
            continue
        resp = round(r.response_time / 60) if r.response_time is not None else None
        reso = round(r.resolution_time / 60) if r.resolution_time is not None else None
        t = (db.query(HDSLATarget).filter(HDSLATarget.tenant_id == tid, HDSLATarget.process == proc,
                                           HDSLATarget.priority_code == code).first())
        if t is None:
            db.add(HDSLATarget(tenant_id=tid, process=proc, priority_label=NAMES[code], priority_code=code,
                               service_window="business hours", response_minutes=resp,
                               resolution_minutes=reso, sort_order=int(code[1])))
            changed += 1
        elif (t.response_minutes, t.resolution_minutes) != (resp, reso):
            t.response_minutes, t.resolution_minutes = resp, reso
            changed += 1
    db.flush()
    return changed


def round_the_clock(db: Session, ticket, sla) -> bool:
    """True when this ticket's priority target says 24x7 and the policy driving it
    is that process's mirrored policy (custom/contract policies keep their own calendar)."""
    proc = policy_process(sla)
    if not proc or not ticket.priority_id:
        return False
    # by id, not the relationship: a ticket being created isn't flushed yet
    code = (db.query(HDTicketPriority.code)
            .filter(HDTicketPriority.tenant_id == ticket.tenant_id, HDTicketPriority.id == ticket.priority_id)
            .scalar())
    if not code:
        return False
    t = (db.query(HDSLATarget.service_window)
         .filter(HDSLATarget.tenant_id == ticket.tenant_id, HDSLATarget.process == proc,
                 HDSLATarget.priority_code == code).first())
    return bool(t and (t[0] or "").strip().lower() in ROUND_THE_CLOCK)


def round_the_clock_codes(db: Session, tid: int) -> set:
    """{(process, priority code)} whose target says 24x7: the same rule round_the_clock()
    applies per ticket, so Settings can show each policy row's real calendar."""
    rows = (db.query(HDSLATarget.process, HDSLATarget.priority_code, HDSLATarget.service_window)
            .filter(HDSLATarget.tenant_id == tid, HDSLATarget.priority_code.isnot(None)).all())
    return {(p, c) for p, c, w in rows if (w or "").strip().lower() in ROUND_THE_CLOCK}


def unify(db: Session, tid: int) -> int:
    """Boot heal: canonical priorities, renamed references, one target row per
    process x code, policies mirrored from targets. Idempotent; commits."""
    before = {(p.id, p.name, p.code) for p in db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid)}
    ensure_canonical_priorities(db, tid)
    _rename_references(db, tid)
    changed = dedupe_targets(db, tid) + sync_policy_from_targets(db, tid)
    after = {(p.id, p.name, p.code) for p in db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid)}
    db.commit()
    return changed + len(after - before)


# ─── requester preview ───────────────────────────────────────────────────────
router = APIRouter(prefix="/helpdesk", tags=["Help Desk priorities"])
require_preview = _require_any("helpdesk:requests:create", "helpdesk:tickets:view")


@router.get("/priority-preview")
def priority_preview(impact: str = Query(..., max_length=20), urgency: str = Query(..., max_length=20),
                     process: Optional[str] = Query(None, max_length=30),
                     db: Session = Depends(get_db), _: bool = Depends(require_preview)):
    """The priority a new ticket with this impact x urgency gets (the tenant's
    matrix, same as create) and that priority's targets (the same SLA engine)."""
    from . import sla
    from .tickets import priority_from_matrix
    tid = tenant_id(db)
    proc = process or "incident"
    pid = priority_from_matrix(db, tid, impact, urgency)
    p = (db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid, HDTicketPriority.id == pid).first()
         if pid else None)
    if not p:
        return {"priority": None, "code": None, "hint": None, "response": None, "resolution": None, "window": None}
    pv = sla.sla_preview(db, tid, proc, p.name)
    t = (db.query(HDSLATarget.service_window)
         .filter(HDSLATarget.tenant_id == tid, HDSLATarget.process == proc,
                 HDSLATarget.priority_code == p.code).first()) if p.code else None
    return {"priority": p.name, "code": p.code, "hint": p.description,
            "response": pv.get("response"), "resolution": pv.get("resolution"),
            "window": "around the clock" if t and (t[0] or "").strip().lower() in ROUND_THE_CLOCK
            else "business hours"}
