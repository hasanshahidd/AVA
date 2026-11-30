"""The Help Desk API of the ported RCA (Avacom's routes incident_analysis, incident_hints, incident_fix,
incident_report, memory, rca_settings and fault_map), on Problems and major incidents; the incident report also
on every ordinary incident.

Avacom's scopes map to the Help Desk's permissions: reading (read:incident) is ``helpdesk:tickets:view``;
running an analysis, hints, recording a resolution, preparing a fix and editing a report (write:incident,
execute:workflows, write:reports) are ``helpdesk:tickets:edit``; approving, rejecting or stopping a fix and
approving or returning a report (execute:fixes, execute:reports) are ``helpdesk:processes:manage``; the
memory's episodes and playbooks (write:memory) and every setting are ``helpdesk:settings:manage``.
Sending the RCA to a connected Teams, Slack, Jira or ServiceNow connection (it leaves CAIVA, and makes the
connection's route on first use) is ``helpdesk:processes:manage``, held by problem / major-incident managers. Fixes stay refused unless the tenant turned ``rca_fixes`` on. Every mutation is audited
(``hd_audit``).
"""
from __future__ import annotations

import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ....models import HDCommunication, HDTicket, HDTicketComment, HDTicketWorklog, get_db
from .. import rca_fill, tickets
from ..audit import hd_audit
from ..html_sanitize import RICH_MAX, clean_rich  # rte
from ..common import (
    current_user_email,
    require_edit,
    require_processes_manage,
    require_settings_manage,
    require_settings_view,
    require_view,
    require_view_or_admin,
    tenant_id,
)
from . import service
from .compat.db import existed_or_new_session, get_incident_by_id
from .compat.models import (Incident, IncidentAnalysis, IncidentAnalysisTrigger, IncidentEpisode, IncidentFix,
                             IncidentStatus)
from .compat.sql import col, select
from .incident_report import draft, lifecycle, templates
from .incident_report.docx import render_docx
from .incident_report.render import CONTENT_SECURITY_POLICY, render_html
from .incident_report.values import InvalidValue
from .memory import causes, embeddings, episodes, playbooks, recall
from .memory import settings as memory_settings
from .rca import analysis as rca_analysis
from .rca import delivery, drilldown, fix as fixes, reanalysis
from .rca.hints import HintError, add_hint, delete_hint, list_hints
from .rca.leads import MAX_HINT_CHARS, MAX_QUESTION_CHARS
from .rca.report import ai_configured

router = APIRouter(prefix="/helpdesk", tags=["Help Desk AI root cause analysis"])
MAX_RUNS, MAX_LISTED = 50, 200
INTERRUPTED = "The analysis was interrupted (the server restarted). Analyze again."
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
AI_NOT_CONFIGURED = ("AI is not configured: set AI_INTEGRATIONS_OPENAI_API_KEY or OPENAI_API_KEY on the server "
                     "to run a root cause analysis.")
FIXES_OFF = "Automatic fixes are turned off for this tenant (Help Desk settings → AI root cause analysis)."


def _utc(value: datetime.datetime | None) -> datetime.datetime | None:
    return value.replace(tzinfo=datetime.timezone.utc) if value and value.tzinfo is None else value


# --- the analysed ticket ---------------------------------------------------------------------------------
def _ticket(db: Session, tid, name: str) -> HDTicket:
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if not service.is_analysable(ticket):
        raise HTTPException(status_code=400, detail="Root cause analysis runs on incidents and Problems (a failed change through a Problem).")
    return ticket


def _report_ticket(db: Session, tid, name: str) -> HDTicket:
    """The incident report is written for every incident, as well as for Problems and major incidents."""
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if not (service.is_analysable(ticket) or service.has_incident_report(ticket)):
        raise HTTPException(status_code=400, detail="The incident report is written for incidents, Problems and major incidents.")
    return ticket


def _audit(db: Session, tid, actor: str, action: str, ticket_id, **after) -> None:
    hd_audit(db, tenant_id=tid, actor_email=actor, action=action, entity="ticket", entity_id=ticket_id,
             after=after or None)
    db.commit()  # the request's session rolls back at its end: the audit row must be committed


# --- analysis (avacom/api/routes/incident_analysis.py) ---------------------------------------------------
class IncidentAnalysisOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    incident_id: int
    status: str
    trigger: str
    requested_by: str | None = None
    created_at: datetime.datetime
    finished_at: datetime.datetime | None = None
    alerts_count: int
    evidence: dict | None = None
    error: str | None = None
    report: dict | None = None
    report_meta: dict | None = None
    report_error: str | None = None
    reason: dict | None = None
    same_as: UUID | None = None
    approved_by: str | None = None  # a draft until an agent approves it
    approved_at: datetime.datetime | None = None
    approved_root_cause: str | None = None

    @field_validator("created_at", "finished_at", "approved_at")
    @classmethod
    def _utc(cls, value):
        return _utc(value)


class AnalysisRun(BaseModel):
    id: UUID
    status: str
    trigger: str
    requested_by: str | None = None
    created_at: datetime.datetime
    finished_at: datetime.datetime | None = None
    alerts_count: int
    reason: str | None = None
    title: str | None = None
    cause: str | None = None
    confidence: str | None = None
    same_as: UUID | None = None
    sent_to: list[str] = []


def _newer_evidence(db: Session, tid, ticket: HDTicket, latest, incident) -> list[str]:
    """What the ticket gained after its latest finished analysis started: linked incidents, and its own notes,
    replies and work logs (the evidence the RCA reads first)."""
    if latest is None or latest.status != "done":
        return []
    found = []
    linked = (incident.alerts_count if incident else 0) - (latest.alerts_count or 0)
    if linked > 0:
        found.append(f"{linked} more linked incident{'' if linked == 1 else 's'}")
    notes = sum(db.query(func.count(model.id)).filter(model.tenant_id == tid, on == ticket.id,
                                                      model.created_at > latest.created_at).scalar() or 0
                for model, on in ((HDTicketComment, HDTicketComment.reference_ticket_id),
                                  (HDCommunication, HDCommunication.reference_ticket_id),
                                  (HDTicketWorklog, HDTicketWorklog.ticket_id)))
    if notes:
        found.append("1 new note, reply or work log" if notes == 1 else f"{notes} new notes, replies or work logs")
    return found


@router.get("/tickets/{name}/rca", description="The latest analysis: its evidence and root cause analysis")
def get_rca(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        latest = rca_analysis.latest_analysis(tid, ticket.id)
        out = IncidentAnalysisOut.model_validate(latest) if latest else None
        if latest is not None and rca_analysis.is_interrupted(latest):
            out = out.model_copy(update={"status": "failed", "error": INTERRUPTED})
        incident = get_incident_by_id(tid, ticket.id)
        return {"analysis": out, "incident_alerts_count": incident.alerts_count if incident else 0,
                "newer_evidence": _newer_evidence(db, tid, ticket, latest, incident),
                "ai_configured": ai_configured(tid), "switches": service.switches(tid)}


@router.post("/tickets/{name}/rca", status_code=202,
             description="Analyze again: collect the evidence and have the AI write the RCA (runs in the background)")
def start_rca(name: str, db: Session = Depends(get_db), _: bool = Depends(require_edit),
              actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        if not ai_configured(tid):
            raise HTTPException(status_code=503, detail=AI_NOT_CONFIGURED)
        try:
            started = rca_analysis.start_analysis(tid, ticket.id, IncidentAnalysisTrigger.MANUAL, requested_by=actor)
        except LookupError:
            raise HTTPException(status_code=404, detail="Ticket not found")
        except rca_analysis.AnalysisInProgress:
            raise HTTPException(status_code=409, detail="An analysis of this ticket is already running")
    _audit(db, tid, actor, "rca.analysis_start", ticket.id, analysis_id=str(started.id))
    return IncidentAnalysisOut.model_validate(started)


class ApproveRcaIn(BaseModel):
    # the root cause as the analyst accepts it (edited or as the AI wrote it); written to a Problem's Root cause
    root_cause: str = Field(min_length=1, max_length=RICH_MAX)  # rte: editor HTML
    # rd-rca-kb D4: on a Problem, the workaround / permanent fix the analyst accepted fill the record too; a field
    # that already holds other text is replaced only when named in ``replace`` (the dialog asks)
    workaround: str | None = Field(default=None, max_length=RICH_MAX)
    problem_resolution: str | None = Field(default=None, max_length=RICH_MAX)
    replace: list[Literal["root_cause", "workaround", "problem_resolution"]] = Field(default_factory=list, max_length=3)


@router.post("/tickets/{name}/rca/{analysis_id}/approve",
             description="Approve the drafted RCA; on a Problem its root cause goes into the Root cause field")
def approve_rca(name: str, analysis_id: UUID, body: ApproveRcaIn, db: Session = Depends(get_db),
                _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db), existed_or_new_session() as session:
        run = session.get(IncidentAnalysis, analysis_id)
        if run is None or run.tenant_id != tid or run.incident_id != ticket.id:
            raise HTTPException(status_code=404, detail="Analysis not found")
        if run.status != "done" or not isinstance(run.report, dict) or not run.report:
            raise HTTPException(status_code=409, detail="Only a finished analysis with an RCA can be approved.")
        if run.approved_at:
            raise HTTPException(status_code=409, detail=f"This RCA was approved by {run.approved_by}.")
        run.approved_by, run.approved_at = actor, datetime.datetime.utcnow()
        run.approved_root_cause = clean_rich(body.root_cause.strip())  # rte
        problem = (ticket.process or "incident") == "problem"
        writes, kept, filled = {}, [], {}
        if problem:  # rd-rca-kb D4: fill the Problem record, never overwriting text unasked
            proposed = {"root_cause": run.approved_root_cause,
                        **{f: clean_rich(v.strip()) for f in ("workaround", "problem_resolution")
                           if (v := getattr(body, f))}}
            current = {f: getattr(ticket, f) for f in rca_fill.FILLABLE}
            writes, kept = rca_fill.fill_plan(current, proposed, set(body.replace))
            filled = {f: v for f, v in proposed.items() if rca_fill.has_text(v) and f not in kept}
            run.report_meta = {**(run.report_meta or {}), "record_filled": filled}
        session.commit()
        session.refresh(run)
        out = IncidentAnalysisOut.model_validate(run)
    for field, value in writes.items():
        setattr(ticket, field, value)
    done = ", ".join(rca_fill.LABELS[f].lower() for f in writes)
    tickets._activity(db, tid, ticket, "approved the AI root cause analysis" + (f" and filled the {done}" if done else ""))
    _audit(db, tid, actor, "rca.approve", ticket.id, analysis_id=str(analysis_id),
           **({"record_filled": sorted(writes), "record_kept": kept} if problem else {}))
    return {**out.model_dump(), "filled": sorted(filled), "kept": kept}


@router.get("/tickets/{name}/rca/runs", description="The analysis runs, newest first, and any re-analysis due")
def get_rca_runs(name: str, limit: int = Query(20, ge=1, le=MAX_RUNS), db: Session = Depends(get_db),
                 _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db), existed_or_new_session() as session:
        runs = session.exec(select(IncidentAnalysis)
                            .where(IncidentAnalysis.tenant_id == tid, IncidentAnalysis.incident_id == ticket.id)
                            .order_by(col(IncidentAnalysis.created_at).desc()).limit(limit)).all()
        history = []
        for run in runs:
            report = run.report or {}
            cause = report.get("probable_cause") or {}
            history.append(AnalysisRun(
                id=run.id, status="failed" if rca_analysis.is_interrupted(run) else run.status, trigger=run.trigger,
                requested_by=run.requested_by, created_at=_utc(run.created_at), finished_at=_utc(run.finished_at),
                alerts_count=run.alerts_count or 0, reason=(run.reason or {}).get("text"), title=report.get("title"),
                cause=cause.get("statement"), confidence=cause.get("confidence"), same_as=run.same_as))
        pending = reanalysis.pending_of(tid, ticket.id)
    return {"runs": history, "pending": {"due_at": _utc(pending.due_at),
                                         "reason": reanalysis.reason_of(pending.changes)["text"],
                                         "changes": pending.changes} if pending is not None else None}


# --- hints (avacom/api/routes/incident_hints.py) --------------------------------------------------------
class HintIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_HINT_CHARS * 2)
    question: str | None = Field(default=None, max_length=MAX_QUESTION_CHARS * 2)
    question_id: str | None = Field(default=None, pattern=r"^Q[1-9]$")
    analysis_id: UUID | None = None


class HintOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    text: str
    question: str | None = None
    question_id: str | None = None
    analysis_id: str | None = None
    created_by: str
    created_at: datetime.datetime

    @field_validator("created_at")
    @classmethod
    def _utc(cls, value):
        return _utc(value)


@router.get("/tickets/{name}/rca/hints", description="What people told the analysis: hints and answers")
def get_hints(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        return [HintOut.model_validate(h) for h in list_hints(tid, ticket.id)]


@router.post("/tickets/{name}/rca/hints", status_code=201,
             description="Tell the next analysis something; masked before it is stored, a lead, never evidence")
def post_hint(name: str, hint: HintIn, db: Session = Depends(get_db), _: bool = Depends(require_edit),
              actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        try:
            stored = add_hint(tid, ticket.id, actor, hint.text, question=hint.question,
                              analysis_id=hint.analysis_id, question_id=hint.question_id)
        except HintError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        out = HintOut.model_validate(stored)
    _audit(db, tid, actor, "rca.hint_add", ticket.id, hint_id=str(out.id))
    return out


@router.delete("/tickets/{name}/rca/hints/{hint_id}", status_code=204, description="Take a hint back")
def remove_hint(name: str, hint_id: UUID, db: Session = Depends(get_db), _: bool = Depends(require_edit),
                actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        if not delete_hint(tid, ticket.id, hint_id, actor):
            raise HTTPException(status_code=404, detail="Hint not found")
    _audit(db, tid, actor, "rca.hint_delete", ticket.id, hint_id=str(hint_id))


# --- similar past incidents and the resolution (avacom/api/routes/memory.py) ------------------------------
class ResolutionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cause_category: str | None = Field(default=None, max_length=40)
    note: str | None = Field(default=None, max_length=2000)
    rca_verdict: Literal["right", "partly", "wrong"] | None = None
    resolved_by: Literal["fix", "manual", "self"] | None = None
    fix_id: str | None = Field(default=None, max_length=40)


def _options() -> dict:
    return {"causes": [{"key": key, "label": causes.label(key), "description": text.split(": ", 1)[-1]}
                       for key, text in causes.CAUSES.items()],
            "verdicts": [{"key": key, "label": text} for key, text in causes.VERDICTS.items()],
            "resolved_by": [{"key": key, "label": text} for key, text in causes.RESOLVED_BY.items()],
            "shapes": sorted(causes.SHAPES)}


def _fix_choices(tid, ticket_id: int) -> list[dict]:
    with existed_or_new_session() as session:
        rows = session.exec(select(IncidentFix).where(IncidentFix.tenant_id == tid,
                                                      IncidentFix.incident_id == ticket_id)
                            .order_by(col(IncidentFix.created_at))).all()
        return [{"fix_id": str(f.id), "status": f.status, "prepared_at": f.created_at, "steps": len(f.steps or []),
                 "first_step": next((s.get("action") for s in f.steps or [] if s.get("action")), None)}
                for f in rows]


def _resolution(episode) -> dict | None:
    if episode is None:
        return None
    return {"episode_id": str(episode.id), "cause_category": episode.cause_category, "note": episode.note,
            "rca_verdict": episode.rca_verdict, "resolved_by": episode.resolved_by,
            "fix_id": episode.resolved_by_fix_id, "problem_shape": episode.problem_shape,
            "recorded_by": episode.recorded_by, "recorded_at": episode.recorded_at,
            "forgotten": episode.forgotten_at is not None}


@router.get("/tickets/{name}/rca/similar",
            description="The most similar past incidents, what resolved each, and the matching playbooks")
def get_similar(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        latest = rca_analysis.latest_analysis(tid, ticket.id)
        evidence = latest.evidence if latest and isinstance(latest.evidence, dict) else {}
        report = latest.report if latest and isinstance(latest.report, dict) else {}
        with existed_or_new_session() as session:
            incident = get_incident_by_id(tid, ticket.id, session=session)
            text = recall.query_text(incident, evidence, report)
            vector = embeddings.query_vector(tid, text)
            found = recall.recall(tid, incident, session, evidence=evidence, report=report, vector=vector)
            cards = [recall.as_card(item) for item in found]
        keys = [("shape", causes.shape_of(text))] + [
            key for card in cards for key in (("shape", card["problem_shape"]), ("cause", card["cause_category"]))]
        return {"items": cards, "playbooks": playbooks.playbooks_for(tid, keys), "embeddings": vector is not None}


@router.get("/tickets/{name}/rca/resolution", description="What people recorded when the ticket was resolved")
def get_resolution(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    with service.bound(db):
        incident = get_incident_by_id(tid, ticket.id)
        latest = rca_analysis.latest_analysis(tid, ticket.id)
        report = (latest.report if latest else None) or {}
        cause = report.get("probable_cause") if isinstance(report.get("probable_cause"), dict) else {}
        return {"incident_id": str(ticket.id), "status": incident.status,
                "resolution": _resolution(episodes.get_episode(tid, ticket.id)),
                "rca": {"title": report.get("title"), "cause": cause.get("statement"),
                        "confidence": cause.get("confidence")} if report else None,
                "fixes": _fix_choices(tid, ticket.id), "options": _options()}


@router.put("/tickets/{name}/rca/resolution",
            description="Record the confirmed cause, the RCA's verdict and the fix that resolved the ticket")
def put_resolution(name: str, resolution: ResolutionIn, db: Session = Depends(get_db),
                   _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    with service.bound(db):
        before = episodes.get_episode(tid, ticket.id)
        try:
            episode = episodes.record_resolution(tid, ticket.id, actor, **resolution.model_dump())
        except LookupError:
            raise HTTPException(status_code=404, detail="Ticket not found")
        except episodes.ResolutionError as exc:
            raise HTTPException(status_code=409 if "Resolve the incident" in str(exc) else 400, detail=str(exc))
        episodes.schedule_follow_up(tid, before, episode)
        out = episodes.as_dict(episode)
    _audit(db, tid, actor, "rca.resolution_record", ticket.id, episode_id=out.get("id"))
    return out


# --- fix (avacom/api/routes/incident_fix.py) ---------------------------------------------------------------
class StepChange(BaseModel):
    command: str | None = Field(default=None, max_length=2000)
    host: str | None = Field(default=None, max_length=255)


class Decision(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)
    change_ticket: str | None = Field(default=None, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


class Approval(Decision):
    revision: int  # the revision of the steps the approver saw


class StepDone(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


def _fix_out(fix) -> dict:
    return {"id": str(fix.id), "incident_id": fix.incident_id,
            "analysis_id": str(fix.analysis_id) if fix.analysis_id else None, "created_at": _utc(fix.created_at),
            "requested_by": fix.requested_by, "status": fix.status, "steps": fix.steps or [],
            "revision": fix.revision, "editors": fix.editors or [], "audit_sink": fix.audit_sink,
            "decided_by": fix.decided_by, "decided_at": _utc(fix.decided_at), "decision_comment": fix.decision_comment,
            "change_ticket": fix.change_ticket, "finished_at": _utc(fix.finished_at), "error": fix.error,
            "four_eyes": fixes.four_eyes_required(), "interrupted": fixes.is_interrupted(fix)}


def _fix_call(db: Session, tid, action, *args, **kwargs):
    if not service.fixes_enabled(tid):
        raise HTTPException(status_code=403, detail=FIXES_OFF)
    try:
        return action(*args, **kwargs)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc).capitalize())
    except fixes.FixError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/tickets/{name}/rca/fix", description="The latest fix plan")
def get_fix(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        fix = fixes.latest_fix(tid, ticket.id)
        return {"fix": _fix_out(fix) if fix else None, "enabled": service.fixes_enabled(tid)}


@router.post("/tickets/{name}/rca/fix", status_code=201, description="Prepare a fix plan from the RCA's steps")
def prepare_fix(name: str, db: Session = Depends(get_db), _: bool = Depends(require_edit),
                actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        return _fix_out(_fix_call(db, tid, fixes.prepare_fix, tid, ticket.id, actor))


@router.patch("/tickets/{name}/rca/fix/{fix_id}/steps/{number}", description="Change a step before approval")
def change_fix_step(name: str, fix_id: UUID, number: int, change: StepChange, db: Session = Depends(get_db),
                    _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        return _fix_out(_fix_call(db, tid, fixes.edit_step, tid, ticket.id, fix_id, number, actor,
                                  command=change.command, host=change.host))


@router.post("/tickets/{name}/rca/fix/{fix_id}/approve",
             description="Approve the fix (a person with Help Desk manage permission): its steps run in order")
def approve_fix(name: str, fix_id: UUID, decision: Approval, db: Session = Depends(get_db),
                _: bool = Depends(require_processes_manage), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        return _fix_out(_fix_call(db, tid, fixes.decide, tid, ticket.id, fix_id, actor, True, decision.comment,
                                  decision.change_ticket, decision.revision))


@router.post("/tickets/{name}/rca/fix/{fix_id}/reject", description="Reject the fix")
def reject_fix(name: str, fix_id: UUID, decision: Decision, db: Session = Depends(get_db),
               _: bool = Depends(require_processes_manage), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        return _fix_out(_fix_call(db, tid, fixes.decide, tid, ticket.id, fix_id, actor, False, decision.comment,
                                  decision.change_ticket))


@router.post("/tickets/{name}/rca/fix/{fix_id}/abort", description="Stop the fix: no further step runs")
def abort_fix(name: str, fix_id: UUID, decision: Decision, db: Session = Depends(get_db),
              _: bool = Depends(require_processes_manage), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        try:  # stopping is always allowed, even after fixes were turned off
            return _fix_out(fixes.abort(tid, ticket.id, fix_id, actor, decision.comment))
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc).capitalize())
        except fixes.FixError as exc:
            raise HTTPException(status_code=409, detail=str(exc))


@router.post("/tickets/{name}/rca/fix/{fix_id}/steps/{number}/done",
             description="Mark the step the fix waits for as done by a person")
def mark_fix_step_done(name: str, fix_id: UUID, number: int, done: StepDone, db: Session = Depends(get_db),
                       _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        return _fix_out(_fix_call(db, tid, fixes.mark_step_done, tid, ticket.id, fix_id, number, actor, done.comment))


# --- incident report (avacom/api/routes/incident_report.py) -----------------------------------------------
class StartIn(BaseModel):
    template: str = Field(default="pir", max_length=40)
    stage: Literal["initial", "final"] = "initial"


class RevisionIn(BaseModel):
    revision: int


class EditIn(RevisionIn):
    fields: dict = Field(default_factory=dict)
    stage: Literal["initial", "final"] | None = None


class AcceptIn(RevisionIn):
    keys: list[str] = Field(min_length=1, max_length=50)


class ApproveIn(RevisionIn):
    comment: str | None = Field(default=None, max_length=2000)


class ReturnIn(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


_VERSION_FIELDS = ("version", "template", "stage", "status", "created_by", "submitted_by", "approved_by")


def _summary(report) -> dict:
    return {**{f: getattr(report, f) for f in _VERSION_FIELDS}, "created_at": _utc(report.created_at),
            "approved_at": _utc(report.approved_at)}


def _report_out(report) -> dict:
    return {**_summary(report), "id": str(report.id), "incident_id": report.incident_id, "facts": report.facts or {},
            "facts_at": _utc(report.facts_at), "fields": report.fields or {}, "revision": report.revision,
            "updated_by": report.updated_by, "updated_at": _utc(report.updated_at), "editors": report.editors or [],
            "submitted_at": _utc(report.submitted_at), "review_comment": report.review_comment,
            "approved_digest": report.approved_digest, "ai_meta": report.ai_meta,
            "missing": lifecycle.missing(report), "unreviewed": lifecycle.unreviewed(report),
            "authors": lifecycle.authors(report), "four_eyes": lifecycle.four_eyes_required()}


def _report_call(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc).capitalize())
    except InvalidValue as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as exc:  # an unknown template
        raise HTTPException(status_code=422, detail=str(exc))
    except (lifecycle.ReportStateError, draft.DraftError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/tickets/{name}/rca/report", description="The incident report: its latest version and every version")
def get_report(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        found = lifecycle.versions(tid, ticket.id)
        return {"latest": _report_out(found[0]) if found else None, "versions": [_summary(r) for r in found],
                "templates": [templates.describe(t) for t in templates.TEMPLATES.values()],
                "ai_available": draft.available(tid)}


@router.get("/tickets/{name}/rca/report/{version}", description="One version of the incident report")
def get_report_version(name: str, version: int, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        return _report_out(_report_call(lifecycle.get_version, tid, ticket.id, version))


@router.post("/tickets/{name}/rca/report", status_code=201,
             description="Start the incident report, or its next version after an approved one")
def start_report(name: str, start: StartIn, db: Session = Depends(get_db), _: bool = Depends(require_edit),
                 actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        return _report_out(_report_call(lifecycle.create, tid, ticket.id, actor, start.template, start.stage))


@router.patch("/tickets/{name}/rca/report/{version}", description="Write or clear fields of a draft")
def edit_report(name: str, version: int, change: EditIn, db: Session = Depends(get_db),
                _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        return _report_out(_report_call(lifecycle.edit, tid, ticket.id, version, actor, change.revision,
                                        change.fields, change.stage))


@router.post("/tickets/{name}/rca/report/{version}/accept", description="Accept the AI's text of these fields")
def accept_report(name: str, version: int, accepted: AcceptIn, db: Session = Depends(get_db),
                  _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        return _report_out(_report_call(lifecycle.accept, tid, ticket.id, version, actor, accepted.revision,
                                        accepted.keys))


@router.post("/tickets/{name}/rca/report/{version}/facts", description="Read the ticket's facts again")
def refresh_report_facts(name: str, version: int, read: RevisionIn, db: Session = Depends(get_db),
                         _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        return _report_out(_report_call(lifecycle.refresh_facts, tid, ticket.id, version, actor, read.revision))


@router.post("/tickets/{name}/rca/report/{version}/draft",
             description="Have the AI draft the narrative fields no person wrote, from the masked facts")
def draft_report(name: str, version: int, read: RevisionIn, db: Session = Depends(get_db),
                 _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        if not draft.available(tid):
            raise HTTPException(status_code=503, detail=AI_NOT_CONFIGURED)
        report = _report_call(lifecycle.editable, tid, ticket.id, version, read.revision)
        drafted, meta = _report_call(draft.generate, tid, report)
        return _report_out(_report_call(lifecycle.apply_ai_draft, tid, ticket.id, version, actor, read.revision,
                                        drafted, meta))


@router.post("/tickets/{name}/rca/report/{version}/submit", description="Submit a draft for review")
def submit_report(name: str, version: int, read: RevisionIn, db: Session = Depends(get_db),
                  _: bool = Depends(require_edit), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        return _report_out(_report_call(lifecycle.submit, tid, ticket.id, version, actor, read.revision))


@router.post("/tickets/{name}/rca/report/{version}/return", description="Return a version in review to its authors")
def return_report(name: str, version: int, decision: ReturnIn, db: Session = Depends(get_db),
                  _: bool = Depends(require_processes_manage), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        return _report_out(_report_call(lifecycle.return_to_draft, tid, ticket.id, version, actor, decision.comment))


@router.post("/tickets/{name}/rca/report/{version}/approve",
             description="Approve the version in review; someone other than its authors must")
def approve_report(name: str, version: int, decision: ApproveIn, db: Session = Depends(get_db),
                   _: bool = Depends(require_processes_manage), actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        return _report_out(_report_call(lifecycle.approve, tid, ticket.id, version, actor, decision.revision,
                                        decision.comment))


@router.get("/tickets/{name}/rca/report/{version}/export",
            description="The version as a printable page (html, Save as PDF) or a Word file (docx)")
def export_report(name: str, version: int, format: Literal["html", "docx"] = Query(default="html"),
                  db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _report_ticket(db, tid, name)
    with service.bound(db):
        report = _report_call(lifecycle.get_version, tid, ticket.id, version)
        filename = f"incident-report-{ticket.id}-v{version}-{report.status}"
        if format == "docx":
            return Response(render_docx(report), media_type=DOCX,
                            headers={"Content-Disposition": f'attachment; filename="{filename}.docx"'})
        return Response(render_html(report), media_type="text/html; charset=utf-8",
                        headers={"Content-Disposition": f'inline; filename="{filename}.html"',
                                 "Content-Security-Policy": CONTENT_SECURITY_POLICY,
                                 "X-Content-Type-Options": "nosniff"})


# --- sending the RCA (avacom/api/routes/rca_delivery.py) --------------------------------------------------
# Avacom's routes are set up by an administrator over its providers; in CAIVA each connected Teams, Slack, Jira or
# ServiceNow connection is a route of its own, made on its first use and kept in step with the connection.
class DeliveryIn(BaseModel):
    connection_id: str = Field(min_length=1, max_length=20, pattern=r"^[0-9]+$")


def _delivery_out(item) -> dict:
    return {"id": str(item.id), "analysis_id": str(item.analysis_id) if item.analysis_id else None,
            "route_name": item.route_name, "provider_type": item.provider_type, "trigger": item.trigger,
            "status": item.status, "sent_by": item.sent_by, "sent_at": _utc(item.sent_at),
            "reference": item.reference, "link": item.link, "error": item.error,
            "unknown": delivery.is_unknown(item)}  # still "sending" long after the channel had to answer


def _route_for(tid, connection_id: str, actor: str):
    from .compat.providers import route_options

    channel = next((c for c in delivery.channels(tid) if c["provider_id"] == connection_id), None)
    if channel is None:
        raise delivery.NotFound("connection not found, or not connected")
    route = next((r for r in delivery.list_routes(tid) if r.provider_id == connection_id), None)
    return delivery.save_route(tid, actor, channel["name"], connection_id, route_options(tid, connection_id),
                               route_id=route.id if route else None)


@router.get("/tickets/{name}/rca/deliveries",
            description="The connections the RCA can be sent to, and where it was sent")
def get_deliveries(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        return {"channels": delivery.channels(tid),
                "deliveries": [_delivery_out(d) for d in delivery.list_deliveries(tid, ticket.id)]}


@router.post("/tickets/{name}/rca/deliveries", status_code=201,
             description="Send the latest RCA to a connected Teams, Slack, Jira or ServiceNow connection")
def send_rca(name: str, body: DeliveryIn, db: Session = Depends(get_db), _: bool = Depends(require_processes_manage),
             actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db):
        try:  # the delivery is recorded, audited and on the ticket's activity, sent or not (delivery.send)
            return _delivery_out(delivery.send(tid, ticket.id, _route_for(tid, body.connection_id, actor).id, actor))
        except delivery.NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc).capitalize())
        except delivery.InvalidRoute as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except delivery.DeliveryError as exc:
            raise HTTPException(status_code=409, detail=str(exc))


# --- fault map (avacom/api/routes/fault_map.py) ------------------------------------------------------------
@router.get("/tickets/{name}/rca/fault-map",
            description="The system the ticket hit, the component at fault and the root cause in brief")
def get_fault_map(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    from .compat.alerts import incident_alerts
    from .incident_report.facts import latest_rca
    from .rca.evidence import alert_host, incident_entities
    from .rca.fault_map import build_fault_map, surroundings
    from .compat.topology import blast_radius, load_graph

    tid = tenant_id(db)
    ticket = _ticket(db, tid, name)
    with service.bound(db), existed_or_new_session() as session:
        incident = get_incident_by_id(tid, ticket.id, session=session)
        alerts = incident_alerts(session, tid, ticket.id)
        latest = latest_rca(session, tid, ticket.id)
        graph = load_graph(tid, session=session)
        entities = incident_entities(incident, alerts)
        radius = blast_radius(graph, entities["services"], entities["hosts"])
        details = {}  # a CI has no category, tags or manufacturer the map reads
        read = {"id": latest.id, "report": latest.report,
                "evidence": latest.evidence if isinstance(latest.evidence, dict) else {}} if latest else None
        rows = [{"fingerprint": a.fingerprint, "name": str(a.name), "description": str(a.description or "")[:500],
                 "severity": str(a.severity), "status": str(a.status), "source": list(a.source or []),
                 "host": alert_host(a), "service": a.service, "category": None} for a in alerts]
        return build_fault_map(incident, rows, read, surroundings(graph, radius, details))


# --- settings (avacom/api/routes/rca_settings.py, memory settings) and the memory admin -------------------
class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rca_auto_major: StrictBool | None = None
    rca_fixes: StrictBool | None = None
    rca_drilldown: StrictBool | None = None
    rca_ai_chains: StrictBool | None = None
    rca_reanalyse_auto: StrictBool | None = None
    memory_embeddings: StrictBool | None = None
    memory_auto_playbooks: StrictBool | None = None


def _settings_out(tid) -> dict:
    memory = memory_settings.load(tid)
    return {**service.switches(tid), "drilldown_server_allows": drilldown.server_allows(),
            "memory_embeddings": memory.embeddings, "memory_auto_playbooks": memory.auto_playbooks,
            "ai_configured": ai_configured(tid)}


@router.get("/rca/settings", description="The tenant's AI root cause analysis switches")
def get_rca_settings(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    with service.bound(db):
        return _settings_out(tid)


@router.put("/rca/settings",
            description="Turn auto-RCA, fixes, the drill-down, AI chains, re-analysis or the memory options on/off")
def put_rca_settings(wanted: SettingsIn, db: Session = Depends(get_db), _: bool = Depends(require_settings_manage),
                     actor: str = Depends(current_user_email)):
    from .compat.db import get_tenant_config, write_tenant_config

    tid = tenant_id(db)
    changed = wanted.model_dump(exclude_none=True)
    with service.bound(db):
        before = _settings_out(tid)
        configuration = get_tenant_config(tid)
        configuration.update({k: v for k, v in changed.items() if k in service.SWITCHES})
        write_tenant_config(tid, configuration, updated_by=actor)
        if "memory_embeddings" in changed or "memory_auto_playbooks" in changed:
            current = memory_settings.load(tid)
            try:
                memory_settings.save(tid, memory_settings.MemorySettings(
                    embeddings=changed.get("memory_embeddings", current.embeddings),
                    embedding_model=current.embedding_model,
                    auto_playbooks=changed.get("memory_auto_playbooks", current.auto_playbooks)))
            except memory_settings.InvalidMemorySettings as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        after = _settings_out(tid)
    hd_audit(db, tenant_id=tid, actor_email=actor, action="rca.settings_update", entity="rca_settings",
             entity_id=tid, before={k: before[k] for k in changed}, after={k: after[k] for k in changed})
    db.commit()
    return after


@router.get("/rca/memory/episodes", description="The episodes in the similar-incident memory, latest first")
def list_episodes(forgotten: bool = False, q: str | None = Query(default=None, max_length=100),
                  limit: int = Query(default=50, ge=1, le=MAX_LISTED),
                  offset: int = Query(default=0, ge=0), db: Session = Depends(get_db),
                  _: bool = Depends(require_view_or_admin)):
    tid = tenant_id(db)
    with service.bound(db), existed_or_new_session() as session:
        query = select(IncidentEpisode).where(IncidentEpisode.tenant_id == tid,
                                              col(IncidentEpisode.forgotten_at).is_not(None) if forgotten
                                              else col(IncidentEpisode.forgotten_at).is_(None))
        words = (q or "").strip()
        if words:  # the ticket's name or number, what the RCA found, the cause people noted
            like = f"%{words}%"
            query = query.where(or_(IncidentEpisode.name.ilike(like), IncidentEpisode.problem_summary.ilike(like),
                                    IncidentEpisode.rca_cause.ilike(like), IncidentEpisode.note.ilike(like),
                                    IncidentEpisode.problem_shape.ilike(like),
                                    *([IncidentEpisode.incident_id == int(words.lstrip("#"))]
                                      if words.lstrip("#").isdigit() else [])))
        rows = session.exec(query.order_by(col(IncidentEpisode.created_at).desc()).offset(offset)
                            .limit(limit + 1)).all()
        return {"items": [episodes.as_dict(row) for row in rows[:limit]], "more": len(rows) > limit,
                "options": _options()}


@router.delete("/rca/memory/episodes/{episode_id}", description="Take an episode out of the memory")
def forget_episode(episode_id: UUID, db: Session = Depends(get_db), _: bool = Depends(require_settings_manage),
                   actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    with service.bound(db):
        with existed_or_new_session() as session:
            before = session.get(IncidentEpisode, episode_id)
            if before is None or before.tenant_id != tid:
                raise HTTPException(status_code=404, detail="Episode not found")
            session.expunge(before)
        episode = episodes.forget(tid, episode_id, actor)
        episodes.schedule_follow_up(tid, before, episode)
        out = episodes.as_dict(episode)
    _audit(db, tid, actor, "rca.episode_forget", before.incident_id, episode_id=str(episode_id))
    return out


@router.get("/rca/memory/playbooks", description="Every kind of problem and cause with episodes, and its playbook")
def list_playbooks(db: Session = Depends(get_db), _: bool = Depends(require_view_or_admin)):
    tid = tenant_id(db)
    with service.bound(db):
        return {"groups": playbooks.groups(tid), "min_episodes": playbooks.MIN_EPISODES}


@router.get("/rca/memory/backfill", description="How many resolved tickets the backfill would add to the memory")
def backfill_preview(db: Session = Depends(get_db), _: bool = Depends(require_view_or_admin)):
    tid = tenant_id(db)
    with service.bound(db), existed_or_new_session() as session:
        resolved = set(session.exec(select(Incident.id).where(Incident.tenant_id == tid,
                                                              Incident.status == IncidentStatus.RESOLVED.value)).all())
        known = set(session.exec(select(IncidentEpisode.incident_id).where(IncidentEpisode.tenant_id == tid)).all())
    return {"resolved": len(resolved), "missing": len(resolved - known)}


@router.post("/rca/memory/backfill", description="Build the episodes of tickets resolved before the memory existed")
def backfill_memory(db: Session = Depends(get_db), _: bool = Depends(require_settings_manage),
                    actor: str = Depends(current_user_email)):
    tid = tenant_id(db)
    with service.bound(db):
        counts = episodes.backfill(tid)
        counts["embedded"] = embeddings.embed_missing(tid)
    hd_audit(db, tenant_id=tid, actor_email=actor, action="rca.memory_backfill", entity="rca_memory",
             entity_id=tid, after={k: v for k, v in counts.items() if isinstance(v, int)})
    db.commit()
    return counts
