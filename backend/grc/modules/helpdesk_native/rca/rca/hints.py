# Ported from Avacom (avacom/rca/hints.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Hints and the on-call's answers, stored: masked with the tenant's Redactor, with who wrote them and when.
An analysis reads the newest MAX_LEADS of them as its leads (``grc.modules.helpdesk_native.rca.rca.leads``)."""

import datetime
import logging
import re
from uuid import UUID

from grc.modules.helpdesk_native.rca.compat.sql import col, select

from grc.modules.helpdesk_native.rca.ai import settings as ai_settings
from grc.modules.helpdesk_native.rca.ai.settings import AIUnavailable
from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session
from grc.modules.helpdesk_native.rca.compat.models import IncidentHint
from grc.modules.helpdesk_native.rca.rca.leads import MAX_HINT_CHARS, MAX_QUESTION_CHARS, one_line, tells_secret
from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

MAX_HINTS = 30                    # stored per incident
MAX_LEADS = 10                    # the newest hints an analysis reads
_QUESTION_ID = re.compile(r"Q[1-9]")
logger = logging.getLogger(__name__)


class HintError(ValueError):
    """A hint that cannot be stored; the message is safe to show."""


def tenant_masks(tenant_id: str) -> tuple[str, ...]:
    """What the tenant also has masked (Settings → AI)."""
    try:
        settings = ai_settings.load(tenant_id)
    except AIUnavailable:
        return ()
    return settings.masks if settings else ()


# --- stored hints ---------------------------------------------------------------------------------------
def add_hint(tenant_id: str, incident_id: UUID, user: str, text: str, question: str | None = None,
             analysis_id: UUID | None = None, question_id: str | None = None) -> IncidentHint:
    """A hint, or the answer to a question (``question``, its ``question_id`` Q1.., asked by ``analysis_id``),
    masked and stored. A hint that holds a password or key after the word for it is refused: masking finds
    "password=..." but not every way people write one."""
    if tells_secret(str(text or "")):
        raise HintError("Leave passwords, keys and other secrets out of a hint.")
    redact = Redactor(extra=tenant_masks(tenant_id))
    text = one_line(redact.text(one_line(text, MAX_HINT_CHARS * 2)), MAX_HINT_CHARS)
    if not text:
        raise HintError("Write the hint.")
    question = one_line(redact.text(one_line(question, MAX_QUESTION_CHARS * 2)), MAX_QUESTION_CHARS) or None
    with existed_or_new_session() as session:
        count = len(session.exec(select(IncidentHint.id).where(IncidentHint.tenant_id == tenant_id,
                                                               IncidentHint.incident_id == incident_id)).all())
        if count >= MAX_HINTS:
            raise HintError(f"An incident holds at most {MAX_HINTS} hints; remove one first.")
        answer = bool(question and analysis_id)
        hint = IncidentHint(tenant_id=tenant_id, incident_id=incident_id, text=text, question=question,
                            analysis_id=str(analysis_id) if answer else None,
                            question_id=question_id if answer and _QUESTION_ID.fullmatch(question_id or "") else None,
                            created_by=user)
        session.add(hint)
        session.commit()
        session.refresh(hint)
        session.expunge(hint)
    logger.info("incident hint added", extra={"tenant_id": tenant_id, "incident_id": str(incident_id),
                                              "hint_id": str(hint.id), "user": user, "answer": answer})
    return hint


def list_hints(tenant_id: str, incident_id: UUID, session=None) -> list[IncidentHint]:
    """The incident's hints, oldest first."""
    with existed_or_new_session(session) as session:
        hints = session.exec(select(IncidentHint).where(IncidentHint.tenant_id == tenant_id,
                                                        IncidentHint.incident_id == incident_id)
                             .order_by(col(IncidentHint.created_at), col(IncidentHint.id))).all()
        for hint in hints:
            session.expunge(hint)
        return list(hints)


def delete_hint(tenant_id: str, incident_id: UUID, hint_id: UUID, user: str = "") -> bool:
    with existed_or_new_session() as session:
        hint = session.get(IncidentHint, hint_id)
        if hint is None or hint.tenant_id != tenant_id or hint.incident_id != incident_id:
            return False
        session.delete(hint)
        session.commit()
    logger.info("incident hint removed", extra={"tenant_id": tenant_id, "incident_id": str(incident_id),
                                                "hint_id": str(hint_id), "user": user})
    return True


def leads_of(tenant_id: str, incident_id: UUID, session=None) -> list[dict]:
    """The newest MAX_LEADS hints as the analysis reads them, L1.. oldest first."""
    hints = list_hints(tenant_id, incident_id, session)[-MAX_LEADS:]
    return [{"id": f"L{number}", "hint_id": str(hint.id), "kind": "answer" if hint.question else "hint",
             "text": hint.text, **({"question": hint.question} if hint.question else {}),
             "at": hint.created_at.replace(microsecond=0, tzinfo=datetime.timezone.utc).isoformat().replace("+00:00", "Z")}
            for number, hint in enumerate(hints, 1)]
