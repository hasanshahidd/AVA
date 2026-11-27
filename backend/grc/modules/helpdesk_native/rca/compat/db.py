"""The ``avacom.api.core.db`` functions the ported RCA calls, over CAIVA's per-tenant databases.

Avacom has one database; CAIVA has one per tenant. ``bind`` (the API calls it with the request's tenant)
sets, in a context variable, how to open a session on the tenant's database; ``compat.threads`` carries
it into the RCA's worker threads. Every session handed to the ported code is an ``RcaSession``: a
SQLAlchemy session with SQLModel's ``exec``.

Avacom's tenant id is the Help Desk tenant id (``grc_tenants.id``) and an incident id is a ticket id.
Every query still filters on the tenant, as the rest of the Help Desk does.
"""
import contextvars
import logging
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

from sqlalchemy import select
from sqlalchemy.sql import Select

from grc.models import HDRcaAudit, HDRcaSettings, HDTicket, HDTicketActivity

logger = logging.getLogger(__name__)
_factory: contextvars.ContextVar[Optional[Callable]] = contextvars.ContextVar("hd_rca_session_factory",
                                                                              default=None)


class NotBound(RuntimeError):
    """The RCA was called outside a request (or a thread started from one) bound to a tenant."""


def bind(factory: Callable) -> contextvars.Token:
    """``factory()`` opens a SQLAlchemy session on the tenant's database (``grc.db.open_tenant_session``)."""
    return _factory.set(factory)


def bind_slug(slug: str) -> contextvars.Token:
    from grc.db import open_tenant_session
    return bind(lambda: open_tenant_session(slug))


class RcaSession:
    """A SQLAlchemy session with SQLModel's ``exec``: one entity or column selected gives its scalars."""

    def __init__(self, session):
        self._session = session

    def exec(self, statement):
        result = self._session.execute(statement)
        if isinstance(statement, Select) and len(statement.selected_columns) == 1:
            return result.scalars()
        return result

    def __getattr__(self, name):
        return getattr(self._session, name)


def wrap(session) -> RcaSession:
    return session if isinstance(session, RcaSession) else RcaSession(session)


@contextmanager
def existed_or_new_session(session=None) -> Iterator[RcaSession]:
    if session is not None:
        yield wrap(session)
        return
    factory = _factory.get()
    if factory is None:
        raise NotBound("no tenant database is bound for the RCA")
    raw = factory()
    try:
        yield RcaSession(raw)
    finally:
        raw.close()


def get_incident_by_id(tenant_id, incident_id, with_alerts: bool = False, session=None):
    """The ticket under Avacom's incident names (``compat.models.RcaIncident``), or None."""
    from grc.modules.helpdesk_native.rca.compat.models import RcaIncident
    try:
        ticket_id = int(str(incident_id))
    except ValueError:
        return None
    with existed_or_new_session(session) as session:
        return session.exec(select(RcaIncident).where(
            RcaIncident.tenant_id == tenant_id, RcaIncident.id == ticket_id)).first()


def get_incident_alerts_by_incident_id(tenant_id, incident_id, limit: int = 1000, offset: int = 0, session=None):
    from grc.modules.helpdesk_native.rca.compat.alerts import incident_alerts
    with existed_or_new_session(session) as session:
        alerts = incident_alerts(session, tenant_id, incident_id, limit=limit + offset)[offset:]
    return alerts, len(alerts)


def get_tenant_config(tenant_id) -> dict:
    with existed_or_new_session() as session:
        row = session.query(HDRcaSettings).filter(HDRcaSettings.tenant_id == tenant_id).first()
        return dict(row.configuration or {}) if row else {}


def write_tenant_config(tenant_id, config: dict, updated_by: str | None = None) -> None:
    with existed_or_new_session() as session:
        row = session.query(HDRcaSettings).filter(HDRcaSettings.tenant_id == tenant_id).first()
        if row is None:
            row = HDRcaSettings(tenant_id=tenant_id, configuration={})
            session.add(row)
        row.configuration = dict(config)
        row.updated_by = updated_by
        session.commit()


def status_changes(session, tenant_id, incident_id) -> list:
    """The ticket's first response and resolution as Avacom's status-change audit rows (not stored)."""
    from types import SimpleNamespace
    ticket = session.query(HDTicket).filter(HDTicket.tenant_id == tenant_id, HDTicket.id == int(incident_id)).first()
    if ticket is None:
        return []
    rows = []
    if ticket.first_responded_on:
        rows.append(SimpleNamespace(timestamp=ticket.first_responded_on, user_id=ticket.assigned_agent or "",
                                    action="Incident status changed", description="status changed to acknowledged"))
    if ticket.resolution_date and ticket.status_category in ("Resolved", "Closed"):
        rows.append(SimpleNamespace(timestamp=ticket.resolution_date, user_id=ticket.assigned_agent or "",
                                    action="Incident status changed", description="status changed to resolved"))
    return rows


_AUDIT_ACTIONS = {"Incident fix": "rca.fix", "Incident report": "rca.incident_report",
                  "Incident resolution recorded": "rca.resolution", "RCA sent": "rca.sent"}


def add_audit(tenant_id, fingerprint: str, user_id: str, action, description: str, session=None,
              commit: bool = True):
    """Avacom's incident audit row, plus a line in the ticket's activity and the central audit log
    (``helpdesk_native.audit.hd_audit``: ids and the action only, never the free text)."""
    from grc.modules.helpdesk_native.audit import hd_audit
    with existed_or_new_session(session) as session:
        audit = HDRcaAudit(tenant_id=tenant_id, fingerprint=str(fingerprint), user_id=str(user_id),
                           action=action.value, description=description)
        session.add(audit)
        ticket_id = int(fingerprint) if str(fingerprint).isdigit() else None
        ticket = session.query(HDTicket.id).filter(HDTicket.tenant_id == tenant_id,
                                                   HDTicket.id == ticket_id).first() if ticket_id else None
        if ticket is not None:
            session.add(HDTicketActivity(tenant_id=tenant_id, ticket_id=ticket_id,
                                         action=f"{action.value}: {(description or '')[:500]}"))
        hd_audit(session._session, tenant_id=tenant_id, actor_email=str(user_id),
                 action=_AUDIT_ACTIONS.get(action.value, "rca.audit"), entity="ticket", entity_id=ticket_id,
                 after={"rca_action": action.value})
        if commit:
            session.commit()  # the HD sessions roll back at request end: the audit must be committed
            session.refresh(audit)
    return audit
