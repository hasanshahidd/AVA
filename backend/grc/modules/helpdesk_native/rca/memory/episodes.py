# Ported from Avacom (avacom/memory/episodes.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Episodes: what each resolved incident leaves in the memory.

An episode is built when an incident is resolved (``on_incident_event``), when
someone records its resolution (``record_resolution``: the cause people
confirmed, whether the RCA was right, which fix resolved it) and by the
backfill (``backfill``) for incidents resolved before. It holds:

- the problem in a few masked lines (``grc.modules.helpdesk_native.rca.rca.redaction`` with the tenant's
  masks) and its shape (``grc.modules.helpdesk_native.rca.memory.causes``), hosts and services;
- what the latest RCA said, and people's verdict on it;
- every fix of the incident from its audited record (``grc.modules.helpdesk_native.rca.rca.fix``), each
  with an outcome: worked (people said it resolved the incident), ran (it ran to
  the end, nobody confirmed it), did_not_help, failed, stopped, rejected or
  not_finished;
- MTTA and MTTR as the overview counts them, and the similarity representation.

Rebuilding keeps what people recorded. An episode an administrator forgot is
neither recalled nor rebuilt, until someone records the incident's resolution again.
"""

import datetime
import hashlib
import json
import logging
from grc.modules.helpdesk_native.rca.compat.threads import ThreadPoolExecutor  # copies the tenant context into its threads
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from grc.modules.helpdesk_native.rca.compat.sql import col, func, select

from grc.modules.helpdesk_native.rca.ai import settings as ai_settings
from grc.modules.helpdesk_native.rca.ai.settings import AIUnavailable
from grc.modules.helpdesk_native.rca.compat.db import add_audit, existed_or_new_session, get_incident_by_id
from grc.modules.helpdesk_native.rca.compat.models import ActionType
from grc.modules.helpdesk_native.rca.compat.models import AlertAudit
from grc.modules.helpdesk_native.rca.compat.models import Incident, IncidentStatus
from grc.modules.helpdesk_native.rca.compat.models import IncidentAnalysis
from grc.modules.helpdesk_native.rca.compat.models import IncidentFix, IncidentFixStatus
from grc.modules.helpdesk_native.rca.compat.models import IncidentEpisode
from grc.modules.helpdesk_native.rca.memory import causes, similarity
from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

MAX_SUMMARY_CHARS = 1500
MAX_NOTE_CHARS = 1000
MAX_ALERT_NAMES = 15
MAX_HOSTS = 30
_ACKNOWLEDGED = f"%to {IncidentStatus.ACKNOWLEDGED.value}"
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="incident-memory")
logger = logging.getLogger(__name__)
S = IncidentFixStatus


class ResolutionError(Exception):
    """What the request or the incident's state does not allow; the message is safe to show."""


def _utcnow() -> datetime.datetime:
    return datetime.datetime.utcnow()  # naive UTC, as the other tables store it


def masks(tenant_id: str) -> tuple[str, ...]:
    """What the tenant also has masked before text leaves for the AI (Settings → AI)."""
    try:
        settings = ai_settings.load(tenant_id)
    except AIUnavailable:
        return ()
    return settings.masks if settings else ()


def _one_line(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def clean_note(text: str | None) -> str | None:
    """A person's note, masked like a fix comment (credentials, cards, emails), on one line."""
    cleaned = _one_line(Redactor().text(str(text or "")), MAX_NOTE_CHARS)
    return cleaned or None


def _latest_analysis(session, tenant_id: str, incident_id: UUID) -> IncidentAnalysis | None:
    """The latest run with a report, else the latest run."""
    runs = session.exec(select(IncidentAnalysis).where(
        IncidentAnalysis.tenant_id == tenant_id, IncidentAnalysis.incident_id == incident_id)
        .order_by(col(IncidentAnalysis.created_at).desc()).limit(5)).all()
    return next((run for run in runs if run.report), runs[0] if runs else None)


def _alert_names(evidence: dict) -> list[str]:
    names = [str(alert.get("name") or "").strip() for alert in evidence.get("alerts") or [] if isinstance(alert, dict)]
    return list(dict.fromkeys(name for name in names if name))[:MAX_ALERT_NAMES]


def hosts_of(evidence: dict) -> list[str]:
    """The hosts the evidence names: its entities and its alerts."""
    entities = evidence.get("entities") if isinstance(evidence.get("entities"), dict) else {}
    hosts = [*(entities.get("hosts") or []),
             *(alert.get("host") for alert in evidence.get("alerts") or [] if isinstance(alert, dict))]
    return list(dict.fromkeys(str(host) for host in hosts if isinstance(host, str) and host.strip()))[:MAX_HOSTS]


def problem_lines(incident, report: dict | None, evidence: dict | None) -> list[str]:
    """What the problem looked like, unmasked: the incident, its RCA's title and summary, its alerts."""
    report, evidence = report or {}, evidence or {}
    name = getattr(incident, "user_generated_name", None) or getattr(incident, "ai_generated_name", None)
    lines = [name, getattr(incident, "user_summary", None), getattr(incident, "generated_summary", None),
             report.get("title"), report.get("summary"),
             " ".join(filter(None, [report.get("category"), report.get("component")])) or None]
    alerts = _alert_names(evidence)
    if alerts:
        lines.append("alerts: " + "; ".join(alerts))
    return [_one_line(line, 600) for line in lines if isinstance(line, str) and line.strip()]


def _fix_outcome(fix: IncidentFix, resolved_by: str | None, resolved_by_fix_id: str | None) -> str:
    if resolved_by == "fix" and resolved_by_fix_id == str(fix.id):
        return "worked"  # people said this fix resolved it, whatever its run did
    if fix.status == S.DONE.value:
        return "ran" if resolved_by is None else "did_not_help"
    return {S.FAILED.value: "failed", S.ABORTED.value: "stopped", S.REJECTED.value: "rejected"}.get(
        fix.status, "not_finished")


def _failed_step(steps: list[dict]) -> int | None:
    return next((step.get("number") for step in steps if step.get("status") == "failed"), None)


def fixes_of(session, tenant_id: str, incident_id: UUID, resolved_by: str | None = None,
             resolved_by_fix_id: str | None = None) -> list[dict]:
    """Every fix of the incident from its audited record, oldest first, each with its outcome."""
    rows = session.exec(select(IncidentFix).where(IncidentFix.tenant_id == tenant_id,
                                                  IncidentFix.incident_id == incident_id)
                        .order_by(col(IncidentFix.created_at))).all()
    fixes = []
    for fix in rows:
        steps = [step for step in fix.steps or [] if isinstance(step, dict)]
        fixes.append({
            "fix_id": str(fix.id), "status": fix.status,
            "outcome": _fix_outcome(fix, resolved_by, resolved_by_fix_id),
            "prepared_at": fix.created_at.isoformat() + "Z" if fix.created_at else None,
            "finished_at": fix.finished_at.isoformat() + "Z" if fix.finished_at else None,
            "requested_by": fix.requested_by, "decided_by": fix.decided_by, "change_ticket": fix.change_ticket,
            "failed_step": _failed_step(steps),
            "steps": [{"number": step.get("number"), "action": _one_line(step.get("action"), 300),
                       "command": _one_line(step.get("command"), 300), "host": step.get("host") or "",
                       "status": step.get("status")} for step in steps],
        })
    return fixes


def overall_outcome(fixes: list[dict], resolved_by: str | None) -> str:
    """worked, ran, did_not_help, rejected or none; a manual fix or a recovery counts as worked."""
    outcomes = {fix["outcome"] for fix in fixes}
    if "worked" in outcomes or resolved_by in ("manual", "self"):
        return "worked"
    if "ran" in outcomes:
        return "ran"
    if outcomes & {"did_not_help", "failed", "stopped"}:
        return "did_not_help"
    return "rejected" if "rejected" in outcomes else "none"


def _times(session, tenant_id: str, incident: Incident) -> tuple[int | None, int | None]:
    """MTTA and MTTR in seconds, as the overview counts them: from the incident's creation to its first
    acknowledgement, and to its end (or when it was last seen)."""
    created = incident.creation_time
    acknowledged = session.exec(select(func.min(AlertAudit.timestamp)).where(
        AlertAudit.tenant_id == tenant_id, AlertAudit.fingerprint == str(incident.id),
        AlertAudit.action == ActionType.INCIDENT_STATUS_CHANGE.value,
        col(AlertAudit.description).like(_ACKNOWLEDGED))).first() or getattr(incident, "acknowledged_at", None)
    ended = incident.end_time or incident.last_seen_time

    def seconds(moment) -> int | None:
        if not created or not moment:
            return None
        moment = moment.replace(tzinfo=None) if moment.tzinfo else moment
        value = int((moment - created).total_seconds())
        return value if value >= 0 else None  # a clock that ran backwards says nothing

    return seconds(acknowledged), seconds(ended)


def similarity_text(episode: IncidentEpisode) -> str:
    """What the similarity compares: the problem, the RCA's cause and people's note."""
    return "\n".join(filter(None, [episode.problem_summary, episode.rca_cause, episode.note]))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _apply(episode: IncidentEpisode, session, tenant_id: str, incident: Incident) -> None:
    """Fill the episode from the incident, its latest RCA and its fixes; what people recorded stays."""
    analysis = _latest_analysis(session, tenant_id, incident.id)
    report = analysis.report if analysis and isinstance(analysis.report, dict) else {}
    evidence = analysis.evidence if analysis and isinstance(analysis.evidence, dict) else {}
    cause = report.get("probable_cause") if isinstance(report.get("probable_cause"), dict) else {}
    redact = Redactor(extra=masks(tenant_id))
    summary = _one_line(redact.text("\n".join(problem_lines(incident, report, evidence))), MAX_SUMMARY_CHARS)
    before = similarity_text(episode)
    episode.resolved_at = incident.end_time or incident.last_seen_time or episode.resolved_at
    episode.name = _one_line(redact.text(incident.user_generated_name or incident.ai_generated_name or ""), 300) or None
    episode.problem_summary = summary
    episode.hosts = hosts_of(evidence)
    episode.services = [str(s) for s in incident.affected_services or [] if isinstance(s, str) and s.strip()]
    episode.rule_id = str(incident.rule_id) if incident.rule_id else None
    episode.same_incident_id = str(incident.same_incident_in_the_past_id) if incident.same_incident_in_the_past_id \
        else None
    episode.analysis_id = str(analysis.id) if analysis and report else None
    episode.rca_title = _one_line(redact.text(str(report.get("title") or "")), 300) or None
    episode.rca_cause = _one_line(redact.text(str(cause.get("statement") or "")), 1000) or None
    episode.rca_category = report.get("category") if isinstance(report.get("category"), str) else None
    episode.rca_confidence = cause.get("confidence") if isinstance(cause.get("confidence"), str) else None
    episode.fixes = fixes_of(session, tenant_id, incident.id, episode.resolved_by, episode.resolved_by_fix_id)
    episode.fix_outcome = overall_outcome(episode.fixes, episode.resolved_by)
    episode.mtta_s, episode.mttr_s = _times(session, tenant_id, incident)
    if not episode.shape_set_by:
        episode.problem_shape = causes.shape_of("\n".join([summary, episode.rca_cause or "", episode.note or ""]))
    text = similarity_text(episode)
    episode.terms = similarity.terms(text)
    if _digest(text) != _digest(before):
        episode.embedding, episode.embedding_model = None, None  # the text changed: embed it again


def _episode(session, tenant_id: str, incident_id: UUID, lock: bool = False) -> IncidentEpisode | None:
    query = select(IncidentEpisode).where(IncidentEpisode.tenant_id == tenant_id,
                                          IncidentEpisode.incident_id == incident_id)
    return session.exec(query.with_for_update() if lock else query).first()


# what an episode says: a rebuild that changes none of it leaves the episode (and its playbooks) as they were
_CONTENT = ("resolved_at", "name", "problem_summary", "problem_shape", "shape_set_by", "hosts", "services", "rule_id",
            "same_incident_id", "cause_category", "note", "rca_verdict", "resolved_by", "resolved_by_fix_id",
            "analysis_id", "rca_title", "rca_cause", "rca_category", "rca_confidence", "fixes", "fix_outcome",
            "mtta_s", "mttr_s", "forgotten_at", "recorded_at")
WRITE_ATTEMPTS = 3


def _content(episode: IncidentEpisode | None) -> str | None:
    if episode is None:
        return None
    return _digest(json.dumps([getattr(episode, name) for name in _CONTENT], default=str, sort_keys=True))


def _write(tenant_id: str, incident_id: UUID | str, change, source: str) -> IncidentEpisode | None:
    """Load the incident's episode (locked where the database can), let ``change(session, incident, episode)``
    fill it (or return None to leave it), and store it when its content changed. A resolve's background build
    and an operator's record can run at once: the one that loses the insert retries on the unique
    constraint, and a build never stores fixes worked out before a resolution recorded meanwhile."""
    for _ in range(WRITE_ATTEMPTS):
        with existed_or_new_session() as session:
            incident = get_incident_by_id(tenant_id, incident_id, session=session)
            if incident is None:
                raise LookupError("incident not found")
            current = _episode(session, tenant_id, incident.id, lock=True)
            before, recorded = _content(current), current.recorded_at if current else None
            episode = change(session, incident, current)
            if episode is None:
                return None
            if _content(episode) == before:
                session.rollback()  # nothing new: the episode and its playbooks stay as they are
                return get_episode(tenant_id, incident.id)
            if source != "capture" and current is not None:
                with session.no_autoflush:  # what the database holds now, not this build
                    stored = session.exec(select(IncidentEpisode.recorded_at)
                                          .where(IncidentEpisode.id == current.id)).first()
                if stored != recorded:
                    session.rollback()  # someone recorded the resolution meanwhile: build again from it
                    continue
            episode.source, episode.updated_at = source, _utcnow()
            session.add(episode)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()  # another writer inserted it first: update theirs
                continue
            session.refresh(episode)
            session.expunge(episode)
            return episode
    raise ResolutionError("The episode changed meanwhile; try again.")


def build_episode(tenant_id: str, incident_id: UUID | str, source: str = "resolve") -> IncidentEpisode | None:
    """Build or rebuild the episode of a resolved incident; None when the incident is unknown or not
    resolved, or its episode was forgotten."""

    def change(session, incident, episode):
        if incident.status != IncidentStatus.RESOLVED.value or (episode is not None and episode.forgotten_at):
            return None
        episode = episode or IncidentEpisode(tenant_id=tenant_id, incident_id=incident.id)
        _apply(episode, session, tenant_id, incident)
        return episode

    try:
        return _write(tenant_id, incident_id, change, source)
    except LookupError:
        return None


def get_episode(tenant_id: str, incident_id: UUID | str, session=None) -> IncidentEpisode | None:
    with existed_or_new_session(session) as session:
        episode = _episode(session, tenant_id, int(str(incident_id)))
        if episode is not None:
            session.expunge(episode)
        return episode


def _check(cause_category, rca_verdict, resolved_by, fix_id, fix_ids: set[str]) -> None:
    if cause_category is not None and cause_category not in causes.CAUSES:
        raise ResolutionError(f"Unknown cause category: {_one_line(cause_category, 40)}.")
    if rca_verdict is not None and rca_verdict not in causes.VERDICTS:
        raise ResolutionError("The RCA verdict is right, partly or wrong.")
    if resolved_by is not None and resolved_by not in causes.RESOLVED_BY:
        raise ResolutionError("What resolved it is fix, manual or self.")
    if resolved_by == "fix" and fix_id not in fix_ids:
        raise ResolutionError("Name one of this incident's fixes.")
    if resolved_by != "fix" and fix_id:
        raise ResolutionError("A fix is named only when a fix resolved it.")


def _describe(user: str, episode: IncidentEpisode) -> str:
    parts = [f"cause: {causes.label(episode.cause_category)}" if episode.cause_category else "",
             f"the RCA was {'partly right' if episode.rca_verdict == 'partly' else episode.rca_verdict}"
             if episode.rca_verdict else "",
             {"fix": "resolved by its fix", "manual": "resolved by hand", "self": "it recovered by itself"}.get(
                 episode.resolved_by or "", "")]
    shown = "; ".join(part for part in parts if part)
    return f"{user} recorded the resolution" + (f": {shown}" if shown else "")


def record_resolution(tenant_id: str, incident_id: UUID | str, user: str, cause_category: str | None = None,
                      note: str | None = None, rca_verdict: str | None = None, resolved_by: str | None = None,
                      fix_id: str | None = None, problem_shape: str | None = None,
                      restore: bool = False) -> IncidentEpisode:
    """What people confirmed once the incident was resolved; every field may be left out and changed
    later. A forgotten episode stays out of the memory unless ``restore`` (an administrator's choice).
    Raises LookupError and ResolutionError."""
    if problem_shape is not None and not causes.valid_shape(problem_shape):
        raise ResolutionError("A problem shape is a few lower-case words joined by hyphens: disk-full.")

    def change(session, incident, episode):
        if incident.status != IncidentStatus.RESOLVED.value:
            raise ResolutionError("Resolve the incident first; its resolution is recorded after that.")
        fix_ids = {str(fix_id_) for fix_id_ in session.exec(select(IncidentFix.id).where(
            IncidentFix.tenant_id == tenant_id, IncidentFix.incident_id == incident.id)).all()}
        _check(cause_category, rca_verdict, resolved_by, fix_id, fix_ids)
        episode = episode or IncidentEpisode(tenant_id=tenant_id, incident_id=incident.id)
        episode.cause_category, episode.note, episode.rca_verdict = cause_category, clean_note(note), rca_verdict
        episode.resolved_by, episode.resolved_by_fix_id = resolved_by, fix_id if resolved_by == "fix" else None
        if problem_shape is not None:
            episode.problem_shape, episode.shape_set_by = problem_shape, user
        episode.recorded_by, episode.recorded_at = user, _utcnow()
        if restore:
            episode.forgotten_at = episode.forgotten_by = None
        _apply(episode, session, tenant_id, incident)
        add_audit(tenant_id, str(incident.id), user, ActionType.INCIDENT_RESOLUTION, _describe(user, episode),
                  session=session, commit=False)
        return episode

    return _write(tenant_id, incident_id, change, "capture")


def forget(tenant_id: str, episode_id: UUID | str, user: str) -> IncidentEpisode:
    """Take an episode out of the memory: no RCA or operator sees it again, no backfill rebuilds it."""
    with existed_or_new_session() as session:
        episode = session.get(IncidentEpisode, UUID(str(episode_id)))
        if episode is None or episode.tenant_id != tenant_id:
            raise LookupError("episode not found")
        episode.forgotten_at, episode.forgotten_by = _utcnow(), user
        episode.embedding = episode.embedding_model = None
        session.add(episode)
        session.commit()
        session.refresh(episode)
        session.expunge(episode)
        return episode


def backfill(tenant_id: str | None = None, rebuild: bool = False) -> dict:
    """Episodes for incidents resolved before the memory existed. Idempotent: an incident with an
    episode is left as it is unless ``rebuild``; a forgotten one always."""
    counts = {"built": 0, "rebuilt": 0, "unchanged": 0, "forgotten": 0}
    with existed_or_new_session() as session:
        query = select(Incident.tenant_id, Incident.id).where(Incident.status == IncidentStatus.RESOLVED.value)
        if tenant_id:
            query = query.where(Incident.tenant_id == tenant_id)
        incidents = session.exec(query.order_by(col(Incident.creation_time))).all()
        known = select(IncidentEpisode.tenant_id, IncidentEpisode.incident_id, IncidentEpisode.forgotten_at)
        if tenant_id:
            known = known.where(IncidentEpisode.tenant_id == tenant_id)
        existing = {(row.tenant_id, row.incident_id): row.forgotten_at for row in session.exec(known).all()}
    for tenant, incident_id in incidents:
        key = (tenant, incident_id)
        if key in existing and existing[key] is not None:
            counts["forgotten"] += 1
        elif key in existing and not rebuild:
            counts["unchanged"] += 1
        else:
            try:
                built = build_episode(tenant, incident_id, source="backfill")
            except Exception:  # one incident must not stop the others
                logger.exception("could not build an episode", extra={"incident_id": str(incident_id)})
                counts["failed"] = counts.get("failed", 0) + 1
                continue
            if built is not None:
                counts["rebuilt" if key in existing else "built"] += 1
    return counts


def _status(incident_dto) -> str:
    status = getattr(incident_dto, "status", None)
    return str(getattr(status, "value", status) or "")


def follow_up(tenant_id: str, before: IncidentEpisode | None, after: IncidentEpisode | None) -> None:
    """After an episode changed: embed it (when the tenant has embeddings on) and bring the playbooks of
    its old and new groups up to date."""
    from grc.modules.helpdesk_native.rca.memory import embeddings, playbooks

    try:
        if after is not None and after.forgotten_at is None:
            embeddings.embed_episode(tenant_id, after.id)
        playbooks.after_change(tenant_id, [before, after])
    except Exception:
        logger.exception("could not follow up a changed episode", extra={"tenant_id": tenant_id})


def remember(tenant_id: str, incident_id: UUID | str, source: str = "resolve") -> None:
    """Build the episode of a resolved incident, then follow it up (background work)."""
    try:
        before = get_episode(tenant_id, incident_id)
        episode = build_episode(tenant_id, incident_id, source=source)
        if episode is not None:
            follow_up(tenant_id, before, episode)
    except Exception:
        logger.exception("could not remember a resolved incident", extra={"incident_id": str(incident_id)})


def _submit(work, *args, submit=None) -> None:
    try:
        (submit or _executor.submit)(work, *args)
    except Exception:
        logger.exception("could not schedule the memory's background work")


def schedule(tenant_id: str, incident_id: UUID | str, source: str = "resolve", submit=None) -> None:
    _submit(remember, tenant_id, incident_id, source, submit=submit)


def schedule_follow_up(tenant_id: str, before: IncidentEpisode | None, after: IncidentEpisode | None,
                       submit=None) -> None:
    _submit(follow_up, tenant_id, before, after, submit=submit)


def on_incident_event(tenant_id: str, incident_dto, action: str) -> None:
    """Called for every incident change: a resolved incident leaves (or updates) its episode."""
    if action == "updated" and _status(incident_dto) == IncidentStatus.RESOLVED.value:
        schedule(tenant_id, incident_dto.id)


def as_dict(episode: IncidentEpisode) -> dict:
    """The episode as the API shows it (without the similarity representation)."""
    data = json.loads(episode.model_dump_json(exclude={"terms", "embedding"}))
    data["has_embedding"] = bool(episode.embedding)
    return data
