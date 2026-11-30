# Ported from Avacom (avacom/incident_report/lifecycle.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""An incident report's versions and states.

draft -> in review -> approved; a reviewer can return it to draft. An approved version never changes:
a later version starts from it, with the people's fields carried over and the facts read again.

- Only a draft changes: its fields, its stage (initial or final), its facts read again, or an AI draft of its
  narrative fields. Each change raises the revision; submitting and approving name the revision their
  person read, so what is approved is what was shown.
- A draft is submitted once every field its stage requires is filled and no AI-drafted text is left that a
  person has not edited or accepted.
- The approver must be none of the people who created, changed or submitted the version (four eyes), unless
  the server runs without sign-in (one identity for everyone). AVACOM_REPORT_FOUR_EYES=false turns it off.
- Every state change goes to the incident's activity ("Incident report").
"""

import datetime
import hashlib
import json
import logging
import os
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from grc.modules.helpdesk_native.rca.compat.sql import col, select

from grc.modules.helpdesk_native.rca.compat.db import add_audit, existed_or_new_session
from grc.modules.helpdesk_native.rca.compat.models import ActionType
from grc.modules.helpdesk_native.rca.compat.models import REPORT_OPEN_STATUSES as OPEN_STATUSES, IncidentReport, IncidentReportStatus
from grc.modules.helpdesk_native.rca.incident_report import templates, values
from grc.modules.helpdesk_native.rca.incident_report.facts import build_facts
from grc.modules.helpdesk_native.rca.rca import audit
from grc.modules.helpdesk_native.rca.rca.fix_runner import without_sign_in

S = IncidentReportStatus
_FALSE = {"0", "false", "no", "off"}
MAX_COMMENT_CHARS = 2000
logger = logging.getLogger(__name__)


class ReportStateError(Exception):
    """What the report's state does not allow; the message is safe to show."""


def _utcnow() -> datetime.datetime:
    return datetime.datetime.utcnow()  # naive UTC, as the other tables store it


def _iso(moment: datetime.datetime | None = None) -> str:
    return (moment or _utcnow()).replace(microsecond=0).isoformat() + "Z"


def four_eyes_required() -> bool:
    turned_off = os.environ.get("AVACOM_REPORT_FOUR_EYES", "true").strip().lower() in _FALSE
    return not (without_sign_in() or turned_off)


def _same_person(user: str, others) -> bool:
    return user.strip().lower() in {other.strip().lower() for other in others if isinstance(other, str) and other}


def authors(report: IncidentReport) -> list[str]:
    """Who may not approve this version: whoever created, changed or submitted it."""
    return list(dict.fromkeys(p for p in [report.created_by, *(report.editors or []), report.submitted_by] if p))


def _record(tenant_id: str, incident_id, user: str, message: str) -> None:
    try:
        add_audit(tenant_id, str(incident_id), user, ActionType.INCIDENT_REPORT,
                  audit.clean(message, with_emails=True))
    except Exception:
        logger.exception("could not add a report event to the incident's activity")


# --- reading ------------------------------------------------------------------------------------------------
def versions(tenant_id: str, incident_id: UUID | str, session=None) -> list[IncidentReport]:
    """Every version of the incident's report, newest first."""
    with existed_or_new_session(session) as session:
        return list(session.exec(
            select(IncidentReport)
            .where(IncidentReport.tenant_id == tenant_id, IncidentReport.incident_id == int(str(incident_id)))
            .order_by(col(IncidentReport.version).desc())
        ).all())


def get_version(tenant_id: str, incident_id: UUID | str, version: int, session=None) -> IncidentReport:
    with existed_or_new_session(session) as session:
        report = session.exec(
            select(IncidentReport)
            .where(IncidentReport.tenant_id == tenant_id, IncidentReport.incident_id == int(str(incident_id)),
                   IncidentReport.version == version)
        ).first()
        if report is None:
            raise LookupError("report version not found")
        session.expunge(report)
        return report


def missing(report: IncidentReport) -> list[str]:
    """The fields the version's stage requires that are still empty."""
    template = templates.get(report.template)
    return [key for key in templates.required_fields(template, report.stage)
            if values.empty((report.fields or {}).get(key, {}).get("value"))]


def unreviewed(report: IncidentReport) -> list[str]:
    """The fields that still hold the AI's text, neither edited nor accepted by a person."""
    return [key for key, item in (report.fields or {}).items() if item.get("origin") == "ai"]


def digest(report: IncidentReport) -> str:
    """sha256 of what the version says, as the export prints it under the sign-off."""
    content = {"incident_id": str(report.incident_id), "version": report.version, "template": report.template,
               "stage": report.stage, "facts": report.facts, "fields": {
                   key: item.get("value") for key, item in sorted((report.fields or {}).items())}}
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


# --- changing -----------------------------------------------------------------------------------------------
def _change(report: IncidentReport, from_status: str, at_revision: int | None, **changes) -> bool:
    """Apply the change only if the version is still in this status (and at this revision)."""
    query = update(IncidentReport).where(IncidentReport.id == report.id, IncidentReport.status == from_status)
    if at_revision is not None:
        query = query.where(IncidentReport.revision == at_revision)
    with existed_or_new_session() as session:
        changed = session.execute(query.values(**changes)).rowcount == 1
        session.commit()
        return changed


def editable(tenant_id: str, incident_id, version: int, revision: int) -> IncidentReport:
    """The draft at the revision its person read. Raises ReportStateError otherwise."""
    report = get_version(tenant_id, incident_id, version)
    if report.status != S.DRAFT.value:
        raise ReportStateError("Only a draft can be changed.")
    if revision != report.revision:
        raise ReportStateError("The report changed since you loaded it; reload it and try again.")
    return report


def _save_draft(report: IncidentReport, user: str, **changes) -> IncidentReport:
    editors = list(dict.fromkeys([*(report.editors or []), user]))
    if not _change(report, S.DRAFT.value, report.revision, revision=report.revision + 1, editors=editors,
                   updated_by=user, updated_at=_utcnow(), **changes):
        raise ReportStateError("The report changed meanwhile; reload it and try again.")
    return get_version(report.tenant_id, report.incident_id, report.version)


def create(tenant_id: str, incident_id: UUID | str, user: str, template: str, stage: str) -> IncidentReport:
    """Version 1, or the next version after an approved one, its people's fields carried over."""
    chosen = templates.get(template)
    if stage not in chosen.stages:
        raise values.InvalidValue(f"stage: one of {', '.join(chosen.stages)}")
    facts = build_facts(tenant_id, incident_id)  # LookupError for an unknown incident
    with existed_or_new_session() as session:
        previous = next(iter(versions(tenant_id, incident_id, session=session)), None)
        if previous is not None and previous.status in OPEN_STATUSES:
            raise ReportStateError(f"Version {previous.version} is still open: finish it before starting another.")
        since = f", from version {previous.version}" if previous else ""  # before the commit expires it
        keys = set(chosen.field_keys())
        carried = {k: v for k, v in (previous.fields or {}).items() if k in keys} if previous else {}
        report = IncidentReport(tenant_id=tenant_id, incident_id=int(str(incident_id)),
                                version=previous.version + 1 if previous else 1, template=chosen.key, stage=stage,
                                facts=facts, fields=carried, created_by=user, updated_by=user, editors=[user])
        session.add(report)
        try:
            session.commit()
        except IntegrityError:  # another request started the same version first
            session.rollback()
            raise ReportStateError("Another version was started meanwhile; reload the report.") from None
        session.refresh(report)
        session.expunge(report)
    _record(tenant_id, incident_id, user, f"{user} started version {report.version} of the {chosen.name} "
                                          f"({stage} report{since})")
    return report


def edit(tenant_id: str, incident_id, version: int, user: str, revision: int, changes: dict,
         stage: str | None = None) -> IncidentReport:
    """Write or clear fields of a draft; each written field is a person's from now on."""
    report = editable(tenant_id, incident_id, version, revision)
    template = templates.get(report.template)
    allowed = set(template.field_keys())
    unknown = sorted(set(changes) - allowed)
    if unknown:
        raise values.InvalidValue(f"this report has no field {', '.join(unknown)}")
    if stage is not None and stage not in template.stages:
        raise values.InvalidValue(f"stage: one of {', '.join(template.stages)}")
    fields = dict(report.fields or {})
    for key, raw in changes.items():
        value = values.clean(key, raw)
        if value is None:
            fields.pop(key, None)
        elif fields.get(key, {}).get("value") != value:  # the same text again changes nothing (nor accepts it)
            fields[key] = {"value": value, "origin": "person", "by": user, "at": _iso()}
    return _save_draft(report, user, fields=fields, **({"stage": stage} if stage else {}))


def accept(tenant_id: str, incident_id, version: int, user: str, revision: int, keys: list[str]) -> IncidentReport:
    """A person read the AI's text of these fields and takes it as it is."""
    report = editable(tenant_id, incident_id, version, revision)
    fields = dict(report.fields or {})
    not_ai = [key for key in keys if fields.get(key, {}).get("origin") != "ai"]
    if not_ai:
        raise ReportStateError(f"No AI draft to accept in {', '.join(not_ai)}.")
    for key in keys:
        fields[key] = {**fields[key], "origin": "accepted", "accepted_by": user, "accepted_at": _iso()}
    return _save_draft(report, user, fields=fields)


def refresh_facts(tenant_id: str, incident_id, version: int, user: str, revision: int) -> IncidentReport:
    """Read what AVACOM knows again (a newer RCA, the fix's run, more deliveries)."""
    report = editable(tenant_id, incident_id, version, revision)
    facts = build_facts(tenant_id, incident_id)
    return _save_draft(report, user, facts=facts, facts_at=_utcnow())


def apply_ai_draft(tenant_id: str, incident_id, version: int, user: str, revision: int, drafted: dict,
                   meta: dict) -> IncidentReport:
    """The AI's texts go into the fields no person wrote; they stay marked as the AI's until accepted."""
    report = editable(tenant_id, incident_id, version, revision)
    fields = dict(report.fields or {})
    written = []
    for key, text in drafted.items():
        if fields.get(key, {}).get("origin") in ("person", "accepted"):
            continue  # never over a person's words
        value = values.clean(key, text)
        if value is None:
            continue
        fields[key] = {"value": value, "origin": "ai", "by": user, "at": _iso(), "model": meta.get("model")}
        written.append(key)
    saved = _save_draft(report, user, fields=fields, ai_meta={**meta, "fields": written, "requested_by": user})
    _record(tenant_id, incident_id, user, f"{user} had the AI draft {len(written)} sections of version "
                                          f"{report.version} of the report")
    return saved


def submit(tenant_id: str, incident_id, version: int, user: str, revision: int) -> IncidentReport:
    report = editable(tenant_id, incident_id, version, revision)
    template = templates.get(report.template)
    labels = {key: templates.FIELDS[key].label for key in template.field_keys()}
    empty = missing(report)
    if empty:
        raise ReportStateError("Fill in first: " + ", ".join(labels[key] for key in empty) + ".")
    drafted = unreviewed(report)
    if drafted:
        raise ReportStateError("Edit or accept the AI's text first: "
                               + ", ".join(labels.get(key, key) for key in drafted) + ".")
    if not _change(report, S.DRAFT.value, revision, status=S.IN_REVIEW.value, submitted_by=user,
                   submitted_at=_utcnow(), review_comment=None):
        raise ReportStateError("The report changed meanwhile; reload it and try again.")
    _record(tenant_id, incident_id, user, f"{user} submitted version {report.version} of the report for review")
    return get_version(tenant_id, incident_id, version)


def return_to_draft(tenant_id: str, incident_id, version: int, user: str, comment: str | None) -> IncidentReport:
    report = get_version(tenant_id, incident_id, version)
    if report.status != S.IN_REVIEW.value:
        raise ReportStateError("Only a report in review can be returned.")
    text = audit.clean(comment, MAX_COMMENT_CHARS) or None
    if not _change(report, S.IN_REVIEW.value, None, status=S.DRAFT.value, review_comment=text,
                   revision=report.revision + 1, updated_by=user, updated_at=_utcnow()):
        raise ReportStateError("The report changed meanwhile; reload it and try again.")
    _record(tenant_id, incident_id, user, f"{user} returned version {report.version} of the report to its authors"
                                          + (f": {text}" if text else ""))
    return get_version(tenant_id, incident_id, version)


def approve(tenant_id: str, incident_id, version: int, user: str, revision: int,
            comment: str | None = None) -> IncidentReport:
    report = get_version(tenant_id, incident_id, version)
    if report.status != S.IN_REVIEW.value:
        raise ReportStateError("Only a report in review can be approved.")
    if revision != report.revision:
        raise ReportStateError("The report changed since you loaded it; reload it and read it again.")
    if four_eyes_required() and _same_person(user, authors(report)):
        raise ReportStateError("Someone who neither wrote, changed nor submitted this version must approve it.")
    text = audit.clean(comment, MAX_COMMENT_CHARS) or None
    if not _change(report, S.IN_REVIEW.value, revision, status=S.APPROVED.value, approved_by=user,
                   approved_at=_utcnow(), approved_digest=digest(report), review_comment=text):
        raise ReportStateError("The report changed meanwhile; reload it and try again.")
    approved = get_version(tenant_id, incident_id, version)
    _record(tenant_id, incident_id, user, f"{user} approved version {version} of the report "
                                          f"(sha256 {approved.approved_digest[:12]})" + (f": {text}" if text else ""))
    return approved
