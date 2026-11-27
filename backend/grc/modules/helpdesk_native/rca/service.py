"""Help Desk glue for the ported RCA: the tenant binding, the tenant's RCA switches and the ticket hooks.

- ``bound(db)``: runs the ported code against the request's tenant database (``compat.db``), with AI usage
  attributed to the tenant and to helpdesk/rca (``grc.services.ai_usage``). Worker threads the code starts
  keep that binding (``compat.threads``).
- Switches, in the tenant's RCA configuration (``grc_hd_rca_settings``), all off unless noted:
  ``rca_auto_major`` (analyse a major incident when it is declared), ``rca_fixes`` (fix plans may be
  prepared, approved and run), ``rca_drilldown`` (on unless false: the AI may ask the sources for more),
  ``rca_ai_chains`` (the AI builds the cause chains), and Avacom's ``memory`` settings.
- ``on_ticket_event``: called after every committed ticket event (``tickets._emit``). A resolved ticket
  leaves its episode in the similar-incident memory; a declared major incident is analysed when
  ``rca_auto_major`` is on. Never raises.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager

from sqlalchemy.orm import Session

from grc.modules.helpdesk_native.rca.compat import db as rca_db

logger = logging.getLogger(__name__)
SWITCHES = {"rca_auto_major": False, "rca_fixes": False, "rca_drilldown": True, "rca_ai_chains": False}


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
    """RCA runs on Problems and on major incidents."""
    return (ticket.process or "incident") == "problem" or bool(getattr(ticket, "is_major", False))


def on_ticket_event(db: Session, tid, event: str, ticket) -> None:
    if event not in ("ticket_resolved", "major_incident_declared"):
        return
    try:
        with bound(db):
            if event == "ticket_resolved":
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
