# Ported from Avacom (avacom/rca/delivery.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Send an incident's root cause analysis to the people who act on it (Phase 6.5).

An administrator sets up routes: a Teams or Slack channel, email recipients, a Jira
project or a ServiceNow table, each through a provider already installed. An operator
sends the RCA along a route; automatic routes get it when an automatic analysis of an
incident severe enough finished. Only routes lead outside: a person picks one, never an
address of their own (AVACOM_RCA_EMAIL_DOMAINS limits where email routes may point).

A delivery is recorded before the channel is called and completed after, sent or not,
also in the incident's activity. One delivery at a time goes along a route, the same RCA
at most once a minute, and AVACOM_RCA_MAX_SENDS_PER_HOUR caps a tenant's deliveries.
"""

import concurrent.futures

from grc.modules.helpdesk_native.rca.compat.threads import ThreadPoolExecutor  # copies the tenant context into its threads
import datetime
import logging
import re
import time
from uuid import UUID

from sqlalchemy import func, or_, update
from grc.modules.helpdesk_native.rca.compat.sql import select

from grc.modules.helpdesk_native.rca.ai.settings import stored_masks
from grc.modules.helpdesk_native.rca.compat.config import config
from grc.modules.helpdesk_native.rca.compat.db import add_audit, existed_or_new_session, get_incident_by_id
from grc.modules.helpdesk_native.rca.compat.models import ActionType
from grc.modules.helpdesk_native.rca.compat.models import IncidentSeverity
from grc.modules.helpdesk_native.rca.compat.models import IncidentAnalysis, IncidentAnalysisStatus
from grc.modules.helpdesk_native.rca.compat.models import RcaDelivery, RcaDeliveryStatus, RcaDeliveryTrigger, RcaRoute
from grc.modules.helpdesk_native.rca.compat.providers import ProviderException
from grc.modules.helpdesk_native.rca.compat.providers import ProvidersFactory
from grc.modules.helpdesk_native.rca.rca import delivery_format as fmt
from grc.modules.helpdesk_native.rca.rca.audit import clean

LABELS = {"teams": "Microsoft Teams", "teamsbot": "Microsoft Teams bot", "slack": "Slack", "smtp": "Email",
          "jira": "Jira", "servicenow": "ServiceNow"}
SEVERITIES = tuple(severity.value for severity in IncidentSeverity)
SYSTEM_USER = "system:rca-delivery"  # no person can sign in with it
SEND_TIMEOUT_S = 60                # the providers' own requests give up after 30 s
LOCK_S = SEND_TIMEOUT_S + 30       # a route's lock outlives a send; a crash frees it after this
RESEND_AFTER = datetime.timedelta(minutes=1)
MAX_ATTEMPTS_PER_MINUTE = 3        # of the same RCA along the same route, failed ones included
UNKNOWN_AFTER = datetime.timedelta(seconds=LOCK_S)  # "sending" for longer: its outcome is unknown
MAX_RECIPIENTS = 20
MAX_EMAIL_CHARS = 254
MAX_OPTION_CHARS = 2000
MAX_DELIVERIES_LISTED = 50
MAX_RUNS_SEARCHED = 20  # for the latest one with an RCA
MAX_ERROR_CHARS = 200
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
_SERVICENOW_TABLE = re.compile(r"^(?:incident|problem|change_request|u_[a-z0-9_]{1,76})$")
# every route may also send the RCA's questions for the on-call with a critical or high incident's RCA
_QUESTIONS_OPTION = {"oncall_questions": (re.compile(r"^(yes|no)$"), False, "no")}
_OPTIONS = {  # name: (pattern, required, default)
    "teams": {**_QUESTIONS_OPTION},
    "teamsbot": {**_QUESTIONS_OPTION},
    "slack": {"channel": (re.compile(r"^[#@]?[A-Za-z0-9._-]{1,80}$"), False, ""), **_QUESTIONS_OPTION},
    "smtp": {"from_email": (_EMAIL, True, None), "from_name": (re.compile(r"^[^\r\n<>\"]{0,100}$"), False, ""),
             **_QUESTIONS_OPTION},
    "jira": {"project_key": (re.compile(r"^[A-Z][A-Z0-9_]{1,19}$"), True, None),
             "issue_type": (re.compile(r"^[A-Za-z][A-Za-z0-9 _-]{0,39}$"), False, "Task"), **_QUESTIONS_OPTION},
    "servicenow": {"table": (_SERVICENOW_TABLE, False, "incident"), **_QUESTIONS_OPTION},
}
# what may point at a server in an error: URLs, host='...', url: /path
_LOCATION = re.compile(r"(?i)\b[a-z][a-z0-9+.-]{0,30}://\S+|host='[^']*'|\burl: ?\S+")
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="rca-delivery")
_automatic = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rca-delivery-auto")
logger = logging.getLogger(__name__)


class DeliveryError(Exception):
    """A delivery that cannot be made now; the message is safe to show."""


class InvalidRoute(DeliveryError):
    """A route's settings are not valid; the message is safe to show."""


class NotFound(LookupError):
    pass


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def platform_url() -> str:
    # CAIVA: the Help Desk's own address, as its emails link to it (helpdesk_native.mail._portal_url)
    return str(config("HELPDESK_PORTAL_URL", default="")).rstrip("/")


def incident_link(incident_id) -> str:
    return f"{platform_url()}/helpdesk/tickets/{incident_id}"


def max_sends_per_hour() -> int:
    try:
        return max(0, int(config("AVACOM_RCA_MAX_SENDS_PER_HOUR", default="60")))
    except ValueError:
        return 60


def email_domains() -> set[str]:
    """The domains email routes may send to; empty: any."""
    return {item.strip().lower().lstrip("@") for item in str(config("AVACOM_RCA_EMAIL_DOMAINS", default="")).split(",")
            if item.strip()}


# --- routes ---------------------------------------------------------------------------
def channels(tenant_id: str) -> list[dict]:
    """The installed providers an RCA can be sent through."""
    return [{"provider_id": p.id, "provider_type": p.type, "name": (p.details or {}).get("name") or p.id,
             "label": LABELS[p.type]}
            for p in ProvidersFactory.get_installed_providers(tenant_id=tenant_id, include_details=False)
            if p.type in LABELS]


def _recipients(value) -> list[str]:
    if isinstance(value, list):
        if len(value) > MAX_RECIPIENTS:
            raise InvalidRoute(f"At most {MAX_RECIPIENTS} recipients.")
        items = value
    else:
        items = re.split(r"[,;\s]+", str(value or "")[:MAX_OPTION_CHARS])
    to = list(dict.fromkeys(item.strip() for item in items if isinstance(item, str) and item.strip()))
    if not to:
        raise InvalidRoute("Name at least one recipient.")
    if len(to) > MAX_RECIPIENTS:
        raise InvalidRoute(f"At most {MAX_RECIPIENTS} recipients.")
    wrong = next((item for item in to if len(item) > MAX_EMAIL_CHARS or not _EMAIL.match(item)), None)
    if wrong:
        raise InvalidRoute(f"Not an email address: {wrong[:100]}")
    allowed = email_domains()
    outside = next((item for item in to if allowed and item.rsplit("@", 1)[1].lower() not in allowed), None)
    if outside:
        raise InvalidRoute(f"{outside[:100]} is outside the allowed domains ({', '.join(sorted(allowed))}).")
    return to


def check_options(provider_type: str, options: dict | None) -> dict:
    """A route's options, checked and with their defaults."""
    spec = _OPTIONS.get(provider_type)
    if spec is None:
        raise InvalidRoute("An RCA can be sent through Teams, Slack, email, Jira or ServiceNow only.")
    options = dict(options or {})
    checked = {"to": _recipients(options.pop("to", None))} if provider_type == "smtp" else {}
    unknown = sorted(set(options) - set(spec))
    if unknown:
        raise InvalidRoute(f"Unknown option for {LABELS[provider_type]}: {unknown[0][:50]}")
    for name, (pattern, required, default) in spec.items():
        value = str(options.get(name) or "").strip()[:MAX_OPTION_CHARS]
        if not value:
            if required:
                raise InvalidRoute(f"{LABELS[provider_type]} needs {name.replace('_', ' ')}.")
            checked[name] = default
        elif not pattern.match(value):
            raise InvalidRoute(f"Not a valid {name.replace('_', ' ')}: {value[:100]}")
        else:
            checked[name] = value
    if checked.get("oncall_questions") == "no":  # off, as every route was before it existed
        del checked["oncall_questions"]
    return checked


def list_routes(tenant_id: str) -> list[RcaRoute]:
    with existed_or_new_session() as session:
        routes = session.exec(select(RcaRoute).where(RcaRoute.tenant_id == tenant_id)
                              .order_by(RcaRoute.name)).all()
        for route in routes:
            session.expunge(route)
        return list(routes)


def save_route(tenant_id: str, user: str, name: str, provider_id: str, options: dict | None = None,
               automatic: bool = False, min_severity: str | None = None, route_id: UUID | None = None) -> RcaRoute:
    """Add a route, or change one (route_id). The provider's type comes from its installation."""
    installed = {item["provider_id"]: item for item in channels(tenant_id)}
    if provider_id not in installed:
        raise InvalidRoute("No Teams, Slack, email, Jira or ServiceNow provider with this id is installed.")
    if min_severity is not None and min_severity not in SEVERITIES:
        raise InvalidRoute(f"The severity is one of {', '.join(SEVERITIES)}.")
    name = " ".join(str(name or "").split())[:100]
    if not name:
        raise InvalidRoute("Name the route.")
    provider_type = installed[provider_id]["provider_type"]
    values = {"name": name, "provider_id": provider_id, "provider_type": provider_type,
              "options": check_options(provider_type, options), "automatic": bool(automatic),
              "min_severity": min_severity, "updated_by": user, "updated_at": _utcnow()}
    with existed_or_new_session() as session:
        if route_id is None:
            route = RcaRoute(tenant_id=tenant_id, created_by=user, **values)
        else:
            route = _route(session, tenant_id, route_id)
            for field, value in values.items():
                setattr(route, field, value)
        session.add(route)
        session.commit()
        session.refresh(route)
        session.expunge(route)
    logger.info("RCA route saved", extra={"tenant_id": tenant_id, "route_id": str(route.id), "user": user,
                                          "provider_id": provider_id, "automatic": route.automatic,
                                          "min_severity": min_severity, "added": route_id is None})
    return route


def delete_route(tenant_id: str, route_id: UUID, user: str) -> None:
    with existed_or_new_session() as session:
        session.delete(_route(session, tenant_id, route_id))
        session.commit()
    logger.info("RCA route removed", extra={"tenant_id": tenant_id, "route_id": str(route_id), "user": user})


def _route(session, tenant_id: str, route_id: UUID) -> RcaRoute:
    route = session.exec(select(RcaRoute).where(RcaRoute.tenant_id == tenant_id, RcaRoute.id == route_id)).first()
    if route is None:
        raise NotFound(f"route {route_id} not found")
    return route


# --- deliveries -----------------------------------------------------------------------
def list_deliveries(tenant_id: str, incident_id: UUID) -> list[RcaDelivery]:
    with existed_or_new_session() as session:
        deliveries = session.exec(select(RcaDelivery).where(RcaDelivery.tenant_id == tenant_id,
                                                            RcaDelivery.incident_id == incident_id)
                                  .order_by(RcaDelivery.sent_at.desc()).limit(MAX_DELIVERIES_LISTED)).all()
        for delivery in deliveries:
            session.expunge(delivery)
        return list(deliveries)


def is_unknown(delivery: RcaDelivery) -> bool:
    """Still sending long after the channel had to answer: the process stopped in between."""
    return delivery.status == RcaDeliveryStatus.SENDING.value and _utcnow() - delivery.sent_at > UNKNOWN_AFTER


def finished_analysis(session, tenant_id: str, incident_id: UUID, analysis_id: UUID | None) -> IncidentAnalysis | None:
    """The given run, or the latest finished run with an RCA (a run without one stores JSON null)."""
    query = select(IncidentAnalysis).where(IncidentAnalysis.tenant_id == tenant_id,
                                           IncidentAnalysis.incident_id == incident_id,
                                           IncidentAnalysis.status == IncidentAnalysisStatus.DONE.value)
    if analysis_id is not None:
        query = query.where(IncidentAnalysis.id == analysis_id)
    runs = session.exec(query.order_by(IncidentAnalysis.created_at.desc()).limit(MAX_RUNS_SEARCHED)).all()
    return next((run for run in runs if run.report), None)


def render(provider_type: str, message: fmt.Message, options: dict) -> dict:
    """What the channel's provider gets."""
    if provider_type == "teams":
        return fmt.for_teams(message)
    if provider_type == "teamsbot":
        from grc.modules.helpdesk_native.rca.compat import cards  # the bot's cards build on this module's

        return {"card": cards.rca_card(message)}
    if provider_type == "slack":
        return fmt.for_slack(message, options.get("channel") or "")
    if provider_type == "smtp":
        return fmt.for_email(message, options["to"], options["from_email"], options.get("from_name") or "")
    if provider_type == "jira":
        return fmt.for_jira(message, options["project_key"], options.get("issue_type") or "Task")
    if provider_type == "servicenow":
        return fmt.for_servicenow(message, options.get("table") or "incident")
    raise DeliveryError(f"An RCA cannot be sent through {provider_type}.")


def _reference(provider_type: str, result) -> tuple[str | None, str | None]:
    """The ticket or issue the provider made, and its link (at most 255 characters: the column)."""
    result = result if isinstance(result, dict) else {}
    if provider_type == "jira":
        reference, link = (result.get("issue") or {}).get("key"), result.get("ticket_url")
    elif provider_type == "servicenow":
        reference, link = result.get("number") or result.get("sys_id"), result.get("link")
    else:
        return None, None
    link = link if isinstance(link, str) and link.startswith(("https://", "http://")) and len(link) <= 255 else None
    return (str(reference)[:100] if reference else None), link


def _why(provider_type: str, exc: BaseException) -> str:
    """Why the provider did not take it, without its webhook URL, credentials or server names."""
    if isinstance(exc, DeliveryError):
        return str(exc)
    if isinstance(exc, ProviderException):
        text = _LOCATION.sub("[server]", str(exc)[:1000])
        return f"{LABELS[provider_type]} refused it: {clean(text, MAX_ERROR_CHARS)}"
    return f"Could not reach {LABELS[provider_type]} ({type(exc).__name__})."


def _deliver(tenant_id: str, route: RcaRoute, kwargs: dict) -> tuple[str | None, str | None]:
    provider = ProvidersFactory.get_installed_provider(tenant_id=tenant_id, provider_id=route.provider_id,
                                                       provider_type=route.provider_type)
    if provider is None:
        raise DeliveryError(f"The provider {route.provider_id} is no longer installed: change or remove the route.")
    try:
        return _reference(route.provider_type, provider.notify(**kwargs))
    finally:
        try:
            provider.dispose()
        except Exception:
            logger.debug("could not dispose a delivery provider", exc_info=True)


def _call(tenant_id: str, route: RcaRoute, message: fmt.Message) -> tuple[str | None, str | None, str | None]:
    """(reference, link, error): the channel's answer, within SEND_TIMEOUT_S."""
    future = None
    try:
        kwargs = render(route.provider_type, message, route.options or {})
        future = _executor.submit(_deliver, tenant_id, route, kwargs)
        return (*future.result(timeout=SEND_TIMEOUT_S), None)
    except concurrent.futures.TimeoutError:
        logger.warning("an RCA delivery timed out", extra={"route_id": str(route.id)})
        if future.cancel():  # still waiting for a free sender: it will not go out later
            return None, None, "Not sent: too many deliveries are waiting; try again later."
        return None, None, f"{LABELS[route.provider_type]} did not answer within {SEND_TIMEOUT_S} s; it may still arrive."
    except Exception as exc:
        logger.warning("could not send an RCA", extra={"route_id": str(route.id), "error_type": type(exc).__name__})
        return None, None, _why(route.provider_type, exc)


def _take(route_id: UUID, wait_s: float = 0) -> bool:
    """Take the route for one delivery (compare-and-set on sending_until)."""
    deadline = _utcnow() + datetime.timedelta(seconds=wait_s)
    while True:
        now = _utcnow()
        with existed_or_new_session() as session:
            taken = session.execute(update(RcaRoute).where(
                RcaRoute.id == route_id, or_(RcaRoute.sending_until.is_(None), RcaRoute.sending_until < now))
                .values(sending_until=now + datetime.timedelta(seconds=LOCK_S))).rowcount
            session.commit()
        if taken == 1 or now >= deadline:
            return taken == 1
        time.sleep(1)  # without holding a session


def _release(route_id: UUID) -> None:
    with existed_or_new_session() as session:
        session.execute(update(RcaRoute).where(RcaRoute.id == route_id).values(sending_until=None))
        session.commit()


def _check_limits(session, tenant_id: str, analysis_id: UUID, route: RcaRoute) -> None:
    now = _utcnow()
    limit = max_sends_per_hour()
    sent_last_hour = session.exec(select(func.count()).select_from(RcaDelivery).where(
        RcaDelivery.tenant_id == tenant_id, RcaDelivery.sent_at > now - datetime.timedelta(hours=1))).one()
    if sent_last_hour >= limit:
        raise DeliveryError(f"The limit of {limit} RCA deliveries per hour is reached; send it later.")
    recent = session.exec(select(RcaDelivery.status).where(
        RcaDelivery.tenant_id == tenant_id, RcaDelivery.analysis_id == analysis_id,
        RcaDelivery.route_id == route.id, RcaDelivery.sent_at > now - RESEND_AFTER)).all()
    if RcaDeliveryStatus.SENT.value in recent:
        raise DeliveryError(f"This RCA was just sent to {route.name}; send it again in a minute.")
    if len(recent) >= MAX_ATTEMPTS_PER_MINUTE:
        raise DeliveryError(f"Sending to {route.name} failed {len(recent)} times; try again in a minute.")


def send(tenant_id: str, incident_id: UUID | str, route_id: UUID, user: str,
         trigger: RcaDeliveryTrigger = RcaDeliveryTrigger.MANUAL, analysis_id: UUID | None = None) -> RcaDelivery:
    """Send the incident's RCA along a route and record the delivery, sent or not.
    Raises NotFound for an unknown incident or route, DeliveryError when it cannot be sent now."""
    with existed_or_new_session() as session:
        incident = get_incident_by_id(tenant_id, incident_id, session=session)
        if incident is None:
            raise NotFound(f"incident {incident_id} not found")
        route = _route(session, tenant_id, route_id)
        analysis = finished_analysis(session, tenant_id, incident.id, analysis_id)
        if analysis is None:
            raise DeliveryError("There is no RCA to send yet: analyze the incident first.")
        message = fmt.compose(incident, analysis.report, incident_link(incident.id),
                              (analysis.report_meta or {}).get("model"), analysis.finished_at,
                              questions=(route.options or {}).get("oncall_questions") == "yes",
                              analysis_id=analysis.id,
                              # the bot rebuilds its card with them when a button is pressed
                              masks=stored_masks(tenant_id) if route.provider_type == "teamsbot" else ())
        session.expunge(route)
        incident_id, analysis_id = incident.id, analysis.id
    wait = SEND_TIMEOUT_S if trigger == RcaDeliveryTrigger.AUTOMATIC else 0
    if not _take(route.id, wait):
        raise DeliveryError(f"An RCA is being sent to {route.name} right now; wait for it to finish.")
    try:
        with existed_or_new_session() as session:
            _check_limits(session, tenant_id, analysis_id, route)
            delivery = RcaDelivery(tenant_id=tenant_id, incident_id=incident_id, analysis_id=analysis_id,
                                   route_id=route.id, route_name=route.name, provider_type=route.provider_type,
                                   trigger=trigger.value, status=RcaDeliveryStatus.SENDING.value, sent_by=user)
            session.add(delivery)
            session.commit()
            delivery_id = delivery.id
        reference, link, error = _call(tenant_id, route, message)
        with existed_or_new_session() as session:
            delivery = session.get(RcaDelivery, delivery_id)
            delivery.status = (RcaDeliveryStatus.FAILED if error else RcaDeliveryStatus.SENT).value
            delivery.reference, delivery.link, delivery.error = reference, link, error
            session.add(delivery)
            session.commit()
            session.refresh(delivery)
            session.expunge(delivery)
    finally:
        _release(route.id)
    _audit(tenant_id, delivery)
    return delivery


def _audit(tenant_id: str, delivery: RcaDelivery) -> None:
    where = f"{delivery.route_name} ({LABELS.get(delivery.provider_type, delivery.provider_type)})"
    if delivery.status == RcaDeliveryStatus.SENT.value:
        text = f"sent the RCA to {where}" + (f" as {delivery.reference}" if delivery.reference else "")
    else:
        text = f"could not send the RCA to {where}: {delivery.error}"
    try:
        add_audit(tenant_id, str(delivery.incident_id), delivery.sent_by, ActionType.RCA_SENT, clean(text))
    except Exception:
        logger.exception("could not add an RCA delivery to the incident's activity")


def _due(severity_order, route: RcaRoute) -> bool:
    if not route.min_severity:
        return True
    return (severity_order or 0) >= IncidentSeverity(route.min_severity).order


def send_automatic(tenant_id: str, analysis_id: UUID) -> list[RcaDelivery]:
    """After an automatic analysis: its RCA along every automatic route the incident is severe
    enough for, once per route. Never raises."""
    try:
        with existed_or_new_session() as session:
            analysis = session.get(IncidentAnalysis, analysis_id)
            if analysis is None or analysis.tenant_id != tenant_id or not analysis.report:
                return []
            incident = get_incident_by_id(tenant_id, analysis.incident_id, session=session)
            routes = session.exec(select(RcaRoute).where(RcaRoute.tenant_id == tenant_id,
                                                         RcaRoute.automatic.is_(True))).all()
            done = set(session.exec(select(RcaDelivery.route_id).where(
                RcaDelivery.analysis_id == analysis_id,
                RcaDelivery.trigger == RcaDeliveryTrigger.AUTOMATIC.value)).all())
            due = [route.id for route in routes if route.id not in done and _due(incident.severity, route)]
            incident_id = analysis.incident_id
    except Exception:
        logger.exception("could not find the automatic RCA routes", extra={"analysis_id": str(analysis_id)})
        return []
    deliveries = []
    for route_id in due:
        try:
            deliveries.append(send(tenant_id, incident_id, route_id, SYSTEM_USER, RcaDeliveryTrigger.AUTOMATIC,
                                   analysis_id))
        except Exception:
            logger.exception("could not send an RCA automatically", extra={"route_id": str(route_id)})
    return deliveries


def schedule_automatic(tenant_id: str, analysis_id: UUID) -> None:
    """send_automatic in its own thread: a slow channel does not hold up the analyses."""
    _automatic.submit(send_automatic, tenant_id, analysis_id)
