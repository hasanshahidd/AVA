# Ported from Avacom (avacom/rca/reanalysis.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Analyse an incident again as it grows, and send the new RCA only when it says something new.

What starts a re-analysis (``grc.modules.helpdesk_native.rca.alert_grouping.events``, on an incident ``updated`` event):
- ``new_alert_type``: a kind of alert the incident did not have joins it;
- ``escalated``: its severity rises;
- ``reopened``: a resolved incident is set back to firing or acknowledged.
A repeat of a known alert, a resolution or a change made by hand starts nothing, and neither does any
change to an incident that was never analysed (its first analysis comes when it opens, or when someone asks),
or while no AI can write the RCA (a run would only collect the evidence again). A re-analysis due when its
incident has closed is dropped.

The guards:
- One live run per incident (``grc.modules.helpdesk_native.rca.rca.analysis.start_analysis``, across workers).
- The switches: the server's (AVACOM_REANALYSIS_AUTO; when unset, AVACOM_INCIDENT_ANALYSIS_AUTO decides)
  and the tenant's (Settings → AI, ``enabled``).
- A cooldown between the re-analyses of an incident: ``cooldown_minutes`` (default 30), which
  AVACOM_REANALYSIS_COOLDOWN_MIN replaces for every tenant. The first re-analysis may follow the first
  analysis at once. A change inside the cooldown is not lost: the re-analysis waits for the cooldown's end
  and lists every change that came in between. "Analyze again" is never held back.
- A daily cap: at most ``daily_cap`` re-analyses of an incident (default 6) in 24 hours; a change past it
  starts none.
- The tenant's AI analyses per hour (AVACOM_RCA_MAX_PER_HOUR): a re-analysis due while they are used up
  waits rather than run without its RCA.
- The wait before a run, so the alerts that come together are in it: AVACOM_INCIDENT_ANALYSIS_DELAY_S, as
  for a new incident.

A due re-analysis is a ``pendingreanalysis`` row, one per incident. On a server a timer of the process starts
it; every worker arms its timer for the rows already due when it starts (``resume``), so a restart loses none.
Where the background runner runs the analyses (Vercel), its pass starts them and the runs go through its queue.
A change is seen by a run that started after it and is going or wrote its RCA; one that failed, or ended
without an RCA, sees nothing.

Every run is stored, with what changed (``incidentanalysis.reason``). A re-analysis goes along the
automatic RCA routes only when its probable cause or its graded confidence differs from the RCA last sent
for the incident (``finding_changed``); otherwise it is stored quietly, ``same_as`` that run. When unsure,
it is sent: a revised cause left unsent costs more than one message too many.
"""

import datetime
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass
from uuid import UUID

from sqlalchemy import delete, func, or_, update
from sqlalchemy.exc import IntegrityError
from grc.modules.helpdesk_native.rca.compat.sql import col, select

from grc.modules.helpdesk_native.rca.alert_grouping.events import EventKind
from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session
from grc.modules.helpdesk_native.rca.compat.models import (
    IncidentAnalysis,
    IncidentAnalysisStatus,
    IncidentAnalysisTrigger,
    with_report,
)
from grc.modules.helpdesk_native.rca.compat.models import PendingReanalysis
from grc.modules.helpdesk_native.rca.compat.models import RcaDelivery, RcaDeliveryStatus

KEY = "reanalysis"
TRIGGERS = (EventKind.NEW_ALERT_TYPE.value, EventKind.ESCALATED.value, EventKind.REOPENED.value)
COOLDOWN_RANGE = (5, 1440)          # the minutes a tenant may choose
CAP_RANGE = (1, 48)                 # re-analyses of an incident per 24 hours
DAY = datetime.timedelta(hours=24)
LEASE = datetime.timedelta(minutes=5)   # a runner holds a due row this long while it starts the run
RETRY = datetime.timedelta(minutes=1)   # the incident's last run is still going: try again then
AI_RETRY = datetime.timedelta(minutes=10)  # the tenant's AI analyses for the hour are used up: try again then
MAX_CHANGES = 20                    # the changes stored with one re-analysis
MAX_SHOWN = 5                       # the changes its reason names
MAX_TEXT = 300
MAX_ALERT_NAME = 120
BATCH = 20                          # due rows started per pass
SAME_CAUSE = 0.75                   # word overlap from which two statements of the cause are the same cause
CLOSED = ("resolved", "merged", "deleted")
_CHANGED = IncidentAnalysisTrigger.INCIDENT_CHANGED.value
_TRUTHY = {"1", "true", "yes", "on"}
_WORD = re.compile(r"[a-z0-9][a-z0-9._-]*")
_NUMBER = re.compile(r"^[0-9.,_-]+$")
_STOP = frozenset("a an and are as at be because been by due for from has have in is it its of on or since so "
                  "that the then this to up was were when which while with".split())
logger = logging.getLogger(__name__)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.utcnow()  # naive UTC, as the tables store it


# --- settings --------------------------------------------------------------------------------
class InvalidSettings(ValueError):
    pass


@dataclass(frozen=True)
class ReanalysisSettings:
    enabled: bool = True
    cooldown_minutes: int = 30
    daily_cap: int = 6

    def as_dict(self) -> dict:
        return asdict(self)


def _whole(raw: dict, name: str, bounds: tuple[int, int], default: int) -> int:
    value = raw.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not bounds[0] <= value <= bounds[1]:
        raise InvalidSettings(f"{name} must be a whole number from {bounds[0]} to {bounds[1]}")
    return value


def parse(raw) -> ReanalysisSettings:
    """Settings from a stored or submitted mapping; InvalidSettings when a value is out of range."""
    raw = raw or {}
    if not isinstance(raw, dict):
        raise InvalidSettings("the settings must be an object")
    if not isinstance(raw.get("enabled", True), bool):
        raise InvalidSettings("enabled must be true or false")
    defaults = ReanalysisSettings()
    return ReanalysisSettings(enabled=raw.get("enabled", True),
                              cooldown_minutes=_whole(raw, "cooldown_minutes", COOLDOWN_RANGE,
                                                      defaults.cooldown_minutes),
                              daily_cap=_whole(raw, "daily_cap", CAP_RANGE, defaults.daily_cap))


def from_configuration(configuration: dict | None) -> ReanalysisSettings:
    """The tenant's settings; the defaults when none are stored or the stored ones are broken."""
    try:
        return parse((configuration or {}).get(KEY))
    except InvalidSettings:
        return ReanalysisSettings()


def changed(current: ReanalysisSettings, values: dict) -> ReanalysisSettings:
    """The settings with ``values`` applied: what they leave out stays as it was."""
    return parse({**current.as_dict(), **values})


def load(tenant_id: str) -> ReanalysisSettings:
    from grc.modules.helpdesk_native.rca.compat.db import get_tenant_config

    return from_configuration(get_tenant_config(tenant_id))


def server_allows() -> bool:
    """AVACOM_REANALYSIS_AUTO when set, else the switch of the automatic analyses."""
    value = os.environ.get("AVACOM_REANALYSIS_AUTO", "").strip().lower()
    if not value:
        from grc.modules.helpdesk_native.rca.rca.analysis import auto_enabled

        return auto_enabled()
    return value in _TRUTHY


def server_cooldown_minutes() -> int | None:
    """AVACOM_REANALYSIS_COOLDOWN_MIN: every tenant's cooldown, in place of its own; None when unset."""
    value = os.environ.get("AVACOM_REANALYSIS_COOLDOWN_MIN", "").strip()
    if not value:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        logger.warning("AVACOM_REANALYSIS_COOLDOWN_MIN is not a whole number; the tenants' own cooldowns apply")
        return None


def cooldown(settings: ReanalysisSettings) -> datetime.timedelta:
    minutes = server_cooldown_minutes()
    return datetime.timedelta(minutes=settings.cooldown_minutes if minutes is None else minutes)


# --- what changed ------------------------------------------------------------------------------
def _severity_name(severity) -> str:
    return str(getattr(severity, "value", severity) or "a higher severity")


def changes_of(incident_dto, kinds, now: datetime.datetime) -> list[dict]:
    """The changes in an incident event that call for a re-analysis, most important first; none for a
    repeat, a resolution or a change made by hand."""
    alert = str(getattr(incident_dto, "event_alert", None) or "")[:MAX_ALERT_NAME]
    texts = {
        EventKind.NEW_ALERT_TYPE.value: f"alert “{alert}” joined" if alert else "another kind of alert joined",
        EventKind.ESCALATED.value: f"escalated to {_severity_name(getattr(incident_dto, 'severity', None))}",
        EventKind.REOPENED.value: "the incident reopened",
    }
    return [{"kind": kind, "text": texts[kind], "at": now.isoformat()} for kind in kinds or [] if kind in texts]


def _merged(earlier: list, later: list) -> list:
    """The changes of both, without a repeated sentence, the latest MAX_CHANGES."""
    seen, merged = set(), []
    for change in [*(earlier or []), *later]:
        if change.get("text") not in seen:
            seen.add(change.get("text"))
            merged.append(change)
    return merged[-MAX_CHANGES:]


def reason_of(changes: list) -> dict:
    """What a re-analysis stores of why it ran: the changes, and one sentence naming them."""
    texts = list(dict.fromkeys(change["text"] for change in changes))
    more = len(texts) - MAX_SHOWN
    text = "; ".join(texts[:MAX_SHOWN]) + (f"; and {more} more change{'' if more == 1 else 's'}" if more > 0 else "")
    return {"text": text[:MAX_TEXT], "changes": changes[-MAX_CHANGES:]}


def _at(change: dict) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(change["at"])
    except (KeyError, TypeError, ValueError):
        return None


# --- the incident's runs ----------------------------------------------------------------------
def _runs(tenant_id: str, incident_id: UUID):
    return (IncidentAnalysis.tenant_id == tenant_id, IncidentAnalysis.incident_id == incident_id)


def _last_start(session, tenant_id: str, incident_id: UUID, *where) -> datetime.datetime | None:
    return session.exec(select(func.max(IncidentAnalysis.created_at)).where(
        *_runs(tenant_id, incident_id), *where)).one()


def _reruns_since(session, tenant_id: str, incident_id: UUID, since: datetime.datetime) -> int:
    return session.exec(select(func.count()).select_from(IncidentAnalysis).where(
        *_runs(tenant_id, incident_id), IncidentAnalysis.trigger == _CHANGED,
        IncidentAnalysis.created_at >= since)).one()


@dataclass(frozen=True)
class History:
    last_any: datetime.datetime | None      # the latest run of any kind
    last_covering: datetime.datetime | None  # the latest going or with an RCA: it saw what came before it
    last_rerun: datetime.datetime | None
    reruns_today: int


def history(tenant_id: str, incident_id: UUID, now: datetime.datetime) -> History:
    with existed_or_new_session() as session:
        return History(
            last_any=_last_start(session, tenant_id, incident_id),
            last_covering=_last_start(session, tenant_id, incident_id, or_(
                IncidentAnalysis.status == IncidentAnalysisStatus.RUNNING.value, with_report())),
            last_rerun=_last_start(session, tenant_id, incident_id, IncidentAnalysis.trigger == _CHANGED),
            reruns_today=_reruns_since(session, tenant_id, incident_id, now - DAY))


def _ai_ready(tenant_id: str) -> bool:
    from grc.modules.helpdesk_native.rca.rca.report import ai_configured

    return ai_configured(tenant_id)


def _ai_used_up(tenant_id: str) -> bool:
    """The tenant's AI analyses for the hour are used up (``grc.modules.helpdesk_native.rca.rca.analysis.max_reports_per_hour``)."""
    from grc.modules.helpdesk_native.rca.rca import analysis

    with existed_or_new_session() as session:
        return analysis._reports_last_hour(tenant_id, session) >= analysis.max_reports_per_hour()


def _closed(tenant_id: str, incident_id: UUID) -> bool | None:
    """Whether the incident is resolved, merged or deleted; None when it no longer exists."""
    from grc.modules.helpdesk_native.rca.compat.db import get_incident_by_id

    incident = get_incident_by_id(tenant_id, incident_id)
    return None if incident is None else str(getattr(incident.status, "value", incident.status)) in CLOSED


def _wait_s() -> float:
    from grc.modules.helpdesk_native.rca.rca.analysis import auto_delay_s

    return auto_delay_s()


def due_time(past: History, settings: ReanalysisSettings, now: datetime.datetime) -> datetime.datetime:
    """After the wait for the alerts that come together, and not inside the cooldown."""
    due = now + datetime.timedelta(seconds=_wait_s())
    if past.last_rerun is not None:
        due = max(due, past.last_rerun + cooldown(settings))
    return due


# --- recording a change -----------------------------------------------------------------------------
def on_change(tenant_id: str, incident_dto, kinds) -> None:
    """Record the re-analysis an incident ``updated`` event calls for. Never raises."""
    try:
        if not set(kinds or []) & set(TRIGGERS):
            return
        if not getattr(incident_dto, "is_visible", True) or getattr(incident_dto, "is_candidate", False):
            return
        if not server_allows():
            return
        settings = load(tenant_id)
        if not settings.enabled or not _ai_ready(tenant_id):
            return
        now = _utcnow()
        due = request(tenant_id, UUID(str(incident_dto.id)), changes_of(incident_dto, kinds, now), settings, now)
        if due is not None:
            wake_at(due)
    except Exception:
        logger.exception("could not record an incident's re-analysis", extra={"tenant_id": tenant_id})


def request(tenant_id: str, incident_id: UUID, changes: list, settings: ReanalysisSettings,
            now: datetime.datetime) -> datetime.datetime | None:
    """Add the changes to the incident's due re-analysis, or make it; when it is due. None when there is
    none: the incident was never analysed, or its re-analyses for the day are used up."""
    past = history(tenant_id, incident_id, now)
    if past.last_any is None:
        return None
    if past.reruns_today >= settings.daily_cap:
        logger.info("an incident changed, but its re-analyses for the day are used up",
                    extra={"incident_id": str(incident_id), "daily_cap": settings.daily_cap})
        return None
    for _ in range(3):  # another worker may add or start the same row meanwhile
        with existed_or_new_session() as session:
            pending = session.exec(select(PendingReanalysis).where(
                PendingReanalysis.incident_id == incident_id)).first()
            if pending is None:
                pending = PendingReanalysis(tenant_id=tenant_id, incident_id=incident_id, changes=changes,
                                            first_at=now, last_at=now, due_at=due_time(past, settings, now))
                session.add(pending)
                try:
                    session.commit()
                    return pending.due_at
                except IntegrityError:
                    session.rollback()
                    continue
            result = session.execute(
                update(PendingReanalysis)
                .where(PendingReanalysis.id == pending.id, PendingReanalysis.last_at == pending.last_at)
                .values(changes=_merged(pending.changes, changes), last_at=max(now, pending.last_at)))
            session.commit()
            if result.rowcount == 1:
                return pending.due_at
    logger.warning("could not record an incident's re-analysis", extra={"incident_id": str(incident_id)})
    return None


# --- starting the due ones ------------------------------------------------------------------------------
def start_due(now: datetime.datetime | None = None, limit: int = BATCH) -> list[UUID]:
    """Start the re-analyses that are due, of every tenant; the runs started. Never raises."""
    now = now or _utcnow()
    try:
        with existed_or_new_session() as session:
            due = session.exec(select(PendingReanalysis.id).where(PendingReanalysis.due_at <= now)
                               .order_by(PendingReanalysis.due_at).limit(limit)).all()
    except Exception:
        logger.exception("could not read the due re-analyses")
        return []
    started = []
    for pending_id in due:
        try:
            pending = _claim(pending_id, now)
            run_id = _start(pending, now) if pending is not None else None
            if run_id is not None:
                started.append(run_id)
        except Exception:
            logger.exception("could not start a due re-analysis", extra={"pending_id": str(pending_id)})
    return started


def _claim(pending_id: UUID, now: datetime.datetime) -> PendingReanalysis | None:
    """The due row, held until ``now + LEASE``; None when another runner took it. One conditional UPDATE:
    of two runners, one wins."""
    with existed_or_new_session() as session:
        result = session.execute(update(PendingReanalysis)
                                 .where(PendingReanalysis.id == pending_id, PendingReanalysis.due_at <= now)
                                 .values(due_at=now + LEASE))
        session.commit()
        if result.rowcount != 1:
            return None
        pending = session.exec(select(PendingReanalysis).where(PendingReanalysis.id == pending_id)).one()
        session.expunge(pending)
        return pending


def _start(pending: PendingReanalysis, now: datetime.datetime) -> UUID | None:
    """Start the claimed re-analysis, or put it off or drop it as the guards say; the run's id."""
    from grc.modules.helpdesk_native.rca.rca import analysis

    tenant_id, incident_id = pending.tenant_id, pending.incident_id
    settings = load(tenant_id)
    if not (server_allows() and settings.enabled):
        return _drop(pending, now, "re-analysis is turned off")
    if not _ai_ready(tenant_id):
        return _drop(pending, now, "no AI can write the RCA")
    closed = _closed(tenant_id, incident_id)
    if closed is not False:
        return _drop(pending, now, "the incident is closed" if closed else "the incident no longer exists")
    past = history(tenant_id, incident_id, now)
    if past.last_covering is not None and past.last_covering >= pending.last_at:
        return _drop(pending, now, "a run started since saw every change")
    if past.reruns_today >= settings.daily_cap:
        return _drop(pending, now, "the re-analyses for the day are used up")
    if past.last_rerun is not None and past.last_rerun + cooldown(settings) > now:
        return _put_off(pending, past.last_rerun + cooldown(settings))
    if _ai_used_up(tenant_id):
        return _put_off(pending, now + AI_RETRY)
    try:
        run = analysis.start_analysis(tenant_id, incident_id, IncidentAnalysisTrigger.INCIDENT_CHANGED,
                                      submit=_submit(), reason=reason_of(pending.changes))
    except analysis.AnalysisInProgress as busy:
        if busy.analysis.created_at >= pending.last_at:
            return _drop(pending, now, "the run going started after every change")
        return _put_off(pending, now + RETRY)
    except LookupError:
        return _drop(pending, now, "the incident no longer exists")
    _settle(pending, run.created_at, settings)
    logger.info("an incident is analysed again", extra={"incident_id": str(incident_id),
                                                         "analysis_id": str(run.id)})
    return run.id


def _drop(pending: PendingReanalysis, now: datetime.datetime, why: str) -> None:
    """Remove the row; one that changed since it was taken goes back to be looked at again."""
    logger.info(f"a re-analysis is not started: {why}", extra={"incident_id": str(pending.incident_id)})
    with existed_or_new_session() as session:
        result = session.execute(delete(PendingReanalysis).where(PendingReanalysis.id == pending.id,
                                                                  PendingReanalysis.last_at == pending.last_at))
        if result.rowcount == 0:
            session.execute(update(PendingReanalysis).where(PendingReanalysis.id == pending.id).values(due_at=now))
        session.commit()
    return None


def _put_off(pending: PendingReanalysis, until: datetime.datetime) -> None:
    with existed_or_new_session() as session:
        session.execute(update(PendingReanalysis).where(PendingReanalysis.id == pending.id).values(due_at=until))
        session.commit()
    wake_at(until)
    return None


def _settle(pending: PendingReanalysis, started_at: datetime.datetime, settings: ReanalysisSettings) -> None:
    """The run started sees every change up to its start: the row goes, unless changes came after it; those
    wait for the next re-analysis, after the cooldown."""
    due = max(started_at + cooldown(settings), _utcnow() + datetime.timedelta(seconds=_wait_s()))
    for _ in range(3):  # a change recorded meanwhile is read again, not written over
        with existed_or_new_session() as session:
            result = session.execute(delete(PendingReanalysis).where(PendingReanalysis.id == pending.id,
                                                                      PendingReanalysis.last_at <= started_at))
            session.commit()
            if result.rowcount == 1:
                return
            row = session.exec(select(PendingReanalysis).where(PendingReanalysis.id == pending.id)).first()
            if row is None:
                return
            later = [change for change in row.changes or [] if (_at(change) or started_at) > started_at]
            result = session.execute(
                update(PendingReanalysis)
                .where(PendingReanalysis.id == row.id, PendingReanalysis.last_at == row.last_at)
                .values(changes=later or row.changes, due_at=due,
                        first_at=min((_at(change) for change in later if _at(change)), default=row.last_at)))
            session.commit()
            if result.rowcount == 1:
                break
    wake_at(due)


def _runner_mode() -> bool:
    """Whether the background runner runs this process's analyses (``background_runner.install``)."""
    from grc.modules.helpdesk_native.rca.compat import background_runner
    from grc.modules.helpdesk_native.rca.rca import analysis

    return isinstance(analysis._executor, (background_runner.QueuedAnalyses, background_runner.InRequest))


def _submit():
    """Where the background runner runs the analyses, a re-analysis waits in its queue, never in a request."""
    if _runner_mode():
        from grc.modules.helpdesk_native.rca.compat.tasks import QueuedAnalyses

        return QueuedAnalyses.submit
    return None  # the analyses' own pool


# --- the timer of a server ----------------------------------------------------------------------------
_wake_lock = threading.Lock()
_timer: threading.Timer | None = None
_timer_at: datetime.datetime | None = None


def next_due() -> datetime.datetime | None:
    with existed_or_new_session() as session:
        return session.exec(select(func.min(PendingReanalysis.due_at))).one()


def resume() -> None:
    """At a worker's start: arm its timer for the re-analyses already due, such as those a restart left."""
    following = next_due()
    if following is not None:
        wake_at(following)


def wake_at(at: datetime.datetime) -> None:
    """On a server, start the due re-analyses at ``at`` in this process. Where the background runner runs the
    analyses, its pass starts them instead (a timer would stop with the request)."""
    global _timer, _timer_at
    if _runner_mode():
        return
    with _wake_lock:
        if _timer is not None and _timer.is_alive() and _timer_at is not None and _timer_at <= at:
            return
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(max(0.0, (at - _utcnow()).total_seconds()) + 1, _wake)
        _timer.daemon = True
        _timer_at = at
        _timer.start()


def _wake() -> None:
    global _timer, _timer_at
    with _wake_lock:
        if _timer is threading.current_thread():
            _timer, _timer_at = None, None
    start_due()
    try:
        following = next_due()
    except Exception:
        logger.exception("could not read the next due re-analysis")
        return
    if following is not None:
        wake_at(following)


# --- delivery ---------------------------------------------------------------------------------------------
def _words(statement) -> frozenset[str]:
    """The statement's words that carry meaning, roughly stemmed: "filled" and "fills" are "fill"."""
    words = set()
    for word in _WORD.findall(str(statement or "").casefold()):
        word = word.rstrip("._-")  # the end of a sentence
        if not word or word in _STOP or _NUMBER.match(word):
            continue
        for ending in ("ing", "ed", "es", "s"):
            if len(word) > len(ending) + 3 and word.endswith(ending):
                word = word[: -len(ending)]
                break
        words.add(word)
    return frozenset(words)


def _names(words: frozenset[str]) -> frozenset[str]:
    """The hosts, devices, versions and other names a statement mentions: words with a digit, a dot or a dash."""
    return frozenset(word for word in words if any(c.isdigit() or c in ".-" for c in word))


def same_statement(one, other) -> bool:
    """The same cause in other words: the same names, and most words shared."""
    first, second = _words(one), _words(other)
    if not first or not second:
        return first == second
    if _names(first) != _names(second):  # another host, another volume, another version
        return False
    return len(first & second) / len(first | second) >= SAME_CAUSE


def finding_changed(before: dict | None, after: dict | None) -> bool:
    """Whether a new RCA's probable cause or graded confidence differs from an earlier one's: another
    confidence, another category of cause, or a statement of the cause that names other things or shares
    less than SAME_CAUSE of its words."""
    if not before or not after:
        return True
    cause_before, cause_after = before.get("probable_cause") or {}, after.get("probable_cause") or {}
    if cause_before.get("confidence") != cause_after.get("confidence"):
        return True
    if (before.get("category") or "unknown") != (after.get("category") or "unknown"):
        return True
    return not same_statement(cause_before.get("statement"), cause_after.get("statement"))


def last_sent(session, tenant_id: str, incident_id: UUID, other_than: UUID) -> IncidentAnalysis | None:
    """The incident's run whose RCA was sent last, by hand or automatically."""
    return session.exec(
        select(IncidentAnalysis)
        .join(RcaDelivery, RcaDelivery.analysis_id == IncidentAnalysis.id)
        .where(RcaDelivery.tenant_id == tenant_id, RcaDelivery.incident_id == incident_id,
               RcaDelivery.status == RcaDeliveryStatus.SENT.value, IncidentAnalysis.id != other_than,
               with_report())
        .order_by(col(RcaDelivery.sent_at).desc())
        .limit(1)).first()


def worth_sending(tenant_id: str, analysis_id: UUID) -> bool:
    """Whether an automatic run's RCA goes along the automatic routes: an incident's first analysis always,
    a re-analysis only when its finding changed (``finding_changed``) since the RCA last sent. One that did
    not change is marked ``same_as`` that run. Never raises; when unsure, it is sent."""
    try:
        with existed_or_new_session() as session:
            run = session.get(IncidentAnalysis, analysis_id)
            if run is None or run.trigger != _CHANGED:
                return True
            sent = last_sent(session, tenant_id, run.incident_id, run.id)
            if sent is None or finding_changed(sent.report, run.report):
                return True
            same_as = run.same_as = sent.id  # read before the commit expires it
            session.add(run)
            session.commit()
        logger.info("a re-analysis found what was already sent; it is stored without being sent",
                    extra={"analysis_id": str(analysis_id), "same_as": str(same_as)})
        return False
    except Exception:
        logger.exception("could not compare a re-analysis with the RCA sent before",
                         extra={"analysis_id": str(analysis_id)})
        return True


def pending_of(tenant_id: str, incident_id: UUID) -> PendingReanalysis | None:
    with existed_or_new_session() as session:
        pending = session.exec(select(PendingReanalysis).where(
            PendingReanalysis.tenant_id == tenant_id, PendingReanalysis.incident_id == incident_id)).first()
        if pending is not None:
            session.expunge(pending)
        return pending
