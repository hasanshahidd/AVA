# Ported from Avacom (avacom/memory/recall.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Recall: the past incidents most like this one, with what people learnt from each.

Candidates are the tenant's resolved incidents of the last WINDOW (at most
MAX_CANDIDATES, newest first) and, beyond those, up to MAX_RECORDED episodes
whose resolution people recorded; each with its episode when it has one. An
incident resolved before the memory existed still counts, by its name and
summary alone. Forgotten episodes never come back. The ranking is
``grc.modules.helpdesk_native.rca.memory.similarity``; the RCA gets the top MAX_RECALLED as I items, and
``memory_lines`` says in a few words what each one taught. A past incident stays
a lead, never proof: whatever it says, the RCA's evidence decides.
"""

import datetime
from dataclasses import dataclass

from sqlalchemy import and_
from sqlalchemy.orm import defer
from grc.modules.helpdesk_native.rca.compat.sql import col, select

from grc.modules.helpdesk_native.rca.compat.models import Incident, IncidentStatus
from grc.modules.helpdesk_native.rca.compat.models import IncidentEpisode
from grc.modules.helpdesk_native.rca.memory import causes, similarity
from grc.modules.helpdesk_native.rca.memory.episodes import hosts_of, problem_lines

WINDOW = datetime.timedelta(days=365)
MAX_CANDIDATES = 500
MAX_RECORDED = 300  # older episodes with a recorded resolution, beyond the newest candidates
MAX_RECALLED = 5
MAX_STEPS_SHOWN = 4


@dataclass
class Recalled:
    incident: Incident
    episode: IncidentEpisode | None
    score: similarity.Score


def _utcnow() -> datetime.datetime:
    return datetime.datetime.utcnow()


def query_text(incident, evidence: dict | None = None, report: dict | None = None) -> str:
    """What the incident being compared looks like: as an episode's problem, plus its RCA's cause if any."""
    cause = (report or {}).get("probable_cause") if isinstance((report or {}).get("probable_cause"), dict) else {}
    return "\n".join(problem_lines(incident, report, evidence) + [str(cause.get("statement") or "")])


def _candidates(session, tenant_id: str, incident_id, with_vectors: bool) -> list[tuple[Incident, IncidentEpisode | None]]:
    """The newest resolved incidents, and beyond them the episodes people recorded a resolution for (what they
    learnt is worth reaching further back for). Vectors are loaded only when they will be compared."""
    query = (select(Incident, IncidentEpisode)
             .outerjoin(IncidentEpisode, and_(IncidentEpisode.incident_id == Incident.id,
                                              IncidentEpisode.tenant_id == Incident.tenant_id))
             .where(Incident.tenant_id == tenant_id, Incident.id != incident_id,
                    Incident.status == IncidentStatus.RESOLVED.value,
                    Incident.creation_time >= _utcnow() - WINDOW,
                    col(IncidentEpisode.forgotten_at).is_(None)))
    if not with_vectors:
        query = query.options(defer(IncidentEpisode.embedding))
    rows = session.exec(query.order_by(col(Incident.creation_time).desc()).limit(MAX_CANDIDATES)).all()
    seen = {incident.id for incident, _ in rows}
    recorded = session.exec(query.where(col(IncidentEpisode.recorded_at).is_not(None))
                            .order_by(col(IncidentEpisode.recorded_at).desc()).limit(MAX_RECORDED)).all()
    return [(incident, episode) for incident, episode in rows] + [
        (incident, episode) for incident, episode in recorded if incident.id not in seen]


def _past_terms(incident: Incident, episode: IncidentEpisode | None) -> dict:
    if episode is not None and episode.terms:
        return episode.terms
    return similarity.terms("\n".join(problem_lines(incident, None, None)))


def _age_days(incident: Incident, episode: IncidentEpisode | None) -> float:
    moment = (episode.resolved_at if episode else None) or incident.last_seen_time or incident.creation_time
    if moment is None:
        return 0.0
    moment = moment.replace(tzinfo=None) if moment.tzinfo else moment
    return (_utcnow() - moment).total_seconds() / 86400


def recall(tenant_id: str, incident, session, evidence: dict | None = None, report: dict | None = None,
           limit: int = MAX_RECALLED, vector=None) -> list[Recalled]:
    """The most similar past incidents, best first. ``vector``: (model, embedding) of the incident being
    compared, when the tenant has embeddings on."""
    candidates = _candidates(session, tenant_id, incident.id, with_vectors=vector is not None)
    if not candidates:
        return []
    texts = similarity.text_scores(similarity.terms(query_text(incident, evidence, report)),
                                   [_past_terms(past, episode) for past, episode in candidates])
    query = similarity.Shape(str(incident.id), list(getattr(incident, "affected_services", None) or []),
                             hosts_of(evidence or {}), str(incident.rule_id) if incident.rule_id else None,
                             str(incident.same_incident_in_the_past_id)
                             if getattr(incident, "same_incident_in_the_past_id", None) else None)
    ranked = []
    for order, ((past, episode), text) in enumerate(zip(candidates, texts)):
        shape = similarity.Shape(str(past.id), list(past.affected_services or []),
                                 list(episode.hosts or []) if episode else [],
                                 str(past.rule_id) if past.rule_id else None)
        structure, reasons = similarity.structure_score(query, shape)
        embedding = (similarity.embedding_score(vector[1], episode.embedding)
                     if vector and episode is not None and episode.embedding_model == vector[0] else None)
        score = similarity.blend(text, embedding, structure, reasons, query.same_incident_id == str(past.id),
                                 _age_days(past, episode), episode.fix_outcome if episode else None,
                                 episode.rca_verdict if episode else None)
        if score.relevance >= similarity.MIN_RELEVANCE:
            ranked.append((-score.score, order, Recalled(past, episode, score)))
    return [item for _, _, item in sorted(ranked, key=lambda entry: entry[:2])[:limit]]


def _actions(fix: dict) -> str:
    steps = [step.get("action") for step in fix.get("steps") or [] if step.get("action")]
    shown = "; ".join(f"{n}. {action}" for n, action in enumerate(steps[:MAX_STEPS_SHOWN], 1))
    return shown + (f"; and {len(steps) - MAX_STEPS_SHOWN} more" if len(steps) > MAX_STEPS_SHOWN else "")


_DID_NOT_HELP = {"did_not_help": "ran but did not resolve it", "failed": "failed", "stopped": "was stopped"}


def memory_lines(episode: IncidentEpisode | None) -> list[str]:
    """What the episode adds to an I item, each line labelled for the AI."""
    if episode is None:
        return []
    lines = [f"kind: {episode.problem_shape}"] if episode.problem_shape != causes.UNCLASSIFIED else []
    if episode.cause_category or episode.note:
        cause = causes.label(episode.cause_category) if episode.cause_category else "not given"
        lines.append(f"cause confirmed by people after it was resolved: {cause}"
                     + (f" ({episode.note})" if episode.note else ""))
    if episode.rca_verdict == "wrong":
        lines.append("people judged its RCA wrong: its cause above is not what happened")
    elif episode.rca_verdict:
        lines.append(f"people judged its RCA {'partly right' if episode.rca_verdict == 'partly' else 'right'}")
    for fix in episode.fixes or []:
        if fix.get("outcome") == "worked":
            lines.append(f"fix that worked: {_actions(fix) or 'its fix'}")
        elif fix.get("outcome") == "ran":
            lines.append(f"fix that ran (not confirmed as what resolved it): {_actions(fix)}")
        elif fix.get("outcome") in _DID_NOT_HELP:
            step = f" at step {fix['failed_step']}" if fix.get("failed_step") else ""
            lines.append(f"did not help ({_DID_NOT_HELP[fix['outcome']]}{step}): {_actions(fix)}")
    if episode.resolved_by == "manual":
        lines.append("resolved by hand" + (" (see the confirmed cause)" if episode.note else ""))
    elif episode.resolved_by == "self":
        lines.append("it recovered by itself")
    return lines


def as_past(recalled: Recalled) -> dict:
    """The memory's part of an I item (``grc.modules.helpdesk_native.rca.rca.analysis._past_summary`` adds the rest)."""
    episode = recalled.episode
    return {
        "memory": memory_lines(episode),
        "episode_id": str(episode.id) if episode else None,
        "problem_shape": episode.problem_shape if episode else None,
        "cause_category": episode.cause_category if episode else None,
        "rca_verdict": episode.rca_verdict if episode else None,
        "fix_outcome": episode.fix_outcome if episode else None,
        "similarity": recalled.score.as_dict(),
    }


def as_card(recalled: Recalled) -> dict:
    """One "similar past incident" as the incident page shows it."""
    past, episode = recalled.incident, recalled.episode
    fixes = episode.fixes if episode else []
    return {
        "incident_id": str(past.id),
        "name": past.user_generated_name or past.ai_generated_name,
        "resolved_at": ((episode.resolved_at if episode else None) or past.end_time or past.last_seen_time),
        "services": list(past.affected_services or []),
        "episode_id": str(episode.id) if episode else None,
        "problem_shape": episode.problem_shape if episode else None,
        "problem_summary": episode.problem_summary if episode else None,
        "cause_category": episode.cause_category if episode else None,
        "cause_label": causes.label(episode.cause_category) if episode and episode.cause_category else None,
        "note": episode.note if episode else None,
        "rca_cause": episode.rca_cause if episode else None,
        "rca_verdict": episode.rca_verdict if episode else None,
        "resolved_by": episode.resolved_by if episode else None,
        "fix_outcome": episode.fix_outcome if episode else None,
        "fixes": [{key: fix.get(key) for key in ("fix_id", "status", "outcome", "failed_step", "steps",
                                                  "change_ticket", "finished_at")} for fix in fixes],
        "mttr_s": episode.mttr_s if episode else None,
        "similarity": recalled.score.as_dict(),
    }

