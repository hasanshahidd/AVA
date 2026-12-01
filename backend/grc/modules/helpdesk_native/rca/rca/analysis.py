# Ported from Avacom (avacom/rca/analysis.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Run an incident's analysis in the background, and keep every run.

A run collects the evidence (Phase 6.3), stores it, then has the AI write the
root cause analysis from it (Phase 6.4), with similar past incidents to compare.
It starts when an incident is created, after AVACOM_INCIDENT_ANALYSIS_DELAY_S
(default 60 s, so the alerts that open an incident together are in), or when
someone asks for one. Runs happen in a small thread pool of this process. One
run per incident goes at a time, across workers; a run still marked running
after STALE_AFTER (its process stopped) no longer blocks a new one. AVACOM_INCIDENT_ANALYSIS_AUTO=false turns the automatic runs
off; AVACOM_RCA_MAX_PER_HOUR (default 30) caps the AI analyses per tenant.
When an automatic run has an RCA, it is sent along the automatic routes (Phase 6.5). As the incident
grows, ``grc.modules.helpdesk_native.rca.rca.reanalysis`` analyses it again, and sends the new RCA only when its finding changed.
While it writes, the AI may ask the evidence sources for more (Phase 6.9, ``grc.modules.helpdesk_native.rca.rca.drilldown``); what
it fetched is stored with the evidence. What people told the incident (hints, the on-call's answers) is read
when the run starts and stored with the evidence as its leads (``grc.modules.helpdesk_native.rca.rca.leads``).
"""

import datetime
import logging
import os
import threading
from grc.modules.helpdesk_native.rca.compat.threads import ThreadPoolExecutor  # copies the tenant context into its threads
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError
from grc.modules.helpdesk_native.rca.compat.sql import col, select

from grc.modules.helpdesk_native.rca.compat.models import Incident

from grc.modules.helpdesk_native.rca.ai import settings as ai_settings
from grc.modules.helpdesk_native.rca.ai.settings import AIUnavailable
from grc.modules.helpdesk_native.rca.compat.collector import EvidenceBl
from grc.modules.helpdesk_native.rca.compat.db import (
    existed_or_new_session,
    get_incident_alerts_by_incident_id,
    get_incident_by_id,
    get_tenant_config,
)
from grc.modules.helpdesk_native.rca.compat.models import (
    AUTOMATIC_TRIGGERS,
    IncidentAnalysis,
    IncidentAnalysisStatus,
    IncidentAnalysisTrigger,
    with_report,
)
from grc.modules.helpdesk_native.rca.compat.alerts import convert_db_alerts_to_dto_alerts
from grc.modules.helpdesk_native.rca.memory import embeddings, recall
from grc.modules.helpdesk_native.rca.rca import delivery, drilldown, hints, reanalysis
from grc.modules.helpdesk_native.rca.rca.correlation import load_topology
from grc.modules.helpdesk_native.rca.rca.evidence import collect_evidence
from grc.modules.helpdesk_native.rca.rca.leads import with_leads
from grc.modules.helpdesk_native.rca.rca.report import ReportError, ai_configured, chains_by_ai, generate_report

# a run takes at most about 14 minutes: the sources' answers (30 s, then the baselines', the dependencies' and a
# cut answer's start again together: 30 s), the
# drill-down (AVACOM_RCA_DRILLDOWN_SECONDS, at most 300 s, plus a request that started before its end: 120 s
# and one retry) and the RCA's request (120 s and one retry). Still running after this, its process stopped.
STALE_AFTER = datetime.timedelta(minutes=15)
MAX_ALERTS_READ = 1000
MAX_WAITING_AUTO = 100           # automatic runs waiting to start; beyond that new incidents are skipped
_TRUTHY = {"1", "true", "yes", "on"}
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="incident-analysis")
_waiting_auto = 0
_waiting_lock = threading.Lock()
logger = logging.getLogger(__name__)


class AnalysisInProgress(Exception):
    def __init__(self, analysis: IncidentAnalysis):
        super().__init__(f"an analysis of incident {analysis.incident_id} is already running")
        self.analysis = analysis


def auto_enabled() -> bool:
    return os.environ.get("AVACOM_INCIDENT_ANALYSIS_AUTO", "true").strip().lower() in _TRUTHY


def max_reports_per_hour() -> int:
    try:
        return max(0, int(os.environ.get("AVACOM_RCA_MAX_PER_HOUR", "30")))
    except ValueError:
        return 30


def auto_delay_s() -> float:
    try:
        return max(0.0, float(os.environ.get("AVACOM_INCIDENT_ANALYSIS_DELAY_S", "60")))
    except ValueError:
        return 60.0


def _utcnow() -> datetime.datetime:
    return datetime.datetime.utcnow()  # naive UTC, as the other tables store it


def latest_analysis(tenant_id: str, incident_id: UUID | str, session=None) -> IncidentAnalysis | None:
    with existed_or_new_session(session) as session:
        return session.exec(
            select(IncidentAnalysis)
            .where(IncidentAnalysis.tenant_id == tenant_id, IncidentAnalysis.incident_id == int(str(incident_id)))
            .order_by(col(IncidentAnalysis.created_at).desc())
            .limit(1)
        ).first()


def _release_stale(session, key: str) -> None:
    """A run that ended, or whose process stopped (STALE_AFTER), no longer holds its incident."""
    session.execute(update(IncidentAnalysis).where(
        IncidentAnalysis.live_for == key,
        or_(IncidentAnalysis.status != IncidentAnalysisStatus.RUNNING.value,
            IncidentAnalysis.created_at < _utcnow() - STALE_AFTER)).values(live_for=None))


def start_analysis(tenant_id: str, incident_id: UUID | str, trigger: IncidentAnalysisTrigger,
                   requested_by: str | None = None, submit=None, reason: dict | None = None) -> IncidentAnalysis:
    """Record a new run and start it. Raises LookupError for an unknown incident and
    AnalysisInProgress while another run of the same incident is going: a run holds its incident
    (``live_for``, a unique column) until it ends, so of two workers starting one at once, one wins.
    ``reason``: what changed, for a re-analysis (``grc.modules.helpdesk_native.rca.rca.reanalysis``)."""
    with existed_or_new_session() as session:
        incident = get_incident_by_id(tenant_id, incident_id, session=session)
        if incident is None:
            raise LookupError(f"incident {incident_id} not found")
        current = latest_analysis(tenant_id, incident.id, session=session)
        if (current is not None and current.status == IncidentAnalysisStatus.RUNNING.value
                and _utcnow() - current.created_at < STALE_AFTER):
            raise AnalysisInProgress(current)
        key = str(incident.id)
        _release_stale(session, key)
        analysis = IncidentAnalysis(tenant_id=tenant_id, incident_id=incident.id, trigger=trigger.value,
                                    requested_by=requested_by, alerts_count=incident.alerts_count or 0,
                                    reason=reason, live_for=key)
        session.add(analysis)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()  # another worker's run started in between
            live = session.exec(select(IncidentAnalysis).where(IncidentAnalysis.live_for == key)).first()
            if live is None:
                raise
            raise AnalysisInProgress(live) from None
        session.refresh(analysis)
        session.expunge(analysis)
    try:
        (submit or _executor.submit)(run_analysis, tenant_id, analysis.id)
    except Exception:
        _mark_failed(analysis.id, "the analysis could not be started")
        raise
    return analysis


def is_interrupted(analysis: IncidentAnalysis) -> bool:
    """Still marked running long after it started: its process stopped (a restart)."""
    return analysis.status == IncidentAnalysisStatus.RUNNING.value and _utcnow() - analysis.created_at >= STALE_AFTER


def _incident_alerts(tenant_id: str, incident_id: UUID, session) -> list:
    alerts, _ = get_incident_alerts_by_incident_id(tenant_id, incident_id, limit=MAX_ALERTS_READ, offset=0,
                                                   session=session)
    return convert_db_alerts_to_dto_alerts(alerts, session=session)


_INCIDENT_FIELDS = ("id", "tenant_id", "user_generated_name", "ai_generated_name", "user_summary", "status",
                    "start_time", "last_seen_time", "creation_time", "affected_services", "alerts_count",
                    "same_incident_in_the_past_id", "rule_id", "generated_summary", "incident_type")


def _snapshot(incident: Incident) -> SimpleNamespace:
    """What a run needs of the incident, readable after its session is closed."""
    return SimpleNamespace(**{field: getattr(incident, field, None) for field in _INCIDENT_FIELDS})


def _past_summary(tenant_id: str, past: Incident, session) -> dict:
    latest = latest_analysis(tenant_id, past.id, session=session)
    report = (latest.report if latest else None) or {}
    return {
        "incident_id": str(past.id),
        "name": past.user_generated_name or past.ai_generated_name,
        "status": past.status,
        "last_seen": past.last_seen_time.isoformat() if past.last_seen_time else None,
        "services": list(past.affected_services or []),
        "summary": past.user_summary or past.generated_summary,
        "cause": (report.get("probable_cause") or {}).get("statement"),
        "fix": [step.get("action") for step in report.get("fix_steps") or [] if step.get("action")],
    }


def similar_past_incidents(tenant_id: str, incident: Incident, session, evidence: dict | None = None,
                           vector=None) -> list[dict]:
    """The resolved incidents most like this one (``grc.modules.helpdesk_native.rca.memory.recall``): by their text, the services,
    hosts and rule they share, people's "same incident" link, how recent they are and whether their fix
    worked; each with the cause people confirmed, their verdict on its RCA and the fixes that worked or not.
    ``vector``: the incident's embedding, when the tenant has embeddings on."""
    chosen = recall.recall(tenant_id, incident, session, evidence=evidence, vector=vector)
    return [{"id": f"I{number}", **_past_summary(tenant_id, item.incident, session), **recall.as_past(item)}
            for number, item in enumerate(chosen, 1)]


def _reports_last_hour(tenant_id: str, session) -> int:
    """AI analyses asked for in the last hour: done, failed or still running (each costs)."""
    since = _utcnow() - datetime.timedelta(hours=1)
    metas = session.exec(select(IncidentAnalysis.report_meta).where(
        IncidentAnalysis.tenant_id == tenant_id, IncidentAnalysis.created_at >= since)).all()
    return sum(1 for meta in metas if meta)


def _update(analysis_id: UUID, **fields) -> None:
    with existed_or_new_session() as session:
        analysis = session.get(IncidentAnalysis, analysis_id)
        for name, value in fields.items():
            setattr(analysis, name, value)
        session.add(analysis)
        session.commit()


def _stored_report(tenant_id: str, incident_id: str) -> dict | None:
    latest = latest_analysis(tenant_id, incident_id)
    return latest.report if latest else None


def _masks(tenant_id: str) -> tuple[str, ...]:
    """What the tenant also has masked before evidence leaves for the AI (Settings → AI)."""
    return hints.tenant_masks(tenant_id)  # () when the AI cannot load: it does not run then


def drilldown_tools(tenant_id: str, evidence: dict, past: list[dict]) -> drilldown.DrillDown | None:
    """The tools the AI may use to ask for more evidence; None when the drill-down is off."""
    limits = drilldown.Limits.from_env()
    if not limits.rounds or not drilldown.enabled(tenant_id, get_tenant_config):
        return None
    return drilldown.DrillDown(evidence, past,
                               collect=EvidenceBl(tenant_id, timeout_s=drilldown.SOURCE_TIMEOUT_S).collect,
                               topology=load_topology(tenant_id),
                               past_report=lambda incident_id: _stored_report(tenant_id, incident_id), limits=limits,
                               masks=_masks(tenant_id))


def _how_to_write(tenant_id: str) -> dict:
    """What the tenant chose for how the RCA is written; a configuration that cannot be read means today's way."""
    try:
        return {"ai_chains": True} if chains_by_ai(get_tenant_config(tenant_id)) else {}
    except Exception:
        logger.exception("could not read the tenant's RCA settings", extra={"tenant_id": tenant_id})
        return {}


def _not_set_up(tenant_id: str) -> str:
    try:
        settings = ai_settings.load(tenant_id)
    except AIUnavailable as exc:
        return f"{exc} Only the evidence was collected."
    if settings is not None and not settings.ready:
        return "The AI service has no API key (Administration → AI provider), so only the evidence was collected."
    return "AI is not set up (OPENAI_API_KEY), so only the evidence was collected."


def _write_report(tenant_id: str, incident, evidence: dict, analysis_id: UUID, write) -> tuple:
    """(report, how it was made, why there is none, the evidence with what a drill-down fetched).
    No database session is held while the AI writes."""
    if not ai_configured(tenant_id):
        return None, None, _not_set_up(tenant_id), evidence
    limit = max_reports_per_hour()
    attempt = {"attempted_at": _utcnow().isoformat() + "Z"}
    vector = embeddings.query_vector(tenant_id, recall.query_text(incident, evidence))  # None unless turned on
    with existed_or_new_session() as session:
        if _reports_last_hour(tenant_id, session) >= limit:
            return None, None, f"The limit of {limit} AI analyses per hour is reached; analyze again later.", evidence
        past = similar_past_incidents(tenant_id, incident, session, evidence=evidence, vector=vector)
        analysis = session.get(IncidentAnalysis, analysis_id)
        analysis.report_meta = attempt  # counted from now on, whatever the AI answers
        session.add(analysis)
        session.commit()
    try:
        written = write(incident, evidence, past, tools=drilldown_tools(tenant_id, evidence, past),
                        **_how_to_write(tenant_id))
    except ReportError as exc:
        logger.warning("the AI could not write an incident analysis", extra={"incident_id": str(incident.id),
                                                                             "error": str(exc)})
        return None, attempt, str(exc), exc.evidence or evidence
    return written["report"], {**written["meta"], **attempt}, None, written.get("evidence", evidence)


def run_analysis(tenant_id: str, analysis_id: UUID, collect=collect_evidence, write=generate_report,
                 deliver=None) -> None:
    """Collect the evidence for a recorded run, store it, then add the AI's analysis; an
    automatic run's RCA then goes along the automatic routes.
    Sessions are short: none is held while the sources or the AI answer."""
    try:
        with existed_or_new_session() as session:
            analysis = session.get(IncidentAnalysis, analysis_id)
            automatic = analysis.trigger in AUTOMATIC_TRIGGERS
            db_incident = get_incident_by_id(tenant_id, analysis.incident_id, session=session)
            if db_incident is None:
                raise LookupError("the incident no longer exists")
            incident = _snapshot(db_incident)
            alerts = _incident_alerts(tenant_id, db_incident.id, session)
            leads = hints.leads_of(tenant_id, db_incident.id, session)
        evidence = with_leads(collect(tenant_id, incident, alerts), leads)
        _update(analysis_id, evidence=evidence)  # the evidence shows while the analysis is written
        report, meta, error, evidence = _write_report(tenant_id, incident, evidence, analysis_id, write)
        _update(analysis_id, evidence=evidence, report=report, report_meta=meta, report_error=error,
                status=IncidentAnalysisStatus.DONE.value, finished_at=_utcnow(), live_for=None)
    except Exception as exc:
        logger.exception("incident analysis failed", extra={"tenant_id": tenant_id, "analysis_id": str(analysis_id)})
        _mark_failed(analysis_id, f"the analysis failed ({type(exc).__name__})")
        return
    # a re-analysis is sent only when its finding changed
    if report and automatic and reanalysis.worth_sending(tenant_id, analysis_id):
        (deliver or delivery.schedule_automatic)(tenant_id, analysis_id)


def _mark_failed(analysis_id: UUID, error: str) -> None:
    try:
        with existed_or_new_session() as session:
            analysis = session.get(IncidentAnalysis, analysis_id)
            if analysis is not None:
                analysis.status = IncidentAnalysisStatus.FAILED.value
                analysis.error = error
                analysis.finished_at = _utcnow()
                analysis.live_for = None
                session.add(analysis)
                session.commit()
    except Exception:
        logger.exception("could not record a failed incident analysis", extra={"analysis_id": str(analysis_id)})


def _start_quietly(tenant_id: str, incident_id: UUID) -> None:
    global _waiting_auto
    with _waiting_lock:
        _waiting_auto -= 1
    try:
        start_analysis(tenant_id, incident_id, IncidentAnalysisTrigger.INCIDENT_CREATED)
    except AnalysisInProgress:
        pass
    except Exception:
        logger.exception("could not start an incident analysis", extra={"incident_id": str(incident_id)})


def deliver_after_escalation(tenant_id: str, incident_id) -> None:
    """An incident whose severity rose: its automatic RCA along the automatic routes the new
    severity is due for (a route that already has it is not sent it again). A re-analysis stored
    quietly (``same_as``) repeats an earlier RCA, so that earlier one is sent. Never raises."""
    try:
        with existed_or_new_session() as session:
            analysis_id = session.exec(
                select(IncidentAnalysis.id)
                .where(IncidentAnalysis.tenant_id == tenant_id, IncidentAnalysis.incident_id == incident_id,
                       col(IncidentAnalysis.trigger).in_(AUTOMATIC_TRIGGERS),
                       with_report(), col(IncidentAnalysis.same_as).is_(None))
                .order_by(col(IncidentAnalysis.created_at).desc())).first()
        if analysis_id is not None:
            delivery.schedule_automatic(tenant_id, analysis_id)
    except Exception:
        logger.exception("could not send the RCA of an escalated incident", extra={"incident_id": str(incident_id)})


def on_incident_event(tenant_id: str, incident_dto, action: str) -> None:
    """Called for every incident change: a newly created, visible incident gets an analysis; one
    that escalated reaches the automatic RCA routes its new severity is due for. A new kind of
    alert, an escalation or a reopening has it analysed again (grc.modules.helpdesk_native.rca.rca.reanalysis); a repeat of
    a known alert starts nothing (grc.modules.helpdesk_native.rca.alert_grouping.events)."""
    if action == "updated":
        kinds = getattr(incident_dto, "event_kinds", None) or []
        if "escalated" in kinds:
            deliver_after_escalation(tenant_id, incident_dto.id)
        reanalysis.on_change(tenant_id, incident_dto, kinds)
        return
    if action != "created" or not auto_enabled():
        return
    if not getattr(incident_dto, "is_visible", True) or getattr(incident_dto, "is_candidate", False):
        return
    global _waiting_auto
    with _waiting_lock:
        if _waiting_auto >= MAX_WAITING_AUTO:  # an incident storm: do not pile up threads and queries
            logger.warning("too many incident analyses waiting; this incident is not analyzed automatically",
                           extra={"incident_id": str(incident_dto.id)})
            return
        _waiting_auto += 1
    timer = threading.Timer(auto_delay_s(), _start_quietly, args=(tenant_id, incident_dto.id))
    timer.daemon = True
    timer.start()
