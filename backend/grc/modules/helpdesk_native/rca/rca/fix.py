# Ported from Avacom (avacom/rca/fix.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Phase 6.6: an incident's fix, from its RCA to an approved, audited run.

prepare -> (change steps) -> approve or reject -> run step by step -> done, failed or aborted

- The steps come from the latest RCA. A step runs as a command only when it
  has a command, a host and a runner (``grc.modules.helpdesk_native.rca.rca.fix_runner``) and is not
  blocked; every other step is for a person, who marks it done.
- Until approval a step's command or host can be changed; the AI's original
  stays on the step, and whoever changed it is recorded. Each change raises the
  revision, and an approval names the revision its approver saw: what is
  approved is what was shown.
- The approver must be neither the person who prepared the fix nor anyone who
  changed a step (four eyes), unless the server runs without sign-in (one
  identity for everyone). Only AVACOM_FIX_FOUR_EYES=false turns it off.
- The run takes the steps in order. It waits at a step for a person, stops at a
  failed command (the later steps do not run) and stops when an administrator
  aborts it. Every status change is a compare-and-set in the database, so two
  requests cannot start two runs.
- Each decision and command is audited (``grc.modules.helpdesk_native.rca.rca.audit``). When MSN is the
  trail, a command runs only after its "started" event reached MSN.
"""

import copy
import datetime
import hashlib
import json
import logging
import os
from grc.modules.helpdesk_native.rca.compat.threads import ThreadPoolExecutor  # copies the tenant context into its threads
from uuid import UUID

from sqlalchemy import update
from grc.modules.helpdesk_native.rca.compat.sql import col, select

from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session, get_incident_by_id
from grc.modules.helpdesk_native.rca.compat.models import FIX_OPEN_STATUSES as OPEN_STATUSES, IncidentFix, IncidentFixStatus
from grc.modules.helpdesk_native.rca.rca import audit, fix_runner
from grc.modules.helpdesk_native.rca.rca.analysis import latest_analysis

_FALSE = {"0", "false", "no", "off"}
MAX_COMMENT_CHARS = 2000
STALE_AFTER = datetime.timedelta(seconds=fix_runner.TIMEOUT_S + 600)
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="incident-fix")
logger = logging.getLogger(__name__)
S = IncidentFixStatus


class FixError(Exception):
    """What the fix's state does not allow; the message is safe to show."""


def _utcnow() -> datetime.datetime:
    return datetime.datetime.utcnow()  # naive UTC, as the other tables store it


def _iso(moment: datetime.datetime | None = None) -> str:
    return (moment or _utcnow()).isoformat() + "Z"


def four_eyes_required() -> bool:
    turned_off = os.environ.get("AVACOM_FIX_FOUR_EYES", "true").strip().lower() in _FALSE
    return not (fix_runner.without_sign_in() or turned_off)


def is_interrupted(fix: IncidentFix) -> bool:
    """Approved or running, but nothing happened for longer than a step may take (a restart)."""
    if fix.status not in (S.APPROVED.value, S.RUNNING.value):
        return False
    moments = [fix.decided_at or fix.created_at] + [
        datetime.datetime.fromisoformat(s[key].rstrip("Z")) for s in fix.steps for key in ("started_at", "finished_at")
        if s.get(key)]
    return _utcnow() - max(moments) > STALE_AFTER


def latest_fix(tenant_id: str, incident_id: UUID | str, session=None) -> IncidentFix | None:
    with existed_or_new_session(session) as session:
        return session.exec(
            select(IncidentFix)
            .where(IncidentFix.tenant_id == tenant_id, IncidentFix.incident_id == int(str(incident_id)))
            .order_by(col(IncidentFix.created_at).desc())
            .limit(1)
        ).first()


def _load(session, tenant_id: str, incident_id, fix_id) -> IncidentFix:
    fix = session.get(IncidentFix, UUID(str(fix_id)))
    if fix is None or fix.tenant_id != tenant_id or fix.incident_id != int(str(incident_id)):
        raise LookupError("fix not found")
    return fix


def _get(tenant_id: str, incident_id, fix_id) -> IncidentFix:
    with existed_or_new_session() as session:
        fix = _load(session, tenant_id, incident_id, fix_id)
        session.expunge(fix)
        return fix


def _transition(fix_id: UUID, from_statuses: tuple[str, ...], revision: int | None = None, **values) -> bool:
    """Change the fix only if it is still in one of these statuses (and at this revision)."""
    query = update(IncidentFix).where(IncidentFix.id == fix_id, col(IncidentFix.status).in_(from_statuses))
    if revision is not None:
        query = query.where(IncidentFix.revision == revision)
    with existed_or_new_session() as session:
        changed = session.execute(query.values(**values)).rowcount == 1
        session.commit()
        return changed


def _with_runner(tenant_id: str, step: dict) -> dict:
    """Whether the step runs as a command, and where; otherwise why a person does it."""
    step = {**step, "runner": None, "manual_reason": None}
    if not step["command"]:
        step["manual_reason"] = "No command: a person does this step."
        return step
    blocked = fix_runner.blocked_reason(step["command"])
    if blocked:
        step["manual_reason"] = f"Avacom does not run this itself: {blocked} A person can run it."
    elif not step["host"]:
        step["manual_reason"] = "No host is named for this command."
    else:
        runner, reason = fix_runner.find_runner(tenant_id, step["host"])
        if runner is None:
            step["manual_reason"] = reason
        else:
            step["runner"] = {"kind": runner.kind, "label": runner.label, "provider_id": runner.provider_id,
                              "provider_type": runner.provider_type}
    return step


def _step(tenant_id: str, number: int, source: dict) -> dict:
    command, host = (source.get("command") or "").strip(), (source.get("host") or "").strip()
    return _with_runner(tenant_id, {
        "number": number, "action": source.get("action") or "", "kind": source.get("kind") or "command",
        "risk": source.get("risk") or "high", "citations": list(source.get("citations") or []),
        "command": command, "host": host, "original_command": command, "original_host": host, "edited": False,
        "status": "pending", "exit_code": None, "output": None, "started_at": None, "finished_at": None,
        "done_by": None})


def _digest(steps: list[dict]) -> str:
    frozen = [[s["number"], s["host"], s["command"], (s["runner"] or {}).get("kind"),
               (s["runner"] or {}).get("provider_id")] for s in steps]
    return hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()


def _same_person(user: str, others) -> bool:
    return user.strip().lower() in {other.strip().lower() for other in others if other}


def prepare_fix(tenant_id: str, incident_id: UUID | str, requested_by: str) -> IncidentFix:
    with existed_or_new_session() as session:
        if get_incident_by_id(tenant_id, incident_id, session=session) is None:
            raise LookupError("incident not found")
        current = latest_fix(tenant_id, incident_id, session=session)
        if current is not None and current.status in OPEN_STATUSES:
            raise FixError("A fix for this incident is already open.")
        analysis = latest_analysis(tenant_id, incident_id, session=session)
        steps = ((analysis.report or {}).get("fix_steps") or []) if analysis else []
        if not steps:
            raise FixError("The incident has no root cause analysis with fix steps yet.")
        fix = IncidentFix(tenant_id=tenant_id, incident_id=int(str(incident_id)), analysis_id=analysis.id,
                          requested_by=requested_by, audit_sink=audit.sink(tenant_id),
                          steps=[_step(tenant_id, number, step) for number, step in enumerate(steps, 1)])
        session.add(fix)
        session.commit()
        session.refresh(fix)
        session.expunge(fix)
    runnable = sum(1 for s in fix.steps if s["runner"])
    audit.record(tenant_id, str(incident_id), [audit.event(
        "fix_prepared", f"{requested_by} prepared a fix of {len(fix.steps)} steps ({runnable} run as commands)",
        requested_by, fix_id=str(fix.id))])
    return fix


def edit_step(tenant_id: str, incident_id, fix_id, number: int, user: str, command: str | None = None,
              host: str | None = None) -> IncidentFix:
    fix = _get(tenant_id, incident_id, fix_id)
    if fix.status != S.PROPOSED.value:
        raise FixError("Only a fix that is not approved yet can be changed.")
    steps = copy.deepcopy(fix.steps)
    step = next((s for s in steps if s["number"] == number), None)
    if step is None:
        raise LookupError("step not found")
    if command is not None:
        step["command"] = command.strip()
    if host is not None:
        step["host"] = host.strip()
    step["edited"] = (step["command"], step["host"]) != (step["original_command"], step["original_host"])
    steps[number - 1] = _with_runner(tenant_id, step)
    editors = list(dict.fromkeys([*(fix.editors or []), user]))
    if not _edit(fix, steps, editors):
        raise FixError("The fix changed meanwhile; reload it and try again.")
    audit.record(tenant_id, str(incident_id), [audit.event(
        "fix_step_edited", f"{user} changed step {number}: `{step['command']}` on {step['host'] or 'no host'}",
        user, host=step["host"] or None, fix_id=str(fix_id), step=number, command=step["command"],
        original_command=step["original_command"])])
    return _get(tenant_id, incident_id, fix_id)


def _edit(fix: IncidentFix, steps: list, editors: list) -> bool:
    query = (update(IncidentFix)
             .where(IncidentFix.id == fix.id, IncidentFix.status == S.PROPOSED.value,
                    IncidentFix.revision == fix.revision)
             .values(steps=steps, editors=editors, revision=IncidentFix.revision + 1))
    with existed_or_new_session() as session:
        changed = session.execute(query).rowcount == 1
        session.commit()
        return changed


def decide(tenant_id: str, incident_id, fix_id, user: str, approve: bool, comment: str | None = None,
           change_ticket: str | None = None, revision: int | None = None, submit=None) -> IncidentFix:
    """Approve the revision the approver saw (and start the run), or reject the fix."""
    fix = _get(tenant_id, incident_id, fix_id)
    if fix.status != S.PROPOSED.value:
        raise FixError("This fix was already decided.")
    four_eyes = four_eyes_required()
    if approve:
        if revision is None or revision != fix.revision:
            raise FixError("The steps changed since you loaded them; reload the fix and check them again.")
        if four_eyes and _same_person(user, [fix.requested_by, *(fix.editors or [])]):
            raise FixError("Someone who neither prepared the fix nor changed its steps must approve it.")
    values = {"decided_by": user, "decided_at": _utcnow(),
              "decision_comment": audit.clean(comment, MAX_COMMENT_CHARS) or None,
              "change_ticket": audit.clean(change_ticket, 100) or None}
    if approve:
        values.update(status=S.APPROVED.value, approved_digest=_digest(fix.steps))
    else:
        values.update(status=S.REJECTED.value, finished_at=_utcnow())
    if not _transition(fix.id, (S.PROPOSED.value,), revision=fix.revision, **values):
        raise FixError("The fix changed meanwhile; reload it and try again.")
    fix = _get(tenant_id, incident_id, fix_id)
    ticket = f" under {fix.change_ticket}" if fix.change_ticket else ""
    audit.record(tenant_id, str(incident_id), [audit.event(
        "fix_approved" if approve else "fix_rejected",
        f"{user} {'approved' if approve else 'rejected'} the fix{ticket}"
        + (f": {fix.decision_comment}" if fix.decision_comment else ""), user, fix_id=str(fix.id),
        change_ticket=fix.change_ticket, requested_by=fix.requested_by, editors=fix.editors,
        revision=fix.revision, four_eyes=four_eyes, digest=fix.approved_digest)])
    if approve:
        _start(tenant_id, fix.id, submit)
    return fix


def abort(tenant_id: str, incident_id, fix_id, user: str, comment: str | None = None) -> IncidentFix:
    """Stop an open fix: no further step runs."""
    fix = _get(tenant_id, incident_id, fix_id)
    if not _transition(fix.id, OPEN_STATUSES, status=S.ABORTED.value, finished_at=_utcnow(),
                       error=f"Stopped by {user}." + (f" {audit.clean(comment, 500)}" if comment else "")):
        raise FixError("This fix is not open.")
    audit.record(tenant_id, str(incident_id), [audit.event(
        "fix_aborted", f"{user} stopped the fix" + (f": {audit.clean(comment, 500)}" if comment else ""), user,
        fix_id=str(fix_id), severity="warning")])
    return _get(tenant_id, incident_id, fix_id)


def mark_step_done(tenant_id: str, incident_id, fix_id, number: int, user: str, comment: str | None = None,
                   submit=None) -> IncidentFix:
    """A person did the step the run is waiting for; the run goes on."""
    fix = _get(tenant_id, incident_id, fix_id)
    steps = copy.deepcopy(fix.steps)
    waiting = next((s for s in steps if s["status"] == "pending"), None)
    if fix.status != S.WAITING.value or waiting is None or waiting["number"] != number:
        raise FixError("The fix is not waiting for this step.")
    waiting.update(status="done", done_by=user, finished_at=_iso(),
                   output=audit.clean(comment, MAX_COMMENT_CHARS) or None)
    # back to approved: exactly one run takes it from there
    if not _transition(fix.id, (S.WAITING.value,), steps=steps, status=S.APPROVED.value):
        raise FixError("The fix changed meanwhile; reload it and try again.")
    audit.record(tenant_id, str(incident_id), [audit.event(
        "fix_step_done", f"{user} did step {number}: {waiting['action']}", user, fix_id=str(fix_id), step=number)])
    _start(tenant_id, fix.id, submit)
    return _get(tenant_id, incident_id, fix_id)


def _start(tenant_id: str, fix_id: UUID, submit=None) -> None:
    try:
        (submit or _executor.submit)(run_fix, tenant_id, fix_id)
    except Exception:
        logger.exception("could not start a fix run", extra={"fix_id": str(fix_id)})
        _fail(tenant_id, fix_id, "The fix could not be started.")


def _fail(tenant_id: str, fix_id: UUID, error: str) -> None:
    """Every failure of a run is recorded and audited."""
    try:
        if not _transition(fix_id, (S.APPROVED.value, S.RUNNING.value, S.WAITING.value), status=S.FAILED.value,
                           error=error, finished_at=_utcnow()):
            return
        with existed_or_new_session() as session:
            incident_id = str(session.get(IncidentFix, fix_id).incident_id)
        audit.record(tenant_id, incident_id, [audit.event(
            "fix_failed", f"The fix stopped: {error}", audit.SYSTEM_USER, outcome="failure", severity="error",
            fix_id=str(fix_id))])
    except Exception:
        logger.exception("could not record a failed fix", extra={"fix_id": str(fix_id)})


def _save_step(fix_id: UUID, steps: list[dict]) -> bool:
    """Store the steps while the fix is still running; False when it was aborted meanwhile."""
    return _transition(fix_id, (S.RUNNING.value,), steps=copy.deepcopy(steps))


def run_fix(tenant_id: str, fix_id: UUID, run=fix_runner.run) -> None:
    """Run the approved steps in order, until one waits for a person, fails, the fix is
    aborted, or all are done."""
    try:
        if not _transition(fix_id, (S.APPROVED.value,), status=S.RUNNING.value):
            return  # another run took it, or it was aborted
        with existed_or_new_session() as session:
            fix = session.get(IncidentFix, fix_id)
            incident_id, steps, digest, trail = str(fix.incident_id), copy.deepcopy(fix.steps), fix.approved_digest, \
                fix.audit_sink
        if digest != _digest(steps):
            _fail(tenant_id, fix_id, "The steps differ from the approved ones; nothing more ran.")
            return
        for step in steps:
            if step["status"] != "pending":
                continue
            if not step["runner"]:
                _transition(fix_id, (S.RUNNING.value,), status=S.WAITING.value)
                return
            if not _run_step(tenant_id, incident_id, fix_id, steps, step, trail, run):
                return
        if _transition(fix_id, (S.RUNNING.value,), status=S.DONE.value, finished_at=_utcnow()):
            audit.record(tenant_id, incident_id, [audit.event(
                "fix_done", "The fix ran to the end", audit.SYSTEM_USER, fix_id=str(fix_id))])
    except Exception as exc:
        logger.exception("fix run failed", extra={"fix_id": str(fix_id)})
        _fail(tenant_id, fix_id, f"The fix run failed ({type(exc).__name__}).")


def _run_step(tenant_id, incident_id, fix_id, steps, step, trail, run) -> bool:
    """Run one command step; False when the run stops here."""
    runner = fix_runner.Runner(**{k: step["runner"][k] for k in ("kind", "label", "provider_id", "provider_type")})
    simulated = runner.kind == "simulated"
    base = {"fix_id": str(fix_id), "step": step["number"], "command": step["command"], "runner": runner.label,
            "provider_id": runner.provider_id}
    started = audit.record(tenant_id, incident_id, [audit.event(
        "fix_step_started", f"Step {step['number']} starts on {step['host']} ({runner.label}): `{step['command']}`",
        audit.SYSTEM_USER, host=step["host"], **base)])
    if not started and trail == audit.SINK_MSN:
        _fail(tenant_id, fix_id, f"The audit trail in MSN could not be written; step {step['number']} did not run.")
        return False
    step.update(status="running", started_at=_iso())
    if not _save_step(fix_id, steps):
        return False  # aborted
    result = run(tenant_id, runner, step["host"], step["command"])
    step.update(status="done" if result.ok else "failed", exit_code=result.exit_code, output=result.output,
                finished_at=_iso())
    saved = _save_step(fix_id, steps)
    audit.record(tenant_id, incident_id, [audit.event(
        "fix_step_run", f"Step {step['number']} on {step['host']} ({runner.label}): `{step['command']}` "
        f"exited {result.exit_code if result.exit_code is not None else 'without a code'}",
        audit.SYSTEM_USER, outcome="success" if result.ok else "failure", host=step["host"],
        severity="notice" if result.ok else "error", exit_code=result.exit_code, simulated=simulated, **base)])
    if not saved:
        return False  # aborted while the command ran
    if not result.ok:
        _fail(tenant_id, fix_id, f"Step {step['number']} failed; the later steps did not run.")
        return False
    return True
