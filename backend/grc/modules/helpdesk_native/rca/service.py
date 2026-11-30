"""Help Desk glue for the ported RCA: the tenant binding, the tenant's RCA switches and the ticket hooks.

- ``bound(db)``: runs the ported code against the request's tenant database (``compat.db``), with AI usage
  attributed to the tenant and to helpdesk/rca (``grc.services.ai_usage``). Worker threads the code starts
  keep that binding (``compat.threads``).
- Switches, in the tenant's RCA configuration (``grc_hd_rca_settings``), all off unless noted:
  ``rca_auto_major`` (analyse a major incident when it is declared), ``rca_fixes`` (fix plans may be
  prepared, approved and run), ``rca_drilldown`` (on unless false: the AI may ask the sources for more),
  ``rca_ai_chains`` (the AI builds the cause chains), ``rca_reanalyse_auto`` (analyse again when newer evidence
  arrives), and Avacom's ``memory`` settings.
- ``on_ticket_event``: called after every committed ticket event (``tickets._emit``). A resolved ticket
  leaves its episode in the similar-incident memory; a declared major incident is analysed when
  ``rca_auto_major`` is on. Newer evidence on an analysed ticket (``EVIDENCE``: an incident linked to the major
  incident or the Problem, a reply or note on the Problem) records a re-analysis when ``rca_reanalyse_auto`` is
  on; the Help Desk beat starts it once due (``start_due_reanalyses``, Avacom's cooldown and daily cap apply).
  Never raises.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager

from sqlalchemy.orm import Session

from grc.modules.helpdesk_native.rca.compat import db as rca_db

logger = logging.getLogger(__name__)
SWITCHES = {"rca_auto_major": False, "rca_fixes": False, "rca_drilldown": True, "rca_ai_chains": False,
            "rca_reanalyse_auto": False}
# ticket events that bring newer evidence to an analysed ticket: what the re-analysis says changed
EVIDENCE = {"major_incident_child_linked": "an incident was linked to the major incident",
            "problem_incident_linked": "an incident was linked to the problem",
            "reply_added": "a reply was added", "note_added": "an internal note was added"}


@contextmanager
def bound(db: Session):
    """Bind the ported RCA to ``db``'s tenant database for the duration of a request or a hook."""
    from grc.services.ai_usage import usage_scope

    engine, info = db.get_bind(), dict(db.info)
    token = rca_db.bind(lambda: Session(bind=engine, info=info))
    try:
        with usage_scope(tenant_slug=info.get("tenant_slug"), module_key="helpdesk", feature_key="rca",
                         actor_type="system" if info.get("background_job_id") else "user"):
            yield
    finally:
        rca_db._factory.reset(token)


def switches(tid) -> dict:
    stored = rca_db.get_tenant_config(tid)
    return {name: stored.get(name, default) is True if default is False else stored.get(name, default) is not False
            for name, default in SWITCHES.items()}


def fixes_enabled(tid) -> bool:
    return switches(tid)["rca_fixes"]


def is_analysable(ticket) -> bool:
    """RCA runs on Problems and on every incident (owner 30 Nov: the full RCA on the incident itself, not only on
    major ones); a failed change reaches it through a Problem, a service request never."""
    return (ticket.process or "incident") in ("problem", "incident")


def has_incident_report(ticket) -> bool:
    """The incident report (no RCA run needed) is written for every incident too."""
    return (ticket.process or "incident") == "incident"


def _reanalyse(tid, event: str, ticket) -> None:
    """Record the re-analysis newer evidence calls for: only on a ticket analysed before, with the tenant's
    switch on and an AI to write the RCA (``reanalysis.request`` merges it into one due row per ticket)."""
    import datetime

    from grc.modules.helpdesk_native.rca.rca import reanalysis
    from grc.modules.helpdesk_native.rca.rca.report import ai_configured

    if event in ("reply_added", "note_added") and (ticket.process or "incident") != "problem":
        return
    settings = reanalysis.load(tid)
    if not (settings.enabled and is_analysable(ticket) and reanalysis.server_allows() and ai_configured(tid)):
        return
    now = datetime.datetime.utcnow()
    reanalysis.request(tid, ticket.id, [{"kind": event, "text": EVIDENCE[event], "at": now.isoformat()}],
                       settings, now)


def start_due_reanalyses(db: Session) -> int:
    """The beat's pass over one tenant database: start its due re-analyses. Never raises."""
    try:
        with bound(db):
            from grc.modules.helpdesk_native.rca.rca import reanalysis
            return len(reanalysis.start_due())
    except Exception:  # noqa: BLE001
        logger.warning("RCA re-analysis pass failed", exc_info=True)
        return 0


def on_ticket_event(db: Session, tid, event: str, ticket) -> None:
    if event not in ("ticket_resolved", "major_incident_declared", *EVIDENCE):
        return
    try:
        with bound(db):
            if event in EVIDENCE:
                _reanalyse(tid, event, ticket)
            elif event == "ticket_resolved":
                from grc.modules.helpdesk_native.rca.memory import episodes
                episodes.schedule(tid, ticket.id)
            elif switches(tid)["rca_auto_major"]:
                from grc.modules.helpdesk_native.rca.compat.models import IncidentAnalysisTrigger
                from grc.modules.helpdesk_native.rca.rca import analysis
                from grc.modules.helpdesk_native.rca.rca.report import ai_configured
                if ai_configured(tid):
                    analysis.start_analysis(tid, ticket.id, IncidentAnalysisTrigger.INCIDENT_CREATED,
                                            requested_by="system:auto-rca")
    except Exception:  # noqa: BLE001 — a hook never breaks the ticket operation
        logger.warning("RCA hook %s failed for ticket %s", event, getattr(ticket, "id", None), exc_info=True)
